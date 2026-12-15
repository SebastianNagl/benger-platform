"""Shape and backfill tests for migration 190: the versions of grading sheets.

The shared test DB already carries the table and (through the metadata's
``after_create`` listener) both triggers, so ``upgrade()`` only backfills
there and must be safe to run twice. The backfill gives every sheet without
a version its current state as version 1 (``change = 'backfill'``) with the
lineage root found through ``generation_metadata.cloned_from`` (only a sheet
of the same project counts as the parent); a re-run adds nothing.
``downgrade()`` removes the table, the triggers and the functions, and a
re-run ``upgrade()`` rebuilds them.

The test session never commits, so the deferred record trigger never fires
on the rows seeded here: they stand for sheets that existed before the
migration.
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


def _load(name: str = "190_task_rubric_versions"):
    spec = importlib.util.spec_from_file_location(f"mig_{name}", os.path.join(VERSIONS, f"{name}.py"))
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


def _triggers(conn) -> set:
    return set(
        conn.execute(
            text(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname IN "
                "('trg_task_rubric_versions_record', 'trg_task_rubric_versions_append_only')"
            )
        ).scalars()
    )


def _installed_ddl(conn) -> dict:
    """The definitions Postgres reports for the two functions and the two
    triggers, with whether each trigger is deferred."""
    functions = dict(
        conn.execute(
            text(
                "SELECT proname, pg_get_functiondef(oid) FROM pg_proc WHERE proname IN "
                "('task_rubric_versions_record', 'task_rubric_versions_append_only')"
            )
        ).all()
    )
    triggers = {
        row[0]: tuple(row[1:])
        for row in conn.execute(
            text(
                "SELECT tgname, pg_get_triggerdef(oid), tgdeferrable, tginitdeferred "
                "FROM pg_trigger WHERE NOT tgisinternal AND tgname IN "
                "('trg_task_rubric_versions_record', 'trg_task_rubric_versions_append_only')"
            )
        ).all()
    }
    assert len(functions) == 2 and len(triggers) == 2
    return {"functions": functions, "triggers": triggers}


def _seed(test_db: Session):
    """A sheet, its clone, the clone's clone, a clone of a sheet that is gone,
    a clone of a sheet of another project and an unrelated sheet, all of one
    task."""
    from models import User
    from project_models import Project, Task, TaskRubric

    suffix = uuid.uuid4().hex[:8]
    owner = User(
        id=str(uuid.uuid4()), username=f"mig190-{suffix}", email=f"mig190-{suffix}@example.com",
        hashed_password="x", name="Owner 190",
    )
    test_db.add(owner)
    test_db.flush()
    project = Project(id=str(uuid.uuid4()), title="mig190", created_by=owner.id)
    test_db.add(project)
    test_db.flush()
    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1)
    test_db.add(task)
    test_db.flush()

    other_project = Project(id=str(uuid.uuid4()), title="mig190-other", created_by=owner.id)
    test_db.add(other_project)
    test_db.flush()
    other_task = Task(
        id=str(uuid.uuid4()), project_id=other_project.id, data={"text": "y"}, inner_id=1
    )
    test_db.add(other_task)
    test_db.flush()

    def sheet(of=task, **fields):
        row = TaskRubric(
            id=str(uuid.uuid4()), task_id=of.id, project_id=of.project_id,
            criteria={"s01": {"name": "A", "rubric": "r", "max_score": 10}}, total_points=10,
            created_by=owner.id, **fields,
        )
        test_db.add(row)
        test_db.flush()
        return row

    root = sheet(status="archived", source="llm", title="Erzeugt")
    clone = sheet(
        status="archived", source="llm_edited",
        generation_metadata={"cloned_from": root.id, "superseded_by": "next"},
    )
    grandchild = sheet(
        status="active", source="llm_edited", review_state="confirmed",
        reviewed_by=owner.id, generation_metadata={"cloned_from": clone.id},
    )
    orphan = sheet(source="human", generation_metadata={"cloned_from": "gone-sheet"})
    foreign = sheet(of=other_task, source="llm")
    imported = sheet(source="llm_edited", generation_metadata={"cloned_from": foreign.id})
    plain = sheet(source="human", generation_metadata=["not", "an", "object"])
    return owner, task, {
        "root": root, "clone": clone, "grandchild": grandchild, "orphan": orphan,
        "imported": imported, "plain": plain,
    }


def _versions(conn, rubric_id):
    return conn.execute(
        text("SELECT * FROM task_rubric_versions WHERE rubric_id = :id ORDER BY version"),
        {"id": rubric_id},
    ).mappings().all()


class TestMigration190Shape:
    def test_revision_chains_after_189(self):
        mig = _load()
        assert mig.revision == "190_task_rubric_versions"
        assert mig.down_revision == "189_generation_failure_details"

    def test_upgrade_is_idempotent_on_existing_schema(self, test_db: Session):
        from project_models import TaskRubricVersion

        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()
        columns = {c["name"] for c in inspect(conn).get_columns("task_rubric_versions")}
        assert columns == {c.name for c in TaskRubricVersion.__table__.columns}
        assert {i["name"] for i in inspect(conn).get_indexes("task_rubric_versions")} >= {
            "ix_task_rubric_versions_task_id",
            "ix_task_rubric_versions_project_id",
            "ix_task_rubric_versions_lineage_root_id",
            "ix_task_rubric_versions_project_created",
        }
        assert _triggers(conn) == {
            "trg_task_rubric_versions_record",
            "trg_task_rubric_versions_append_only",
        }
        deferred = conn.execute(
            text(
                "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
                "WHERE tgname = 'trg_task_rubric_versions_record'"
            )
        ).scalar_one()
        assert deferred is True

    def test_the_migration_creates_what_the_models_create(self, test_db: Session):
        """The schema built from the models (the metadata's ``after_create``
        listener) is the reference: after ``downgrade()`` and ``upgrade()``
        the database holds the same columns, functions and triggers."""
        from project_models import TaskRubricVersion

        conn = test_db.get_bind()
        built_by_models = _installed_ddl(conn)
        mig = _load()
        # Migration 192 changed the record trigger and added a column to the
        # table, so the chain steps down through it first and back up after,
        # as alembic would.
        penalties = _load("192_task_rubric_penalties")
        with _op_context(conn):
            penalties.downgrade()
            mig.downgrade()
            mig.upgrade()
            penalties.upgrade()
        assert _installed_ddl(conn) == built_by_models
        columns = {c["name"] for c in inspect(conn).get_columns("task_rubric_versions")}
        assert columns == {c.name for c in TaskRubricVersion.__table__.columns}

    def test_downgrade_then_upgrade_rebuilds(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            _load("192_task_rubric_penalties").downgrade()
            mig.downgrade()
        assert "task_rubric_versions" not in inspect(conn).get_table_names()
        assert _triggers(conn) == set()
        assert conn.execute(
            text(
                "SELECT 1 FROM pg_proc WHERE proname IN "
                "('task_rubric_versions_record', 'task_rubric_versions_append_only')"
            )
        ).first() is None
        with _op_context(conn):
            mig.upgrade()
        assert "task_rubric_versions" in inspect(conn).get_table_names()
        assert len(_triggers(conn)) == 2


class TestBackfill:
    def test_every_sheet_gets_its_current_state_with_its_lineage(self, test_db: Session):
        owner, task, sheets = _seed(test_db)
        conn = test_db.get_bind()
        with _op_context(conn):
            _load().upgrade()

        for name, sheet in sheets.items():
            [version] = _versions(conn, sheet.id)
            assert version["version"] == 1, name
            assert version["change"] == "backfill", name
            assert version["changed_fields"] is None
            assert version["task_id"] == task.id
            assert version["status"] == sheet.status and version["source"] == sheet.source
            assert version["criteria"] == sheet.criteria and version["total_points"] == 10
            # Nobody is named for a state whose author is unknown.
            assert version["actor_id"] is None and version["actor_source"] is None

        root = sheets["root"].id
        lineage = {
            name: (row["lineage_root_id"], row["cloned_from"])
            for name, sheet in sheets.items()
            for row in _versions(conn, sheet.id)
        }
        assert lineage == {
            "root": (root, None),
            "clone": (root, root),
            "grandchild": (root, sheets["clone"].id),
            "orphan": (sheets["orphan"].id, None),
            "imported": (sheets["imported"].id, None),
            "plain": (sheets["plain"].id, None),
        }
        grandchild = _versions(conn, sheets["grandchild"].id)[0]
        assert grandchild["review_state"] == "confirmed"
        assert grandchild["reviewed_by"] == owner.id

    def test_a_rerun_adds_nothing(self, test_db: Session):
        _, _, sheets = _seed(test_db)
        conn = test_db.get_bind()
        with _op_context(conn):
            _load().upgrade()
            _load().upgrade()
        for sheet in sheets.values():
            assert len(_versions(conn, sheet.id)) == 1

    def test_the_trigger_continues_after_the_backfill(self, test_db: Session):
        owner, _, sheets = _seed(test_db)
        conn = test_db.get_bind()
        with _op_context(conn):
            _load().upgrade()
        conn.execute(
            text("SELECT set_config('benger.actor_id', :a, true)"), {"a": owner.id}
        )
        conn.execute(
            text("UPDATE task_rubrics SET status = 'archived' WHERE id = :id"),
            {"id": sheets["grandchild"].id},
        )
        conn.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record IMMEDIATE"))
        conn.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record DEFERRED"))
        rows = _versions(conn, sheets["grandchild"].id)
        assert [(r["version"], r["change"], r["status"]) for r in rows] == [
            (1, "backfill", "active"),
            (2, "updated", "archived"),
        ]
        assert rows[1]["changed_fields"] == ["status"]
        assert rows[1]["lineage_root_id"] == sheets["root"].id
        assert rows[1]["actor_id"] == owner.id
        test_db.expire_all()
