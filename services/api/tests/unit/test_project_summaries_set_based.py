"""The set-based project summary refresh writes what the per-project one did.

``recompute_project_summaries`` used to compute every (project, period) row
with nine statements of its own (``_reference_summary`` below is that code,
kept here as the reference). It now reads each table once for all projects.
These tests seed projects that differ in every counted dimension, compare
the two row by row for every period, and check that the statement count no
longer grows with the number of projects.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import cast, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

import aggregate_summaries as agg
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    Generation,
    ProjectSummary,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import Annotation, Project, Task

NOW = datetime.now(timezone.utc)


def _reference_summary(db: Session, project_id: str, period: str) -> dict:
    """The per-project computation the set-based refresh replaced."""
    cutoff = agg._period_cutoff(period, NOW)
    total_tasks = db.execute(
        select(func.count(Task.id)).where(Task.project_id == project_id)
    ).scalar() or 0
    labeled_tasks = db.execute(
        select(func.count(Task.id)).where(
            Task.project_id == project_id, Task.is_labeled == True  # noqa: E712
        )
    ).scalar() or 0
    ann_stmt = select(func.count(Annotation.id)).where(
        Annotation.project_id == project_id,
        Annotation.was_cancelled == False,  # noqa: E712
        func.jsonb_array_length(cast(Annotation.result, JSONB)) > 0,
    )
    gen_stmt = (
        select(func.count(Generation.id))
        .join(Task, Generation.task_id == Task.id)
        .where(Task.project_id == project_id, Generation.parse_status == "success")
    )
    rg_stmt = select(func.count(ResponseGeneration.id)).where(
        ResponseGeneration.project_id == project_id
    )
    rg_completed_stmt = select(func.count(ResponseGeneration.id)).where(
        ResponseGeneration.project_id == project_id,
        ResponseGeneration.status == "completed",
    )
    if cutoff is not None:
        ann_stmt = ann_stmt.where(Annotation.created_at >= cutoff)
        gen_stmt = gen_stmt.where(Generation.created_at >= cutoff)
        rg_stmt = rg_stmt.where(ResponseGeneration.created_at >= cutoff)
        rg_completed_stmt = rg_completed_stmt.where(ResponseGeneration.created_at >= cutoff)
    available_models = sorted(
        {
            row[0]
            for row in db.execute(
                select(Generation.model_id)
                .join(Task, Generation.task_id == Task.id)
                .where(Task.project_id == project_id, Generation.parse_status == "success")
                .distinct()
            ).all()
            if row[0]
        }
    )
    return {
        "project_id": project_id,
        "period": period,
        "total_tasks": total_tasks,
        "labeled_tasks": labeled_tasks,
        "annotations_count": db.execute(ann_stmt).scalar() or 0,
        "generations_count": db.execute(gen_stmt).scalar() or 0,
        "response_generations_count": db.execute(rg_stmt).scalar() or 0,
        "completed_response_generations_count": db.execute(rg_completed_stmt).scalar() or 0,
        "evaluation_pairs_count": agg.count_eval_pairs_by_project(db, [project_id], cutoff)[
            project_id
        ],
        "available_models": available_models,
        "computed_at": NOW,
    }


def _id() -> str:
    return str(uuid.uuid4())


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


class _Seeder:
    def __init__(self, db: Session, user: User):
        self.db = db
        self.user = user

    def project(self) -> Project:
        project = Project(
            id=_id(), title=f"Summary {uuid.uuid4().hex[:6]}", created_by=self.user.id,
            label_config="<View/>",
        )
        self.db.add(project)
        self.db.flush()
        return project

    def task(self, project, *, labeled=False) -> Task:
        task = Task(
            id=_id(), project_id=project.id, data={"text": "t"},
            inner_id=self.db.query(Task).filter(Task.project_id == project.id).count() + 1,
            is_labeled=labeled,
        )
        self.db.add(task)
        self.db.flush()
        return task

    def annotation(self, task, *, days=0.0, cancelled=False, result=None) -> Annotation:
        ann = Annotation(
            id=_id(), task_id=task.id, project_id=task.project_id, completed_by=self.user.id,
            result=[{"value": "x"}] if result is None else result, was_cancelled=cancelled,
            created_at=_ago(days),
        )
        self.db.add(ann)
        self.db.flush()
        return ann

    def generation(self, task, model_id, *, days=0.0, status="completed", parse_status="success"):
        rg = ResponseGeneration(
            id=_id(), project_id=task.project_id, task_id=task.id, model_id=model_id,
            status=status, created_by=self.user.id, created_at=_ago(days),
        )
        self.db.add(rg)
        self.db.flush()
        gen = Generation(
            id=_id(), generation_id=rg.id, task_id=task.id, model_id=model_id, run_index=0,
            response_content="r", case_data=json.dumps({}), status="completed",
            parse_status=parse_status, created_at=_ago(days),
        )
        self.db.add(gen)
        self.db.flush()
        return gen

    def evaluation(self, project, subjects, metrics, *, days=0.0):
        run = EvaluationRun(
            id=_id(), project_id=project.id, model_id="gpt-4o", evaluation_type_ids=["x"],
            metrics={}, eval_metadata={}, status="completed", samples_evaluated=len(subjects),
            created_by=self.user.id, created_at=_ago(days), completed_at=_ago(days),
        )
        self.db.add(run)
        self.db.flush()
        judge_run = EvaluationJudgeRun(
            id=_id(), evaluation_id=run.id, judge_model_id=None, run_index=0, status="completed"
        )
        self.db.add(judge_run)
        self.db.flush()
        for subject in subjects:
            is_generation = isinstance(subject, Generation)
            self.db.add(TaskEvaluation(
                id=_id(), evaluation_id=run.id, judge_run_id=judge_run.id,
                task_id=subject.task_id,
                generation_id=subject.id if is_generation else None,
                annotation_id=None if is_generation else subject.id,
                field_name="answer|pred|ref", evaluation_config_id="cfg", answer_type="text",
                ground_truth="g", prediction="p", metrics=metrics, passed=True,
            ))
        self.db.flush()


@pytest.fixture
def projects(test_db: Session):
    user = User(
        id=_id(), username=f"sum_{uuid.uuid4().hex[:6]}", email=f"sum_{uuid.uuid4().hex[:6]}@example.com",
        name="Summary Test", hashed_password="x", is_active=True, is_superadmin=False,
        email_verified=True,
    )
    test_db.add(user)
    test_db.flush()
    seed = _Seeder(test_db, user)

    # Every counted dimension, spread over the three periods.
    busy = seed.project()
    t1, t2, t3 = seed.task(busy, labeled=True), seed.task(busy, labeled=True), seed.task(busy)
    t4, t5 = seed.task(busy), seed.task(busy)
    # One active annotation per (task, user).
    a_now = seed.annotation(t1)
    a_10d = seed.annotation(t2, days=10)
    seed.annotation(t3, days=40)
    seed.annotation(t4, cancelled=True)
    seed.annotation(t5, result=[])
    g_now = seed.generation(t1, "gpt-4o")
    g_10d = seed.generation(t2, "claude-sonnet-4-6", days=10)
    seed.generation(t3, "gpt-4o", days=40, status="pending")
    seed.generation(t3, "mistral-large", parse_status="failed")
    seed.generation(t1, "", days=3)
    seed.evaluation(busy, [g_now, a_now], {"accuracy": 0.9, "accuracy_details": {"raw": "x"}})
    seed.evaluation(busy, [g_10d, a_10d], {"bleu": 0.4, "rouge": 0.5}, days=10)
    seed.evaluation(busy, [g_now], {"llm_judge_rubric": {"value": 0.5}}, days=45)

    # Only tasks and an old annotation.
    quiet = seed.project()
    q1 = seed.task(quiet)
    seed.task(quiet, labeled=True)
    seed.annotation(q1, days=20)

    # Response generations without a parsed generation.
    pending = seed.project()
    p1 = seed.task(pending)
    seed.generation(p1, "gpt-4o", status="failed", parse_status="failed", days=2)

    # Nothing at all.
    empty = seed.project()
    test_db.commit()
    return [busy, quiet, pending, empty]


@contextmanager
def _count_statements(db: Session):
    counted = []

    def _count(conn, cursor, statement, parameters, context, executemany):
        counted.append(statement)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", _count)
    try:
        yield counted
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_rows_equal_the_per_project_computation(test_db, projects):
    ids = [p.id for p in projects]

    rows = agg._compute_project_summaries(test_db, ids, NOW)

    expected = [_reference_summary(test_db, pid, period) for pid in ids for period in agg.PERIODS]
    assert rows == expected
    # The fixture really exercises every count and period.
    busy = {r["period"]: r for r in rows if r["project_id"] == projects[0].id}
    assert busy["overall"]["annotations_count"] > busy["monthly"]["annotations_count"] > busy["weekly"]["annotations_count"] > 0
    assert busy["overall"]["evaluation_pairs_count"] > busy["monthly"]["evaluation_pairs_count"] > busy["weekly"]["evaluation_pairs_count"] > 0
    assert busy["overall"]["available_models"] == ["claude-sonnet-4-6", "gpt-4o"]
    assert busy["overall"]["completed_response_generations_count"] < busy["overall"]["response_generations_count"]
    assert all(r[k] == 0 for r in rows if r["project_id"] == projects[3].id for k in r if k.endswith("count") or k.endswith("tasks"))


def test_statement_count_does_not_grow_with_the_projects(test_db, projects):
    ids = [p.id for p in projects]
    with _count_statements(test_db) as one:
        agg._compute_project_summaries(test_db, ids[:1], NOW)
    with _count_statements(test_db) as four:
        agg._compute_project_summaries(test_db, ids, NOW)

    assert len(one) == len(four) == 4 + len(agg.PERIODS)


def test_recompute_persists_the_rows_in_one_upsert(test_db, projects):
    with _count_statements(test_db) as statements:
        upserts = agg.recompute_project_summaries(test_db)

    listable = test_db.execute(select(func.count()).select_from(Project).where(agg.project_listable())).scalar()
    assert upserts == listable * len(agg.PERIODS)
    inserts = [s for s in statements if s.lstrip().upper().startswith("INSERT INTO PROJECT_SUMMARIES")]
    assert len(inserts) == -(-upserts // agg._SUMMARY_UPSERT_CHUNK)

    for project in projects:
        for period in agg.PERIODS:
            stored = test_db.execute(
                select(ProjectSummary).where(
                    ProjectSummary.project_id == project.id, ProjectSummary.period == period
                )
            ).scalar_one()
            want = _reference_summary(test_db, project.id, period)
            got = {k: getattr(stored, k) for k in want if k != "computed_at"}
            assert got == {k: v for k, v in want.items() if k != "computed_at"}


def test_refresh_of_one_project_leaves_the_others(test_db, projects):
    agg.refresh_project_summary(test_db, projects[1].id)

    stored = test_db.execute(
        select(ProjectSummary.project_id, func.count()).group_by(ProjectSummary.project_id).where(
            ProjectSummary.project_id.in_([p.id for p in projects])
        )
    ).all()
    assert stored == [(projects[1].id, len(agg.PERIODS))]


def test_upsert_updates_rows_in_place(test_db, projects):
    agg.refresh_project_summary(test_db, projects[1].id)
    before = {
        r.period: r.id
        for r in test_db.execute(
            select(ProjectSummary).where(ProjectSummary.project_id == projects[1].id)
        ).scalars()
    }
    seed_task = Task(id=_id(), project_id=projects[1].id, data={}, inner_id=99)
    test_db.add(seed_task)
    test_db.commit()

    agg.refresh_project_summary(test_db, projects[1].id)

    after = test_db.execute(
        select(ProjectSummary).where(ProjectSummary.project_id == projects[1].id)
    ).scalars().all()
    test_db.expire_all()
    assert {r.period: r.id for r in after} == before
    assert {r.total_tasks for r in after} == {3}
