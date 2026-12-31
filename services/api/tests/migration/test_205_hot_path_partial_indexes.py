"""Migrations 205 and 206, and the 203-206 chain on a fresh database.

205 builds three partial indexes concurrently, 206 drops a hand-made backup
table. The chain test runs ``alembic upgrade head`` on an empty database,
the way a new installation and the production deploy do, and checks the
end state: no duplicate indexes (204) and the partial indexes valid (205).
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]


def migration(revision: str):
    spec = importlib.util.spec_from_file_location(
        f"mig_{revision[:3]}", API / "alembic" / "versions" / f"{revision}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M205 = "205_hot_path_partial_indexes"
M206 = "206_drop_task_eval_backup_table"


def _index_defs(conn) -> dict:
    return {
        row[0]: (row[1], row[2])
        for row in conn.execute(
            sa.text(
                "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) "
                "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = ANY(:names)"
            ),
            {"names": list(migration(M205).INDEXES)},
        )
    }


@pytest.fixture
def conn(empty_database_url):
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        for statement in (
            "CREATE TABLE notifications (id text PRIMARY KEY, user_id text, type text, "
            "created_at timestamptz, is_read boolean NOT NULL DEFAULT false)",
            "CREATE TABLE evaluation_runs (id text PRIMARY KEY, status text)",
            "CREATE TABLE timer_sessions (id text PRIMARY KEY, project_id text, task_id text, "
            "user_id text, completed_at timestamptz)",
        ):
            connection.execute(sa.text(statement))
        yield connection
    engine.dispose()


def test_revisions_chain():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(M205).down_revision == "204_drop_duplicate_indexes"
    assert scripts.get_revision(M206).down_revision == M205


def test_builds_the_partial_indexes_and_rebuilds_an_invalid_one(conn):
    mig = migration(M205)
    mig.build_indexes(conn)
    defs = _index_defs(conn)
    assert set(defs) == set(mig.INDEXES)
    assert all(valid for valid, _ in defs.values())
    assert defs["ix_notifications_unread_user"][1].endswith(
        "(user_id, type, created_at) WHERE (is_read = false)"
    )
    assert defs["ix_evaluation_runs_running"][1].endswith("(id) WHERE (status = 'running'::text)")
    assert defs["ix_timer_sessions_open"][1].endswith(
        "(project_id, task_id, user_id) WHERE (completed_at IS NULL)"
    )

    # What an interrupted CONCURRENTLY build leaves behind.
    conn.execute(
        sa.text(
            "UPDATE pg_index SET indisvalid = false "
            "WHERE indexrelid = 'ix_evaluation_runs_running'::regclass"
        )
    )
    mig.build_indexes(conn)
    assert _index_defs(conn)["ix_evaluation_runs_running"][0] is True

    mig.drop_indexes(conn)
    assert _index_defs(conn) == {}


def test_the_running_runs_index_serves_the_reaper_query(conn):
    migration(M205).build_indexes(conn)
    conn.execute(
        sa.text(
            "INSERT INTO evaluation_runs SELECT g::text, "
            "CASE WHEN g % 500 = 0 THEN 'running' ELSE 'completed' END "
            "FROM generate_series(1, 5000) g"
        )
    )
    conn.execute(sa.text("ANALYZE evaluation_runs"))
    plan = "\n".join(
        row[0]
        for row in conn.execute(
            sa.text("EXPLAIN SELECT id FROM evaluation_runs WHERE status = 'running'")
        )
    )
    assert "ix_evaluation_runs_running" in plan


def test_206_drops_the_backup_table_and_is_idempotent(conn):
    conn.execute(sa.text("CREATE TABLE task_eval_backup_20260630 (id text)"))
    mig = migration(M206)
    with Operations.context(MigrationContext.configure(conn)):
        mig.upgrade()
        mig.upgrade()
    assert not sa.inspect(conn).has_table("task_eval_backup_20260630")


def test_upgrade_head_ends_without_duplicates_and_with_the_partial_indexes(empty_database_url):
    env = {**os.environ, "DATABASE_URL": empty_database_url, "DATABASE_URI": empty_database_url}
    upgrade = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API, env=env, capture_output=True, text=True, timeout=600, check=False,
    )
    assert upgrade.returncode == 0, upgrade.stderr[-5000:]

    engine = sa.create_engine(empty_database_url)
    try:
        with engine.connect() as conn:
            assert migration("204_drop_duplicate_indexes").duplicate_indexes(conn) == []
            defs = _index_defs(conn)
            assert set(defs) == set(migration(M205).INDEXES)
            assert all(valid for valid, _ in defs.values())
    finally:
        engine.dispose()
