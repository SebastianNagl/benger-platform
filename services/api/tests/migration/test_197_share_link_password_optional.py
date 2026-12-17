"""Migration 197: share links without a password.

Existing links keep requiring their password (``password_required`` TRUE),
links created afterwards default to FALSE, and ``password_hash`` becomes
nullable. ``project_share_links`` is shadowed by a temporary copy with the
pre-197 shape, so the shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "197_share_link_password_optional"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "project_share_links",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("password_hash", sa.String, nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(
        sa.text("INSERT INTO project_share_links (id, password_hash) VALUES ('old', 'hash')")
    )
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_197", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn):
    return {c["name"]: c for c in sa.inspect(conn).get_columns("project_share_links")}


def test_revision_chains_after_196():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "196_invite_links"


def test_existing_links_keep_their_password_new_ones_default_to_none(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    assert _columns(connection)["password_hash"]["nullable"] is True
    assert _columns(connection)["password_required"]["nullable"] is False
    connection.execute(sa.text("INSERT INTO project_share_links (id) VALUES ('new')"))
    rows = dict(
        connection.execute(
            sa.text("SELECT id, password_required FROM project_share_links")
        ).fetchall()
    )
    assert rows == {"old": True, "new": False}


def test_downgrade_closes_links_without_password(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        connection.execute(sa.text("INSERT INTO project_share_links (id) VALUES ('open')"))
        mig.downgrade()
        mig.downgrade()
    columns = _columns(connection)
    assert "password_required" not in columns
    assert columns["password_hash"]["nullable"] is False
    rows = {
        row.id: row
        for row in connection.execute(
            sa.text("SELECT id, password_hash, revoked_at FROM project_share_links")
        )
    }
    assert rows["old"].revoked_at is None and rows["old"].password_hash == "hash"
    assert rows["open"].revoked_at is not None
