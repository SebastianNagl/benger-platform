"""Migration 187: drop projects.questionnaire_enabled and questionnaire_config.

The shared test DB (``create_all`` plus the drift fixup in
tests/fixtures/database.py) has neither column, as production has after this
revision: ``upgrade()`` must change nothing there, twice. ``downgrade()``
brings both back as migrations 015 and 173 left them, filled from each
project's ``after_submit`` questionnaire, and a following ``upgrade()`` drops
them again. A project whose legacy questionnaire has no ``after_submit`` row
makes ``upgrade()`` raise and drop nothing. Every test runs inside the
``test_db`` transaction, which rolls back.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MIGRATION_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "alembic",
        "versions",
        "187_drop_project_questionnaire_columns.py",
    )
)

COLUMNS = {"questionnaire_enabled", "questionnaire_config"}
CONFIG = '<View><Rating name="confidence" toName="confidence" maxRating="5"/></View>'


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_187", MIGRATION_PATH)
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


def _run(conn, *steps):
    mig = _load_migration()
    with _op_context(conn):
        for step in steps:
            getattr(mig, step)()


def _uid() -> str:
    return str(uuid.uuid4())


def _columns(conn) -> dict:
    return {
        c["name"]: c for c in inspect(conn).get_columns("projects") if c["name"] in COLUMNS
    }


def _project(db: Session, *, questionnaire: bool) -> str:
    from models import User
    from project_models import Project, ProjectQuestionnaire

    user = User(
        id=_uid(), username=f"m-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Migration User", is_active=True, email_verified=True,
    )
    db.add(user)
    db.flush()
    project = Project(id=_uid(), title="Migration 187", created_by=user.id)
    db.add(project)
    db.flush()
    if questionnaire:
        db.add(
            ProjectQuestionnaire(
                id=_uid(), project_id=project.id, trigger="after_submit", enabled=True,
                config=CONFIG, required=True, frequency="once_per_submission", version=1,
            )
        )
        db.flush()
    return project.id


def _legacy_row(conn, project_id: str) -> tuple:
    return tuple(
        conn.execute(
            text("SELECT questionnaire_enabled, questionnaire_config FROM projects WHERE id = :p"),
            {"p": project_id},
        ).one()
    )


class TestMigration187:
    def test_revision_chains_after_186(self):
        mig = _load_migration()
        assert mig.revision == "187_drop_project_questionnaire_columns"
        assert mig.down_revision == "186_llm_leaderboard_project_stats"

    def test_models_no_longer_declare_them(self):
        from project_models import Project
        from project_schemas import ProjectResponse, ProjectUpdate

        assert COLUMNS.isdisjoint(Project.__table__.columns.keys())
        assert COLUMNS.isdisjoint(ProjectResponse.model_fields)
        assert COLUMNS.isdisjoint(ProjectUpdate.model_fields)

    def test_upgrade_is_a_no_op_without_the_columns(self, test_db: Session):
        conn = test_db.get_bind()
        assert _columns(conn) == {}
        _run(conn, "upgrade", "upgrade")
        assert _columns(conn) == {}

    def test_downgrade_restores_the_columns_from_after_submit(self, test_db: Session):
        conn = test_db.get_bind()
        with_questionnaire = _project(test_db, questionnaire=True)
        without = _project(test_db, questionnaire=False)
        _run(conn, "downgrade", "downgrade")  # idempotent
        cols = _columns(conn)
        assert set(cols) == COLUMNS
        assert cols["questionnaire_enabled"]["nullable"] is False
        assert "false" in str(cols["questionnaire_enabled"]["default"]).lower()
        assert cols["questionnaire_config"]["nullable"] is True
        assert _legacy_row(conn, with_questionnaire) == (True, CONFIG)
        assert _legacy_row(conn, without) == (False, None)

    def test_upgrade_drops_them_when_every_questionnaire_was_moved(self, test_db: Session):
        conn = test_db.get_bind()
        _project(test_db, questionnaire=True)
        _run(conn, "downgrade", "upgrade")
        assert _columns(conn) == {}

    @pytest.mark.parametrize(
        "assignment",
        [
            "questionnaire_enabled = TRUE",
            "questionnaire_config = '" + CONFIG + "'",
        ],
    )
    def test_upgrade_refuses_a_questionnaire_that_was_not_moved(
        self, test_db: Session, assignment: str
    ):
        conn = test_db.get_bind()
        project_id = _project(test_db, questionnaire=False)
        _run(conn, "downgrade")
        conn.execute(text(f"UPDATE projects SET {assignment} WHERE id = :p"), {"p": project_id})
        with pytest.raises(RuntimeError, match="no after_submit row"):
            _run(conn, "upgrade")
        assert set(_columns(conn)) == COLUMNS
