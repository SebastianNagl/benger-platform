"""Migration 215: batch requests get the submission claim ``submission_key``.

``provider_batch_requests`` is shadowed by a temporary copy with the pre-215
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
REVISION = "215_provider_batch_submission_key"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "provider_batch_requests",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO provider_batch_requests (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_215", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("provider_batch_requests")}


def test_revision_chains_after_214_task_rubric_graph_changes():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "214_task_rubric_graph_changes"


def test_upgrade_adds_an_unclaimed_column_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    column = _columns(connection)["submission_key"]
    assert column["nullable"] is True
    assert isinstance(column["type"], sa.String) and column["type"].length == 64
    assert connection.execute(
        sa.text("SELECT submission_key FROM provider_batch_requests WHERE id = 'old'")
    ).scalar() is None


def test_downgrade_drops_the_claim_and_keeps_the_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert "submission_key" not in _columns(connection)
    assert connection.execute(
        sa.text("SELECT count(*) FROM provider_batch_requests")
    ).scalar() == 1
