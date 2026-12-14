"""Migration 173: drop projects.is_published and post_annotation_responses;
keep the unmapped #1208 questionnaire columns for one more release.

The shared test DB (``create_all`` plus the drift fixup in
tests/fixtures/database.py) has none of them, since migration 188 dropped the
two questionnaire columns; an autouse fixture runs 188's downgrade, so each
test starts from the schema 173 left: the two questionnaire columns and
neither ``is_published`` nor the table. ``upgrade()`` must change nothing
there, twice. ``downgrade()`` brings ``is_published`` and the table
back as production had them and a following ``upgrade()`` drops them again,
leaving the questionnaire columns in place. An old answer without its copy
in ``questionnaire_responses`` makes ``upgrade()`` raise and drop nothing.
Every test runs inside the ``test_db`` transaction, which rolls back.
"""

from __future__ import annotations

import importlib.util
import json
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
        "173_drop_legacy_questionnaire_columns.py",
    )
)

TABLE = "post_annotation_responses"
COLUMNS = {"questionnaire_enabled", "questionnaire_config", "is_published"}
KEPT = {"questionnaire_enabled", "questionnaire_config"}
CONFIG = '<View><Rating name="confidence" toName="confidence" maxRating="5"/></View>'


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_173", MIGRATION_PATH)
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


@pytest.fixture(autouse=True)
def _schema_before_188(test_db: Session):
    """Migration 188 dropped the two questionnaire columns this revision
    keeps; its downgrade brings them back for the test (the ``test_db``
    transaction rolls them back)."""
    path = os.path.join(
        os.path.dirname(MIGRATION_PATH), "188_drop_project_questionnaire_columns.py"
    )
    spec = importlib.util.spec_from_file_location("mig_188_for_173", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    with _op_context(test_db.get_bind()):
        module.downgrade()


def _uid() -> str:
    return str(uuid.uuid4())


def _legacy(conn) -> tuple:
    insp = inspect(conn)
    columns = {c["name"] for c in insp.get_columns("projects")} & COLUMNS
    return columns, TABLE in insp.get_table_names()


def _seed(db: Session) -> dict:
    from models import User
    from project_models import Annotation, Project, Task

    user = User(
        id=_uid(), username=f"m-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Migration User", is_active=True, email_verified=True,
    )
    db.add(user)
    db.flush()
    project = Project(id=_uid(), title="Migration 173", created_by=user.id)
    db.add(project)
    db.flush()
    task = Task(id=_uid(), project_id=project.id, data={}, inner_id=1)
    db.add(task)
    db.flush()
    annotation = Annotation(
        id=_uid(), task_id=task.id, project_id=project.id, completed_by=user.id, result=[]
    )
    db.add(annotation)
    db.flush()
    return {"user": user.id, "project": project.id, "task": task.id, "annotation": annotation.id}


def _old_answer(conn, ids: dict) -> str:
    answer_id = _uid()
    conn.execute(
        text(
            "INSERT INTO post_annotation_responses "
            "(id, annotation_id, task_id, project_id, user_id, result) "
            "VALUES (:id, :a, :t, :p, :u, CAST(:r AS JSONB))"
        ),
        {
            "id": answer_id, "a": ids["annotation"], "t": ids["task"], "p": ids["project"],
            "u": ids["user"], "r": json.dumps([{"value": 1}]),
        },
    )
    return answer_id


class TestMigration173:
    def test_revision_chains_after_172(self):
        mig = _load_migration()
        assert mig.revision == "173_drop_legacy_questionnaire_columns"
        assert mig.down_revision == "172_analysis_frame_hashes"

    def test_models_no_longer_declare_them(self):
        import project_models
        from project_models import Project
        from project_schemas import ProjectResponse, ProjectUpdate

        assert not hasattr(project_models, "PostAnnotationResponse")
        assert COLUMNS.isdisjoint(Project.__table__.columns.keys())
        assert COLUMNS.isdisjoint(ProjectResponse.model_fields)
        assert COLUMNS.isdisjoint(ProjectUpdate.model_fields)

    def test_upgrade_keeps_the_questionnaire_columns(self, test_db: Session):
        conn = test_db.get_bind()
        assert _legacy(conn) == (KEPT, False)
        _run(conn, "upgrade", "upgrade")
        assert _legacy(conn) == (KEPT, False)
        cols = {c["name"]: c for c in inspect(conn).get_columns("projects")}
        assert cols["questionnaire_enabled"]["nullable"] is False
        assert "false" in str(cols["questionnaire_enabled"]["default"]).lower()
        assert cols["questionnaire_config"]["nullable"] is True

    def test_a_project_from_the_model_gets_questionnaire_disabled(self, test_db: Session):
        conn = test_db.get_bind()
        conn.execute(text("ALTER TABLE projects ALTER COLUMN questionnaire_enabled DROP DEFAULT"))
        _run(conn, "upgrade")
        default = {c["name"]: c for c in inspect(conn).get_columns("projects")}[
            "questionnaire_enabled"
        ]["default"]
        assert "false" in str(default).lower()
        ids = _seed(test_db)
        row = conn.execute(
            text("SELECT questionnaire_enabled, questionnaire_config FROM projects WHERE id = :p"),
            {"p": ids["project"]},
        ).one()
        assert tuple(row) == (False, None)

    def test_downgrade_restores_the_production_shape(self, test_db: Session):
        conn = test_db.get_bind()
        _run(conn, "downgrade", "downgrade")  # idempotent
        assert _legacy(conn) == (COLUMNS, True)
        insp = inspect(conn)
        project_cols = {c["name"]: c for c in insp.get_columns("projects")}
        assert project_cols["is_published"]["nullable"] is False
        cols = {c["name"]: c["nullable"] for c in insp.get_columns(TABLE)}
        assert cols == {
            "id": False, "annotation_id": False, "task_id": False, "project_id": False,
            "user_id": False, "result": False, "created_at": False, "config_hash": True,
        }
        fks = {
            fk["constrained_columns"][0]: (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in insp.get_foreign_keys(TABLE)
        }
        assert fks == {
            "annotation_id": ("annotations", "CASCADE"),
            "task_id": ("tasks", "CASCADE"),
            "project_id": ("projects", "CASCADE"),
            "user_id": ("users", "CASCADE"),
        }
        indexes = {ix["name"]: bool(ix["unique"]) for ix in insp.get_indexes(TABLE)}
        assert indexes == {
            "ix_par_id": False,
            "ix_post_annotation_responses_annotation_id": True,
            "ix_par_project_id": False,
            "ix_par_user_project": False,
        }

    def test_upgrade_drops_them_when_every_answer_was_copied(self, test_db: Session):
        from project_models import ProjectQuestionnaire, QuestionnaireResponse

        conn = test_db.get_bind()
        ids = _seed(test_db)
        _run(conn, "downgrade")
        answer_id = _old_answer(conn, ids)
        questionnaire = ProjectQuestionnaire(
            id=_uid(), project_id=ids["project"], trigger="after_submit", enabled=True,
            config=CONFIG, required=True, frequency="once_per_submission", version=1,
        )
        test_db.add(questionnaire)
        test_db.flush()
        test_db.add(
            QuestionnaireResponse(
                id=answer_id, questionnaire_id=questionnaire.id, project_id=ids["project"],
                user_id=ids["user"], trigger="after_submit", task_id=ids["task"],
                annotation_id=ids["annotation"], subject_key=f"annotation:{ids['annotation']}",
                skipped=False, result=[{"value": 1}],
            )
        )
        test_db.flush()
        _run(conn, "upgrade")
        assert _legacy(conn) == (KEPT, False)

    def test_upgrade_refuses_when_an_answer_has_no_copy(self, test_db: Session):
        conn = test_db.get_bind()
        ids = _seed(test_db)
        _run(conn, "downgrade")
        _old_answer(conn, ids)
        with pytest.raises(RuntimeError, match="no copy in"):
            _run(conn, "upgrade")
        assert _legacy(conn) == (COLUMNS, True)
