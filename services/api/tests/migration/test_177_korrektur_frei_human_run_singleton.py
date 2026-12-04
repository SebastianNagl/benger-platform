"""Migration 177: the partial unique index of the korrektur_frei human run.

The upgrade test runs the migration for real on an autocommit connection,
twice (it is idempotent), and reads the index back from the catalog; the
downgrade test runs inside a transaction that it rolls back, so the shared
test database keeps its schema. The singleton upsert the index backs is
tested in ``tests/unit/test_human_eval_runs.py``.
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager

from sqlalchemy import text

MIGRATION_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "alembic",
        "versions",
        "177_korrektur_frei_human_run_singleton.py",
    )
)
INDEX = "uq_human_eval_run_per_project_metric_frei"


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_177", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    ctx = MigrationContext.configure(connection)
    with Operations.context(ctx):
        yield


def _index_def(conn):
    return conn.execute(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"), {"name": INDEX}
    ).scalar()


class TestMigration177:
    def test_revision_chains_after_176(self):
        mig = _load_migration()
        assert mig.revision == "177_korrektur_frei_human_run_singleton"
        assert mig.down_revision == "176_feature_flag_everyone_except"

    def test_upgrade_creates_the_index_and_is_idempotent(self, test_db):
        from tests.fixtures.database import _get_engine

        engine, _ = _get_engine()
        mig = _load_migration()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            # The shared test schema already has the index (tests/fixtures/
            # database.py), so drop it first: the upgrade has to create it.
            conn.execute(text(f"DROP INDEX IF EXISTS {INDEX}"))
            try:
                assert _index_def(conn) is None
                with _op_context(conn):
                    mig.upgrade()
                    mig.upgrade()
                index = _index_def(conn)
            finally:
                # Keep the shared schema intact even when an assert fails.
                with _op_context(conn):
                    mig.upgrade()
        assert index is not None
        assert "UNIQUE" in index and "korrektur_frei" in index and "'human'" in index

    def test_downgrade_drops_the_index(self, test_db):
        from tests.fixtures.database import _get_engine

        engine, _ = _get_engine()
        mig = _load_migration()
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                with _op_context(conn):
                    mig.downgrade()
                during = _index_def(conn)
            finally:
                trans.rollback()
            after = _index_def(conn)
        assert during is None
        assert after is not None

