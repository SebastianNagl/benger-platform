"""
Shared Google Gemini service implementation.
Updated to use the new google.genai SDK (replacing deprecated google.generativeai)
"""

import json
import logging
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from .attachments import google_contents
from .base_service import (
    BaseAIService,
    RetryableUpstreamError,
    continuation_turns,
    derive_truncated,
    is_transient_provider_error,
    require_model_name,
    retry_provider_call,
)
from .request_capture import record_request
from . import tool_calls
from .reasoning import google_thoughts, with_reasoning_tokens
from .provider_capabilities import calculate_cost
from .response_validator import ResponseValidator
from .sdk_stream import read_stream

logger = logging.getLogger(__name__)


def retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True,
):
    """Retry a failed Gemini call under the shared provider rule
    (:func:`base_service.retry_provider_call`): a rate limit (429
    RESOURCE_EXHAUSTED) up to ``max_retries`` times, every other transient
    error (a 5xx, a gateway's 504, a timeout, a dropped stream) once. The
    SDK client does not retry on its own (no ``retry_options``)."""
    return retry_provider_call(
        is_transient_provider_error, max_retries, base_delay, max_delay, exponential_base, jitter
    )


def _conversation_contents(first: Any, turns: list) -> Any:
    """``contents`` for generate_content: the first prompt as it is, or,
    when the conversation continues, a list of role-tagged contents with the
    assistant turns as Gemini's ``model`` role."""
    if not turns:
        return first
    first_parts = first if isinstance(first, list) else [first]
    contents = [
        {
            "role": "user",
            "parts": [{"text": p} if isinstance(p, str) else p for p in first_parts],
        }
    ]
    for turn in turns:
        contents.append(
            {
                "role": "model" if turn["role"] == "assistant" else "user",
                "parts": [{"text": turn["content"]}],
            }
        )
    return contents


def _tool_conversation_contents(first: Any, request: "tool_calls.ToolRequest") -> list:
    """``contents`` of a tool-calling turn: the first prompt as a user
    content, then the tool conversation (``tool_calls.google_turns``)."""
    first_parts = first if isinstance(first, list) else [first]
    return [
        {
            "role": "user",
            "parts": [{"text": p} if isinstance(p, str) else p for p in first_parts],
        },
        *tool_calls.google_turns(request.turns),
    ]


def _tool_config_fields(request: Optional["tool_calls.ToolRequest"]) -> Dict[str, Any]:
    """The ``GenerateContentConfig`` fields of a tool-calling turn: the
    function declarations and the calling mode (none for a plain call)."""
    if request is None:
        return {}
    return {
        "tools": [
            {"function_declarations": tool_calls.google_function_declarations(request)}
        ],
        "tool_config": {
            "function_calling_config": tool_calls.google_function_calling_mode(request)
        },
    }


def _is_text_part(part: Any) -> bool:
    """Whether ``part`` carries text only (with its thought flag and
    signature), so it can be joined with the text of a neighbouring part."""
    if not isinstance(getattr(part, "text", None), str):
        return False
    dump = getattr(part, "model_dump", None)
    fields = set(dump(exclude_none=True)) if callable(dump) else {"text"}
    return fields <= {"text", "thought", "thought_signature"}


def _merged_response(chunks: List[Any]) -> Any:
    """The chunks of a streamed ``generate_content`` answer as the one
    response the non-streamed call returns.

    The text of consecutive parts of one kind (answer or thought) is joined,
    since the stream splits a part into fragments; any other part is kept as
    it came. The candidate's finish reason and safety ratings come from the
    last chunk that has them, the usage from the last chunk (Gemini sends the
    running totals with every chunk) and the prompt feedback from the first
    one (a blocked prompt is answered in one chunk without candidates).
    """
    if len(chunks) == 1:
        return chunks[0]
    parts: List[Any] = []
    finish_reason = None
    safety_ratings = None
    usage = None
    feedback = None
    has_candidates = False
    for chunk in chunks:
        if feedback is None and chunk.prompt_feedback is not None:
            feedback = chunk.prompt_feedback
        if chunk.usage_metadata is not None:
            usage = chunk.usage_metadata
        if not chunk.candidates:
            continue
        has_candidates = True
        candidate = chunk.candidates[0]
        finish_reason = candidate.finish_reason or finish_reason
        safety_ratings = candidate.safety_ratings or safety_ratings
        for part in (candidate.content.parts or []) if candidate.content else []:
            last = parts[-1] if parts else None
            if (
                last is not None
                and _is_text_part(last)
                and _is_text_part(part)
                and bool(last.thought) == bool(part.thought)
            ):
                parts[-1] = last.model_copy(
                    update={
                        "text": last.text + part.text,
                        "thought_signature": part.thought_signature or last.thought_signature,
                    }
                )
            else:
                parts.append(part)
    candidates = None
    if has_candidates:
        candidates = [
            types.Candidate(
                content=types.Content(role="model", parts=parts),
                finish_reason=finish_reason,
                safety_ratings=safety_ratings,
                index=0,
            )
        ]
    return types.GenerateContentResponse(
        candidates=candidates,
        usage_metadata=usage,
        prompt_feedback=feedback,
        model_version=chunks[-1].model_version,
        response_id=chunks[-1].response_id,
    )


def _thinking_config(thinking_budget: int) -> "types.ThinkingConfig":
    """ThinkingConfig for a thinking-capable Gemini model.

    ``include_thoughts`` asks Gemini to return thought summaries as parts
    flagged ``thought=True``. They are stored as the generation's reasoning
    and kept out of the answer text. Thinking tokens are billed the same
    with or without it, and the answer parts are unchanged. A zero budget
    turns thinking off, so there is nothing to include.
    """
    if thinking_budget == 0:
        return types.ThinkingConfig(thinking_budget=0)
    return types.ThinkingConfig(
        thinking_budget=thinking_budget, include_thoughts=True
    )


class GoogleService(BaseAIService):
    SUPPORTS_ATTACHMENTS = True
    SUPPORTS_TOOL_CALLS = True
    """Service for handling Google Gemini API interactions using the new google.genai SDK"""

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Google service.

        Args:
            api_key: Google API key (optional, defaults to GOOGLE_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("GOOGLE_API_KEY")
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the Google Gemini client using the new SDK."""
        if not self.api_key or self.api_key == "your-google-ai-studio-api-key-here":
            logger.debug(
                "Global GOOGLE_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            try:
                self.client = genai.Client(api_key=self.api_key)
                logger.info(
                    "✅ Google Gemini client initialized (google.genai SDK)")
            except Exception as e:
                logger.error(
                    f"❌ Failed to initialize Google Gemini client: {e}")
                self.client = None

    def is_available(self) -> bool:
        """Check if Google service is available (API key set)"""
        return self.client != None

    def _generate_content(self, api_params: Dict[str, Any]) -> Any:
        """A ``generate_content`` call: the response in the shape the
        non-streamed call returns.

        The call is streamed (``generate_content_stream``, read by
        ``sdk_stream.read_stream``) and its chunks are merged back into one
        response (:func:`_merged_response`). A non-streamed call sends
        nothing until the whole answer is done, so a gateway cuts a long one
        off. The SDK's timeout (which httpx applies to every read) is the
        silence limit; the API is told the limit of the whole answer
        (``X-Server-Timeout``, which the SDK would otherwise set to the
        silence limit). A stream that ends without a finish reason raises a
        retryable error, since its answer is incomplete.
        """
        record_request("Google", "google.generate_content", api_params, capture="sdk_kwargs")
        chunks: List[Any] = []

        def _open(silence_s: float, total_s: float) -> Any:
            config = api_params["config"].model_copy(
                update={
                    "http_options": types.HttpOptions(
                        timeout=int(silence_s * 1000),
                        headers={"X-Server-Timeout": str(math.ceil(total_s))},
                    )
                }
            )
            return self.client.models.generate_content_stream(
                **{**api_params, "config": config}
            )

        read_stream("Google", _open, chunks.append)
        has_candidates = any(getattr(chunk, "candidates", None) for chunk in chunks)
        finished = any(
            getattr(candidate, "finish_reason", None)
            for chunk in chunks
            for candidate in (getattr(chunk, "candidates", None) or [])[:1]
        )
        if not chunks or (has_candidates and not finished):
            raise RetryableUpstreamError(
                "Google stream ended before the answer was complete"
            )
        return _merged_response(chunks)

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response using Google Gemini API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: Gemini model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        model_name = require_model_name(model_name, "Google")
        canned = self._tool_turn_preflight(model_name, max_tokens, temperature, kwargs)
        if canned is not None:
            return canned
        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(
                f"🧪 E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock Gemini response for E2E testing. This is a simulated answer generated during automated testing.",
                model=model_name,
                usage={
                    "prompt_tokens": 110,
                    "completion_tokens": 55,
                    "total_tokens": 165,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 120,
                    "cost_usd": 0.0,
                    "provider": "Google",
                    "finish_reason": "STOP",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    # Google genai SDK does not accept a seed parameter.
                    "seed": None,
                    "created_at": datetime.now().isoformat(),
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
                error=None,
            )

        if not self.is_available():
            raise ValueError(
                "Google service is not available - check GOOGLE_API_KEY configuration")

        try:
            return self._generate_attempt(
                prompt, system_prompt, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Google Gemini")

    @retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    def _generate_attempt(
        self,
        prompt: str,
        system_prompt: str,
        model_name: str,
        max_tokens: int,
        temperature: float,
        **kwargs
    ) -> Dict[str, Any]:
        """One attempt of generate(); raises on failure, so the decorator
        can retry it."""
        start_time = datetime.now()

        # Configure safety settings to allow legitimate legal/research content
        # This is necessary for academic legal exam content which may be falsely flagged
        # Using proper enum types as per Google SDK documentation
        # Including CIVIC_INTEGRITY for legal/political content
        safety_settings = [
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_CIVIC_INTEGRITY,
                threshold=types.HarmBlockThreshold.OFF,
            ),
        ]

        # Configure thinking budget for models that support it
        # Thinking tokens count against max_output_tokens, so we limit them
        # to ensure actual response content is generated
        thinking_config = None
        supports_thinking = (
            "2.5-pro" in model_name
            or "2.5-flash" in model_name
            or "3-flash" in model_name
            or "3.1-pro" in model_name
        )
        if supports_thinking:
            thinking_budget = kwargs.get("thinking_budget", 1024)
            thinking_config = _thinking_config(int(thinking_budget))
            logger.info(f"🧠 Configured thinking_budget={thinking_budget} for {model_name}")

        # Configure generation settings using new SDK types
        tool_request = tool_calls.tool_request(kwargs)
        config = types.GenerateContentConfig(
            max_output_tokens=max_tokens,
            temperature=temperature,
            system_instruction=system_prompt if system_prompt else None,
            safety_settings=safety_settings,
            thinking_config=thinking_config,
            **_tool_config_fields(tool_request),
        )

        # Log exact API request for debugging
        logger.info(f"📤 GOOGLE API REQUEST for {model_name}:")
        logger.info(f"📤 System prompt ({len(system_prompt) if system_prompt else 0} chars): {system_prompt[:500] if system_prompt else 'None'}{'...' if system_prompt and len(system_prompt) > 500 else ''}")
        logger.info(f"📤 User prompt ({len(prompt)} chars): {prompt[:500]}{'...' if len(prompt) > 500 else ''}")
        logger.info(f"📤 Config: temperature={temperature}, max_tokens={max_tokens}, thinking_config={thinking_config}")

        # Make Google Gemini API call using new client-based approach
        api_params = {
            "model": model_name,
            "contents": (
                _tool_conversation_contents(
                    google_contents(prompt, kwargs["attachments"])
                    if kwargs.get("attachments") else prompt,
                    tool_request,
                )
                if tool_request
                else _conversation_contents(
                    google_contents(prompt, kwargs["attachments"])
                    if kwargs.get("attachments") else prompt,
                    continuation_turns(kwargs),
                )
            ),
            "config": config,
        }
        response = self._generate_content(api_params)

        end_time = datetime.now()
        response_time_ms = int(
            (end_time - start_time).total_seconds() * 1000)

        # Extract response text with detailed logging
        response_text = ""
        reasoning: Optional[str] = None
        finish_reason: Optional[str] = None
        refusal = False

        # Log response structure for debugging
        if hasattr(response, 'candidates') and response.candidates:
            candidate = response.candidates[0]
            logger.info(
                f"🔍 Response has {len(response.candidates)} candidate(s)")

            # Check finish reason — also persist it (Phase 6.6).
            # The genai SDK returns an enum; coerce to its string name
            # so the JSON column doesn't capture a Python repr.
            if hasattr(candidate, 'finish_reason'):
                raw_fr = candidate.finish_reason
                finish_reason = (
                    raw_fr.name if hasattr(raw_fr, "name") else str(raw_fr) if raw_fr else None
                )
                logger.info(f"🔍 Finish reason: {finish_reason}")
                # Google genai surfaces safety blocks via finish_reason=SAFETY.
                if finish_reason == "SAFETY":
                    refusal = True

            # Check for safety ratings/blocks
            if hasattr(candidate, 'safety_ratings') and candidate.safety_ratings:
                for rating in candidate.safety_ratings:
                    if hasattr(rating, 'blocked') and rating.blocked:
                        logger.warning(
                            f"⚠️ Content blocked by safety filter: {rating.category}")

            # Extract content from candidate
            if hasattr(candidate, 'content') and candidate.content:
                if hasattr(candidate.content, 'parts') and candidate.content.parts:
                    for part in candidate.content.parts:
                        # Thought parts are reasoning, not answer text.
                        if getattr(part, 'thought', None) is True:
                            continue
                        if hasattr(part, 'text') and part.text:
                            response_text += part.text
                    reasoning = google_thoughts(candidate.content.parts)
                    logger.info(
                        f"🔍 Extracted text from {len(candidate.content.parts)} part(s), length: {len(response_text)}")
                else:
                    logger.warning(f"⚠️ Candidate content has no parts. Content type: {type(candidate.content)}, content: {candidate.content}")
                    # Try direct text extraction from candidate
                    if hasattr(candidate, 'text') and candidate.text:
                        response_text = candidate.text
                        logger.info(f"🔍 Extracted from candidate.text, length: {len(response_text)}")
            else:
                logger.warning(f"⚠️ Candidate has no content. Candidate attrs: {dir(candidate)}")
        else:
            logger.warning("⚠️ Response has no candidates")
            # Check for prompt feedback (safety block at prompt level)
            if hasattr(response, 'prompt_feedback'):
                feedback = response.prompt_feedback
                logger.warning(f"⚠️ Prompt feedback: {feedback}")

                # Check if blocked due to policy
                if hasattr(feedback, 'block_reason') and feedback.block_reason:
                    block_reason = str(feedback.block_reason)
                    error_msg = f"Google blocked this request due to content policy: {block_reason}. This is a Google API policy restriction, not a code error. Consider using a different model (Claude, GPT-4, DeepSeek) for this content."
                    logger.error(f"❌ {error_msg}")
                    raise ValueError(error_msg)

        tool_fields: Dict[str, Any] = {}
        if tool_request:
            candidates = getattr(response, "candidates", None) or []
            content = getattr(candidates[0], "content", None) if candidates else None
            parts = getattr(content, "parts", None) or []
            calls = tool_calls.google_tool_calls(parts)
            tool_fields = tool_calls.response_fields(
                response_text, calls, tool_calls.google_provider_state(parts, calls)
            )

        # Fallback to .text property if direct extraction failed (an answer
        # that only calls functions has no text)
        if (
            not response_text
            and not tool_fields.get("tool_calls")
            and hasattr(response, 'text')
            and response.text
        ):
            response_text = response.text
            logger.info(
                f"🔍 Used response.text fallback, length: {len(response_text)}")

        # Get actual token usage if available, otherwise estimate
        if hasattr(response, 'usage_metadata') and response.usage_metadata:
            input_tokens = getattr(
                response.usage_metadata, 'prompt_token_count', 0) or 0
            output_tokens = getattr(
                response.usage_metadata, 'candidates_token_count', 0) or 0
            total_tokens = getattr(response.usage_metadata, 'total_token_count', 0) or (
                input_tokens + output_tokens)
        else:
            # Fallback to estimation
            prompt_length = len(system_prompt + prompt)
            input_tokens = int(prompt_length / 4)
            response_length = len(response_text)
            output_tokens = int(response_length / 4)
            total_tokens = input_tokens + output_tokens

        # Phase 6.6 (#9): cost from llm_models.yaml (single source of
        # truth) instead of a hardcoded $7/1M-tokens estimate that
        # ignores Gemini's input/output pricing asymmetry.
        cost_usd = calculate_cost("google", model_name, input_tokens, output_tokens) or 0.0

        logger.info(f"🤖 Gemini Generation: {model_name}")
        logger.info(
            f"📊 Tokens: {input_tokens} input + "
            f"{output_tokens} output = {total_tokens}"
        )
        logger.info(f"💰 Cost: ~${cost_usd:.4f}")
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        if not response_text.strip() and not tool_fields.get("tool_calls"):
            return self._create_response_dict(
                content="",
                model=model_name,
                usage=with_reasoning_tokens(
                    {
                        "prompt_tokens": input_tokens,
                        "completion_tokens": output_tokens,
                        "total_tokens": total_tokens,
                    },
                    getattr(response, "usage_metadata", None),
                ),
                metadata={
                    "provider": "Google",
                    # The limit the empty answer may have run into: thinking
                    # tokens count against max_output_tokens.
                    "max_tokens": max_tokens,
                    "finish_reason": finish_reason,
                    "truncated": derive_truncated(finish_reason),
                    "refusal": refusal,
                    # Empty content with SAFETY finish_reason maps to
                    # content_filter; otherwise treat as api_error so
                    # downstream filters can spot it.
                    "error_type": "content_filter" if refusal else "api_error",
                    # A safety block repeats on the same prompt; an
                    # empty answer without one is a capacity hiccup.
                    "retryable": not refusal,
                    "seed": None,
                    "created_at": end_time.isoformat(),
                    "streamed": True,
                    **self.get_invocation_provenance(),
                },
                success=False,
                error="Model returned empty response (possible safety filter or capacity issue)",
                reasoning=reasoning,
            )

        return self._create_response_dict(
            content=response_text,
            model=model_name,
            usage=with_reasoning_tokens(
                {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": total_tokens,
                },
                getattr(response, "usage_metadata", None),
            ),
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "cost_usd": cost_usd,
                "provider": "Google",
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                "refusal": refusal,
                "error_type": None,
                "seed": None,
                "created_at": end_time.isoformat(),
                "streamed": True,
                **self.get_invocation_provenance(),
                **(tool_request.metadata() if tool_request else {}),
            },
            success=True,
            error=None,
            reasoning=reasoning,
            **tool_fields,
        )

    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response using Google Gemini's JSON mode.

        Uses response_mime_type="application/json" for guaranteed JSON output.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: Gemini model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field will be a JSON string.
        """
        model_name = require_model_name(model_name, "Google")

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(
                f"🧪 E2E Test Mode: Returning mock structured response for {model_name}")
            mock_response = {}
            for field_name, field_schema in json_schema.get("properties", {}).items():
                if field_schema.get("enum"):
                    mock_response[field_name] = field_schema["enum"][0]
                elif field_schema.get("type") == "integer":
                    mock_response[field_name] = field_schema.get("minimum", 1)
                elif field_schema.get("type") == "number":
                    mock_response[field_name] = 0.0
                else:
                    mock_response[field_name] = "Mock E2E test answer"
            return self._create_response_dict(
                content=json.dumps(mock_response, ensure_ascii=False),
                model=model_name,
                usage={"prompt_tokens": 110,
                       "completion_tokens": 55, "total_tokens": 165},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 120,
                    "finish_reason": "STOP",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": None,
                    "structured_output": True,
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
            )

        if not self.is_available():
            raise ValueError(
                "Google service is not available - check GOOGLE_API_KEY configuration")

        try:
            return self._generate_structured_attempt(
                prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Google Gemini")

    @retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    def _generate_structured_attempt(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str,
        max_tokens: int,
        temperature: float,
        **kwargs
    ) -> Dict[str, Any]:
        """One attempt of generate_structured(); raises on failure, so the decorator
        can retry it."""
        start_time = datetime.now()

        # Add format instructions to prompt since Gemini may not support schema directly
        format_instructions = f"\n\nRespond with a JSON object matching this schema:\n{json.dumps(json_schema, indent=2)}\n\nRespond ONLY with valid JSON."
        enhanced_prompt = prompt + format_instructions

        # Configure safety settings to allow legitimate legal/research content
        # Using OFF threshold for academic legal exam content which may be falsely flagged
        # Using proper enum types as per Google SDK documentation
        # Including CIVIC_INTEGRITY for legal/political content
        safety_settings = [
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                threshold=types.HarmBlockThreshold.OFF,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_CIVIC_INTEGRITY,
                threshold=types.HarmBlockThreshold.OFF,
            ),
        ]

        # Configure thinking budget for thinking-capable Gemini models
        thinking_config = None
        supports_thinking = (
            "2.5-pro" in model_name
            or "2.5-flash" in model_name
            or "3-flash" in model_name
            or "3.1-pro" in model_name
        )
        if supports_thinking:
            thinking_budget = kwargs.get("thinking_budget", 1024)
            thinking_config = _thinking_config(int(thinking_budget))
            logger.info(f"🧠 Configured thinking_budget={thinking_budget} for {model_name}")

        # Configure generation with JSON mode using new SDK types
        config = types.GenerateContentConfig(
            max_output_tokens=max_tokens,
            temperature=temperature,
            system_instruction=system_prompt if system_prompt else None,
            response_mime_type="application/json",
            safety_settings=safety_settings,
            thinking_config=thinking_config,
        )

        api_params = {
            "model": model_name,
            "contents": _conversation_contents(
                enhanced_prompt, continuation_turns(kwargs)
            ),
            "config": config,
        }
        response = self._generate_content(api_params)

        end_time = datetime.now()
        response_time_ms = int(
            (end_time - start_time).total_seconds() * 1000)

        # response.text skips thought parts; they are read separately.
        response_text = response.text if response.text else ""
        reasoning = (
            google_thoughts(response.candidates[0].content.parts)
            if getattr(response, "candidates", None)
            and getattr(response.candidates[0], "content", None)
            else None
        )

        # Phase 6.6: extract finish_reason for academic-rigor logging.
        finish_reason: Optional[str] = None
        refusal = False
        if hasattr(response, 'candidates') and response.candidates:
            cand = response.candidates[0]
            if hasattr(cand, 'finish_reason'):
                raw_fr = cand.finish_reason
                finish_reason = (
                    raw_fr.name if hasattr(raw_fr, "name") else str(raw_fr) if raw_fr else None
                )
                if finish_reason == "SAFETY":
                    refusal = True

        # Get actual token usage if available, otherwise estimate
        if hasattr(response, 'usage_metadata') and response.usage_metadata:
            input_tokens = getattr(
                response.usage_metadata, 'prompt_token_count', 0) or 0
            output_tokens = getattr(
                response.usage_metadata, 'candidates_token_count', 0) or 0
            total_tokens = getattr(response.usage_metadata, 'total_token_count', 0) or (
                input_tokens + output_tokens)
        else:
            prompt_length = len(system_prompt + enhanced_prompt)
            input_tokens = int(prompt_length / 4)
            response_length = len(response_text)
            output_tokens = int(response_length / 4)
            total_tokens = input_tokens + output_tokens

        # Phase 6.6 (#9): cost from llm_models.yaml.
        cost_usd = calculate_cost("google", model_name, input_tokens, output_tokens) or 0.0

        logger.info(f"🤖 Gemini Structured Generation: {model_name}")
        logger.info(
            f"📊 Tokens: {input_tokens} input + "
            f"{output_tokens} output = {total_tokens}"
        )
        logger.info(f"💰 Cost: ~${cost_usd:.4f}")
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        # Validate and extract JSON using ResponseValidator
        validator = ResponseValidator(strict=True)
        validation_result = validator.validate_response(
            response_text,
            json_schema,
        )

        result_metadata = {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_time_ms": response_time_ms,
            "cost_usd": cost_usd,
            "provider": "Google",
            "finish_reason": finish_reason,
            "truncated": derive_truncated(finish_reason),
            "refusal": refusal,
            "error_type": None,
            "seed": None,
            "structured_output": True,
            "created_at": end_time.isoformat(),
            "streamed": True,
            **self.get_invocation_provenance(),
        }

        if validation_result.valid and validation_result.data != None:
            content = json.dumps(
                validation_result.data, ensure_ascii=False)
            result_metadata["validation_status"] = "valid"
            result_metadata["schema_validated"] = True
        elif validation_result.extracted_json:
            content = validation_result.extracted_json
            result_metadata["validation_status"] = "extracted_only"
            result_metadata["schema_validated"] = False
            result_metadata["validation_errors"] = validation_result.errors
            logger.warning(
                f"Google response extracted but not schema-valid: {validation_result.errors}")
        else:
            content = response_text
            result_metadata["validation_status"] = "invalid"
            result_metadata["schema_validated"] = False
            result_metadata["validation_errors"] = validation_result.errors
            logger.warning(
                f"Google response not valid JSON: {validation_result.errors}")

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage=with_reasoning_tokens(
                {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": total_tokens,
                },
                getattr(response, "usage_metadata", None),
            ),
            metadata=result_metadata,
            success=True,
            reasoning=reasoning,
        )

    async def generate_response(
        self,
        system_prompt: str,
        instruction_prompt: str,
        case_data: str,
        model_name: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Legacy method for backward compatibility.
        Generate a response using Google Gemini API with case data.

        Args:
            system_prompt: System-level instructions
            instruction_prompt: Specific task instructions
            case_data: The case/question to analyze
            model_name: Gemini model to use
            max_tokens: Maximum tokens in response
            temperature: Sampling temperature
            **kwargs: Additional parameters

        Returns:
            Dictionary with response data and metadata
        """
        model_name = require_model_name(model_name, "Google")
        # Combine instruction and case data
        user_message = f"{instruction_prompt}\n\nCase to analyze:\n{case_data}"

        # Use the base generate method
        result = self.generate(
            prompt=user_message,
            system_prompt=system_prompt,
            model_name=model_name,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs
        )

        # Map to legacy response format for backward compatibility
        if result["success"]:
            return {
                "response_text": result["content"],
                "model_name": result["model"],
                "prompt_tokens": result["usage"]["prompt_tokens"],
                "completion_tokens": result["usage"]["completion_tokens"],
                "total_tokens": result["usage"]["total_tokens"],
                "cost_usd": result["metadata"].get("cost_usd", 0),
                "temperature": temperature,
                "max_tokens": max_tokens,
                "provider": "Google",
            }
        else:
            raise Exception(result.get("error", "Unknown error"))


# Global instance for backward compatibility
google_service = GoogleService()
