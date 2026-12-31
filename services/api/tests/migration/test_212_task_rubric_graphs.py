"""Migration 212: solution graph revisions and a second active sheet per task.

Runs the real chain on an empty database (``alembic upgrade head``, the way
a new installation and the deploy do), then checks the end state against
what the models build: the table with its constraints and triggers, the
column the trigger keeps, and the valid partial unique index. Downgrade to
211 removes all of it and turns a second active sheet into a candidate;
upgrading again restores it. An index left invalid by an interrupted
concurrent build is built again.
"""

import importlib.util
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
M212 = "212_task_rubric_graphs"


def migration(revision: str):
    spec = importlib.util.spec_from_file_location(
        f"mig_{revision[:3]}", API / "alembic" / "versions" / f"{revision}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _alembic(url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": url, "DATABASE_URI": url}
    run = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API, env=env, capture_output=True, text=True, timeout=600, check=False,
    )
    assert run.returncode == 0, run.stderr[-5000:]


def _state(conn) -> dict:
    inspector = sa.inspect(conn)
    triggers = {
        row[0]
        for row in conn.execute(
            sa.text(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
                "AND tgrelid = 'task_rubric_graphs'::regclass"
            )
        )
    } if inspector.has_table("task_rubric_graphs") else set()
    index = conn.execute(
        sa.text(
            "SELECT i.indisvalid, i.indisunique, pg_get_indexdef(i.indexrelid) FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :name"
        ),
        {"name": "ux_task_rubrics_one_second_active"},
    ).first()
    return {
        "table": inspector.has_table("task_rubric_graphs"),
        "column": "graph_revision_id" in {c["name"] for c in inspector.get_columns("task_rubrics")},
        "triggers": triggers,
        "index": tuple(index) if index else None,
    }


def _insert(conn, table: str, values: dict) -> None:
    """Insert a row, filling every other required column without a default
    with a value of its type (the seed only needs the row to exist)."""
    row = dict(values)
    for column in sa.inspect(conn).get_columns(table):
        if column["name"] in row or column["nullable"] or column.get("default") is not None:
            continue
        if column.get("identity") or column.get("autoincrement") is True:
            continue
        kind = str(column["type"]).upper()
        if "BOOL" in kind:
            row[column["name"]] = False
        elif "INT" in kind or "FLOAT" in kind or "NUMERIC" in kind or "DOUBLE" in kind:
            row[column["name"]] = 0
        elif "JSON" in kind:
            row[column["name"]] = "{}"
        elif "TIMESTAMP" in kind or "DATE" in kind:
            row[column["name"]] = "2026-12-31T00:00:00+00:00"
        else:
            row[column["name"]] = "x"
    names = ", ".join(row)
    params = ", ".join(f":{k}" for k in row)
    conn.execute(sa.text(f"INSERT INTO {table} ({names}) VALUES ({params})"), row)


def _seed_sheet(conn, status: str) -> tuple:
    suffix = uuid.uuid4().hex[:8]
    user, project, task, sheet = (f"{k}-{suffix}" for k in ("u", "p", "t", "s"))
    _insert(conn, "users", {"id": user, "username": user, "email": f"{user}@example.com"})
    _insert(conn, "projects", {"id": project, "title": "P", "created_by": user})
    _insert(conn, "tasks", {"id": task, "project_id": project, "data": "{}", "inner_id": 1})
    _insert(
        conn,
        "task_rubrics",
        {"id": sheet, "task_id": task, "project_id": project, "criteria": "{}", "status": status},
    )
    return project, task, sheet


def test_revision_chain():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(M212).down_revision == "211_content_blobs_references"
    assert migration(M212).concurrently is True


@pytest.mark.timeout(900)
def test_upgrade_downgrade_upgrade(empty_database_url):
    _alembic(empty_database_url, "upgrade", "head")
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            state = _state(conn)
            assert state["table"] and state["column"]
            assert state["triggers"] == {
                "trg_task_rubric_graphs_append_only",
                "trg_task_rubric_graphs_current",
            }
            valid, unique, definition = state["index"]
            assert valid and unique
            assert definition.endswith("(task_id) WHERE ((status)::text = 'second_active'::text)")

            project, task, sheet = _seed_sheet(conn, "second_active")
            conn.execute(
                sa.text(
                    "INSERT INTO task_rubric_graphs (rubric_id, task_id, project_id, version, "
                    "change, contract, revision_id, document_sha256, document) VALUES "
                    "(:s, :t, :p, 1, 'recorded', 'routes-v1', :rev, :rev, '{}'::jsonb)"
                ),
                {"s": sheet, "t": task, "p": project, "rev": "a" * 64},
            )
            current = conn.execute(
                sa.text("SELECT graph_revision_id FROM task_rubrics WHERE id = :s"), {"s": sheet}
            ).scalar_one()
            assert current == "a" * 64

        _alembic(empty_database_url, "downgrade", "211_content_blobs_references")
        with engine.connect() as conn:
            state = _state(conn)
            assert not state["table"] and not state["column"] and state["index"] is None
            status = conn.execute(
                sa.text("SELECT status FROM task_rubrics WHERE id = :s"), {"s": sheet}
            ).scalar_one()
            assert status == "candidate"
            leftover = conn.execute(
                sa.text(
                    "SELECT count(*) FROM pg_proc WHERE proname IN "
                    "('task_rubric_graphs_append_only', 'task_rubric_graphs_current')"
                )
            ).scalar_one()
            assert leftover == 0

        _alembic(empty_database_url, "upgrade", "head")
        with engine.connect() as conn:
            state = _state(conn)
            assert state["table"] and state["column"] and state["index"][0]

            # What an interrupted CONCURRENTLY build leaves behind is rebuilt.
            conn.execute(
                sa.text(
                    "UPDATE pg_index SET indisvalid = false "
                    "WHERE indexrelid = 'ux_task_rubrics_one_second_active'::regclass"
                )
            )
            migration(M212).build_second_active_index(conn)
            assert _state(conn)["index"][0] is True
    finally:
        engine.dispose()



def test_the_migration_builds_what_the_models_declare(empty_database_url):
    """Columns, nullability, constraints and indexes of the table as the
    chain builds it equal those of ``project_models.TaskRubricGraph``."""
    from project_models import TaskRubricGraph

    _alembic(empty_database_url, "upgrade", "head")
    engine = sa.create_engine(empty_database_url)
    try:
        with engine.connect() as conn:
            inspector = sa.inspect(conn)
            built = {c["name"]: c["nullable"] for c in inspector.get_columns("task_rubric_graphs")}
            checks = {c["name"] for c in inspector.get_check_constraints("task_rubric_graphs")}
            uniques = {c["name"] for c in inspector.get_unique_constraints("task_rubric_graphs")}
            indexes = {
                i["name"]
                for i in inspector.get_indexes("task_rubric_graphs")
                if not i.get("duplicates_constraint")
            }
            fks = {
                (tuple(f["constrained_columns"]), f["referred_table"], f["options"].get("ondelete"))
                for f in inspector.get_foreign_keys("task_rubric_graphs")
            }
    finally:
        engine.dispose()
    table = TaskRubricGraph.__table__
    assert built == {c.name: c.nullable for c in table.columns}
    model_checks = {c.name for c in table.constraints if isinstance(c, sa.CheckConstraint)}
    model_uniques = {c.name for c in table.constraints if isinstance(c, sa.UniqueConstraint)}
    assert checks == model_checks and uniques == model_uniques
    assert indexes == {i.name for i in table.indexes}
    assert fks == {
        (("task_id",), "tasks", "CASCADE"),
        (("project_id",), "projects", "CASCADE"),
        (("actor_id",), "users", "SET NULL"),
    }
