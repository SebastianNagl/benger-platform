"""Migration 191: ``tasks.title`` and its backfill from ``data.title``.

The shared test DB is built from the models, so the column already exists:
``upgrade()`` must be a clean no-op on the schema, a downgrade drops it and a
re-run adds it back. The backfill fills the titles of exam projects only, from
``data.title`` else ``data.titel`` (never ``name``), with the normalization of
``task_labels.normalize_task_title``. Everything runs inside the test
transaction and is rolled back afterwards.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from models import User
from project_models import Project, Task
from task_labels import legacy_data_title

API = Path(__file__).resolve().parents[2]
REVISION = "191_task_title"


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_191", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(conn, step: str) -> None:
    mig = migration()
    with Operations.context(MigrationContext.configure(conn)):
        getattr(mig, step)()


def task_columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("tasks")}


@pytest.fixture
def owner(test_db):
    user = User(
        id=f"mig191-{uuid.uuid4().hex[:8]}",
        username=f"mig191-{uuid.uuid4().hex[:8]}@test.com",
        email=f"mig191-{uuid.uuid4().hex[:8]}@test.com",
        name="Migration 191",
        hashed_password="x",
        is_active=True,
    )
    test_db.add(user)
    test_db.flush()
    return user


def make_project(db, owner, kind=None) -> Project:
    project = Project(
        id=str(uuid.uuid4()), title=f"mig191 {kind}", created_by=owner.id, kind=kind
    )
    db.add(project)
    db.flush()
    return project


def make_task(db, project, data, inner_id, title=None) -> Task:
    task = Task(
        id=str(uuid.uuid4()),
        project_id=project.id,
        data=data,
        inner_id=inner_id,
        title=title,
    )
    db.add(task)
    db.flush()
    return task


def titles(db, project) -> dict:
    rows = db.execute(
        sa.text("SELECT inner_id, title FROM tasks WHERE project_id = :p"),
        {"p": project.id},
    ).all()
    return dict(rows)


def test_revision_chains_after_190():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "190_task_rubric_versions"


def test_upgrade_is_idempotent_on_existing_schema(test_db):
    conn = test_db.get_bind()
    run(conn, "upgrade")
    run(conn, "upgrade")
    column = task_columns(conn)["title"]
    assert column["nullable"] is True
    assert column["type"].length == 200


def test_downgrade_then_upgrade(test_db):
    conn = test_db.get_bind()
    run(conn, "downgrade")
    assert "title" not in task_columns(conn)
    run(conn, "upgrade")
    assert "title" in task_columns(conn)


def test_backfill_fills_exam_titles_only(test_db, owner):
    exam = make_project(test_db, owner, kind="exam")
    research = make_project(test_db, owner, kind=None)
    long_title = "Ü" * 250
    make_task(test_db, exam, {"title": "  Klausur\n Sachenrecht  "}, 1)
    make_task(test_db, exam, {"titel": "Klausur Schuldrecht"}, 2)
    make_task(test_db, exam, {"title": "", "titel": "Fallback"}, 3)
    make_task(test_db, exam, {"title": 42, "titel": ["x"]}, 4)
    make_task(test_db, exam, {"name": "Erika Mustermann"}, 5)
    make_task(test_db, exam, {"title": "From data"}, 6, title="Set by hand")
    make_task(test_db, exam, {"title": long_title}, 7)
    make_task(test_db, exam, ["not", "an", "object"], 8)
    make_task(test_db, research, {"title": "A dataset field"}, 1)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    assert titles(test_db, exam) == {
        1: "Klausur Sachenrecht",
        2: "Klausur Schuldrecht",
        3: "Fallback",
        4: None,
        5: None,
        6: "Set by hand",
        7: "Ü" * 200,
        8: None,
    }
    assert titles(test_db, research) == {1: None}


def test_backfill_matches_the_python_normalization(test_db, owner):
    """The SQL backfill and ``legacy_data_title`` agree, so a title read from
    ``data`` by a fallback reader equals the backfilled one."""
    exam = make_project(test_db, owner, kind="exam")
    samples = [
        {"title": "\tTabs\tand  spaces\r\n"},
        {"titel": "  trailing space cut " + "x" * 190},
        {"title": "   ", "titel": "Second key"},
        {"title": "Mixed nbsp"},
    ]
    for index, data in enumerate(samples, start=1):
        make_task(test_db, exam, data, index)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    got = titles(test_db, exam)
    assert got == {i: legacy_data_title(d) for i, d in enumerate(samples, start=1)}


def test_backfill_leaves_data_untouched_and_runs_twice(test_db, owner):
    exam = make_project(test_db, owner, kind="exam")
    task = make_task(test_db, exam, {"title": "Klausur 1", "sachverhalt": "S"}, 1)

    run(test_db.get_bind(), "upgrade")
    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    fresh = test_db.get(Task, task.id)
    assert fresh.title == "Klausur 1"
    assert fresh.data == {"title": "Klausur 1", "sachverhalt": "S"}
