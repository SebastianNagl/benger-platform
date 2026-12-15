"""Unit tests for the per-task schedule helpers in /shared/project_window.py.

A task's window and time limit are two independent switches (migration 193):
``window_mode`` NULL inherits the project's window, ``'own'`` replaces it by
the task's bounds (both NULL = no window); ``time_limit_mode`` NULL inherits
the project's limit, ``'own'`` replaces it by ``time_limit_seconds`` (NULL =
no limit). Pure functions, no DB.
"""

from datetime import datetime, timedelta, timezone

import pytest

from project_window import (
    FALLBACK_TIME_LIMIT_SECONDS,
    effective_time_limit_seconds,
    effective_window,
    import_task_schedule,
    project_time_limit_seconds,
    task_reads_allowed,
    task_schedule_payload,
    task_window_state,
    task_writes_allowed,
    window_state,
)

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


class _Project:
    def __init__(self, start=None, end=None, limit_enabled=False, limit=None):
        self.window_start_at = start
        self.window_end_at = end
        self.annotation_time_limit_enabled = limit_enabled
        self.annotation_time_limit_seconds = limit


class _Task:
    def __init__(self, window_mode=None, start=None, end=None, limit_mode=None, limit=None):
        self.window_mode = window_mode
        self.window_start_at = start
        self.window_end_at = end
        self.time_limit_mode = limit_mode
        self.time_limit_seconds = limit


UPCOMING_PROJECT = _Project(NOW + HOUR, NOW + 3 * HOUR)


def test_an_inheriting_task_follows_the_project_window():
    task = _Task()
    assert effective_window(UPCOMING_PROJECT, task) == (NOW + HOUR, NOW + 3 * HOUR, "project")
    assert task_window_state(UPCOMING_PROJECT, task, NOW) == "upcoming"
    assert task_reads_allowed(UPCOMING_PROJECT, task, NOW) is False
    # No task: the question is about the project.
    assert effective_window(UPCOMING_PROJECT, None)[2] == "project"


def test_an_own_window_replaces_the_project_window():
    task = _Task("own", NOW - HOUR, NOW + HOUR)
    assert effective_window(UPCOMING_PROJECT, task)[2] == "task"
    assert task_window_state(UPCOMING_PROJECT, task, NOW) == "open"
    assert task_reads_allowed(UPCOMING_PROJECT, task, NOW) is True
    assert task_writes_allowed(UPCOMING_PROJECT, task, NOW) is True


def test_an_own_window_without_bounds_is_no_window_even_in_a_windowed_project():
    task = _Task("own")
    assert task_window_state(UPCOMING_PROJECT, task, NOW) == "none"
    assert task_writes_allowed(UPCOMING_PROJECT, task, NOW) is True


@pytest.mark.parametrize(
    "start, end, state, reads, writes",
    [
        (NOW + HOUR, None, "upcoming", False, False),
        (None, NOW - HOUR, "closed", True, False),
        (NOW - HOUR, None, "open", True, True),
        (None, NOW + HOUR, "open", True, True),
        (NOW - 2 * HOUR, NOW, "open", True, True),  # the end itself is still open
    ],
)
def test_own_window_states(start, end, state, reads, writes):
    task = _Task("own", start, end)
    project = _Project()
    assert task_window_state(project, task, NOW) == state
    assert task_reads_allowed(project, task, NOW) is reads
    assert task_writes_allowed(project, task, NOW) is writes


def test_window_state_accepts_naive_bounds_as_utc():
    naive = (NOW + HOUR).replace(tzinfo=None)
    assert window_state(naive, None, NOW) == "upcoming"


def test_time_limit_is_independent_of_the_window():
    project = _Project(limit_enabled=True, limit=7200)
    # Setting a task's own window keeps the inherited limit.
    assert effective_time_limit_seconds(project, _Task("own", NOW, NOW + HOUR)) == 7200
    # An own limit replaces it; an own limit without seconds is no limit.
    assert effective_time_limit_seconds(project, _Task(limit_mode="own", limit=1800)) == 1800
    assert effective_time_limit_seconds(project, _Task(limit_mode="own")) is None
    # An own limit in a project without one.
    assert effective_time_limit_seconds(_Project(), _Task(limit_mode="own", limit=60)) == 60
    assert effective_time_limit_seconds(_Project(), _Task()) is None


def test_project_limit_without_seconds_falls_back_to_the_timer_default():
    assert project_time_limit_seconds(_Project(limit_enabled=True)) == FALLBACK_TIME_LIMIT_SECONDS
    assert project_time_limit_seconds(_Project(limit_enabled=False, limit=900)) is None


def test_payload_names_the_own_and_the_effective_values():
    project = _Project(NOW - 2 * HOUR, NOW - HOUR, limit_enabled=True, limit=3600)
    payload = task_schedule_payload(project, _Task(), NOW)
    assert payload == {
        "window_mode": None,
        "window_start_at": None,
        "window_end_at": None,
        "time_limit_mode": None,
        "time_limit_seconds": None,
        "effective_window_start_at": (NOW - 2 * HOUR).isoformat(),
        "effective_window_end_at": (NOW - HOUR).isoformat(),
        "window_source": "project",
        "window_state": "closed",
        "effective_time_limit_seconds": 3600,
    }
    own = task_schedule_payload(project, _Task("own", NOW, NOW + HOUR, "own", 600), NOW)
    assert own["window_source"] == "task"
    assert own["window_state"] == "open"
    assert own["window_start_at"] == own["effective_window_start_at"] == NOW.isoformat()
    assert own["effective_time_limit_seconds"] == 600


INHERIT = {
    "window_mode": None,
    "window_start_at": None,
    "window_end_at": None,
    "time_limit_mode": None,
    "time_limit_seconds": None,
}


def test_import_keeps_a_valid_schedule():
    got = import_task_schedule(
        {
            "data": {},
            "window_mode": "own",
            "window_start_at": "2026-12-20T08:00:00Z",
            "window_end_at": "2026-12-20T10:00:00+00:00",
            "time_limit_mode": "own",
            "time_limit_seconds": 5400,
        }
    )
    assert got["window_mode"] == "own"
    assert got["window_start_at"] == datetime(2026, 12, 20, 8, tzinfo=timezone.utc)
    assert got["window_end_at"] == datetime(2026, 12, 20, 10, tzinfo=timezone.utc)
    assert got["time_limit_mode"] == "own" and got["time_limit_seconds"] == 5400
    # An own window and limit without values: no window, no limit.
    assert import_task_schedule({"window_mode": "own", "time_limit_mode": "own"}) == {
        **INHERIT,
        "window_mode": "own",
        "time_limit_mode": "own",
    }


@pytest.mark.parametrize(
    "item",
    [
        None,
        "not a row",
        {},
        {"window_mode": "custom", "window_start_at": "2026-12-20T08:00:00Z"},
        # Bounds without the mode stay inherited.
        {"window_start_at": "2026-12-20T08:00:00Z"},
        # An inverted window.
        {
            "window_mode": "own",
            "window_start_at": "2026-12-20T10:00:00Z",
            "window_end_at": "2026-12-20T08:00:00Z",
        },
        {"time_limit_mode": "own", "time_limit_seconds": 0},
        {"time_limit_mode": "own", "time_limit_seconds": "90"},
        {"time_limit_mode": "own", "time_limit_seconds": True},
        {"time_limit_seconds": 60},
    ],
)
def test_import_falls_back_to_inheriting_on_a_bad_row(item):
    assert import_task_schedule(item) == INHERIT


def test_import_drops_an_unreadable_bound_but_keeps_the_mode():
    got = import_task_schedule({"window_mode": "own", "window_start_at": "kein Datum"})
    assert got == {**INHERIT, "window_mode": "own"}
