"""Migration 202: bug reports get the delivery claim ``delivery_claimed_at``.

``bug_reports`` is shadowed by a temporary copy with the pre-202 shape, so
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
REVISION = "202_bug_report_delivery_claim"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "bug_reports",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO bug_reports (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_202", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("bug_reports")}


def test_revision_chains_after_202_lti_grade_sync_claim():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "202_lti_grade_sync_claim"


def test_upgrade_adds_an_unclaimed_column_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    column = _columns(connection)["delivery_claimed_at"]
    assert column["nullable"] is True
    assert isinstance(column["type"], sa.DateTime) and column["type"].timezone
    assert connection.execute(
        sa.text("SELECT delivery_claimed_at FROM bug_reports WHERE id = 'old'")
    ).scalar() is None


def test_downgrade_drops_the_claim_and_keeps_the_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert "delivery_claimed_at" not in _columns(connection)
    assert connection.execute(sa.text("SELECT count(*) FROM bug_reports")).scalar() == 1
