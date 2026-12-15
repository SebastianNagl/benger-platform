#!/bin/sh
# Container healthcheck for Celery beat: healthy while the heartbeat file the
# scheduler touches on every tick (beat_liveness.py) is at most MAX_AGE seconds
# old and was written by the running process.
# Usage: beat_healthcheck.sh [MAX_AGE]   (default 180)
#
# Beat wakes at least every 60 s (BEAT_MAX_LOOP_INTERVAL_SECONDS), so the
# default allows two missed wake-ups before it reports a hung loop. Same checks
# as worker_healthcheck.sh, on beat's own file.
CELERY_HEARTBEAT_FILE="${CELERY_BEAT_HEARTBEAT_FILE:-/tmp/celerybeat-heartbeat}" \
    exec sh "$(dirname "$0")/worker_healthcheck.sh" "${1:-180}"
