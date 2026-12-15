"""Migration 191: ``tasks.title`` and its backfill from ``data.title``.

The shared test DB is built from the models, so the column already exists:
``upgrade()`` must be a clean no-op on the schema, a downgrade drops it and a
re-run adds it back. The backfill fills the titles of exam projects only, from
``data.title`` else ``data.titel`` (never ``name``) and only from a key the
project's label config binds (what a blinded reader already sees), with the
normalization of ``task_labels.normalize_task_title``. Everything runs inside
the test transaction and is rolled back afterwards.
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
from task_labels import normalize_task_title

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


def config(*bindings: str) -> str:
    """A label config rendering each of ``bindings`` (``$key``) as text."""
    texts = "".join(
        f'<Text name="shown{i}" value="{binding}"/>' for i, binding in enumerate(bindings)
    )
    return f'<View>{texts}<TextArea name="answer" toName="shown0"/></View>'


BOTH_KEYS = config("$title", "$titel", "$sachverhalt")


def make_project(db, owner, kind=None, label_config=BOTH_KEYS) -> Project:
    project = Project(
        id=str(uuid.uuid4()),
        title=f"mig191 {kind}",
        created_by=owner.id,
        kind=kind,
        label_config=label_config,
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
    """The SQL backfill stores what ``normalize_task_title(..., truncate=True)``
    (the import rule) makes of the key it reads."""
    exam = make_project(test_db, owner, kind="exam")
    samples = [
        ({"title": "\tTabs\tand  spaces\r\n"}, "title"),
        ({"titel": "  trailing space cut " + "x" * 190}, "titel"),
        ({"title": "   ", "titel": "Second key"}, "titel"),
        ({"title": "Mixed\u00a0nbsp"}, "title"),
    ]
    for index, (data, _) in enumerate(samples, start=1):
        make_task(test_db, exam, data, index)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    assert titles(test_db, exam) == {
        i: normalize_task_title(data[key], truncate=True)
        for i, (data, key) in enumerate(samples, start=1)
    }


def test_backfill_skips_a_project_that_does_not_render_the_title(test_db, owner):
    """A blinded reader of these projects never saw ``data.title``, so the
    title must not show it to them either."""
    hidden = make_project(test_db, owner, kind="exam", label_config=config("$sachverhalt"))
    no_config = make_project(test_db, owner, kind="exam", label_config=None)
    for project in (hidden, no_config):
        make_task(test_db, project, {"title": "Klausur", "titel": "Titel", "sachverhalt": "S"}, 1)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    assert titles(test_db, hidden) == {1: None}
    assert titles(test_db, no_config) == {1: None}


def test_backfill_reads_only_the_bound_key(test_db, owner):
    only_title = make_project(test_db, owner, kind="exam", label_config=config("$title"))
    only_titel = make_project(test_db, owner, kind="exam", label_config=config("$titel"))
    data = {"title": "From title", "titel": "From titel"}
    make_task(test_db, only_title, data, 1)
    make_task(test_db, only_titel, data, 1)
    make_task(test_db, only_titel, {"title": "Hidden"}, 2)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    assert titles(test_db, only_title) == {1: "From title"}
    assert titles(test_db, only_titel) == {1: "From titel", 2: None}


@pytest.mark.parametrize("binding", ["$Title", "$TITLE", "$title.text", "$title[0]"])
def test_backfill_counts_a_binding_as_blinding_does(test_db, owner, binding):
    """Blinding keeps a data key whose case-folded name is the top-level
    segment of a binding, so the backfill reads it in the same cases."""
    exam = make_project(test_db, owner, kind="exam", label_config=config(binding))
    make_task(test_db, exam, {"title": "Klausur"}, 1)

    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    assert titles(test_db, exam) == {1: "Klausur"}


def test_backfill_leaves_data_untouched_and_runs_twice(test_db, owner):
    exam = make_project(test_db, owner, kind="exam")
    task = make_task(test_db, exam, {"title": "Klausur 1", "sachverhalt": "S"}, 1)

    run(test_db.get_bind(), "upgrade")
    run(test_db.get_bind(), "upgrade")
    test_db.expire_all()

    fresh = test_db.get(Task, task.id)
    assert fresh.title == "Klausur 1"
    assert fresh.data == {"title": "Klausur 1", "sachverhalt": "S"}
