"""Migration 214: the key of each graph revision row, re-imports and key changes.

Runs the real chain on an empty database: up to 213, rows written the way
the store wrote them before (a sheet whose key changed between two
revisions, a sheet whose key is a JSON null, a row of a sheet that no
longer exists), then up to 214. Each row gets the key its sheet had when
the row was written, the change constraint allows ``reimported`` and
``rekeyed``, and the table is append-only again. Downgrade to 213 records
the new changes as ``recorded`` and drops the column; upgrading again
fills it once more.
"""

import json
import uuid

import pytest
import sqlalchemy as sa

from alembic.script import ScriptDirectory
from tests.migration.test_212_task_rubric_graphs import API, _alembic, _seed_sheet, migration

PREVIOUS = "213_content_blobs_judge_prompts"
M214 = "214_task_rubric_graph_changes"
KEY_A = {"unit": "BE", "thresholds": list(range(5, 95, 5)), "rounding": "floor", "pass_grade": 4}
KEY_B = {**KEY_A, "pass_grade": 5}


def _graph_row(conn, sheet, task, project, version, revision, change="recorded") -> None:
    conn.execute(
        sa.text(
            "INSERT INTO task_rubric_graphs (rubric_id, task_id, project_id, version, change, "
            "contract, revision_id, document_sha256, document) VALUES "
            "(:s, :t, :p, :v, :c, 'routes-v1', :rev, :rev, '{}'::jsonb)"
        ),
        {"s": sheet, "t": task, "p": project, "v": version, "c": change, "rev": revision},
    )


def _set_key(conn, sheet, key) -> None:
    conn.execute(
        sa.text("UPDATE task_rubrics SET grade_scale = CAST(:k AS jsonb) WHERE id = :s"),
        {"k": json.dumps(key), "s": sheet},
    )


def _keys(conn, sheet) -> list:
    return [
        tuple(row)
        for row in conn.execute(
            sa.text(
                "SELECT version, change, grade_scale, grade_scale IS NULL FROM task_rubric_graphs "
                "WHERE rubric_id = :s ORDER BY version"
            ),
            {"s": sheet},
        )
    ]


def test_revision_chain():
    from project_models import TASK_RUBRIC_GRAPH_CHANGES

    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(M214).down_revision == PREVIOUS
    assert migration(M214).CHANGES == TASK_RUBRIC_GRAPH_CHANGES


@pytest.mark.timeout(900)
def test_upgrade_fills_the_keys_downgrade_upgrade(empty_database_url):
    _alembic(empty_database_url, "upgrade", PREVIOUS)
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # Every statement commits on its own, so the version trigger of
            # task_rubrics records each key with its own timestamp.
            project, task, sheet = _seed_sheet(conn, "candidate")
            _set_key(conn, sheet, KEY_A)
            _graph_row(conn, sheet, task, project, 1, "a" * 64)
            _set_key(conn, sheet, KEY_B)
            _graph_row(conn, sheet, task, project, 2, "b" * 64)
            _, null_task, null_sheet = _seed_sheet(conn, "candidate")
            null_project = conn.execute(
                sa.text("SELECT project_id FROM tasks WHERE id = :t"), {"t": null_task}
            ).scalar_one()
            _set_key(conn, null_sheet, None)
            _graph_row(conn, null_sheet, null_task, null_project, 1, "c" * 64)
            gone = f"deleted-{uuid.uuid4().hex[:8]}"
            _graph_row(conn, gone, task, project, 1, "d" * 64)

        _alembic(empty_database_url, "upgrade", M214)
        with engine.connect() as conn:
            assert _keys(conn, sheet) == [
                (1, "recorded", KEY_A, False),
                (2, "recorded", KEY_B, False),
            ]
            assert _keys(conn, null_sheet) == [(1, "recorded", None, True)]
            assert _keys(conn, gone) == [(1, "recorded", None, True)]
            definition = migration(M214)._constraint_definition(conn)
            assert migration(M214)._allows(definition, ("recorded", "reimported", "rekeyed"))
            _graph_row(conn, sheet, task, project, 3, "e" * 64, change="reimported")
            _graph_row(conn, sheet, task, project, 4, "e" * 64, change="rekeyed")
            with pytest.raises(sa.exc.DBAPIError, match="ck_task_rubric_graphs_change"):
                _graph_row(conn, sheet, task, project, 5, "f" * 64, change="guessed")
            with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                conn.execute(
                    sa.text(
                        "UPDATE task_rubric_graphs SET grade_scale = NULL WHERE rubric_id = :s"
                    ),
                    {"s": sheet},
                )

        _alembic(empty_database_url, "downgrade", PREVIOUS)
        with engine.connect() as conn:
            columns = {c["name"] for c in sa.inspect(conn).get_columns("task_rubric_graphs")}
            assert "grade_scale" not in columns
            changes = conn.execute(
                sa.text(
                    "SELECT version, change FROM task_rubric_graphs WHERE rubric_id = :s "
                    "ORDER BY version"
                ),
                {"s": sheet},
            ).all()
            assert [tuple(r) for r in changes] == [(v, "recorded") for v in (1, 2, 3, 4)]
            with pytest.raises(sa.exc.DBAPIError, match="ck_task_rubric_graphs_change"):
                _graph_row(conn, sheet, task, project, 5, "f" * 64, change="reimported")

        _alembic(empty_database_url, "upgrade", "head")
        with engine.connect() as conn:
            assert [row[2] for row in _keys(conn, sheet)][:2] == [KEY_A, KEY_B]
    finally:
        engine.dispose()
