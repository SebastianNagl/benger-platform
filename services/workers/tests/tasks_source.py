"""The source text of the worker's Celery tasks, for source-contract tests.

``tasks.py`` is the ``celery -A tasks`` entry point; the tasks and their helpers
live in the ``worker_tasks`` package next to it. A test that pins a decision in
the task code reads all of it through :func:`tasks_source`, so it keeps holding
wherever a function sits.
"""

from pathlib import Path

WORKERS = Path(__file__).resolve().parent.parent


def tasks_source() -> str:
    paths = [WORKERS / "tasks.py", *sorted((WORKERS / "worker_tasks").glob("*.py"))]
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)
