"""Timed access windows and time limits: the pure, shared predicates.

A project carrying ``window_start_at`` / ``window_end_at`` is only writable
(annotate / generate / evaluate) between them, and its task data is hidden
before ``window_start_at`` — for the *access group* only; anyone who can edit
the project is exempt. Both columns NULL ⇒ no window ⇒ always open.

A task can carry its own schedule (migration 192), with two independent
switches. ``window_mode = 'own'`` replaces the project's window for that task
by the task's ``window_start_at`` / ``window_end_at`` (both NULL = no window);
NULL inherits the project's. ``time_limit_mode = 'own'`` replaces the
project's time limit by the task's ``time_limit_seconds`` (NULL = no limit);
NULL inherits the project's. The ``effective_*`` / ``task_*`` functions below
are the one place that combines the two levels.

The state functions are pure (columns + ``now`` → answer, no DB, no raise)
and live in ``/shared`` so BOTH the api (request gating) and the workers
(auto-submit timer, which bypasses the API and must honor the window) compute
the state identically. The SQL clause builders at the end express the same
rules for queries over ``Task``. The api-side *enforcement* wrappers that add
the editor-exemption check and raise ``HTTPException`` live in
``services/api/services/project_access.py`` and call these.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

#: ``tasks.window_mode`` / ``tasks.time_limit_mode`` value of a task that uses
#: its own value instead of the project's (NULL inherits).
OWN = "own"

#: The time limit a project that enables the limit without a number gets.
#: The extended timer has always fallen back to it; stating it here makes it
#: the effective value every reader sees instead of a hidden default.
FALLBACK_TIME_LIMIT_SECONDS = 300


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def window_state(
    start: Optional[datetime], end: Optional[datetime], now: Optional[datetime] = None
) -> str:
    """``"none" | "upcoming" | "open" | "closed"`` for a pair of bounds."""
    if start is None and end is None:
        return "none"
    if now is None:
        now = datetime.now(timezone.utc)
    start, end, now = _aware(start), _aware(end), _aware(now)
    if start is not None and now < start:
        return "upcoming"
    if end is not None and now > end:
        return "closed"
    return "open"


def project_window_state(project, now: Optional[datetime] = None) -> str:
    """Return ``"none" | "upcoming" | "open" | "closed"`` for a project's window.

    ``none`` when neither bound is set. Pure function of the two columns +
    ``now`` (defaults to UTC now).
    """
    return window_state(
        getattr(project, "window_start_at", None),
        getattr(project, "window_end_at", None),
        now,
    )


def project_reads_allowed(project, now: Optional[datetime] = None) -> bool:
    """Whether task/annotation DATA may be read now (blocked only pre-open)."""
    return project_window_state(project, now) != "upcoming"


def project_writes_allowed(project, now: Optional[datetime] = None) -> bool:
    """Whether annotate / generate / evaluate WRITES are allowed now."""
    return project_window_state(project, now) in ("none", "open")


# ── Per-task schedule ────────────────────────────────────────────────────────


def task_has_own_window(task) -> bool:
    """Whether ``task`` replaces the project's window by its own."""
    return task is not None and getattr(task, "window_mode", None) == OWN


def effective_window(project, task) -> Tuple[Optional[datetime], Optional[datetime], str]:
    """``(start, end, source)`` of the window that governs ``task``.

    ``source`` is ``"task"`` when the task has its own window, else
    ``"project"`` (also for ``task=None``, a question about the project).
    """
    if task_has_own_window(task):
        return (
            getattr(task, "window_start_at", None),
            getattr(task, "window_end_at", None),
            "task",
        )
    return (
        getattr(project, "window_start_at", None),
        getattr(project, "window_end_at", None),
        "project",
    )


def task_window_state(project, task, now: Optional[datetime] = None) -> str:
    """The state of the window that governs ``task`` (see :func:`window_state`)."""
    start, end, _source = effective_window(project, task)
    return window_state(start, end, now)


def task_reads_allowed(project, task, now: Optional[datetime] = None) -> bool:
    """Whether the task's data may be read now (blocked only pre-open)."""
    return task_window_state(project, task, now) != "upcoming"


def task_writes_allowed(project, task, now: Optional[datetime] = None) -> bool:
    """Whether answers to the task may be written now."""
    return task_window_state(project, task, now) in ("none", "open")


def project_time_limit_seconds(project) -> Optional[int]:
    """The project's own time limit in seconds, or None when it sets none."""
    if not getattr(project, "annotation_time_limit_enabled", False):
        return None
    seconds = getattr(project, "annotation_time_limit_seconds", None)
    return int(seconds) if seconds else FALLBACK_TIME_LIMIT_SECONDS


def effective_time_limit_seconds(project, task) -> Optional[int]:
    """The time limit that governs ``task`` in seconds, or None for none.

    A task with ``time_limit_mode = 'own'`` uses its ``time_limit_seconds``
    (NULL = no limit); otherwise the project's limit applies.
    """
    if task is not None and getattr(task, "time_limit_mode", None) == OWN:
        seconds = getattr(task, "time_limit_seconds", None)
        return int(seconds) if seconds else None
    return project_time_limit_seconds(project)


def _iso(value: Optional[datetime]) -> Optional[str]:
    value = _aware(value)
    return value.isoformat() if value is not None else None


def task_schedule_payload(project, task, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The schedule keys every task payload carries.

    The task's own settings (``window_mode``, ``window_start_at``,
    ``window_end_at``, ``time_limit_mode``, ``time_limit_seconds``) and the
    effective values that govern it (``effective_window_start_at``,
    ``effective_window_end_at``, ``window_source``, ``window_state``,
    ``effective_time_limit_seconds``).
    """
    start, end, source = effective_window(project, task)
    return {
        "window_mode": getattr(task, "window_mode", None),
        "window_start_at": _iso(getattr(task, "window_start_at", None)),
        "window_end_at": _iso(getattr(task, "window_end_at", None)),
        "time_limit_mode": getattr(task, "time_limit_mode", None),
        "time_limit_seconds": getattr(task, "time_limit_seconds", None),
        "effective_window_start_at": _iso(start),
        "effective_window_end_at": _iso(end),
        "window_source": source,
        "window_state": window_state(start, end, now),
        "effective_time_limit_seconds": effective_time_limit_seconds(project, task),
    }


def _parse_datetime(value) -> Optional[datetime]:
    if isinstance(value, datetime):
        return _aware(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return _aware(datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def import_task_schedule(item) -> Dict[str, Any]:
    """The schedule columns an imported task row carries (top-level keys
    next to ``data``, as :func:`serializers.serialize_task` writes them).

    Lenient like the other import fields: an unknown mode, an unreadable
    or inverted window or a non-positive limit falls back to inheriting the
    project's value, so a bad row never fails the import and never stores
    a schedule the database would refuse.
    """
    out: Dict[str, Any] = {
        "window_mode": None,
        "window_start_at": None,
        "window_end_at": None,
        "time_limit_mode": None,
        "time_limit_seconds": None,
    }
    if not isinstance(item, dict):
        return out
    if item.get("window_mode") == OWN:
        start = _parse_datetime(item.get("window_start_at"))
        end = _parse_datetime(item.get("window_end_at"))
        if start is None or end is None or end > start:
            out.update(window_mode=OWN, window_start_at=start, window_end_at=end)
    if item.get("time_limit_mode") == OWN:
        seconds = item.get("time_limit_seconds")
        if seconds is None:
            out["time_limit_mode"] = OWN
        elif isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0:
            out.update(time_limit_mode=OWN, time_limit_seconds=seconds)
    return out


# ── SQL ──────────────────────────────────────────────────────────────────────
# The same rules as SQL over ``Task``. ``now`` defaults to the database's
# ``now()`` (the transaction start), the clock the participant filters have
# always used. The project's bounds are read through a subquery correlated to
# ``Task.project_id``, so the clauses work with and without a join to
# ``Project``.


def _sql_now(now):
    from sqlalchemy import func, literal

    return func.now() if now is None else literal(now)


def _project_column(column):
    from sqlalchemy import select

    from project_models import Project, Task

    return (
        select(column)
        .where(Project.id == Task.project_id)
        .correlate(Task)
        .scalar_subquery()
    )


def _effective_bound_sql(task_column, project_column):
    from sqlalchemy import case

    from project_models import Task

    return case(
        (Task.window_mode == OWN, task_column),
        else_=_project_column(project_column),
    )


def task_effective_start_sql():
    """SQL expression: the effective window start of ``Task``."""
    from project_models import Project, Task

    return _effective_bound_sql(Task.window_start_at, Project.window_start_at)


def task_effective_end_sql():
    """SQL expression: the effective window end of ``Task``."""
    from project_models import Project, Task

    return _effective_bound_sql(Task.window_end_at, Project.window_end_at)


def task_readable_sql(now=None):
    """SQL condition over ``Task``: its effective window lets data be read."""
    from sqlalchemy import or_

    start = task_effective_start_sql()
    return or_(start.is_(None), start <= _sql_now(now))


def task_writable_sql(now=None):
    """SQL condition over ``Task``: its effective window lets answers be written."""
    from sqlalchemy import and_, or_

    end = task_effective_end_sql()
    return and_(task_readable_sql(now), or_(end.is_(None), end >= _sql_now(now)))


def project_task_started_sql(project_model=None, now=None):
    """SQL condition over ``Project``: some task of it may be read now.

    True when the project's own window has started (or it has none) and not
    every task replaces it by an own window, or when a task's own window has
    started (or is empty). A project without tasks follows its own window.
    The participant grants use it: an org member reaches an exam once one of
    its exams has opened.
    """
    from sqlalchemy import and_, exists, or_

    from project_models import Project, Task

    project_model = project_model if project_model is not None else Project
    sql_now = _sql_now(now)
    project_started = or_(
        project_model.window_start_at.is_(None), project_model.window_start_at <= sql_now
    )
    inheriting_task = exists().where(
        Task.project_id == project_model.id, Task.window_mode.is_(None)
    )
    any_task = exists().where(Task.project_id == project_model.id)
    own_started = exists().where(
        Task.project_id == project_model.id,
        Task.window_mode == OWN,
        or_(Task.window_start_at.is_(None), Task.window_start_at <= sql_now),
    )
    return or_(
        and_(project_started, or_(inheriting_task, ~any_task)),
        own_started,
    )
