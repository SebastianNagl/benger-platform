"""The wake-up channel behind the notification stream.

``shared/notification_events.py`` announces committed notification rows on a
per-user Redis channel; ``services/notification_hub.py`` holds one pattern
subscription per api process and wakes the streams of the named user. These
tests run both against fakeredis (one server shared by the publishing sync
client and the hub's async client) and cover the failure paths: no Redis, a
publish error, a lost subscription and a connection that stops answering.
"""

import asyncio
from unittest.mock import Mock, patch

import fakeredis
import pytest

import notification_events
from notification_events import (
    CHANNEL_PATTERN,
    channel_for,
    publish_new_notifications,
    user_id_from_channel,
)
from services import notification_hub as hub_module
from services.notification_hub import NotificationHub


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def publisher(server, mock_redis):
    """The api's cache client, on the shared fake server."""
    import redis_cache

    redis_cache.cache.redis_client = fakeredis.FakeStrictRedis(server=server, decode_responses=True)
    redis_cache.cache.is_available = True
    return redis_cache.cache.redis_client


def _async_client(server):
    return lambda: fakeredis.FakeAsyncRedis(server=server, decode_responses=True)


async def _until(predicate, timeout=3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


class TestChannels:
    def test_channel_round_trip(self):
        assert channel_for("u-1") == "notifications:user:u-1"
        assert user_id_from_channel("notifications:user:u-1") == "u-1"
        assert user_id_from_channel(b"notifications:user:u-1") == "u-1"

    def test_foreign_channels_name_no_user(self):
        assert user_id_from_channel("evaluation:progress:p-1") is None
        assert user_id_from_channel("notifications:user:") is None
        assert user_id_from_channel(None) is None


class TestPublish:
    def test_publishes_once_per_distinct_user(self, server, publisher):
        subscriber = fakeredis.FakeStrictRedis(server=server, decode_responses=True).pubsub()
        subscriber.psubscribe(CHANNEL_PATTERN)
        subscriber.get_message(timeout=0.1)  # psubscribe ack

        publish_new_notifications(["u-2", "u-1", "u-2", None, ""])

        channels = []
        while (message := subscriber.get_message(timeout=0.1)) is not None:
            channels.append(message["channel"])
        assert channels == ["notifications:user:u-1", "notifications:user:u-2"]

    def test_nothing_to_announce_sends_nothing(self, publisher):
        with patch.object(publisher, "pipeline") as pipeline:
            publish_new_notifications([])
        pipeline.assert_not_called()

    def test_an_unavailable_cache_skips_the_publish(self, publisher):
        import redis_cache

        redis_cache.cache.is_available = False
        with patch.object(publisher, "pipeline") as pipeline:
            publish_new_notifications(["u-1"])
        pipeline.assert_not_called()

    def test_a_failing_publish_never_raises(self, publisher):
        with patch.object(publisher, "pipeline", side_effect=ConnectionError("down")):
            publish_new_notifications(["u-1"])  # logged, not raised

    def test_without_the_api_cache_it_uses_redis_uri(self, monkeypatch):
        """The workers have no ``redis_cache``; they publish through
        REDIS_URI, the variable their deployment already sets."""
        client = Mock()
        monkeypatch.setitem(__import__("sys").modules, "redis_cache", None)  # ImportError
        monkeypatch.setattr(notification_events, "_url_client", None)
        monkeypatch.setenv("REDIS_URI", "redis://:pw@redis:6379/0")
        with patch("redis.from_url", return_value=client) as from_url:
            publish_new_notifications(["u-1"])
        assert from_url.call_args.args == ("redis://:pw@redis:6379/0",)
        client.pipeline.return_value.publish.assert_called_once_with(
            "notifications:user:u-1", "new"
        )

    def test_the_celery_broker_is_the_second_choice(self, monkeypatch):
        monkeypatch.delenv("REDIS_URI", raising=False)
        monkeypatch.setenv("CELERY_BROKER_URL", "redis://broker:6379/0")
        assert notification_events._redis_url() == "redis://broker:6379/0"
        monkeypatch.setenv("CELERY_BROKER_URL", "memory://")
        assert notification_events._redis_url() is None

    def test_create_notification_announces_only_rows_it_committed(self):
        """In-app rows are announced after the commit; an email-only recipient
        (no row) is not."""
        from mailer import notification_service as ns

        db = Mock()
        db.commit.side_effect = lambda: calls.append("commit")
        calls = []

        def wants(db_, user_id, type_, channel):
            return user_id == "in-app" or channel == "email"

        with patch.object(ns, "_service_account_ids", return_value=set()), patch.object(
            ns, "_recipient_languages", return_value={}
        ), patch.object(ns, "localized_notification", return_value=None), patch.object(
            ns.NotificationService, "_user_wants_channel", side_effect=wants
        ), patch.object(ns, "EMAIL_SERVICE_AVAILABLE", False), patch.object(
            ns,
            "publish_new_notifications",
            side_effect=lambda ids: calls.append(("publish", list(ids))),
        ):
            created = ns.NotificationService.create_notification(
                db=db,
                user_ids=["in-app", "email-only"],
                notification_type="system_alert",
                title="t",
                message="m",
            )

        assert [n.user_id for n in created] == ["in-app"]
        assert calls == ["commit", ("publish", ["in-app"])]

    def test_a_failed_commit_announces_nothing(self):
        from mailer import notification_service as ns

        db = Mock()
        db.commit.side_effect = RuntimeError("commit failed")
        with patch.object(ns, "_service_account_ids", return_value=set()), patch.object(
            ns, "_recipient_languages", return_value={}
        ), patch.object(ns, "localized_notification", return_value=None), patch.object(
            ns.NotificationService, "_user_wants_channel", return_value=True
        ), patch.object(ns, "publish_new_notifications") as publish:
            created = ns.NotificationService.create_notification(
                db=db, user_ids=["u-1"], notification_type="system_alert", title="t", message="m"
            )

        assert created == []
        publish.assert_not_called()


class TestHub:
    @pytest.mark.asyncio
    async def test_a_publish_wakes_only_that_users_streams(self, server, publisher):
        hub = NotificationHub(_async_client(server))
        mine, also_mine, theirs = hub.listen("u-1"), hub.listen("u-1"), hub.listen("u-2")
        try:
            await _until(lambda: hub.connected)
            for event in (mine, also_mine, theirs):
                event.clear()  # the subscribe wake-up

            publish_new_notifications(["u-1"])
            await _until(lambda: mine.is_set() and also_mine.is_set())
            await asyncio.sleep(0.05)
            assert not theirs.is_set()
        finally:
            for user_id, event in (("u-1", mine), ("u-1", also_mine), ("u-2", theirs)):
                hub.stop_listening(user_id, event)

    @pytest.mark.asyncio
    async def test_subscribing_wakes_every_stream_once(self, server):
        """A row committed before the subscription existed was announced to
        nobody, so every stream reads the table again when it starts."""
        hub = NotificationHub(_async_client(server))
        event = hub.listen("u-1")
        try:
            await _until(lambda: hub.connected)
            assert event.is_set()
        finally:
            hub.stop_listening("u-1", event)

    @pytest.mark.asyncio
    async def test_the_last_stream_leaving_releases_the_subscription(self, server):
        hub = NotificationHub(_async_client(server))
        event = hub.listen("u-1")
        await _until(lambda: hub.connected)
        task = hub._task

        hub.stop_listening("u-1", event)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert hub.connected is False
        assert hub._task is None

    @pytest.mark.asyncio
    async def test_no_redis_keeps_retrying_without_failing_streams(self, monkeypatch):
        monkeypatch.setattr(hub_module, "RECONNECT_MIN_SECONDS", 0.01)
        attempts = []

        def factory():
            attempts.append(1)
            return None

        hub = NotificationHub(factory)
        event = hub.listen("u-1")
        try:
            await _until(lambda: len(attempts) >= 3)
            assert hub.connected is False
        finally:
            hub.stop_listening("u-1", event)

    @pytest.mark.asyncio
    async def test_a_lost_subscription_reconnects_and_wakes_streams(
        self, server, publisher, monkeypatch
    ):
        monkeypatch.setattr(hub_module, "RECONNECT_MIN_SECONDS", 0.01)
        monkeypatch.setattr(hub_module, "READ_TIMEOUT_SECONDS", 0.05)
        clients = []
        broken = {"now": False}

        def factory():
            client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
            make_pubsub = client.pubsub

            def pubsub():
                ps = make_pubsub()
                read = ps.get_message

                async def get_message(**kwargs):
                    if broken["now"]:
                        raise ConnectionError("connection reset")
                    return await read(**kwargs)

                ps.get_message = get_message
                return ps

            client.pubsub = pubsub
            clients.append(client)
            return client

        hub = NotificationHub(factory)
        event = hub.listen("u-1")
        try:
            await _until(lambda: hub.connected)
            event.clear()
            broken["now"] = True  # the subscription's connection drops
            await _until(lambda: not hub.connected)
            broken["now"] = False
            await _until(lambda: hub.connected and len(clients) >= 2)
            assert event.is_set()

            event.clear()
            publish_new_notifications(["u-1"])
            await _until(event.is_set)
        finally:
            hub.stop_listening("u-1", event)

    @pytest.mark.asyncio
    async def test_a_connection_that_stops_answering_is_replaced(self, monkeypatch):
        """A Redis that vanished without closing its sockets leaves reads
        returning nothing; the unanswered PING marks the connection dead."""
        monkeypatch.setattr(hub_module, "READ_TIMEOUT_SECONDS", 0.01)
        monkeypatch.setattr(hub_module, "PING_INTERVAL_SECONDS", 0.05)
        monkeypatch.setattr(hub_module, "PING_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(hub_module, "RECONNECT_MIN_SECONDS", 0.01)

        class SilentPubSub:
            def __init__(self):
                self.pings = 0

            async def psubscribe(self, pattern):
                pass

            async def get_message(self, ignore_subscribe_messages, timeout):
                await asyncio.sleep(timeout)
                return None

            async def ping(self):
                self.pings += 1

            async def aclose(self):
                pass

        pubsubs = []

        def factory():
            client = Mock()
            client.pubsub.side_effect = lambda: pubsubs.append(SilentPubSub()) or pubsubs[-1]

            async def aclose():
                pass

            client.aclose = aclose
            return client

        hub = NotificationHub(factory)
        event = hub.listen("u-1")
        try:
            await _until(lambda: len(pubsubs) >= 2)
            assert pubsubs[0].pings == 1
        finally:
            hub.stop_listening("u-1", event)
