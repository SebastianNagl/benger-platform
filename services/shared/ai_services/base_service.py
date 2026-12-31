"""
Base AI Service class with common functionality for all AI service integrations.
"""

import asyncio
import functools
import importlib
import logging
import random
import re
import socket
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# Phase 6.6: academic-rigor metadata. Centralized helpers so each
# provider populates the four fields (seed/refusal/truncated/error_type)
# the same way and a researcher can compare runs across providers.
TRUNCATED_FINISH_REASONS = frozenset({
    "length",             # OpenAI chat / DeepInfra / Custom / Mistral / Grok
    "max_tokens",         # Anthropic
    "MAX_TOKENS",         # Google (genai SDK uppercases enum names), Cohere
    "max_output_tokens",  # OpenAI Responses API (incomplete_details.reason)
})


def require_model_name(model_name: Optional[str], provider: str) -> str:
    """``model_name``, or a ValueError when the caller named no model.

    The provider services used to fall back to a hard-coded model when the
    caller passed none, and those fallbacks went stale as providers retired
    the models (``claude-sonnet-4-20250514``, ``gemini-2.0-flash``,
    ``grok-3``). Every platform caller names the catalog model it runs, so a
    missing name is a caller bug: it fails here, not with a 404 from the
    provider for a model nobody chose.
    """
    if not model_name:
        raise ValueError(f"{provider}: model_name is required")
    return model_name


def effective_output_tokens(usage: Optional[Dict[str, Any]]) -> Optional[int]:
    """Tokens one call generated against its ``max_tokens``, reasoning included.

    Most providers count reasoning inside ``completion_tokens``. Gemini does
    not: its ``completion_tokens`` is ``candidates_token_count`` (the visible
    answer), while ``total_tokens`` also holds the thinking tokens that count
    against ``max_output_tokens``. The larger of ``completion_tokens`` and
    ``total_tokens - prompt_tokens`` is therefore the output of every
    provider. ``None`` when the usage carries no token counts.
    """
    if not isinstance(usage, dict):
        return None

    def _count(key: str) -> Optional[float]:
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return value

    completion = _count("completion_tokens")
    total, prompt = _count("total_tokens"), _count("prompt_tokens")
    candidates = [completion] if completion is not None else []
    if total is not None:
        candidates.append(total - (prompt or 0))
    if not candidates:
        return None
    return int(max(candidates))


def reached_token_limit(usage: Optional[Dict[str, Any]], max_tokens: Any) -> bool:
    """True if a call's output used up its whole ``max_tokens`` budget.

    Some providers report a normal stop when the budget ran out:
    DeepInfra's Qwen3.5-122B-A10B returned its unclosed reasoning as the
    answer with ``finish_reason="stop"`` at exactly ``max_tokens``. An
    output that reaches the limit is treated as cut off whatever the
    finish reason says.
    """
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, (int, float)):
        return False
    if max_tokens <= 0:
        return False
    output = effective_output_tokens(usage)
    return output is not None and output >= max_tokens


def derive_truncated(
    finish_reason: Optional[str],
    usage: Optional[Dict[str, Any]] = None,
    max_tokens: Any = None,
) -> bool:
    """True if the model stopped because it hit the output-token limit.

    The finish reason decides when it names the limit; with ``usage`` and
    ``max_tokens`` an output that reached ``max_tokens`` counts as well
    (``reached_token_limit``).
    """
    if finish_reason and finish_reason in TRUNCATED_FINISH_REASONS:
        return True
    return reached_token_limit(usage, max_tokens)


THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"


def split_leaked_reasoning(content: Any) -> Tuple[Any, Optional[str]]:
    """Split reasoning that leaked into an answer off it: ``(answer, leaked)``.

    A reasoning server's parser can pass the tail of the reasoning into the
    answer, followed by a stray ``</think>`` and then the real answer: vLLM
    did this to 17 Bienenelfe answers on ZJS Fälle (2026-12-13). A server
    that runs without a reasoning parser while the chat template opens
    ``<think>`` in the prompt returns the whole reasoning that way. Only a
    reasoning model writes ``</think>``, so a closing tag with no
    ``<think>`` before it marks such a leak.

    ``leaked`` is everything up to and including the last such stray closing
    tag (the last one before the first ``<think>``, if there is one);
    ``answer`` is the text after it, without leading whitespace. Without a
    stray closing tag the result is ``(content, None)``: an answer without
    tags, a balanced ``<think>...</think>`` pair and an unclosed ``<think>``
    (a cut-off answer, which ``derive_truncated`` flags) stay as they are.

    The generation worker applies it to the answers it stores
    (``llm_generation_service``) and ``scripts/move_leaked_reasoning.py``
    to answers stored before; provider responses, and so LLM-judge
    verdicts, are returned as the provider sent them.
    """
    if not isinstance(content, str) or THINK_CLOSE not in content:
        return content, None
    first_open = content.find(THINK_OPEN)
    end = len(content) if first_open < 0 else first_open
    close_at = content.rfind(THINK_CLOSE, 0, end)
    if close_at < 0:
        return content, None
    cut = close_at + len(THINK_CLOSE)
    return content[cut:].lstrip(), content[:cut]


def append_reasoning(reasoning: Optional[str], more: Optional[str]) -> Optional[str]:
    """``reasoning`` followed by ``more``, as ``reasoning.join_reasoning``
    joins blocks: NULs dropped (PostgreSQL text rejects them), each part
    stripped, a blank line between them; ``None`` when nothing is left."""
    parts = []
    for part in (reasoning, more):
        if isinstance(part, str):
            text = part.replace("\x00", "").strip()
            if text:
                parts.append(text)
    return "\n\n".join(parts) or None


# Content-policy / safety refusal finish_reasons. Conservative: only the
# documented content-filter signals, so a normal/length/stop response is never
# mislabelled a refusal. OpenAI + Anthropic expose a dedicated ``refusal`` field
# (handled in those services); Google uses a ``SAFETY`` finish_reason (handled in
# google_service). The OpenAI-compatible providers (Grok, DeepInfra) and Cohere
# only surface it via finish_reason, so derive_refusal maps those.
REFUSAL_FINISH_REASONS = frozenset({
    "content_filter",   # OpenAI-compatible (Grok / DeepInfra) content-policy block
    "ERROR_TOXIC",      # Cohere content-policy block
})


def derive_refusal(finish_reason: Optional[str]) -> bool:
    """True if the model DECLINED for content-policy/safety reasons.

    A refusal is distinct from a normal stop or a length truncation: no real
    answer was produced because a safety filter fired. For an academic benchmark
    this matters — a refusal silently scored as a real answer biases the result.
    """
    if not finish_reason:
        return False
    return finish_reason in REFUSAL_FINISH_REASONS


def classify_error_type(exc: BaseException) -> str:
    """Classify a provider-call exception into the error_type enum.

    Returns one of: ``rate_limit``, ``timeout``, ``auth``,
    ``content_filter``, ``context_length``, ``parse_error``, ``api_error``.

    The mapping is intentionally string-matching on the exception name +
    message so the same classifier works across SDKs (openai, anthropic,
    google.genai, cohere, mistralai, …) without pulling each SDK's
    exception types into this base module.
    """
    name = exc.__class__.__name__.lower()
    msg = str(exc).lower()

    # Rate limits
    if "ratelimit" in name or "rate_limit" in name:
        return "rate_limit"
    if "429" in msg or "rate limit" in msg or "rate_limit" in msg or "quota" in msg:
        return "rate_limit"

    # Timeouts
    if "timeout" in name or "timeout" in msg or "timed out" in msg:
        return "timeout"

    # Auth / permissions
    if "auth" in name or "permission" in name or "forbidden" in name:
        return "auth"
    if "401" in msg or "403" in msg or "unauthorized" in msg or "forbidden" in msg or "invalid api key" in msg:
        return "auth"

    # Content filter / safety
    if "contentfilter" in name or "content_filter" in name or "moderation" in name or "safety" in name:
        return "content_filter"
    if "content filter" in msg or "content policy" in msg or "safety" in msg or "blocked" in msg:
        return "content_filter"

    # Context length
    if "context" in msg and ("length" in msg or "window" in msg or "exceed" in msg):
        return "context_length"
    if "maximum context" in msg or "token limit" in msg:
        return "context_length"

    # JSON parse / structured output
    if "json" in name or "parse" in name or "validation" in name:
        return "parse_error"
    if "json" in msg or "could not parse" in msg or "validation" in msg:
        return "parse_error"

    return "api_error"


def continuation_turns(kwargs: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Conversation turns a caller asks to send after the first user prompt.

    ``generate(..., continuation=[{"role": "assistant", "content": ...},
    {"role": "user", "content": ...}])`` continues the conversation of the
    system prompt and the user prompt, which is how a format retry re-asks in
    the same conversation. Only ``user`` and ``assistant`` turns are kept;
    each provider maps the roles onto its own message format.
    """
    turns = kwargs.get("continuation") or []
    return [
        {"role": turn["role"], "content": turn.get("content") or ""}
        for turn in turns
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant")
    ]


class RetryableUpstreamError(Exception):
    """Transient upstream failure (HTTP 429/5xx). The async retry decorator
    backs off and re-attempts these; other exceptions fail fast."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


#: Celery's time-limit exceptions, matched by name so this module does not
#: import Celery (the API imports it too).
_JOB_TIME_LIMIT_NAMES = frozenset({"SoftTimeLimitExceeded", "TimeLimitExceeded"})


def is_job_time_limit(exc: BaseException) -> bool:
    """True when ``exc`` is the worker's time limit, not a provider failure.

    Celery raises ``SoftTimeLimitExceeded`` (an ``Exception`` subclass)
    inside whatever code runs when the job's soft limit passes, often a
    provider call. It must reach the job, which then records its outcome
    before the hard limit kills the process. Converted into an error
    response instead, the job carried on with its next attempt and died at
    the hard limit without a record.
    """
    return any(cls.__name__ in _JOB_TIME_LIMIT_NAMES for cls in type(exc).__mro__)


def _is_dns_resolution_error(exc: BaseException) -> bool:
    """True when ``exc`` is a failed host lookup: aiohttp's
    ClientConnectorDNSError, or any error whose ``os_error`` or cause chain
    holds a ``socket.gaierror`` (the OpenAI-style SDKs raise their connection
    error ``from`` the httpx error, so the chain reaches the gaierror)."""
    try:
        import aiohttp as _aiohttp

        if isinstance(exc, _aiohttp.ClientConnectorDNSError):
            return True
    except ImportError:  # pragma: no cover
        pass
    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, socket.gaierror):
            return True
        if isinstance(getattr(current, "os_error", None), socket.gaierror):
            return True
        current = current.__cause__ or current.__context__
    return False


def is_transient_upstream_error(exc: BaseException) -> bool:
    """Transient errors worth re-attempting: typed 429/5xx raises from our
    HTTP paths, timeouts, connection-layer failures and a response body cut
    off mid-transfer (aiohttp ``ClientPayloadError``). Everything else
    (auth, other 4xx, SSRF-guard rejections, bugs) fails fast.

    A host that does not resolve fails fast too: it is almost always a
    misconfigured endpoint, and backing off five times only delays the
    failure by minutes. The caller's own job-level retry still covers a
    resolver that was briefly down.

    This is the rule the DeepInfra / Custom endpoint retry decorator backs
    off on, with :func:`classify_retryable` as a veto. That classifier
    builds the uniform ``metadata.retryable`` flag of every provider on top
    of it."""
    if isinstance(exc, RetryableUpstreamError):
        return True
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    if _is_dns_resolution_error(exc):
        return False
    try:
        # Import the REAL aiohttp here: tests replace the DeepInfra module's
        # ``aiohttp`` binding with a fake, which isinstance() can't take.
        import aiohttp as _aiohttp

        if isinstance(exc, _aiohttp.ClientConnectionError):
            return True
        # A body cut mid-transfer ("Response payload is not completed": a
        # chunked stream or Content-Length body the endpoint or a proxy
        # closed early). It derives from ClientError, not from
        # ClientConnectionError, but a new attempt usually gets the whole
        # answer; the job's deadline still skips a retry that cannot fit.
        if isinstance(exc, _aiohttp.ClientPayloadError):
            return True
    except ImportError:  # pragma: no cover
        pass
    # Legacy substring fallback (untyped raise sites, foreign callers).
    msg = str(exc).lower()
    return "429" in msg or "rate limit" in msg or "too many requests" in msg


# Error codes that mark an exhausted quota or billing limit. The provider
# answers them with HTTP 429 like a plain rate limit, but waiting does not
# help: the account has to be topped up or its limit raised. OpenAI names it
# in the error code, and so do the OpenAI-compatible APIs behind DeepInfra and
# custom endpoints, whose error text keeps the response body. Anthropic and
# Cohere answer billing problems with a 4xx other than 429, which is
# non-retryable anyway. Google's RESOURCE_EXHAUSTED and Mistral's 429 carry no
# such code, and Grok's client drops the body, so there an exhausted quota
# cannot be told from a per-minute limit and stays retryable.
EXHAUSTED_QUOTA_MARKERS = ("insufficient_quota", "billing_hard_limit_reached")

# Statuses the official SDKs themselves retry: request timeout, conflict
# (lock contention) and rate limit; every 5xx is retryable as well.
RETRYABLE_HTTP_STATUSES = frozenset({408, 409, 429})

# Error types in the body of an Anthropic error event that a later attempt
# can get past. A stream that already opened with HTTP 200 reports a mid-stream
# failure only through this type, so the status says nothing about it.
RETRYABLE_PROVIDER_ERROR_TYPES = frozenset(
    {"overloaded_error", "api_error", "rate_limit_error", "timeout_error"}
)

_HTTP_STATUS_PREFIX = re.compile(r"\s*HTTP (\d{3})\b")


def _is_error_status(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 400 <= value <= 599


def _http_status(exc: BaseException) -> Optional[int]:
    """The HTTP error status an SDK or our own HTTP path attached to
    ``exc``: ``status_code`` (OpenAI, Anthropic, Mistral, Cohere, Grok),
    ``code`` (google.genai), ``status`` (RetryableUpstreamError, aiohttp),
    or the ``HTTP <status>:`` prefix of the plain errors the DeepInfra /
    Custom paths raise. Only 4xx and 5xx count: None when the error carries
    no such status, as an SDK error raised mid-stream from a 200 response."""
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if _is_error_status(value):
            return value
    match = _HTTP_STATUS_PREFIX.match(str(exc))
    if match and _is_error_status(int(match.group(1))):
        return int(match.group(1))
    return None


def _provider_error_type(exc: BaseException) -> Optional[str]:
    """The ``error.type`` of an Anthropic-style error body
    (``{"type": "error", "error": {"type": ...}}``), or None."""
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    error_type = error.get("type") if isinstance(error, dict) else None
    return error_type if isinstance(error_type, str) else None


def _is_exhausted_quota(exc: BaseException) -> bool:
    parts = [str(exc), str(getattr(exc, "code", "") or ""), str(getattr(exc, "body", "") or "")]
    text = " ".join(parts).lower()
    return any(marker in text for marker in EXHAUSTED_QUOTA_MARKERS)


def classify_retryable(exc: BaseException) -> bool:
    """Whether trying the same call again can succeed: the uniform
    ``metadata.retryable`` flag on every provider's error response.

    The rules, first match wins:

    * exhausted quota or billing limit (:data:`EXHAUSTED_QUOTA_MARKERS`)
      -> False, even though the provider sends it as HTTP 429;
    * a host that does not resolve -> False (misconfigured endpoint);
    * an HTTP error status -> True for 408, 409, 429 and 5xx, False for
      every other 4xx (invalid or missing key, unknown model 404, bad
      request, content filter, context length);
    * no error status, but an error body whose ``error.type`` is in
      :data:`RETRYABLE_PROVIDER_ERROR_TYPES` -> True (an Anthropic stream
      that fails after HTTP 200, e.g. a mid-stream ``overloaded_error``);
    * a timeout, a connection failure, a dropped HTTP stream (httpx
      ``NetworkError`` such as ``ReadError``, or ``RemoteProtocolError``,
      raised raw when a stream breaks after HTTP 200; aiohttp's
      ``ClientPayloadError`` for a body cut mid-transfer) or a
      :class:`RetryableUpstreamError` -> True;
    * no status: the :func:`classify_error_type` class decides, True for
      ``rate_limit``, ``timeout`` and ``parse_error`` (a fresh sample can
      return valid JSON), False for the rest.

    Everything else fails fast, including a missing API key (the services
    raise a plain ValueError), the url_guard rejection of an unreachable or
    private host (``url_guard.UNREACHABLE_HOST_MESSAGE``) and our own bugs.

    Every provider's retry decorator consults it too: the decorator backs
    off only on an error that both its own rule matches and this function
    deems retryable, so an exhausted quota fails on the first attempt.
    """
    if _is_exhausted_quota(exc):
        return False
    if _is_dns_resolution_error(exc):
        return False
    status = _http_status(exc)
    if status is not None:
        return status in RETRYABLE_HTTP_STATUSES or status >= 500
    if _provider_error_type(exc) in RETRYABLE_PROVIDER_ERROR_TYPES:
        return True
    if is_transient_upstream_error(exc):
        return True
    names = [cls.__name__.lower() for cls in type(exc).__mro__]
    if any(
        "timeout" in n or "connection" in n or n in ("networkerror", "remoteprotocolerror")
        for n in names
    ):
        return True
    return classify_error_type(exc) in ("rate_limit", "timeout", "parse_error")


#: Retries a timed-out attempt gets, whatever ``max_retries`` allows. A call
#: that timed out once usually times out again (the model is too slow for the
#: limit, the endpoint hangs, or a gateway cuts long requests off), and every
#: further try costs the whole timeout: five retries of a 300 s timeout burned
#: a generation job's entire 30-minute time limit before it could report
#: anything.
MAX_TIMEOUT_RETRIES = 1

#: Gateway and request timeouts: the attempt waited out a limit on the way.
TIMEOUT_HTTP_STATUSES = frozenset({408, 504})


@functools.lru_cache(maxsize=None)
def _timeout_classes() -> tuple:
    """The timeout exceptions the clients raise: ``TimeoutError`` and
    ``asyncio.TimeoutError`` (aiohttp's derive from it), the OpenAI and
    Anthropic SDKs' ``APITimeoutError``, and httpx's ``TimeoutException``
    (``ReadTimeout``, ``ConnectTimeout``, ``WriteTimeout``, ``PoolTimeout``),
    of each library that is installed."""
    classes = [asyncio.TimeoutError, TimeoutError]
    for module_name, name in (
        ("openai", "APITimeoutError"),
        ("anthropic", "APITimeoutError"),
        ("httpx", "TimeoutException"),
        ("httpx2", "TimeoutException"),
    ):
        try:
            classes.append(getattr(importlib.import_module(module_name), name))
        except (ImportError, AttributeError):
            pass
    return tuple(classes)


def is_timeout_error(exc: BaseException) -> bool:
    """Whether ``exc`` ended an attempt that waited out a time limit: a read,
    connect or total timeout of a client (:func:`_timeout_classes`) or a
    gateway's HTTP 504 or 408."""
    return isinstance(exc, _timeout_classes()) or _http_status(exc) in TIMEOUT_HTTP_STATUSES


def is_transient_provider_error(exc: BaseException) -> bool:
    """:func:`is_transient_upstream_error` widened to the SDK clients'
    errors: an HTTP 408, 409, 429 or 5xx status, a timeout, or a dropped
    connection (``APIConnectionError``, httpx ``NetworkError``,
    ``RemoteProtocolError``). The retry rule of the OpenAI client, whose
    SDK no longer retries on its own."""
    if is_transient_upstream_error(exc) or is_timeout_error(exc):
        return True
    status = _http_status(exc)
    if status is not None:
        return status in RETRYABLE_HTTP_STATUSES or status >= 500
    names = [cls.__name__.lower() for cls in type(exc).__mro__]
    return any(
        "connection" in n or n in ("networkerror", "remoteprotocolerror") for n in names
    )


class RetryLoop:
    """The retry rule of the provider retry decorators, one instance per
    decorated call.

    A failed attempt is tried again when ``transient`` matches its error and
    :func:`classify_retryable` agrees (an exhausted quota sent as HTTP 429
    fails at once), up to ``max_retries`` times with exponential backoff. A
    timeout (:func:`is_timeout_error`) is retried at most
    :data:`MAX_TIMEOUT_RETRIES` times; with ``max_other_retries`` set, every
    error other than a rate limit (HTTP 429) shares that many retries in
    total. No error is retried when the job's deadline (``call_deadline``)
    cannot hold the backoff plus another attempt as long as the failed one.
    An error that ends the loop for one of these reasons is stamped
    ``_retry_stop_reason`` (its error response then says it is not
    retryable, see ``_create_error_response``); every error that ends the
    loop is stamped ``_retry_history``.
    """

    def __init__(
        self,
        transient,
        max_retries: int,
        base_delay: float,
        max_delay: float,
        exponential_base: float,
        jitter: bool,
        max_other_retries: Optional[int] = None,
    ) -> None:
        self.transient = transient
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.exponential_base = exponential_base
        self.jitter = jitter
        #: One entry per failed attempt (the Phase 6.2 audit trail).
        self.history: list = []
        self.retries = 0
        self.timeout_retries = 0
        self.max_other_retries = max_other_retries
        self.other_retries = 0

    def next_delay(
        self, exc: Exception, latency_s: float, service: Any = None
    ) -> Optional[float]:
        """Record the failed attempt that raised ``exc`` after
        ``latency_s`` seconds. Returns the backoff before the next attempt,
        or None when ``exc`` is to be raised. ``service`` (the decorated
        method's ``self``) scrubs the error text it records."""
        from .call_deadline import remaining_seconds

        error_str = str(exc).lower()
        is_rate_limit = (
            "429" in error_str
            or "rate limit" in error_str
            or "too many requests" in error_str
        )
        retryable = self.transient(exc) and classify_retryable(exc)
        delay = min(
            self.base_delay * (self.exponential_base ** self.retries), self.max_delay
        )
        if self.jitter:
            delay = delay * (0.5 + random.random())
        timed_out = is_timeout_error(exc)
        timeouts_spent = timed_out and self.timeout_retries >= MAX_TIMEOUT_RETRIES
        status = _http_status(exc)
        other_error = (
            status != 429 if status is not None
            else classify_error_type(exc) != "rate_limit"
        )
        others_spent = (
            other_error
            and self.max_other_retries is not None
            and self.other_retries >= self.max_other_retries
        )
        remaining = remaining_seconds()
        will_retry = (
            retryable
            and self.retries < self.max_retries
            and not timeouts_spent
            and not others_spent
            # Another attempt like this one has to fit in what is left of
            # the job.
            and (remaining is None or remaining > delay + latency_s)
        )
        # Scrub BEFORE truncating so a cut-off endpoint host can't survive
        # the provider's sanitizer.
        error_text = str(exc) or type(exc).__name__
        if hasattr(service, "_sanitize_error_text"):
            error_text = service._sanitize_error_text(error_text)
        self.history.append({
            "attempt": self.retries + 1,
            "error": error_text[:200],
            "is_rate_limit": is_rate_limit,
            "retryable": retryable,
            "latency_ms": int(latency_s * 1000),
            "retried": will_retry,
        })

        if not will_retry:
            exc._retry_history = list(self.history)
            if retryable and self.retries < self.max_retries:
                # Retryable, but this call spent its chance: it timed out
                # again, it already had its one retry for an error other
                # than a rate limit, or the job has no time for another
                # try. The error
                # response then tells callers with their own retry loop
                # (generation chains, judges, sheet generation) not to call
                # again.
                exc._retry_stop_reason = (
                    "timeout_retried" if timeouts_spent
                    else "transient_retried" if others_spent
                    else "job_deadline"
                )
            return None

        if timed_out:
            self.timeout_retries += 1
        if other_error:
            self.other_retries += 1
        # Name the cause: the exception class, the HTTP status when the
        # error carries one, and the scrubbed message, so a retry storm says
        # why.
        logger.warning(
            f"⏳ Transient upstream error ({type(exc).__name__}"
            f"{f', HTTP {status}' if status is not None else ''}): "
            f"{error_text[:200]}; retry {self.retries + 1}/{self.max_retries} in {delay:.1f}s"
        )
        self.retries += 1
        return delay


def _sleep(seconds: float) -> None:
    """The backoff between two attempts of :func:`retry_provider_call`; a
    seam tests replace."""
    time.sleep(seconds)


def retry_provider_call(
    transient=is_transient_provider_error,
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True,
):
    """Retry a failed SDK provider call (Anthropic, Google, Mistral) under
    :class:`RetryLoop`'s rule, the one the OpenAI client follows: a rate
    limit (HTTP 429) is retried up to ``max_retries`` times, every other
    transient error (``transient``), a gateway's 504 or a timeout among
    them, once at most in total; no retry starts that the job's deadline
    cannot hold, and an exhausted quota fails at once. The SDK clients do
    not retry on their own, so a call is never retried twice over. The
    worker's time limit (``SoftTimeLimitExceeded``) is raised on to the job
    at once.

    Each failed attempt is recorded in :data:`_retry_history_ctx`, so the
    wrapped attempt's response carries the audit trail and an error
    response built after the decorator unwound reads it from the exception
    (:meth:`BaseAIService._error_response_with_history`).
    """

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            loop = RetryLoop(
                transient,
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


class BaseAIService(ABC):
    """
    Abstract base class for AI service integrations.
    Provides common functionality and interface for all AI services.
    """

    #: Provider key (``provider_capabilities``) whose catalog prices
    #: ``_create_response_dict`` uses for an answer the service did not price
    #: itself (``metadata.cost_usd``); ``None`` leaves such answers unpriced
    #: (custom models price themselves from their own row).
    COST_PROVIDER: Optional[str] = None

    #: Whether ``generate`` takes ``tools`` for a tool-calling turn (see
    #: ``tool_calls``). A provider service that sets it maps the tools, the
    #: tool choice and the tool turns of ``continuation`` onto its API and
    #: answers with ``tool_calls`` and ``assistant_turn``.
    SUPPORTS_TOOL_CALLS = False

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize the AI service with an API key.

        Args:
            api_key: API key for the service (optional, can be set via environment)
        """
        self.api_key = api_key
        self.client = None
        self._initialize_client()

    @abstractmethod
    def _initialize_client(self):
        """Initialize the service client."""

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response from the AI service.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: Model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional service-specific parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """

    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response from the AI service.

        Uses native structured output APIs when available (OpenAI JSON mode,
        Anthropic tool_use, Google JSON mode), falling back to prompt-based
        instructions for providers without native support.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: Model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional service-specific parameters

        Returns:
            Dict with response data. The 'content' field will be a JSON string
            matching the provided schema (when generation is successful).
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement generate_structured()"
        )

    def supports_tool_calls(self) -> bool:
        """Whether this service can make tool calls (see ``tool_calls``)."""
        return bool(self.SUPPORTS_TOOL_CALLS)

    def _tool_turn_preflight(
        self, model_name: Any, max_tokens: Any, temperature: Any, kwargs: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Check the tool request of a ``generate`` call before it is sent.

        A call without ``tools`` passes (None). A malformed tool request
        raises ValueError (the caller's bug). In test
        mode (``E2E_TEST_MODE``) a tool-calling turn returns its canned
        reply (``tool_calls.canned_response``), so every provider's
        ``generate`` returns it before its own mock.
        """
        from . import tool_calls

        request = tool_calls.tool_request(kwargs)
        if request is None:
            return None
        if tool_calls.is_test_mode():
            return tool_calls.canned_response(
                self, request, model_name, max_tokens, temperature
            )
        return None

    def get_invocation_provenance(self) -> Dict[str, Any]:
        """Phase 6.2 + 6.5: standard audit fields every provider's
        ``response_metadata`` should include so a researcher exporting a
        Generation row can always tell:

        * which retry attempts (if any) preceded the successful call
        * which API key was used (org's vs. user's, fallback path, etc.)
        * which provider name + which user / org context was billed

        Provider services call this helper from their metadata-building
        blocks. The user_aware_ai_service factory stamps the
        ``_key_resolution_route`` / ``_provider_name`` /
        ``_invocation_user_id`` / ``_invocation_organization_id``
        attributes on each freshly-created service instance — direct
        callers (E2E mocks, scripts) get ``None`` values.

        Retry attempts come from a thread-safe contextvar populated by
        the per-provider retry decorator (see :data:`_retry_history_ctx`
        and :func:`get_retry_history_snapshot` above).
        """
        attempts = get_retry_history_snapshot()
        return {
            "retry_attempts": attempts,
            "retry_count": len(attempts),
            "provider_route": getattr(self, "_key_resolution_route", None),
            "provider_name": getattr(self, "_provider_name", None),
            "billed_user_id": getattr(self, "_invocation_user_id", None),
            "billed_organization_id": getattr(
                self, "_invocation_organization_id", None
            ),
        }

    def _create_response_dict(
        self,
        content: str,
        model: str,
        usage: Dict[str, int],
        success: bool = True,
        error: str = None,
        reasoning: Optional[str] = None,
        **additional_data
    ) -> Dict[str, Any]:
        """
        Create a standardized response dictionary.

        Args:
            content: Generated content
            model: Model used
            usage: Token usage statistics
            success: Whether generation was successful
            error: Error message if failed
            reasoning: Reasoning text the provider returned beside the
                answer (see ``ai_services.reasoning``); ``None`` when it
                returned none. Kept apart from ``content``: it is stored
                as research data and never parsed or scored.
            **additional_data: Additional data to include

        Returns:
            Standardized response dictionary
        """
        response = {
            "content": content,
            "reasoning": reasoning,
            "model": model,
            "usage": usage,
            "metadata": {
                "service": self.__class__.__name__.replace("Service", ""),
                "timestamp": datetime.now().isoformat(),
                "created_at": datetime.now().isoformat(),
            },
            "success": success,
        }

        if error:
            response["error"] = error

        # Add any additional data
        response.update(additional_data)

        # Each provider sets ``truncated`` from its finish reason; this adds
        # the output that used up ``max_tokens`` under a normal stop
        # (``derive_truncated`` with the call's usage and limit).
        metadata = response.get("metadata")
        # A provider service that prices nothing itself gets the catalog's
        # price of the call, so every answer records what it cost.
        if (
            success
            and self.COST_PROVIDER
            and isinstance(metadata, dict)
            and "cost_usd" not in metadata
        ):
            from .provider_capabilities import usage_cost

            metadata["cost_usd"] = usage_cost(
                self.COST_PROVIDER,
                model,
                usage,
                batch=metadata.get("execution_mode") == "batch",
            ) or 0.0
        if (
            isinstance(metadata, dict)
            and not metadata.get("truncated")
            and derive_truncated(
                metadata.get("finish_reason"), usage, metadata.get("max_tokens")
            )
        ):
            metadata["truncated"] = True

        return response

    def _create_error_response(
        self,
        error: Exception,
        model: str,
        service_name: str = None
    ) -> Dict[str, Any]:
        """
        Create a standardized error response.

        Args:
            error: Exception that occurred
            model: Model that was attempted
            service_name: Name of the service (optional)

        Returns:
            Error response dictionary
        """
        if is_job_time_limit(error):
            # The job's time limit is no provider failure: every provider's
            # error path ends here, so this is where it is let through to
            # the job instead of being turned into an error response.
            raise error
        service_name = service_name or self.__class__.__name__.replace("Service", "")
        # Classify on the ORIGINAL exception (name/message signals intact),
        # then scrub the persisted text via the provider hook.
        error_str = self._sanitize_error_text(str(error))
        if not error_str.strip():
            # An exception without a message (an aiohttp or asyncio timeout)
            # was recorded as "Unknown AI service error"; say what it was.
            error_str = (
                f"{service_name} call timed out"
                if is_timeout_error(error)
                else f"{service_name} call failed ({type(error).__name__})"
            )
        error_type = classify_error_type(error)

        logger.error(f"❌ {service_name} API Error ({error_type}): {error_str}")

        response = self._create_response_dict(
            content="",
            model=model,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            success=False,
            error=error_str,
        )
        # Phase 6.6: academic-rigor — every failed call also surfaces
        # the four standard fields so downstream persistence sees a
        # consistent shape on success and failure.
        response["metadata"]["error_type"] = error_type
        # Whether the same call can succeed when tried again (see
        # classify_retryable). Callers that repeat a failed generation read
        # this flag instead of guessing from error_type or the message.
        response["metadata"]["retryable"] = classify_retryable(error)
        # A retry decorator that stopped early on a retryable error (the call
        # timed out again, or the job has no time left for another try)
        # already spent the retry a caller would make: calling again would
        # only repeat the wait. See async_retry_with_exponential_backoff.
        stop_reason = getattr(error, "_retry_stop_reason", None)
        if stop_reason and response["metadata"]["retryable"]:
            response["metadata"]["retryable"] = False
            response["metadata"]["retry_stop_reason"] = stop_reason
        response["metadata"]["finish_reason"] = None
        response["metadata"]["truncated"] = False
        response["metadata"]["refusal"] = False
        response["metadata"]["seed"] = None
        # Surface retry + provenance on the error path too — usually the
        # most interesting case for a researcher (which retry exhausted).
        response["metadata"].update(self.get_invocation_provenance())
        return response

    def _sanitize_error_text(self, text: str) -> str:
        """Hook: providers may scrub endpoint identifiers from persisted
        error text (``response['error']`` lands in ``generations.error_message``,
        which is exportable). Default: identity — official providers keep
        their errors verbatim."""
        return text

    def _error_response_with_history(
        self,
        error: Exception,
        model: str,
        service_name: str = None,
    ) -> Dict[str, Any]:
        """Build the standard error dict AFTER the retry decorator unwound:
        re-seed the contextvar from the trail the decorator stamped on the
        exception so retry provenance survives its reset."""
        token = _retry_history_ctx.set(
            list(getattr(error, "_retry_history", []) or [])
        )
        try:
            return self._create_error_response(error, model, service_name)
        finally:
            try:
                _retry_history_ctx.reset(token)
            except ValueError:
                # The set() above ran in a different Context than this
                # finally (provider SDKs hop threads/asyncio contexts on
                # error paths). reset() then raises "Token was created in a
                # different Context", masking the ORIGINAL error and killing
                # the caller. Clearing directly is equivalent here.
                _retry_history_ctx.set(None)


# ----------------------------------------------------------------
# Phase 6.2: Per-call retry history (academic-rigor audit trail)
# ----------------------------------------------------------------
#
# All provider services use a `retry_with_exponential_backoff` decorator
# (one copy each in openai_service / cohere_service / deepinfra_service; the
# Anthropic, Google and Mistral ones delegate to retry_provider_call). Each
# decorator pushes attempt records into the contextvar below; each
# generate() reads it back when
# building response_metadata so consumers see exactly which rate-limit
# failures preceded a successful response. Empty when the call succeeded
# on the first attempt.
import contextvars

_retry_history_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "ai_service_retry_history", default=None
)


def get_retry_history_snapshot() -> list:
    """Snapshot of retry attempts that preceded the current call.

    Returns a *copy* so callers can persist it without depending on the
    contextvar lifecycle (the decorator resets it after the call returns).
    Empty list if no decorator is active (direct calls from tests, etc.).
    """
    history = _retry_history_ctx.get()
    return list(history) if history else []
