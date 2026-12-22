"""Migration 200: invite links get an optional alias, unique among links
that are not revoked.

``invite_links`` is shadowed by a temporary copy with the pre-200 shape, so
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
REVISION = "200_invite_link_alias"
INDEX = "uq_invite_links_alias_not_revoked"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "invite_links",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO invite_links (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_200", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> set:
    return {c["name"] for c in sa.inspect(conn).get_columns("invite_links")}


def _indexes(conn) -> set:
    return {i["name"] for i in sa.inspect(conn).get_indexes("invite_links")}


def _insert(conn, link_id, alias, revoked=False):
    conn.execute(
        sa.text(
            "INSERT INTO invite_links (id, alias, revoked_at) "
            "VALUES (:id, :alias, CASE WHEN :revoked THEN now() END)"
        ),
        {"id": link_id, "alias": alias, "revoked": revoked},
    )


def test_revision_chains_after_199():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "199_invite_link_optional_expiry"


def test_upgrade_adds_an_empty_alias_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    assert "alias" in _columns(connection)
    assert INDEX in _indexes(connection)
    # Opt-in: an existing link has no alias.
    assert connection.execute(
        sa.text("SELECT alias FROM invite_links WHERE id = 'old'")
    ).scalar() is None


def test_alias_is_unique_among_links_that_are_not_revoked(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
    _insert(connection, "a", "kurs-a")
    # Revoked links and links without an alias are outside the index.
    _insert(connection, "a-revoked-1", "kurs-a", revoked=True)
    _insert(connection, "a-revoked-2", "kurs-a", revoked=True)
    _insert(connection, "plain", None)
    with pytest.raises(sa.exc.IntegrityError):
        with connection.begin_nested():
            _insert(connection, "a-again", "kurs-a")


def test_downgrade_drops_alias_and_index(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        _insert(connection, "a", "kurs-a")
        mig.downgrade()
        mig.downgrade()
    assert "alias" not in _columns(connection)
    assert INDEX not in _indexes(connection)
    assert connection.execute(sa.text("SELECT count(*) FROM invite_links")).scalar() == 2
