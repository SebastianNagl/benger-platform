"""
Shared OpenAI service implementation.
"""

import logging
import os
import time
from datetime import datetime
from functools import wraps
from typing import Any, Dict, Optional, Tuple

from openai import APIError, OpenAI, Timeout

from .attachments import openai_chat_content
from .base_service import (
    BaseAIService,
    RetryableUpstreamError,
    RetryLoop,
    _http_status,
    continuation_turns,
    derive_truncated,
    is_job_time_limit,
    is_timeout_error,
    is_transient_provider_error,
)
from .call_deadline import CallTimeoutError, stream_time_limits, stream_timeout_message
from .chat_stream import ChatCompletionStream, stream_error
from .request_capture import record_request
from . import tool_calls
from .reasoning import (
    chat_message_reasoning,
    responses_api_reasoning,
    with_reasoning_tokens,
)
from .provider_capabilities import (
    is_openai_gpt5_or_later,
    model_supports_seed,
    openai_reasoning_efforts,
)
from .usage_tokens import with_cache_tokens



# Phase 6.2: shared retry-history contextvar lives in base_service so
# all providers (openai/cohere/mistral/deepinfra) push to the same
# audit-trail buffer.
from .base_service import _retry_history_ctx, get_retry_history_snapshot  # noqa: E402,F401


logger = logging.getLogger(__name__)

#: Seconds the OpenAI API may stay silent: before the response head and
#: between two streamed chunks. A reasoning model can think for minutes
#: before its first chunk, so this is the SDK's own default read timeout;
#: the whole answer is bounded by ``call_deadline.MAX_STREAM_SECONDS`` and
#: the running job's deadline.
SILENCE_TIMEOUT_SECONDS = 600
#: Seconds a connection to the API may take.
CONNECT_TIMEOUT_SECONDS = 10.0
#: Error codes of a failed Responses API stream that a later attempt can
#: get past.
_RETRYABLE_RESPONSE_ERROR_CODES = frozenset({"server_error", "rate_limit_exceeded"})


def _chunk_dict(chunk: Any) -> Any:
    """A streamed SDK chunk as a plain dict, extra fields included (an
    OpenAI-compatible server behind this client may send
    ``reasoning_content``)."""
    dump = getattr(chunk, "model_dump", None)
    return dump() if callable(dump) else chunk


def _stream_failure(code: Any, message: Any) -> Exception:
    """The exception for an error the API reports inside a stream:
    retryable when its code is one a later attempt can get past."""
    text = f"OpenAI response failed: {code or 'error'}: {message or 'unknown'}"
    if code in _RETRYABLE_RESPONSE_ERROR_CODES:
        return RetryableUpstreamError(text)
    return Exception(text)


def _retryable_stream_error(exc: BaseException) -> Optional[Exception]:
    """A retryable error for the ``APIError`` the SDK raises, without an
    HTTP status, for an ``error`` chunk inside a stream: one whose code or
    type is a server error or rate limit, or whose numeric code is 429 or
    5xx. None for any other error."""
    body = getattr(exc, "body", None)
    if not isinstance(exc, APIError) or _http_status(exc) is not None or not isinstance(body, dict):
        return None
    for code in (body.get("code"), body.get("type")):
        if code in _RETRYABLE_RESPONSE_ERROR_CODES:
            return _stream_failure(code, body.get("message"))
    mapped = stream_error(body)
    return mapped if isinstance(mapped, RetryableUpstreamError) else None


def _stream_refused(exc: BaseException) -> bool:
    """Whether the API refused ``stream: true`` for this call: HTTP 400
    naming the ``stream`` parameter, as OpenAI answers an organization that
    is not verified to stream the model."""
    return _http_status(exc) == 400 and getattr(exc, "param", None) == "stream"


def _sleep(seconds: float) -> None:
    """The backoff between two attempts; a seam tests replace."""
    time.sleep(seconds)


def retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True
):
    """Retry a failed OpenAI call on a transient error: HTTP 408, 409, 429
    or 5xx, a timeout or a dropped connection
    (:func:`is_transient_provider_error`), with exponential backoff.

    The rule is :class:`base_service.RetryLoop`'s, the one the custom-model
    and DeepInfra clients follow: a rate limit (HTTP 429) is retried up to
    ``max_retries`` times, every other transient error, a gateway's 504
    among them, once at most in total; no retry starts that the job's
    deadline cannot hold, and an exhausted quota fails at once. The SDK client itself does
    not retry (:func:`openai_client`), so a call is never retried twice
    over: the SDK used to wait out a gateway's ``Retry-After: 120`` on its
    own, twice per call. The worker's time limit (``SoftTimeLimitExceeded``)
    is raised on to the job at once.

    Records each failed attempt in :data:`_retry_history_ctx` so the
    wrapped function's response-builder can include the audit trail in its
    response_metadata.
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            loop = RetryLoop(
                is_transient_provider_error,
                max_retries,
                base_delay,
                max_delay,
                exponential_base,
                jitter,
                max_other_retries=1,
            )
            token = _retry_history_ctx.set(loop.history)
            try:
                while True:
                    attempt_start = time.time()
                    try:
                        return func(*args, **kwargs)
                    except Exception as e:
                        if is_job_time_limit(e):
                            raise
                        delay = loop.next_delay(
                            e, time.time() - attempt_start, args[0] if args else None
                        )
                        if delay is None:
                            raise
                        _sleep(delay)
            finally:
                try:
                    _retry_history_ctx.reset(token)
                except ValueError:
                    # Reset from another Context: clearing is equivalent.
                    _retry_history_ctx.set(None)
        return wrapper
    return decorator


def openai_client(api_key: str) -> OpenAI:
    """An SDK client for the OpenAI API that does not retry on its own: the
    service's retry decorator does, under the shared rule."""
    return OpenAI(api_key=api_key, max_retries=0)


# Local alias kept for backward compat with downstream call sites in
# this file; the canonical implementation lives in base_service.
_get_retry_history_snapshot = get_retry_history_snapshot


class OpenAIService(BaseAIService):
    COST_PROVIDER = "openai"
    SUPPORTS_ATTACHMENTS = True
    SUPPORTS_TOOL_CALLS = True

    def model_supports_attachments(self, model_name: str) -> bool:
        # Attachments are wired for Chat Completions only; the
        # responses-API-only ``*-pro`` tiers would need input_image parts.
        return not self._is_responses_api_only_model(model_name)

    """Service for handling OpenAI API interactions"""

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize OpenAI service.

        Args:
            api_key: OpenAI API key (optional, defaults to OPENAI_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the OpenAI client."""
        if not self.api_key:
            logger.debug(
                "Global OPENAI_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            try:
                self.client = openai_client(self.api_key)
                logger.info("✅ OpenAI client initialized")
            except Exception as e:
                logger.error(f"❌ Failed to initialize OpenAI client: {e}")
                self.client = None

    def is_available(self) -> bool:
        """Check if OpenAI service is available (API key set)"""
        return self.client != None

    def _in_batch_scope(self) -> bool:
        """Inside a cell or trial of a run in execution_mode "batch"
        (provider_batches) and calling OpenAI's own API with a key."""
        import provider_batches

        return provider_batches.active_scope() is not None and bool(
            getattr(self, "api_key", None)
        )

    @staticmethod
    def _is_responses_api_only_model(model_name: str) -> bool:
        """OpenAI's `*-pro` reasoning tiers (gpt-5-pro, gpt-5.5-pro,
        o3-pro, o4-pro, …) are exposed only via the `/v1/responses`
        endpoint; calling them on `/v1/chat/completions` returns
        `404 — not a chat model`. The base reasoning models (o3, o3-mini,
        o4-mini) and the standard GPT-5 family work on chat-completions
        and stay on that path.
        """
        m = model_name.lower()
        if not m.endswith("-pro"):
            return False
        return m.startswith(("gpt-5", "o1", "o3", "o4"))

    def _read_stream(self, create, params: Dict[str, Any], endpoint: str, on_event) -> None:
        """Send ``params`` with ``create`` (an SDK method called with
        ``stream: true``) and hand every streamed event to ``on_event``.

        The answer is streamed so a long one is not cut off: api.openai.com's
        gateway answers a request that stays silent for about a minute with
        HTTP 504, and a non-streamed answer is silent until it is complete.
        The API may stay silent for :data:`SILENCE_TIMEOUT_SECONDS` (before
        the response head and between two events); the whole answer gets
        ``call_deadline.MAX_STREAM_SECONDS`` or what is left of the running
        job, checked after every event. A timeout raises
        :class:`CallTimeoutError` naming the limit it hit."""
        silence_s, total_s = stream_time_limits(SILENCE_TIMEOUT_SECONDS, "OpenAI")
        record_request("OpenAI", endpoint, params, capture="sdk_kwargs")
        started = time.monotonic()
        received = False

        def _timed_out() -> CallTimeoutError:
            return CallTimeoutError(
                stream_timeout_message(
                    "OpenAI", time.monotonic() - started, silence_s, total_s, received
                )
            )

        try:
            events = create(
                **params,
                timeout=Timeout(silence_s, connect=min(CONNECT_TIMEOUT_SECONDS, silence_s)),
            )
            received = True
            try:
                for event in events:
                    on_event(event)
                    if time.monotonic() - started > total_s:
                        raise _timed_out()
            finally:
                close = getattr(events, "close", None)
                if callable(close):
                    close()
        except CallTimeoutError:
            raise
        except Exception as exc:
            # The SDK's APITimeoutError, or httpx's ReadTimeout raised while
            # iterating; a gateway's 504 keeps its status and stays as is.
            if is_timeout_error(exc) and _http_status(exc) is None:
                raise _timed_out() from exc
            retryable = _retryable_stream_error(exc)
            if retryable is not None:
                raise retryable from exc
            raise

    def _create_unstreamed(self, create, params: Dict[str, Any], endpoint: str) -> Any:
        """Send ``params`` with ``create`` without streaming, for a model
        the API refused to stream (:func:`_stream_refused`). The whole
        answer may take ``call_deadline.MAX_STREAM_SECONDS`` or what is left
        of the running job."""
        logger.info(
            f"OpenAI refused to stream {params.get('model')}; "
            "asking again without streaming"
        )
        _, total_s = stream_time_limits(SILENCE_TIMEOUT_SECONDS, "OpenAI")
        record_request("OpenAI", endpoint, params, capture="sdk_kwargs")
        return create(
            **params,
            timeout=Timeout(total_s, connect=min(CONNECT_TIMEOUT_SECONDS, total_s)),
        )

    @staticmethod
    def _chat_usage(usage: Dict[str, Any]) -> Dict[str, int]:
        """The three token counts of a chat completion's usage, plus the
        reasoning tokens and the prompt-cache counts when the API reports
        them (``usage_tokens``)."""
        prompt_tokens = usage.get("prompt_tokens") or 0
        completion_tokens = usage.get("completion_tokens") or 0
        total_tokens = usage.get("total_tokens") or prompt_tokens + completion_tokens
        return with_cache_tokens(
            with_reasoning_tokens(
                {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
                usage,
            ),
            usage,
        )

    def _chat_completion(
        self, api_params: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], Dict[str, int], Dict[str, Any]]:
        """A Chat Completions call: the answer in the shape of a
        non-streamed completion, its usage, and the metadata saying how it
        was read (``streamed``, ``usage_source``).

        The call is streamed (``chat_stream``), with usage from the final
        chunk (``stream_options.include_usage``). A model the API refuses to
        stream is asked again without streaming."""
        if self._in_batch_scope():
            # A run in execution_mode "batch": the answer comes from the
            # Batch API (provider_batches), as the same completion body.
            import provider_batches

            record_request("OpenAI", "chat.completions", api_params, capture="sdk_kwargs")
            body = provider_batches.batch_call(
                "openai",
                provider_batches.OPENAI_CHAT,
                provider_batches.openai_body(api_params),
                self.api_key,
            )
            read = {"streamed": False, **provider_batches.take_read_metadata()}
            return body, self._chat_usage(body.get("usage") or {}), read
        create = self.client.chat.completions.create
        params = {**api_params, "stream": True, "stream_options": {"include_usage": True}}
        stream = ChatCompletionStream("OpenAI")
        try:
            self._read_stream(
                create, params, "chat.completions",
                lambda chunk: stream.add(_chunk_dict(chunk)),
            )
        except Exception as exc:
            if not _stream_refused(exc):
                raise
            response = _chunk_dict(
                self._create_unstreamed(create, api_params, "chat.completions")
            )
            return response, self._chat_usage(response.get("usage") or {}), {"streamed": False}
        usage, usage_source = stream.usage_or_chunk_count()
        read = {"streamed": True, **({"usage_source": usage_source} if usage_source else {})}
        return stream.result(), self._chat_usage(usage), read

    def _response(self, api_params: Dict[str, Any]) -> Tuple[Any, bool]:
        """A Responses API call: the final ``Response`` object, and whether
        it was streamed. The call is streamed, and the object is the one
        the non-streamed call returns (``response.completed``, or
        ``response.incomplete`` when the answer was cut short); a model the
        API refuses to stream is asked again without streaming."""
        if self._in_batch_scope():
            import provider_batches
            from openai.types.responses import Response

            record_request("OpenAI", "openai.responses", api_params, capture="sdk_kwargs")
            body = provider_batches.batch_call(
                "openai",
                provider_batches.OPENAI_RESPONSES,
                provider_batches.openai_body(api_params),
                self.api_key,
            )
            return Response.model_validate(body), False
        params = {**api_params, "stream": True}
        final: Dict[str, Any] = {}

        def _on_event(event: Any) -> None:
            kind = getattr(event, "type", None)
            if kind in ("response.completed", "response.incomplete"):
                final["response"] = event.response
            elif kind == "response.failed":
                error = getattr(event.response, "error", None)
                raise _stream_failure(getattr(error, "code", None), getattr(error, "message", None))
            elif kind == "error":
                raise _stream_failure(getattr(event, "code", None), getattr(event, "message", None))

        create = self.client.responses.create
        try:
            self._read_stream(create, params, "openai.responses", _on_event)
        except Exception as exc:
            if not _stream_refused(exc):
                raise
            return self._create_unstreamed(create, api_params, "openai.responses"), False
        if "response" not in final:
            raise RetryableUpstreamError("OpenAI stream ended before the answer was complete")
        return final["response"], True

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "gpt-4",
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response using OpenAI API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: OpenAI model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        # Phase 6.6: caller may override the deterministic seed (default 42)
        # for variance studies. Pulled from kwargs so existing call sites
        # that don't pass anything keep getting the same seed they always
        # got. GPT-5 silently drops it; we record what was *requested*
        # alongside what was actually sent.
        requested_seed = kwargs.get("seed", 42)

        canned = self._tool_turn_preflight(model_name, max_tokens, temperature, kwargs)
        if canned is not None:
            return canned

        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock LLM response for E2E testing. This is a simulated answer generated during automated testing.",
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
                },
                success=True,
                error=None,
            )

        if not self.is_available():
            raise ValueError("OpenAI service is not available - check OPENAI_API_KEY configuration")

        try:
            return self._generate_attempt(
                prompt, system_prompt, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "OpenAI")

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
        """One Chat Completions (or Responses API) attempt of generate();
        raises on failure, so the decorator can retry it."""
        requested_seed = kwargs.get("seed", 42)

        # `*-pro` reasoning tiers are only reachable via `/v1/responses`;
        # the chat-completions endpoint returns "not a chat model" for them.
        if self._is_responses_api_only_model(model_name):
            return self._generate_via_responses_api(
                prompt=prompt,
                system_prompt=system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                requested_seed=requested_seed,
                **kwargs,
            )

        start_time = datetime.now()

        # GPT-5/GPT-6 models use max_completion_tokens instead of max_tokens
        model_lower = model_name.lower()
        is_gpt5 = is_openai_gpt5_or_later(model_name)

        # Check if model is o-series (reasoning models)
        is_o_series = any(model_lower.startswith(prefix) for prefix in ["o1", "o3", "o4"])

        # Build API call parameters
        tool_request = tool_calls.tool_request(kwargs)
        api_params = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": (
                    openai_chat_content(prompt, kwargs["attachments"])
                    if kwargs.get("attachments") else prompt
                )},
                *tool_calls.chat_continuation(tool_request, kwargs),
            ],
            "top_p": 1.0,
            "frequency_penalty": 0.0,
            "presence_penalty": 0.0,
            **tool_calls.chat_tool_fields(tool_request),
        }
        # Phase 6.6 (#7): only forward seed when this specific model
        # accepts it. Per-model overrides in llm_models.yaml
        # (`constraints.seed.supported`) win over the provider-level
        # default. ``supports_seed_here`` is also written into the
        # response metadata below so consumers can tell when a
        # requested seed was *not* honored.
        supports_seed_here = model_supports_seed("openai", model_name)
        if supports_seed_here:
            api_params["seed"] = requested_seed

        # o-series and GPT-5 models require temperature=1 (API rejects other values).
        # Record BOTH the user-requested value and the value we actually
        # sent to the API so a researcher exporting data can tell whether
        # determinism (temperature=0) was honored or coerced. Phase 6.1.
        requested_temperature = temperature
        temperature_coerced = False
        if is_o_series or is_gpt5:
            api_params["temperature"] = 1.0
            if temperature != 1.0:
                logger.info(
                    f"Overriding temperature={temperature} -> 1.0 for "
                    f"{model_name} (required by API)"
                )
                temperature_coerced = True
        else:
            api_params["temperature"] = temperature
        actual_temperature = api_params["temperature"]

        # GPT-5 models don't support these parameters. Track which ones
        # we silently dropped so the audit trail is complete (Phase 6.1).
        unsupported_dropped: list[str] = []
        if is_gpt5:
            for unsupported in ["top_p", "frequency_penalty", "presence_penalty", "seed"]:
                if unsupported in api_params:
                    api_params.pop(unsupported)
                    unsupported_dropped.append(unsupported)

        # GPT-5 and o-series use max_completion_tokens, older models use max_tokens
        if is_gpt5 or is_o_series:
            api_params["max_completion_tokens"] = max_tokens
        else:
            api_params["max_tokens"] = max_tokens

        # Reasoning models (GPT-5/GPT-6 families, o-series) take the Chat
        # Completions ``reasoning_effort``. Only values the model family
        # accepts are sent, exactly as generate_structured() does;
        # anything else keeps the API default and is logged.
        reasoning_effort = kwargs.get("reasoning_effort")
        sent_effort = None
        if reasoning_effort:
            accepted_efforts = openai_reasoning_efforts(model_name)
            if reasoning_effort in accepted_efforts:
                api_params["reasoning_effort"] = reasoning_effort
                sent_effort = reasoning_effort
                logger.info(f"🧠 Using reasoning_effort={reasoning_effort} for {model_name}")
            elif accepted_efforts:
                logger.warning(
                    f"Ignoring reasoning_effort={reasoning_effort!r} for {model_name}; "
                    f"accepted: {sorted(accepted_efforts)}"
                )

        # Make OpenAI API call with deterministic settings
        response, usage, read = self._chat_completion(api_params)

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response data
        message = response["choices"][0]["message"]
        content = (message.get("content") or "").strip()
        # OpenAI's own chat models keep their reasoning hidden; an
        # OpenAI-compatible endpoint behind this client may still send
        # reasoning_content, which is stored beside the answer.
        reasoning = chat_message_reasoning(message)
        tool_fields = tool_calls.chat_response_fields(tool_request, content, message)

        # Log the generation
        logger.info(f"🤖 OpenAI Generation: {model_name}")
        logger.info(
            f"📊 Usage: {usage['prompt_tokens']} prompt + "
            f"{usage['completion_tokens']} completion = "
            f"{usage['total_tokens']} total tokens"
        )
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        finish_reason = response["choices"][0]["finish_reason"]
        # OpenAI surfaces safety refusals via message.refusal (gpt-4o+).
        refusal = bool(message.get("refusal"))
        # The seed actually sent reflects (a) per-model support and
        # (b) GPT-5's silent drop. If neither honored it, record None.
        if not supports_seed_here or "seed" in unsupported_dropped:
            seed_in_metadata = None
        else:
            seed_in_metadata = requested_seed

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage=usage,
            metadata={
                **read,
                # Legacy field — still echoes the actual value sent to
                # the API so existing consumers don't break. Researchers
                # comparing runs should rely on requested_/actual_ pairs.
                "temperature": actual_temperature,
                "requested_temperature": requested_temperature,
                "actual_temperature": actual_temperature,
                "temperature_coerced": temperature_coerced,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "finish_reason": finish_reason,
                # Phase 6.6: academic-rigor standard fields.
                "seed": seed_in_metadata,
                "refusal": refusal,
                "truncated": derive_truncated(finish_reason),
                "error_type": None,
                "created_at": end_time.isoformat(),
                "reasoning_effort": sent_effort,
                "unsupported_params_dropped": unsupported_dropped,
                "is_gpt5_series": is_gpt5,
                "is_o_series": is_o_series,
                # Phase 6.2: per-call retry history. Empty when the
                # call succeeded on the first attempt; non-empty
                # entries each record one rate-limit retry that
                # preceded the success.
                "retry_attempts": _get_retry_history_snapshot(),
                "retry_count": len(_get_retry_history_snapshot()),
                # Phase 6.5: stamped by user_aware_ai_service when
                # the service was created. None for direct/standalone
                # service instances (E2E mocks, scripts).
                "provider_route": getattr(self, "_key_resolution_route", None),
                "provider_name": getattr(self, "_provider_name", "openai"),
                "billed_user_id": getattr(self, "_invocation_user_id", None),
                "billed_organization_id": getattr(
                    self, "_invocation_organization_id", None
                ),
                **(tool_request.metadata() if tool_request else {}),
            },
            success=True,
            reasoning=reasoning,
            error=None,
            **tool_fields,
        )

    def _generate_via_responses_api(
        self,
        prompt: str,
        system_prompt: str,
        model_name: str,
        max_tokens: int,
        temperature: float,
        requested_seed: int,
        **kwargs,
    ) -> Dict[str, Any]:
        """Call OpenAI's `/v1/responses` endpoint for `*-pro` reasoning models.

        These models reject chat-completions; the responses API takes
        `input` (instead of `messages`) and `max_output_tokens` (instead
        of `max_completion_tokens`). System prompt is conveyed via the
        `instructions` parameter so it doesn't compete with reasoning
        budget for output tokens.

        Output mapping keeps the same response-dict shape downstream
        consumers expect: `content`, `usage` (with the legacy
        `prompt_tokens`/`completion_tokens` aliases), and the same
        metadata fields the chat-completions path produces.
        """
        start_time = datetime.now()

        tool_request = tool_calls.tool_request(kwargs)
        turns = (
            tool_calls.responses_turns(tool_request.turns)
            if tool_request
            else continuation_turns(kwargs)
        )
        api_params: Dict[str, Any] = {
            "model": model_name,
            # A continued conversation, or one with tools, goes as a
            # message list; a single prompt keeps the plain-string input.
            "input": (
                [{"role": "user", "content": prompt}, *turns]
                if turns or tool_request
                else prompt
            ),
            # max_output_tokens caps reasoning and visible answer
            # together: a call that spends it all on reasoning ends
            # incomplete (reason "max_output_tokens") with no text.
            "max_output_tokens": max_tokens,
        }
        if system_prompt:
            api_params["instructions"] = system_prompt
        if tool_request:
            api_params.update(tool_calls.responses_tool_fields(tool_request))

        # `*-pro` tiers enforce temperature=1.0 like every other
        # GPT-5/o-series model. Record the coercion the same way so
        # researchers exporting data see consistent fields.
        requested_temperature = temperature
        api_params["temperature"] = 1.0
        temperature_coerced = temperature != 1.0
        if temperature_coerced:
            logger.info(
                f"Overriding temperature={temperature} -> 1.0 for "
                f"{model_name} (Responses API enforces 1.0 for *-pro)"
            )

        reasoning_effort = kwargs.get("reasoning_effort")
        if reasoning_effort in ("low", "medium", "high"):
            api_params["reasoning"] = {"effort": reasoning_effort}
            logger.info(f"🧠 Using reasoning.effort={reasoning_effort} for {model_name}")

        # `*-pro` models silently ignore seed/top_p/etc. so we don't
        # send them. Track which of the requested params were dropped
        # so the audit trail mirrors the chat-completions path.
        unsupported_dropped = ["top_p", "frequency_penalty", "presence_penalty", "seed"]

        response, streamed = self._response(api_params)
        import provider_batches

        read = provider_batches.take_read_metadata()

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # `output_text` is the SDK's convenience accessor that joins
        # all visible message-content text items, skipping the hidden
        # reasoning items. Empty string means a refusal or truncation.
        content = (response.output_text or "").strip()
        # Reasoning items carry a summary only when one was requested
        # (reasoning.summary); BenGER does not request it, so this is
        # usually None. Stored as-is when the endpoint returns one.
        reasoning = responses_api_reasoning(getattr(response, "output", None))
        tool_fields: Dict[str, Any] = {}
        if tool_request:
            output = getattr(response, "output", None)
            tool_fields = tool_calls.response_fields(
                content,
                tool_calls.responses_tool_calls(output),
                tool_calls.responses_provider_state(output),
            )

        # Responses-API usage uses input_tokens/output_tokens; map to
        # legacy keys so downstream cost/aggregation code keeps working.
        usage = response.usage
        prompt_tokens = getattr(usage, "input_tokens", 0)
        completion_tokens = getattr(usage, "output_tokens", 0)
        total_tokens = getattr(
            usage, "total_tokens", prompt_tokens + completion_tokens
        )

        # Finish reason: responses-API emits status='completed' or
        # status='incomplete' on the response itself; per-item
        # reasons (length, content_filter, refusal) live on the last
        # output item. Prefer the item-level reason when present.
        status = getattr(response, "status", None)
        finish_reason: Optional[str] = None
        refusal = False
        if response.output:
            last = response.output[-1]
            finish_reason = getattr(last, "stop_reason", None) or getattr(
                last, "finish_reason", None
            )
            refusal = bool(getattr(last, "refusal", None))
        if not finish_reason:
            # Fall back to response-level status — `incomplete` with
            # `incomplete_details.reason == "max_output_tokens"` is
            # the common truncation signal on this endpoint.
            if status == "incomplete":
                details = getattr(response, "incomplete_details", None)
                finish_reason = getattr(details, "reason", "incomplete")
            else:
                finish_reason = status

        logger.info(f"🤖 OpenAI Responses-API Generation: {model_name}")
        logger.info(
            f"📊 Usage: {prompt_tokens} prompt + {completion_tokens} completion = "
            f"{total_tokens} total tokens"
        )
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        usage_counts = with_cache_tokens(
            with_reasoning_tokens(
                {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
                usage,
            ),
            usage,
        )
        return self._create_response_dict(
            content=content,
            model=model_name,
            usage=usage_counts,
            metadata={
                "temperature": api_params["temperature"],
                "requested_temperature": requested_temperature,
                "actual_temperature": api_params["temperature"],
                "temperature_coerced": temperature_coerced,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "finish_reason": finish_reason,
                "seed": None,  # *-pro tiers don't honor seed
                "refusal": refusal,
                "truncated": derive_truncated(finish_reason),
                "error_type": None,
                "created_at": end_time.isoformat(),
                "unsupported_params_dropped": unsupported_dropped,
                "is_gpt5_series": "gpt-5" in model_name.lower(),
                "is_o_series": any(
                    model_name.lower().startswith(p) for p in ("o1", "o3", "o4")
                ),
                "api_endpoint": "responses",
                "streamed": streamed,
                **read,
                "retry_attempts": _get_retry_history_snapshot(),
                "retry_count": len(_get_retry_history_snapshot()),
                "provider_route": getattr(self, "_key_resolution_route", None),
                "provider_name": getattr(self, "_provider_name", "openai"),
                "billed_user_id": getattr(self, "_invocation_user_id", None),
                "billed_organization_id": getattr(
                    self, "_invocation_organization_id", None
                ),
                **(tool_request.metadata() if tool_request else {}),
            },
            success=True,
            reasoning=reasoning,
            error=None,
            **tool_fields,
        )

    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = "gpt-4",
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response using OpenAI's native structured output.

        Uses response_format with json_schema for guaranteed valid JSON output.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: OpenAI model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field will be a JSON string.
        """
        import json

        requested_seed = kwargs.get("seed", 42)

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock structured response for {model_name}")
            # Generate mock response based on schema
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
                },
                success=True,
            )

        if not self.is_available():
            raise ValueError("OpenAI service is not available - check OPENAI_API_KEY configuration")

        # Models that support json_schema structured output
        STRUCTURED_OUTPUT_MODELS = [
            "gpt-4o", "gpt-4o-mini", "gpt-4o-2024",
            "gpt-4-turbo", "gpt-4-turbo-preview",
            "gpt-4-0125-preview", "gpt-4-1106-preview",
            "gpt-4.1", "gpt-5", "gpt-6", "o1", "o3", "o4-mini",
        ]

        # Check if model supports json_schema (check prefix match)
        model_lower = model_name.lower()
        supports_json_schema = any(
            model_lower.startswith(supported.lower())
            for supported in STRUCTURED_OUTPUT_MODELS
        )

        if not supports_json_schema:
            logger.info(f"⚠️ Model {model_name} doesn't support json_schema, using prompt-based JSON")
            # Fall back to prompt-based JSON generation. An f-string: before
            # it was a plain string and the schema placeholder went to the
            # model literally instead of the schema.
            format_instructions = f"""

## Output Format
You MUST respond with a valid JSON object matching this schema:
{json.dumps(json_schema, indent=2)}

Your response must be ONLY the JSON object, no other text before or after.
"""
            enhanced_system_prompt = system_prompt + format_instructions
            return self.generate(
                prompt=prompt,
                system_prompt=enhanced_system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs
            )

        try:
            return self._generate_structured_attempt(
                prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs
            )
        except Exception as e:
            return self._error_response_with_history(e, model_name, "OpenAI")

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
        """One native structured-output attempt of generate_structured();
        raises on failure, so the decorator can retry it."""
        requested_seed = kwargs.get("seed", 42)

        start_time = datetime.now()

        model_lower = model_name.lower()
        is_gpt5 = is_openai_gpt5_or_later(model_name)
        is_o_series = any(model_lower.startswith(p) for p in ["o1", "o3", "o4"])

        # o-series and GPT-5 models require temperature=1 (API rejects
        # other values). Record BOTH the requested and the sent value,
        # exactly as generate() does, so a persisted judge row shows
        # whether determinism was honored or coerced.
        requested_temperature = temperature
        temperature_coerced = False
        effective_temperature = temperature
        if is_o_series or is_gpt5:
            effective_temperature = 1.0
            if temperature != 1.0:
                logger.info(f"Overriding temperature={temperature} -> 1.0 for {model_name} (required by API)")
                temperature_coerced = True
        actual_temperature = effective_temperature

        api_params = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
                *continuation_turns(kwargs),
            ],
            "temperature": effective_temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "annotation_response",
                    "schema": json_schema,
                    "strict": True
                }
            }
        }

        # Only add these params for non-GPT-5 models. Phase 6.6 (#7):
        # also gate seed on per-model support. The GPT-5 family takes
        # none of them; list what was withheld (the same list
        # generate() drops) so the audit trail is complete.
        supports_seed_here = model_supports_seed("openai", model_name)
        seed_in_metadata = requested_seed if supports_seed_here else None
        unsupported_dropped: list[str] = []
        if not is_gpt5:
            api_params["top_p"] = 1.0
            api_params["frequency_penalty"] = 0.0
            api_params["presence_penalty"] = 0.0
            if supports_seed_here:
                api_params["seed"] = requested_seed
        else:
            unsupported_dropped = ["top_p", "frequency_penalty", "presence_penalty"]
            if supports_seed_here:
                unsupported_dropped.append("seed")
            # GPT-5 silently drops seed; record None so the persisted
            # row reflects what actually happened.
            seed_in_metadata = None

        if is_gpt5 or is_o_series:
            api_params["max_completion_tokens"] = max_tokens
        else:
            api_params["max_tokens"] = max_tokens

        # Reasoning models (GPT-5 family, o-series) take the Chat
        # Completions ``reasoning_effort``. Only values the model family
        # accepts are sent (the API 400s on e.g. "minimal" for gpt-5.4-mini);
        # anything else keeps the API default and is logged.
        requested_effort = kwargs.get("reasoning_effort")
        sent_effort = None
        if requested_effort:
            accepted_efforts = openai_reasoning_efforts(model_name)
            if requested_effort in accepted_efforts:
                api_params["reasoning_effort"] = requested_effort
                sent_effort = requested_effort
                logger.info(f"🧠 Using reasoning_effort={requested_effort} for {model_name}")
            elif accepted_efforts:
                logger.warning(
                    f"Ignoring reasoning_effort={requested_effort!r} for {model_name}; "
                    f"accepted: {sorted(accepted_efforts)}"
                )

        response, usage, read = self._chat_completion(api_params)

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        message = response["choices"][0]["message"]
        content = (message.get("content") or "").strip()
        # OpenAI's own chat models keep their reasoning hidden; an
        # OpenAI-compatible endpoint behind this client may still send
        # reasoning_content, which is stored beside the answer.
        reasoning = chat_message_reasoning(message)

        logger.info(f"🤖 OpenAI Structured Generation: {model_name}")
        logger.info(
            f"📊 Usage: {usage['prompt_tokens']} prompt + "
            f"{usage['completion_tokens']} completion = "
            f"{usage['total_tokens']} total tokens"
        )
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        finish_reason = response["choices"][0]["finish_reason"]
        refusal = bool(message.get("refusal"))

        return self._create_response_dict(
            content=content,
            model=model_name,
            usage=usage,
            metadata={
                **read,
                # Legacy field: the value actually sent, as in generate().
                # Researchers comparing runs should rely on the
                # requested_/actual_ pair.
                "temperature": actual_temperature,
                "requested_temperature": requested_temperature,
                "actual_temperature": actual_temperature,
                "temperature_coerced": temperature_coerced,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "finish_reason": finish_reason,
                "seed": seed_in_metadata,
                "refusal": refusal,
                "truncated": derive_truncated(finish_reason),
                "error_type": None,
                "structured_output": True,
                "reasoning_effort": sent_effort,
                "unsupported_params_dropped": unsupported_dropped,
                "is_gpt5_series": is_gpt5,
                "is_o_series": is_o_series,
                "created_at": end_time.isoformat(),
                "retry_attempts": _get_retry_history_snapshot(),
                "retry_count": len(_get_retry_history_snapshot()),
                "provider_route": getattr(self, "_key_resolution_route", None),
                "provider_name": getattr(self, "_provider_name", "openai"),
                "billed_user_id": getattr(self, "_invocation_user_id", None),
                "billed_organization_id": getattr(
                    self, "_invocation_organization_id", None
                ),
            },
            success=True,
            reasoning=reasoning,
        )

    async def generate_response(
        self,
        system_prompt: str,
        instruction_prompt: str,
        case_data: str,
        model_name: str = "gpt-4",
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Legacy method for backward compatibility.
        Generate a response using OpenAI API with case data replacement.

        Args:
            system_prompt: System message for context
            instruction_prompt: Specific instruction with placeholders
            case_data: The case data to insert into instruction
            model_name: OpenAI model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        # Replace placeholder in instruction with actual case data
        user_message = instruction_prompt.replace("[FALL EINFÜGEN]", case_data)

        # Use the base generate method
        return self.generate(
            prompt=user_message,
            system_prompt=system_prompt,
            model_name=model_name,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs
        )


# Global service instance for backward compatibility
openai_service = OpenAIService()
