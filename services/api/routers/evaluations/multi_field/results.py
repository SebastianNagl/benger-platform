"""Evaluation results read endpoints plus the `_resolve_scope_block`
helper.

`_resolve_scope_block` lives here (not in `_common`) because only
`get_evaluation_run_results` calls it; co-locating keeps
`patch("routers.evaluations.multi_field.results.<name>")` reaching both.
"""
from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)

# NOTE: the star import above is this package's OWN `multi_field/_common`, which
# does NOT export the score-coercion helper. Import it explicitly from the
# results package (same source `models_methods` uses) so the aggregate-score
# calc below can coerce both bare-float and {value,…} metric shapes.
from evaluation_run_models import (  # noqa: E402
    run_evaluated_model_ids,
    run_judge_model_ids,
    without_moverscore_corpora,
)
from case_facts import GRADINGS_WITHOUT_FACTS_KEY  # noqa: E402
from metric_values import run_metric_scores  # noqa: E402
from routers.evaluations.helpers import run_cells_completed, run_cells_total  # noqa: E402
from routers.evaluations.results._common import _coerce_metric_value  # noqa: E402,F401
from services.evaluation.human_eval_runs import (  # noqa: E402
    FEEDBACK_ONLY_HUMAN_METRICS,
    HUMAN_GRADED_METRICS,
)

# Evaluation-type tags (``eval_metadata.evaluation_type``) both read endpoints
# accept: legacy "multi_field", standard "evaluation"/"llm_judge", "immediate"
# (per-task annotation evals the run page opens straight from /runs), and the
# human-graded singletons (e.g. "korrektur_falloesung") which run forever as
# the destination for corrector submissions — see
# services.evaluation.human_eval_runs. A feedback-only human run (peer
# review) holds no scores and is not a result run.
ACCEPTED_EVAL_RUN_TYPES = frozenset({
    "multi_field", "evaluation", "llm_judge", "immediate",
    *(HUMAN_GRADED_METRICS - FEEDBACK_ONLY_HUMAN_METRICS),
})


async def _model_name(db: AsyncSession, model_id) -> Optional[str]:
    if not isinstance(model_id, str) or not model_id:
        return None
    from models import LLMModel

    return (
        await db.execute(select(LLMModel.name).where(LLMModel.id == model_id))
    ).scalar_one_or_none()


async def _sample_outcomes(db: AsyncSession, evaluation) -> Dict[str, Any]:
    """How the run's samples ended: ``passed`` and ``failed`` are graded rows,
    ``errored`` rows with an error (a judge answer cut off at its budget, a
    failed call, an ungradeable pair) that hold no grade. ``pass_rate`` is
    over the graded rows only (None when nothing was graded), so a crashed
    judge never reads as a failed student.

    Counted from the rows: the run's stored counters
    (``eval_metadata.samples_passed/failed``) counted an error row as failed.
    A run without rows falls back to those counters.
    """
    from models import TaskEvaluation
    from sqlalchemy import and_, func, or_

    errored_row = or_(
        TaskEvaluation.error_type.isnot(None),
        TaskEvaluation.error_message.isnot(None),
    )
    total, errored, passed, failed = (
        await db.execute(
            select(
                func.count(TaskEvaluation.id),
                func.count(TaskEvaluation.id).filter(errored_row),
                func.count(TaskEvaluation.id).filter(
                    and_(~errored_row, TaskEvaluation.passed.is_(True))
                ),
                # A row without a pass rule (passed NULL) is neither.
                func.count(TaskEvaluation.id).filter(
                    and_(~errored_row, TaskEvaluation.passed.is_(False))
                ),
            ).where(TaskEvaluation.evaluation_id == evaluation.id)
        )
    ).one()
    if total == 0:
        meta = evaluation.eval_metadata or {}
        passed = int(meta.get("samples_passed") or 0)
        errored = int(meta.get("samples_errored") or 0)
        failed = max(0, int(meta.get("samples_failed") or 0) - errored)
    graded = passed + failed
    return {
        "passed": passed,
        "failed": failed,
        "errored": errored,
        "pass_rate": passed / graded if graded else None,
    }


async def _has_sample_rows(db: AsyncSession, evaluation) -> bool:
    """Whether the run has result rows. Runs before the cell sub-tasks set
    ``has_sample_results`` (and runs imported from such exports) keep the flag
    false although their rows exist, and the run page then showed none of
    them."""
    from models import TaskEvaluation

    return (
        await db.execute(
            select(TaskEvaluation.id).where(TaskEvaluation.evaluation_id == evaluation.id).limit(1)
        )
    ).first() is not None


async def _evaluated_models(db: AsyncSession, model_id, eval_metadata) -> List[Dict[str, Any]]:
    """The models a run graded with their names here (``name`` None for a
    model this instance does not list)."""
    ids = run_evaluated_model_ids(
        model_id if isinstance(model_id, str) else None,
        eval_metadata if isinstance(eval_metadata, dict) else None,
    )
    if not ids:
        return []
    from models import LLMModel

    names = dict(
        (await db.execute(select(LLMModel.id, LLMModel.name).where(LLMModel.id.in_(ids)))).all()
    )
    return [{"id": m, "name": names.get(m)} for m in ids]


async def _run_model_names(db: AsyncSession, model_id, eval_metadata) -> Dict[str, str]:
    """Names here of a run's graded and judge models, by id, the lookup the
    run list makes (``model_names``). A custom judge's id is a random
    custom-<uuid> that stored config names may still carry."""
    if not isinstance(eval_metadata, dict):
        return {}
    ids = [
        *run_evaluated_model_ids(model_id if isinstance(model_id, str) else None, eval_metadata),
        *run_judge_model_ids(eval_metadata),
    ]
    for entries in (eval_metadata.get("judges_by_config") or {}).values():
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict):
                ids.append(entry.get("judge_model_id"))
    wanted = {m for m in ids if isinstance(m, str) and m}
    if not wanted:
        return {}
    from models import LLMModel

    rows = (
        await db.execute(select(LLMModel.id, LLMModel.name).where(LLMModel.id.in_(wanted)))
    ).all()
    return {mid: name for mid, name in rows if name}


async def _resolve_scope_block(
    db: AsyncSession,
    eval_metadata: Optional[Dict[str, Any]],
    viewer=None,
    project_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Surface the scope filters that the run was dispatched with so the
    frontend detail view can render a "Scoped to: …" line. Resolves
    `annotator_user_ids` to display names via the same pseudonym rule
    used by /evaluated-models. Returns None when no scope filter was
    active (the common full-sweep case)."""
    if not eval_metadata:
        return None
    task_ids = eval_metadata.get("task_ids") or []
    model_ids = eval_metadata.get("model_ids") or []
    annotator_user_ids = eval_metadata.get("annotator_user_ids") or []
    if not (task_ids or model_ids or annotator_user_ids):
        return None

    annotators: List[Dict[str, str]] = []
    if annotator_user_ids:
        from models import User as DBUser

        rows = (
            await db.execute(
                select(DBUser.id, DBUser.username, DBUser.name, DBUser.pseudonym, DBUser.use_pseudonym)
                .where(DBUser.id.in_(annotator_user_ids))
            )
        ).all()
        # Preserve the request order so the UI list matches what the user
        # saw in the modal at dispatch time.
        by_id = {row.id: row for row in rows}
        # Admins whose real-name switch covers an annotator see the name.
        from services.member_privacy import real_name_access

        switch = await real_name_access(db, viewer, by_id, project_id=project_id)
        for uid in annotator_user_ids:
            row = by_id.get(uid)
            if row is None:
                annotators.append({"user_id": uid, "display": uid[:8]})
                continue
            display = row.pseudonym if (row.use_pseudonym and row.pseudonym) else (row.name or row.username)
            real = row.name or row.username
            if switch.reveals(uid) and real and real != display:
                annotators.append(
                    {"user_id": uid, "display": real, "real_name_via_admin_setting": True}
                )
                continue
            annotators.append({"user_id": uid, "display": display})

    return {
        "task_ids": list(task_ids) if task_ids else [],
        "model_ids": list(model_ids) if model_ids else [],
        "annotators": annotators,
    }



@router.get("/run/results/project/{project_id}")
async def get_project_evaluation_results(
    project_id: str,
    latest_only: bool = Query(True, description="Return only the most recent evaluation"),
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get evaluation results for a project.

    Args:
        project_id: The project ID to get results for
        latest_only: If True (default), return only the most recent evaluation.
                     If False, return all historical evaluation runs.

    Returns evaluation runs grouped by evaluation config with status and scores.
    """
    try:
        from models import TaskEvaluation

        # Verify project exists
        project_result = await db.execute(select(Project).where(Project.id == project_id))
        project = project_result.scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        # Check access permissions
        if not await auth_service.check_project_access_async(
            current_user, project, Permission.PROJECT_VIEW, db
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to view evaluations for this project",
            )

        # Get all evaluations for this project
        # Note: We identify evaluations by eval_metadata["evaluation_type"]
        # since model_id now contains the actual LLM model used
        all_evaluations = (
            (
                await db.execute(
                    select(DBEvaluationRun)
                    .where(DBEvaluationRun.project_id == project_id)
                    .order_by(DBEvaluationRun.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

        # Filter for evaluation runs by checking eval_metadata (see
        # ACCEPTED_EVAL_RUN_TYPES for the accepted tags).
        evaluations = [
            e
            for e in all_evaluations
            if (e.eval_metadata or {}).get("evaluation_type") in ACCEPTED_EVAL_RUN_TYPES
        ]

        # If latest_only=True, only return the most recent evaluation
        if latest_only and evaluations:
            evaluations = [evaluations[0]]

        results = []
        for evaluation in evaluations:
            # Parse metrics by field combination
            parsed_results = {}
            for key, value in run_metric_scores(evaluation.metrics).items():
                # Key format: config_id|pred_field|ref_field|metric_name
                # Pred_field may contain : (e.g., human:loesung), so | is the structural separator
                parts = key.split("|")
                if len(parts) >= 4:
                    config_id = parts[0]
                    pred_field = parts[1]
                    ref_field = parts[2]
                    metric_name = "|".join(parts[3:])
                elif len(parts) == 2:
                    # Immediate / human-graded run-level shape: "pred_field|metric"
                    # (no config_id, no ref_field). pred_field itself may contain
                    # ':' (e.g. "human:loesung"). Without this branch the score is
                    # dropped and the config card / headline render N/A even though
                    # the grade exists. Group under the metric so it headlines.
                    pred_field = parts[0]
                    ref_field = ""
                    metric_name = parts[1]
                    config_id = metric_name
                elif len(parts) == 1 and ":" in key:
                    # Backward compat: old format used : as separator
                    old_parts = key.split(":")
                    if len(old_parts) >= 4:
                        config_id = old_parts[0]
                        pred_field = old_parts[1]
                        ref_field = old_parts[2]
                        metric_name = ":".join(old_parts[3:])
                    else:
                        continue
                else:
                    continue

                if config_id not in parsed_results:
                    parsed_results[config_id] = {"field_results": [], "aggregate_score": None}

                # Find or create field result entry
                combo_key = f"{pred_field}_vs_{ref_field}"
                existing = next(
                    (
                        r
                        for r in parsed_results[config_id]["field_results"]
                        if r.get("combo_key") == combo_key
                    ),
                    None,
                )
                if not existing:
                    existing = {
                        "combo_key": combo_key,
                        "prediction_field": pred_field,
                        "reference_field": ref_field,
                        "scores": {},
                    }
                    parsed_results[config_id]["field_results"].append(existing)
                existing["scores"][metric_name] = value

            # Calculate aggregate scores per config
            for config_id, config_data in parsed_results.items():
                if config_data["field_results"]:
                    all_scores = []
                    for fr in config_data["field_results"]:
                        for score_name, score_val in fr["scores"].items():
                            # Coerce both the legacy bare-float shape AND the
                            # {value, details} shape (llm_judge / falloesung) so
                            # human-graded runs contribute a real aggregate.
                            coerced = _coerce_metric_value(score_val)
                            if coerced is not None:
                                all_scores.append(coerced)
                    if all_scores:
                        config_data["aggregate_score"] = sum(all_scores) / len(all_scores)

            # Get sample results count for this evaluation
            sample_results_count = 0
            try:
                sample_results_count = int(
                    (
                        await db.execute(
                            select(func.count())
                            .select_from(TaskEvaluation)
                            .where(TaskEvaluation.evaluation_id == evaluation.id)
                        )
                    ).scalar()
                    or 0
                )
            except Exception:
                pass  # Table might not exist in some configurations

            eval_configs = (
                (evaluation.eval_metadata.get("evaluation_configs")
                 or evaluation.eval_metadata.get("configs", []))
                if evaluation.eval_metadata
                else []
            )

            # Mark the singleton human-graded runs so the frontend can render
            # an "ongoing" badge instead of "completed". Keep `status` at the
            # raw DB value so existing filters (e.g. `status === 'completed'`
            # in EvaluationResults.tsx) still see the run.
            eval_type = (evaluation.eval_metadata or {}).get("evaluation_type")
            is_human_ongoing = (
                evaluation.model_id == "human" and eval_type in HUMAN_GRADED_METRICS
            )

            outcomes = await _sample_outcomes(db, evaluation)
            results.append(
                {
                    "evaluation_id": evaluation.id,
                    "model_id": evaluation.model_id,
                    "evaluated_model_ids": run_evaluated_model_ids(
                        evaluation.model_id, evaluation.eval_metadata
                    ),
                    "status": evaluation.status,
                    "is_human_ongoing": is_human_ongoing,
                    "created_at": evaluation.created_at.isoformat()
                    if evaluation.created_at
                    else None,
                    "completed_at": evaluation.completed_at.isoformat()
                    if evaluation.completed_at
                    else None,
                    # Human singleton runs don't maintain samples_evaluated
                    # (see services.evaluation.human_eval_runs); fall back to
                    # the live row-count so the dropdown badge reflects the
                    # actual number of grades collected.
                    "samples_evaluated": (
                        sample_results_count
                        if is_human_ongoing
                        else (evaluation.samples_evaluated or 0)
                    ),
                    "sample_results_count": sample_results_count,
                    "cells_completed": await run_cells_completed(db, evaluation),
                    "cells_total": run_cells_total(evaluation),
                    "failures_by_reason": (evaluation.eval_metadata or {}).get(
                        "failures_by_reason"
                    ),
                    # Cells retried after their judge calls timed out
                    # (tasks._retry_cell_after_timeout): cells, pending,
                    # recovered, failed.
                    "timeout_retries": (evaluation.eval_metadata or {}).get(
                        "timeout_retries"
                    ),
                    # Judge gradings that saw no case facts although the task
                    # had a facts-like field (shared/case_facts.py).
                    "gradings_without_facts": (evaluation.eval_metadata or {}).get(
                        GRADINGS_WITHOUT_FACTS_KEY, 0
                    ),
                    "error_message": evaluation.error_message,
                    "evaluation_configs": eval_configs,
                    "results_by_config": parsed_results,
                    "progress": {
                        "samples_passed": outcomes["passed"],
                        "samples_failed": outcomes["failed"],
                        "samples_errored": outcomes["errored"],
                        "samples_skipped": evaluation.eval_metadata.get("samples_skipped", 0)
                        if evaluation.eval_metadata
                        else 0,
                    },
                }
            )

        return {
            "project_id": project_id,
            "evaluations": results,
            "total_count": len(results),
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get project evaluation results: {str(e)}",
        )



@router.get("/run/results/{evaluation_id}")
async def get_evaluation_run_results(
    evaluation_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get detailed evaluation results.

    Returns per-field-combination scores grouped by evaluation config.
    """
    try:
        eval_result = await db.execute(
            select(DBEvaluationRun).where(DBEvaluationRun.id == evaluation_id)
        )
        evaluation = eval_result.scalar_one_or_none()
        if not evaluation:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Evaluation '{evaluation_id}' not found",
            )

        # Check project access
        if not await check_project_accessible_async(db, current_user, evaluation.project_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have access to this evaluation's project",
            )

        # Verify it's an evaluation run. The same tag set the list endpoint
        # accepts: without "immediate" the run page 400ed on exactly the runs
        # /runs had just listed (instant gradings of a submission).
        if (
            not evaluation.eval_metadata
            or evaluation.eval_metadata.get("evaluation_type") not in ACCEPTED_EVAL_RUN_TYPES
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This is not an evaluation run",
            )

        # Parse metrics by field combination
        parsed_results = {}
        for key, value in run_metric_scores(evaluation.metrics).items():
            # Key format: config_id|pred_field|ref_field|metric_name
            parts = key.split("|")
            if len(parts) >= 4:
                config_id = parts[0]
                pred_field = parts[1]
                ref_field = parts[2]
                metric_name = "|".join(parts[3:])
            elif len(parts) == 2:
                # Immediate / human-graded run-level shape: "pred_field|metric"
                # (no config_id, no ref_field; pred_field may contain ':' as
                # in "human:loesung"). Same grouping as the list endpoint:
                # keyed by the metric so the config card headlines the grade
                # instead of rendering N/A.
                pred_field = parts[0]
                ref_field = ""
                metric_name = parts[1]
                config_id = metric_name
            elif len(parts) == 1 and ":" in key:
                # Backward compat: old format used : as separator
                old_parts = key.split(":")
                if len(old_parts) >= 4:
                    config_id = old_parts[0]
                    pred_field = old_parts[1]
                    ref_field = old_parts[2]
                    metric_name = ":".join(old_parts[3:])
                else:
                    continue
            else:
                continue
            if config_id not in parsed_results:
                parsed_results[config_id] = {}
            combo_key = f"{pred_field}_vs_{ref_field}"
            if combo_key not in parsed_results[config_id]:
                parsed_results[config_id][combo_key] = {}
            parsed_results[config_id][combo_key][metric_name] = value

        # Enrich eval_metadata.judges_by_config with SQL-computed sample
        # counts so older evals (whose worker didn't write samples_evaluated
        # to the blob) still show real numbers in PerRunBreakdown. Skip the
        # query entirely when there's no judges_by_config to enrich — keeps
        # this branch out of the path for non-judge evals (and keeps mock-
        # heavy unit tests from having to wire a third query chain).
        eval_metadata = dict(without_moverscore_corpora(evaluation.eval_metadata) or {})
        judges_by_cfg = eval_metadata.get("judges_by_config")
        per_judge_counts: Dict[str, int] = {}
        if isinstance(judges_by_cfg, dict) and judges_by_cfg:
            from models import EvaluationJudgeRun, TaskEvaluation
            from sqlalchemy import func as _sa_func

            try:
                rows = (
                    await db.execute(
                        select(
                            EvaluationJudgeRun.id,
                            _sa_func.count(TaskEvaluation.id).label("n"),
                        )
                        .outerjoin(TaskEvaluation, TaskEvaluation.judge_run_id == EvaluationJudgeRun.id)
                        .where(EvaluationJudgeRun.evaluation_id == evaluation.id)
                        .group_by(EvaluationJudgeRun.id)
                    )
                ).all()
                per_judge_counts = {jr_id: int(n) for jr_id, n in rows}
            except Exception:
                # Non-fatal: the UI shows "—" if the lookup failed.
                per_judge_counts = {}

        if isinstance(judges_by_cfg, dict) and per_judge_counts:
            patched_jbc: Dict[str, list] = {}
            for cid, entries in judges_by_cfg.items():
                if not isinstance(entries, list):
                    patched_jbc[cid] = entries
                    continue
                patched: list = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        patched.append(entry)
                        continue
                    jr_id = entry.get("judge_run_id")
                    sql_count = per_judge_counts.get(jr_id) if jr_id else None
                    # Prefer the worker-time count when present; fall back to SQL.
                    if entry.get("samples_evaluated") in (None, 0) and sql_count is not None:
                        patched.append({**entry, "samples_evaluated": sql_count})
                    else:
                        patched.append(entry)
                patched_jbc[cid] = patched
            eval_metadata["judges_by_config"] = patched_jbc

        # Defensive coercion: has_sample_results / model_id are accessed via
        # getattr because not every legacy EvaluationRun row carries them, and
        # serializer must produce JSON-safe values (bool / str / None) — never
        # raw ORM objects.
        _has_samples = getattr(evaluation, "has_sample_results", False)
        _model_id = getattr(evaluation, "model_id", None)
        # JSON-safe like its neighbours: tests hand this serializer mocks.
        _error_message = getattr(evaluation, "error_message", None)
        if not isinstance(_error_message, str):
            _error_message = None
        return {
            "evaluation_id": evaluation.id,
            "project_id": evaluation.project_id,
            "model_id": _model_id if isinstance(_model_id, (str, type(None))) else None,
            # Name of that model here; a custom model's id is a random
            # custom-<uuid>.
            "model_name": await _model_name(db, _model_id),
            # Every model the run graded (the label above is "unknown" for a
            # run over several models); each row names its own model.
            "evaluated_models": await _evaluated_models(db, _model_id, eval_metadata),
            # Names of the run's graded and judge models by id: stored config
            # names may carry a custom judge's custom-<uuid> id.
            "model_names": await _run_model_names(db, _model_id, eval_metadata),
            "status": evaluation.status,
            # Why a run failed. A run that matched nothing now fails with a
            # diagnostic naming the config and the fix; without this key the
            # single-run page had no way to show it.
            "error_message": _error_message,
            "evaluation_configs": evaluation.eval_metadata.get("evaluation_configs", []),
            "results_by_config": parsed_results,
            "aggregated_metrics": evaluation.metrics,
            "metrics": evaluation.metrics,
            "samples_evaluated": evaluation.samples_evaluated,
            "samples_passed": evaluation.eval_metadata.get("samples_passed", 0),
            "samples_failed": evaluation.eval_metadata.get("samples_failed", 0),
            "samples_skipped": evaluation.eval_metadata.get("samples_skipped", 0),
            # Passed, failed and errored samples counted from the rows, and
            # the pass rate over the graded ones: the summary tiles read this.
            "sample_outcomes": await _sample_outcomes(db, evaluation),
            "has_sample_results": (
                bool(_has_samples) if isinstance(_has_samples, (bool, int)) else False
            )
            or await _has_sample_rows(db, evaluation),
            # Multi-run / multi-judge bookkeeping (migration 042). The frontend
            # uses `eval_metadata.judges_by_config` to render the Judges & Läufe
            # tab without an extra round-trip. Surfacing the whole eval_metadata
            # also unblocks any future overlay (judge_seeds, custom flags)
            # without a schema change.
            "eval_metadata": eval_metadata,
            # Scope filters resolved to display-friendly form (issue #69).
            # null when the run was a full sweep; otherwise carries the
            # task_ids / model_ids / annotator user_ids+displays that the
            # modal narrowed the run to.
            "scope": await _resolve_scope_block(
                db, eval_metadata, current_user, evaluation.project_id
            ),
            "created_at": evaluation.created_at,
            "completed_at": evaluation.completed_at,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get evaluation results: {str(e)}",
        )
