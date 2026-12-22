"""Let long-lived streams end when the API server shuts down.

On SIGTERM uvicorn stops accepting connections and then waits for every open
response to finish (``--timeout-graceful-shutdown`` bounds that wait; after it
uvicorn cancels what is left and runs the lifespan shutdown). A
server-sent-event stream never finishes on its own, so before this module the
notification stream every open tab holds kept each replaced api pod alive
until the kubelet SIGKILLed it at the end of its grace period: two minutes of
memory and database connections, and the lifespan shutdown (the API usage
writer's flush) never ran.

The streams check :func:`is_shutting_down` while they wait, send
:func:`retry_frame` and return, so the browser reconnects (to a pod that is
not shutting down) about a second later.

How the shutdown is detected: uvicorn's SIGTERM handler sets
``Server.should_exit``. sse-starlette, imported by the evaluation stream,
patches ``Server.handle_exit`` to also set ``AppStatus.should_exit``, but only
when it is imported before uvicorn installs its handler; under ``--workers``
the app (and so sse-starlette) is imported after it. The installed SIGTERM
handler is the bound ``Server.handle_exit`` of the running server, so its
``__self__.should_exit`` is read as well, the same fallback sse-starlette
uses for its own streams.
"""

from __future__ import annotations

import asyncio
import signal

from sse_starlette.sse import AppStatus

# How often a waiting stream looks at the shutdown flag. A stream answers a
# shutdown within this time; the check itself is two attribute reads.
POLL_SECONDS = 1.0

# Reconnection delay the streams hand the browser on shutdown (the SSE
# `retry` field). A replacement pod is ready by then: a rollout starts the
# new pod before it stops an old one.
RETRY_MS = 1000


def is_shutting_down() -> bool:
    """Whether the uvicorn server running this process received SIGTERM/SIGINT."""
    if AppStatus.should_exit:
        return True
    try:
        handler = signal.getsignal(signal.SIGTERM)
    except (ValueError, OSError):  # pragma: no cover - no signal support
        return False
    server = getattr(handler, "__self__", None)
    return bool(getattr(server, "should_exit", False))


def retry_frame() -> str:
    """The SSE frame a stream sends before it ends because of a shutdown."""
    return f"retry: {RETRY_MS}\n: server restarting, reconnect\n\n"


async def wait_unless_shutdown(event: asyncio.Event, timeout: float) -> None:
    """Wait until ``event`` is set or ``timeout`` seconds pass, returning
    early (within :data:`POLL_SECONDS`) once the server is shutting down."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not is_shutting_down():
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        try:
            await asyncio.wait_for(event.wait(), min(remaining, POLL_SECONDS))
            return
        except asyncio.TimeoutError:
            continue
