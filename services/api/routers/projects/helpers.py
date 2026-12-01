"""
Shared helper functions for projects API: project statistics, progress and
the student-visible evaluation rows.

The project access rules (who may see, edit or take part in a project) live
in ``services/project_access.py``.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import case, cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, joinedload

from models import (
    AnalysisRun,
    Generation,
    ResponseGeneration,
)
from project_models import (
    Annotation,
    Project,
    ProjectOrganization,
    Task,
)
from project_schemas import ProjectResponse


# Re-export the noise filter from /shared. Single source of truth lives in
# metric_filters so the API, the worker, and the aggregate-summaries
# refresh job agree on what counts as a "real" metric — historically the
# worker couldn't import this module at all, so the live and precomputed
# paths could silently disagree. See services/shared/metric_filters.py.
from metric_filters import (  # noqa: F401 — re-exported for legacy callers
    _METRIC_EXCLUDED_KEYS,
    _METRIC_NOISE_SUFFIXES,
    _metric_key_is_real,
    is_unreleased_feedback,
    metric_awaits_release,
    metric_key_counts_as_evaluation,
)

logger = logging.getLogger(__name__)


#: The evaluation runs a student sees the result of by their run: the
#: immediate KI grading and the human Korrektur. A row of any other run
#: counts only through its ``grading_origin`` (:func:`student_visible_rows`).
STUDENT_VISIBLE_RUN_MODELS = ("immediate", "human")


def student_visible_rows(rows: List[Any], configs_by_project: Dict[str, Any]) -> List[Any]:
    """The rows of a student's answers the student sees: per cell the
    current grading (``current_scores.pick_current``) among the rows of the
    immediate grading, the human Korrektur, an explicit re-grade, a plain
    batch row its run marked as the gap it filled (``grading_origin``
    ``gap_fill``, decided once when the run finished) and a batch row a
    teacher released (core 2.101). Any other batch row (over a graded
    answer, of another tier or of a research config) never counts; a
    re-grade replaces the grade; a draft waiting for its release is never
    current. Rows of other runs (a teacher's run before 2.101) stay out, and
    the human Korrektur is picked apart from the KI grading.

    ``rows`` carry ``id``, ``project_id``, ``run_model_id``,
    ``grading_origin`` and the cell columns of ``task_evaluations``
    (``task_id``, ``annotation_id``, ``generation_id``, ``field_name``,
    ``evaluation_config_id``, ``metrics``, ``created_at``);
    ``configs_by_project`` maps a project id to its ``evaluation_config``.
    The input order is kept."""
    import current_scores
    from grading_basis import ORIGIN_BATCH, ORIGIN_GAP_FILL, ORIGIN_REGRADE

    groups: Dict[tuple, List[Any]] = {}
    for row in rows:
        if row.run_model_id in STUDENT_VISIBLE_RUN_MODELS or (
            row.grading_origin in (ORIGIN_REGRADE, ORIGIN_GAP_FILL, ORIGIN_BATCH)
            and not current_scores.row_gap_fill_only(row)
        ):
            groups.setdefault((str(row.project_id), row.run_model_id == "human"), []).append(row)
    visible: set = set()
    for (project_id, _human), group in groups.items():
        configs = current_scores.configs_by_id(configs_by_project.get(project_id))
        visible |= current_scores.current_row_ids(group, configs)
    return [row for row in rows if str(row.id) in visible]


def attempt_score_from_metrics(metrics: Any) -> Optional[float]:
    """Unified attempt score (0..1) from a ``TaskEvaluation.metrics`` blob.

    Every metric writer persists the nested-canonical shape
    ``{"<metric_key>": {"value": <0..1>, ...}, ...}`` — falloesung, generic
    llm_judge and korrektur rows alike; no writer produces a top-level
    ``"value"`` key. A top-level ``"value"`` is still honored first so a
    future flat writer keeps working. A row normally carries exactly one
    real metric; if several are present the largest non-null value wins
    (order-independent). Returns ``None`` for rows without a usable score
    (e.g. judge-error rows, where ``value`` is null) and for a result that
    awaits its release (an unreleased feedback-only draft, a re-graded row
    the teacher has not released), whose note is not the student's yet.
    """
    if not isinstance(metrics, dict):
        return None
    top = metrics.get("value")
    if isinstance(top, (int, float)) and not isinstance(top, bool):
        return float(top)
    best: Optional[float] = None
    for key, sub in metrics.items():
        if not _metric_key_is_real(key) or not isinstance(sub, dict):
            continue
        if metric_awaits_release(metrics, key):
            continue
        value = sub.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            best = float(value) if best is None else max(best, float(value))
    return best


def attempt_grade_points_from_metrics(metrics: Any) -> Optional[float]:
    """Notenpunkte (0..18) of an attempt row, when its writer produced them.

    Lifted from ``metrics[<metric>].details.grade_points`` (falloesung,
    korrektur and rubric writers) or the flat ``<metric>_grade_points``
    sibling (bulk judge rows); ``None`` for rows without a grade so callers
    fall back to their own conversion.
    """
    if not isinstance(metrics, dict):
        return None
    for key, sub in metrics.items():
        if not _metric_key_is_real(key) or metric_awaits_release(metrics, key):
            continue
        candidates = []
        if isinstance(sub, dict) and isinstance(sub.get("details"), dict):
            candidates.append(sub["details"].get("grade_points"))
        candidates.append(metrics.get(f"{key}_grade_points"))
        for value in candidates:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
    return None


def _generation_models_count(project: Project) -> int:
    selected = (project.generation_config or {}).get("selected_configuration") or {}
    models = selected.get("models") or []
    return len(models)


def _evaluation_methods_count(project: Project) -> int:
    """Number of distinct evaluation methods configured on the project.

    Counts entries in evaluation_config.evaluation_configs (new shape, one
    entry per field × method) and falls back to selected_methods (legacy
    per-field map).
    """
    eval_cfg = project.evaluation_config or {}
    new_shape = eval_cfg.get("evaluation_configs") or []
    if new_shape:
        return len(new_shape)
    legacy = eval_cfg.get("selected_methods") or {}
    return len(legacy)


def _mix_progress(parts: List[tuple]) -> float:
    """parts = [(completed, expected), ...] across stages. Stages with
    expected == 0 are ignored so the bar isn't permanently stuck at 0 when
    a stage is enabled but hasn't been configured yet."""
    relevant = [(c, e) for (c, e) in parts if e > 0]
    if not relevant:
        return 0.0
    completed_sum = sum(c for c, _ in relevant)
    expected_sum = sum(e for _, e in relevant)
    return min(100.0, (completed_sum / expected_sum) * 100)


def _progress_parts(
    project: Optional[Project],
    response: ProjectResponse,
    completed_generations: int,
) -> List[tuple]:
    """Per-stage (completed, expected) tuples gated on enable_* flags.

    Stages with expected == 0 (e.g. evaluation enabled but no eval methods
    configured yet) are still returned; _mix_progress skips them so the
    progress bar isn't pinned at 0 forever for half-configured projects.
    """
    if project is None:
        return []

    parts: List[tuple] = []

    if getattr(project, "enable_annotation", True):
        parts.append((response.completed_tasks_count, response.task_count))

    gen_models = _generation_models_count(project)
    if getattr(project, "enable_generation", True):
        # One ResponseGeneration is expected per (task × configured model).
        parts.append((completed_generations, response.task_count * gen_models))

    if getattr(project, "enable_evaluation", True):
        # One EvaluationRun is expected per (configured model × configured
        # eval method). Cap the completed count at expected so a
        # mis-tracked re-run can't push progress over 100 %.
        eval_methods = _evaluation_methods_count(project)
        expected_eval = gen_models * eval_methods
        completed_eval = (
            min(response.evaluations_completed_count, expected_eval)
            if expected_eval > 0
            else 0
        )
        parts.append((completed_eval, expected_eval))

    return parts


def build_select_analysis_counts(project_ids: List[str]):
    """Completed analysis runs per project of ``project_ids``: one grouped
    count over ``ix_analysis_runs_project_created``.

    The count of a project includes its runs that read further projects,
    also when a viewer may not open such a run: the number reveals only
    that a run exists, never its estimates. Pending, running and failed runs
    are not counted, like the evaluation count reads completed runs only.
    """
    return (
        select(AnalysisRun.project_id, func.count(AnalysisRun.id))
        .where(
            AnalysisRun.project_id.in_(project_ids),
            AnalysisRun.status == "completed",
        )
        .group_by(AnalysisRun.project_id)
    )


def count_analysis_runs_by_project(db: Session, project_ids: List[str]) -> Dict[str, int]:
    """``{project_id: completed analysis runs}`` for every id of
    ``project_ids`` (0 for a project without one)."""
    counts = {pid: 0 for pid in project_ids}
    if project_ids:
        for pid, n in db.execute(build_select_analysis_counts(project_ids)).all():
            counts[pid] = int(n or 0)
    return counts


async def count_analysis_runs_by_project_async(
    db: AsyncSession, project_ids: List[str]
) -> Dict[str, int]:
    """Async equivalent of :func:`count_analysis_runs_by_project`."""
    counts = {pid: 0 for pid in project_ids}
    if project_ids:
        rows = (await db.execute(build_select_analysis_counts(project_ids))).all()
        for pid, n in rows:
            counts[pid] = int(n or 0)
    return counts


def apply_mixed_progress(
    project: Project,
    response: ProjectResponse,
    completed_generations: int,
) -> None:
    """Set response.progress_percentage to the per-stage mix gated on enable_* flags.

    Shared by `calculate_project_stats` (single-project path) and the
    batch path in list_projects so both produce identical numbers.
    """
    response.progress_percentage = _mix_progress(
        _progress_parts(project, response, completed_generations)
    )


def calculate_project_stats(
    db: Session,
    project_id: str,
    response: ProjectResponse,
    project: Optional[Project] = None,
) -> None:
    """Calculate and set project statistics on a response object.

    Progress is a weighted mix across the enable_annotation / enable_generation
    / enable_evaluation stages: sum(completed) / sum(expected) across stages
    that are both enabled and have nonzero expected work. A project with only
    annotation enabled (the historical default) behaves identically to before.

    NOTE: For batch operations (e.g., list_projects), use calculate_project_stats_batch
    instead to avoid N+1 query problem.
    """

    if project is None:
        project = db.query(Project).filter(Project.id == project_id).first()

    response.task_count = db.query(Task).filter(Task.project_id == project_id).count()
    # Count annotations that aren't cancelled
    response.annotation_count = (
        db.query(Annotation)
        .filter(Annotation.project_id == project_id, Annotation.was_cancelled == False)  # noqa: E712
        .count()
    )
    response.completed_tasks_count = (
        db.query(Task).filter(Task.project_id == project_id, Task.is_labeled == True).count()  # noqa: E712
    )

    # Generation completion (tasks × models) — mirrors the logic in
    # calculate_generation_stats but the count is needed here too so the
    # progress mix has a numerator for the generation stage.
    completed_generations = 0
    gen_models = _generation_models_count(project) if project is not None else 0
    if response.task_count > 0 and gen_models > 0:
        completed_generations = (
            db.query(ResponseGeneration)
            .join(Task, ResponseGeneration.task_id == Task.id)
            .filter(
                Task.project_id == project_id,
                ResponseGeneration.status == "completed",
            )
            .count()
        )

    # Evaluation tallies — count distinct (subject, evaluation config, metric)
    # cells that have at least one scored row in a completed run. Matches the
    # user's intuition of "how many of my answers have been evaluated on how
    # many metrics"; the old job-count masked partial coverage (a 1-job run
    # scoring 314 of 500 subjects looked identical to a fully-scored run).
    #
    # Reads from the precomputed `project_summaries.evaluation_pairs_count`
    # (refreshed by the `recompute_aggregates` Celery task hourly). Falls
    # back to the same statement the refresh uses when no precomputed row
    # exists — brand-new projects shouldn't render zero before the next
    # refresh.
    from aggregate_summaries import read_project_summary

    summary = read_project_summary(db, project_id, period="overall")
    if response.task_count == 0:
        # No tasks -> no evaluable pairs. Guards against a stale precomputed
        # summary claiming evaluations after the last task was deleted (the
        # summary only refreshes hourly / on mutation endpoints).
        response.evaluation_count = 0
    elif summary is not None:
        response.evaluation_count = int(summary.evaluation_pairs_count or 0)
    else:
        from aggregate_summaries import count_eval_pairs_by_project

        response.evaluation_count = count_eval_pairs_by_project(db, [project_id])[
            project_id
        ]
    response.evaluations_completed_count = response.evaluation_count
    # Analysis runs belong to variant_experiments (core 2.75): off, the
    # count is not taken and stays at 0 (the page hides the row).
    from feature_flags.registry import VARIANT_EXPERIMENTS
    from feature_flags.scope import scoped_flag

    if scoped_flag(VARIANT_EXPERIMENTS):
        response.analysis_count = count_analysis_runs_by_project(db, [project_id])[project_id]

    # Mirror to the legacy aliases so frontends reading either name see the
    # same value (the labeling page reads num_tasks for the "Task X of Y"
    # progress counter).
    response.num_tasks = response.task_count
    response.num_annotations = response.annotation_count

    apply_mixed_progress(project, response, completed_generations)


def _build_select_task_count(project_id: str):
    return select(func.count()).select_from(Task).where(Task.project_id == project_id)


def _build_select_annotation_count(project_id: str):
    return (
        select(func.count())
        .select_from(Annotation)
        .where(
            Annotation.project_id == project_id,
            Annotation.was_cancelled == False,  # noqa: E712
        )
    )


def _build_select_completed_task_count(project_id: str):
    return (
        select(func.count())
        .select_from(Task)
        .where(Task.project_id == project_id, Task.is_labeled == True)  # noqa: E712
    )


def _build_select_completed_generations(project_id: str):
    return (
        select(func.count())
        .select_from(ResponseGeneration)
        .join(Task, ResponseGeneration.task_id == Task.id)
        .where(
            Task.project_id == project_id,
            ResponseGeneration.status == "completed",
        )
    )


def _build_select_project_summary(project_id: str, period: str = "overall"):
    from models import ProjectSummary

    return select(ProjectSummary).where(
        ProjectSummary.project_id == project_id,
        ProjectSummary.period == period,
    )


async def calculate_project_stats_async(
    db: AsyncSession,
    project_id: str,
    response: ProjectResponse,
    project: Optional[Project] = None,
) -> None:
    """Async equivalent of :func:`calculate_project_stats`.

    Mirrors the sync logic exactly: per-stage counts + precomputed-summary
    read with a live fallback for brand-new projects. The summary read is
    inlined (rather than calling ``read_project_summary``) because that
    helper lives in /shared on the sync API.
    """
    if project is None:
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()

    response.task_count = (
        await db.execute(_build_select_task_count(project_id))
    ).scalar() or 0
    response.annotation_count = (
        await db.execute(_build_select_annotation_count(project_id))
    ).scalar() or 0
    response.completed_tasks_count = (
        await db.execute(_build_select_completed_task_count(project_id))
    ).scalar() or 0

    completed_generations = 0
    gen_models = _generation_models_count(project) if project is not None else 0
    if response.task_count > 0 and gen_models > 0:
        completed_generations = (
            await db.execute(_build_select_completed_generations(project_id))
        ).scalar() or 0

    summary = (
        await db.execute(_build_select_project_summary(project_id))
    ).scalar_one_or_none()
    if response.task_count == 0:
        # Mirrors the sync guard: a stale summary must not claim evaluations
        # for a project whose last task was just deleted.
        response.evaluation_count = 0
    elif summary is not None:
        response.evaluation_count = int(summary.evaluation_pairs_count or 0)
    else:
        from aggregate_summaries import count_eval_pairs_by_project_async

        response.evaluation_count = (
            await count_eval_pairs_by_project_async(db, [project_id])
        )[project_id]
    response.evaluations_completed_count = response.evaluation_count
    # Analysis runs belong to variant_experiments (core 2.75): off, the
    # count is not taken and stays at 0 (the page hides the row).
    from feature_flags.deps import context_flag_on
    from feature_flags.registry import VARIANT_EXPERIMENTS

    if await context_flag_on(db, VARIANT_EXPERIMENTS):
        response.analysis_count = (
            await count_analysis_runs_by_project_async(db, [project_id])
        )[project_id]

    response.num_tasks = response.task_count
    response.num_annotations = response.annotation_count

    apply_mixed_progress(project, response, completed_generations)


def calculate_project_stats_batch(db: Session, project_ids: List[str]) -> Dict[str, Dict[str, int]]:
    """Calculate project statistics for multiple projects.

    Reads from the precomputed `project_summaries` table (period='overall',
    refreshed by the `recompute_aggregates` Celery task) so the common case
    is one indexed lookup keyed by `project_id IN (...)`. For brand-new
    projects that don't have a summary row yet (created between beat runs),
    falls back to live aggregation queries scoped to *only* those missing
    ids — the established 99% of the list pays nothing.

    Returns: Dict mapping project_id to stats dict with keys
    `task_count`, `completed_tasks_count`, `annotation_count`,
    `evaluation_count`, `evaluations_completed_count`. The list adds
    `analysis_count` on its own async session
    (:func:`count_analysis_runs_by_project_async`, one grouped count).
    """
    from models import ProjectSummary
    from sqlalchemy import select as sa_select

    if not project_ids:
        return {}

    # Read all four counters from the precomputed table in one indexed query.
    summary_rows = db.execute(
        sa_select(
            ProjectSummary.project_id,
            ProjectSummary.total_tasks,
            ProjectSummary.labeled_tasks,
            ProjectSummary.annotations_count,
            ProjectSummary.evaluation_pairs_count,
        ).where(
            ProjectSummary.project_id.in_(project_ids),
            ProjectSummary.period == "overall",
        )
    ).all()

    stats_map: Dict[str, Dict[str, int]] = {}
    for pid, total, labeled, ann, eval_pairs in summary_rows:
        stats_map[pid] = {
            'task_count': int(total or 0),
            'completed_tasks_count': int(labeled or 0),
            'annotation_count': int(ann or 0),
            'evaluation_count': int(eval_pairs or 0),
            'evaluations_completed_count': int(eval_pairs or 0),
        }

    missing_summary_ids = [pid for pid in project_ids if pid not in stats_map]
    if missing_summary_ids:
        for pid in missing_summary_ids:
            stats_map[pid] = {
                'task_count': 0,
                'completed_tasks_count': 0,
                'annotation_count': 0,
                'evaluation_count': 0,
                'evaluations_completed_count': 0,
            }

        task_stats = (
            db.query(
                Task.project_id,
                func.count(Task.id).label('task_count'),
                func.sum(case((Task.is_labeled == True, 1), else_=0)).label(  # noqa: E712
                    'completed_tasks_count'
                ),
            )
            .filter(Task.project_id.in_(missing_summary_ids))
            .group_by(Task.project_id)
            .all()
        )
        for stat in task_stats:
            stats_map[stat.project_id]['task_count'] = stat.task_count or 0
            stats_map[stat.project_id]['completed_tasks_count'] = (
                stat.completed_tasks_count or 0
            )

        # Match the worker's filter (services/aggregate_summaries._compute_project_summary)
        # so freshly-created projects display the same number both before and
        # after the next recompute_aggregates cycle.
        annotation_stats = (
            db.query(
                Annotation.project_id, func.count(Annotation.id).label('annotation_count')
            )
            .filter(
                Annotation.project_id.in_(missing_summary_ids),
                Annotation.was_cancelled == False,  # noqa: E712
                Annotation.result != None,  # noqa: E711
                func.jsonb_array_length(cast(Annotation.result, JSONB)) > 0,
            )
            .group_by(Annotation.project_id)
            .all()
        )
        for stat in annotation_stats:
            stats_map[stat.project_id]['annotation_count'] = stat.annotation_count or 0

        from aggregate_summaries import count_eval_pairs_by_project

        for pid, count in count_eval_pairs_by_project(db, missing_summary_ids).items():
            stats_map[pid]['evaluation_count'] = count
            stats_map[pid]['evaluations_completed_count'] = count

    return stats_map


def calculate_generation_stats(db: Session, project: Project, response: ProjectResponse) -> None:
    """Calculate and set generation-related statistics for the /generation page"""

    # 1. Check if project has generation_config with prompt structures (Issue #762)
    generation_config = project.generation_config or {}
    prompt_structures = generation_config.get("prompt_structures", {})
    response.generation_config_ready = bool(prompt_structures)

    # For backward compatibility, generation_prompts_ready now checks prompt structures
    response.generation_prompts_ready = bool(prompt_structures)

    # 2. Total Generation rows for this project — feeds the Statistiken
    # "Generations" tile on the project detail page (rendered conditionally
    # when > 0).
    response.generation_count = (
        db.query(func.count(Generation.id))
        .join(Task, Generation.task_id == Task.id)
        .filter(Task.project_id == project.id)
        .scalar()
    ) or 0

    # 3. Count configured models in generation_config (single source of truth)
    response.generation_models_count = 0
    if (
        project.generation_config
        and project.generation_config.get('selected_configuration')
        and project.generation_config['selected_configuration'].get('models')
    ):
        response.generation_models_count = len(
            project.generation_config['selected_configuration']['models']
        )

    # 4. Check if generation is complete for all tasks and all models
    response.generation_completed = False
    if response.task_count > 0 and response.generation_models_count > 0:
        # Get all task IDs for this project
        project_task_ids = [
            task.id for task in db.query(Task.id).filter(Task.project_id == project.id).all()
        ]

        if project_task_ids:
            # Count completed generations for tasks in this project
            completed_generations = (
                db.query(ResponseGeneration)
                .filter(
                    ResponseGeneration.task_id.in_(project_task_ids),
                    ResponseGeneration.status == 'completed',
                )
                .count()
            )

            expected_generations = response.task_count * response.generation_models_count
            response.generation_completed = completed_generations >= expected_generations


async def calculate_generation_stats_async(
    db: AsyncSession, project: Project, response: ProjectResponse
) -> None:
    """Async equivalent of :func:`calculate_generation_stats`."""
    generation_config = project.generation_config or {}
    prompt_structures = generation_config.get("prompt_structures", {})
    response.generation_config_ready = bool(prompt_structures)
    response.generation_prompts_ready = bool(prompt_structures)

    response.generation_count = (
        await db.execute(
            select(func.count(Generation.id))
            .join(Task, Generation.task_id == Task.id)
            .where(Task.project_id == project.id)
        )
    ).scalar() or 0

    response.generation_models_count = 0
    if (
        project.generation_config
        and project.generation_config.get('selected_configuration')
        and project.generation_config['selected_configuration'].get('models')
    ):
        response.generation_models_count = len(
            project.generation_config['selected_configuration']['models']
        )

    response.generation_completed = False
    if response.task_count > 0 and response.generation_models_count > 0:
        task_id_result = await db.execute(
            select(Task.id).where(Task.project_id == project.id)
        )
        project_task_ids = [row[0] for row in task_id_result.all()]

        if project_task_ids:
            completed_generations = (
                await db.execute(
                    select(func.count())
                    .select_from(ResponseGeneration)
                    .where(
                        ResponseGeneration.task_id.in_(project_task_ids),
                        ResponseGeneration.status == 'completed',
                    )
                )
            ).scalar() or 0

            expected_generations = response.task_count * response.generation_models_count
            response.generation_completed = completed_generations >= expected_generations


def calculate_generation_stats_batch(
    db: Session, projects: List[Project]
) -> Dict[str, Dict[str, int]]:
    """Batch generation stats for many projects.

    Reads from `project_summaries` (period='overall') for every project that
    has a summary row; falls back to the original two grouped queries only
    for projects the worker hasn't summarized yet. After Phase 6.2 the
    summary table carries both the total Generation count and the
    status='completed' ResponseGeneration count, so the dashboard pays
    nothing on the established 99 % of projects.

    Returns: project_id -> {generation_count, completed_generations}.
    Caller still computes config_ready / prompts_ready / models_count /
    completed in-process from each Project's generation_config (no DB hit).
    """
    from models import ProjectSummary
    from sqlalchemy import select as sa_select

    if not projects:
        return {}

    project_ids = [p.id for p in projects]

    out: Dict[str, Dict[str, int]] = {}

    # Step 1: read from the precomputed summary in one indexed query.
    summary_rows = db.execute(
        sa_select(
            ProjectSummary.project_id,
            ProjectSummary.generations_count,
            ProjectSummary.completed_response_generations_count,
        ).where(
            ProjectSummary.project_id.in_(project_ids),
            ProjectSummary.period == "overall",
        )
    ).all()
    for pid, gen_c, completed_c in summary_rows:
        out[pid] = {
            "generation_count": int(gen_c or 0),
            "completed_generations": int(completed_c or 0),
        }

    # Step 2: live fallback only for projects without a summary row yet.
    missing_summary_ids = [pid for pid in project_ids if pid not in out]
    for pid in missing_summary_ids:
        out[pid] = {"generation_count": 0, "completed_generations": 0}
    if not missing_summary_ids:
        return out

    # Query 1: total Generation rows per missing project
    gen_counts = (
        db.query(Task.project_id, func.count(Generation.id).label("c"))
        .join(Generation, Generation.task_id == Task.id)
        .filter(Task.project_id.in_(missing_summary_ids))
        .group_by(Task.project_id)
        .all()
    )

    # Query 2: completed ResponseGeneration rows per missing project
    completed_counts = (
        db.query(Task.project_id, func.count(ResponseGeneration.id).label("c"))
        .join(ResponseGeneration, ResponseGeneration.task_id == Task.id)
        .filter(
            Task.project_id.in_(missing_summary_ids),
            ResponseGeneration.status == "completed",
        )
        .group_by(Task.project_id)
        .all()
    )

    for row in gen_counts:
        out[row.project_id]["generation_count"] = row.c or 0
    for row in completed_counts:
        out[row.project_id]["completed_generations"] = row.c or 0
    return out


def apply_generation_stats(
    project: Project, response: ProjectResponse, batch_stats: Dict[str, int]
) -> None:
    """In-process variant of calculate_generation_stats: fills the same fields
    on `response` using pre-fetched per-project counts (no DB query)."""
    generation_config = project.generation_config or {}
    prompt_structures = generation_config.get("prompt_structures", {})
    response.generation_config_ready = bool(prompt_structures)
    response.generation_prompts_ready = bool(prompt_structures)
    response.generation_count = int(batch_stats.get("generation_count", 0))

    response.generation_models_count = 0
    selected = (project.generation_config or {}).get("selected_configuration") or {}
    if selected.get("models"):
        response.generation_models_count = len(selected["models"])

    response.generation_completed = False
    if response.task_count > 0 and response.generation_models_count > 0:
        expected = response.task_count * response.generation_models_count
        response.generation_completed = (
            batch_stats.get("completed_generations", 0) >= expected
        )


# The project access rules live in services/project_access.py. These names
# stay importable from here for the extended overlay until it imports them
# from there (pinned in tests/contracts/overlay_imports.json; exam_open_block
# for its tests).
from services.project_access import (  # noqa: E402,F401  (overlay compatibility)
    EXAM_NOT_READY_CODE,
    TIER_ATTEMPTED,
    build_select_org_exam_participant as _build_select_org_exam_participant,
    protected_lti_org_ids_async as _lti_protected_org_ids_async,
    can_read_all_task_content,
    check_project_accessible,
    check_project_accessible_async,
    check_project_write_access,
    check_task_assigned_to_user,
    check_task_assigned_to_user_async,
    check_user_can_edit_project,
    check_user_can_edit_project_async,
    check_user_can_edit_task_data_async,
    check_user_can_manage_shares_async,
    enforce_project_read_window,
    enforce_project_read_window_async,
    enforce_project_write_window,
    enforce_project_write_window_async,
    enforce_seb,
    enforce_seb_async,
    exam_open_block,
    get_effective_project_role,
    get_lti_staff_project_ids_async,
    get_project_access_tier,
    get_project_access_tier_async,
    get_soft_deletable_project_ids_async,
    get_student_read_access,
    require_write_tier,
    seb_request_allowed_async,
    tier_allows_writes,
)
from project_window import project_writes_allowed  # noqa: E402,F401  (overlay compatibility)


def _format_project_organizations(project_orgs) -> List[Dict[str, Any]]:
    """Pure shaping shared by the sync/async org-list helpers."""
    return [
        {
            "id": po.organization.id,
            "name": po.organization.name,
        }
        for po in project_orgs
        if po.organization  # Filter out any with missing organization references
    ]


def get_project_organizations(db: Session, project_id: str) -> List[Dict[str, Any]]:
    """Get all organizations assigned to a project"""
    project_orgs = (
        db.query(ProjectOrganization)
        .options(joinedload(ProjectOrganization.organization))
        .filter(ProjectOrganization.project_id == project_id)
        .all()
    )

    return _format_project_organizations(project_orgs)


async def get_project_organizations_async(
    db: AsyncSession, project_id: str
) -> List[Dict[str, Any]]:
    """Async equivalent of :func:`get_project_organizations`."""
    result = await db.execute(
        select(ProjectOrganization)
        .options(joinedload(ProjectOrganization.organization))
        .where(ProjectOrganization.project_id == project_id)
    )
    return _format_project_organizations(result.scalars().unique().all())


def require_org_key_own_organization(request, organization_id) -> None:
    """A project created with an organization access key (POST
    /api/projects, a create-new full import) must name that key's
    organization as ``organization_id`` (optionally with one of its groups).

    The project would otherwise become the private or public project of the
    key's service account, which is deactivated when the key is revoked,
    leaving a project only superadmins can edit. Personal keys and browser
    sessions are not affected: their projects belong to a person. 400
    ``organization_required`` naming the expected organization otherwise.
    """
    from auth_module.principal import get_principal

    principal = get_principal(request)
    if principal is None or not principal.is_api_key or not principal.organization_id:
        return
    key_org = str(principal.organization_id)
    if organization_id is None or str(organization_id) != key_org:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "organization_required",
                "message": (
                    "An organization access key must create projects in its "
                    f"own organization: set organization_id to {key_org} "
                    "(and organization_group_id to one of its groups if needed)"
                ),
            },
        )
