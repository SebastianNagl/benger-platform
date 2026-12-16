"""One Redis subscription per api process for all open notification streams.

Every open ``/api/notifications/stream`` registers a wake-up event for its
user here. A single background task per process holds one pattern
subscription (``notifications:user:*``, see ``shared/notification_events.py``)
and sets the events of the user named in each message. So the number of Redis
connections does not grow with the number of open tabs, and a stream costs no
database query until something happened for its user.

The hub never decides what a stream sends: a wake-up only makes the stream read
the table, which stays the single source of what is delivered. Whenever the
subscription (re)starts, every registered stream is woken once, because a row
committed while nothing was subscribed was announced to nobody.

``connected`` tells the streams whether wake-ups can currently arrive, so they
can check the table more often while Redis is unreachable.
"""

import asyncio
import logging
from typing import Callable, Dict, Optional, Set

from notification_events import CHANNEL_PATTERN, user_id_from_channel

logger = logging.getLogger(__name__)

# How long one read waits for a message before the loop looks at the clock.
READ_TIMEOUT_SECONDS = 5.0
# With nothing received for this long, ask Redis for a PONG on the
# subscription's own connection; a connection that stays silent for
# PING_TIMEOUT_SECONDS after that is treated as dead and replaced (a Redis pod
# that vanished without closing its sockets would otherwise leave the hub
# waiting forever on a half-open connection).
PING_INTERVAL_SECONDS = 30.0
PING_TIMEOUT_SECONDS = 10.0
# Reconnect backoff while Redis is unreachable.
RECONNECT_MIN_SECONDS = 1.0
RECONNECT_MAX_SECONDS = 30.0


def _default_client():
    """An asyncio Redis client with the same connection settings (host,
    password, TLS, ...) as the api's cache client, as the evaluation progress
    socket builds it."""
    import redis.asyncio as redis_async

    from redis_cache import get_redis_client

    sync_client = get_redis_client()
    pool = getattr(sync_client, "connection_pool", None)
    if pool is None:
        return None
    kwargs = dict(pool.connection_kwargs)
    kwargs.pop("connection_class", None)
    kwargs["decode_responses"] = True
    return redis_async.Redis(**kwargs)


class NotificationHub:
    def __init__(self, client_factory: Optional[Callable] = None):
        self._client_factory = client_factory or _default_client
        self._listeners: Dict[str, Set[asyncio.Event]] = {}
        self._task: Optional[asyncio.Task] = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def listen(self, user_id: str) -> asyncio.Event:
        """Register a stream for ``user_id``; the returned event is set
        whenever the stream should read the table again."""
        event = asyncio.Event()
        self._listeners.setdefault(str(user_id), set()).add(event)
        self._ensure_running()
        return event

    def stop_listening(self, user_id: str, event: asyncio.Event) -> None:
        events = self._listeners.get(str(user_id))
        if events is not None:
            events.discard(event)
            if not events:
                del self._listeners[str(user_id)]
        if not self._listeners and self._task is not None:
            # Nobody is listening: release the Redis connection. The next
            # stream starts a fresh subscription (and is woken by it).
            self._task.cancel()
            self._task = None
            self._connected = False

    def _ensure_running(self) -> None:
        loop = asyncio.get_running_loop()
        if self._task is not None and not self._task.done() and self._task.get_loop() is loop:
            return
        self._connected = False
        self._task = loop.create_task(self._run(), name="notification-hub")

    def _wake(self, user_id: str) -> None:
        for event in self._listeners.get(user_id, ()):
            event.set()

    def _wake_all(self) -> None:
        for events in self._listeners.values():
            for event in events:
                event.set()

    async def _run(self) -> None:
        backoff = RECONNECT_MIN_SECONDS
        failing = False
        while self._listeners:
            client = pubsub = None
            try:
                client = self._client_factory()
                if client is None:
                    raise ConnectionError("no Redis client configured")
                pubsub = client.pubsub()
                await pubsub.psubscribe(CHANNEL_PATTERN)
                self._connected = True
                if failing:
                    logger.info("notification hub: subscribed again")
                failing = False
                backoff = RECONNECT_MIN_SECONDS
                self._wake_all()
                await self._read(pubsub)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not failing:
                    logger.warning(
                        f"notification hub: subscription lost ({e}); streams fall back to "
                        "periodic checks until it is back"
                    )
                failing = True
            finally:
                self._connected = False
                await _close(pubsub, client)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, RECONNECT_MAX_SECONDS)

    async def _read(self, pubsub) -> None:
        loop = asyncio.get_running_loop()
        last_heard = loop.time()
        ping_sent_at: Optional[float] = None
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=READ_TIMEOUT_SECONDS
            )
            now = loop.time()
            if message is not None:
                last_heard = now
                ping_sent_at = None
                if message.get("type") == "pmessage":
                    user_id = user_id_from_channel(message.get("channel"))
                    if user_id:
                        self._wake(user_id)
                continue
            if ping_sent_at is not None:
                if now - ping_sent_at >= PING_TIMEOUT_SECONDS:
                    raise ConnectionError("no PONG on the subscription connection")
            elif now - last_heard >= PING_INTERVAL_SECONDS:
                await pubsub.ping()
                ping_sent_at = now


async def _close(pubsub, client) -> None:
    for closable in (pubsub, client):
        if closable is None:
            continue
        try:
            close = getattr(closable, "aclose", None) or closable.close
            await close()
        except Exception:
            pass


notification_hub = NotificationHub()
