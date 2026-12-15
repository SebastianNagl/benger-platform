"""Shape tests for migration 192: penalty lines on grading sheets.

The shared test DB is built from the models, so it already carries both
``penalties`` columns and the version trigger that watches them; ``upgrade()``
must be a no-op there and safe to run twice. ``downgrade()`` removes the
columns and restores migration 190's record function and trigger (so 190's
own downgrade can run after it), and ``upgrade()`` brings back exactly what
the models build.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)


def _load(name: str = "192_task_rubric_penalties"):
    spec = importlib.util.spec_from_file_location(
        f"mig_{name}", os.path.join(VERSIONS, f"{name}.py")
    )
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    ctx = MigrationContext.configure(connection)
    with Operations.context(ctx):
        yield


def _columns(conn, table: str) -> set:
    return {c["name"] for c in inspect(conn).get_columns(table)}


def _record_ddl(conn) -> tuple:
    """The record function and trigger as Postgres reports them."""
    function = conn.execute(
        text(
            "SELECT pg_get_functiondef(oid) FROM pg_proc WHERE proname = 'task_rubric_versions_record'"
        )
    ).scalar_one()
    trigger = conn.execute(
        text(
            "SELECT pg_get_triggerdef(oid), tgdeferrable, tginitdeferred FROM pg_trigger "
            "WHERE NOT tgisinternal AND tgname = 'trg_task_rubric_versions_record'"
        )
    ).one()
    return function, tuple(trigger)


def _commit(conn) -> None:
    conn.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record IMMEDIATE"))
    conn.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record DEFERRED"))


def _sheet(test_db: Session):
    from models import User
    from project_models import Project, Task

    suffix = uuid.uuid4().hex[:8]
    owner = User(
        id=str(uuid.uuid4()),
        username=f"mig192-{suffix}",
        email=f"mig192-{suffix}@example.com",
        hashed_password="x",
        name="Owner 192",
    )
    test_db.add(owner)
    test_db.flush()
    project = Project(id=str(uuid.uuid4()), title="mig192", created_by=owner.id)
    test_db.add(project)
    test_db.flush()
    task = Task(
        id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1
    )
    test_db.add(task)
    test_db.flush()
    sheet_id = str(uuid.uuid4())
    test_db.execute(
        text(
            "INSERT INTO task_rubrics (id, task_id, project_id, criteria, total_points, created_by) "
            "VALUES (:id, :task, :project, '{}'::jsonb, 10, :owner)"
        ),
        {"id": sheet_id, "task": task.id, "project": project.id, "owner": owner.id},
    )
    return sheet_id


class TestMigration192:
    def test_revision_chains_after_191(self):
        mig = _load()
        assert mig.revision == "192_task_rubric_penalties"
        assert mig.down_revision == "191_task_title"

    def test_upgrade_is_a_noop_on_the_model_schema(self, test_db: Session):
        conn = test_db.get_bind()
        before = _record_ddl(conn)
        with _op_context(conn):
            _load().upgrade()
            _load().upgrade()
        assert "penalties" in _columns(conn, "task_rubrics")
        assert "penalties" in _columns(conn, "task_rubric_versions")
        assert _record_ddl(conn) == before
        assert before[1][1:] == (True, True)  # still deferred
        assert "penalties" in before[1][0]

    def test_downgrade_restores_190_and_upgrade_restores_the_models(
        self, test_db: Session
    ):
        from project_models import TaskRubric, TaskRubricVersion

        conn = test_db.get_bind()
        built_by_models = _record_ddl(conn)
        mig = _load()
        with _op_context(conn):
            mig.downgrade()
        assert "penalties" not in _columns(conn, "task_rubrics")
        assert "penalties" not in _columns(conn, "task_rubric_versions")
        function, trigger = _record_ddl(conn)
        assert "penalties" not in function and "penalties" not in trigger[0]
        assert trigger[1:] == (True, True)

        # 190's own downgrade and upgrade run on what 192's downgrade left.
        versions_190 = _load("190_task_rubric_versions")
        with _op_context(conn):
            versions_190.downgrade()
            versions_190.upgrade()
        assert _record_ddl(conn) == (function, trigger)

        with _op_context(conn):
            mig.upgrade()
        assert _record_ddl(conn) == built_by_models
        assert _columns(conn, "task_rubrics") == {
            c.name for c in TaskRubric.__table__.columns
        }
        assert _columns(conn, "task_rubric_versions") == {
            c.name for c in TaskRubricVersion.__table__.columns
        }

    def test_the_upgraded_trigger_records_penalty_changes(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.downgrade()
            mig.upgrade()
        sheet_id = _sheet(test_db)
        _commit(conn)
        conn.execute(
            text(
                "UPDATE task_rubrics SET penalties = "
                '\'{"version": 1, "lines": [{"key": "p1"}]}\'::jsonb WHERE id = :id'
            ),
            {"id": sheet_id},
        )
        _commit(conn)
        rows = conn.execute(
            text(
                "SELECT version, changed_fields, penalties FROM task_rubric_versions "
                "WHERE rubric_id = :id ORDER BY version"
            ),
            {"id": sheet_id},
        ).all()
        assert [tuple(r) for r in rows] == [
            (1, None, None),
            (2, ["penalties"], {"version": 1, "lines": [{"key": "p1"}]}),
        ]
        test_db.expire_all()
