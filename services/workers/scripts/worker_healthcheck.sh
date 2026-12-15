#!/bin/sh
# Container healthcheck for a Celery worker: healthy while the worker's
# heartbeat file (written by worker_liveness.py) is at most MAX_AGE seconds old.
# Usage: worker_healthcheck.sh [MAX_AGE]   (default 60)
# beat_healthcheck.sh runs the same checks on beat's heartbeat file.
#
# Costs a few milliseconds instead of the several CPU-seconds of
# `celery inspect ping`, which imports all of tasks.py on every probe.
file="${CELERY_HEARTBEAT_FILE:-/tmp/celery-worker-heartbeat}"
max_age="${1:-60}"

mtime=$(stat -c %Y "$file" 2>/dev/null) || {
    echo "no heartbeat file at $file" >&2
    exit 1
}
# A crash restart (SIGKILL, OOM kill) keeps the container's /tmp, so the dead
# process's last heartbeat would pass until the new process reaches the step
# that removes it, several seconds into the import of tasks.py. Only a file
# written since PID 1 (the worker or beat) started counts.
boot=$(awk '/^btime /{print $2}' /proc/stat 2>/dev/null)
start_ticks=$(sed 's/.*) //' /proc/1/stat 2>/dev/null | cut -d' ' -f20)
if [ -n "$boot" ] && [ -n "$start_ticks" ]; then
    hz=$(getconf CLK_TCK 2>/dev/null || echo 100)
    started=$(( boot + start_ticks / hz ))
    if [ "$mtime" -lt "$started" ]; then
        echo "heartbeat file predates the running process (PID 1)" >&2
        exit 1
    fi
fi
age=$(( $(date +%s) - mtime ))
if [ "$age" -gt "$max_age" ]; then
    echo "heartbeat is ${age}s old (limit ${max_age}s)" >&2
    exit 1
fi
