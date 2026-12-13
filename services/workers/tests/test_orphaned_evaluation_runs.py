"""When a ``running`` batch run counts as orphaned
(shared/orphaned_evaluation_runs.py)."""

from datetime import datetime, timedelta, timezone

import pytest
from orphaned_evaluation_runs import is_orphaned, lease

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def stamp(delta):
    return (NOW - delta).isoformat()


def test_lease_is_the_orchestrators_hard_limit_plus_grace():
    from celery_queues import time_limits_for

    assert lease() > timedelta(seconds=time_limits_for("tasks.run_evaluation")[1])


@pytest.mark.parametrize(
    "meta, orphaned",
    [
        # Killed in setup: started long ago, never dispatched.
        ({"orchestrator_started_at": stamp(timedelta(hours=2))}, True),
        # Still inside its time limit: may be alive.
        ({"orchestrator_started_at": stamp(timedelta(minutes=10))}, False),
        # Dispatched: the acks_late chord finishes the run.
        (
            {
                "orchestrator_started_at": stamp(timedelta(hours=2)),
                "dispatched_at": stamp(timedelta(hours=2) - timedelta(seconds=30)),
            },
            False,
        ),
        # A resume killed in setup: only an earlier attempt dispatched.
        (
            {
                "orchestrator_started_at": stamp(timedelta(hours=2)),
                "dispatched_at": stamp(timedelta(days=1)),
            },
            True,
        ),
        # Set running by a release without the stamp, or an immediate run.
        ({}, False),
        (None, False),
        ({"dispatched_at": stamp(timedelta(days=1))}, False),
        # Malformed or naive stamps are never trusted.
        ({"orchestrator_started_at": "yesterday"}, False),
        ({"orchestrator_started_at": "2026-12-11T10:00:00"}, False),
    ],
)
def test_is_orphaned(meta, orphaned):
    assert is_orphaned(meta, NOW) is orphaned


def test_the_lease_boundary():
    meta = {"orchestrator_started_at": stamp(lease())}
    assert not is_orphaned(meta, NOW)
    assert is_orphaned(meta, NOW + timedelta(seconds=1))
