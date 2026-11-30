"""Migration 169: the people of the grading review history move to columns.

The shared test DB is built from the models, so it already has the person
columns, the current trigger and the CHECK: ``upgrade()`` must be a no-op
there, twice. To test the backfill, ``downgrade()`` first brings the table
back to the shape of migration 166 (people inside the JSON), entries are
written in that shape, and ``upgrade()`` moves them. Everything runs in the
test's transaction and is rolled back.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
T = "2026-11-21T10:30:00+00:00"
PERSON_COLUMNS = ("reviewed_by_before", "checked_by_before", "reviewed_by_after", "checked_by_after")


def _load(name="169_grading_review_event_people"):
    spec = importlib.util.spec_from_file_location(f"mig_{name}", os.path.join(VERSIONS, f"{name}.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(connection)):
        yield


def _user(db, tag):
    from models import User

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=str(uuid.uuid4()), username=f"mig169{tag}-{suffix}",
        email=f"mig169{tag}-{suffix}@example.com", hashed_password="x", name="Mig 169",
    )
    db.add(user)
    db.flush()
    return user


@pytest.fixture
def seed(test_db: Session):
    from project_models import Project, Task

    owner = _user(test_db, "o")
    project = Project(id=str(uuid.uuid4()), title="mig169", created_by=owner.id)
    test_db.add(project)
    test_db.flush()
    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1)
    test_db.add(task)
    test_db.flush()
    return {
        "db": test_db, "conn": test_db.get_bind(), "project": project, "task": task,
        "teacher": _user(test_db, "t"), "checker": _user(test_db, "c"),
    }


def _insert(seed, *, actor=None, before=None, after=None, context=None, diff=None) -> str:
    event_id = str(uuid.uuid4())
    seed["conn"].execute(
        text(
            "INSERT INTO grading_review_events (id, project_id, task_id, actor_id, event, "
            "review_before, review_after, context, diff) VALUES (:id, :p, :t, :actor, "
            "'released', CAST(:before AS jsonb), CAST(:after AS jsonb), "
            "CAST(:context AS jsonb), CAST(:diff AS jsonb))"
        ),
        {
            "id": event_id, "p": seed["project"].id, "t": seed["task"].id, "actor": actor,
            "before": json.dumps(before) if before is not None else None,
            "after": json.dumps(after) if after is not None else None,
            "context": json.dumps(context) if context is not None else None,
            "diff": json.dumps(diff) if diff is not None else None,
        },
    )
    return event_id


def _row(conn, event_id):
    return conn.execute(
        text("SELECT * FROM grading_review_events WHERE id = :id"), {"id": event_id}
    ).mappings().first()


def _has(conn, sql, **params) -> bool:
    return conn.execute(text(sql), params).first() is not None


class TestShape:
    def test_revision_chains_after_168(self):
        mig = _load()
        assert mig.revision == "169_grading_review_event_people"
        assert mig.down_revision == "168_compliance_assessment_attester"

    def test_the_sql_is_the_models_sql(self):
        """Kept verbatim in the migration; it must not drift from the model."""
        import models

        mig = _load()
        assert mig.APPEND_ONLY_FUNCTION == models.GRADING_REVIEW_EVENTS_APPEND_ONLY_FUNCTION
        assert mig.NO_PEOPLE_IN_JSON == models.GRADING_REVIEW_EVENTS_NO_PEOPLE_IN_JSON
        assert {(j, k): c for j, k, c in mig.PEOPLE} == models.GRADING_REVIEW_PERSON_COLUMNS

    def test_upgrade_is_idempotent_on_existing_schema(self, test_db: Session):
        from models import GradingReviewEvent

        conn = test_db.get_bind()
        with _op_context(conn):
            _load().upgrade()
            _load().upgrade()
        columns = {c["name"]: c for c in inspect(conn).get_columns("grading_review_events")}
        assert set(columns) == {c.name for c in GradingReviewEvent.__table__.columns}
        assert all(columns[c]["nullable"] for c in PERSON_COLUMNS)
        keys = {
            fk["constrained_columns"][0]: fk
            for fk in inspect(conn).get_foreign_keys("grading_review_events")
        }
        for column in PERSON_COLUMNS:
            assert keys[column]["referred_table"] == "users"
            assert keys[column]["options"].get("ondelete") == "SET NULL"
        assert _has(
            conn, "SELECT 1 FROM pg_constraint WHERE conname = :n",
            n="ck_grading_review_events_no_people_in_json",
        )


class TestBackfill:
    def test_people_move_out_of_the_json(self, seed):
        conn, teacher, checker = seed["conn"], seed["teacher"].id, seed["checker"].id
        with _op_context(conn):
            _load().downgrade()
        assert not set(PERSON_COLUMNS) & {
            c["name"] for c in inspect(conn).get_columns("grading_review_events")
        }

        # As migration 166's backfill and the overlay wrote them.
        backfilled = _insert(
            seed, actor=teacher, context={"backfill": True, "released_by": "teacher"},
            after={"status": "released", "released_at": T, "checked_by": checker,
                   "reviewed_by": teacher, "markdown": "Gut."},
        )
        overlay = _insert(
            seed, actor=teacher,
            before={"status": "draft", "checked_by": checker, "reviewed_by": checker},
            after={"status": "released", "checked_by": checker, "reviewed_by": teacher},
            context={"state": "released"},
        )
        gone = _insert(
            seed, after={"status": "draft", "reviewed_by": "someone-gone", "checked_by": None},
        )
        plain = _insert(seed, actor=teacher, after={"status": "released"})
        odd = _insert(seed, after=["reviewed_by"], context={"checked_by": checker})
        markdown = {"field": "markdown", "before": None, "after": "Gut."}
        diffed = _insert(
            seed, actor=teacher, before={"status": "draft"},
            after={"status": "released", "checked_by": teacher},
            diff={
                "changes": [
                    {"field": "reviewed_by", "before": "someone-gone", "after": teacher},
                    markdown,
                    {"field": "checked_by", "before": checker, "after": checker},
                    {"field": "reviewed_by", "before": checker, "after": checker},
                ],
                "reviewed_by": checker,
                "summary": "released",
            },
        )
        only_people = _insert(
            seed, diff={"changes": [{"field": "checked_by", "before": None, "after": checker}]},
        )
        other_diffs = {
            _insert(seed, actor=teacher, diff=d): d
            for d in (
                {"changes": [markdown, "checked_by"]},
                {"changes": {"field": "reviewed_by"}},
                ["reviewed_by"],
            )
        }

        with _op_context(conn):
            _load().upgrade()
            _load().upgrade()  # nothing twice

        row = _row(conn, backfilled)
        assert row["review_after"] == {"status": "released", "released_at": T, "markdown": "Gut."}
        assert (row["reviewed_by_after"], row["checked_by_after"]) == (teacher, checker)
        assert row["reviewed_by_before"] is None and row["checked_by_before"] is None
        assert row["context"] == {"backfill": True, "released_by": "teacher"}
        assert row["actor_id"] == teacher

        row = _row(conn, overlay)
        assert row["review_before"] == {"status": "draft"}
        assert row["review_after"] == {"status": "released"}
        assert (row["reviewed_by_before"], row["checked_by_before"]) == (checker, checker)
        assert (row["reviewed_by_after"], row["checked_by_after"]) == (teacher, checker)

        # An id that is no longer a user stays NULL, as SET NULL would leave it.
        row = _row(conn, gone)
        assert row["review_after"] == {"status": "draft"}
        assert row["reviewed_by_after"] is None and row["checked_by_after"] is None

        row = _row(conn, plain)
        assert row["review_after"] == {"status": "released"}
        assert all(row[c] is None for c in PERSON_COLUMNS)

        # A non-object snapshot is left alone; a person key in context goes.
        row = _row(conn, odd)
        assert row["review_after"] == ["reviewed_by"]
        assert row["context"] == {}

        # A diff loses its people to the columns the snapshots left empty;
        # the first change with an id wins, an id that is no user is NULL.
        row = _row(conn, diffed)
        assert row["diff"] == {"changes": [markdown], "summary": "released"}
        assert row["review_after"] == {"status": "released"}
        assert (row["reviewed_by_before"], row["reviewed_by_after"]) == (None, teacher)
        assert (row["checked_by_before"], row["checked_by_after"]) == (checker, teacher)

        row = _row(conn, only_people)
        assert row["diff"] is None
        assert row["checked_by_after"] == checker

        for event_id, diff in other_diffs.items():
            row = _row(conn, event_id)
            assert row["diff"] == diff
            assert all(row[c] is None for c in PERSON_COLUMNS)

        # The trigger is back on, with the person columns in its exception.
        savepoint = conn.begin_nested()
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(
                text("UPDATE grading_review_events SET checked_by_after = :u WHERE id = :id"),
                {"u": teacher, "id": overlay},
            )
        savepoint.rollback()
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": checker})
        row = _row(conn, overlay)
        assert row["checked_by_before"] is None and row["checked_by_after"] is None
        assert row["reviewed_by_after"] == teacher
        seed["db"].expire_all()

    def test_downgrade_puts_the_people_back(self, seed):
        from models import GradingReviewEvent

        db, conn = seed["db"], seed["conn"]
        teacher, checker = seed["teacher"].id, seed["checker"].id
        event = GradingReviewEvent(
            id=str(uuid.uuid4()), project_id=seed["project"].id, task_id=seed["task"].id,
            actor_id=teacher, event="released", review_before={"status": "draft"},
            review_after={"status": "released"}, reviewed_by_after=teacher,
            checked_by_after=checker,
        )
        db.add(event)
        db.flush()
        with _op_context(conn):
            _load().downgrade()
        row = _row(conn, event.id)
        assert row["review_before"] == {"status": "draft"}
        assert row["review_after"] == {
            "status": "released", "reviewed_by": teacher, "checked_by": checker,
        }
        assert not _has(
            conn, "SELECT 1 FROM pg_constraint WHERE conname = :n",
            n="ck_grading_review_events_no_people_in_json",
        )
        # The trigger of migration 166 is back and still guards the table.
        savepoint = conn.begin_nested()
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(
                text("UPDATE grading_review_events SET event = 'edited' WHERE id = :id"),
                {"id": event.id},
            )
        savepoint.rollback()
        with _op_context(conn):
            _load().upgrade()
        row = _row(conn, event.id)
        assert row["review_after"] == {"status": "released"}
        assert (row["reviewed_by_after"], row["checked_by_after"]) == (teacher, checker)
        db.expire_all()
