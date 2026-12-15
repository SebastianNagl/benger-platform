"""A schedule per task: ``tasks.window_*`` and ``tasks.time_limit_*``.

An exam project can hold several exams, one per task, and each can need its
own Bearbeitungszeitraum (access window) and Bearbeitungszeit (time limit).
Until now both were project settings only. Two independent switches keep the
two apart, so setting a task's window never drops an inherited time limit and
setting its time limit never opens an inherited window:

- ``window_mode``: NULL inherits the project's window, ``'own'`` uses
  ``window_start_at`` / ``window_end_at`` instead (both NULL = no window, the
  task is always open). An own window replaces the project's for that task.
- ``time_limit_mode``: NULL inherits the project's time limit, ``'own'`` uses
  ``time_limit_seconds`` (NULL = no limit).

Inherited values store no own bounds or seconds (check constraints), and a
partial index on ``project_id`` serves the "does this project have a task
with its own window" question the listings ask. Existing tasks keep NULL
everywhere, so nothing changes until an editor sets a schedule.

Idempotent: every column, constraint and the index is added only when
missing.

Revision ID: 193_task_schedule
Revises: 192_task_rubric_penalties
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "193_task_schedule"
down_revision = "192_task_rubric_penalties"
branch_labels = None
depends_on = None

_TABLE = "tasks"
_INDEX = "ix_tasks_own_window_project"

_COLUMNS = (
    ("window_mode", sa.String(10)),
    ("window_start_at", sa.DateTime(timezone=True)),
    ("window_end_at", sa.DateTime(timezone=True)),
    ("time_limit_mode", sa.String(10)),
    ("time_limit_seconds", sa.Integer()),
)

_CHECKS = (
    ("ck_tasks_window_mode", "window_mode IS NULL OR window_mode = 'own'"),
    (
        "ck_tasks_window_inherit_empty",
        "window_mode IS NOT NULL OR (window_start_at IS NULL AND window_end_at IS NULL)",
    ),
    (
        "ck_tasks_window_bounds",
        "window_start_at IS NULL OR window_end_at IS NULL "
        "OR window_end_at > window_start_at",
    ),
    ("ck_tasks_time_limit_mode", "time_limit_mode IS NULL OR time_limit_mode = 'own'"),
    (
        "ck_tasks_time_limit_inherit_empty",
        "time_limit_mode IS NOT NULL OR time_limit_seconds IS NULL",
    ),
    ("ck_tasks_time_limit_positive", "time_limit_seconds IS NULL OR time_limit_seconds > 0"),
)


def _existing_columns() -> set:
    insp = inspect(op.get_bind())
    if _TABLE not in insp.get_table_names():
        return set()
    return {col["name"] for col in insp.get_columns(_TABLE)}


def _existing_checks() -> set:
    return {
        c["name"] for c in inspect(op.get_bind()).get_check_constraints(_TABLE) if c.get("name")
    }


def _existing_indexes() -> set:
    return {i["name"] for i in inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    columns = _existing_columns()
    for name, type_ in _COLUMNS:
        if name not in columns:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=True))
    checks = _existing_checks()
    for name, condition in _CHECKS:
        if name not in checks:
            op.create_check_constraint(name, _TABLE, condition)
    if _INDEX not in _existing_indexes():
        op.create_index(
            _INDEX,
            _TABLE,
            ["project_id"],
            postgresql_where=sa.text("window_mode IS NOT NULL"),
        )


def downgrade() -> None:
    if _INDEX in _existing_indexes():
        op.drop_index(_INDEX, table_name=_TABLE)
    checks = _existing_checks()
    for name, _condition in _CHECKS:
        if name in checks:
            op.drop_constraint(name, _TABLE, type_="check")
    columns = _existing_columns()
    for name, _type in reversed(_COLUMNS):
        if name in columns:
            op.drop_column(_TABLE, name)
