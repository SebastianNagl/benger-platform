"""Migration 207: catalog models get ``pricing`` (cached-input, cache-write
and long-context prices).

``llm_models`` is shadowed by a temporary copy with the pre-207 shape, so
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
REVISION = "207_llm_model_pricing"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "llm_models",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("input_cost_per_million", sa.Float, nullable=True),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO llm_models (id, input_cost_per_million) VALUES ('old', 1.0)"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_207", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("llm_models")}


def test_revision_chains_after_206():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "206_drop_task_eval_backup_table"


def test_upgrade_adds_a_nullable_column_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    assert _columns(connection)["pricing"]["nullable"] is True
    # Existing models keep their prices and have no tiers until the seed.
    assert connection.execute(
        sa.text("SELECT pricing FROM llm_models WHERE id = 'old'")
    ).scalar() is None


def test_downgrade_drops_the_column_and_keeps_the_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert "pricing" not in _columns(connection)
    assert connection.execute(sa.text("SELECT count(*) FROM llm_models")).scalar() == 1
