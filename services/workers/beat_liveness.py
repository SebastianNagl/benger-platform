"""Heartbeat file behind the beat container healthchecks.

Beat serves no traffic and answers no broker ping, so its probes used to be
either a second interpreter that imported the whole Celery app beside it
(OOM-killed the staging beat on 2026-12-13) or nothing at all: a scheduler
loop that hung kept the pod running until the periodic-task staleness alert
fired, about an hour and a half later. The compose test stack even checked
``ps aux | grep -q 'celery.*beat'``, which matches its own command line and
passed with no beat running.

``HeartbeatScheduler`` is the stock persistent scheduler plus one file touch
at the start of every tick, the same pattern as the workers' heartbeat
(worker_liveness.py). Beat's loop calls ``tick()`` once per due entry and
otherwise sleeps until the next entry is due, at most
``BEAT_MAX_LOOP_INTERVAL_SECONDS``, so the file's age bounds how long the loop
has stopped turning. ``scripts/beat_healthcheck.sh`` reads that age.

A broker outage does not make the file go stale: publishing an entry to an
unreachable Redis gives up after the bounded connect timeouts and retries
(shared/celery_redis.py) and beat logs the error and moves on, so restarting
beat would not help there and the probe must not ask for it.
"""

import os

from celery.beat import PersistentScheduler

import worker_liveness

# Read by scripts/beat_healthcheck.sh: keep the default path and the
# environment variable name in sync with it.
BEAT_HEARTBEAT_FILE = os.getenv(
    "CELERY_BEAT_HEARTBEAT_FILE", "/tmp/celerybeat-heartbeat"
)

# Upper bound on beat's sleep between ticks (Celery's default is 300 s). The
# healthcheck's age limit is a multiple of it, so a quiet schedule with no
# entry due for hours still touches the file every minute.
BEAT_MAX_LOOP_INTERVAL_SECONDS = 60


class HeartbeatScheduler(PersistentScheduler):
    """PersistentScheduler that touches ``BEAT_HEARTBEAT_FILE`` on every tick."""

    def __init__(self, *args, **kwargs):
        # A restarted container keeps /tmp under compose; the previous
        # process's file must not report this one healthy.
        worker_liveness.remove_heartbeat_file(BEAT_HEARTBEAT_FILE)
        super().__init__(*args, **kwargs)

    def tick(self, *args, **kwargs):
        worker_liveness.touch_heartbeat_file(BEAT_HEARTBEAT_FILE)
        return super().tick(*args, **kwargs)

    def close(self):
        super().close()
        worker_liveness.remove_heartbeat_file(BEAT_HEARTBEAT_FILE)
