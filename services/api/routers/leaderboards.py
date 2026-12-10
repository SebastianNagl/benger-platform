"""
Leaderboard API endpoints for LLM model performance tracking.

Provides LLM model leaderboards based on evaluation metrics.
Supports filtering by project and time period.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import psycopg2.errors
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from aggregate_summaries import _TUM_SCOPE_ORG_IDS
from auth_module.dependencies import get_current_user
from database import get_async_db
from feature_flags.deps import require_leaderboards
from models import EvaluationRun, LLMModel, User
from project_models import Annotation, Project, ProjectOrganization
from services.project_access import (
    check_project_accessible,
    get_accessible_project_ids_async,
)

# Temporary trust gate for the LLM leaderboard: only projects assigned to
# one of these orgs contribute to ranking. Other orgs (TITAN, LTV,
# Benchathon, …) have evaluation data the team doesn't yet treat as a
# meaningful comparative signal. Remove this constant (and the call sites
# below) when the gate lifts. The frontend has no opt-out — the scope
# applies to every user, superadmin included.
#
# Overridable via LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS (comma-separated org
# ids; set EMPTY to lift the gate). Deployments without the env keep the
# hardcoded TUM default. The setting is shared with the worker's `tum`
# snapshot (services/shared/aggregate_summaries.py), which reads the same
# env. The test stack sets it empty - seeded orgs get random ids, so a
# hardcoded prod id would 400 every leaderboard e2e.
_LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS = _TUM_SCOPE_ORG_IDS

# Default minimums for "meaningful sample" on the leaderboard. Frontend
# toggle defaults ON and sends these values; opting out sends 0. Same
# values used as API defaults so a raw curl gets the same view as the UI.
_LLM_LEADERBOARD_DEFAULT_MIN_GENERATIONS = 50
_LLM_LEADERBOARD_DEFAULT_MIN_SAMPLES = 50

# Statistical imports for confidence intervals
try:
    import numpy as np
    from scipy import stats

    STATS_AVAILABLE = True
except ImportError:
    STATS_AVAILABLE = False

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/leaderboards", tags=["leaderboards"])

# The rankings sit behind the platform flag ``leaderboards`` (core 2.111):
# 404 ``feature_disabled`` for a caller it is off for, anonymous callers
# included. One model's scores by project (``/llm-models/{id}/projects``)
# is not a ranking and stays open: the model list on /models shows it too.
_LEADERBOARDS_GATE = [Depends(require_leaderboards)]


def _intersect_with_allowlisted_org_projects(
    db: Session, project_ids: Optional[List[str]]
) -> Optional[List[str]]:
    """Restrict project_ids to those assigned to an allowlisted org.

    Used by the LLM leaderboard endpoint as a temporary trust gate so
    only TUM-owned projects contribute to rankings. When
    `_LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS` is empty this is a no-op
    (lifts the gate). When the caller didn't pass any project_ids, this
    populates the filter with every allowlisted-org project; when they
    did, we intersect and 400 if nothing remains.
    """
    if not _LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS:
        return project_ids
    allowed_q = db.query(ProjectOrganization.project_id).filter(
        ProjectOrganization.organization_id.in_(_LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS)
    )
    allowed_set = {row[0] for row in allowed_q.all()}
    return _intersect_allowlisted_result(allowed_set, project_ids)


def _build_allowlisted_org_project_ids_select():
    """Shared select for the allowlisted-org project ids (both twins)."""
    return select(ProjectOrganization.project_id).where(
        ProjectOrganization.organization_id.in_(_LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS)
    )


def _intersect_allowlisted_result(allowed_set, project_ids):
    """Pure-Python tail shared by sync/async intersect twins."""
    if project_ids is None or not project_ids:
        return sorted(allowed_set)
    intersect = [pid for pid in project_ids if pid in allowed_set]
    if not intersect:
        raise HTTPException(
            status_code=400,
            detail="selected project(s) are not in the LLM leaderboard trust scope",
        )
    return intersect


async def _intersect_with_allowlisted_org_projects_async(
    db: AsyncSession, project_ids: Optional[List[str]]
) -> Optional[List[str]]:
    """Async twin of `_intersect_with_allowlisted_org_projects`."""
    if not _LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS:
        return project_ids
    rows = (await db.execute(_build_allowlisted_org_project_ids_select())).all()
    allowed_set = {row[0] for row in rows}
    return _intersect_allowlisted_result(allowed_set, project_ids)


def _filter_accessible_project_ids(
    db: Session,
    user,
    project_ids: Optional[List[str]],
    *,
    strict: bool = False,
) -> Optional[List[str]]:
    """Filter project_ids to only include those the user can access.

    When `strict=True` and the caller supplied a non-empty list but every
    id was stripped (unknown, deleted, or not accessible), raise HTTP 400
    instead of silently re-defaulting to the no-filter scope. The default
    is `False` so existing callers keep their lenient behaviour; the
    leaderboard list endpoint opts in to prevent silently-broadened
    filters surfacing the full leaderboard when the user meant to scope.
    """
    if not project_ids:
        return project_ids
    if user is not None and user.is_superadmin:
        return project_ids
    if user is None:
        # Anonymous caller: only public, live projects (same scope as the
        # no-`project_ids` default in _apply_default_visibility_filter).
        rows = (
            db.query(Project.id)
            .filter(
                Project.id.in_(project_ids),
                Project.is_public.is_(True),
                Project.deleted_at.is_(None),
            )
            .all()
        )
        public_ids = {row[0] for row in rows}
        kept = [pid for pid in project_ids if pid in public_ids]
    else:
        kept = [pid for pid in project_ids if check_project_accessible(db, user, pid)]
    if strict and not kept:
        raise HTTPException(
            status_code=400,
            detail="project_ids include no accessible project for this user",
        )
    return kept


async def _filter_accessible_project_ids_async(
    db: AsyncSession,
    user,
    project_ids: Optional[List[str]],
    *,
    strict: bool = False,
) -> Optional[List[str]]:
    """Async twin of `_filter_accessible_project_ids`.

    `check_project_accessible` (services/project_access.py) is sync. Bridge the
    whole per-project filter loop through a single `db.run_sync(...)` so it
    executes on a sync Session bound to THIS async session's connection — one
    round-trip into the sync world rather than N awaits, and it stays inside
    the caller's transaction.
    """
    if not project_ids:
        return project_ids
    if user is not None and user.is_superadmin:
        return project_ids

    def _keep(sync_db) -> List[str]:
        if user is None:
            # Anonymous caller: only public, live projects — the same scope the
            # no-`project_ids` default uses (see _apply_default_visibility_filter).
            rows = (
                sync_db.query(Project.id)
                .filter(
                    Project.id.in_(project_ids),
                    Project.is_public.is_(True),
                    Project.deleted_at.is_(None),
                )
                .all()
            )
            public_ids = {row[0] for row in rows}
            return [pid for pid in project_ids if pid in public_ids]
        return [
            pid
            for pid in project_ids
            if check_project_accessible(sync_db, user, pid)
        ]

    kept = await db.run_sync(_keep)
    if strict and not kept:
        raise HTTPException(
            status_code=400,
            detail="project_ids include no accessible project for this user",
        )
    return kept


def _apply_default_visibility_filter(query, project_ids):
    """Issue #30 PR 5: when a leaderboard endpoint is called without an
    explicit `project_ids` list, default to PUBLIC projects only.

    Background: the unfiltered default was implicitly "every completed
    EvaluationRun the database has," regardless of project visibility. That
    silently mixed scores from private evaluation projects (e.g. ZJS Fälle —
    34k+ BLEU-only task_evaluations) into the global per-model averages,
    skewing rankings.

    Caller contract: query must already join (or be ready to join)
    `EvaluationRun.project_id == Project.id`. We add the join only when
    `project_ids` is empty so callers that supplied an explicit list don't
    pay an extra join.
    """
    if project_ids:
        return query.filter(EvaluationRun.project_id.in_(project_ids))
    return query.join(
        Project, EvaluationRun.project_id == Project.id,
    ).filter(Project.is_public.is_(True), Project.deleted_at.is_(None))


def detect_provider_from_model_id(model_id: str) -> str:
    """
    Detect LLM provider from model_id string patterns.

    Used as fallback when model is not in the LLMModel database table.
    """
    model_lower = model_id.lower()

    if model_lower.startswith("gpt-") or model_lower.startswith("o1-"):
        return "OpenAI"
    elif model_lower.startswith("claude-"):
        return "Anthropic"
    elif model_lower.startswith("gemini-"):
        return "Google"
    elif "llama" in model_lower:
        return "Meta"
    elif "mistral" in model_lower or "mixtral" in model_lower:
        return "Mistral"
    elif "qwen" in model_lower:
        return "Alibaba"
    elif "deepseek" in model_lower:
        return "DeepSeek"
    elif "command" in model_lower:
        return "Cohere"
    elif model_lower == "unknown":
        return "Unknown"

    return "Other"


def calculate_confidence_interval(
    values: List[float], confidence: float = 0.95
) -> Tuple[Optional[float], Optional[float], int]:
    """Confidence interval of the mean (t-distribution). Thin wrapper over bg_statistics."""
    from bg_statistics import confidence_interval as _ci

    return _ci(values, confidence=confidence)


def calculate_significance(values_a: List[float], values_b: List[float]) -> Dict[str, Any]:
    """
    Calculate statistical significance between two sets of values.

    Uses independent t-test (Welch's t-test for unequal variances).

    Args:
        values_a: Values from model A
        values_b: Values from model B

    Returns:
        Dict with significance info:
        - significant: bool indicating if difference is significant at p<0.05
        - p_value: The p-value (None if insufficient data)
        - stars: Significance stars (* p<0.05, ** p<0.01, *** p<0.001)
        - effect_size: Cohen's d effect size
    """
    if not STATS_AVAILABLE:
        return {"significant": None, "p_value": None, "stars": "", "effect_size": None}

    if len(values_a) < 2 or len(values_b) < 2:
        return {"significant": None, "p_value": None, "stars": "", "effect_size": None}

    # Welch's t-test (doesn't assume equal variances)
    t_stat, p_value = stats.ttest_ind(values_a, values_b, equal_var=False)

    # Determine significance stars
    if p_value < 0.001:
        stars = "***"
    elif p_value < 0.01:
        stars = "**"
    elif p_value < 0.05:
        stars = "*"
    else:
        stars = ""

    # Calculate Cohen's d effect size
    pooled_std = np.sqrt(
        (
            (len(values_a) - 1) * np.var(values_a, ddof=1)
            + (len(values_b) - 1) * np.var(values_b, ddof=1)
        )
        / (len(values_a) + len(values_b) - 2)
    )
    effect_size = None
    if pooled_std > 0:
        effect_size = round((np.mean(values_a) - np.mean(values_b)) / pooled_std, 4)

    return {
        "significant": bool(p_value < 0.05),
        "p_value": float(round(p_value, 4)),
        "stars": stars,
        "effect_size": float(effect_size) if effect_size is not None else None,
    }


# LLM Leaderboard Response Models
class MetricWithCI(BaseModel):
    """Metric value with confidence interval"""

    value: float
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    sample_count: int = 1


class LLMLeaderboardEntry(BaseModel):
    rank: int
    model_id: str
    model_name: str
    provider: str
    evaluation_count: int
    samples_evaluated: int
    # Distinct generations the model produced (regardless of how many
    # metrics were run against each). Mirrors `annotation_count` on the
    # human/co-creation leaderboards so the LLM table can show a "Generations"
    # column with the same semantics.
    generation_count: int = 0
    metrics: Dict[str, Optional[float]]
    average_score: Optional[float]  # None for models without evaluations
    # Confidence interval for average score (95% CI)
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    last_evaluated: Optional[str]


class LLMLeaderboardResponse(BaseModel):
    leaderboard: List[LLMLeaderboardEntry]
    total_models: int
    available_metrics: List[str]
    available_evaluation_types: List[str] = []  # List of evaluation types in the data
    filters: Dict[str, Any]
    # Indicate if CI calculations are available
    confidence_intervals_available: bool = STATS_AVAILABLE
    # Staleness hint — when the precomputed snapshot we read was built.
    # None for live-aggregation responses (no precomputed snapshot used).
    computed_at: Optional[str] = None


class LLMModelProjectMetric(BaseModel):
    """One (project, metric) cell of the model detail view."""

    mean: float
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    n: int


class LLMModelProjectScores(BaseModel):
    """One project row of the model detail view."""

    project_id: str
    project_name: str
    project_kind: Optional[str] = None
    is_public: bool = False
    evaluation_count: int = 0
    generation_count: int = 0
    samples_evaluated: int = 0
    last_evaluated: Optional[str] = None
    metrics: Dict[str, LLMModelProjectMetric]


class LLMModelProjectScoresResponse(BaseModel):
    model_info: Dict[str, Any]
    projects: List[LLMModelProjectScores]
    available_metrics: List[str]
    filters: Dict[str, Any]
    # Always live-aggregated; the time the response was built.
    computed_at: Optional[str] = None


@router.get("/statistics", dependencies=_LEADERBOARDS_GATE)
async def get_leaderboard_statistics(
    project_ids: Optional[List[str]] = Query(None),
    period: str = Query("overall", regex="^(overall|monthly|weekly)$"),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get aggregate statistics for the leaderboard.

    **Returns**:
    - total_annotations: Total number of annotations in scope
    - total_annotators: Number of unique annotators (with at least 1 annotation)
    - total_users: Total number of active users in the system
    - average_annotations: Average annotations per annotator
    """
    # Filter project_ids to only include accessible ones
    project_ids = await _filter_accessible_project_ids_async(
        db, current_user, project_ids
    )

    # Build query for annotation counts
    stmt = select(
        func.count(Annotation.id).label('total'),
        func.count(func.distinct(Annotation.completed_by)).label('unique_users'),
    ).where(
        Annotation.was_cancelled == False,  # noqa: E712
        func.jsonb_array_length(Annotation.result) > 0,
    )

    # Apply filters
    if project_ids:
        stmt = stmt.where(Annotation.project_id.in_(project_ids))
    else:
        # Default (no explicit project list): exclude student-generated
        # projects (issue #35). Every student exam attempt is an Annotation;
        # without this join their high-volume attempts would inflate the
        # public annotation/annotator counts. Joins Project only on the
        # default path so callers passing project_ids pay no extra join.
        stmt = stmt.join(Project, Project.id == Annotation.project_id).where(
            (Project.origin.is_(None)) | (Project.origin != "student")
        )

    now = datetime.utcnow()
    if period == "monthly":
        stmt = stmt.where(Annotation.created_at >= now - timedelta(days=30))
    elif period == "weekly":
        stmt = stmt.where(Annotation.created_at >= now - timedelta(days=7))

    result = (await db.execute(stmt)).first()
    total_annotations = result.total or 0
    total_annotators = result.unique_users or 0

    # Get total active users count (regardless of annotations)
    total_users = (
        await db.execute(
            select(func.count(User.id)).where(
                User.is_active == True,  # noqa: E712
                User.is_service_account.is_(False),
            )
        )
    ).scalar() or 0

    # Calculate average
    average = total_annotations / total_annotators if total_annotators > 0 else 0

    return {
        "total_annotations": total_annotations,
        "total_annotators": total_annotators,
        "total_users": total_users,
        "average_annotations_per_user": round(average, 2),
        "filters": {"project_ids": project_ids or [], "period": period},
    }


# ============================================================================
# LLM MODEL LEADERBOARD ENDPOINTS — read from precomputed `llm_leaderboard_scores`
# table (refreshed every hour by the Celery task `recompute_aggregates`).
# Live SQL fallback handles non-precomputed filter combinations. See
# services/shared/aggregate_summaries.py for the aggregation logic.
# ============================================================================


_PG_QUERY_CANCELED = "57014"


def _is_statement_timeout(exc: DBAPIError) -> bool:
    """True when the database cancelled the statement (statement_timeout).

    psycopg2 (the live aggregation's sync session) exposes the SQLSTATE as
    `pgcode`, asyncpg as `sqlstate`; the psycopg2 class is checked too so a
    bare `QueryCanceled` without a server-set code still counts.
    """
    orig = exc.orig
    if isinstance(orig, psycopg2.errors.QueryCanceled):
        return True
    code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    return code == _PG_QUERY_CANCELED


def _project_scope_key_for_request(
    project_ids: Optional[List[str]], current_user
) -> Optional[str]:
    """Map a request to a precomputed scope key of `llm_leaderboard_scores`.

    Returns:
      - 'all' for any authenticated user with no filter — logged-in users see
        aggregate leaderboard scores across every project (the leaderboard is
        aggregate-only, never row-level data, so private-project rankings are
        the legitimate signal we want them to act on)
      - 'public' for anonymous visitors with no filter — the public web
        leaderboard stays scoped to is_public=True projects so private
        project rankings don't leak to the open internet
      - None for an explicit project filter (one project or several): it is
        served by merging the per-project statistics
        (`read_llm_leaderboard_project_rows_async`)
    """
    if project_ids:
        return None
    if current_user is not None:
        return "all"
    return "public"


def _build_evaluation_types_in_scope_select(
    project_ids: Optional[List[str]], scope_key: Optional[str]
):
    """Shared select for `_evaluation_types_in_scope` and its async twin."""
    stmt = select(EvaluationRun.evaluation_type_ids).where(
        EvaluationRun.status == "completed"
    )
    if project_ids:
        stmt = stmt.where(EvaluationRun.project_id.in_(project_ids))
    elif scope_key == "public":
        stmt = stmt.join(Project, EvaluationRun.project_id == Project.id).where(
            Project.is_public.is_(True)
        )
    return stmt


def _flatten_evaluation_type_ids(rows) -> List[str]:
    """Pure-Python flatten of the (type_ids,) rows into a sorted unique list."""
    seen: set = set()
    for (type_ids,) in rows:
        if isinstance(type_ids, list):
            for t in type_ids:
                if t:
                    seen.add(t)
    return sorted(seen)


def _evaluation_types_in_scope(
    db: Session, project_ids: Optional[List[str]], scope_key: Optional[str]
) -> List[str]:
    """Distinct evaluation_type_ids surfaced for the UI filter chip list.

    Cheap: scans EvaluationRun (a few hundred rows in prod), not task_evaluations.
    """
    rows = db.execute(
        _build_evaluation_types_in_scope_select(project_ids, scope_key)
    ).all()
    return _flatten_evaluation_type_ids(rows)


async def _evaluation_types_in_scope_async(
    db: AsyncSession, project_ids: Optional[List[str]], scope_key: Optional[str]
) -> List[str]:
    """Async twin of `_evaluation_types_in_scope`."""
    rows = (
        await db.execute(
            _build_evaluation_types_in_scope_select(project_ids, scope_key)
        )
    ).all()
    return _flatten_evaluation_type_ids(rows)


@router.get(
    "/llm-models",
    response_model=LLMLeaderboardResponse,
    dependencies=_LEADERBOARDS_GATE,
)
async def get_llm_leaderboard(
    project_ids: Optional[List[str]] = Query(
        None, description="Filter by specific projects (empty = all projects)"
    ),
    period: str = Query(
        "overall", regex="^(overall|monthly|weekly)$", description="Time period filter"
    ),
    metric: str = Query(
        "average", description="Metric to rank by (e.g. accuracy, f1, bleu, llm_judge_falloesung_grade_points)"
    ),
    evaluation_types: Optional[List[str]] = Query(
        None, description="Filter rows to TaskEvaluations whose metrics include at least one of these keys"
    ),
    include_all_models: bool = Query(False, description="Include models with no evaluations"),
    aggregation: str = Query(
        "average", regex="^(average|sum)$", description="Aggregation mode: average or sum"
    ),
    search: Optional[str] = Query(
        None, max_length=80, description="Case-insensitive substring match against model_id and model_name"
    ),
    min_generation_count: int = Query(
        _LLM_LEADERBOARD_DEFAULT_MIN_GENERATIONS, ge=0,
        description="Drop models with fewer than N generations in scope (0 = no filter)",
    ),
    min_samples_evaluated: int = Query(
        _LLM_LEADERBOARD_DEFAULT_MIN_SAMPLES, ge=0,
        description="Drop models with fewer than N evaluated samples in scope (0 = no filter)",
    ),
    limit: int = Query(50, le=200, description="Maximum results to return"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get LLM model leaderboard rankings based on evaluation metrics.

    Returns a ranked list of LLM models with their evaluation metrics,
    ordered by the specified metric.

    Reads from the precomputed `llm_leaderboard_scores` table for the
    default scopes (no project filter: 'tum', 'all' or 'public'), and merges
    the precomputed per-project statistics for an explicit project filter
    (one project or several) and for sum aggregation or a search. Only an
    evaluation type filter, or projects evaluated after the last recompute,
    aggregate task_evaluations live.

    **Ranking Metrics**:
    - average: Average of all available metrics
    - accuracy, f1, precision, recall: Classification metrics
    - bleu, rouge, meteor, chrf: Text generation metrics
    - semantic_similarity, bertscore: Semantic metrics
    - llm_judge_*: LLM-as-Judge metrics

    **Filters**:
    - project_ids: Filter to specific projects (default: all projects)
    - period: Time period (overall, monthly, weekly)
    - metric: Metric to rank by (default: average)
    - limit: Maximum number of results (default: 50, max: 200)

    **Returns**:
    - leaderboard: List of ranked models with metrics
    - total_models: Total number of models evaluated
    - available_metrics: List of metrics with data
    - computed_at: ISO timestamp of the precomputed snapshot
                   (null for live-aggregation responses)
    """
    from aggregate_summaries import (
        live_aggregate_leaderboard_async,
        read_llm_leaderboard_async,
        read_llm_leaderboard_project_rows_async,
    )

    project_ids = await _filter_accessible_project_ids_async(
        db, current_user, project_ids, strict=True,
    )
    # Apply the leaderboard's trust gate AFTER accessibility filtering so
    # the user gets a clear "no accessible project" 400 first if relevant,
    # then the "not in trust scope" 400 if all their accessible projects
    # are excluded.
    caller_supplied_project_ids = bool(project_ids)
    project_ids = await _intersect_with_allowlisted_org_projects_async(db, project_ids)
    if not caller_supplied_project_ids and _LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS:
        # Default request: caller wants "the leaderboard" with no project
        # filter. We expanded project_ids to the full trust allowlist
        # above; the aggregator pre-computes that as scope='tum' so we can
        # serve from llm_leaderboard_scores in <100ms instead of paying the
        # multi-second live-aggregation tax.
        scope_key: Optional[str] = "tum"
    else:
        # With the gate lifted the default request uses the caller's own
        # scope: 'all' for signed-in users, 'public' for anonymous visitors.
        scope_key = _project_scope_key_for_request(project_ids, current_user)
        if scope_key == "public":
            project_ids = [
                row[0]
                for row in (
                    await db.execute(
                        select(Project.id).where(
                            Project.is_public.is_(True),
                            Project.deleted_at.is_(None),
                        )
                    )
                ).all()
            ]
    # A default scope that matches no project (an active gate no project
    # satisfies, or no public project for an anonymous caller) leaves an
    # EMPTY project list, which the live aggregation reads as "no project
    # filter" - every project, which on a large database cannot finish
    # inside the statement timeout. An empty scope has nothing to rank.
    default_scope_is_empty = (
        scope_key in ("tum", "public") and not project_ids
    )

    # Precomputed scores cover the common case (default scope, no
    # per-request evaluation_type filter, average aggregation, no search).
    # Min-sample thresholds are honoured by read_llm_leaderboard at SQL
    # level; the default threshold-on TUM request hits this path. Everything
    # else merges the per-project statistics below.
    use_precomputed = (
        scope_key is not None
        and not evaluation_types
        and aggregation == "average"
        and not search
    )

    computed_at: Optional[datetime] = None
    entries: List[Dict[str, Any]]
    if use_precomputed:
        entries, total_models, available_metrics, computed_at = (
            await read_llm_leaderboard_async(
                db, scope_key, period, metric, limit, offset,
                min_generation_count=min_generation_count,
                min_samples_evaluated=min_samples_evaluated,
            )
        )
        if not entries and offset == 0:
            # Empty first page means the snapshot has nothing for this
            # scope — typically a project evaluated AFTER the aggregator's
            # last twice-daily run (or a fresh deployment where it never
            # ran). Fall through to live aggregation so new projects get a
            # board immediately instead of an empty one until the next
            # cron. A genuinely empty scope live-aggregates to [] anyway —
            # same answer, slightly slower, and only paid on empty scopes.
            use_precomputed = False
            computed_at = None
    if not use_precomputed:
        rows: List[Dict[str, Any]] = []
        if not default_scope_is_empty and not evaluation_types:
            # Merge the per-project statistics of the hourly recompute: a
            # few indexed rows per project instead of a scan of every
            # TaskEvaluation, which runs past the statement timeout for
            # the largest projects. An evaluation type filter narrows the
            # runs (and with them the counters), so it stays live.
            rows, computed_at = await read_llm_leaderboard_project_rows_async(
                db, project_ids, period, aggregation=aggregation,
            )
        if not rows and not default_scope_is_empty:
            # No statistics for this filter yet (projects evaluated after the
            # last recompute, or a fresh deployment), or an evaluation type
            # filter: aggregate live. A genuinely empty filter aggregates to
            # [] anyway.
            computed_at = None
            try:
                rows = await live_aggregate_leaderboard_async(
                    db, project_ids, period, evaluation_types,
                    aggregation=aggregation,
                )
            except DBAPIError as exc:
                if not _is_statement_timeout(exc):
                    raise
                logger.warning(
                    "LLM leaderboard live aggregation hit the statement "
                    "timeout (period=%s, aggregation=%s, projects=%s)",
                    period, aggregation, len(project_ids) if project_ids else "all",
                )
                if not evaluation_types:
                    detail = (
                        "The leaderboard for this filter is too large to "
                        "compute live and has no precomputed snapshot yet; "
                        "retry after the next hourly refresh."
                    )
                else:
                    detail = (
                        "The leaderboard for this filter is too large to "
                        "compute live; narrow the filter (fewer projects, "
                        "a shorter period, or no evaluation type filter)."
                    )
                raise HTTPException(status_code=503, detail=detail) from exc
        by_model: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            entry = by_model.setdefault(
                r["model_id"],
                {
                    "model_id": r["model_id"],
                    "metrics": {},
                    "score": None,
                    "ci_lower": None,
                    "ci_upper": None,
                    "samples_evaluated": r["samples_evaluated"],
                    "evaluation_count": r["evaluation_count"],
                    "generation_count": r["generation_count"],
                    "last_evaluated_at": r["last_evaluated_at"],
                },
            )
            entry["metrics"][r["metric"]] = r["score"]
            if r["metric"] == metric:
                entry["score"] = r["score"]
                entry["ci_lower"] = r["ci_lower"]
                entry["ci_upper"] = r["ci_upper"]

        sorted_entries = sorted(
            by_model.values(),
            key=lambda e: (e["score"] is None, -(e["score"] or 0), e["model_id"]),
        )
        # BYOM: a model appears on the shared leaderboard iff it is official
        # OR currently public. Official = shipped catalog; public custom
        # (is_public=True) rows are meant to be seen. Private/org-shared
        # custom rows stay hidden so a benchmarked-but-private model can't
        # leak its name + aggregate scores to every reader of the scope.
        # Visibility alone governs display: privatizing or soft-deleting a
        # public custom model (which sets is_public=False) drops it here with
        # no retroactive score deletion. This also drops hard-deleted custom
        # ids, which have no llm_models row.
        agg_model_ids = [e["model_id"] for e in sorted_entries]
        if agg_model_ids:
            visible_ids = {
                r[0]
                for r in (
                    await db.execute(
                        select(LLMModel.id).where(
                            LLMModel.id.in_(agg_model_ids),
                            or_(
                                LLMModel.is_official.is_(True),
                                LLMModel.is_public.is_(True),
                            ),
                        )
                    )
                ).all()
            }
            sorted_entries = [e for e in sorted_entries if e["model_id"] in visible_ids]
        available_metrics = sorted({r["metric"] for r in rows})
        # Minimum-sample threshold: drop models whose aggregate counters
        # are too small to support a meaningful ranking. The toggle is
        # default-ON in the UI; raw API callers get the same defaults so
        # noisy low-sample models don't pollute integrations either.
        if min_generation_count > 0 or min_samples_evaluated > 0:
            sorted_entries = [
                e for e in sorted_entries
                if e.get("generation_count", 0) >= min_generation_count
                and e.get("samples_evaluated", 0) >= min_samples_evaluated
            ]
        # Server-side search: filter by model name before paginating so the
        # frontend's pager total stays honest. Name lookup needs the LLMModel
        # table — bounded to the post-aggregation model set (≤ a few hundred).
        if search:
            term = search.lower()
            sorted_entries_model_ids = [e["model_id"] for e in sorted_entries]
            search_model_info: Dict[str, str] = {}
            if sorted_entries_model_ids:
                for m in (
                    await db.execute(
                        select(LLMModel).where(
                            LLMModel.id.in_(sorted_entries_model_ids)
                        )
                    )
                ).scalars().all():
                    search_model_info[m.id] = m.name
            sorted_entries = [
                e for e in sorted_entries
                if term in e["model_id"].lower()
                or term in search_model_info.get(e["model_id"], "").lower()
            ]
        total_models = len(sorted_entries)
        entries = sorted_entries[offset : offset + limit]

    # Look up model metadata (small bounded query — at most `limit` models).
    model_ids_in_page = [e["model_id"] for e in entries]
    model_info: Dict[str, Dict[str, str]] = {}
    if model_ids_in_page:
        for m in (
            await db.execute(
                select(LLMModel).where(LLMModel.id.in_(model_ids_in_page))
            )
        ).scalars().all():
            model_info[m.id] = {"name": m.name, "provider": m.provider}

    available_evaluation_types = await _evaluation_types_in_scope_async(
        db, project_ids, scope_key
    )

    leaderboard: List[LLMLeaderboardEntry] = []
    for rank, entry in enumerate(entries, start=offset + 1):
        info = model_info.get(
            entry["model_id"],
            {
                "name": entry["model_id"],
                "provider": detect_provider_from_model_id(entry["model_id"]),
            },
        )
        last_at = entry.get("last_evaluated_at")
        leaderboard.append(
            LLMLeaderboardEntry(
                rank=rank,
                model_id=entry["model_id"],
                model_name=info["name"],
                provider=info["provider"],
                evaluation_count=entry.get("evaluation_count", 0),
                samples_evaluated=entry.get("samples_evaluated", 0),
                generation_count=entry.get("generation_count", 0),
                metrics=entry.get("metrics", {}),
                average_score=entry.get("score"),
                ci_lower=entry.get("ci_lower"),
                ci_upper=entry.get("ci_upper"),
                last_evaluated=last_at.isoformat() if last_at else None,
            )
        )

    # Include zero-row entries for active models that aren't in the page.
    # Honours `search` so the catalog-padding doesn't undo the filter, and
    # honours the min-samples threshold so a user opting into "catalog
    # coverage" while keeping the threshold ON doesn't suddenly see 71
    # n/a rows (padding entries have 0 generations and 0 samples — they
    # can only pass when both thresholds are 0). The frontend disables
    # this toggle while the threshold is ON; this guard is defence in
    # depth for raw API callers.
    if include_all_models and min_generation_count <= 0 and min_samples_evaluated <= 0:
        seen = {e.model_id for e in leaderboard}
        catalog_rows = (
            await db.execute(
                select(LLMModel).where(
                    LLMModel.is_active == True,  # noqa: E712
                    # Catalog padding includes official rows AND genuinely
                    # public custom (BYOM) rows (is_public=True). Private/
                    # org-shared custom rows must not leak onto a leaderboard
                    # everyone can read; a privatized or soft-deleted custom
                    # row (is_public=False) drops out here automatically, with
                    # no retroactive score deletion.
                    or_(
                        LLMModel.is_official.is_(True),
                        LLMModel.is_public.is_(True),
                    ),
                )
            )
        ).scalars().all()
        for m in catalog_rows:
            if m.id in seen:
                continue
            if search:
                term = search.lower()
                if term not in m.id.lower() and term not in (m.name or "").lower():
                    continue
            leaderboard.append(
                LLMLeaderboardEntry(
                    rank=len(leaderboard) + 1,
                    model_id=m.id,
                    model_name=m.name,
                    provider=m.provider,
                    evaluation_count=0,
                    samples_evaluated=0,
                    generation_count=0,
                    metrics={},
                    average_score=None,
                    ci_lower=None,
                    ci_upper=None,
                    last_evaluated=None,
                )
            )
            total_models += 1

    return LLMLeaderboardResponse(
        leaderboard=leaderboard,
        total_models=total_models,
        available_metrics=available_metrics,
        available_evaluation_types=available_evaluation_types,
        filters={
            "project_ids": project_ids or [],
            "period": period,
            "metric": metric,
            "aggregation": aggregation,
            "evaluation_types": evaluation_types or [],
            "include_all_models": include_all_models,
            "search": search or "",
            "min_generation_count": min_generation_count,
            "min_samples_evaluated": min_samples_evaluated,
            "limit": limit,
            "offset": offset,
        },
        confidence_intervals_available=STATS_AVAILABLE,
        computed_at=computed_at.isoformat() if computed_at else None,
    )


async def _resolve_visible_model_info_async(
    db: AsyncSession, model_id: str, user=None
) -> Dict[str, str]:
    """Model metadata for the per-model endpoints, or 404.

    BYOM: the leaderboard surface shows official OR currently-public models.
    A custom model's aggregates are readable by id only while it is public;
    a private or org-shared custom model 404s here, matching the listing's
    visibility invariant. Visibility alone governs this: privatizing or
    soft-deleting a public custom model (which sets is_public=False) makes
    this 404 again, with no retroactive score deletion. Ids absent from the
    table fall through to the detected-provider shape.

    `user`: when given, a private / org-shared custom model is ALSO visible
    to callers who may see it on `/models` (creator, superadmin, members of
    an org it is shared with — `check_model_accessible_async`). The shared
    leaderboard passes no user (its rows are readable by everyone in scope);
    the per-user model detail view passes the caller.
    """
    from routers.model_access import check_model_accessible_async

    model = (
        await db.execute(select(LLMModel).where(LLMModel.id == model_id))
    ).scalar_one_or_none()
    if model is not None and not model.is_official and not model.is_public:
        if user is None or not await check_model_accessible_async(db, user, model):
            raise HTTPException(status_code=404, detail="Model not found")
    if model:
        return {"id": model.id, "name": model.name, "provider": model.provider}
    return {
        "id": model_id,
        "name": model_id,
        "provider": detect_provider_from_model_id(model_id),
    }


# Model ids may contain slashes (`deepseek-ai/DeepSeek-V4-Pro`, BYOM
# `org/model` ids). The Next proxy and uvicorn both decode `%2F` back into a
# path separator before routing, so a plain `{model_id}` segment never
# matches those ids. Both per-model routes therefore use the `:path`
# convertor; this one is registered FIRST so `.../projects` is claimed here
# and not swallowed by the details route's greedy match.
@router.get(
    "/llm-models/{model_id:path}/projects",
    response_model=LLMModelProjectScoresResponse,
)
async def get_llm_model_project_scores(
    model_id: str,
    period: str = Query("overall", regex="^(overall|monthly|weekly)$"),
    db: AsyncSession = Depends(get_async_db),
    current_user: Optional[User] = Depends(get_current_user),
):
    """One model's evaluation scores broken down by project and metric.

    Backs the model detail view opened from the model catalog and the LLM
    leaderboard: every project the caller may read in which this model has
    completed evaluations, with mean, 95% CI and sample count per metric.

    Scope is the caller's standard read ACL
    (`get_accessible_project_ids_async`: superadmins see every non-private
    project plus their own private ones, everyone else their own, org and
    public projects; anonymous callers get public projects only). The LLM
    leaderboard's org allowlist (`_intersect_with_allowlisted_org_projects`)
    deliberately does NOT apply: that gate keeps untrusted data out of the
    cross-org *ranking*, whereas this view ranks nothing and only shows
    per-project aggregates the caller can already open on each project's
    evaluation page. The sibling `/llm-models/{id}` endpoint has no gate
    either.

    Model visibility follows the BYOM rule of `/llm-models/{id}`, extended
    to custom models the caller may see on `/models` (own, org-shared).
    Always live-aggregated (there is no per-user precomputed scope).
    """
    from aggregate_summaries import aggregate_model_project_rows_async

    model_info = await _resolve_visible_model_info_async(
        db, model_id, user=current_user
    )

    if current_user is None:
        rows = (
            await db.execute(
                select(Project.id).where(
                    Project.is_public.is_(True), Project.deleted_at.is_(None)
                )
            )
        ).all()
        project_ids: List[str] = [r[0] for r in rows]
    else:
        project_ids = await get_accessible_project_ids_async(db, current_user) or []

    # An empty scope must stay empty: the aggregator short-circuits on it
    # (an empty project filter would otherwise mean "every project").
    per_project = await aggregate_model_project_rows_async(
        db, model_id, project_ids, period
    )

    projects: List[LLMModelProjectScores] = []
    if per_project:
        meta_rows = (
            await db.execute(
                select(
                    Project.id, Project.title, Project.kind, Project.is_public
                ).where(Project.id.in_(list(per_project)))
            )
        ).all()
        meta = {r.id: r for r in meta_rows}
        for pid, agg in per_project.items():
            m = meta.get(pid)
            if m is None:
                continue
            last_at = agg.get("last_evaluated_at")
            projects.append(
                LLMModelProjectScores(
                    project_id=pid,
                    project_name=m.title or pid,
                    project_kind=m.kind,
                    is_public=bool(m.is_public),
                    evaluation_count=agg.get("evaluation_count", 0),
                    generation_count=agg.get("generation_count", 0),
                    samples_evaluated=agg.get("samples_evaluated", 0),
                    last_evaluated=last_at.isoformat() if last_at else None,
                    metrics={
                        k: LLMModelProjectMetric(**v)
                        for k, v in agg["metrics"].items()
                    },
                )
            )
    projects.sort(key=lambda p: (p.project_name.lower(), p.project_id))

    # Metrics ordered by how many projects carry them, then by name, so the
    # most widely available columns come first in the table.
    metric_freq: Dict[str, int] = {}
    for p in projects:
        for k in p.metrics:
            metric_freq[k] = metric_freq.get(k, 0) + 1
    available_metrics = sorted(metric_freq, key=lambda k: (-metric_freq[k], k))

    return LLMModelProjectScoresResponse(
        model_info=model_info,
        projects=projects,
        available_metrics=available_metrics,
        filters={"period": period},
        computed_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/llm-models/{model_id:path}", dependencies=_LEADERBOARDS_GATE)
async def get_llm_model_details(
    model_id: str,
    project_ids: Optional[List[str]] = Query(None),
    period: str = Query("overall", regex="^(overall|monthly|weekly)$"),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get aggregated evaluation metrics for a specific LLM model.

    Reads from the precomputed `llm_leaderboard_scores` table without a
    project filter, and merges the precomputed per-project statistics for
    an explicit project filter (live aggregation only when those do not
    exist yet).

    **Returns**:
    - model_info: Model metadata (name, provider)
    - aggregate_metrics: Per-metric {mean, ci_lower, ci_upper, count}
    - evaluation_count: Total number of evaluations
    - samples_evaluated: Sum of TaskEvaluation rows
    - generation_count: Distinct generations
    - last_evaluated: ISO of the most recent EvaluationRun completion
    - computed_at: When the precomputed snapshot was built (null for live)
    """
    from aggregate_summaries import (
        live_aggregate_leaderboard_async,
        read_llm_leaderboard_project_rows_async,
        read_llm_model_aggregate_async,
    )

    project_ids = await _filter_accessible_project_ids_async(
        db, current_user, project_ids
    )

    model_info = await _resolve_visible_model_info_async(db, model_id)

    scope_key = _project_scope_key_for_request(project_ids, current_user)

    if scope_key is not None:
        aggregate = await read_llm_model_aggregate_async(db, model_id, scope_key, period)
    else:
        rows, computed_at = await read_llm_leaderboard_project_rows_async(
            db, project_ids, period, model_id=model_id
        )
        if not rows:
            computed_at = None
            rows = [
                r
                for r in await live_aggregate_leaderboard_async(
                    db, project_ids, period, None
                )
                if r["model_id"] == model_id
            ]
        aggregate = {
            "metrics": {},
            "evaluation_count": 0,
            "samples_evaluated": 0,
            "generation_count": 0,
            "last_evaluated_at": None,
            "computed_at": computed_at,
        }
        for r in rows:
            if r["metric"] != "average":
                aggregate["metrics"][r["metric"]] = {
                    "mean": r["score"],
                    "ci_lower": r["ci_lower"],
                    "ci_upper": r["ci_upper"],
                    "count": r["samples_evaluated"],
                }
            aggregate["evaluation_count"] = max(
                aggregate["evaluation_count"], r["evaluation_count"]
            )
            aggregate["samples_evaluated"] = max(
                aggregate["samples_evaluated"], r["samples_evaluated"]
            )
            aggregate["generation_count"] = max(
                aggregate["generation_count"], r["generation_count"]
            )
            last = r["last_evaluated_at"]
            if last and (
                aggregate["last_evaluated_at"] is None
                or last > aggregate["last_evaluated_at"]
            ):
                aggregate["last_evaluated_at"] = last

    return {
        "model_info": model_info,
        "aggregate_metrics": aggregate["metrics"],
        "evaluation_count": aggregate["evaluation_count"],
        "samples_evaluated": aggregate["samples_evaluated"],
        "generation_count": aggregate["generation_count"],
        "last_evaluated": (
            aggregate["last_evaluated_at"].isoformat()
            if aggregate.get("last_evaluated_at")
            else None
        ),
        "computed_at": (
            aggregate["computed_at"].isoformat()
            if aggregate.get("computed_at")
            else None
        ),
        "filters": {"project_ids": project_ids or [], "period": period},
    }
