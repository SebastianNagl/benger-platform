"""Migration 201: annotations get the late mark ``submitted_late``.

``annotations`` is shadowed by a temporary copy with the pre-201 shape, so
the shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "201_annotation_submitted_late"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "annotations",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("auto_submitted", sa.Boolean, nullable=False, server_default="false"),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO annotations (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_201", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("annotations")}


def test_revision_chains_after_200():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "200_invite_link_alias"


def test_upgrade_adds_a_false_mark_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    column = _columns(connection)["submitted_late"]
    assert column["nullable"] is False
    # Existing submissions are on time.
    assert connection.execute(
        sa.text("SELECT submitted_late FROM annotations WHERE id = 'old'")
    ).scalar() is False
    # New rows that do not name it are on time too.
    connection.execute(sa.text("INSERT INTO annotations (id) VALUES ('new')"))
    assert connection.execute(
        sa.text("SELECT submitted_late FROM annotations WHERE id = 'new'")
    ).scalar() is False


def test_downgrade_drops_the_mark_and_keeps_the_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert "submitted_late" not in _columns(connection)
    assert connection.execute(sa.text("SELECT count(*) FROM annotations")).scalar() == 1
