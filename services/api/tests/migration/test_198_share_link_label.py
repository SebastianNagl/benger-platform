"""Migration 198: an optional label on project share links.

``project_share_links`` is shadowed by a temporary copy with the pre-198
shape, so the shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "198_share_link_label"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "project_share_links",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO project_share_links (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_198", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn):
    return {c["name"]: c for c in sa.inspect(conn).get_columns("project_share_links")}


def test_revision_chains_after_197():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert (
        scripts.get_revision(REVISION).down_revision
        == "197_share_link_password_optional"
    )


def test_upgrade_adds_a_nullable_label_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    label = _columns(connection)["label"]
    assert label["nullable"] is True
    assert label["type"].length == 200
    connection.execute(
        sa.text("INSERT INTO project_share_links (id, label) VALUES ('new', 'Kurs A')")
    )
    rows = dict(
        connection.execute(sa.text("SELECT id, label FROM project_share_links")).fetchall()
    )
    assert rows == {"old": None, "new": "Kurs A"}


def test_downgrade_drops_the_label_and_keeps_the_links(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        connection.execute(
            sa.text("UPDATE project_share_links SET label = 'Kurs A' WHERE id = 'old'")
        )
        mig.downgrade()
        mig.downgrade()
    assert "label" not in _columns(connection)
    ids = connection.execute(sa.text("SELECT id FROM project_share_links")).scalars().all()
    assert ids == ["old"]
