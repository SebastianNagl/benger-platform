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
"""

from __future__ import annotations

import contextvars
import time
from contextlib import contextmanager
from typing import Iterator, Optional

#: Seconds a job keeps after its provider calls, before its soft time limit,
#: to record its outcome.
JOB_WRAPUP_SECONDS = 30

_deadline_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "ai_call_deadline", default=None
)


def set_deadline(seconds: Optional[float]) -> contextvars.Token:
    """Let calls run for at most ``seconds`` from now (None: no deadline).
    Returns the token for :func:`reset_deadline`."""
    deadline = None if seconds is None else time.monotonic() + float(seconds)
    return _deadline_ctx.set(deadline)


def reset_deadline(token: contextvars.Token) -> None:
    try:
        _deadline_ctx.reset(token)
    except ValueError:
        # Reset from another Context (eager or thread pools): clearing is
        # equivalent here.
        _deadline_ctx.set(None)


@contextmanager
def call_deadline(seconds: Optional[float]) -> Iterator[None]:
    """Scope in which provider calls must finish within ``seconds``."""
    token = set_deadline(seconds)
    try:
        yield
    finally:
        reset_deadline(token)


def remaining_seconds() -> Optional[float]:
    """Seconds left before the deadline (negative once it passed), or None
    when no deadline is set."""
    deadline = _deadline_ctx.get()
    if deadline is None:
        return None
    return deadline - time.monotonic()


def seconds_before_soft_limit(soft_limit: object) -> Optional[float]:
    """The call budget of a job with this soft time limit: the limit less
    :data:`JOB_WRAPUP_SECONDS` (at least half the limit). None when the job
    has no limit."""
    if isinstance(soft_limit, bool) or not isinstance(soft_limit, (int, float)):
        return None
    if soft_limit <= 0:
        return None
    return max(soft_limit - JOB_WRAPUP_SECONDS, soft_limit / 2)
