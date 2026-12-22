"""Tell open notification streams that a user has new notification rows.

The notification stream (``GET /api/notifications/stream``, in the api's
``routers/notifications.py``) used to ask Postgres for new rows every 2 s for
every open browser tab. It now waits on a per-user Redis channel instead and
only reads the table when told that something changed, plus a coarse periodic
check that catches anything nobody announced.

The message is only a wake-up signal: the stream still reads the rows (and
their order) from the database, so what a tab receives does not depend on what
was published. Publishing is best effort. A lost message or a Redis outage
delays a notification until the stream's next periodic check; it never loses
one, and it never fails the commit that created the rows.

Used by both the api and the workers (``/shared`` is on both paths), which is
why the client comes from ``redis_client``: the api's ``redis_cache`` when that
module exists and ``REDIS_URI`` otherwise.
"""

import logging
from typing import Iterable, Optional

from redis_client import get_redis_client

logger = logging.getLogger(__name__)

CHANNEL_PREFIX = "notifications:user:"
# The api subscribes once per process to this pattern and hands each message
# to the streams of the user named in the channel.
CHANNEL_PATTERN = CHANNEL_PREFIX + "*"
MESSAGE = "new"


def channel_for(user_id) -> str:
    return f"{CHANNEL_PREFIX}{user_id}"


def user_id_from_channel(channel) -> Optional[str]:
    if isinstance(channel, bytes):
        channel = channel.decode()
    if not isinstance(channel, str) or not channel.startswith(CHANNEL_PREFIX):
        return None
    return channel[len(CHANNEL_PREFIX):] or None


def _client():
    return get_redis_client()


def publish_new_notifications(user_ids: Iterable) -> None:
    """Announce committed notification rows for ``user_ids``.

    Call it after the commit, never before: a stream that wakes up before the
    rows are visible would read nothing and wait for the next message.
    """
    channels = sorted({channel_for(u) for u in user_ids if u})
    if not channels:
        return
    client = _client()
    if client is None:
        return
    try:
        pipe = client.pipeline(transaction=False)
        for channel in channels:
            pipe.publish(channel, MESSAGE)
        pipe.execute()
    except Exception as e:
        logger.warning(f"notification events: publish failed ({e}); streams catch up on their periodic check")
