"""Migration 208: the batch execution mode's tables (``provider_batches``,
``provider_batch_requests``), applied to a database whose schema has neither.

The shared schema is built from the models and already has both, so the
migration runs inside a temporary schema that shadows ``public``.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "208_provider_batch_requests"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    conn.execute(sa.text("CREATE SCHEMA mig_208"))
    conn.execute(sa.text("SET LOCAL search_path TO mig_208"))
    yield conn
    conn.execute(sa.text("SET LOCAL search_path TO public"))
    conn.execute(sa.text("DROP SCHEMA mig_208 CASCADE"))


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_208", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tables(conn) -> set:
    return set(sa.inspect(conn).get_table_names(schema="mig_208"))


def test_revision_chains_after_207():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "207_llm_model_pricing"


def test_upgrade_creates_both_tables_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    assert {"provider_batches", "provider_batch_requests"} <= _tables(connection)
    connection.execute(sa.text(
        "INSERT INTO provider_batch_requests (id, call_key, run_kind, run_id, scope_key, "
        "provider, endpoint, model, credential_fingerprint, redispatch) VALUES "
        "('r1', 'k', 'evaluation', 'run', 'gen:1', 'openai', '/v1/chat/completions', "
        "'gpt-4o', 'f', '{}')"
    ))
    row = connection.execute(sa.text(
        "SELECT status, label FROM provider_batch_requests WHERE id = 'r1'"
    )).one()
    assert tuple(row) == ("pending", "")
    with pytest.raises(sa.exc.IntegrityError):
        with connection.begin_nested():
            connection.execute(sa.text(
                "UPDATE provider_batch_requests SET status = 'lost' WHERE id = 'r1'"
            ))


def test_downgrade_drops_both_tables(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert not {"provider_batches", "provider_batch_requests"} & _tables(connection)
