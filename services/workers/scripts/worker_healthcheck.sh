#!/bin/sh
# Container healthcheck for a Celery worker: healthy while the worker's
# heartbeat file (written by worker_liveness.py) is at most MAX_AGE seconds old.
# Usage: worker_healthcheck.sh [MAX_AGE]   (default 60)
#
# Costs a few milliseconds instead of the several CPU-seconds of
# `celery inspect ping`, which imports all of tasks.py on every probe.
file="${CELERY_HEARTBEAT_FILE:-/tmp/celery-worker-heartbeat}"
max_age="${1:-60}"

mtime=$(stat -c %Y "$file" 2>/dev/null) || {
    echo "no heartbeat file at $file" >&2
    exit 1
}
age=$(( $(date +%s) - mtime ))
if [ "$age" -gt "$max_age" ]; then
    echo "heartbeat is ${age}s old (limit ${max_age}s)" >&2
    exit 1
fi
