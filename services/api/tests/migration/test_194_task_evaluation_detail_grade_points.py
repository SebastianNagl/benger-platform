"""Migration 194: the mirror's ``detail_grade_points``.

The shared test DB already carries the column, the function and the trigger
function (the models), so the schema step must be a no-op through its
guards, and its statements are the models' verbatim. The function picks the
numeric ``details.grade_points`` of every metric and nothing else, the
trigger keeps the column in step with the metrics, the fill brings rows
written before the trigger knew the column in line across batch boundaries,
and ``downgrade()`` removes everything that the schema step then rebuilds.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "194_task_evaluation_detail_grade_points"


def _load():
    spec = importlib.util.spec_from_file_location(f"mig_{NAME}", os.path.join(VERSIONS, f"{NAME}.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(connection)):
        yield


def _grade(value, points):
    return {"value": value, "details": {"raw_score": value * 100, "grade_points": points}}


SHAPES = [
    # (metrics, expected detail_grade_points)
    ({"llm_judge_falloesung": _grade(0.6, 9)}, {"llm_judge_falloesung": 9}),
    (
        {"llm_judge_falloesung": _grade(0.6, 9.5), "llm_judge_rubric": _grade(0.4, 4)},
        {"llm_judge_falloesung": 9.5, "llm_judge_rubric": 4},
    ),
    # Only JSON numbers count: a string, a boolean or null is no grade.
    ({"m": {"value": 0.5, "details": {"grade_points": "9"}}}, None),
    ({"m": {"value": 0.5, "details": {"grade_points": True}}}, None),
    ({"m": {"value": 0.5, "details": {"grade_points": None}}}, None),
    # No details, details that are not an object, a flat key, plain numbers.
    ({"m": {"value": 0.5}}, None),
    ({"m": {"value": 0.5, "details": "text"}}, None),
    ({"m_grade_points": 9, "m": 0.5}, None),
    ({"accuracy": 0.9}, None),
    (["not", "an", "object"], None),
    (None, None),
]


def _run(test_db: Session):
    from models import EvaluationJudgeRun, EvaluationRun, User
    from project_models import Project, Task

    suffix = uuid.uuid4().hex[:8]
    user = User(id=str(uuid.uuid4()), username=f"mig194-{suffix}",
                email=f"mig194-{suffix}@example.com", hashed_password="x", name="Mig 194")
    test_db.add(user)
    test_db.flush()
    project = Project(id=str(uuid.uuid4()), title="mig194", created_by=user.id)
    test_db.add(project)
    test_db.flush()
    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1)
    run = EvaluationRun(id=str(uuid.uuid4()), project_id=project.id, model_id="m",
                        evaluation_type_ids=["x"], metrics={}, status="completed",
                        created_by=user.id)
    test_db.add_all([task, run])
    test_db.flush()
    judge = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id,
                               judge_model_id=None, run_index=0, status="completed")
    test_db.add(judge)
    test_db.flush()
    return task, run, judge


def _rows(test_db: Session, shapes, created_at=None):
    from models import TaskEvaluation

    task, run, judge = _run(test_db)
    rows = []
    for i, (metrics, _expected) in enumerate(shapes):
        row = TaskEvaluation(
            id=f"mig194-{uuid.uuid4().hex[:8]}-{i}", evaluation_id=run.id,
            judge_run_id=judge.id, task_id=task.id, field_name=f"f{i}", answer_type="text",
            ground_truth="x", prediction="x", metrics=metrics, passed=True,
            **({"created_at": created_at + timedelta(minutes=i)} if created_at else {}),
        )
        test_db.add(row)
        rows.append(row)
    test_db.flush()
    return rows


def _mirror(conn, ids):
    got = dict(
        conn.execute(
            text(
                "SELECT task_evaluation_id, detail_grade_points "
                "FROM task_evaluation_metric_keys WHERE task_evaluation_id = ANY(:ids)"
            ),
            {"ids": ids},
        ).all()
    )
    return [got[i] for i in ids]


class TestMigration194:
    def test_the_statements_are_the_models(self):
        import models

        mig = _load()
        assert (
            mig._DETAIL_GRADE_POINTS_FUNCTION
            == models.TASK_EVALUATION_DETAIL_GRADE_POINTS_FUNCTION
        )
        assert mig._SYNC_FUNCTION == models.TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION
        assert mig.down_revision == "193_task_schedule"

    def test_schema_step_is_a_no_op_on_the_finished_schema(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.add_schema()
            mig.add_schema()
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert "detail_grade_points" in mirror

    @pytest.mark.parametrize("metrics, expected", SHAPES)
    def test_the_function(self, test_db: Session, metrics, expected):
        import json

        got = test_db.get_bind().execute(
            text("SELECT task_evaluation_detail_grade_points(CAST(:m AS jsonb))"),
            {"m": json.dumps(metrics)},
        ).scalar()
        assert got == expected

    def test_the_trigger_keeps_the_column_in_step(self, test_db: Session):
        conn = test_db.get_bind()
        rows = _rows(test_db, SHAPES)
        assert _mirror(conn, [r.id for r in rows]) == [expected for _m, expected in SHAPES]

        # A re-grade or a teacher's edit of the metrics updates the column.
        rows[0].metrics = {"llm_judge_falloesung": _grade(0.7, 11)}
        rows[-1].metrics = {"m": _grade(0.1, 1)}
        test_db.flush()
        assert _mirror(conn, [rows[0].id, rows[-1].id]) == [
            {"llm_judge_falloesung": 11},
            {"m": 1},
        ]

    def test_fill_brings_old_mirror_rows_in_line(self, test_db: Session):
        conn = test_db.get_bind()
        base = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc) - timedelta(days=30)
        rows = _rows(test_db, SHAPES, created_at=base)
        ids = [r.id for r in rows]
        # A mirror from before the migration: the column empty everywhere,
        # and one row holding a stale value.
        conn.execute(
            text(
                "UPDATE task_evaluation_metric_keys SET detail_grade_points = NULL "
                "WHERE task_evaluation_id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        conn.execute(
            text(
                "UPDATE task_evaluation_metric_keys SET detail_grade_points = '{\"x\": 1}' "
                "WHERE task_evaluation_id = :id"
            ),
            {"id": ids[-1]},
        )
        mig = _load()

        written = mig.fill(conn, blocks=1)

        assert written >= 3
        assert _mirror(conn, ids) == [expected for _m, expected in SHAPES]
        assert mig.fill(conn, blocks=1) == 0

    def test_downgrade_removes_everything_then_the_schema_step_rebuilds(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.downgrade()
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert "detail_grade_points" not in mirror
        assert conn.execute(
            text("SELECT 1 FROM pg_proc WHERE proname = 'task_evaluation_detail_grade_points'")
        ).first() is None
        # The restored trigger function still keeps the mirror.
        rows = _rows(test_db, SHAPES[:1])
        assert conn.execute(
            text("SELECT count(*) FROM task_evaluation_metric_keys WHERE task_evaluation_id = :id"),
            {"id": rows[0].id},
        ).scalar() == 1
        with _op_context(conn):
            mig.add_schema()
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert "detail_grade_points" in mirror
