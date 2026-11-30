"""Migration 170: one release mode per project and the release state of every
grading in the ``task_evaluation_metric_keys`` mirror.

The shared test DB already carries the columns and functions (the models),
so the schema step must be a no-op through its guards. The project backfill
is exact: the mode the configs imply (``grading_basis.release_mode_from_configs``,
kept verbatim in the migration), stored only where none is, NULL for a
project without automatic configs, and mixed projects counted. The fill
brings the two mirror columns of rows written before the trigger knew them
in line, across batch boundaries, and ``downgrade()`` removes everything.
A mixed project made ``review`` keeps every grade a student already
received: the migration touches no grading row, only a grading written
after it waits for the teacher.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

import current_scores
import grading_basis

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "170_grading_release_mode"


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


def _config(cid, metric="llm_judge_custom", **params):
    return {"id": cid, "metric": metric, "metric_parameters": params, "enabled": True}


HOLD = _config("hold", auto_release=False)
RELEASE = _config("release", auto_release=True)
PLAIN = _config("plain")
FEEDBACK_NO_KEY = _config("feedback", metric="llm_judge_feedback")
FEEDBACK_RELEASE = _config("feedback", metric="llm_judge_feedback", auto_release=True)
HUMAN = _config("human", metric="korrektur_falloesung", auto_release=False)

CASES = {
    "all hold": ([HOLD], "review"),
    "all release": ([RELEASE, PLAIN], "immediate"),
    "mixed": ([HOLD, PLAIN], "review"),
    "feedback without the key": ([FEEDBACK_NO_KEY], "review"),
    "feedback released next to a plain one": ([FEEDBACK_RELEASE, PLAIN], "immediate"),
    "feedback without the key next to a plain one": ([FEEDBACK_NO_KEY, PLAIN], "review"),
    "only a human method": ([HUMAN], None),
    "a disabled holding config": ([{**HOLD, "enabled": False}, PLAIN], "immediate"),
    "no configs": ([], None),
}


def _user(db):
    from models import User

    suffix = uuid.uuid4().hex[:8]
    user = User(id=str(uuid.uuid4()), username=f"mig170-{suffix}",
                email=f"mig170-{suffix}@example.com", hashed_password="x", name="Mig 170")
    db.add(user)
    db.flush()
    return user


def _projects(db: Session, cases):
    from project_models import Project

    user = _user(db)
    ids = {}
    for name, (configs, _mode) in cases.items():
        project = Project(
            id=str(uuid.uuid4()), title=f"mig170 {name}", created_by=user.id,
            evaluation_config={"evaluation_configs": configs},
        )
        db.add(project)
        ids[name] = project.id
    db.flush()
    return ids


def _mode(conn, project_id):
    return conn.execute(
        text("SELECT grading_release_mode FROM projects WHERE id = :id"), {"id": project_id}
    ).scalar()


class TestMigration170:
    def test_schema_step_is_a_no_op_on_the_finished_schema(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.add_schema()
            mig.add_schema()
        columns = {c["name"] for c in inspect(conn).get_columns("projects")}
        assert "grading_release_mode" in columns
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert {"review_status", "has_result"} <= mirror

    def test_the_constraint_refuses_an_unknown_mode(self, test_db: Session):
        ids = _projects(test_db, {"x": ([], None)})
        with pytest.raises(DBAPIError):
            with test_db.begin_nested():
                test_db.execute(
                    text("UPDATE projects SET grading_release_mode = 'later' WHERE id = :id"),
                    {"id": ids["x"]},
                )

    def test_backfill_is_exact(self, test_db: Session):
        conn = test_db.get_bind()
        ids = _projects(test_db, CASES)
        # A project that already has a mode keeps it.
        kept = _projects(test_db, {"kept": ([HOLD], None)})["kept"]
        conn.execute(
            text("UPDATE projects SET grading_release_mode = 'immediate' WHERE id = :id"),
            {"id": kept},
        )
        mig = _load()

        counts = mig.backfill_projects(conn)

        for name, (configs, mode) in CASES.items():
            assert _mode(conn, ids[name]) == mode, name
            # The platform rule implies the same mode wherever one is stored.
            if mode is not None:
                assert grading_basis.release_mode_from_configs(configs) == mode, name
        assert _mode(conn, kept) == "immediate"
        assert counts["mixed"] >= 2
        assert counts["review"] >= 4 and counts["immediate"] >= 2
        # Idempotent: a second pass changes nothing it already stored.
        mig.backfill_projects(conn)
        assert all(_mode(conn, ids[name]) == mode for name, (_c, mode) in CASES.items())

    def test_backfill_reads_a_json_text_config(self):
        mig = _load()
        assert mig.backfill_mode('{"evaluation_configs": [{"metric": "llm_judge_feedback"}]}') == "review"
        assert mig.backfill_mode("not json") is None
        assert mig.is_mixed({"evaluation_configs": [HOLD, PLAIN]})
        assert not mig.is_mixed({"evaluation_configs": [HOLD, FEEDBACK_NO_KEY]})

    def test_fill_brings_old_mirror_rows_in_line(self, test_db: Session):
        from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
        from project_models import Project, Task

        conn = test_db.get_bind()
        user = _user(test_db)
        project = Project(id=str(uuid.uuid4()), title="mig170 fill", created_by=user.id)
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
        shapes = [
            ({"m": {"value": 0.5, "details": {"review": {"status": "draft"}}}}, "draft", True),
            ({"m": {"value": 0.5, "details": {"review": {"status": "released"}}}}, "released", True),
            ({"m": {"value": None, "error": "x"}}, None, False),
            ({"m": {"value": None, "details": {"feedback_only": True}}}, "draft", True),
        ]
        base = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
        ids = []
        for i, (metrics, _status, _result) in enumerate(shapes):
            row = TaskEvaluation(
                id=f"mig170-{uuid.uuid4().hex[:8]}-{i}", evaluation_id=run.id,
                judge_run_id=judge.id, task_id=task.id, field_name=f"f{i}", answer_type="text",
                ground_truth="x", prediction="x", metrics=metrics, passed=True,
                created_at=base - timedelta(days=30) + timedelta(minutes=i),
            )
            test_db.add(row)
            ids.append(row.id)
        test_db.flush()
        # A mirror from before the migration: the columns at their defaults.
        conn.execute(
            text(
                "UPDATE task_evaluation_metric_keys SET review_status = NULL, has_result = false "
                "WHERE task_evaluation_id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        mig = _load()

        written = mig.fill(conn, blocks=1)

        assert written >= 3
        got = dict(
            (r[0], (r[1], r[2]))
            for r in conn.execute(
                text(
                    "SELECT task_evaluation_id, review_status, has_result "
                    "FROM task_evaluation_metric_keys WHERE task_evaluation_id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        )
        assert [got[i] for i in ids] == [(status, result) for _m, status, result in shapes]
        assert mig.fill(conn, blocks=1) == 0

    def test_a_mixed_project_keeps_the_grades_students_already_received(
        self, test_db: Session
    ):
        from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
        from project_models import Project, Task

        conn = test_db.get_bind()
        user = _user(test_db)
        evaluation_config = {"evaluation_configs": [HOLD, PLAIN]}
        project = Project(id=str(uuid.uuid4()), title="mig170 mixed grades",
                          created_by=user.id, evaluation_config=evaluation_config)
        test_db.add(project)
        test_db.flush()
        task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1)
        test_db.add(task)
        test_db.flush()
        base = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)

        def _grading(config_id, metrics, minutes):
            run = EvaluationRun(id=str(uuid.uuid4()), project_id=project.id, model_id="m",
                                evaluation_type_ids=["x"], metrics={}, status="completed",
                                created_by=user.id)
            test_db.add(run)
            test_db.flush()
            judge = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id,
                                       judge_model_id=None, run_index=0, status="completed")
            test_db.add(judge)
            test_db.flush()
            row = TaskEvaluation(
                id=f"mig170-{uuid.uuid4().hex[:8]}", evaluation_id=run.id,
                judge_run_id=judge.id, task_id=task.id, evaluation_config_id=config_id,
                field_name=f"{config_id}|human:loesung|task.musterloesung",
                answer_type="text", ground_truth="x", prediction="x", metrics=metrics,
                passed=True, created_at=base + timedelta(minutes=minutes),
            )
            test_db.add(row)
            test_db.flush()
            return row

        never_held_metrics = {"llm_judge_custom": {"value": 0.8}}
        released_metrics = {
            "llm_judge_custom": {"value": 0.6, "details": {"review": {"status": "released"}}}
        }
        never_held = _grading("plain", never_held_metrics, 0)
        released = _grading("hold", released_metrics, 0)
        mig = _load()

        mig.backfill_projects(conn)
        mig.fill(conn)

        test_db.expire_all()
        assert _mode(conn, project.id) == "review"
        assert never_held.metrics == never_held_metrics
        assert released.metrics == released_metrics
        mirror = dict(
            conn.execute(
                text(
                    "SELECT task_evaluation_id, review_status FROM task_evaluation_metric_keys "
                    "WHERE task_evaluation_id = ANY(:ids)"
                ),
                {"ids": [never_held.id, released.id]},
            ).all()
        )
        assert mirror == {never_held.id: None, released.id: "released"}
        configs = current_scores.configs_by_id(evaluation_config)
        picks = current_scores.pick_cells([never_held, released], configs)
        assert sorted(p.current.id for p in picks.values()) == sorted([never_held.id, released.id])
        assert all(p.draft is None for p in picks.values())

        # A grading written after the migration follows the project's mode.
        mode = grading_basis.project_release_mode(project)
        plain = next(
            c for c in grading_basis.apply_release_mode(evaluation_config["evaluation_configs"], mode)
            if c["id"] == "plain"
        )
        new = _grading(
            "plain",
            grading_basis.stamp_grading_basis(
                {"llm_judge_custom": {"value": 0.3}}, plain, on_submit=True
            ),
            60,
        )

        picks = current_scores.pick_cells([never_held, released, new], configs)
        cell = next(p for p in picks.values() if p.current.id == never_held.id)
        assert cell.draft.id == new.id
        assert current_scores.row_awaits_release(new)

    def test_downgrade_removes_everything_then_the_schema_step_rebuilds(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load()
        with _op_context(conn):
            mig.downgrade()
        assert "grading_release_mode" not in {c["name"] for c in inspect(conn).get_columns("projects")}
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert not {"review_status", "has_result"} & mirror
        assert conn.execute(
            text("SELECT 1 FROM pg_proc WHERE proname = 'task_evaluation_review_status'")
        ).first() is None
        with _op_context(conn):
            mig.add_schema()
        mirror = {c["name"] for c in inspect(conn).get_columns("task_evaluation_metric_keys")}
        assert {"review_status", "has_result"} <= mirror
