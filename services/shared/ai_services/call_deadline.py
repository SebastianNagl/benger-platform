"""How much time the running job has left for provider calls.

A Celery task has a soft time limit (``SoftTimeLimitExceeded`` is raised
inside it) and a hard one (the process is killed). A provider call that
starts, or is retried, when the remaining time cannot hold it only delays
the failure until the hard kill, and the job then ends without a record of
what happened. The worker sets a deadline for every task
(``worker_celery``, ``task_prerun``) a little before its soft limit; the
provider clients read it to cap one call and to skip a retry that would not
fit.

Outside a job (the API, scripts, tests) no deadline is set and
:func:`remaining_seconds` returns None: the clients then fall back to their
own fixed limits.

A deadline can carry the name of the limit it stands for (a grading on
submit: "the on-submit time limit", ``celery_queues.TASK_TIME_LIMIT_NAMES``),
so a call it cut off says which limit that was.

The streaming clients (custom OpenAI-compatible endpoints, the OpenAI API,
and the Anthropic, Google and Mistral SDKs through ``sdk_stream``) take both
of their limits from :func:`stream_time_limits`: one on silence (before the
first byte and between two chunks) and one on the whole answer.
"""

from __future__ import annotations

import contextvars
import time
from contextlib import contextmanager
from typing import Iterator, Optional, Tuple, Type

#: Seconds a job keeps after its provider calls, before its soft time limit,
#: to record its outcome.
JOB_WRAPUP_SECONDS = 30

#: Longest a whole streamed answer may take. Below the generation job's
#: 1,800 s Celery soft limit, which also has to cover the job's own work; the
#: job's deadline lowers it further when it is nearer.
MAX_STREAM_SECONDS = 1500
#: Shortest time a call is still started in. With less left before the job's
#: deadline the call fails at once with a timeout instead of being cut off.
MIN_CALL_SECONDS = 5
#: How a timeout message names a deadline set without a name of its own.
DEFAULT_LIMIT_NAME = "the job's time limit"


class CallTimeoutError(TimeoutError):
    """A provider call hit one of its time limits. The message says which,
    in words the job record and the UI can show."""


#: ``(monotonic deadline, name of the limit)``, or None without a deadline.
_deadline_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "ai_call_deadline", default=None
)


def set_deadline(
    seconds: Optional[float], limit_name: Optional[str] = None
) -> contextvars.Token:
    """Let calls run for at most ``seconds`` from now (None: no deadline).
    ``limit_name`` names the limit in timeout messages (default
    :data:`DEFAULT_LIMIT_NAME`). Returns the token for
    :func:`reset_deadline`."""
    if seconds is None:
        return _deadline_ctx.set(None)
    return _deadline_ctx.set(
        (time.monotonic() + float(seconds), limit_name or DEFAULT_LIMIT_NAME)
    )


def reset_deadline(token: contextvars.Token) -> None:
    try:
        _deadline_ctx.reset(token)
    except ValueError:
        # Reset from another Context (eager or thread pools): clearing is
        # equivalent here.
        _deadline_ctx.set(None)


@contextmanager
def call_deadline(
    seconds: Optional[float], limit_name: Optional[str] = None
) -> Iterator[None]:
    """Scope in which provider calls must finish within ``seconds``."""
    token = set_deadline(seconds, limit_name)
    try:
        yield
    finally:
        reset_deadline(token)


def remaining_seconds() -> Optional[float]:
    """Seconds left before the deadline (negative once it passed), or None
    when no deadline is set."""
    current = _deadline_ctx.get()
    if current is None:
        return None
    return current[0] - time.monotonic()


def deadline_limit_name() -> str:
    """The name of the limit the current deadline stands for."""
    current = _deadline_ctx.get()
    return current[1] if current is not None else DEFAULT_LIMIT_NAME


def seconds_before_soft_limit(soft_limit: object) -> Optional[float]:
    """The call budget of a job with this soft time limit: the limit less
    :data:`JOB_WRAPUP_SECONDS` (at least half the limit). None when the job
    has no limit."""
    if isinstance(soft_limit, bool) or not isinstance(soft_limit, (int, float)):
        return None
    if soft_limit <= 0:
        return None
    return max(soft_limit - JOB_WRAPUP_SECONDS, soft_limit / 2)


def stream_time_limits(
    silence_s: float,
    label: str,
    error: Type[CallTimeoutError] = CallTimeoutError,
) -> Tuple[float, float]:
    """(silence limit, limit of the whole answer) of one streamed attempt,
    in seconds. The whole answer gets :data:`MAX_STREAM_SECONDS`, or what is
    left before the running job's deadline when that is less; silence never
    gets more than the whole answer. With less than
    :data:`MIN_CALL_SECONDS` left, ``error`` is raised at once."""
    total = float(MAX_STREAM_SECONDS)
    remaining = remaining_seconds()
    if remaining is not None:
        if remaining < MIN_CALL_SECONDS:
            raise error(
                f"{label} call timed out: no time left for another call before "
                f"{deadline_limit_name()}"
            )
        total = min(total, remaining)
    return min(float(silence_s), total), total


def stream_timeout_message(
    label: str, elapsed_s: float, silence_s: float, total_s: float, received: bool
) -> str:
    """Which limit a timed-out streamed attempt hit, in words for the job
    record. ``received``: the response head had arrived.

    ``total_s`` below :data:`MAX_STREAM_SECONDS` came from the job's
    deadline (:func:`stream_time_limits`), so an answer cut off there ran
    into the job's limit, which the message names."""
    if elapsed_s >= total_s - 1:
        if total_s < MAX_STREAM_SECONDS:
            return (
                f"{label} call timed out: the call ran into {deadline_limit_name()} "
                f"({total_s:.0f} s) before the answer finished"
            )
        return f"{label} call timed out: the answer did not finish within {total_s:.0f} s"
    if not received:
        return f"{label} call timed out: the endpoint sent nothing within {silence_s:.0f} s"
    return f"{label} call timed out: the endpoint sent nothing for {silence_s:.0f} s mid-answer"
