"""Migration 216: the indexes of the export's keyset pages.

Runs on a database of its own with just the columns the indexes cover, so
the shared schema is not changed.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "216_export_keyset_indexes"

#: index -> (table, columns in order): the filter column, the export's order
#: of that section (export_stream), the primary key last.
EXPECTED = {
    "ix_tasks_project_export_order": ("tasks", ["project_id", "inner_id", "created_at", "id"]),
    "ix_task_rubrics_project_created_id": ("task_rubrics", ["project_id", "created_at", "id"]),
    "ix_task_rubric_review_events_project_created_id": (
        "task_rubric_review_events", ["project_id", "created_at", "id"],
    ),
    "ix_grading_review_events_project_created_id": (
        "grading_review_events", ["project_id", "created_at", "id"],
    ),
    "ix_questionnaire_responses_project_created_id": (
        "questionnaire_responses", ["project_id", "created_at", "id"],
    ),
}

TABLES_SQL = """
CREATE TABLE tasks (
    id text PRIMARY KEY, project_id text NOT NULL, inner_id integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE task_rubrics (
    id text PRIMARY KEY, project_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE task_rubric_review_events (
    id text PRIMARY KEY, project_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE grading_review_events (
    id text PRIMARY KEY, project_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE questionnaire_responses (
    id text PRIMARY KEY, project_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO tasks (id, project_id, inner_id) VALUES ('t1', 'p', 1);
"""


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_216", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn(empty_database_url):
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text(TABLES_SQL))
        yield conn
    engine.dispose()


def _indexes(conn) -> dict:
    inspector = sa.inspect(conn)
    found = {}
    for table, _ in EXPECTED.values():
        for index in inspector.get_indexes(table):
            if index["name"] in EXPECTED:
                found[index["name"]] = (table, index["column_names"])
    return found


def _valid(conn, name) -> bool:
    return conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name"
        ),
        {"name": name},
    ).scalar()


def test_revision_chains_after_215_provider_batch_submission_key():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "215_provider_batch_submission_key"
    assert scripts.get_current_head() == REVISION


def test_upgrade_builds_each_index_in_the_export_order_and_is_idempotent(conn):
    mig = migration()
    mig.build(conn)
    mig.build(conn)
    assert _indexes(conn) == EXPECTED
    assert all(_valid(conn, name) for name in EXPECTED)


def test_an_index_left_invalid_is_built_again(conn):
    mig = migration()
    mig.build(conn)
    conn.execute(sa.text(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
        "'ix_tasks_project_export_order'::regclass"
    ))
    mig.build(conn)
    assert _valid(conn, "ix_tasks_project_export_order")


def test_downgrade_drops_the_indexes_and_keeps_the_rows(conn):
    mig = migration()
    mig.build(conn)
    mig.drop(conn)
    mig.drop(conn)
    assert _indexes(conn) == {}
    assert conn.execute(sa.text("SELECT count(*) FROM tasks")).scalar() == 1


def test_the_models_declare_the_same_indexes():
    from models import GradingReviewEvent
    from project_models import QuestionnaireResponse, Task, TaskRubric, TaskRubricReviewEvent

    declared = {}
    for model in (Task, TaskRubric, TaskRubricReviewEvent, GradingReviewEvent, QuestionnaireResponse):
        for index in model.__table__.indexes:
            if index.name in EXPECTED:
                declared[index.name] = (model.__tablename__, [c.name for c in index.columns])
    assert declared == EXPECTED
