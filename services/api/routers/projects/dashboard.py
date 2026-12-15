"""Personal student-dashboard reads (issue #35).

Generic, user-scoped reads over platform tables that the extended dashboard
widgets render:
- score-history: the current user's exam attempt scores over time (across their
  own student exam projects), feeding the ScoreOverTime chart.
- retention: flashcard "true retention" over time from the append-only
  ``flashcard_reviews`` log, feeding the RetentionChart.
- activity: flashcard reviews per day and submitted exams per day over the
  last year, feeding the two activity heatmaps.

Mounted at ``/api/student`` in ``main.py``. No proprietary logic — the extended
widgets own presentation; this only shapes the data.
"""

from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import require_user
from database import get_async_db
from models import EvaluationRun, TaskEvaluation
from project_models import Annotation, FlashcardReview, Project, Task
from routers.projects.helpers import (
    attempt_grade_points_from_metrics,
    attempt_score_from_metrics,
    student_grade_rows,
)

router = APIRouter(prefix="/api/student", tags=["student-dashboard"])


@router.get("/score-history")
async def score_history(
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    limit: int = Query(200, ge=1, le=1000),
    scope: Literal["student", "all"] = Query(
        "student",
        description=(
            "student: own student exams only (vertretbar dashboard). "
            "all: every graded attempt of the caller, research projects included "
            "(benger dashboard)."
        ),
    ),
):
    """The current user's exam attempt scores over time.

    One point per graded attempt (a not cancelled annotation) on the user's
    own student exam projects
    (``origin='student'``, ``kind='exam'``): the unified 0..1 ``value`` of the
    evaluation attached to the user's annotation, extracted from the
    nested-canonical ``metrics`` shape via
    :func:`routers.projects.helpers.attempt_score_from_metrics` (no metric
    writer produces a top-level ``value``), with the project title and
    timestamp. Ascending by time so the chart plots a progress curve.

    Only grade-bearing rows are points
    (:func:`routers.projects.helpers.student_grade_rows`: an LLM judge or a
    Korrektur; lexical and semantic rows only where the project has no
    grade-bearing method). Scoped to the gradings a student actually sees, the current grading of
    each cell (:func:`routers.projects.helpers.student_visible_rows`): the
    immediate KI grading (``model_id='immediate'``), an explicit re-grade
    that replaced it, a batch row that filled a gap, and the human Korrektur
    (``model_id='human'``). A batch row counts only where its run marked it
    as the gap it filled (``grading_origin`` ``gap_fill``, decided once with
    the official config the tier selection keeps for the student), so a batch
    or research run that grades every tier variant or a research config adds
    no point for the same attempt; a teacher's run before core 2.101 (no
    ``grading_origin``) stays out as before, except its re-grade rows and
    the rows a teacher released, which migration 187 gave their origin.
    Each point carries ``source`` (``'ki'`` | ``'human'``) so the chart can
    plot the two lanes as separate labeled series, and ``grade_points`` (Notenpunkte 0..18,
    lifted from ``details.grade_points`` or the ``<metric>_grade_points``
    sibling; ``null`` when the writer produced none) so rubric exams with
    their own Notenschlüssel chart correctly instead of through the
    Falllösung table.
    """
    uid = str(current_user.id)
    stmt = (
        select(
            Project.id.label("project_id"),
            Project.title.label("title"),
            Project.kind.label("kind"),
            Project.evaluation_config.label("evaluation_config"),
            TaskEvaluation.id.label("id"),
            TaskEvaluation.task_id,
            TaskEvaluation.annotation_id,
            TaskEvaluation.generation_id,
            TaskEvaluation.field_name,
            TaskEvaluation.evaluation_config_id,
            TaskEvaluation.grading_origin,
            TaskEvaluation.created_at,
            TaskEvaluation.metrics.label("metrics"),
            Annotation.created_at.label("attempted_at"),
            EvaluationRun.model_id.label("run_model_id"),
        )
        .select_from(TaskEvaluation)
        .join(Annotation, Annotation.id == TaskEvaluation.annotation_id)
        .join(Task, Task.id == TaskEvaluation.task_id)
        .join(Project, Project.id == Task.project_id)
        .where(Project.deleted_at.is_(None))
        .join(EvaluationRun, EvaluationRun.id == TaskEvaluation.evaluation_id)
        .where(Annotation.completed_by == uid, Annotation.was_cancelled.is_(False))
        .order_by(Annotation.created_at.asc(), TaskEvaluation.created_at.asc())
    )
    if scope == "student":
        stmt = stmt.where(Project.origin == "student", Project.kind == "exam")
    rows = (await db.execute(stmt)).all()
    configs = {str(r.project_id): r.evaluation_config for r in rows}
    visible = student_grade_rows(rows, configs)
    out = []
    for r in visible:
        score = attempt_score_from_metrics(r.metrics)
        if score is None:
            continue
        out.append(
            {
                "project_id": r.project_id,
                "title": r.title,
                "kind": r.kind,
                "score": score,
                "grade_points": attempt_grade_points_from_metrics(r.metrics),
                "attempted_at": r.attempted_at.isoformat() if r.attempted_at else None,
                "source": "human" if r.run_model_id == "human" else "ki",
            }
        )
        if len(out) >= limit:
            break
    return out


@router.get("/retention")
async def retention(
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    days: int = Query(30, ge=1, le=365),
):
    """Flashcard "true retention" + review volume per day, last ``days`` days.

    True retention (Anki sense) = share of *review-state* card reviews rated
    Good/Easy (a lapse — Again — counts as a miss). Computed from the
    append-only ``flashcard_reviews`` log so it reflects history, not the
    mutable current SRS snapshot. Only reviews whose rating is a real grade are
    counted; ``project_id`` is left out so it spans all the user's decks.
    """
    uid = str(current_user.id)
    day = func.date_trunc("day", FlashcardReview.reviewed_at)
    # "again" = a miss; good/easy = a hit; "hard" is a borderline pass we count
    # as a hit (it still recalled the card), matching Anki's true-retention.
    # CASE (not a bool->float cast, which Postgres rejects).
    is_hit = func.sum(case((FlashcardReview.rating != "again", 1.0), else_=0.0))
    stmt = (
        select(
            day.label("day"),
            func.count(FlashcardReview.id).label("reviews"),
            is_hit.label("hits"),
        )
        .where(FlashcardReview.user_id == uid)
        .group_by(day)
        .order_by(day.asc())
    )
    rows = (await db.execute(stmt)).all()
    out = []
    for r in rows:
        reviews = r.reviews or 0
        hits = r.hits or 0
        out.append(
            {
                "day": r.day.isoformat() if r.day else None,
                "reviews": reviews,
                "retention": (hits / reviews) if reviews else None,
            }
        )
    return out


@router.get("/activity")
async def activity(
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    days: int = Query(371, ge=1, le=731),
    tz: str = Query(
        "UTC",
        max_length=64,
        description="IANA time zone the calendar days are cut in (the viewer's).",
    ),
):
    """The current user's learning activity per calendar day, last ``days`` days.

    - ``flashcards``: one row per day with at least one review in the
      append-only ``flashcard_reviews`` log, ``{day, reviews}``.
    - ``exams``: one row per (day, exam project) the user submitted an
      annotation to (non-cancelled, ``kind='exam'``, not soft-deleted),
      ``{day, project_id}``. The project id lets the client count an exam once
      per week even when its tasks were submitted on different days.

    Days are cut in ``tz`` so a late-evening session lands on the viewer's
    day, not the UTC one. Both lists ascend by day.
    """
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=422, detail="Unknown time zone")
    uid = str(current_user.id)
    since = datetime.now(timezone.utc) - timedelta(days=days)

    review_day = func.date(func.timezone(tz, FlashcardReview.reviewed_at))
    review_rows = (
        await db.execute(
            select(review_day.label("day"), func.count(FlashcardReview.id).label("reviews"))
            .where(FlashcardReview.user_id == uid, FlashcardReview.reviewed_at >= since)
            .group_by(review_day)
            .order_by(review_day.asc())
        )
    ).all()

    exam_day = func.date(func.timezone(tz, Annotation.created_at))
    exam_rows = (
        await db.execute(
            select(exam_day.label("day"), Project.id.label("project_id"))
            .select_from(Annotation)
            .join(Task, Task.id == Annotation.task_id)
            .join(Project, Project.id == Task.project_id)
            .where(
                Annotation.completed_by == uid,
                Annotation.was_cancelled.is_(False),
                Annotation.created_at >= since,
                Project.kind == "exam",
                Project.deleted_at.is_(None),
            )
            .group_by(exam_day, Project.id)
            .order_by(exam_day.asc(), Project.id.asc())
        )
    ).all()

    return {
        "flashcards": [{"day": r.day.isoformat(), "reviews": r.reviews} for r in review_rows],
        "exams": [{"day": r.day.isoformat(), "project_id": r.project_id} for r in exam_rows],
    }
