"""Migration 167: who attested a compliance assessment.

The shared test DB is built from the models, so it already has
``attested_by`` and ``attested_by_key_id``; on it ``upgrade()`` must be a
no-op. The tests that need a deployed database first drop the two columns,
the way production has the table before this release. Every test runs
inside the ``test_db`` transaction, which rolls back.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MIGRATION_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "alembic",
        "versions",
        "167_compliance_assessment_attester.py",
    )
)

TABLE = "compliance_assessments"
COLUMNS = ("attested_by", "attested_by_key_id")
EXPECTED_KEYS = {
    "attested_by": ("users", "SET NULL"),
    "attested_by_key_id": ("api_keys", "SET NULL"),
}


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_167", MIGRATION_PATH)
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


def _columns(conn) -> dict:
    return {c["name"]: c for c in inspect(conn).get_columns(TABLE)}


def _attester_keys(conn) -> dict:
    return {
        fk["constrained_columns"][0]: (
            fk["referred_table"],
            fk["options"].get("ondelete"),
        )
        for fk in inspect(conn).get_foreign_keys(TABLE)
        if fk["constrained_columns"][0] in COLUMNS
    }


def _as_deployed_before(conn) -> None:
    for column in COLUMNS:
        conn.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {column}"))


def _org(conn) -> str:
    org = str(uuid.uuid4())
    conn.execute(
        text(
            "INSERT INTO organizations (id, name, display_name, slug, is_active, created_at) "
            "VALUES (:id, :id, :id, :id, true, now())"
        ),
        {"id": org},
    )
    return org


def _user(db: Session) -> str:
    from models import User

    uid = str(uuid.uuid4())
    db.add(
        User(
            id=uid,
            username=f"m-{uid[:8]}",
            email=f"{uid[:8]}@example.com",
            name="Migration User",
            is_active=True,
            email_verified=True,
        )
    )
    db.flush()
    return uid


def _assessment(conn, org: str, status: str = "attested") -> str:
    assessment = str(uuid.uuid4())
    conn.execute(
        text(
            "INSERT INTO compliance_assessments (id, organization_id, title, status, attested_at) "
            "VALUES (:id, :org, 'Mig 167', :status, now())"
        ),
        {"id": assessment, "org": org, "status": status},
    )
    return assessment


class TestMigration167:
    def test_revision_chains_after_166(self):
        mig = _load_migration()
        assert mig.revision == "167_compliance_assessment_attester"
        assert mig.down_revision == "166_grading_review_events"

    def test_upgrade_is_a_noop_on_a_current_schema(self, test_db: Session):
        conn = test_db.get_bind()
        before = inspect(conn).get_foreign_keys(TABLE)
        mig = _load_migration()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()
        assert set(COLUMNS) <= set(_columns(conn))
        assert _attester_keys(conn) == EXPECTED_KEYS
        assert len(inspect(conn).get_foreign_keys(TABLE)) == len(before)

    def test_upgrade_adds_nullable_columns_and_keeps_earlier_attestations_unknown(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        _as_deployed_before(conn)
        assessment = _assessment(conn, _org(conn))

        mig = _load_migration()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()  # idempotent

        columns = _columns(conn)
        for column in COLUMNS:
            assert columns[column]["nullable"] is True
        assert _attester_keys(conn) == EXPECTED_KEYS
        row = conn.execute(
            text(f"SELECT attested_by, attested_by_key_id FROM {TABLE} WHERE id = :id"),
            {"id": assessment},
        ).one()
        assert tuple(row) == (None, None)

    def test_deleting_the_attester_keeps_the_attestation(self, test_db: Session):
        conn = test_db.get_bind()
        _as_deployed_before(conn)
        with _op_context(conn):
            _load_migration().upgrade()
        user = _user(test_db)
        assessment = _assessment(conn, _org(conn))
        conn.execute(
            text(f"UPDATE {TABLE} SET attested_by = :user WHERE id = :id"),
            {"user": user, "id": assessment},
        )
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user})
        row = conn.execute(
            text(
                f"SELECT status, attested_at, attested_by FROM {TABLE} WHERE id = :id"
            ),
            {"id": assessment},
        ).one()
        assert row.status == "attested" and row.attested_at is not None
        assert row.attested_by is None

    def test_downgrade_removes_the_columns_and_upgrade_restores_them(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()
            mig.downgrade()  # idempotent
        assert not set(COLUMNS) & set(_columns(conn))
        assert _attester_keys(conn) == {}
        with _op_context(conn):
            mig.upgrade()
        assert _attester_keys(conn) == EXPECTED_KEYS
