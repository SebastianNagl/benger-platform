"""Migration 202: ``lti_grade_syncs`` gets the claim lease and send-attempt columns.

``lti_grade_syncs`` is shadowed by a temporary copy with the pre-202 shape,
so the shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "202_lti_grade_sync_claim"
NEW = ("claimed_at", "attempt_at", "attempt_hash")


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "lti_grade_syncs",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    conn.execute(sa.text("INSERT INTO lti_grade_syncs (id) VALUES ('old')"))
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_202", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict:
    return {c["name"]: c for c in sa.inspect(conn).get_columns("lti_grade_syncs")}


def test_revision_chains_after_201():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert (
        scripts.get_revision(REVISION).down_revision == "201_annotation_submitted_late"
    )


def test_upgrade_adds_nullable_columns_without_default_and_is_idempotent(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.upgrade()
    columns = _columns(connection)
    for name in NEW:
        assert columns[name]["nullable"] is True
        assert columns[name]["default"] is None
    assert isinstance(columns["claimed_at"]["type"], sa.DateTime)
    assert columns["claimed_at"]["type"].timezone is True
    assert columns["attempt_at"]["type"].timezone is True
    assert isinstance(columns["attempt_hash"]["type"], sa.Text)
    row = connection.execute(
        sa.text("SELECT claimed_at, attempt_at, attempt_hash FROM lti_grade_syncs")
    ).one()
    assert tuple(row) == (None, None, None)


def test_downgrade_drops_the_columns_and_keeps_the_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.upgrade()
        mig.downgrade()
        mig.downgrade()
    assert not set(NEW) & set(_columns(connection))
    assert (
        connection.execute(sa.text("SELECT count(*) FROM lti_grade_syncs")).scalar()
        == 1
    )


def test_model_and_read_schema_carry_the_columns():
    from models import LtiGradeSync
    from schemas.lti_schemas import LtiGradeSyncRead

    for name in NEW:
        assert name in LtiGradeSync.__table__.c
        assert LtiGradeSync.__table__.c[name].nullable is True
        assert LtiGradeSync.__table__.c[name].server_default is None
        assert name in LtiGradeSyncRead.model_fields
