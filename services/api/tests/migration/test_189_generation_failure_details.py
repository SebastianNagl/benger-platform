"""Migration 189: a failed generation job keeps what its call reported.

``response_generations`` gets ``failure_details`` (JSON),
``failure_reasoning`` (TEXT) and ``failed_attempts`` (JSON), and ``generations`` an index on
(model_id, created_at) for the cost estimate's history lookup. Existing rows
keep their values and NULL in the new columns; the downgrade removes both
and the index again. The tables are shadowed by temporary copies, so the
shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from models import ResponseGeneration

API = Path(__file__).resolve().parents[2]
REVISION = "189_generation_failure_details"
INDEX = "ix_generations_model_created"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    shadow = sa.MetaData()
    sa.Table(
        "response_generations",
        shadow,
        *[
            sa.Column(c.name, c.type, primary_key=c.primary_key, nullable=c.nullable,
                      server_default=c.server_default)
            for c in ResponseGeneration.__table__.columns
        ],
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    sa.Table(
        "generations",
        shadow,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("model_id", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    shadow.create_all(conn, checkfirst=False)
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_189", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def columns(conn):
    return {c["name"]: c for c in sa.inspect(conn).get_columns("response_generations")}


def indexes(conn):
    return {ix["name"]: ix for ix in sa.inspect(conn).get_indexes("generations")}


def test_revision_chains_after_188():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "188_drop_project_questionnaire_columns"


def test_upgrade_downgrade_keeps_existing_jobs(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.downgrade()
        mig.downgrade()
        assert "failure_details" not in columns(connection)
        assert "failure_reasoning" not in columns(connection)
        assert "failed_attempts" not in columns(connection)
        assert INDEX not in indexes(connection)
        connection.execute(
            sa.text(
                "INSERT INTO response_generations "
                "(id, project_id, task_id, model_id, status, responses_generated, error_message, created_by) "
                "VALUES ('legacy', 'p', 't', 'm', 'failed', 0, 'empty answer', 'u')"
            )
        )
        mig.upgrade()
        mig.upgrade()
        added = columns(connection)
        assert added["failure_details"]["nullable"] is True
        assert isinstance(added["failure_details"]["type"], sa.JSON)
        assert added["failure_reasoning"]["nullable"] is True
        assert isinstance(added["failure_reasoning"]["type"], sa.Text)
        assert added["failed_attempts"]["nullable"] is True
        assert isinstance(added["failed_attempts"]["type"], sa.JSON)
        assert indexes(connection)[INDEX]["column_names"] == ["model_id", "created_at"]
        assert connection.execute(
            sa.text(
                "SELECT error_message, failure_details, failure_reasoning, failed_attempts "
                "FROM response_generations WHERE id = 'legacy'"
            )
        ).one() == ("empty answer", None, None, None)
        mig.downgrade()
        assert "failure_details" not in columns(connection)
        assert "failed_attempts" not in columns(connection)
        assert INDEX not in indexes(connection)
        assert connection.execute(
            sa.text("SELECT error_message FROM response_generations WHERE id = 'legacy'")
        ).scalar_one() == "empty answer"


def test_model_declares_the_columns():
    table = ResponseGeneration.__table__
    assert isinstance(table.c.failure_details.type, sa.JSON)
    assert isinstance(table.c.failure_reasoning.type, sa.Text)
    assert isinstance(table.c.failed_attempts.type, sa.JSON)
    assert table.c.failure_details.nullable and table.c.failure_reasoning.nullable
    assert table.c.failed_attempts.nullable
