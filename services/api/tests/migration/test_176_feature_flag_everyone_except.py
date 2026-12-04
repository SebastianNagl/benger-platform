"""Migration 176: the state check of ``feature_flags`` allows
``everyone_except``.

Each test starts from the constraint as it was before (``off``,
``everyone``, ``allowlist``). The upgrade allows the new state and writes no
flag row, a second run changes nothing, and the downgrade turns
``everyone_except`` rows into ``everyone`` before it restores the old check.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "176_feature_flag_everyone_except"


def _load():
    spec = importlib.util.spec_from_file_location(f"mig_{NAME}", os.path.join(VERSIONS, f"{NAME}.py"))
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


def _run(conn, direction: str):
    with _op_context(conn):
        getattr(_load(), direction)()


def _definition(conn):
    return conn.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "WHERE t.relname = 'feature_flags' AND c.conname = 'ck_feature_flags_state'"
        )
    ).scalar()


def _old_constraint(conn):
    conn.execute(text("ALTER TABLE feature_flags DROP CONSTRAINT IF EXISTS ck_feature_flags_state"))
    conn.execute(
        text(
            "ALTER TABLE feature_flags ADD CONSTRAINT ck_feature_flags_state "
            "CHECK (state IN ('off', 'everyone', 'allowlist'))"
        )
    )


def _rows(conn):
    return conn.execute(
        text("SELECT name, state, description FROM feature_flags ORDER BY name")
    ).all()


def _flag(conn, name: str, state: str) -> str:
    flag_id = str(uuid.uuid4())
    conn.execute(
        text(
            "INSERT INTO feature_flags (id, name, state, created_at) "
            "VALUES (:id, :name, :state, now())"
        ),
        {"id": flag_id, "name": name, "state": state},
    )
    return flag_id


class TestMigration176:
    def test_revision_chains_after_175(self):
        mig = _load()
        assert mig.revision == NAME
        assert mig.down_revision == "175_backfill_run_error_rows"

    def test_upgrade_allows_the_new_state_and_writes_no_row(self, test_db: Session):
        conn = test_db.get_bind()
        _old_constraint(conn)
        _flag(conn, f"mig176_{uuid.uuid4().hex[:8]}", "allowlist")
        before = _rows(conn)
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                _flag(conn, "mig176_rejected", "everyone_except")
        _run(conn, "upgrade")
        assert "everyone_except" in _definition(conn)
        assert _rows(conn) == before
        _flag(conn, "mig176_accepted", "everyone_except")
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                _flag(conn, "mig176_bad", "sometimes")

    def test_a_second_upgrade_changes_nothing(self, test_db: Session):
        conn = test_db.get_bind()
        _old_constraint(conn)
        _run(conn, "upgrade")
        first = _definition(conn)
        _run(conn, "upgrade")
        assert _definition(conn) == first

    def test_downgrade_turns_everyone_except_into_everyone(self, test_db: Session):
        conn = test_db.get_bind()
        _old_constraint(conn)
        _run(conn, "upgrade")
        flag_id = _flag(conn, "mig176_denied", "everyone_except")
        _run(conn, "downgrade")
        assert "everyone_except" not in _definition(conn)
        state = conn.execute(
            text("SELECT state FROM feature_flags WHERE id = :id"), {"id": flag_id}
        ).scalar_one()
        assert state == "everyone"
        # A second downgrade is a no-op, and upgrading again allows the state.
        _run(conn, "downgrade")
        _run(conn, "upgrade")
        assert "everyone_except" in _definition(conn)
