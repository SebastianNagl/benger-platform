"""The edit marker is opt-in for comments and replies, never an update clock."""

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from project_models import KorrekturComment

API = Path(__file__).resolve().parents[2]
REVISION = "181_korrektur_comment_edited_at"


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    # Shadow the real table for ORM and DDL tests without changing shared data.
    columns = [
        sa.Column(
            c.name,
            c.type,
            primary_key=c.primary_key,
            nullable=c.nullable,
            default=c.default,
            server_default=c.server_default,
            onupdate=c.onupdate,
        )
        for c in KorrekturComment.__table__.columns
    ]
    table = sa.Table(
        "korrektur_comments",
        sa.MetaData(),
        *columns,
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    table.create(conn)
    yield conn


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_181", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def column(conn):
    return next(
        (
            c
            for c in sa.inspect(conn).get_columns("korrektur_comments")
            if c["name"] == "edited_at"
        ),
        None,
    )


def test_linear_migration_head():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_heads() == [REVISION]
    assert (
        scripts.get_revision(REVISION).down_revision == "180_gemini_4_argon_references"
    )


def test_upgrade_downgrade_preserves_unedited_rows(connection):
    mig = migration()
    with Operations.context(MigrationContext.configure(connection)):
        mig.downgrade()
        mig.downgrade()
        assert column(connection) is None
        connection.execute(
            sa.text(
                "INSERT INTO korrektur_comments "
                "(id, project_id, task_id, target_type, target_id, text, created_by, is_resolved) "
                "VALUES ('legacy', 'p', 't', 'annotation', 'a', 'original', 'u', false)"
            )
        )
        mig.upgrade()
        mig.upgrade()
        added = column(connection)
        assert added["nullable"] is True
        assert added["type"].timezone is True
        assert added["default"] is None
        assert connection.execute(
            sa.text(
                "SELECT text, edited_at FROM korrektur_comments WHERE id = 'legacy'"
            )
        ).one() == ("original", None)
        mig.downgrade()
        assert column(connection) is None
        assert (
            connection.execute(
                sa.text("SELECT text FROM korrektur_comments WHERE id = 'legacy'")
            ).scalar_one()
            == "original"
        )


def test_model_edit_timestamp_is_explicit_for_comments_and_replies(connection):
    edited = KorrekturComment.__table__.c.edited_at
    assert edited.nullable is True
    assert isinstance(edited.type, sa.DateTime) and edited.type.timezone is True
    assert edited.default is None and edited.server_default is None
    assert edited.onupdate is None and edited.server_onupdate is None
    with Session(bind=connection) as session:
        parent = KorrekturComment(
            id="parent",
            project_id="p",
            task_id="t",
            target_type="annotation",
            target_id="a",
            text="original",
            created_by="u",
        )
        reply = KorrekturComment(
            id="reply",
            project_id="p",
            task_id="t",
            target_type="annotation",
            target_id="a",
            text="reply",
            created_by="u",
            parent=parent,
        )
        session.add_all([parent, reply])
        session.flush()
        session.expire_all()
        assert parent.edited_at is None and reply.edited_at is None
        stamp = datetime(2026, 12, 6, 10, 30, tzinfo=timezone.utc)
        for comment in (parent, reply):
            comment.text = "edited"
            comment.edited_at = stamp
        session.flush()
        session.expire_all()
        for comment in (parent, reply):
            assert comment.edited_at == stamp
            comment.is_resolved = True
        session.flush()
        session.expire_all()
        assert parent.edited_at == stamp and reply.edited_at == stamp
        reply.edited_at = None
        session.flush()
        session.expire_all()
        assert reply.edited_at is None
