"""
Shared Mistral AI service implementation.

Provides integration with Mistral AI's models including:
- Mistral Large, Mistral Medium, Mistral Small
- Codestral (code-optimized)
- Magistral (reasoning-optimized)
"""

import json
import logging
import os
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from .base_service import (
    BaseAIService,
    RetryableUpstreamError,
    continuation_turns,
    derive_refusal,
    derive_truncated,
    is_transient_provider_error,
    retry_provider_call,
)
from .request_capture import record_request
from . import tool_calls
from .reasoning import mistral_content
from .provider_capabilities import model_supports_seed
from .response_validator import ResponseValidator
from .sdk_stream import read_stream

# Phase 6.2: shared retry-history contextvar (defined in base_service).
from .base_service import _retry_history_ctx, get_retry_history_snapshot  # noqa: F401


logger = logging.getLogger(__name__)


def retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True,
):
    """Retry a failed Mistral call under the shared provider rule
    (:func:`base_service.retry_provider_call`): a rate limit up to
    ``max_retries`` times, every other transient error (a 5xx, a gateway's
    504, a timeout, a dropped stream) once. The SDK client does not retry
    on its own (no ``retry_config``)."""
    return retry_provider_call(
        is_transient_provider_error, max_retries, base_delay, max_delay, exponential_base, jitter
    )


def _get(obj: Any, name: str) -> Any:
    """``name`` of a dict or an SDK object alike."""
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


class _ChatStream:
    """The events of one streamed Mistral chat completion, collected into
    the response the non-streamed call returns: ``choices[0].message.content``,
    ``choices[0].finish_reason`` and ``usage`` (sent with the last event).

    A plain model streams its answer as text deltas, which are joined into
    one string. A reasoning model streams a list of chunks per delta,
    ``thinking`` and ``text`` ones; consecutive chunks of one kind are
    joined, so the content is the chunk list the non-streamed call returns
    (``reasoning.mistral_content`` reads both shapes).
    """

    def __init__(self) -> None:
        #: [kind, text] runs, kind "text" or "thinking".
        self._runs: List[List[str]] = []
        self.finish_reason: Optional[str] = None
        self.usage: Any = None
        self._has_choices = False
        self._tool_calls = tool_calls.ChatToolCallDeltas()

    def _append(self, kind: str, text: Any) -> None:
        if not isinstance(text, str) or not text:
            return
        if self._runs and self._runs[-1][0] == kind:
            self._runs[-1][1] += text
        else:
            self._runs.append([kind, text])

    def add(self, event: Any) -> None:
        """Take one streamed event (``CompletionEvent``, its chunk in
        ``data``)."""
        chunk = _get(event, "data") or event
        usage = _get(chunk, "usage")
        if usage:
            self.usage = usage
        for choice in _get(chunk, "choices") or []:
            if (_get(choice, "index") or 0) != 0:
                continue
            self._has_choices = True
            self._tool_calls.add(_get(_get(choice, "delta"), "tool_calls"))
            content = _get(_get(choice, "delta"), "content")
            if isinstance(content, str):
                self._append("text", content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, str):
                        self._append("text", item)
                    elif _get(item, "type") == "thinking":
                        for inner in _get(item, "thinking") or []:
                            self._append(
                                "thinking", inner if isinstance(inner, str) else _get(inner, "text")
                            )
                    elif _get(item, "type") in (None, "text"):
                        self._append("text", _get(item, "text"))
            reason = _get(choice, "finish_reason")
            if isinstance(reason, str) and reason:
                self.finish_reason = reason

    def response(self) -> Any:
        """The answer in the shape of a non-streamed chat completion. A
        stream that ended without a finish reason raises a retryable error,
        since its answer is incomplete."""
        if self.finish_reason is None:
            raise RetryableUpstreamError(
                "Mistral stream ended before the answer was complete"
            )
        if all(kind == "text" for kind, _ in self._runs):
            content: Any = "".join(text for _, text in self._runs)
        else:
            content = [
                {"type": "thinking", "thinking": [{"type": "text", "text": text}]}
                if kind == "thinking"
                else {"type": "text", "text": text}
                for kind, text in self._runs
            ]
        choices = (
            [
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=content, tool_calls=self._tool_calls.message_calls()
                    ),
                    finish_reason=self.finish_reason,
                )
            ]
            if self._has_choices
            else []
        )
        return SimpleNamespace(choices=choices, usage=self.usage)


class MistralService(BaseAIService):
    COST_PROVIDER = "mistral"
    """Service for handling Mistral AI API interactions"""

    SUPPORTS_TOOL_CALLS = True

    # Display names of the catalog's Mistral rows -> API ids. Any other name
    # is sent as given, so an id needs no entry. Devstral and Magistral were
    # retired 2026-07-31; version-pinned names ("Mistral Large 3") are not
    # listed because the -latest aliases have moved past those versions.
    MODEL_MAPPING = {
        "Mistral Large 4": "mistral-large-4",
        "Mistral Large": "mistral-large-latest",
        "Mistral Medium": "mistral-medium-latest",
        "Mistral Small": "mistral-small-latest",
        "Codestral": "codestral-latest",
        "Ministral 14B": "ministral-14b-latest",
        "Ministral 8B": "ministral-8b-latest",
        "Ministral 3B": "ministral-3b-latest",
    }

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Mistral service.

        Args:
            api_key: Mistral AI API key (optional, defaults to MISTRAL_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("MISTRAL_API_KEY")
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the Mistral AI client."""
        if not self.api_key:
            logger.debug(
                "Global MISTRAL_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            try:
                try:
                    from mistralai import Mistral
                except ImportError:
                    from mistralai.client import Mistral
                self.client = Mistral(api_key=self.api_key)
                logger.info("Mistral client initialized")
            except ImportError:
                logger.error("mistralai package not installed. Run: pip install mistralai")
                self.client = None
            except Exception as e:
                logger.error(f"Failed to initialize Mistral client: {e}")
                self.client = None

    def is_available(self) -> bool:
        """Check if Mistral service is available (API key set)"""
        return self.client != None

    def _chat(self, api_params: Dict[str, Any]) -> Any:
        """A chat completion: the response in the shape the non-streamed
        ``chat.complete`` returns (:class:`_ChatStream`).

        The call is streamed (``chat.stream``, read by
        ``sdk_stream.read_stream``): a non-streamed call sends nothing until
        the whole answer is done, so a gateway cuts a long one off, and the
        SDK's own timeout (300 s by default, applied to every read) ended
        it too. The SDK's timeout is now the silence limit.
        """
        record_request("Mistral", "mistral.chat", api_params, capture="sdk_kwargs")
        stream = _ChatStream()
        read_stream(
            "Mistral",
            lambda silence_s, total_s: self.client.chat.stream(
                **api_params, timeout_ms=int(silence_s * 1000)
            ),
            stream.add,
        )
        return stream.response()

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "mistral-large-latest",
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response using Mistral AI API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: Mistral model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        requested_seed = kwargs.get("seed", 42)

        canned = self._tool_turn_preflight(model_name, max_tokens, temperature, kwargs)
        if canned is not None:
            return canned

        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock Mistral response for E2E testing. This is a simulated answer generated during automated testing.",
                model=model_name,
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 100,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": requested_seed,
                    "created_at": datetime.now().isoformat(),
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
                error=None,
            )

        if not self.is_available():
            raise ValueError("Mistral service is not available - check MISTRAL_API_KEY configuration")

        try:
            return self._generate_attempt(
                prompt, system_prompt, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Mistral")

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
        requested_seed = kwargs.get("seed", 42)

        start_time = datetime.now()

        # Map display name to API model name
        api_model_name = self.MODEL_MAPPING.get(model_name, model_name)

        # Build messages list
        tool_request = tool_calls.tool_request(kwargs)
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        messages.extend(tool_calls.chat_continuation(tool_request, kwargs))

        # Build API call parameters. Mistral names the seed param
        # `random_seed`; the caller-facing name stays `seed`.
        # Phase 6.6 (#7): only forward seed when this model accepts it.
        supports_seed_here = model_supports_seed("mistral", model_name)
        api_params = {
            "model": api_model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if supports_seed_here:
            api_params["random_seed"] = requested_seed
        api_params.update(tool_calls.chat_tool_fields(tool_request))

        # Add prompt_mode for Magistral models (reasoning models)
        prompt_mode = kwargs.get("prompt_mode")
        if "magistral" in model_name.lower() and prompt_mode:
            api_params["prompt_mode"] = prompt_mode
            logger.info(f"Using prompt_mode={prompt_mode} for {model_name}")

        # Make Mistral API call
        response = self._chat(api_params)

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response data
        # Magistral returns a list of chunks (thinking + text); other
        # models a string. Thinking chunks become the stored reasoning.
        answer, reasoning = (
            mistral_content(response.choices[0].message.content)
            if response.choices
            else ("", None)
        )
        content = answer.strip()
        tool_fields = tool_calls.chat_response_fields(
            tool_request, content, response.choices[0].message if response.choices else {}
        )

        # Get usage stats
        usage = response.usage if hasattr(response, 'usage') else None
        prompt_tokens = usage.prompt_tokens if usage else 0
        completion_tokens = usage.completion_tokens if usage else 0
        total_tokens = usage.total_tokens if usage else prompt_tokens + completion_tokens

        logger.info(f"Mistral Generation: {model_name}")
        logger.info(
            f"Usage: {prompt_tokens} prompt + "
            f"{completion_tokens} completion = "
            f"{total_tokens} total tokens"
        )
        logger.info(f"Response time: {response_time_ms}ms")

        finish_reason = (
            response.choices[0].finish_reason if response.choices else None
        )

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage={
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                # Centralized content-policy mapping; Mistral has no dedicated
                # refusal field, so this catches a "content_filter"-style reason
                # if one is surfaced (else stays False, as before).
                "refusal": derive_refusal(finish_reason),
                "error_type": None,
                "seed": requested_seed if supports_seed_here else None,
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
        model_name: str = "mistral-large-latest",
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response using Mistral's native JSON mode.

        Mistral supports native JSON mode for structured outputs.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: Mistral model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field will be a JSON string.
        """
        requested_seed = kwargs.get("seed", 42)

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"E2E Test Mode: Returning mock structured response for {model_name}")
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
                usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 100,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": requested_seed,
                    "structured_output": True,
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
            )

        if not self.is_available():
            raise ValueError("Mistral service is not available - check MISTRAL_API_KEY configuration")

        try:
            return self._generate_structured_attempt(
                prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "Mistral")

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
        requested_seed = kwargs.get("seed", 42)

        start_time = datetime.now()

        # Map display name to API model name
        api_model_name = self.MODEL_MAPPING.get(model_name, model_name)

        # Add format instructions to system prompt. An f-string: before
        # it was a plain string and the schema placeholder went to the
        # model literally instead of the schema.
        format_instructions = f"""

## Output Format
You MUST respond with a valid JSON object matching this schema:
{json.dumps(json_schema, indent=2)}

Your response must be ONLY the JSON object, no other text before or after.
"""
        enhanced_system_prompt = system_prompt + format_instructions

        # Build messages list
        messages = []
        if enhanced_system_prompt:
            messages.append({"role": "system", "content": enhanced_system_prompt})
        messages.append({"role": "user", "content": prompt})
        messages.extend(continuation_turns(kwargs))

        # Phase 6.6 (#7): only forward seed when this model accepts it.
        supports_seed_here = model_supports_seed("mistral", model_name)
        chat_kwargs: Dict[str, Any] = {
            "model": api_model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if supports_seed_here:
            chat_kwargs["random_seed"] = requested_seed
        response = self._chat(chat_kwargs)

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response data
        answer, reasoning = (
            mistral_content(response.choices[0].message.content)
            if response.choices
            else ("", None)
        )
        raw_content = answer.strip()

        # Get usage stats
        usage = response.usage if hasattr(response, 'usage') else None
        prompt_tokens = usage.prompt_tokens if usage else 0
        completion_tokens = usage.completion_tokens if usage else 0
        total_tokens = usage.total_tokens if usage else prompt_tokens + completion_tokens

        logger.info(f"Mistral Structured Generation: {model_name}")
        logger.info(f"Usage: {prompt_tokens} prompt + {completion_tokens} completion = {total_tokens} total tokens")
        logger.info(f"Response time: {response_time_ms}ms")

        # Validate and extract JSON using ResponseValidator
        validator = ResponseValidator(strict=True)
        validation_result = validator.validate_response(
            raw_content,
            json_schema,
        )

        finish_reason = (
            response.choices[0].finish_reason if response.choices else None
        )

        result_metadata = {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_time_ms": response_time_ms,
            "structured_output": True,
            "finish_reason": finish_reason,
            "truncated": derive_truncated(finish_reason),
            "refusal": derive_refusal(finish_reason),
            "error_type": None,
            "seed": requested_seed if supports_seed_here else None,
            "created_at": end_time.isoformat(),
            "streamed": True,
            **self.get_invocation_provenance(),
        }

        if validation_result.valid and validation_result.data != None:
            content = json.dumps(validation_result.data, ensure_ascii=False)
            result_metadata["validation_status"] = "valid"
            result_metadata["schema_validated"] = True
        elif validation_result.extracted_json:
            content = validation_result.extracted_json
            result_metadata["validation_status"] = "extracted_only"
            result_metadata["schema_validated"] = False
            result_metadata["validation_errors"] = validation_result.errors
            logger.warning(f"Mistral response extracted but not schema-valid: {validation_result.errors}")
        else:
            content = raw_content
            result_metadata["validation_status"] = "invalid"
            result_metadata["schema_validated"] = False
            result_metadata["validation_errors"] = validation_result.errors
            logger.warning(f"Mistral response not valid JSON: {validation_result.errors}")

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage={
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
            metadata=result_metadata,
            success=True,
            error=None,
            reasoning=reasoning,
        )



# Global service instance for backward compatibility
mistral_service = MistralService()
