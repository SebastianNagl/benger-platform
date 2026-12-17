"""Migration 199: invite links may have no expiry date.

``invite_links`` is shadowed by a temporary copy with the pre-199 shape, so
the shared schema is not changed.
"""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "199_invite_link_optional_expiry"
CREATED = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
EXPIRES = datetime(2027, 1, 15, 22, 59, 59, tzinfo=timezone.utc)


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "invite_links",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(
        sa.text("INSERT INTO invite_links (id, created_at, expires_at) VALUES ('old', :c, :e)"),
        {"c": CREATED, "e": EXPIRES},
    )
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_199", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _nullable(conn) -> bool:
    for column in sa.inspect(conn).get_columns("invite_links"):
        if column["name"] == "expires_at":
            return column["nullable"]
    raise AssertionError("expires_at missing")


def _expiry(conn):
    return dict(conn.execute(sa.text("SELECT id, expires_at FROM invite_links")).fetchall())


def test_revision_chains_after_198():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "198_share_link_label"


def test_upgrade_allows_a_link_without_expiry_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    assert _nullable(connection) is True
    connection.execute(
        sa.text("INSERT INTO invite_links (id, created_at) VALUES ('open', :c)"),
        {"c": CREATED},
    )
    assert _expiry(connection) == {"old": EXPIRES, "open": None}


def test_downgrade_gives_open_links_the_former_longest_validity(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        connection.execute(
            sa.text("INSERT INTO invite_links (id, created_at) VALUES ('open', :c)"),
            {"c": CREATED},
        )
        mig.downgrade()
        mig.downgrade()
    assert _nullable(connection) is False
    assert _expiry(connection) == {"old": EXPIRES, "open": CREATED + timedelta(days=366)}
