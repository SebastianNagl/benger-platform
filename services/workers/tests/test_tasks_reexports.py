"""Every name ``tasks`` exposed before the ``worker_tasks`` split still resolves.

Extension overlays, ``mock.patch("tasks.<name>")`` targets and the tests import
helpers and constants straight from ``tasks``, so the split re-exports them
from ``tasks.py``. ``contracts/tasks_namespace.json`` is the independent
reference: the non-dunder top-level names of the original, unsplit
``tasks.py`` (commit ea6af3e2), taken from a real import with the database
available, so the mock fallbacks bound only when that import fails are not in
it. A name dropped from the re-exports fails here even when the function still
exists somewhere in ``worker_tasks``.
"""

import json
from pathlib import Path

CONTRACT = Path(__file__).resolve().parent / "contracts" / "tasks_namespace.json"


def test_every_pre_split_name_is_importable_from_tasks():
    import tasks

    expected = json.loads(CONTRACT.read_text(encoding="utf-8"))["names"]
    assert len(expected) > 100  # guards against an emptied contract
    missing = [name for name in expected if not hasattr(tasks, name)]
    assert not missing, f"names no longer importable from tasks: {missing}"


def test_reexported_tasks_are_the_registered_tasks():
    """A re-exported task must be the object the app runs, not a stale copy."""
    import tasks
    from worker_celery import app

    for name in ("recompute_aggregates", "run_evaluation", "generate_llm_responses", "import_project"):
        task = getattr(tasks, name)
        assert app.tasks[task.name].run == task.run
