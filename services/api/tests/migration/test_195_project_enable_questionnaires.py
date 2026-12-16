"""Migration 195: the Fragebögen card switch ``projects.enable_questionnaires``.

Added as NOT NULL, default FALSE (the card is hidden), except for projects
that already have a switched-on questionnaire, which keep the card. A re-run
never overrides a choice made since. ``projects`` and
``project_questionnaires`` are shadowed by temporary copies, so the shared
schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "195_project_enable_questionnaires"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "projects",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    sa.Table(
        "project_questionnaires",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("project_id", sa.String, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO projects (id) VALUES ('none'), ('off'), ('on')"))
    conn.execute(
        sa.text(
            "INSERT INTO project_questionnaires (id, project_id, enabled) VALUES "
            "('q1', 'off', false), ('q2', 'on', false), ('q3', 'on', true)"
        )
    )
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_195", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def switches(conn):
    rows = conn.execute(sa.text("SELECT id, enable_questionnaires FROM projects"))
    return dict(rows.fetchall())


def test_revision_chains_after_194():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert (
        scripts.get_revision(REVISION).down_revision
        == "194_task_evaluation_detail_grade_points"
    )


def test_upgrade_shows_the_card_only_with_a_switched_on_questionnaire(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
    assert switches(connection) == {"none": False, "off": False, "on": True}
    column = {c["name"]: c for c in sa.inspect(connection).get_columns("projects")}[
        "enable_questionnaires"
    ]
    assert column["nullable"] is False
    connection.execute(sa.text("INSERT INTO projects (id) VALUES ('new')"))
    assert switches(connection)["new"] is False


def test_rerun_keeps_choices_made_since(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        connection.execute(
            sa.text("UPDATE projects SET enable_questionnaires = (id = 'none')")
        )
        mig.upgrade()
    assert switches(connection) == {"none": True, "off": False, "on": False}


def test_downgrade_drops_the_column(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    names = {c["name"] for c in sa.inspect(connection).get_columns("projects")}
    assert "enable_questionnaires" not in names
