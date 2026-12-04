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
worker that cannot reach Redis goes stale as well. The file is removed when the
worker boots and when the step stops, so a restarted container is not reported
healthy from a file its previous process left behind.
"""

import logging
import os

from celery import bootsteps

logger = logging.getLogger(__name__)

# Read by scripts/worker_healthcheck.sh: keep the default path and the
# environment variable name in sync with it. /tmp because /app is mounted
# read-only in compose.
HEARTBEAT_FILE = os.getenv("CELERY_HEARTBEAT_FILE", "/tmp/celery-worker-heartbeat")

# The healthcheck accepts a file up to 60 s old, so six missed touches in a row
# mean the loop is stuck.
HEARTBEAT_INTERVAL_SECONDS = 10.0


def _remove_heartbeat_file() -> None:
    try:
        os.unlink(HEARTBEAT_FILE)
    except FileNotFoundError:
        pass
    except OSError as exc:  # pragma: no cover - only on a broken /tmp
        logger.warning("Could not remove heartbeat file %s: %s", HEARTBEAT_FILE, exc)


def touch_heartbeat_file() -> None:
    """Create the heartbeat file or update its modification time."""
    try:
        with open(HEARTBEAT_FILE, "a"):
            os.utime(HEARTBEAT_FILE, None)
    except OSError as exc:
        # Never take the worker down over its own healthcheck; the stale file
        # reports the problem.
        logger.warning("Could not touch heartbeat file %s: %s", HEARTBEAT_FILE, exc)


class LivenessHeartbeat(bootsteps.StartStopStep):
    """Consumer bootstep that touches ``HEARTBEAT_FILE`` while the worker is live."""

    requires = (
        "celery.worker.consumer.connection:Connection",
        "celery.worker.consumer.control:Control",
        "celery.worker.consumer.tasks:Tasks",
    )

    def __init__(self, parent, **kwargs):
        # Runs once per worker process, before the slow part of the boot.
        _remove_heartbeat_file()
        self.tref = None
        super().__init__(parent, **kwargs)

    def start(self, parent):
        touch_heartbeat_file()
        self.tref = parent.timer.call_repeatedly(
            HEARTBEAT_INTERVAL_SECONDS, touch_heartbeat_file
        )

    def stop(self, parent):
        if self.tref is not None:
            self.tref.cancel()
            self.tref = None
        _remove_heartbeat_file()

    shutdown = stop
