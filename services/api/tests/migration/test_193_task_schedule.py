"""Migration 193: the per-task schedule columns, constraints and index.

The shared test DB is built from the models, so everything already exists:
``upgrade()`` must be a clean no-op, a downgrade drops the columns, the
constraints and the index, and a re-run adds them back. The constraints keep
"inherit" and "own" apart: an inherited window stores no bounds, an inherited
time limit no seconds. Everything runs inside the test transaction and is
rolled back afterwards.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError

from models import User
from project_models import Project, Task

API = Path(__file__).resolve().parents[2]
REVISION = "193_task_schedule"
COLUMNS = {"window_mode", "window_start_at", "window_end_at", "time_limit_mode", "time_limit_seconds"}
CHECKS = {
    "ck_tasks_window_mode",
    "ck_tasks_window_inherit_empty",
    "ck_tasks_window_bounds",
    "ck_tasks_time_limit_mode",
    "ck_tasks_time_limit_inherit_empty",
    "ck_tasks_time_limit_positive",
}
INDEX = "ix_tasks_own_window_project"


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_193", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(conn, step: str) -> None:
    mig = migration()
    with Operations.context(MigrationContext.configure(conn)):
        getattr(mig, step)()


def schema(conn):
    insp = sa.inspect(conn)
    return (
        {c["name"] for c in insp.get_columns("tasks")},
        {c["name"] for c in insp.get_check_constraints("tasks")},
        {i["name"] for i in insp.get_indexes("tasks")},
    )


def test_revision_chain():
    mig = migration()
    assert mig.revision == REVISION
    assert mig.down_revision == "192_task_rubric_penalties"


def test_upgrade_is_a_no_op_and_downgrade_round_trips(test_db):
    conn = test_db.connection()
    columns, checks, indexes = schema(conn)
    assert COLUMNS <= columns and CHECKS <= checks and INDEX in indexes

    run(conn, "upgrade")
    assert schema(conn) == (columns, checks, indexes)

    run(conn, "downgrade")
    after_columns, after_checks, after_indexes = schema(conn)
    assert not COLUMNS & after_columns
    assert not CHECKS & after_checks
    assert INDEX not in after_indexes

    run(conn, "upgrade")
    assert schema(conn) == (columns, checks, indexes)


@pytest.fixture
def task(test_db):
    owner = User(
        id=f"mig193-{uuid.uuid4().hex[:8]}",
        username=f"mig193-{uuid.uuid4().hex[:8]}@test.com",
        email=f"mig193-{uuid.uuid4().hex[:8]}@test.com",
        name="Migration 193",
        hashed_password="x",
        is_active=True,
    )
    test_db.add(owner)
    test_db.flush()
    project = Project(
        id=str(uuid.uuid4()), title="mig193", created_by=owner.id, label_config="<View/>"
    )
    test_db.add(project)
    test_db.flush()
    row = Task(id=str(uuid.uuid4()), project_id=project.id, data={"x": 1}, inner_id=1)
    test_db.add(row)
    test_db.flush()
    return row


NOW = datetime.now(timezone.utc)


@pytest.mark.parametrize(
    "values",
    [
        {"window_mode": "custom"},
        {"window_start_at": NOW},  # bounds of an inherited window
        {"window_mode": "own", "window_start_at": NOW, "window_end_at": NOW - timedelta(hours=1)},
        {"time_limit_mode": "minutes"},
        {"time_limit_seconds": 60},  # seconds of an inherited limit
        {"time_limit_mode": "own", "time_limit_seconds": 0},
    ],
)
def test_constraints_refuse_an_inconsistent_schedule(test_db, task, values):
    nested = test_db.begin_nested()
    with pytest.raises(IntegrityError):
        test_db.execute(sa.update(Task).where(Task.id == task.id).values(**values))
        test_db.flush()
    nested.rollback()


def test_constraints_accept_inherit_and_own(test_db, task):
    for values in (
        {"window_mode": "own"},
        {"window_mode": "own", "window_start_at": NOW, "window_end_at": NOW + timedelta(hours=2)},
        {"time_limit_mode": "own"},
        {"time_limit_mode": "own", "time_limit_seconds": 3600},
        {
            "window_mode": None,
            "window_start_at": None,
            "window_end_at": None,
            "time_limit_mode": None,
            "time_limit_seconds": None,
        },
    ):
        test_db.execute(sa.update(Task).where(Task.id == task.id).values(**values))
        test_db.flush()
