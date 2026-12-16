"""What an open notification stream delivers, end to end.

These tests pin the stream's observable behaviour, independent of how it
learns about new rows: they open ``GET /api/notifications/stream`` for a real
user, create notifications the way the application does
(``NotificationService.create_notification``, committed through the same
session factory the stream reads with) and compare the SSE frames with the
stored rows. Nothing here patches the stream's waiting, so the frames must
arrive as they would for a browser tab.

Redis is the suite's fakeredis, shared between the publishing (sync) client
and the notification hub's (async) subscription, so announcements travel the
same path as in production.

Rows are committed for real (the stream reads through its own sessions, which
cannot see a test's SAVEPOINT), so every test removes its user, and with it
the user's notifications, at the end.
"""

import asyncio
import json
import uuid
from typing import Callable, Dict, List
from unittest.mock import AsyncMock, Mock, patch

import fakeredis
import pytest
from sqlalchemy import event

import database
from models import Notification, NotificationType, User
from notification_events import publish_new_notifications

pytestmark = pytest.mark.integration

# How long a test waits for a frame. Generous on purpose: it bounds a wait,
# it does not measure latency.
FRAME_TIMEOUT_S = 10.0


def _create_user() -> str:
    user_id = f"stream-{uuid.uuid4()}"
    with database.SessionLocal() as db:
        db.add(
            User(
                id=user_id,
                username=f"{user_id}@example.com",
                email=f"{user_id}@example.com",
                name="Stream Test",
                is_active=True,
                email_verified=True,
            )
        )
        db.commit()
    return user_id


def _delete_users(*user_ids: str) -> None:
    with database.SessionLocal() as db:
        db.query(Notification).filter(Notification.user_id.in_(user_ids)).delete(
            synchronize_session=False
        )
        db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.commit()


@pytest.fixture
def stream_users(test_db):
    """Two committed users; ``test_db`` only guarantees the schema exists."""
    users = [_create_user(), _create_user()]
    yield users
    _delete_users(*users)


@pytest.fixture(autouse=True)
def _no_email_dispatch():
    """create_notification hands emails to Celery after the commit; the stream
    does not care, so keep that hand-off out of the test."""
    with patch("mailer.notification_service.get_celery_app", return_value=Mock()):
        yield


@pytest.fixture(autouse=True)
def redis_pubsub(mock_redis):
    """One fake Redis server behind both the api's cache client (which
    publishes) and the hub's subscription. ``mock_redis`` restores the cache
    client afterwards."""
    import redis_cache
    from services.notification_hub import notification_hub

    server = fakeredis.FakeServer()
    redis_cache.cache.redis_client = fakeredis.FakeStrictRedis(server=server, decode_responses=True)
    redis_cache.cache.is_available = True
    with patch.object(
        notification_hub,
        "_client_factory",
        lambda: fakeredis.FakeAsyncRedis(server=server, decode_responses=True),
    ):
        yield server


def _create(user_ids: List[str], title: str, data: Dict = None) -> List[str]:
    from notification_service import NotificationService

    with database.SessionLocal() as db:
        created = NotificationService.create_notification(
            db=db,
            user_ids=user_ids,
            notification_type=NotificationType.SYSTEM_ALERT,
            title=title,
            message=f"{title} message",
            data=data or {"source": "stream-test"},
        )
        return [n.id for n in created]


def _insert_directly(user_id: str, title: str) -> str:
    """A row written without NotificationService (as a few call sites and the
    extension packages do), so nothing announces it."""
    notification_id = str(uuid.uuid4())
    with database.SessionLocal() as db:
        db.add(
            Notification(
                id=notification_id,
                user_id=user_id,
                type=NotificationType.SYSTEM_ALERT,
                title=title,
                message=f"{title} message",
                data={"source": "direct"},
            )
        )
        db.commit()
    return notification_id


def _expected_frames(notification_ids: List[str]) -> List[Dict]:
    """The frames the stream must send for these rows, in delivery order
    (created_at, then id), built from the stored rows."""
    with database.SessionLocal() as db:
        rows = (
            db.query(Notification)
            .filter(Notification.id.in_(notification_ids))
            .order_by(Notification.created_at.asc(), Notification.id.asc())
            .all()
        )
        return [
            {
                "type": "new_notification",
                "notification": {
                    "id": n.id,
                    "type": n.type.value,
                    "title": n.title,
                    "message": n.message,
                    "data": n.data,
                    "is_read": n.is_read,
                    "created_at": n.created_at.isoformat(),
                    "organization_id": n.organization_id,
                },
            }
            for n in rows
        ]


class _OpenStream:
    """One open stream for ``user_id``, read in the background like a tab."""

    def __init__(self, user_id: str):
        self.user_id = user_id
        self.frames: List[Dict] = []
        self.client_gone = False
        self._task = None

    async def __aenter__(self):
        from routers.notifications import notification_stream

        request = Mock()
        request.is_disconnected = AsyncMock(side_effect=lambda: self.client_gone)
        response = await notification_stream(
            request, current_user=Mock(id=self.user_id), db=Mock()
        )
        self._task = asyncio.create_task(self._read(response.body_iterator))
        await self.wait_for(lambda frames: any(f["type"] == "unread_count" for f in frames))
        return self

    async def __aexit__(self, *exc):
        self.client_gone = True
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass

    async def _read(self, body):
        async for chunk in body:
            if chunk.startswith("data: "):
                self.frames.append(json.loads(chunk[len("data: "):]))

    def new_notifications(self) -> List[Dict]:
        return [f for f in self.frames if f["type"] == "new_notification"]

    async def wait_for(self, done: Callable[[List[Dict]], bool], timeout=FRAME_TIMEOUT_S):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not done(self.frames):
            if self._task.done():
                self._task.result()  # surface a crash in the stream
                raise AssertionError(f"stream ended early: {self.frames}")
            if loop.time() > deadline:
                raise AssertionError(f"timed out waiting for frames: {self.frames}")
            await asyncio.sleep(0.05)


class TestStreamDelivery:
    @pytest.mark.asyncio
    async def test_opening_sends_connected_then_the_unread_count_without_replaying(
        self, stream_users
    ):
        user_id, _ = stream_users
        _create([user_id], "already there")
        _create([user_id], "also there")

        async with _OpenStream(user_id) as stream:
            await asyncio.sleep(0.5)
            frames = list(stream.frames)

        assert frames[0] == {"type": "connected", "message": "Notification stream connected"}
        assert frames[1] == {"type": "unread_count", "count": 2}
        assert stream.new_notifications() == []

    @pytest.mark.asyncio
    async def test_a_created_notification_arrives_once_with_the_stored_fields(
        self, stream_users
    ):
        user_id, _ = stream_users

        async with _OpenStream(user_id) as stream:
            ids = _create([user_id], "graded", data={"task_id": "t-1", "score": 7})
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 1)
            await asyncio.sleep(0.5)  # a duplicate would land here

            assert stream.new_notifications() == _expected_frames(ids)

    @pytest.mark.asyncio
    async def test_several_notifications_arrive_in_stored_order_exactly_once(
        self, stream_users
    ):
        user_id, _ = stream_users

        async with _OpenStream(user_id) as stream:
            first = _create([user_id], "first")
            second = _create([user_id], "second")
            third = _create([user_id], "third")
            ids = first + second + third
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 3)
            await asyncio.sleep(0.5)

            assert stream.new_notifications() == _expected_frames(ids)

    @pytest.mark.asyncio
    async def test_more_rows_than_one_page_all_arrive(self, stream_users):
        """The stream reads at most 50 rows per query; a burst larger than
        that must still be delivered completely and in order."""
        user_id, _ = stream_users

        async with _OpenStream(user_id) as stream:
            with database.SessionLocal() as db:
                created = []
                for i in range(60):
                    created.append(
                        Notification(
                            id=str(uuid.uuid4()),
                            user_id=user_id,
                            type=NotificationType.SYSTEM_ALERT,
                            title=f"burst {i}",
                            message="burst",
                            data={"i": i},
                        )
                    )
                db.add_all(created)
                db.commit()
                ids = [n.id for n in created]
            # Announce the burst the way create_notification does.
            publish_new_notifications([user_id])
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 60)
            await asyncio.sleep(0.5)

            assert stream.new_notifications() == _expected_frames(ids)

    @pytest.mark.asyncio
    async def test_another_users_notification_is_not_delivered(self, stream_users):
        user_id, other_id = stream_users

        async with _OpenStream(user_id) as stream:
            _create([other_id], "not yours")
            mine = _create([user_id], "yours")
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 1)
            await asyncio.sleep(0.5)

            assert stream.new_notifications() == _expected_frames(mine)

    @pytest.mark.asyncio
    async def test_a_fan_out_reaches_every_recipients_stream(self, stream_users):
        user_id, other_id = stream_users

        async with _OpenStream(user_id) as mine, _OpenStream(other_id) as theirs:
            ids = _create([user_id, other_id], "for both")
            await mine.wait_for(lambda frames: len(mine.new_notifications()) >= 1)
            await theirs.wait_for(lambda frames: len(theirs.new_notifications()) >= 1)

            with database.SessionLocal() as db:
                by_user = {
                    n.user_id: n.id
                    for n in db.query(Notification).filter(Notification.id.in_(ids))
                }
            assert mine.new_notifications() == _expected_frames([by_user[user_id]])
            assert theirs.new_notifications() == _expected_frames([by_user[other_id]])

    @pytest.mark.asyncio
    async def test_a_row_nobody_announces_still_arrives(self, stream_users, monkeypatch):
        """Rows written outside NotificationService are picked up by the
        stream's periodic check; shorten that check so the test stays fast."""
        monkeypatch.setattr(
            "routers.notifications.FALLBACK_CHECK_SECONDS", 1.0, raising=False
        )
        user_id, _ = stream_users

        async with _OpenStream(user_id) as stream:
            notification_id = _insert_directly(user_id, "quiet")
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 1)

            assert stream.new_notifications() == _expected_frames([notification_id])


class TestStreamWithoutRedis:
    @pytest.mark.asyncio
    async def test_notifications_still_arrive_when_the_subscription_is_down(
        self, stream_users, monkeypatch
    ):
        """No Redis subscription: the stream falls back to its shorter
        periodic check (shortened here) and still delivers every row."""
        from services.notification_hub import notification_hub

        monkeypatch.setattr(notification_hub, "_client_factory", lambda: None)
        monkeypatch.setattr("routers.notifications.DEGRADED_CHECK_SECONDS", 1.0)
        user_id, _ = stream_users

        async with _OpenStream(user_id) as stream:
            ids = _create([user_id], "while redis is down")
            await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 1)
            await asyncio.sleep(0.5)

            assert notification_hub.connected is False
            assert stream.new_notifications() == _expected_frames(ids)


class TestStreamCost:
    @pytest.mark.asyncio
    async def test_an_idle_stream_does_not_query_the_table(self, stream_users):
        """Between its opening read and the periodic check, an idle stream
        sends no query. It used to read the table every 2 s per open tab."""
        user_id, _ = stream_users
        statements = []

        def _count(conn, cursor, statement, *args):
            if "notifications" in statement:
                statements.append(statement)

        async with _OpenStream(user_id) as stream:
            await asyncio.sleep(0.5)  # let the hub's (re)subscribe read settle
            event.listen(database.engine, "before_cursor_execute", _count)
            try:
                await asyncio.sleep(5)
            finally:
                event.remove(database.engine, "before_cursor_execute", _count)

            assert statements == []
            assert stream.new_notifications() == []

    @pytest.mark.asyncio
    async def test_one_announcement_costs_one_read(self, stream_users):
        user_id, _ = stream_users
        statements = []

        def _count(conn, cursor, statement, *args):
            # The stream's read; create_notification's own reload of the
            # committed rows does not order by created_at.
            if "ORDER BY notifications.created_at ASC" in statement:
                statements.append(statement)

        async with _OpenStream(user_id) as stream:
            await asyncio.sleep(0.5)
            event.listen(database.engine, "before_cursor_execute", _count)
            try:
                ids = _create([user_id], "one")
                await stream.wait_for(lambda frames: len(stream.new_notifications()) >= 1)
                await asyncio.sleep(1)
            finally:
                event.remove(database.engine, "before_cursor_execute", _count)

            assert stream.new_notifications() == _expected_frames(ids)
            assert len(statements) == 1
