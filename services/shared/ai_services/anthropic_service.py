"""
Shared Anthropic service implementation.
"""

import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, Optional

import anthropic

from .attachments import anthropic_content
from .base_service import (
    RETRYABLE_PROVIDER_ERROR_TYPES,
    BaseAIService,
    RetryableUpstreamError,
    _provider_error_type,
    continuation_turns,
    derive_truncated,
    is_transient_provider_error,
    require_model_name,
    retry_provider_call,
)
from .prompt_cache import CACHE_PREFIX_KWARG, anthropic_system, anthropic_user_content
from .request_capture import record_request
from . import tool_calls
from .reasoning import thinking_blocks
from .provider_capabilities import usage_cost
from .usage_tokens import anthropic_input_tokens, with_cache_tokens
from .sdk_stream import CONNECT_TIMEOUT_SECONDS, read_stream

logger = logging.getLogger(__name__)


def _is_transient(exc: BaseException) -> bool:
    """The retry rule of the OpenAI client (:func:`is_transient_provider_error`),
    plus an error the API sends inside a stream that already answered
    HTTP 200: the SDK raises it without an error status, and its body's
    ``error.type`` (``overloaded_error``, ``api_error``, ...) says whether
    a later attempt can get past it."""
    return (
        is_transient_provider_error(exc)
        or _provider_error_type(exc) in RETRYABLE_PROVIDER_ERROR_TYPES
    )


def retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True,
):
    """Retry a failed Anthropic call under the shared provider rule
    (:func:`base_service.retry_provider_call`): a rate limit up to
    ``max_retries`` times, every other transient error (an overloaded API,
    a 5xx, a gateway's 504, a timeout, a dropped stream) once."""
    return retry_provider_call(
        _is_transient, max_retries, base_delay, max_delay, exponential_base, jitter
    )


def anthropic_client(api_key: str) -> anthropic.Anthropic:
    """An SDK client for the Anthropic API that does not retry on its own:
    the service's retry decorator does, under the shared rule."""
    return anthropic.Anthropic(api_key=api_key, max_retries=0)


def _extract_text(content_blocks) -> str:
    """Join TEXT blocks only. Claude 5 family responses lead with
    always-on ThinkingBlock entries that have no .text — indexing
    content[0].text raises AttributeError for those models."""
    if not content_blocks:
        return ""
    return "".join(
        getattr(b, "text", "") for b in content_blocks
        if getattr(b, "type", None) == "text" or hasattr(b, "text")
    )


def _batch_read() -> Dict[str, Any]:
    """``execution_mode``/``provider_batch_id`` of an answer read from the
    Batch API (``provider_batches``), empty for a live call."""
    import provider_batches

    return provider_batches.take_read_metadata()


def _usage(response: Any) -> Dict[str, int]:
    """The normalized usage of a Messages API answer: ``prompt_tokens`` is
    the whole input (Anthropic's ``input_tokens`` leaves out the tokens read
    from and written to the prompt cache), plus the cache counts
    (``usage_tokens``)."""
    raw = getattr(response, "usage", None)
    input_tokens = anthropic_input_tokens(raw) if raw is not None else 0
    output_tokens = (getattr(raw, "output_tokens", 0) or 0) if raw is not None else 0
    return with_cache_tokens(
        {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        raw,
    )


class AnthropicService(BaseAIService):
    COST_PROVIDER = "anthropic"
    SUPPORTS_ATTACHMENTS = True
    SUPPORTS_TOOL_CALLS = True
    """Service for handling Anthropic Claude API interactions"""

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Anthropic service.

        Args:
            api_key: Anthropic API key (optional, defaults to ANTHROPIC_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the Anthropic client."""
        if not self.api_key or self.api_key == "your-anthropic-api-key-here":
            logger.debug(
                "Global ANTHROPIC_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            try:
                self.client = anthropic_client(self.api_key)
                logger.info("✅ Anthropic client initialized")
            except Exception as e:
                logger.error(f"❌ Failed to initialize Anthropic client: {e}")
                self.client = None

    def is_available(self) -> bool:
        """Check if Anthropic service is available (API key set)"""
        return self.client != None

    def _in_batch_scope(self) -> bool:
        import provider_batches

        return provider_batches.active_scope() is not None and bool(self.api_key)

    def _message(self, api_params: Dict[str, Any]) -> Any:
        """A Messages API call: the final ``Message``, the same object the
        non-streamed call returns.

        The call is streamed (``sdk_stream.read_stream``) and the SDK's
        ``MessageStream`` accumulates the events into that message: text and
        thinking blocks, the stop reason, and the usage (input tokens from
        ``message_start``, output tokens from the last ``message_delta``).
        A non-streamed call sends nothing until the whole answer is done, so
        a gateway cuts a long one off; the SDK also refuses it outright for a
        large ``max_tokens``. A stream that closes before ``message_stop``
        raises a retryable error, since its answer is incomplete.
        """
        record_request("Anthropic", "anthropic.messages", api_params, capture="sdk_kwargs")
        if self._in_batch_scope():
            # A run in execution_mode "batch": the answer comes from the
            # Message Batches API (provider_batches), as the same Message.
            import provider_batches

            result = provider_batches.batch_call(
                "anthropic",
                provider_batches.ANTHROPIC_MESSAGES,
                provider_batches.anthropic_body(api_params),
                self.api_key,
            )
            return anthropic.types.Message.model_validate(result)
        stopped = []

        def _open(silence_s: float, total_s: float) -> Any:
            return self.client.messages.stream(
                **api_params,
                timeout=anthropic.Timeout(
                    silence_s, connect=min(CONNECT_TIMEOUT_SECONDS, silence_s)
                ),
            )

        def _on_event(event: Any) -> None:
            if getattr(event, "type", None) == "message_stop":
                stopped.append(True)

        def _finish(stream: Any) -> Any:
            if not stopped:
                raise RetryableUpstreamError(
                    "Anthropic stream ended before the answer was complete"
                )
            return stream.get_final_message()

        return read_stream("Anthropic", _open, _on_event, _finish)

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
        Generate a response using Anthropic Claude API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: Claude model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        model_name = require_model_name(model_name, "Anthropic")
        canned = self._tool_turn_preflight(model_name, max_tokens, temperature, kwargs)
        if canned is not None:
            return canned
        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock Claude response for E2E testing. This is a simulated answer generated during automated testing.",
                model=model_name,
                usage={
                    "prompt_tokens": 120,
                    "completion_tokens": 60,
                    "total_tokens": 180,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 150,
                    "cost_usd": 0.0,
                    "provider": "Anthropic",
                    "finish_reason": "end_turn",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    # Anthropic API does not accept a seed parameter.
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
                "Anthropic service is not available - check ANTHROPIC_API_KEY configuration"
            )

        try:
            return self._generate_attempt(
                prompt, system_prompt, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Anthropic")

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

        # Build API call parameters
        tool_request = tool_calls.tool_request(kwargs)
        api_params = {
            "model": model_name,
            "max_tokens": max_tokens,
            # anthropic>=1.0 dropped `temperature` from the typed
            # messages.create() signature; it is still accepted by the
            # API, so send it through extra_body (temperature 0 is what
            # makes benchmark generations reproducible).
            "extra_body": {"temperature": temperature},
            # A long system prompt and the invariant start of the prompt
            # (cache_prefix) are cache breakpoints: the same text, split
            # into blocks, so later calls read it at the cached price.
            "system": anthropic_system(system_prompt),
            "messages": [{"role": "user", "content": (
                anthropic_content(prompt, kwargs["attachments"])
                if kwargs.get("attachments")
                else anthropic_user_content(
                    prompt, kwargs.get(CACHE_PREFIX_KWARG), system_prompt
                )
            )}, *(
                tool_calls.anthropic_turns(tool_request.turns)
                if tool_request else continuation_turns(kwargs)
            )],
        }
        if tool_request:
            api_params.update(tool_calls.anthropic_tool_fields(tool_request))

        # Check if model supports extended thinking (Claude 3.7+, Claude 4+)
        model_lower = model_name.lower()
        supports_thinking = any(prefix in model_lower for prefix in [
            "claude-3-7", "claude-opus-4", "claude-sonnet-4", "claude-haiku-4"
        ])

        # Add thinking budget for supported models
        thinking_budget = kwargs.get("thinking_budget")
        if supports_thinking and thinking_budget:
            api_params["thinking"] = {
                "type": "enabled",
                "budget_tokens": int(thinking_budget)
            }
            logger.info(f"🧠 Using thinking_budget={thinking_budget} for {model_name}")

        response = self._message(api_params)
        read = _batch_read()

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response text
        response_text = _extract_text(response.content)
        # Thinking blocks (extended / adaptive thinking) stay out of the
        # answer and are stored beside it.
        reasoning = thinking_blocks(response.content)
        tool_fields: Dict[str, Any] = {}
        if tool_request:
            calls = tool_calls.anthropic_tool_calls(response.content)
            tool_fields = tool_calls.response_fields(
                response_text,
                calls,
                tool_calls.anthropic_provider_state(response.content) if calls else None,
            )

        usage = _usage(response)
        input_tokens = usage["prompt_tokens"]
        output_tokens = usage["completion_tokens"]
        total_tokens = usage["total_tokens"]

        # Cost from llm_models.yaml (single source of truth), cache reads
        # and writes at their own prices. 0.0 if the model isn't in the
        # catalog.
        cost_usd = usage_cost("anthropic", model_name, usage, batch=bool(read)) or 0.0

        logger.info(f"🤖 Claude Generation: {model_name}")
        logger.info(f"📊 Tokens: {input_tokens} input + {output_tokens} output = {total_tokens}")
        logger.info(f"💰 Cost: ${cost_usd:.4f}")
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        # Anthropic stop_reason values: end_turn, max_tokens,
        # stop_sequence, tool_use, refusal (Claude 3.5+).
        finish_reason = getattr(response, "stop_reason", None)
        refusal = finish_reason == "refusal"

        return self._create_response_dict(
            content=response_text,
            model=model_name,
            usage=usage,
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "cost_usd": cost_usd,
                "provider": "Anthropic",
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                "refusal": refusal,
                "error_type": None,
                # Anthropic API does not accept a seed parameter.
                "seed": None,
                "created_at": end_time.isoformat(),
                "streamed": not read,
                **read,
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
        Generate a structured JSON response by instructing the model to emit
        JSON in its text response, mirroring the OpenAI/Google paths.

        Previously this used Anthropic's tool_use API with forced tool_choice
        and input_schema=json_schema. That path silently broke on deeply nested
        schemas with large outputs: Sonnet 4.6 returned nested object fields as
        JSON-stringified blobs truncated at ~10kB, and Opus 4.7 hit the same
        bug at ~2% rate on long judge prompts. Switching to text-mode JSON
        (system prompt injects the schema as instruction, caller parses the
        text content) avoids the tool_use serialiser's quirks. The Falllösung
        3-stage parser already handles raw JSON, markdown-fenced JSON, and
        brace-matched-JSON-with-preamble.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: Claude model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field is a JSON text string.
        """
        model_name = require_model_name(model_name, "Anthropic")

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock structured response for {model_name}")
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
                usage={"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 150,
                    "finish_reason": "end_turn",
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
            raise ValueError("Anthropic service is not available - check ANTHROPIC_API_KEY configuration")

        try:
            return self._generate_structured_attempt(
                prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Anthropic")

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

        # Inject the JSON schema as an instruction onto the system prompt,
        # mirroring google_service.py:_build_json_prompt. Bilingual hint
        # because the Falllösung judge prompt is in German; the parser is
        # robust to either-language preamble that the model might emit.
        schema_text = json.dumps(json_schema, ensure_ascii=False, indent=2)
        enhanced_system = (
            system_prompt
            + "\n\nRespond with ONLY valid JSON (no markdown fences, no "
              "preamble or trailing text) matching this schema. "
              "Antworte ausschließlich mit validem JSON nach diesem Schema:\n"
            + schema_text
        )

        api_params = {
            "model": model_name,
            "max_tokens": max_tokens,
            # See generate(): temperature rides in extra_body since anthropic 1.0.
            "extra_body": {"temperature": temperature},
            # Cache breakpoints as in generate(); the schema instruction
            # makes the system prompt the same for every call of a run.
            "system": anthropic_system(enhanced_system),
            "messages": [
                {
                    "role": "user",
                    "content": anthropic_user_content(
                        prompt, kwargs.get(CACHE_PREFIX_KWARG), enhanced_system
                    ),
                },
                *continuation_turns(kwargs),
            ],
        }
        response = self._message(api_params)
        read = _batch_read()

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response text (same shape as generate())
        content = _extract_text(response.content)
        reasoning = thinking_blocks(response.content)

        usage = _usage(response)
        input_tokens = usage["prompt_tokens"]
        output_tokens = usage["completion_tokens"]
        total_tokens = usage["total_tokens"]
        # Priced from the catalog like generate(); this path used to bill
        # every model at Claude 3.5 Sonnet's $3 / $15.
        cost_usd = usage_cost("anthropic", model_name, usage, batch=bool(read)) or 0.0

        logger.info(f"🤖 Claude Structured Generation: {model_name}")
        logger.info(f"📊 Tokens: {input_tokens} input + {output_tokens} output = {total_tokens}")
        logger.info(f"💰 Cost: ${cost_usd:.4f}")
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        finish_reason = getattr(response, "stop_reason", None)
        refusal = finish_reason == "refusal"

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage=usage,
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "cost_usd": cost_usd,
                "provider": "Anthropic",
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                "refusal": refusal,
                "error_type": None,
                "seed": None,
                "structured_output": True,
                "created_at": end_time.isoformat(),
                "streamed": not read,
                **read,
                **self.get_invocation_provenance(),
            },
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
        Generate a response using Anthropic Claude API with case data.

        Args:
            system_prompt: System-level instructions
            instruction_prompt: Specific task instructions
            case_data: The case/question to analyze
            model_name: Claude model to use
            max_tokens: Maximum tokens in response
            temperature: Sampling temperature
            **kwargs: Additional parameters

        Returns:
            Dictionary with response data and metadata
        """
        model_name = require_model_name(model_name, "Anthropic")
        # Combine prompts for Claude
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
                "provider": "Anthropic",
            }
        else:
            raise Exception(result.get("error", "Unknown error"))


# Global instance for backward compatibility
anthropic_service = AnthropicService()
