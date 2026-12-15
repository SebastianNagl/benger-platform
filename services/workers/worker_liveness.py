"""Heartbeat file behind the worker container healthchecks.

The compose healthchecks used to run ``celery -A tasks inspect ping``. Every
probe was a fresh Python process that imported all of ``tasks.py`` before it
sent the ping: about 5 CPU-seconds per check, every 30 s, per worker container,
which on a machine running several local stacks was the largest single CPU
drain. The check now reads the age of a file instead
(``scripts/worker_healthcheck.sh``), and this consumer bootstep keeps that file
fresh.

What the file proves is what the ping proved. The touch is a timer on the
consumer's event loop, the same main-process loop that answers a ping, so a
wedged loop stops it while busy prefork children do not. The step starts only
once the broker connection, the remote-control consumer and the task consumer
are up, and the consumer stops it whenever the broker connection is lost, so a
worker that cannot reach Redis goes stale as well.

A broker that vanishes without closing its connections (a Redis pod replaced
during a deploy) is not a lost connection to kombu: the loop either blocks in
a socket read or waits forever for a BRPOP reply that never comes. The bounded
Redis socket timeouts (shared/celery_redis.py) end the blocked reads, and the
``BrokerPollWatchdog`` this step runs on every tick drops a BRPOP connection
Redis has stopped answering, so the consumer reconnects and the touch resumes
(tests/test_worker_broker_reconnect.py). The file is removed when the
worker boots and when the step stops, so a restarted container is not reported
healthy from a file its previous process left behind.
"""

import logging
import os
import socket
import time

from celery import bootsteps

logger = logging.getLogger(__name__)

# Read by scripts/worker_healthcheck.sh: keep the default path and the
# environment variable name in sync with it. /tmp because /app is mounted
# read-only in compose.
HEARTBEAT_FILE = os.getenv("CELERY_HEARTBEAT_FILE", "/tmp/celery-worker-heartbeat")

# The healthcheck accepts a file up to 60 s old, so six missed touches in a row
# mean the loop is stuck.
HEARTBEAT_INTERVAL_SECONDS = 10.0

# Redis answers every BRPOP kombu sends within its 1 s timeout, so a BRPOP left
# unanswered this long sits on a dead connection.
BROKER_POLL_STALL_SECONDS = 30.0


def remove_heartbeat_file(path=None) -> None:
    """Remove the heartbeat file (``HEARTBEAT_FILE`` unless ``path`` is given)."""
    path = path or HEARTBEAT_FILE
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:  # pragma: no cover - only on a broken /tmp
        logger.warning("Could not remove heartbeat file %s: %s", path, exc)


def touch_heartbeat_file(path=None) -> None:
    """Create the heartbeat file or update its modification time.

    ``path`` defaults to ``HEARTBEAT_FILE``; beat passes its own file
    (beat_liveness.py).
    """
    path = path or HEARTBEAT_FILE
    try:
        with open(path, "a"):
            os.utime(path, None)
    except OSError as exc:
        # Never take the process down over its own healthcheck; the stale file
        # reports the problem.
        logger.warning("Could not touch heartbeat file %s: %s", path, exc)


class BrokerPollWatchdog:
    """Drops a broker connection whose BRPOP Redis no longer answers.

    kombu waits for the reply to its BRPOP through the event loop, with no
    deadline. When Redis vanishes without closing the connection (a replaced
    pod whose old IP is gone), that reply never comes: the loop idles, the
    heartbeat stays fresh and nothing is consumed, for good. The socket
    timeouts in shared/celery_redis.py do not help, since nothing reads the
    socket until it turns readable.

    Each check looks at the kombu channels with a BRPOP outstanding
    (``channel._in_poll``). redis-py moves ``next_health_check`` forward on
    every reply it reads (the broker transport sets ``health_check_interval``),
    so a marker that has not moved for ``BROKER_POLL_STALL_SECONDS`` while a
    BRPOP waits means Redis stopped answering. Shutting the socket down makes
    it readable at EOF; kombu then raises its usual connection error and the
    consumer reconnects, as it does after any lost connection. A pool whose
    children are all busy sends no BRPOP, so long tasks never trip this.
    """

    def __init__(self, stall_seconds=None):
        self.stall_seconds = stall_seconds
        # id(channel) -> (redis connection, read marker, first seen at)
        self._pending = {}

    def check(self, consumer, now=None):
        now = time.monotonic() if now is None else now
        limit = (
            BROKER_POLL_STALL_SECONDS
            if self.stall_seconds is None
            else self.stall_seconds
        )
        connection = getattr(consumer, "connection", None)
        transport = getattr(connection, "transport", None)
        cycle = getattr(transport, "cycle", None)
        channels = list(getattr(cycle, "_channels", None) or ())
        pending = {}
        for channel in channels:
            conn = getattr(channel, "_in_poll", None)
            if conn is None or not getattr(conn, "health_check_interval", None):
                continue
            marker = getattr(conn, "next_health_check", None)
            seen = self._pending.get(id(channel))
            if seen is not None and seen[0] is conn and seen[1] == marker:
                since = seen[2]
            else:
                since = now
            pending[id(channel)] = (conn, marker, since)
            if now - since >= limit:
                self._drop(conn, now - since)
                del pending[id(channel)]
        self._pending = pending

    @staticmethod
    def _drop(conn, waited):
        sock = getattr(conn, "_sock", None)
        logger.error(
            "Broker has not answered a BRPOP for %.0f s; dropping the "
            "connection so the consumer reconnects",
            waited,
        )
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError as exc:  # pragma: no cover - already closed
            logger.warning("Could not shut down the broker socket: %s", exc)


class LivenessHeartbeat(bootsteps.StartStopStep):
    """Consumer bootstep that touches ``HEARTBEAT_FILE`` while the worker is live."""

    requires = (
        "celery.worker.consumer.connection:Connection",
        "celery.worker.consumer.control:Control",
        "celery.worker.consumer.tasks:Tasks",
    )

    def __init__(self, parent, **kwargs):
        # Runs once per worker process, before the slow part of the boot.
        remove_heartbeat_file()
        self.tref = None
        self.watchdog = BrokerPollWatchdog()
        super().__init__(parent, **kwargs)

    def start(self, parent):
        touch_heartbeat_file()
        self.watchdog = BrokerPollWatchdog()
        self.tref = parent.timer.call_repeatedly(
            HEARTBEAT_INTERVAL_SECONDS, self.tick, (parent,)
        )

    def tick(self, parent):
        try:
            self.watchdog.check(parent)
        except Exception:  # pragma: no cover - never let the check stop the touch
            logger.exception("Broker poll watchdog failed")
        touch_heartbeat_file()

    def stop(self, parent):
        if self.tref is not None:
            self.tref.cancel()
            self.tref = None
        remove_heartbeat_file()

    shutdown = stop
