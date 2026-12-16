"""Migration 171: ``task_evaluations.grading_origin`` and the mirror's
``grading_origin`` / ``gap_fill_only``.

The shared test DB already carries the columns, the function and the
trigger (the models), so ``upgrade()`` must be a no-op through its guards.
Its statements are the models' verbatim. The trigger writes both mirror
columns on insert and recomputes them when the origin or the metrics
change (a teacher's release), and ``downgrade()`` removes everything that
``upgrade()`` then rebuilds.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "171_grading_origin"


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


def _row(test_db: Session, metrics, origin):
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation, User
    from project_models import Project, Task

    suffix = uuid.uuid4().hex[:8]
    user = User(id=str(uuid.uuid4()), username=f"mig171-{suffix}",
                email=f"mig171-{suffix}@example.com", hashed_password="x", name="Mig 171")
    test_db.add(user)
    test_db.flush()
    project = Project(id=str(uuid.uuid4()), title="mig171", created_by=user.id)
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
    row = TaskEvaluation(
        id=str(uuid.uuid4()), evaluation_id=run.id, judge_run_id=judge.id, task_id=task.id,
        field_name="f", answer_type="text", ground_truth="x", prediction="x",
        metrics=metrics, passed=True, grading_origin=origin,
    )
    test_db.add(row)
    test_db.flush()
    return row


def _mirror(conn, row_id):
    return tuple(
        conn.execute(
            text(
                "SELECT grading_origin, gap_fill_only FROM task_evaluation_metric_keys "
                "WHERE task_evaluation_id = :id"
            ),
            {"id": row_id},
        ).one()
    )


class TestMigration171:
    def test_the_statements_are_the_models(self):
        import models

        mig = _load()
        assert mig._GAP_FILL_ONLY_FUNCTION == models.TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION
        # Migration 194 replaced the sync function; what it restores on
        # downgrade must be exactly this migration's.
        mig_194_spec = importlib.util.spec_from_file_location(
            "mig_194_detail_grade_points",
            os.path.join(VERSIONS, "194_task_evaluation_detail_grade_points.py"),
        )
        mig_194 = importlib.util.module_from_spec(mig_194_spec)  # type: ignore[arg-type]
        mig_194_spec.loader.exec_module(mig_194)  # type: ignore[union-attr]
        assert mig._SYNC_FUNCTION == mig_194._SYNC_FUNCTION_171
        assert mig._ROW_TRIGGER == models.TASK_EVALUATION_METRIC_KEYS_ROW_TRIGGER
        assert mig.down_revision == "170_grading_release_mode"

    def test_upgrade_is_a_no_op_on_the_finished_schema(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()
        assert "grading_origin" in {c["name"] for c in inspect(conn).get_columns("task_evaluations")}
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert {"grading_origin", "gap_fill_only"} <= mirror

    def test_the_trigger_keeps_both_columns_in_step(self, test_db: Session):
        conn = test_db.get_bind()
        row = _row(test_db, {"m": {"value": 0.5}}, "batch")
        assert _mirror(conn, row.id) == ("batch", True)

        row.metrics = {"m": {"value": 0.5, "details": {
            "review": {"status": "released", "released_by": "teacher"}}}}
        test_db.flush()
        assert _mirror(conn, row.id) == ("batch", False)

        row.grading_origin = "regrade"
        row.metrics = {"m": {"value": 0.5}}
        test_db.flush()
        assert _mirror(conn, row.id) == ("regrade", False)

        legacy = _row(test_db, {"m": {"value": 0.5}}, None)
        assert _mirror(conn, legacy.id) == (None, False)

    def test_downgrade_removes_everything_then_upgrade_rebuilds(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.downgrade()
        assert "grading_origin" not in {
            c["name"] for c in inspect(conn).get_columns("task_evaluations")
        }
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert not {"grading_origin", "gap_fill_only"} & mirror
        assert conn.execute(
            text("SELECT 1 FROM pg_proc WHERE proname = 'task_evaluation_gap_fill_only'")
        ).first() is None
        with _op_context(conn):
            mig.upgrade()
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert {"grading_origin", "gap_fill_only"} <= mirror
