"""Generic OpenAI-compatible client for custom (BYOM) models.

Generalizes the DeepInfra service pattern (plain HTTP POST to
``{base_url}/chat/completions`` with optional Bearer auth) for
user-registered endpoints: vLLM, Ollama, LM Studio, llama.cpp, TGI, or any
cloud service exposing the OpenAI chat-completions schema.

Differences from the fixed-provider services:

- ``base_url`` / ``endpoint_model_name`` come from the llm_models row, not
  constants. The row's PK (``custom-<uuid>``) is never sent to the remote
  server.
- ``api_key`` may be None (``requires_api_key=False`` endpoints, e.g. a
  local vLLM) — the Authorization header is simply omitted.
- Cost is computed inline from the row's per-million rates. The YAML-backed
  ``calculate_cost``/``get_model_cost`` never see custom rows, so using them
  here would silently price everything at 0 while the pre-run estimate
  (cost_estimate.py, DB-based) showed real numbers.
- Seed is sent unless the row declares ``parameter_constraints.seed.supported:
  false`` (constructor arg), not the YAML-backed ``model_supports_seed``.
  When it is left out, ``metadata["seed"]`` is None and the worker records
  the requested seed as not sent.
- The answer is streamed (``stream: true``, server-sent events), so a slow
  but working model is not cut off by a fixed limit on the whole answer:
  the row's ``request_timeout_seconds`` (``custom_model_request_timeout``)
  bounds the wait for the first byte and every gap between two chunks, and
  :data:`MAX_STREAM_SECONDS` (or less, when the running job's deadline is
  nearer, see ``call_deadline``) bounds the whole answer. Usage comes from
  the final chunk (``stream_options.include_usage``); an endpoint that
  sends none gets the number of streamed text chunks as its completion
  tokens (``metadata.usage_source``). An endpoint that ignores ``stream``
  and answers with one JSON body is read as before, and one that rejects
  ``stream_options`` is asked again without it. A timeout is retried once
  at most (``deepinfra_service.MAX_TIMEOUT_RETRIES``) and says which limit
  it hit.
- Reasoning knobs are opt-in per row: ``default_config.reasoning_config``
  (the same declaration the frontend reads to render the effort/budget
  controls) names the parameter forwarded verbatim when a run supplies a
  value. Undeclared rows never send one, so endpoints that reject unknown
  fields are unaffected. ``enable_thinking`` is the vLLM / Qwen thinking
  switch: it goes out as ``chat_template_kwargs: {"enable_thinking": ...}``
  with the run's value or, when the run carries none (judges, sheet
  generation), the declared ``default``, so a row can switch thinking off
  for every call.
- SSRF hardening: before every outbound request the base_url is re-resolved
  and validated via url_guard, and the aiohttp connection is PINNED to the
  exact validated IPs (save-time validation alone is defeated by a TTL-0 DNS
  rebind between the guard's lookup and aiohttp's). Redirects are NOT followed
  (a redirect to an internal address would bypass the pre-flight IP check).
- response_metadata never includes ``base_url`` or credential material —
  project exports embed Generation.response_metadata verbatim, and shared
  results must not leak another user's endpoint details.

Structured output is prompt-based (schema injected into the system prompt,
response validated/extracted by ResponseValidator) — arbitrary
OpenAI-compatible servers cannot be assumed to support json_schema mode.
"""

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import aiohttp
from system_profile import thinking_flag

from .base_service import (
    BaseAIService,
    RetryableUpstreamError,
    continuation_turns,
    derive_refusal,
    derive_truncated,
)
from .call_deadline import remaining_seconds
from .deepinfra_service import async_retry_with_exponential_backoff
from .reasoning import chat_completion_reasoning
from .request_capture import record_request
from .response_validator import ResponseValidator

logger = logging.getLogger(__name__)

# IP literals get redacted from custom-model error text wholesale. The IPv6
# pattern over-matches colon-separated sequences (e.g. timestamps inside an
# upstream error body) — accepted: the scrub must never under-redact.
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_IPV6_RE = re.compile(r"\[?\b(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{0,4}\b\]?")


# Reasoning knobs a custom model row may declare via
# default_config.reasoning_config.parameter — the same declaration the
# frontend reads to render the effort/budget controls. Only these names are
# ever forwarded (they are exactly the kwargs the worker's reasoning_kwargs
# can carry), so a row's declaration can not inject arbitrary payload keys.
# ``enable_thinking`` is not sent under its own name: it is the vLLM / Qwen
# chat-template switch, sent as ``chat_template_kwargs`` (see
# ``system_profile.openai_compatible_reasoning_payload``, the DeepInfra form).
_REASONING_PARAMS = frozenset(
    {
        "reasoning_effort",
        "thinking_budget",
        "thinking_token_budget",
        "prompt_mode",
        "enable_thinking",
    }
)


#: Seconds a custom endpoint may stay silent when the model row sets no
#: ``request_timeout_seconds``: before the first byte of the answer and
#: between two streamed chunks. A model that streams is not limited by it.
DEFAULT_REQUEST_TIMEOUT_SECONDS = 300
#: Longest a whole streamed answer may take. Below the generation job's
#: 1,800 s Celery soft limit, which also has to cover the job's own work; the
#: job's deadline (``call_deadline``) lowers it further when it is nearer.
MAX_STREAM_SECONDS = 1500
#: Shortest time a call is still started in. With less left before the job's
#: deadline the call fails at once with a timeout instead of being cut off.
MIN_CALL_SECONDS = 5


class CustomModelTimeoutError(asyncio.TimeoutError):
    """A custom-model call hit one of its time limits. The message says
    which, in words the job record and the UI can show."""


class _StreamOptionsRejected(Exception):
    """The endpoint refused the ``stream_options`` field (HTTP 400/422)."""


class _StreamState:
    """What one attempt has seen of the answer so far."""

    def __init__(self) -> None:
        #: The response head arrived (the endpoint answered at all).
        self.received = False
        #: The answer came as server-sent events.
        self.streamed = False
        #: Streamed chunks that carried answer or reasoning text.
        self.text_chunks = 0


def _stream_error(error: Any) -> Exception:
    """The exception for an ``error`` event inside a stream: retryable when
    its code is 429 or 5xx, like the same status on the response head."""
    if not isinstance(error, dict):
        return Exception(f"Stream error: {str(error)[:500]}")
    message = str(error.get("message") or error.get("type") or "unknown")[:500]
    code = error.get("code")
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if isinstance(code, int) and not isinstance(code, bool):
        text = f"HTTP {code}: stream error: {message}"
        if code == 429 or code >= 500:
            return RetryableUpstreamError(text, status=code)
        return Exception(text)
    return Exception(f"Stream error: {message}")


async def _read_event_stream(
    response: Any, max_bytes: int, state: _StreamState
) -> Dict[str, Any]:
    """Read a streamed chat completion (server-sent events) into the shape
    of a non-streamed one: ``choices[0].message`` with the joined
    ``content`` and ``reasoning_content``, ``finish_reason``, ``usage`` (the
    chunk ``stream_options.include_usage`` adds, None without it) and
    ``model``.

    Reads at most ``max_bytes`` in all (ResponseTooLargeError). An ``error``
    event raises; a stream that closes before a ``finish_reason`` or
    ``[DONE]`` raises a retryable error, since its answer is incomplete.
    """
    from bounded_http import ResponseTooLargeError

    content: List[str] = []
    reasoning: List[str] = []
    finish_reason = None
    usage = None
    model = None
    done = False
    read = 0
    buffer = b""

    def _handle(data: bytes) -> bool:
        nonlocal finish_reason, usage, model
        if data == b"[DONE]":
            return True
        try:
            event = json.loads(data)
        except ValueError:
            logger.debug("Custom model stream: skipped a line that is not JSON")
            return False
        if not isinstance(event, dict):
            return False
        if event.get("error") is not None:
            raise _stream_error(event["error"])
        if event.get("usage"):
            usage = event["usage"]
        if event.get("model"):
            model = event["model"]
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            text = delta.get("content")
            # The reasoning field has two names; a server that sends both
            # sends the same text, so the first non-empty one counts.
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(text, str) and text:
                content.append(text)
            if isinstance(thought, str) and thought:
                reasoning.append(thought)
            if (isinstance(text, str) and text) or (isinstance(thought, str) and thought):
                state.text_chunks += 1
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
        return False

    async for chunk in response.content.iter_chunked(64 * 1024):
        read += len(chunk)
        if read > max_bytes:
            raise ResponseTooLargeError(max_bytes)
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            line = line.rstrip(b"\r")
            if not line.startswith(b"data:"):
                continue  # comments, event names, blank separators
            if _handle(line[5:].strip()):
                done = True
                break
        if done:
            break
    if not done and buffer.strip().startswith(b"data:"):
        done = _handle(buffer.strip()[5:].strip())

    if not done and finish_reason is None:
        raise RetryableUpstreamError(
            "Custom model stream ended before the answer was complete"
        )
    return {
        "choices": [
            {
                "message": {
                    "content": "".join(content),
                    "reasoning_content": "".join(reasoning) or None,
                },
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage,
        "model": model,
    }
#: Bounds of ``llm_models.request_timeout_seconds``. The upper bound stays
#: below the generation job's 1,800 s Celery soft limit, which has to cover
#: the request plus the job's own work around it.
MIN_REQUEST_TIMEOUT_SECONDS = 30
MAX_REQUEST_TIMEOUT_SECONDS = 1500


def custom_model_request_timeout(model: Any) -> int:
    """The per-attempt HTTP timeout for a custom model row, in seconds.

    The row's ``request_timeout_seconds`` when it is an integer in range
    (the API validates it on write; a value out of range is clamped here
    rather than trusted), else the default.
    """
    value = getattr(model, "request_timeout_seconds", None)
    if not isinstance(value, int) or isinstance(value, bool):
        return DEFAULT_REQUEST_TIMEOUT_SECONDS
    return max(MIN_REQUEST_TIMEOUT_SECONDS, min(MAX_REQUEST_TIMEOUT_SECONDS, value))


class OpenAICompatibleService(BaseAIService):
    """Client for a user-registered OpenAI-compatible endpoint."""

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        endpoint_model_name: Optional[str] = None,
        *,
        input_cost_per_million: Optional[float] = None,
        output_cost_per_million: Optional[float] = None,
        supports_seed: bool = True,
        reasoning_param: Optional[str] = None,
        reasoning_default: Any = None,
        timeout_s: int = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.endpoint_model_name = endpoint_model_name
        self.input_cost_per_million = input_cost_per_million
        self.output_cost_per_million = output_cost_per_million
        self.supports_seed = supports_seed
        if reasoning_param is not None and reasoning_param not in _REASONING_PARAMS:
            logger.warning(
                "Ignoring unknown reasoning_config.parameter %r on custom model",
                reasoning_param,
            )
            reasoning_param = None
        self.reasoning_param = reasoning_param
        # The row's declared default, used for the thinking switch only (see
        # _reasoning_payload): the other knobs keep being sent only when the
        # run supplies a value.
        self.reasoning_default = reasoning_default
        self.timeout_s = timeout_s
        super().__init__(api_key)

    def _initialize_client(self):
        # Keyless endpoints are valid (requires_api_key=False models):
        # available == "we have an endpoint", not "we have a key".
        self.client = bool(self.base_url)
        if self.client:
            logger.info("OpenAI-compatible custom-model client initialized")

    def is_available(self) -> bool:
        return bool(self.client)

    def _calculate_cost(self, input_tokens: int, output_tokens: int) -> float:
        """Cost from the model row's per-million rates; 0.0 when unset."""
        cost = 0.0
        if self.input_cost_per_million:
            cost += (input_tokens / 1_000_000) * self.input_cost_per_million
        if self.output_cost_per_million:
            cost += (output_tokens / 1_000_000) * self.output_cost_per_million
        return cost

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _resolve_model(self, model_name: str) -> str:
        """The remote 'model' string. endpoint_model_name wins; the caller's
        model_name (already endpoint_model_name in the worker path) is the
        fallback for direct callers."""
        return self.endpoint_model_name or model_name

    _REDACTED = "<custom-endpoint>"
    _REDACTED_IP = "<redacted-ip>"
    _MAX_ERROR_LEN = 500

    def _sanitize_error_text(self, text: str) -> str:
        """Scrub the endpoint's identifiers from error text.

        ``response['error']`` is persisted to ``generations.error_message``
        (exportable) and the retry decorator's history entries land in
        ``response_metadata`` — the module's "no base_url in metadata"
        invariant must hold on failures too. Covers the full base_url, its
        scheme-less form, host[:port], bare hostname, and raw IP literals
        (url_guard rejections and aiohttp connection errors embed those).
        """
        if not text:
            return text
        needles = {self.base_url}
        needles.add(self.base_url.split("://", 1)[-1])
        split = urlsplit(
            self.base_url if "://" in self.base_url else f"//{self.base_url}"
        )
        if split.netloc:
            needles.add(split.netloc)
        if split.hostname:
            needles.add(split.hostname)
        for needle in sorted(filter(None, needles), key=len, reverse=True):
            text = re.sub(
                re.escape(needle), self._REDACTED, text, flags=re.IGNORECASE
            )
        text = _IPV4_RE.sub(self._REDACTED_IP, text)
        text = _IPV6_RE.sub(self._REDACTED_IP, text)
        # Keep the head — the "HTTP <status>:" prefix must survive for error
        # classification and the worker's message extraction; drop the tail.
        return text[: self._MAX_ERROR_LEN]

    async def _generate_async(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs,
    ) -> Dict[str, Any]:
        api_model_name = self._resolve_model(model_name)

        # E2E Test Mode: mock response, same shape as the real providers
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: mock custom-model response for {api_model_name}")
            return self._create_response_dict(
                content="Mock custom-model response for E2E testing.",
                model=api_model_name,
                usage={"prompt_tokens": 105, "completion_tokens": 52, "total_tokens": 157},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 110,
                    "cost_usd": 0.0,
                    "provider": "Custom",
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    # Mirrors the real request: the seed goes out unless the
                    # row declares it unsupported.
                    "seed": kwargs.get("seed", 42) if self.supports_seed else None,
                    "created_at": datetime.now().isoformat(),
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
                error=None,
            )

        try:
            return await self._generate_async_attempts(
                prompt,
                system_prompt=system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs,
            )
        except Exception as e:
            # Terminal failure (non-retryable, or retries exhausted) — callers
            # expect the standard error dict, never an exception out of
            # generate().
            return self._error_response_with_history(e, api_model_name, "Custom")

    def _reasoning_fields(self, kwargs: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """The request fields of the row's declared reasoning knob, and the
        record of what was sent for the response metadata.

        A knob goes out only when the row declares it. The run's value wins;
        only the thinking switch falls back to the declared default, so a
        row can switch thinking off for calls that carry no run value
        (judges, sheet generation)."""
        if not self.reasoning_param:
            return {}, {}
        value = kwargs.get(self.reasoning_param)
        if self.reasoning_param == "enable_thinking":
            flag = thinking_flag(value if value is not None else self.reasoning_default)
            if flag is None:
                return {}, {}
            return (
                {"chat_template_kwargs": {"enable_thinking": flag}},
                {"enable_thinking": "on" if flag else "off"},
            )
        if value is None:
            return {}, {}
        return {self.reasoning_param: value}, {self.reasoning_param: value}

    def _time_limits(self) -> Tuple[float, float]:
        """(silence limit, limit of the whole answer) of one attempt, in
        seconds. The whole answer gets MAX_STREAM_SECONDS, or what is left
        before the running job's deadline when that is less."""
        total = float(MAX_STREAM_SECONDS)
        remaining = remaining_seconds()
        if remaining is not None:
            if remaining < MIN_CALL_SECONDS:
                raise CustomModelTimeoutError(
                    "Custom model call timed out: the job has no time left for another call"
                )
            total = min(total, remaining)
        return min(float(self.timeout_s), total), total

    @async_retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    async def _generate_async_attempts(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs,
    ) -> Dict[str, Any]:
        """One HTTP attempt; raises on failure. HTTP 429/5xx raise
        RetryableUpstreamError so the decorator backs off; a timeout raises
        CustomModelTimeoutError (retried once at most); auth/other-4xx
        errors, url_guard rejections, and redirect refusals raise plain
        exceptions and fail fast to the outer error-dict conversion."""
        api_model_name = self._resolve_model(model_name)

        if not self.is_available():
            raise ValueError("Custom model endpoint is not configured (missing base_url)")

        requested_seed = kwargs.get("seed", 42)

        # Call-time SSRF re-check + connection pinning. resolve_and_validate
        # runs the full guard and returns the exact IPs that passed; the
        # pinned connector then makes aiohttp connect to ONLY those IPs, so
        # a TTL-0 DNS rebind between this lookup and aiohttp's own cannot
        # swap in an internal address. A rejection raises out of this attempt
        # (non-retryable); the outer _generate_async converts it to the
        # standard error dict. Import here: url_guard lives at the /shared
        # root, on sys.path in both containers.
        from url_guard import resolve_and_validate

        _normalized_url, validated_ips = resolve_and_validate(self.base_url)

        silence_s, total_s = self._time_limits()
        start_time = datetime.now()

        payload = {
            "model": api_model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
                *continuation_turns(kwargs),
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.supports_seed:
            payload["seed"] = requested_seed
        # Reasoning knob: only the one the row declares (see
        # _reasoning_fields). Undeclared rows keep the legacy behavior (never
        # sent) so endpoints that reject unknown fields stay unaffected.
        reasoning_fields, reasoning_sent = self._reasoning_fields(kwargs)
        payload.update(reasoning_fields)

        state = _StreamState()
        started = time.monotonic()
        try:
            try:
                result = await self._send(payload, validated_ips, silence_s, total_s, state)
            except _StreamOptionsRejected:
                # An endpoint that streams but does not know stream_options:
                # ask again without it; usage then falls back to counting
                # chunks if the endpoint sends none.
                del payload["stream_options"]
                result = await self._send(payload, validated_ips, silence_s, total_s, state)
        except CustomModelTimeoutError:
            raise
        except asyncio.TimeoutError as exc:
            raise CustomModelTimeoutError(
                self._timeout_message(time.monotonic() - started, silence_s, total_s, state)
            ) from exc

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        response_text = ""
        if result.get("choices") and len(result["choices"]) > 0:
            response_text = result["choices"][0]["message"]["content"] or ""
        # Reasoning servers (vLLM, SGLang, DeepSeek) return the reasoning
        # beside the answer in message.reasoning / reasoning_content. It is
        # stored as its own field and never replaces an empty answer.
        reasoning = chat_completion_reasoning(result)

        usage = result.get("usage") or {}
        usage_source = None
        if not usage and state.streamed:
            # The endpoint sent no usage: each streamed text chunk is about
            # one token on vLLM, SGLang and llama.cpp. The prompt is not
            # counted.
            usage = {"prompt_tokens": 0, "completion_tokens": state.text_chunks}
            usage_source = "stream_chunks"
        input_tokens = usage.get("prompt_tokens", 0) or 0
        output_tokens = usage.get("completion_tokens", 0) or 0
        total_tokens = usage.get("total_tokens", input_tokens + output_tokens)

        cost_usd = self._calculate_cost(input_tokens, output_tokens)

        finish_reason = (
            result["choices"][0].get("finish_reason") if result.get("choices") else None
        )

        logger.info(
            f"🤖 Custom model generation: {api_model_name} | "
            f"{input_tokens}+{output_tokens} tokens | ${cost_usd:.4f} | {response_time_ms}ms"
        )

        # NOTE: no base_url in metadata — response_metadata is embedded
        # verbatim in project exports and shared results.
        return self._create_response_dict(
            content=response_text,
            model=api_model_name,
            usage={
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": total_tokens,
            },
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "cost_usd": cost_usd,
                "provider": "Custom",
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                "refusal": derive_refusal(finish_reason),
                "error_type": None,
                "seed": requested_seed if self.supports_seed else None,
                "streamed": state.streamed,
                **({"usage_source": usage_source} if usage_source else {}),
                # Mirror the seed convention: record the reasoning knob that
                # was actually sent so runs are auditable/reproducible.
                **reasoning_sent,
                "created_at": end_time.isoformat(),
                **self.get_invocation_provenance(),
            },
            success=True,
            error=None,
            reasoning=reasoning,
        )

    @staticmethod
    def _timeout_message(
        elapsed_s: float, silence_s: float, total_s: float, state: "_StreamState"
    ) -> str:
        """Which limit a timed-out attempt hit, in words for the job record."""
        if elapsed_s >= total_s - 1:
            return (
                f"Custom model call timed out: the answer did not finish "
                f"within {total_s:.0f} s"
            )
        if not state.received:
            return (
                f"Custom model call timed out: the endpoint sent nothing "
                f"within {silence_s:.0f} s"
            )
        return (
            f"Custom model call timed out: the endpoint sent nothing "
            f"for {silence_s:.0f} s mid-answer"
        )

    async def _send(
        self,
        payload: Dict[str, Any],
        validated_ips: Any,
        silence_s: float,
        total_s: float,
        state: "_StreamState",
    ) -> Dict[str, Any]:
        """POST the request and read the answer into the shape of a
        non-streamed chat completion."""
        # SECURITY: bodies come from a user-controlled server. Every read
        # caps the DECOMPRESSED byte count (bounded_http), so a huge or
        # gzip-bomb body cannot exhaust the worker's memory.
        from bounded_http import (
            COMPLETION_MAX_BODY_BYTES,
            ERROR_BODY_MAX_BYTES,
            STREAM_MAX_BODY_BYTES,
            read_capped_json,
            read_capped_text,
        )
        from url_guard import pinned_connector

        # The body below is json.dumps(payload): record exactly that.
        record_request("Custom", "chat.completions", payload)

        # URL keeps the hostname (never the pinned IP) so TLS SNI + cert
        # verification stay correct; the connector routes it to the
        # validated IP.
        async with aiohttp.ClientSession(
            connector=pinned_connector(validated_ips)
        ) as session:
            async with session.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
                # sock_read bounds every wait for data (the response head
                # and each streamed chunk), total the whole answer.
                timeout=aiohttp.ClientTimeout(
                    total=total_s, sock_connect=silence_s, sock_read=silence_s
                ),
                allow_redirects=False,
            ) as response:
                if 300 <= response.status < 400:
                    # Following a redirect would bypass the pre-flight
                    # IP check — refuse instead.
                    raise Exception(
                        f"HTTP {response.status}: custom model endpoints must not redirect"
                    )
                # Error bodies are truncated (only the head is kept anyway),
                # so the status still decides retry vs. fail-fast.
                if response.status >= 400:
                    error_body = await read_capped_text(
                        response, ERROR_BODY_MAX_BYTES, truncate=True
                    )
                    message = f"HTTP {response.status}: {error_body[:500]}"
                    if response.status == 429 or response.status >= 500:
                        raise RetryableUpstreamError(
                            message, status=response.status
                        )
                    if (
                        response.status in (400, 422)
                        and "stream_options" in payload
                        and "stream_options" in error_body
                    ):
                        raise _StreamOptionsRejected(message)
                    raise Exception(message)
                state.received = True
                content_type = str(getattr(response, "content_type", "") or "")
                if "text/event-stream" in content_type.lower():
                    state.streamed = True
                    return await _read_event_stream(
                        response, STREAM_MAX_BODY_BYTES, state
                    )
                # An endpoint that ignores ``stream`` answers with one JSON
                # body. An oversized one raises ResponseTooLargeError: a
                # plain (non-retryable) exception with a generic message.
                return await read_capped_json(response, COMPLETION_MAX_BODY_BYTES)


    async def _generate_structured_async(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = "",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs,
    ) -> Dict[str, Any]:
        """Prompt-based structured output (schema injected, response
        validated) — arbitrary OpenAI-compatible servers cannot be assumed
        to support native json_schema mode."""
        import json

        api_model_name = self._resolve_model(model_name)

        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(
                f"🧪 E2E Test Mode: mock structured custom-model response for {api_model_name}"
            )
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
                model=api_model_name,
                usage={"prompt_tokens": 105, "completion_tokens": 52, "total_tokens": 157},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 110,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": kwargs.get("seed", 42) if self.supports_seed else None,
                    "structured_output": True,
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
            )

        try:
            format_instructions = f"""

## Output Format
You MUST respond with a valid JSON object matching this schema:
{json.dumps(json_schema, indent=2)}

Your response must be ONLY the JSON object, no other text before or after.
"""
            enhanced_system_prompt = system_prompt + format_instructions

            result = await self._generate_async(
                prompt=prompt,
                system_prompt=enhanced_system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs,
            )

            if result["success"]:
                validator = ResponseValidator(strict=True)
                validation_result = validator.validate_response(
                    result["content"],
                    json_schema,
                )

                if validation_result.valid and validation_result.data is not None:
                    result["content"] = json.dumps(validation_result.data, ensure_ascii=False)
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "valid"
                    result["metadata"]["schema_validated"] = True
                elif validation_result.extracted_json:
                    result["content"] = validation_result.extracted_json
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "extracted_only"
                    result["metadata"]["schema_validated"] = False
                    result["metadata"]["validation_errors"] = validation_result.errors
                    logger.warning(
                        f"Custom-model response extracted but not schema-valid: {validation_result.errors}"
                    )
                else:
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "invalid"
                    result["metadata"]["schema_validated"] = False
                    result["metadata"]["validation_errors"] = validation_result.errors
                    logger.warning(
                        f"Custom-model response not valid JSON: {validation_result.errors}"
                    )

            return result

        except Exception as e:
            return self._create_error_response(e, api_model_name, "Custom")

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs,
    ) -> Dict[str, Any]:
        """Sync entry point matching BaseAIService.generate (worker lane)."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_async(
                    prompt, system_prompt, model_name, max_tokens, temperature, **kwargs
                )
            )
        finally:
            loop.close()

    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = "",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs,
    ) -> Dict[str, Any]:
        """Sync entry point matching BaseAIService.generate_structured."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_structured_async(
                    prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs
                )
            )
        finally:
            loop.close()
