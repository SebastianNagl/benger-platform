"""Migration 187: legacy re-grades and teacher-released batch gradings get their origin.

The fixture holds the shapes of rows written before core 2.101 (no
``grading_origin``) that production and older databases carry: rows of an
explicit re-grade run, batch rows a teacher released (a metric blob's
``details`` and a flat ``<metric>_details`` sibling), batch rows the judge
released or nobody released, and teacher-released rows of a grading on
submit (``immediate`` and the legacy ``llm_judge`` run), of a human
Korrektur and of a task without an answer, plus a model generation's row of
a re-grade run and rows that already carry an origin. Only the first two
kinds change. The sync tests run inside the ``test_db`` transaction, the
dashboard tests inside ``async_test_db``'s; both roll back, the record table
included.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import text

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "187_legacy_grading_origin"
METRIC = "llm_judge_custom"
TEACHER = {"status": "released", "released_by": "teacher", "released_at": "2026-11-20T10:00:00Z"}
JUDGE = {"status": "released", "released_by": "judge", "reason": "batch"}
DRAFT = {"status": "draft", "reason": "held"}


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location(f"mig_{NAME}", os.path.join(VERSIONS, f"{NAME}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _uid() -> str:
    return str(uuid.uuid4())


def _metrics(review=None, *, flat=False):
    """A judge row's metrics, its review (if any) in the blob's ``details``
    or, ``flat``, in a ``<metric>_details`` sibling."""
    if flat:
        details = {"review": review} if review else {}
        return {METRIC: 0.5, f"{METRIC}_details": details}
    return {METRIC: {"value": 0.5, "details": {"review": review} if review else {}}}


class _Fixture:
    def __init__(self, db):
        from models import User
        from project_models import Annotation, Project, Task

        self.db = db
        self.user = User(
            id=_uid(),
            username=f"mig187-{_uid()[:8]}",
            email=f"mig187-{_uid()[:8]}@example.com",
            name="Mig 187",
            hashed_password="x",
        )
        db.add(self.user)
        db.flush()
        self.project = Project(id=_uid(), title="Exam", created_by=self.user.id)
        db.add(self.project)
        db.flush()
        self.task = Task(id=_uid(), project_id=self.project.id, data={"text": "x"}, inner_id=1)
        db.add(self.task)
        db.flush()
        self.answer = Annotation(
            id=_uid(),
            task_id=self.task.id,
            project_id=self.project.id,
            completed_by=self.user.id,
            result=[{"value": {"text": ["Antwort"]}}],
        )
        db.add(self.answer)
        db.flush()
        self.start = datetime.now(timezone.utc)
        self.count = 0

    def generation(self):
        from models import Generation, ResponseGeneration

        response = ResponseGeneration(
            id=_uid(),
            project_id=self.project.id,
            task_id=self.task.id,
            model_id="gpt-4o",
            status="completed",
            created_by=self.user.id,
        )
        self.db.add(response)
        self.db.flush()
        generation = Generation(
            id=_uid(),
            generation_id=response.id,
            task_id=self.task.id,
            model_id="gpt-4o",
            case_data="x",
            response_content="y",
            status="completed",
        )
        self.db.add(generation)
        self.db.flush()
        return generation

    def run(self, meta):
        from models import EvaluationJudgeRun, EvaluationRun

        run = EvaluationRun(
            id=_uid(),
            project_id=self.project.id,
            model_id="gpt-4o",
            evaluation_type_ids=[METRIC],
            metrics={},
            eval_metadata=meta,
            status="completed",
            created_by=self.user.id,
        )
        self.db.add(run)
        self.db.flush()
        judge = EvaluationJudgeRun(
            id=_uid(), evaluation_id=run.id, judge_model_id="judge", run_index=0,
            status="completed",
        )
        self.db.add(judge)
        self.db.flush()
        return run, judge

    def row(self, meta, metrics, *, origin=None, answer=True, generation=None):
        """One row of a new run with ``meta`` as its ``eval_metadata``."""
        from models import TaskEvaluation

        run, judge = self.run(meta)
        self.count += 1
        row = TaskEvaluation(
            id=_uid(),
            evaluation_id=run.id,
            judge_run_id=judge.id,
            task_id=self.task.id,
            annotation_id=self.answer.id if answer and generation is None else None,
            generation_id=generation.id if generation is not None else None,
            field_name="judge|loesung|musterloesung",
            evaluation_config_id="judge",
            answer_type="long_text",
            ground_truth="x",
            prediction="x",
            metrics=metrics,
            passed=True,
            grading_origin=origin,
            created_at=self.start + timedelta(seconds=self.count),
        )
        self.db.add(row)
        self.db.flush()
        return row.id


BATCH = {"evaluation_type": "evaluation"}
REGRADE = {"evaluation_type": "evaluation", "regrade": True}


def _shapes(f: _Fixture):
    """``{name: (row id, origin after the upgrade)}`` for every shape."""
    gen = f.generation()
    return {
        # Changed.
        "regrade": (f.row(REGRADE, _metrics()), "regrade"),
        "regrade_draft": (f.row(REGRADE, _metrics({"status": "draft", "reason": "regrade"})), "regrade"),
        "regrade_teacher": (f.row(REGRADE, _metrics(TEACHER)), "regrade"),
        "batch_teacher": (f.row(BATCH, _metrics(TEACHER)), "batch"),
        "batch_teacher_flat": (f.row(BATCH, _metrics(TEACHER, flat=True)), "batch"),
        "batch_false_regrade_teacher": (
            f.row({**BATCH, "regrade": False}, _metrics(TEACHER)), "batch",
        ),
        # Left as they are.
        "regrade_generation": (f.row(REGRADE, _metrics(), generation=gen), None),
        "regrade_task_row": (f.row(REGRADE, _metrics(), answer=False), None),
        "regrade_has_origin": (f.row(REGRADE, _metrics(), origin="regrade"), "regrade"),
        "batch_plain": (f.row(BATCH, _metrics()), None),
        "batch_judge": (f.row(BATCH, _metrics(JUDGE)), None),
        "batch_draft": (f.row(BATCH, _metrics(DRAFT)), None),
        "batch_teacher_withdrawn": (
            f.row(BATCH, _metrics({"status": "draft", "released_by": "teacher"})), None,
        ),
        "batch_teacher_has_origin": (
            f.row(BATCH, _metrics(TEACHER), origin="gap_fill"), "gap_fill",
        ),
        "immediate_teacher": (f.row({"evaluation_type": "immediate"}, _metrics(TEACHER)), None),
        "llm_judge_teacher": (f.row({"evaluation_type": "llm_judge"}, _metrics(TEACHER)), None),
        "korrektur_teacher": (
            f.row({"evaluation_type": "korrektur_custom"}, _metrics(TEACHER)), None,
        ),
        "no_metadata_teacher": (f.row(None, _metrics(TEACHER)), None),
    }


def _origins(db, ids):
    rows = db.execute(
        text("SELECT id, grading_origin FROM task_evaluations WHERE id = ANY(:ids)"),
        {"ids": list(ids)},
    ).all()
    return {row.id: row.grading_origin for row in rows}


def _mirror(db, ids):
    rows = db.execute(
        text(
            "SELECT task_evaluation_id, grading_origin, gap_fill_only "
            "FROM task_evaluation_metric_keys WHERE task_evaluation_id = ANY(:ids)"
        ),
        {"ids": list(ids)},
    ).all()
    return {row.task_evaluation_id: (row.grading_origin, row.gap_fill_only) for row in rows}


def _record(db, migration):
    if not db.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": migration.RECORD_TABLE}).scalar():
        return None
    return dict(
        db.execute(
            text(f"SELECT task_evaluation_id, grading_origin FROM {migration.RECORD_TABLE}")
        ).all()
    )


def _apply(migration, db, step):
    with patch.object(migration.op, "get_bind", return_value=db.connection()):
        getattr(migration, step)()
    db.commit()


@pytest.mark.integration
class TestMigration187:
    def test_revision_chains_after_186(self, migration):
        assert migration.revision == NAME
        assert migration.down_revision == "186_llm_leaderboard_project_stats"

    def test_only_legacy_regrades_and_teacher_released_batch_rows_change(
        self, test_db, migration, capsys
    ):
        shapes = _shapes(_Fixture(test_db))
        test_db.commit()
        ids = {row_id for row_id, _ in shapes.values()}

        _apply(migration, test_db, "upgrade")

        origins = _origins(test_db, ids)
        assert {name: origins[row_id] for name, (row_id, _) in shapes.items()} == {
            name: expected for name, (_, expected) in shapes.items()
        }
        changed = {
            row_id: expected
            for name, (row_id, expected) in shapes.items()
            if expected in ("regrade", "batch") and name not in ("regrade_has_origin",)
        }
        assert _record(test_db, migration) == changed
        assert "187: gave legacy rows of submitted answers their origin: regrade=3, batch=3" in (
            capsys.readouterr().out
        )

    def test_the_mirror_follows_and_no_row_becomes_gap_fill_only(self, test_db, migration):
        """A ``regrade`` row and a teacher-released ``batch`` row rank like a
        row without an origin, so the current grading of a cell stays."""
        shapes = _shapes(_Fixture(test_db))
        test_db.commit()
        changed = [shapes[n][0] for n in ("regrade", "regrade_teacher", "batch_teacher", "batch_teacher_flat")]
        assert {v for v in _mirror(test_db, changed).values()} == {(None, False)}

        _apply(migration, test_db, "upgrade")

        mirror = _mirror(test_db, changed)
        assert mirror[shapes["regrade"][0]] == ("regrade", False)
        assert mirror[shapes["regrade_teacher"][0]] == ("regrade", False)
        assert mirror[shapes["batch_teacher"][0]] == ("batch", False)
        assert mirror[shapes["batch_teacher_flat"][0]] == ("batch", False)

    def test_second_upgrade_changes_nothing(self, test_db, migration, capsys):
        shapes = _shapes(_Fixture(test_db))
        test_db.commit()
        ids = {row_id for row_id, _ in shapes.values()}

        _apply(migration, test_db, "upgrade")
        after_first = (_origins(test_db, ids), _record(test_db, migration))
        capsys.readouterr()

        _apply(migration, test_db, "upgrade")

        assert (_origins(test_db, ids), _record(test_db, migration)) == after_first
        assert "regrade=0, batch=0" in capsys.readouterr().out

    def test_downgrade_restores_exactly_the_changed_rows(self, test_db, migration, capsys):
        f = _Fixture(test_db)
        shapes = _shapes(f)
        test_db.commit()
        ids = {row_id for row_id, _ in shapes.values()}
        original = _origins(test_db, ids)

        _apply(migration, test_db, "upgrade")
        upgraded = _origins(test_db, ids)
        assert upgraded != original

        # Rows written after the upgrade by today's code carry the same
        # origins; the downgrade leaves them alone.
        new_regrade = f.row(REGRADE, _metrics(), origin="regrade")
        new_batch = f.row(BATCH, _metrics(TEACHER), origin="batch")
        test_db.commit()
        capsys.readouterr()

        _apply(migration, test_db, "downgrade")

        assert _origins(test_db, ids) == original
        assert _origins(test_db, [new_regrade, new_batch]) == {
            new_regrade: "regrade",
            new_batch: "batch",
        }
        assert _record(test_db, migration) is None
        assert "187 downgrade: restored rows=6" in capsys.readouterr().out

        # Upgrade again: the same end state as the first upgrade.
        _apply(migration, test_db, "upgrade")
        assert _origins(test_db, ids) == upgraded

    def test_downgrade_without_a_record_changes_nothing(self, test_db, migration, capsys):
        """A database built from the models and stamped at the head has no record."""
        shapes = _shapes(_Fixture(test_db))
        test_db.commit()
        ids = {row_id for row_id, _ in shapes.values()}
        before = _origins(test_db, ids)

        _apply(migration, test_db, "downgrade")

        assert _origins(test_db, ids) == before
        assert "187 downgrade: no record, restored rows=0" in capsys.readouterr().out


# --- What the student sees -------------------------------------------------


async def _legacy_grade(db, annotation, *, model_id, meta, value, minutes, review=None):
    """A row written before 2.101: no ``grading_origin``."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from tests.integration.test_dashboard_personal_view import NOW

    run = EvaluationRun(
        id=_uid(),
        project_id=annotation.project_id,
        model_id=model_id,
        evaluation_type_ids=[],
        metrics={},
        eval_metadata=meta,
        created_by=annotation.completed_by,
    )
    db.add(run)
    await db.flush()
    judge = EvaluationJudgeRun(id=_uid(), evaluation_id=run.id, judge_model_id="judge")
    db.add(judge)
    await db.flush()
    db.add(
        TaskEvaluation(
            id=_uid(),
            evaluation_id=run.id,
            judge_run_id=judge.id,
            task_id=annotation.task_id,
            annotation_id=annotation.id,
            field_name="loesung",
            evaluation_config_id="judge",
            answer_type="long_text",
            ground_truth="...",
            prediction="...",
            metrics={METRIC: {"value": value, "details": {"review": review} if review else {}}},
            passed=True,
            created_at=NOW + timedelta(minutes=minutes),
        )
    )
    await db.commit()


async def _upgrade_async(migration, db):
    def run(session):
        with patch.object(migration.op, "get_bind", return_value=session.connection()):
            migration.upgrade()

    await db.run_sync(run)
    await db.commit()


@pytest.mark.integration
@pytest.mark.asyncio
class TestStudentDashboard:
    """GET /api/student/score-history takes a batch run's row only through
    its origin (``routers.projects.helpers.student_visible_rows``)."""

    async def _course(self, db, mode):
        from tests.integration.test_dashboard_personal_view import _school, _tasks
        from tests.integration.test_student_dashboard_current_grade import CONFIG

        w = await _school(db)
        course = w["course"]
        course.grading_release_mode = mode
        course.evaluation_config = {"evaluation_configs": [CONFIG]}
        await db.commit()
        t1, _t2 = await _tasks(db, course)
        return w["student"], t1

    async def test_a_legacy_regrade_replaces_the_grade_shown(
        self, async_test_client, async_test_db, migration
    ):
        from tests.integration.test_dashboard_personal_view import _answer
        from tests.integration.test_student_dashboard_current_grade import (
            REGRADE_RELEASE,
            _history,
        )

        db = async_test_db
        student, task = await self._course(db, "immediate")
        answer = await _answer(db, task, student)
        await _legacy_grade(db, answer, model_id="immediate",
                            meta={"evaluation_type": "immediate"}, value=0.6, minutes=0)
        await _legacy_grade(db, answer, model_id="gpt-4o", meta=REGRADE, value=0.4,
                            minutes=5, review=REGRADE_RELEASE)
        # Without an origin the teacher's re-grade never reaches the student.
        assert await _history(async_test_client, student) == [0.6]

        await _upgrade_async(migration, db)

        assert await _history(async_test_client, student) == [0.4]

    async def test_a_legacy_teacher_released_batch_grade_is_shown(
        self, async_test_client, async_test_db, migration
    ):
        from tests.integration.test_dashboard_personal_view import _answer
        from tests.integration.test_student_dashboard_current_grade import _history

        db = async_test_db
        student, task = await self._course(db, "review")
        answer = await _answer(db, task, student)
        await _legacy_grade(db, answer, model_id="gpt-4o", meta=BATCH, value=0.7,
                            minutes=0, review=TEACHER)
        assert await _history(async_test_client, student) == []

        await _upgrade_async(migration, db)

        assert await _history(async_test_client, student) == [0.7]

    async def test_a_legacy_batch_row_nobody_released_stays_hidden(
        self, async_test_client, async_test_db, migration
    ):
        from tests.integration.test_dashboard_personal_view import _answer
        from tests.integration.test_student_dashboard_current_grade import _history

        db = async_test_db
        student, task = await self._course(db, "immediate")
        answer = await _answer(db, task, student)
        await _legacy_grade(db, answer, model_id="immediate",
                            meta={"evaluation_type": "immediate"}, value=0.6, minutes=0)
        await _legacy_grade(db, answer, model_id="gpt-4o", meta=BATCH, value=0.9,
                            minutes=5, review=JUDGE)

        await _upgrade_async(migration, db)

        assert await _history(async_test_client, student) == [0.6]
