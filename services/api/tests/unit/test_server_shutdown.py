"""Server-sent-event streams end when the API server shuts down.

uvicorn waits for every open response before its lifespan shutdown runs, and
an SSE stream never finishes by itself: each replaced api pod hung until the
kubelet SIGKILLed it, with the API usage writer's buffer lost. Both streams
(``/api/notifications/stream`` and ``/api/evaluations/stream/{id}``) now watch
``services.server_shutdown`` and end with an SSE ``retry`` hint.

The shutdown signal is faked the two ways uvicorn delivers it: sse-starlette's
``AppStatus.should_exit`` and the ``should_exit`` flag of the server whose
bound ``handle_exit`` is the installed SIGTERM handler.
"""

import asyncio
import signal
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import AppStatus, ServerSentEvent

from services import server_shutdown


@pytest.fixture(autouse=True)
def _not_shutting_down(monkeypatch):
    monkeypatch.setattr(AppStatus, "should_exit", False)
    monkeypatch.setattr(server_shutdown, "POLL_SECONDS", 0.01)


class _FakeServer:
    def __init__(self):
        self.should_exit = False

    def handle_exit(self, sig, frame):  # pragma: no cover - never delivered
        self.should_exit = True


@pytest.fixture
def uvicorn_server():
    """A fake uvicorn server whose handle_exit is the SIGTERM handler, as
    under ``uvicorn --workers`` where sse-starlette's patch comes too late."""
    server = _FakeServer()
    previous = signal.signal(signal.SIGTERM, server.handle_exit)
    try:
        yield server
    finally:
        signal.signal(signal.SIGTERM, previous)


class TestIsShuttingDown:
    def test_false_while_serving(self, uvicorn_server):
        assert server_shutdown.is_shutting_down() is False

    def test_sse_starlette_flag(self, monkeypatch):
        monkeypatch.setattr(AppStatus, "should_exit", True)
        assert server_shutdown.is_shutting_down() is True

    def test_flag_of_the_server_behind_the_sigterm_handler(self, uvicorn_server):
        uvicorn_server.should_exit = True
        assert server_shutdown.is_shutting_down() is True

    def test_plain_sigterm_handler(self):
        previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
        try:
            assert server_shutdown.is_shutting_down() is False
        finally:
            signal.signal(signal.SIGTERM, previous)


class TestWaitUnlessShutdown:
    async def test_returns_when_the_event_is_set(self):
        event = asyncio.Event()
        asyncio.get_running_loop().call_later(0.02, event.set)
        await asyncio.wait_for(server_shutdown.wait_unless_shutdown(event, 5), 1)
        assert event.is_set()

    async def test_returns_at_the_timeout(self):
        loop = asyncio.get_running_loop()
        started = loop.time()
        await server_shutdown.wait_unless_shutdown(asyncio.Event(), 0.05)
        assert 0.04 <= loop.time() - started < 1

    async def test_returns_early_on_shutdown(self, monkeypatch):
        loop = asyncio.get_running_loop()
        loop.call_later(0.03, setattr, AppStatus, "should_exit", True)
        started = loop.time()
        await asyncio.wait_for(
            server_shutdown.wait_unless_shutdown(asyncio.Event(), 30), 1
        )
        assert loop.time() - started < 1


def test_retry_frame_is_one_sse_event_with_a_retry_field():
    frame = server_shutdown.retry_frame()
    assert frame.startswith(f"retry: {server_shutdown.RETRY_MS}\n")
    assert frame.endswith("\n\n") and frame.count("\n\n") == 1
    # No data line: EventSource dispatches nothing, it only learns the delay.
    assert "data:" not in frame


class TestNotificationStream:
    """The notification stream every open tab holds."""

    async def _open(self):
        from routers import notifications

        request = Mock()
        request.is_disconnected = AsyncMock(return_value=False)
        with patch.object(notifications, "release_db_sessions", AsyncMock()):
            response = await notifications.notification_stream(
                request, current_user=Mock(id="user-1"), db=Mock()
            )
        return response.body_iterator

    @pytest.fixture(autouse=True)
    def _no_database(self):
        from routers import notifications

        with patch.object(notifications, "get_db", side_effect=lambda: iter([Mock()])), patch.object(
            notifications, "_stream_start", return_value=(0, None, None)
        ), patch.object(notifications, "_rows_after", return_value=[]), patch.object(
            notifications.notification_hub, "_client_factory", lambda: None
        ):
            yield

    async def test_an_idle_stream_ends_with_a_retry_hint_on_shutdown(self):
        body = await self._open()
        frames = [await body.__anext__(), await body.__anext__()]
        assert '"connected"' in frames[0] and '"unread_count"' in frames[1]

        # The stream now waits (20 s keepalive, 30 s backstop read). A
        # shutdown must end it within the poll interval, not after them.
        asyncio.get_running_loop().call_later(0.05, setattr, AppStatus, "should_exit", True)
        rest = []

        async def drain():
            async for frame in body:
                rest.append(frame)

        await asyncio.wait_for(drain(), 2)
        assert rest == [server_shutdown.retry_frame()]

    async def test_a_stream_opened_during_shutdown_ends_at_once(self, uvicorn_server):
        uvicorn_server.should_exit = True
        body = await self._open()
        frames = [frame async for frame in body]
        assert '"connected"' in frames[0]
        assert frames[1:] == [server_shutdown.retry_frame()]


class TestEvaluationStream:
    """The immediate-evaluation status stream (sse-starlette)."""

    @pytest.fixture(autouse=True)
    def _running_evaluation(self):
        from routers.evaluations import status as status_module

        evaluation = Mock(status="running", samples_evaluated=1, error_message=None, project_id="p1")
        self.db = MagicMock(spec=AsyncSession)
        self.db.execute = AsyncMock(
            return_value=Mock(scalar_one_or_none=Mock(return_value=evaluation))
        )
        self.db.close = AsyncMock()

        with patch.object(
            status_module, "check_project_accessible_async", AsyncMock(return_value=True)
        ):
            yield

    async def _open(self):
        from routers.evaluations import status as status_module

        response = await status_module.stream_evaluation_status(
            evaluation_id="eval-1", current_user=Mock(id="user-1"), db=self.db
        )
        body = response.body_iterator
        first = await body.__anext__()
        assert first["event"] == "status"
        return response, body

    async def test_hands_the_shutdown_grace_to_its_generator(self):
        response, _body = await self._open()
        # sse-starlette sets this event on shutdown and waits this long for
        # the generator to return before cancelling it.
        assert response._shutdown_event is not None
        assert 0 < response._shutdown_grace_period < 15

    async def test_ends_with_a_retry_hint_when_sse_starlette_signals_shutdown(self):
        response, body = await self._open()
        asyncio.get_running_loop().call_later(0.05, response._shutdown_event.set)
        rest = await asyncio.wait_for(_collect(body), 2)
        assert len(rest) == 1
        assert isinstance(rest[0], ServerSentEvent)
        assert rest[0].retry == server_shutdown.RETRY_MS
        assert rest[0].data is None

    async def test_ends_when_uvicorn_shuts_down(self, uvicorn_server):
        _response, body = await self._open()
        uvicorn_server.should_exit = True
        rest = await asyncio.wait_for(_collect(body), 3)
        assert [type(e) for e in rest] == [ServerSentEvent]
        assert rest[0].retry == server_shutdown.RETRY_MS


async def _collect(body):
    return [item async for item in body]
