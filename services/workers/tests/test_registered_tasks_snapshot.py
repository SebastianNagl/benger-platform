"""The Celery tasks ``tasks.py`` registers, pinned name by name.

``tasks.py`` is split over the ``worker_tasks`` package, and every module of it
registers its tasks onto the one app on import. Queued messages, the beat
schedule and the extension overlays address a task by its registered name, and
the routing table sends it to a worker pool by that name, so a split that
renames, drops or re-routes a task would break running deployments quietly.

``contracts/registered_tasks.json`` holds, per task, the queue it routes to, its
run signature (parameter names, kinds and defaults) and the options that decide
how the worker runs it (retry, time limits, acknowledgement); it also holds the
beat schedule. Changing a task on
purpose means regenerating the file with::

    UPDATE_REGISTERED_TASKS=1 pytest tests/test_registered_tasks_snapshot.py
"""

import inspect
import json
import os
from pathlib import Path

import pytest

SNAPSHOT = Path(__file__).resolve().parent / "contracts" / "registered_tasks.json"

_OPTIONS = (
    "acks_late",
    "reject_on_worker_lost",
    "soft_time_limit",
    "time_limit",
    "max_retries",
    "default_retry_delay",
    "rate_limit",
    "ignore_result",
    "autoretry_for",
    "retry_backoff",
    "retry_jitter",
)


def _jsonable(value):
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(), key=str)}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return getattr(value, "__qualname__", repr(value))


def _call_signature(fn) -> str:
    """Parameter names, kinds and defaults: what a queued message's args and
    kwargs bind against. Annotations are left out, since their text depends
    on the Python version (``Optional[int]`` against ``int | None``)."""
    sig = inspect.signature(fn)
    return str(sig.replace(
        parameters=[p.replace(annotation=inspect.Parameter.empty) for p in sig.parameters.values()],
        return_annotation=inspect.Signature.empty,
    ))


def describe_registered_tasks():
    import celery_queues
    import tasks  # noqa: F401  -- importing registers every task onto the app

    from worker_celery import app

    registered = {}
    for name in sorted(app.tasks):
        if not name.startswith(("tasks.", "emails.")):
            continue
        task = app.tasks[name]
        registered[name] = {
            "queue": celery_queues.queue_for(name),
            "signature": _call_signature(task.run),
            "options": {opt: _jsonable(getattr(task, opt, None)) for opt in _OPTIONS},
        }
    beat = {
        key: {"task": entry["task"], "schedule": _jsonable(entry.get("schedule")), "options": _jsonable(entry.get("options"))}
        for key, entry in sorted(app.conf.beat_schedule.items())
    }
    return {"tasks": registered, "beat_schedule": beat}


def test_registered_tasks_match_snapshot():
    current = describe_registered_tasks()
    if os.environ.get("UPDATE_REGISTERED_TASKS"):
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip("snapshot regenerated")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert sorted(current["tasks"]) == sorted(expected["tasks"]), (
        "registered task names changed; queued messages and overlays address tasks by name"
    )
    assert current["beat_schedule"] == expected["beat_schedule"]
    for name, described in expected["tasks"].items():
        assert current["tasks"][name] == described, f"{name} is routed or configured differently"
