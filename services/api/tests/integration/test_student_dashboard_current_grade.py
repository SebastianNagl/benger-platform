"""The student dashboards show the student's current grade (core 2.101).

GET /api/dashboard/stats (``released_results``) and GET
/api/student/score-history read the student's grade through the shared
current-grade rule (``current_scores``): in an immediate project a forced
plain batch run over a graded answer changes nothing the student sees, a
batch row its run marked as the gap it filled (``grading_origin``
``gap_fill``: an answer without a grading on submit, whose student the batch
notice tells) is shown, and an explicit re-grade replaces
the grade shown. A re-grade draft waiting for a teacher in a review project
leaves the released grade in place. The expectations follow the release
rules of the change: only the released or never-held current grading of a
cell is the student's.
"""

import uuid
from datetime import timedelta

import pytest

from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
from tests.integration.test_dashboard_personal_view import (
    NOW,
    _answer,
    _school,
    _stats,
    _tasks,
)
from tests.integration.test_group_visibility import _as_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

METRIC = "llm_judge_custom"
CONFIG = {
    "id": "judge",
    "metric": METRIC,
    "prediction_fields": ["human:loesung"],
    "reference_fields": ["task.musterloesung"],
    "metric_parameters": {"auto_release": True},
}
BATCH_RELEASE = {"status": "released", "released_by": "judge", "reason": "batch"}
REGRADE_RELEASE = {"status": "released", "released_by": "judge", "reason": "regrade"}
REGRADE_DRAFT = {"status": "draft", "reason": "regrade"}


async def _grade(db, annotation, *, model_id, origin, value, minutes, review=None, config="judge"):
    run = EvaluationRun(
        id=str(uuid.uuid4()),
        project_id=annotation.project_id,
        model_id=model_id,
        evaluation_type_ids=[],
        metrics={},
        created_by=annotation.completed_by,
    )
    db.add(run)
    await db.flush()
    judge = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id, judge_model_id="judge")
    db.add(judge)
    await db.flush()
    details = {"review": review} if review else {}
    db.add(
        TaskEvaluation(
            id=str(uuid.uuid4()),
            evaluation_id=run.id,
            judge_run_id=judge.id,
            task_id=annotation.task_id,
            annotation_id=annotation.id,
            field_name="loesung",
            evaluation_config_id=config,
            answer_type="long_text",
            ground_truth="...",
            prediction="...",
            metrics={METRIC: {"value": value, "details": details}},
            passed=True,
            grading_origin=origin,
            created_at=NOW + timedelta(minutes=minutes),
        )
    )
    await db.commit()


async def _history(client, user):
    with _as_user(user):
        r = await client.get("/api/student/score-history", params={"scope": "all"})
    assert r.status_code == 200, r.text
    return sorted(point["score"] for point in r.json())


async def _course(db, mode="immediate"):
    w = await _school(db)
    course = w["course"]
    course.grading_release_mode = mode
    course.evaluation_config = {"evaluation_configs": [CONFIG]}
    await db.commit()
    t1, t2 = await _tasks(db, course)
    return w, t1, t2


async def test_a_forced_batch_run_over_a_graded_answer_changes_nothing(
    async_test_client, async_test_db
):
    db = async_test_db
    w, t1, _t2 = await _course(db)
    student = w["student"]
    answer = await _answer(db, t1, student)
    await _grade(db, answer, model_id="immediate", origin="submit", value=0.6, minutes=0)
    assert await _history(async_test_client, student) == [0.6]
    assert (await _stats(async_test_client, student))["released_results"] == 1

    # Newer plain batch rows over the graded answer: one as the run leaves
    # it (its write-time release taken back), one still carrying it.
    await _grade(db, answer, model_id="gpt-4o", origin="batch", value=0.9, minutes=5)
    await _grade(db, answer, model_id="gpt-4o", origin="batch", value=0.95, minutes=6,
                 review=BATCH_RELEASE)

    assert await _history(async_test_client, student) == [0.6]
    assert (await _stats(async_test_client, student))["released_results"] == 1


async def test_a_gap_filling_batch_grade_is_shown(async_test_client, async_test_db):
    db = async_test_db
    w, t1, t2 = await _course(db)
    student = w["student"]
    ungraded = await _answer(db, t1, student)
    await _answer(db, t2, student)
    assert await _history(async_test_client, student) == []

    # An unmarked batch row is never the student's grade, even with a release.
    await _grade(db, ungraded, model_id="gpt-4o", origin="batch", value=0.3, minutes=1,
                 review=BATCH_RELEASE)
    assert await _history(async_test_client, student) == []

    await _grade(db, ungraded, model_id="gpt-4o", origin="gap_fill", value=0.8, minutes=5,
                 review=BATCH_RELEASE)

    assert await _history(async_test_client, student) == [0.8]
    assert (await _stats(async_test_client, student))["released_results"] == 1

    # A later batch or research run never replaces the gap-filled grade.
    await _grade(db, ungraded, model_id="gpt-5", origin="batch", value=0.5, minutes=10)
    assert await _history(async_test_client, student) == [0.8]


async def test_an_explicit_regrade_replaces_the_grade_shown(async_test_client, async_test_db):
    db = async_test_db
    w, t1, _t2 = await _course(db)
    student = w["student"]
    answer = await _answer(db, t1, student)
    await _grade(db, answer, model_id="immediate", origin="submit", value=0.6, minutes=0)

    await _grade(db, answer, model_id="gpt-4o", origin="regrade", value=0.4, minutes=5,
                 review=REGRADE_RELEASE)

    assert await _history(async_test_client, student) == [0.4]
    assert (await _stats(async_test_client, student))["released_results"] == 1


async def test_a_waiting_regrade_draft_leaves_the_released_grade(
    async_test_client, async_test_db
):
    db = async_test_db
    w, t1, _t2 = await _course(db, mode="review")
    student = w["student"]
    answer = await _answer(db, t1, student)
    await _grade(db, answer, model_id="immediate", origin="submit", value=0.6, minutes=0,
                 review={"status": "released", "released_by": "teacher"})

    await _grade(db, answer, model_id="gpt-4o", origin="regrade", value=0.4, minutes=5,
                 review=REGRADE_DRAFT)

    assert await _history(async_test_client, student) == [0.6]
    assert (await _stats(async_test_client, student))["released_results"] == 1


TIER_ANSWER = {
    "groups": {"tier": {"config_ids": ["free", "paid"]}},
    "official": {"tier": "free"},
    "research_only": ["research"],
}


async def test_a_stored_gap_fill_survives_a_tier_change(
    async_test_client, async_test_db, monkeypatch
):
    """Two tier configs of one method group and a research config (the
    extension's method selection). A plain batch run graded every config
    while the student was on the free tier; its finalize marked the free row
    of the ungraded answer ``gap_fill``. The student then moves to the paid
    tier: the free row stays the grade shown, the paid and research rows stay
    hidden, and the graded attempt gets no second point."""
    import extensions

    paid = {**TIER_ANSWER, "official": {"tier": "paid"}}
    monkeypatch.setattr(extensions, "evaluation_method_selection", lambda *a, **k: paid)
    db = async_test_db
    w, t1, t2 = await _course(db)
    w["course"].evaluation_config = {
        "evaluation_configs": [{**CONFIG, "id": cid} for cid in ("free", "paid", "research")]
    }
    await db.commit()
    student = w["student"]
    graded = await _answer(db, t1, student)
    ungraded = await _answer(db, t2, student)
    await _grade(db, graded, model_id="immediate", origin="submit", value=0.6, minutes=0,
                 config="free")
    for config, value in (("free", 0.7), ("paid", 0.9), ("research", 0.95)):
        await _grade(db, graded, model_id="gpt-4o", origin="batch", value=value, minutes=5,
                     config=config)
        await _grade(db, ungraded, model_id="gpt-4o",
                     origin="gap_fill" if config == "free" else "batch", value=value - 0.5,
                     minutes=5, review=BATCH_RELEASE if config == "free" else None,
                     config=config)

    assert await _history(async_test_client, student) == [pytest.approx(0.2), 0.6]
    assert (await _stats(async_test_client, student))["released_results"] == 2
