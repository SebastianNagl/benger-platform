"""Precomputed aggregate summaries — write (from Celery) and read (from API).

This module owns the SQL behind two summary tables introduced in migration
051:

* `llm_leaderboard_scores` — feeds /api/leaderboards/llm-models{,/{id},/compare}
* `project_summaries`      — feeds /api/dashboard/stats and per-project tiles

The recompute_* functions are called by the Celery task
`recompute_aggregates` (hourly beat — tightened from 12h on 2026-05-20).
They run on the aux worker (small memory limit, shared with the email
queue), aggregate task_evaluations inside Postgres and UPSERT into the
summary tables. The read_* helpers turn API
requests into single indexed lookups so the API pod never has to
materialise the heavy data into Python.

For unusual filter combinations that no precomputed scope covers (e.g.
multi-project explicit project_ids list, or evaluation_type filter), use
`live_*` helpers — they run the same SQL the worker uses but with a tighter
filter and bounded row count, so they stay safe in the API hot path.

Lives in `/shared` so both the API and the worker can import it as a
top-level module. The previous location (`services/api/services/`) was
unreachable from the worker image and `recompute_aggregates` silently
failed with `ModuleNotFoundError("No module named 'services'")` on every
beat — the projects-list / dashboard tiles read an empty
`project_summaries` table and fell back to the live query path forever.
Moved 2026-05-20.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from models import (
    EvaluationRun,
    Generation,
    LLMLeaderboardScore,
    LLMModel,
    ProjectSummary,
    ResponseGeneration,
)
from project_models import Annotation, Project, ProjectOrganization, Task, project_listable


PERIODS: Tuple[str, ...] = ("overall", "monthly", "weekly")
# `tum` is a temporary trust-scope that mirrors the LLM leaderboard's
# org allowlist. The aggregator precomputes it alongside `all` + `public`
# so the leaderboard's default request (TUM-only, threshold-filtered) can
# serve from `llm_leaderboard_scores` in <100ms instead of hitting the
# live aggregation path on every page load. Remove this scope (and the
# `_TUM_SCOPE_ORG_IDS` allowlist below) when the LLM leaderboard's trust
# scope expands beyond TUM.
SCOPES: Tuple[str, ...] = ("all", "public", "tum")

# The trust-scope org allowlist is ONE setting for both sides: the API's
# leaderboard gate (routers/leaderboards.py) and the worker's `tum` snapshot
# read it from here, so the snapshot always covers exactly the projects the
# API asks for. Overridable via LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS
# (comma-separated org ids; set EMPTY to lift the gate - the `tum` scope is
# then not computed and the API serves `all` or `public` per caller). A
# database whose TUM org has a different id than production (a dev or test
# stack) must set it, otherwise the gate matches no project.
LLM_LEADERBOARD_ALLOWLIST_DEFAULT = "a22cbcfa-a5ab-4c7e-b93f-dd5585906a8b"  # TUM


def parse_org_id_list(raw: str) -> Tuple[str, ...]:
    """Split a comma-separated org id list, dropping blanks."""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


_TUM_SCOPE_ORG_IDS: Tuple[str, ...] = parse_org_id_list(
    os.environ.get(
        "LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS", LLM_LEADERBOARD_ALLOWLIST_DEFAULT
    )
)

# Single source of truth for the noise filter lives in /shared so this
# module is importable by both the API and the worker. Routers re-export
# the name for backwards compatibility with existing call sites.
from metric_filters import (  # noqa: E402
    GRADE_POINT_LIFT_BASES,
    _metric_key_is_real,
    metric_key_counts_as_evaluation,
)


logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Shared utilities                                                            #
# --------------------------------------------------------------------------- #


def _period_cutoff(period: str) -> Optional[datetime]:
    """Cutoff datetime for the period filter; None means no time filter."""
    now = datetime.now(timezone.utc)
    if period == "monthly":
        return now - timedelta(days=30)
    if period == "weekly":
        return now - timedelta(days=7)
    return None


def _coerce_metric_value(val: Any) -> Optional[float]:
    """Local copy of the metric coercion logic.

    Mirrors routers.evaluations.results._coerce_metric_value but kept here
    to avoid an API router import from worker code paths (workers don't
    always have the API routers package fully wired). Behaviour must stay
    in lockstep with the original.
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val)
        except (TypeError, ValueError):
            return None
    if isinstance(val, dict):
        for key in ("value", "total_score", "score"):
            sub = val.get(key)
            coerced = _coerce_metric_value(sub)
            if coerced is not None:
                return coerced
    return None


def _confidence_interval(values: List[float]) -> Tuple[Optional[float], Optional[float]]:
    """95% CI of the mean via t-distribution.

    Returns (None, None) when fewer than 2 samples or scipy is unavailable.
    """
    if len(values) < 2:
        return None, None
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        return None, None
    arr = np.array(values, dtype=float)
    mean = float(arr.mean())
    sem = stats.sem(arr)
    if sem == 0 or not np.isfinite(sem):
        return mean, mean
    half = float(sem * stats.t.ppf(0.975, len(arr) - 1))
    return mean - half, mean + half


def confidence_interval_from_stats(
    mean: float, sd: Optional[float], n: int
) -> Tuple[Optional[float], Optional[float]]:
    """95% t-CI of the mean from summary statistics.

    Same result and edge cases as `_confidence_interval`, but takes the
    sample mean, the sample standard deviation (ddof=1) and the sample size
    instead of the raw values. The leaderboard aggregation computes those
    three in Postgres so the worker never holds the raw values in memory.

    n < 2 or scipy missing gives (None, None). A zero or non-finite
    standard error gives (mean, mean). Callers pass `sd=0.0` when every
    value in the bucket is identical, so float noise in the database's
    variance formula cannot turn a constant bucket into a tiny interval.
    """
    if n < 2:
        return None, None
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        return None, None
    sem = float("nan") if sd is None else sd / np.sqrt(n)
    if sem == 0 or not np.isfinite(sem):
        return mean, mean
    half = float(sem * stats.t.ppf(0.975, n - 1))
    return mean - half, mean + half


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_confidence_interval_from_stats = confidence_interval_from_stats


# --------------------------------------------------------------------------- #
# SQL twin of `_coerce_metric_value`                                           #
# --------------------------------------------------------------------------- #
#
# The leaderboard aggregation runs in Postgres (see
# `_aggregate_leaderboard_rows`), so the metric coercion has to exist as a SQL
# expression too. It mirrors `_coerce_metric_value`:
#
#   * jsonb number  -> the value
#   * jsonb boolean -> NULL
#   * jsonb string  -> the parsed float when Python's float() would accept a
#                      finite decimal ("1.5", " 1e3 ", "1_000", ".5", "5.")
#   * jsonb object  -> first non-NULL coercion of 'value', 'total_score',
#                      'score' (recursive)
#   * null / array  -> NULL
#
# Deliberate differences, all on data that never occurs in practice:
#
#   * Recursion into objects stops after `_SQL_COERCE_MAX_DEPTH` (2) levels,
#     so {"value": {"value": 0.4}} still works. Python recursion is unbounded. Prod data (checked 2026-09-17, 456k
#     metric values) nests at most one level ({"value": 0.8, ...}).
#   * "nan" / "inf" / "infinity" strings, and numbers with |x| >= 1e100, are
#     picked like Python picks them (so a later dict key is NOT tried) but
#     then dropped from the bucket. In Python a NaN or inf poisoned the whole
#     bucket mean (and NaN is not valid JSON for the API response). The 1e100
#     cap also keeps Postgres' float8 sum / variance accumulators from
#     raising an overflow ERROR, which would abort the whole recompute.
#   * Numbers with |x| < 1e-320 become 0.0 (float8 input rejects underflow).
#   * Only ASCII digits and whitespace count. Python also accepts other
#     Unicode digits and spaces.
_SQL_COERCE_MAX_DEPTH = 2
_SQL_COERCE_DICT_KEYS: Tuple[str, ...] = ("value", "total_score", "score")
# Finite decimals as Python float() reads them, underscores between digits.
_SQL_FLOAT_RE = (
    r"^\s*[+-]?([0-9](_?[0-9])*(\.([0-9](_?[0-9])*)?)?|\.[0-9](_?[0-9])*)"
    r"([eE][+-]?[0-9](_?[0-9])*)?\s*$"
)
# Non-finite spellings Python float() accepts (matched case-insensitively).
_SQL_NONFINITE_RE = r"^\s*[+-]?(nan|inf|infinity)\s*$"


def _sql_numeric_to_float8(num_sql: str) -> str:
    """float8 from a numeric expression; out-of-range maps to 'Infinity'
    (dropped later), underflow maps to 0."""
    return (
        f"CASE WHEN abs({num_sql}) >= 1e100 THEN 'Infinity'::float8"
        f" WHEN abs({num_sql}) < 1e-320 THEN 0::float8"
        f" ELSE ({num_sql})::float8 END"
    )


def _sql_coerce_metric_value(jsonb_sql: str, depth: int = _SQL_COERCE_MAX_DEPTH) -> str:
    """SQL expression coercing a jsonb value to float8 (see block comment).

    Returns NULL for "no value". Returns 'NaN' / 'Infinity' for values that
    Python would pick but that must not reach the aggregates. The caller
    filters those with `abs(v) < 'Infinity'`.
    """
    text_sql = f"({jsonb_sql} #>> '{{}}')"
    cleaned_sql = f"regexp_replace({text_sql}, '[\\s_]', '', 'g')::numeric"
    object_branch = ""
    if depth > 0:
        children = ", ".join(
            _sql_coerce_metric_value(f"({jsonb_sql} -> '{key}')", depth - 1)
            for key in _SQL_COERCE_DICT_KEYS
        )
        object_branch = f" WHEN 'object' THEN COALESCE({children})"
    return (
        f"CASE jsonb_typeof({jsonb_sql})"
        f" WHEN 'number' THEN {_sql_numeric_to_float8(f'({jsonb_sql})::numeric')}"
        f" WHEN 'string' THEN CASE"
        f" WHEN {text_sql} ~ '{_SQL_FLOAT_RE}' THEN {_sql_numeric_to_float8(cleaned_sql)}"
        f" WHEN {text_sql} ~* '{_SQL_NONFINITE_RE}' THEN 'NaN'::float8"
        f" END"
        f"{object_branch}"
        f" END"
    )


# Built once; the leaderboard query embeds it (see _aggregate_leaderboard_rows).
_LEADERBOARD_VALUE_SQL = _sql_coerce_metric_value("src.metric_val")


# --------------------------------------------------------------------------- #
# Project summaries                                                           #
# --------------------------------------------------------------------------- #

def _metric_keys_filled(db: Session) -> bool:
    """Whether migration 138 finished filling `task_evaluation_metric_keys`:
    it builds the table's evaluation_id index only after the last row."""
    return bool(
        db.execute(
            text(
                "SELECT i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = 'ix_task_evaluation_metric_keys_evaluation_id'"
            )
        ).scalar()
    )


def recompute_project_summaries(db: Session) -> int:
    """Refresh every (project, period) row in `project_summaries`.

    Returns the number of rows UPSERTed. Commits after each project, so a run
    cut short (soft time limit, worker restart) keeps what it finished and
    readers never wait on one long transaction.

    Skipped (0, the previous rows stay) while migration 138 is still filling
    `task_evaluation_metric_keys`: rows not mirrored yet would count as
    having no metrics and the refresh would write too low evaluation counts.
    """
    if not _metric_keys_filled(db):
        logger.warning(
            "recompute_project_summaries: task_evaluation_metric_keys is "
            "still being filled (migration 138); keeping the previous rows"
        )
        return 0
    # Creation-wizard drafts are never listed or counted, so they get no row.
    project_ids = [row[0] for row in db.execute(select(Project.id).where(project_listable())).all()]
    now = datetime.now(timezone.utc)
    upserts = 0
    for pid in project_ids:
        for period in PERIODS:
            row = _compute_project_summary(db, pid, period, _period_cutoff(period), now)
            _upsert_project_summary(db, row)
            upserts += 1
        db.commit()
    return upserts


def refresh_project_summary(db: Session, project_id: str) -> None:
    """Refresh the `project_summaries` rows of ONE project immediately.

    For endpoints that mutate a project's tasks/evaluations (e.g. bulk task
    deletion): without this, stats read from the summary (evaluation_count)
    stay stale until the hourly `recompute_aggregates` beat runs.
    """
    now = datetime.now(timezone.utc)
    for period in PERIODS:
        row = _compute_project_summary(db, project_id, period, _period_cutoff(period), now)
        _upsert_project_summary(db, row)
    db.commit()


def _compute_project_summary(
    db: Session,
    project_id: str,
    period: str,
    cutoff: Optional[datetime],
    computed_at: datetime,
) -> Dict[str, Any]:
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
    if cutoff is not None:
        ann_stmt = ann_stmt.where(Annotation.created_at >= cutoff)
    annotations_count = db.execute(ann_stmt).scalar() or 0

    gen_stmt = (
        select(func.count(Generation.id))
        .join(Task, Generation.task_id == Task.id)
        .where(
            Task.project_id == project_id,
            Generation.parse_status == "success",
        )
    )
    if cutoff is not None:
        gen_stmt = gen_stmt.where(Generation.created_at >= cutoff)
    generations_count = db.execute(gen_stmt).scalar() or 0

    rg_stmt = select(func.count(ResponseGeneration.id)).where(
        ResponseGeneration.project_id == project_id
    )
    if cutoff is not None:
        rg_stmt = rg_stmt.where(ResponseGeneration.created_at >= cutoff)
    response_generations_count = db.execute(rg_stmt).scalar() or 0

    # Status='completed' subset — feeds the projects-list progress bar in
    # `apply_generation_stats`. Kept separate from the total so callers that
    # care about activity (any state) still have an accurate denominator.
    rg_completed_stmt = select(func.count(ResponseGeneration.id)).where(
        ResponseGeneration.project_id == project_id,
        ResponseGeneration.status == "completed",
    )
    if cutoff is not None:
        rg_completed_stmt = rg_completed_stmt.where(
            ResponseGeneration.created_at >= cutoff
        )
    completed_response_generations_count = (
        db.execute(rg_completed_stmt).scalar() or 0
    )

    evaluation_pairs_count = _count_eval_pairs(db, project_id, cutoff)

    # available_models is config-ish — not subject to a period filter.
    available_models = sorted(
        {
            row[0]
            for row in db.execute(
                select(Generation.model_id)
                .join(Task, Generation.task_id == Task.id)
                .where(
                    Task.project_id == project_id,
                    Generation.parse_status == "success",
                )
                .distinct()
            ).all()
            if row[0]
        }
    )

    return {
        "project_id": project_id,
        "period": period,
        "total_tasks": int(total_tasks),
        "labeled_tasks": int(labeled_tasks),
        "annotations_count": int(annotations_count),
        "generations_count": int(generations_count),
        "response_generations_count": int(response_generations_count),
        "completed_response_generations_count": int(
            completed_response_generations_count
        ),
        "evaluation_pairs_count": int(evaluation_pairs_count),
        "available_models": available_models,
        "computed_at": computed_at,
    }


# The scored cells of completed runs: DISTINCT (project, subject, evaluation
# config, metric key), grouped to one count per (project, metric key) so only
# a handful of rows leave Postgres. The subject is the graded annotation or
# generation; the config id keeps two judges of the same metric on one answer
# apart (they are two evaluations), while re-runs of one config collapse.
# Grades of a soft-cancelled annotation (e.g. deduped strict-timer copies) do
# not count, so the number reflects real, active submissions.
#
# The cells come from `task_evaluation_metric_keys`, the narrow mirror of
# task_evaluations that triggers keep (migration 138), never from the
# metrics blob: reading `jsonb_object_keys(metrics)` de-TOASTs every row,
# which took 49 s for five dev projects (1.36M rows, 12 GB) and made the
# hourly refresh miss its 600 s limit; the same five projects now take
# about 3 s from a cold cache.
_EVAL_CELL_COUNTS_SQL = """
SELECT cells.project_id, cells.metric_key, count(*) AS cells
FROM (
    SELECT DISTINCT
        er.project_id,
        COALESCE(mk.annotation_id, mk.generation_id) AS subject_id,
        COALESCE(mk.evaluation_config_id, '') AS config_id,
        k.metric_key
    FROM evaluation_runs er
    JOIN task_evaluation_metric_keys mk ON mk.evaluation_id = er.id
    LEFT JOIN annotations a ON a.id = mk.annotation_id
    CROSS JOIN LATERAL jsonb_array_elements_text(mk.metric_keys) AS k(metric_key)
    WHERE er.status = 'completed'
      AND er.project_id = ANY(:project_ids)
      AND COALESCE(mk.annotation_id, mk.generation_id) IS NOT NULL
      AND (mk.annotation_id IS NULL OR a.was_cancelled = false)
      {cutoff_clause}
) AS cells
GROUP BY cells.project_id, cells.metric_key
"""


def _eval_cell_counts_stmt(project_ids: List[str], cutoff: Optional[datetime]):
    sql = _EVAL_CELL_COUNTS_SQL.format(
        cutoff_clause="AND er.created_at >= :cutoff" if cutoff is not None else ""
    )
    params: Dict[str, Any] = {"project_ids": list(project_ids)}
    if cutoff is not None:
        params["cutoff"] = cutoff
    return text(sql), params


def _sum_eval_cells(project_ids: List[str], rows) -> Dict[str, int]:
    """Per-project evaluation count from (project, metric key, cells) rows.

    The `metric_key_counts_as_evaluation` noise filter stays in Python - the
    one source of truth every counter shares.
    """
    counts = {pid: 0 for pid in project_ids}
    for pid, metric_key, cells in rows:
        if metric_key_counts_as_evaluation(metric_key):
            counts[pid] = counts.get(pid, 0) + int(cells)
    return counts


def count_eval_pairs_by_project(
    db: Session, project_ids: List[str], cutoff: Optional[datetime] = None
) -> Dict[str, int]:
    """Evaluation count (scored distinct cells, see `_EVAL_CELL_COUNTS_SQL`)
    for each of `project_ids`; projects without any are 0."""
    if not project_ids:
        return {}
    stmt, params = _eval_cell_counts_stmt(project_ids, cutoff)
    return _sum_eval_cells(project_ids, db.execute(stmt, params).all())


async def count_eval_pairs_by_project_async(
    db: AsyncSession, project_ids: List[str], cutoff: Optional[datetime] = None
) -> Dict[str, int]:
    """Async twin of `count_eval_pairs_by_project` (same statement)."""
    if not project_ids:
        return {}
    stmt, params = _eval_cell_counts_stmt(project_ids, cutoff)
    return _sum_eval_cells(project_ids, (await db.execute(stmt, params)).all())


def _count_eval_pairs(db: Session, project_id: str, cutoff: Optional[datetime]) -> int:
    """Evaluation count of one project for one period (see
    `count_eval_pairs_by_project`)."""
    return count_eval_pairs_by_project(db, [project_id], cutoff)[project_id]


def _upsert_project_summary(db: Session, row: Dict[str, Any]) -> None:
    values = dict(row)
    values["id"] = str(uuid.uuid4())
    set_ = {k: values[k] for k in row.keys() if k not in ("project_id", "period")}
    stmt = (
        pg_insert(ProjectSummary.__table__)
        .values(**values)
        .on_conflict_do_update(
            constraint="uq_ps_scope",
            set_=set_,
        )
    )
    db.execute(stmt)


# --------------------------------------------------------------------------- #
# LLM leaderboard scores                                                      #
# --------------------------------------------------------------------------- #

def recompute_llm_leaderboard_scores(db: Session) -> int:
    """Refresh every (model, scope, period, metric) row in `llm_leaderboard_scores`.

    Returns the number of rows UPSERTed.
    """
    now = datetime.now(timezone.utc)
    upserts = 0
    for scope in SCOPES:
        if scope == "tum" and not _TUM_SCOPE_ORG_IDS:
            continue
        for period in PERIODS:
            run_ids = _eval_run_ids_for_scope(db, scope, _period_cutoff(period))
            if not run_ids:
                continue
            rows = _aggregate_leaderboard_rows(db, run_ids, scope, period, now)
            for row in rows:
                _upsert_leaderboard_score(db, row)
                upserts += 1
    db.commit()
    return upserts


def _eval_run_ids_for_scope(
    db: Session, scope: str, cutoff: Optional[datetime]
) -> List[str]:
    stmt = select(EvaluationRun.id).where(EvaluationRun.status == "completed")
    if scope == "public":
        stmt = stmt.join(Project, EvaluationRun.project_id == Project.id).where(
            Project.is_public.is_(True), Project.deleted_at.is_(None)
        )
    elif scope == "tum":
        # Restrict to runs whose project is assigned to a TUM-scope org via
        # the project_organizations junction table. Distinct() guards against
        # the rare case of a project assigned to multiple allowlisted orgs
        # producing duplicate run_ids.
        stmt = (
            stmt.join(
                ProjectOrganization,
                ProjectOrganization.project_id == EvaluationRun.project_id,
            )
            .where(ProjectOrganization.organization_id.in_(_TUM_SCOPE_ORG_IDS))
            .distinct()
        )
    # 'all' = every completed EvaluationRun
    if cutoff is not None:
        stmt = stmt.where(EvaluationRun.created_at >= cutoff)
    return [row[0] for row in db.execute(stmt).all()]


# MoverScore IDF is fitted per project field (``moverscore_corpus`` in the
# worker), so scores fitted on different corpora are not comparable. Only the
# current MoverScore row of each generation, config and field counts (the
# newest; a rescoring run supersedes the rows of earlier runs), and the
# leaderboard ranks MoverScore only when all current rows of the scope carry
# one ``details.idf_version``; otherwise the metric is left out.
_CURRENT_MOVERSCORE_SQL = """(
                SELECT DISTINCT ON (ms.generation_id, ms.evaluation_config_id, ms.field_name)
                       ms.id, ms.metrics::jsonb->'moverscore'->'details'->>'idf_version' AS idf_version
                FROM task_evaluations ms
                WHERE ms.evaluation_id = ANY(:run_ids)
                  AND ms.generation_id IS NOT NULL
                  AND jsonb_typeof(ms.metrics::jsonb->'moverscore') = 'object'
                ORDER BY ms.generation_id, ms.evaluation_config_id, ms.field_name,
                         ms.created_at DESC, ms.id DESC
              )"""
_CURRENT_SINGLE_IDF_MOVERSCORE_SQL = f"""(
                te.id IN (SELECT cur.id FROM {_CURRENT_MOVERSCORE_SQL} cur)
                AND (SELECT COUNT(DISTINCT COALESCE(cur.idf_version, ''))
                     FROM {_CURRENT_MOVERSCORE_SQL} cur) = 1
              )"""


def _leaderboard_src_sql(bucket_expr: str, *, model_filter: bool = False) -> str:
    """Inner `src` subquery of the leaderboard aggregation: one row per
    (bucket, metric_key, raw jsonb value).

    `bucket_expr` is the SQL expression rows are grouped by downstream:
    `g.model_id` for the per-model leaderboard, `er.project_id` for the
    per-model-across-projects view. `model_filter=True` adds
    `g.model_id = :model_id` to both branches (the `:model_id` bind only
    exists in that case, so callers must not bind it otherwise).

    The UNION ALL branch synthesises a `<base>_grade_points` triple per row
    from `metrics.<base>.details.grade_points`, for every base metric whose
    Notenpunkte twin is registered (`GRADE_POINT_LIFT_BASES`). Older rows
    store grade points only inside `details` (next to raw_score), so
    jsonb_each above sees just the parent (0-1 normalised score). The
    frontend leaderboard defaults to the grade_points metric - without this
    lift the column is always n/a even though the per-row value exists.
    Newer rows ALSO carry the flat `<base>_grade_points` key, which the
    first branch already emits; the lift skips those so a row is never
    counted twice (doubled n narrows the CI, and doubles a `sum`).

    When `:eval_types` is NULL the `... = ANY(:eval_types) OR :eval_types IS
    NULL` shape collapses to a no-op via the IS NULL branch. Postgres typed
    cast on the bind param so the comparison stays type-safe.

    With `model_filter`, the redundant `te.generation_id = ANY(ARRAY(...))`
    init-plan makes Postgres fetch the model's rows through the
    generation_id index. Without it the planner underestimates
    `evaluation_id = ANY(:run_ids)` (~400 rows for a 500-run list that
    really matches 240k), seq-scans every TaskEvaluation of those runs
    (reading the large metrics JSON) and only then drops the other models
    via the generations join: 16 s for one model in prod on 2026-10-08,
    past the API's 15 s statement_timeout, against 2 s with the init-plan.
    """
    model_clause = (
        """AND g.model_id = :model_id
              AND te.generation_id = ANY(ARRAY(
                  SELECT gm.id FROM generations gm WHERE gm.model_id = :model_id
              ))"""
        if model_filter
        else ""
    )
    return f"""
            SELECT
                {bucket_expr} AS bucket,
                kv.key   AS metric_key,
                kv.value AS metric_val
            FROM task_evaluations te
            JOIN generations g ON g.id = te.generation_id
            JOIN evaluation_runs er ON er.id = te.evaluation_id
            CROSS JOIN LATERAL jsonb_each(te.metrics::jsonb) AS kv
            WHERE te.evaluation_id = ANY(:run_ids)
              AND te.generation_id IS NOT NULL
              AND te.metrics IS NOT NULL
              AND jsonb_typeof(te.metrics::jsonb) = 'object'
              {model_clause}
              AND (CAST(:eval_types AS text[]) IS NULL OR kv.key = ANY(:eval_types))
              AND (kv.key <> 'moverscore' OR {_CURRENT_SINGLE_IDF_MOVERSCORE_SQL})

            UNION ALL

            SELECT
                {bucket_expr} AS bucket,
                gp.base || '_grade_points' AS metric_key,
                te.metrics::jsonb->gp.base->'details'->'grade_points' AS metric_val
            FROM task_evaluations te
            JOIN generations g ON g.id = te.generation_id
            JOIN evaluation_runs er ON er.id = te.evaluation_id
            CROSS JOIN unnest(CAST(:gp_bases AS text[])) AS gp(base)
            WHERE te.evaluation_id = ANY(:run_ids)
              AND te.generation_id IS NOT NULL
              AND te.metrics IS NOT NULL
              AND jsonb_typeof(te.metrics::jsonb) = 'object'
              {model_clause}
              AND te.metrics::jsonb ? gp.base
              AND NOT (te.metrics::jsonb ? (gp.base || '_grade_points'))
              AND jsonb_typeof(te.metrics::jsonb->gp.base->'details'->'grade_points') = 'number'
              AND (CAST(:eval_types AS text[]) IS NULL OR gp.base || '_grade_points' = ANY(:eval_types))
    """


def _leaderboard_bucket_stats_sql(src_sql: str) -> str:
    """Outer coercion + per-(bucket, metric_key) COUNT / SUM / STDDEV_SAMP /
    MIN / MAX over a `_leaderboard_src_sql` subquery.

    Coerces each value once (`OFFSET 0` keeps the planner from inlining the
    large coercion CASE into every aggregate argument) and aggregates per
    bucket. `abs(v) < 'Infinity'` drops NULL (no value) as well as the NaN /
    Infinity markers the coercion uses for values that must not reach the
    sums. The subquery alias must stay `src`: `_LEADERBOARD_VALUE_SQL` is
    built against `src.metric_val`.
    """
    return f"""
        SELECT
            bucket,
            metric_key,
            COUNT(*)       AS n,
            SUM(v)         AS total,
            STDDEV_SAMP(v) AS sd,
            MIN(v)         AS min_v,
            MAX(v)         AS max_v
        FROM (
            SELECT
                src.bucket,
                src.metric_key,
                {_LEADERBOARD_VALUE_SQL} AS v
            FROM (
            {src_sql}
            ) AS src
            OFFSET 0
        ) AS coerced
        WHERE abs(v) < 'Infinity'::float8
        GROUP BY bucket, metric_key
        ORDER BY bucket, metric_key
        """


def _leaderboard_rollup_sql(bucket_expr: str, *, model_filter: bool = False) -> str:
    """Per-bucket counters: distinct evaluation runs, distinct generations,
    TaskEvaluation rows and the latest run completion. Same bucket / model
    filter contract as `_leaderboard_src_sql`."""
    model_clause = "AND g.model_id = :model_id" if model_filter else ""
    return f"""
        SELECT
            {bucket_expr}                     AS bucket,
            COUNT(DISTINCT te.evaluation_id)  AS evaluation_count,
            COUNT(DISTINCT g.id)              AS generation_count,
            COALESCE(COUNT(te.id), 0)         AS samples_evaluated,
            MAX(er.completed_at)              AS last_evaluated_at
        FROM task_evaluations te
        JOIN generations g ON g.id = te.generation_id
        JOIN evaluation_runs er ON er.id = te.evaluation_id
        WHERE te.evaluation_id = ANY(:run_ids)
          AND te.generation_id IS NOT NULL
          {model_clause}
        GROUP BY {bucket_expr}
        """


def _collect_metric_buckets(
    db: Session, agg_sql
) -> Dict[Tuple[str, str], Tuple[int, float, Optional[float]]]:
    """Run a `_leaderboard_bucket_stats_sql` statement and return
    `(bucket, metric_key) -> (count, sum, sample sd)`, applying the noise
    filter and pinning sd=0 for constant buckets (Postgres' variance formula
    can leave float noise there)."""
    buckets: Dict[Tuple[str, str], Tuple[int, float, Optional[float]]] = {}
    for bucket, metric_key, n, total, sd, min_v, max_v in db.execute(agg_sql).all():
        if not bucket or not _metric_key_is_real(metric_key):
            continue
        if min_v == max_v:
            sd = 0.0
        buckets[(bucket, metric_key)] = (
            int(n),
            float(total),
            None if sd is None else float(sd),
        )
    return buckets


def _collect_bucket_meta(db: Session, rollup_sql) -> Dict[str, Dict[str, Any]]:
    """Run a `_leaderboard_rollup_sql` statement and return the counters
    keyed by bucket."""
    return {
        row.bucket: {
            "evaluation_count": int(row.evaluation_count or 0),
            "generation_count": int(row.generation_count or 0),
            "samples_evaluated": int(row.samples_evaluated or 0),
            "last_evaluated_at": row.last_evaluated_at,
        }
        for row in db.execute(rollup_sql).all()
        if row.bucket
    }


def _aggregate_leaderboard_rows(
    db: Session,
    run_ids: List[str],
    scope: str,
    period: str,
    computed_at: datetime,
    *,
    aggregation: str = "average",
    evaluation_types: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Build the per-(model, metric) rows for one (scope, period).

    Postgres coerces every metric value (`_sql_coerce_metric_value`) and
    returns ONE row per (model_id, metric_key) with count, sum, sample
    standard deviation, min and max. Python only applies the noise filter
    and turns those numbers into the score and the t-CI. Memory stays
    O(models x metrics) no matter how many task_evaluations exist.

    Until 2026-09-17 this streamed every raw (model, metric, jsonb) triple
    into Python and kept every float in lists. At 390k task_evaluations and
    ~900 MB of metrics JSON that OOM-killed the 1 GiB aux worker.

    Used by the hourly recompute and by both live leaderboard paths.

    Args:
      aggregation: `'average'` (mean + 95% CI) or `'sum'` (total, no CI).
        Sum mode is only honoured when the caller has gated the metric
        to one that's summable (handled at the API + UI layer); the
        aggregator itself is dumb here.
      evaluation_types: when set, only metric keys present in this list are
        emitted. Filters per-row in SQL so a TaskEvaluation that carries
        `{bleu, rouge}` only contributes `bleu` when the caller asks for
        `['bleu']`. Replaces the older run-level
        `EvaluationRun.evaluation_type_ids.contains([...])` filter that
        misleadingly pooled every metric of a matching run.
    """
    if not run_ids:
        return []

    # When evaluation_types is empty/None, the `... = ANY(:eval_types) OR
    # :eval_types IS NULL` shape collapses to a no-op via the IS NULL branch.
    # Postgres typed cast on the bind param so the comparison stays type-safe.
    eval_types_bind = evaluation_types or None

    agg_sql = text(
        _leaderboard_bucket_stats_sql(_leaderboard_src_sql("g.model_id"))
    ).bindparams(
        run_ids=run_ids,
        eval_types=eval_types_bind,
        gp_bases=list(GRADE_POINT_LIFT_BASES),
    )
    # (model_id, metric_key) -> (count, sum, sample sd)
    buckets = _collect_metric_buckets(db, agg_sql)

    # Per-model rollups for evaluation_count / generation_count / last_at.
    rollup_sql = text(_leaderboard_rollup_sql("g.model_id")).bindparams(
        run_ids=run_ids
    )
    per_model_meta = _collect_bucket_meta(db, rollup_sql)

    rows: List[Dict[str, Any]] = []
    # Per-metric rows. The previously-emitted cross-metric 'average' row was
    # dimensionally meaningless (it pooled values from 0–1, 0–18, and 0–100
    # metrics into one arithmetic mean, displayed as percentages — see
    # PR #116 for the rationale) and has been removed. The frontend metric
    # picker no longer offers 'average' as a sort option.
    for (model_id, metric_key), (n, total, sd) in buckets.items():
        meta = per_model_meta.get(model_id, {})
        if aggregation == "sum":
            # Sum mode: total of per-row values across the bucket. CI doesn't
            # apply to a count/total, so set both bounds to None and let the
            # frontend hide the CI for this row.
            score = round(total, 4)
            ci_lower, ci_upper = None, None
        else:
            mean = total / n
            score = round(mean, 4)
            ci_lower, ci_upper = confidence_interval_from_stats(mean, sd, n)
        rows.append(
            {
                "model_id": model_id,
                "project_scope_key": scope,
                "period": period,
                "metric": metric_key,
                "score": score,
                "ci_lower": ci_lower,
                "ci_upper": ci_upper,
                "samples_evaluated": meta.get("samples_evaluated", 0),
                "evaluation_count": meta.get("evaluation_count", 0),
                "generation_count": meta.get("generation_count", 0),
                "last_evaluated_at": meta.get("last_evaluated_at"),
                "computed_at": computed_at,
            }
        )

    return rows


def _upsert_leaderboard_score(db: Session, row: Dict[str, Any]) -> None:
    values = dict(row)
    values["id"] = str(uuid.uuid4())
    set_ = {
        k: values[k]
        for k in row.keys()
        if k not in ("model_id", "project_scope_key", "period", "metric")
    }
    stmt = (
        pg_insert(LLMLeaderboardScore.__table__)
        .values(**values)
        .on_conflict_do_update(constraint="uq_lls_scope", set_=set_)
    )
    db.execute(stmt)


# --------------------------------------------------------------------------- #
# Read helpers (API path)                                                     #
# --------------------------------------------------------------------------- #

_DASHBOARD_SUM_ZEROS: Dict[str, int] = {
    "project_count": 0,
    "total_tasks": 0,
    "labeled_tasks": 0,
    "annotations_count": 0,
    "generations_count": 0,
    "response_generations_count": 0,
    "completed_response_generations_count": 0,
    "evaluation_pairs_count": 0,
}


def _build_dashboard_sum_stmt(
    accessible_project_ids: Optional[List[str]], period: str
):
    """SQL builder shared by the sync `read_dashboard_sum` and its async twin.

    Returns a `select()` summing every ProjectSummary counter for the given
    period, scoped to `accessible_project_ids` when that is a concrete list
    (None = unscoped/superadmin). The caller is responsible for the empty-list
    short-circuit (all zeros) so the builder never has to special-case `[]`.
    """
    stmt = select(
        func.count(ProjectSummary.id).label("project_count"),
        func.coalesce(func.sum(ProjectSummary.total_tasks), 0).label("total_tasks"),
        func.coalesce(func.sum(ProjectSummary.labeled_tasks), 0).label("labeled_tasks"),
        func.coalesce(func.sum(ProjectSummary.annotations_count), 0).label(
            "annotations_count"
        ),
        func.coalesce(func.sum(ProjectSummary.generations_count), 0).label(
            "generations_count"
        ),
        func.coalesce(func.sum(ProjectSummary.response_generations_count), 0).label(
            "response_generations_count"
        ),
        func.coalesce(
            func.sum(ProjectSummary.completed_response_generations_count), 0
        ).label("completed_response_generations_count"),
        func.coalesce(func.sum(ProjectSummary.evaluation_pairs_count), 0).label(
            "evaluation_pairs_count"
        ),
    ).where(ProjectSummary.period == period)
    if accessible_project_ids is not None:
        stmt = stmt.where(ProjectSummary.project_id.in_(accessible_project_ids))
    else:
        # Rows of soft-deleted projects stay behind (the refresh skips those
        # projects but never removes their rows); the unscoped sum must not
        # count them, like the project count and the projects list. Neither
        # does it count creation-wizard drafts.
        stmt = stmt.join(Project, Project.id == ProjectSummary.project_id).where(
            project_listable()
        )
    return stmt


def _build_unsummarized_project_ids_stmt(
    accessible_project_ids: Optional[List[str]], period: str
):
    """Live projects in scope that have no `project_summaries` row for
    `period` yet (created since the last refresh, or a fresh database)."""
    has_summary = (
        select(ProjectSummary.id)
        .where(ProjectSummary.project_id == Project.id, ProjectSummary.period == period)
        .exists()
    )
    stmt = select(Project.id).where(project_listable(), ~has_summary)
    if accessible_project_ids is not None:
        stmt = stmt.where(Project.id.in_(accessible_project_ids))
    return stmt


async def unsummarized_project_ids_async(
    db: AsyncSession,
    accessible_project_ids: Optional[List[str]],
    period: str = "overall",
) -> List[str]:
    """See `_build_unsummarized_project_ids_stmt`. `[]` scope -> `[]`."""
    if accessible_project_ids == []:
        return []
    rows = await db.execute(
        _build_unsummarized_project_ids_stmt(accessible_project_ids, period)
    )
    return [row[0] for row in rows.all()]


def _dashboard_sum_from_row(row) -> Dict[str, int]:
    return {
        "project_count": int(row.project_count or 0),
        "total_tasks": int(row.total_tasks or 0),
        "labeled_tasks": int(row.labeled_tasks or 0),
        "annotations_count": int(row.annotations_count or 0),
        "generations_count": int(row.generations_count or 0),
        "response_generations_count": int(row.response_generations_count or 0),
        "completed_response_generations_count": int(
            row.completed_response_generations_count or 0
        ),
        "evaluation_pairs_count": int(row.evaluation_pairs_count or 0),
    }


def read_dashboard_sum(
    db: Session,
    accessible_project_ids: Optional[List[str]],
    period: str = "overall",
) -> Dict[str, int]:
    """Sum ProjectSummary rows across accessible projects for a period.

    `accessible_project_ids=None` means "superadmin / unscoped" — sum all.
    `accessible_project_ids=[]`   means "no access" — all zeros.
    """
    if accessible_project_ids == []:
        return dict(_DASHBOARD_SUM_ZEROS)
    row = db.execute(
        _build_dashboard_sum_stmt(accessible_project_ids, period)
    ).one()
    return _dashboard_sum_from_row(row)


async def read_dashboard_sum_async(
    db: AsyncSession,
    accessible_project_ids: Optional[List[str]],
    period: str = "overall",
) -> Dict[str, int]:
    """Async twin of `read_dashboard_sum` — shares `_build_dashboard_sum_stmt`."""
    if accessible_project_ids == []:
        return dict(_DASHBOARD_SUM_ZEROS)
    row = (
        await db.execute(_build_dashboard_sum_stmt(accessible_project_ids, period))
    ).one()
    return _dashboard_sum_from_row(row)


def _build_project_summary_stmt(project_id: str, period: str):
    return select(ProjectSummary).where(
        ProjectSummary.project_id == project_id,
        ProjectSummary.period == period,
    )


def read_project_summary(
    db: Session, project_id: str, period: str = "overall"
) -> Optional[ProjectSummary]:
    return db.execute(
        _build_project_summary_stmt(project_id, period)
    ).scalar_one_or_none()


async def read_project_summary_async(
    db: AsyncSession, project_id: str, period: str = "overall"
) -> Optional[ProjectSummary]:
    """Async twin of `read_project_summary`."""
    return (
        await db.execute(_build_project_summary_stmt(project_id, period))
    ).scalar_one_or_none()


def _build_llm_leaderboard_stmts(
    project_scope_key: str,
    period: str,
    sort_metric: str,
    limit: int,
    offset: int,
    min_generation_count: int,
    min_samples_evaluated: int,
):
    """Build the four `select()`s `read_llm_leaderboard` needs, plus the
    `base` builder for the per-detail second-pass query.

    Returns `(total_count_stmt, metrics_stmt, top_stmt, make_detail_stmt)`
    where `make_detail_stmt(model_ids)` produces the step-2 select once the
    top-N model_ids are known. Sharing this between the sync and async read
    twins keeps the (non-trivial) threshold/ordering SQL in one place.
    """
    # The threshold filters apply to every metric row of a qualifying model,
    # not just the sort-metric row. Implement that by computing the set of
    # qualifying model_ids once via an EXISTS subquery, then constraining
    # the base SELECT to those models. We could alternatively scope per-row
    # but that'd let a model surface its bleu score (above threshold) while
    # hiding its grade_points score (below threshold) — confusing.
    model_id_filter = None
    if min_generation_count > 0 or min_samples_evaluated > 0:
        qualifier = select(LLMLeaderboardScore.model_id).where(
            LLMLeaderboardScore.project_scope_key == project_scope_key,
            LLMLeaderboardScore.period == period,
        )
        if min_generation_count > 0:
            qualifier = qualifier.where(
                LLMLeaderboardScore.generation_count >= min_generation_count
            )
        if min_samples_evaluated > 0:
            qualifier = qualifier.where(
                LLMLeaderboardScore.samples_evaluated >= min_samples_evaluated
            )
        model_id_filter = LLMLeaderboardScore.model_id.in_(qualifier.distinct())

    # BYOM: a custom model appears on the shared leaderboard iff it is
    # official OR currently public. Official rows are the shipped catalog;
    # genuinely public custom rows (is_public=True) are meant to be seen.
    # Private/org-shared custom rows stay hidden so they can't leak their
    # name + aggregate scores to every reader of the scope. Visibility is the
    # ONLY gate — if a public custom model is later privatized or soft-deleted
    # (which sets is_public=False), it drops off automatically on the next
    # read; there is no retroactive score deletion. This also drops
    # hard-deleted custom ids, which have no llm_models row.
    visibility_filter = LLMLeaderboardScore.model_id.in_(
        select(LLMModel.id).where(
            or_(LLMModel.is_official.is_(True), LLMModel.is_public.is_(True))
        )
    )

    base = select(LLMLeaderboardScore).where(
        LLMLeaderboardScore.project_scope_key == project_scope_key,
        LLMLeaderboardScore.period == period,
        visibility_filter,
    )
    if model_id_filter is not None:
        base = base.where(model_id_filter)

    total_count_stmt = select(
        func.count(func.distinct(LLMLeaderboardScore.model_id))
    ).where(
        LLMLeaderboardScore.project_scope_key == project_scope_key,
        LLMLeaderboardScore.period == period,
        visibility_filter,
    )
    if model_id_filter is not None:
        total_count_stmt = total_count_stmt.where(model_id_filter)

    metrics_stmt = (
        select(LLMLeaderboardScore.metric)
        .where(
            LLMLeaderboardScore.project_scope_key == project_scope_key,
            LLMLeaderboardScore.period == period,
            visibility_filter,
        )
        .distinct()
    )

    top_stmt = (
        base.where(LLMLeaderboardScore.metric == sort_metric)
        .order_by(
            LLMLeaderboardScore.score.is_(None).asc(),  # nulls last
            LLMLeaderboardScore.score.desc(),
            LLMLeaderboardScore.model_id.asc(),
        )
        .limit(limit)
        .offset(offset)
    )

    def make_detail_stmt(model_ids):
        return base.where(LLMLeaderboardScore.model_id.in_(model_ids))

    return total_count_stmt, metrics_stmt, top_stmt, make_detail_stmt


def _pivot_llm_leaderboard_details(
    detail_rows, model_ids, sort_metric: str
) -> Tuple[List[Dict[str, Any]], Optional[datetime]]:
    """Pivot the step-2 detail rows into per-model entries, preserving the
    top-N order. Shared by both read twins (pure Python, no DB)."""
    by_model: Dict[str, Dict[str, Any]] = {}
    for r in detail_rows:
        entry = by_model.setdefault(
            r.model_id,
            {
                "model_id": r.model_id,
                "metrics": {},
                # populated from the sort-metric row below
                "score": None,
                "ci_lower": None,
                "ci_upper": None,
                "samples_evaluated": 0,
                "evaluation_count": 0,
                "generation_count": 0,
                "last_evaluated_at": None,
            },
        )
        if r.metric == "average":
            # The 'average' row carries the per-model rollup counters we
            # already store on every row, but keep it canonical here for
            # the `metrics={...}` dict the API returns to the frontend.
            entry["metrics"]["average"] = r.score
        else:
            entry["metrics"][r.metric] = r.score

        if r.metric == sort_metric:
            entry["score"] = r.score
            entry["ci_lower"] = r.ci_lower
            entry["ci_upper"] = r.ci_upper
            entry["samples_evaluated"] = r.samples_evaluated
            entry["evaluation_count"] = r.evaluation_count
            entry["generation_count"] = r.generation_count
            entry["last_evaluated_at"] = r.last_evaluated_at

    # Preserve top-N order.
    ordered = [by_model[mid] for mid in model_ids if mid in by_model]
    computed_at = max((r.computed_at for r in detail_rows if r.computed_at), default=None)
    return ordered, computed_at


def _available_metrics_from_rows(metric_rows) -> List[str]:
    """sorted distinct metric keys (excluding 'average') from a one-column
    select over LLMLeaderboardScore.metric. Pure Python; shared by twins."""
    return sorted(
        m for (m,) in metric_rows if m and m != "average"
    )


def read_llm_leaderboard(
    db: Session,
    project_scope_key: str,
    period: str,
    sort_metric: str,
    limit: int,
    offset: int,
    *,
    min_generation_count: int = 0,
    min_samples_evaluated: int = 0,
) -> Tuple[List[Dict[str, Any]], int, List[str], Optional[datetime]]:
    """Read precomputed leaderboard rows for a single (scope, period).

    Returns (entries, total_models, available_metrics, computed_at) where:
    - entries: pivoted list of {model_id, score, ci_*, samples_*, ..., metrics: {...}}
    - total_models: COUNT(DISTINCT model_id) over the scope (before LIMIT)
    - available_metrics: sorted distinct metric keys (excluding 'average')
    - computed_at: max computed_at across the scope (UI staleness hint)

    `min_generation_count` / `min_samples_evaluated` drop low-sample models
    at SQL level so the precomputed path can honour the same thresholds the
    live aggregator does — without it, the API would have to force live
    aggregation whenever the user enabled the default UI threshold and pay
    a multi-second round trip on every page load.
    """
    total_count_stmt, metrics_stmt, top_stmt, make_detail_stmt = (
        _build_llm_leaderboard_stmts(
            project_scope_key, period, sort_metric, limit, offset,
            min_generation_count, min_samples_evaluated,
        )
    )

    total_models = db.execute(total_count_stmt).scalar() or 0
    available_metrics = _available_metrics_from_rows(db.execute(metrics_stmt).all())
    top_rows = db.execute(top_stmt).scalars().all()

    if not top_rows:
        # If the requested sort_metric has no rows for this scope/period,
        # bail with empty leaderboard rather than re-querying — the caller
        # can fall back to a different metric if needed.
        return [], int(total_models), available_metrics, None

    model_ids = [r.model_id for r in top_rows]
    detail_rows = db.execute(make_detail_stmt(model_ids)).scalars().all()
    ordered, computed_at = _pivot_llm_leaderboard_details(
        detail_rows, model_ids, sort_metric
    )
    return ordered, int(total_models), available_metrics, computed_at


async def read_llm_leaderboard_async(
    db: AsyncSession,
    project_scope_key: str,
    period: str,
    sort_metric: str,
    limit: int,
    offset: int,
    *,
    min_generation_count: int = 0,
    min_samples_evaluated: int = 0,
) -> Tuple[List[Dict[str, Any]], int, List[str], Optional[datetime]]:
    """Async twin of `read_llm_leaderboard` — shares the statement builders.

    Reads scalar columns off LLMLeaderboardScore only (no ORM relationship
    walks), so no eager-loading is required despite running over many rows.
    """
    total_count_stmt, metrics_stmt, top_stmt, make_detail_stmt = (
        _build_llm_leaderboard_stmts(
            project_scope_key, period, sort_metric, limit, offset,
            min_generation_count, min_samples_evaluated,
        )
    )

    total_models = (await db.execute(total_count_stmt)).scalar() or 0
    available_metrics = _available_metrics_from_rows(
        (await db.execute(metrics_stmt)).all()
    )
    top_rows = (await db.execute(top_stmt)).scalars().all()

    if not top_rows:
        return [], int(total_models), available_metrics, None

    model_ids = [r.model_id for r in top_rows]
    detail_rows = (await db.execute(make_detail_stmt(model_ids))).scalars().all()
    ordered, computed_at = _pivot_llm_leaderboard_details(
        detail_rows, model_ids, sort_metric
    )
    return ordered, int(total_models), available_metrics, computed_at


def _build_llm_model_aggregate_stmt(
    model_id: str, project_scope_key: str, period: str
):
    return select(LLMLeaderboardScore).where(
        LLMLeaderboardScore.model_id == model_id,
        LLMLeaderboardScore.project_scope_key == project_scope_key,
        LLMLeaderboardScore.period == period,
    )


def _rollup_llm_model_aggregate(rows) -> Dict[str, Any]:
    """Pure-Python rollup of a model's LLMLeaderboardScore rows into the
    /llm-models/{id} response shape. Shared by both read twins."""
    out: Dict[str, Any] = {
        "metrics": {},
        "evaluation_count": 0,
        "samples_evaluated": 0,
        "generation_count": 0,
        "last_evaluated_at": None,
        "computed_at": None,
    }
    for r in rows:
        if r.metric != "average":
            out["metrics"][r.metric] = {
                "mean": r.score,
                "ci_lower": r.ci_lower,
                "ci_upper": r.ci_upper,
                "count": r.samples_evaluated,
            }
        # The per-model rollup is identical across rows; just take the max.
        out["evaluation_count"] = max(out["evaluation_count"], r.evaluation_count)
        out["samples_evaluated"] = max(out["samples_evaluated"], r.samples_evaluated)
        out["generation_count"] = max(out["generation_count"], r.generation_count)
        if r.last_evaluated_at and (
            out["last_evaluated_at"] is None
            or r.last_evaluated_at > out["last_evaluated_at"]
        ):
            out["last_evaluated_at"] = r.last_evaluated_at
        if r.computed_at and (
            out["computed_at"] is None or r.computed_at > out["computed_at"]
        ):
            out["computed_at"] = r.computed_at
    return out


def read_llm_model_aggregate(
    db: Session, model_id: str, project_scope_key: str, period: str
) -> Dict[str, Any]:
    """Read one model's row set for /llm-models/{model_id}. Returns a dict with
    `metrics` (dict, by metric → {mean, ci_lower, ci_upper, count}),
    plus evaluation_count, samples_evaluated, generation_count, last_evaluated_at.
    """
    rows = db.execute(
        _build_llm_model_aggregate_stmt(model_id, project_scope_key, period)
    ).scalars().all()
    return _rollup_llm_model_aggregate(rows)


async def read_llm_model_aggregate_async(
    db: AsyncSession, model_id: str, project_scope_key: str, period: str
) -> Dict[str, Any]:
    """Async twin of `read_llm_model_aggregate` — single select, pure-Python
    rollup. Reads scalar columns only, so no eager-loading needed."""
    rows = (
        await db.execute(
            _build_llm_model_aggregate_stmt(model_id, project_scope_key, period)
        )
    ).scalars().all()
    return _rollup_llm_model_aggregate(rows)


def live_aggregate_leaderboard(
    db: Session,
    project_ids: Optional[List[str]],
    period: str,
    evaluation_types: Optional[List[str]] = None,
    *,
    aggregation: str = "average",
) -> List[Dict[str, Any]]:
    """Live (uncached) aggregation for filter combos with no precomputed scope.

    Returns the same per-(model, metric) row shape the worker writes. The
    API uses this when project_ids/evaluation_types don't match any
    precomputed scope. The aggregation runs in Postgres and only the
    per-(model, metric) summary rows come back, so API memory stays small
    for the rare uncached query.

    `project_ids=None` means "all projects" (no visibility filter applied
    here; callers must apply visibility themselves before calling).

    The `evaluation_types` filter is applied at two layers: first
    narrows `run_ids` to runs that declared at least one of the requested
    types (cheap optimisation, OR semantics), then `_aggregate_leaderboard_rows`
    drops per-row metrics whose key isn't in the list (correctness — a run
    declaring `[bleu]` may still produce `{bleu, rouge_l, ...}` per
    TaskEvaluation; we now emit only `bleu`).
    """
    run_ids = [row[0] for row in db.execute(
        _build_live_run_ids_stmt(project_ids, period, evaluation_types)
    ).all()]
    if not run_ids:
        return []
    now = datetime.now(timezone.utc)
    return _aggregate_leaderboard_rows(
        db,
        run_ids,
        scope="live",
        period=period,
        computed_at=now,
        aggregation=aggregation,
        evaluation_types=evaluation_types,
    )


def _build_live_run_ids_stmt(
    project_ids: Optional[List[str]],
    period: str,
    evaluation_types: Optional[List[str]],
):
    """Select for the cheap `run_ids` lookup shared by the sync and async
    `live_aggregate_leaderboard`. Pulls completed-run ids narrowed by
    project, period cutoff, and (OR-semantics) declared evaluation types."""
    stmt = select(EvaluationRun.id).where(EvaluationRun.status == "completed")
    if project_ids:
        stmt = stmt.where(EvaluationRun.project_id.in_(project_ids))
    cutoff = _period_cutoff(period)
    if cutoff is not None:
        stmt = stmt.where(EvaluationRun.created_at >= cutoff)
    if evaluation_types:
        # EvaluationRun.evaluation_type_ids is JSON; cast to JSONB on the
        # column side and pass the right-hand side as a typed bind parameter
        # via `literal(..., type_=JSONB)`. SQLAlchemy's JSONB type runs the
        # JSON encoder, so a value containing a `"` or backslash can't break
        # out of the literal — properly parameterised, no injection.
        from sqlalchemy import literal, or_

        col_jsonb = cast(EvaluationRun.evaluation_type_ids, JSONB)
        type_filters = [
            col_jsonb.contains(literal([et], type_=JSONB))
            for et in evaluation_types
        ]
        stmt = stmt.where(or_(*type_filters))
    return stmt


async def live_aggregate_leaderboard_async(
    db: AsyncSession,
    project_ids: Optional[List[str]],
    period: str,
    evaluation_types: Optional[List[str]] = None,
    *,
    aggregation: str = "average",
) -> List[Dict[str, Any]]:
    """Async twin of `live_aggregate_leaderboard`.

    The cheap `run_ids` lookup runs as a clean async select. The heavy part,
    `_aggregate_leaderboard_rows`, is a sync function (it is shared with the
    worker recompute). Per the migration playbook's sanctioned escape hatch
    for sync-coupled heavy paths, it runs inside `run_in_threadpool` with a
    short-lived `SessionLocal()`. The aggregation itself happens in Postgres,
    but the scan can still take seconds, so the API event loop must not
    block on it.

    NOTE: the threadpool opens its OWN sync connection, so it reads
    last-committed data — it does NOT participate in the caller's async
    transaction. That's fine for this read-only aggregation (no writes, and the
    leaderboard always reads committed evaluation data); it is only reached for
    the rare uncached filter combos that have no precomputed scope.
    """
    run_ids = [
        row[0]
        for row in (
            await db.execute(
                _build_live_run_ids_stmt(project_ids, period, evaluation_types)
            )
        ).all()
    ]
    if not run_ids:
        return []
    now = datetime.now(timezone.utc)

    from starlette.concurrency import run_in_threadpool

    from database import SessionLocal

    def _heavy() -> List[Dict[str, Any]]:
        sync_db = SessionLocal()
        try:
            return _aggregate_leaderboard_rows(
                sync_db,
                run_ids,
                scope="live",
                period=period,
                computed_at=now,
                aggregation=aggregation,
                evaluation_types=evaluation_types,
            )
        finally:
            sync_db.close()

    return await run_in_threadpool(_heavy)


# --------------------------------------------------------------------------- #
# One model across projects (model detail view)                               #
# --------------------------------------------------------------------------- #


def _empty_bucket_meta() -> Dict[str, Any]:
    return {
        "evaluation_count": 0,
        "generation_count": 0,
        "samples_evaluated": 0,
        "last_evaluated_at": None,
    }


def aggregate_model_project_rows(
    db: Session, model_id: str, run_ids: List[str]
) -> Dict[str, Dict[str, Any]]:
    """Per-(project, metric) mean + 95% t-CI for ONE model over `run_ids`.

    Same SQL as the leaderboard (`_leaderboard_src_sql` with the model
    filter), bucketed by `evaluation_runs.project_id` instead of
    `generations.model_id`. Only projects with at least one real metric
    bucket appear.

    Returns::

        {project_id: {"metrics": {metric: {"mean", "ci_lower", "ci_upper", "n"}},
                      "evaluation_count", "generation_count",
                      "samples_evaluated", "last_evaluated_at"}}
    """
    if not run_ids:
        return {}
    agg_sql = text(
        _leaderboard_bucket_stats_sql(
            _leaderboard_src_sql("er.project_id", model_filter=True)
        )
    ).bindparams(
        run_ids=run_ids,
        eval_types=None,
        gp_bases=list(GRADE_POINT_LIFT_BASES),
        model_id=model_id,
    )
    buckets = _collect_metric_buckets(db, agg_sql)
    if not buckets:
        return {}
    rollup_sql = text(
        _leaderboard_rollup_sql("er.project_id", model_filter=True)
    ).bindparams(run_ids=run_ids, model_id=model_id)
    meta = _collect_bucket_meta(db, rollup_sql)

    out: Dict[str, Dict[str, Any]] = {}
    for (project_id, metric_key), (n, total, sd) in buckets.items():
        mean = total / n
        ci_lower, ci_upper = confidence_interval_from_stats(mean, sd, n)
        entry = out.setdefault(
            project_id,
            {"metrics": {}, **meta.get(project_id, _empty_bucket_meta())},
        )
        entry["metrics"][metric_key] = {
            "mean": round(mean, 4),
            "ci_lower": ci_lower,
            "ci_upper": ci_upper,
            "n": n,
        }
    return out


async def aggregate_model_project_rows_async(
    db: AsyncSession,
    model_id: str,
    project_ids: List[str],
    period: str,
) -> Dict[str, Dict[str, Any]]:
    """Async entry point for `aggregate_model_project_rows`.

    `project_ids` is the caller's ALREADY access-filtered scope. An empty
    scope returns `{}` immediately: `_build_live_run_ids_stmt` treats an
    empty list as "no project filter", so passing it through would leak
    every run in the database to a user with zero accessible projects.

    Two cheap async queries narrow the heavy scan: the projects where this
    model actually generated anything (`response_generations`, indexed by
    project), then the completed runs of those projects in `period`. The
    aggregation itself runs like `live_aggregate_leaderboard_async`: sync,
    in a threadpool, on its own `SessionLocal()` (reads committed data).
    """
    if not project_ids:
        return {}
    narrowed = [
        row[0]
        for row in (
            await db.execute(
                select(ResponseGeneration.project_id)
                .where(
                    ResponseGeneration.model_id == model_id,
                    ResponseGeneration.project_id.in_(project_ids),
                )
                .distinct()
            )
        ).all()
        if row[0]
    ]
    if not narrowed:
        return {}
    run_ids = [
        row[0]
        for row in (
            await db.execute(_build_live_run_ids_stmt(narrowed, period, None))
        ).all()
    ]
    if not run_ids:
        return {}

    from starlette.concurrency import run_in_threadpool

    from database import SessionLocal

    def _heavy() -> Dict[str, Dict[str, Any]]:
        sync_db = SessionLocal()
        try:
            return aggregate_model_project_rows(sync_db, model_id, run_ids)
        finally:
            sync_db.close()

    return await run_in_threadpool(_heavy)


def scope_key_for_project_ids(project_ids: Optional[List[str]]) -> Optional[str]:
    """Map a request's project_ids filter onto a precomputed scope key.

    Returns:
      'all'         when project_ids is None/empty AND the caller wants every project
                    (the caller has to decide; we just provide the key)
      'public'      not auto-inferable from project_ids alone (caller decides)
      single id     when exactly one project_id is supplied
      None          when no precomputed scope matches — caller must use live SQL
    """
    if not project_ids:
        return None  # caller chooses 'all' or 'public'
    if len(project_ids) == 1:
        return project_ids[0]
    return None
