"""Reading a streamed answer from a provider SDK (Anthropic, Google, Mistral).

A long answer that is not streamed sends no byte until it is done, and a
gateway on the way cuts such a silent request off with HTTP 504 after a
minute or a few; the SDK's own read timeout ends it too (Mistral's after
300 s). These clients therefore stream every call, as the OpenAI and custom
OpenAI-compatible clients do (``openai_service``,
``openai_compatible_service``), under the same two limits
(``call_deadline.stream_time_limits``): one on silence, before the first
event and between two events, and one on the whole answer.

:func:`read_stream` opens the stream, hands each event to the caller and
turns a timeout into :class:`call_deadline.CallTimeoutError` naming the
limit it hit. Collecting the events into the answer stays with each
provider, which knows its event shapes.
"""

from __future__ import annotations

import time
from contextlib import ExitStack
from typing import Any, Callable, Optional

from .base_service import _http_status, is_timeout_error
from .call_deadline import CallTimeoutError, stream_time_limits, stream_timeout_message

#: Seconds a provider may stay silent: before the first event and between
#: two events. A reasoning model can think for minutes before its first
#: event; the same limit the OpenAI client uses. The whole answer is
#: bounded by ``call_deadline.MAX_STREAM_SECONDS`` and the running job's
#: deadline.
SILENCE_TIMEOUT_SECONDS = 600
#: Seconds a connection to the API may take.
CONNECT_TIMEOUT_SECONDS = 10.0


def read_stream(
    label: str,
    open_stream: Callable[[float, float], Any],
    on_event: Optional[Callable[[Any], None]] = None,
    finish: Optional[Callable[[Any], Any]] = None,
) -> Any:
    """Open a streamed call, read it to its end and return ``finish(stream)``
    (None without ``finish``).

    ``open_stream(silence_s, total_s)`` starts the call with the SDK's read
    timeout set to ``silence_s`` and returns the stream: an iterable of
    events, or a context manager that yields one (it is closed when reading
    ends). Every event goes to ``on_event``; after every event the whole
    answer is checked against ``total_s``. ``finish`` is called with the
    read stream while it is still open.

    A timeout, of the SDK client or of the whole answer, raises
    :class:`CallTimeoutError` naming the limit it hit; a gateway's 504
    keeps its status and is raised as it is.
    """
    silence_s, total_s = stream_time_limits(SILENCE_TIMEOUT_SECONDS, label)
    started = time.monotonic()
    received = False

    def _timed_out() -> CallTimeoutError:
        return CallTimeoutError(
            stream_timeout_message(
                label, time.monotonic() - started, silence_s, total_s, received
            )
        )

    try:
        with ExitStack() as stack:
            opened = open_stream(silence_s, total_s)
            if hasattr(opened, "__enter__"):
                stream = stack.enter_context(opened)
            else:
                stream = opened
                close = getattr(opened, "close", None)
                if callable(close):
                    stack.callback(close)
            for event in stream:
                received = True
                if on_event is not None:
                    on_event(event)
                if time.monotonic() - started > total_s:
                    raise _timed_out()
            return finish(stream) if finish is not None else None
    except CallTimeoutError:
        raise
    except Exception as exc:
        # The SDK's own timeout error, or the raw httpx ReadTimeout raised
        # while the events are read.
        if is_timeout_error(exc) and _http_status(exc) is None:
            raise _timed_out() from exc
        raise
