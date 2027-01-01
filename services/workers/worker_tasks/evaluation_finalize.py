"""Finalizing an evaluation run: settling the judge runs and the chord callback finalize_evaluation_run.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict, List, Optional

import tasks
from worker_celery import app


def _settle_judge_runs_as_noop(db, evaluation_id: str):
    """Close this run's judge_runs for a legitimate no-op.

    A missing-only run with nothing left to grade still created its
    EvaluationJudgeRun children as ``running``, and the old short-circuit
    returned without touching them: a ``completed`` parent over ``running``
    children, forever.

    NOT ``_finalize_judge_runs_by_rows``. That derives status from row count,
    and on a no-op every child has zero rows (the rows belong to the earlier
    run that did the work), so it would mark them all failed and contradict a
    correct ``completed`` parent.
    """
    from datetime import datetime, timezone

    from models import EvaluationJudgeRun

    (
        db.query(EvaluationJudgeRun)
        .filter(
            EvaluationJudgeRun.evaluation_id == evaluation_id,
            EvaluationJudgeRun.status.notin_(("completed", "failed", "cancelled")),
        )
        .update(
            {
                "status": "completed",
                "samples_evaluated": 0,
                "completed_at": datetime.now(timezone.utc),
                "error_message": None,
            },
            synchronize_session=False,
        )
    )
    db.commit()


def _no_rows_reason(meta: Optional[Dict[str, Any]]) -> str:
    """Why a judge run ended with no rows, in the words the cells recorded.

    The concrete messages of the cells that failed or graded nothing
    (`failure_details`) come first; then the bucket counts of
    `failures_by_reason`. A run whose cells recorded nothing keeps the old
    sentence, now saying so."""
    meta = meta or {}
    details = [
        d.strip()
        for d in (meta.get("failure_details") or [])
        if isinstance(d, str) and d.strip()
    ]
    if details:
        return "no rows produced: " + "; ".join(details[:3])
    buckets = meta.get("failures_by_reason") or {}
    if isinstance(buckets, dict) and buckets:
        return "no rows produced; cells failed: " + ", ".join(
            f"{reason} x{count}" for reason, count in sorted(buckets.items())
        )
    return "no rows produced: no cell wrote a result or recorded a reason"


def _all_failed_message(child_runs) -> str:
    """The run-level message when every judge run failed: the first concrete
    reason of its judge runs, so the notification and the run page say more
    than "all judge_runs failed"."""
    reasons: List[str] = []
    for child in child_runs:
        reason = (child.error_message or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
    if not reasons:
        return "all judge_runs failed"
    return ("all judge_runs failed: " + "; ".join(reasons[:2]))[:1000]


def _settle_run_outcome(db, evaluation, any_child_completed: bool, child_runs) -> None:
    """Set a graded run's status from its settled judge runs
    (:func:`_finalize_judge_runs_by_rows`) and record how many of its rows
    are error rows (``eval_metadata.samples_errored``, the error badge on
    /runs).

    The run is completed when a judge run graded a row, else failed with
    the reason of its judge runs. Shared by the batch chord callback and
    the grading on submit, so a run whose rows are all error rows never
    shows as completed on either path.
    """
    from models import TaskEvaluation
    from sqlalchemy import or_

    evaluation.status = "completed" if any_child_completed else "failed"
    if not any_child_completed:
        evaluation.error_message = (
            "no judge_run produced any rows"
            if not child_runs
            else _all_failed_message(child_runs)
        )
    samples_errored = (
        db.query(TaskEvaluation)
        .filter(
            TaskEvaluation.evaluation_id == evaluation.id,
            or_(
                TaskEvaluation.error_type.isnot(None),
                TaskEvaluation.error_message.isnot(None),
            ),
        )
        .count()
    )
    evaluation.eval_metadata = {
        **(evaluation.eval_metadata or {}),
        "samples_errored": samples_errored,
    }


def _finalize_judge_runs_by_rows(db, evaluation_id: str):
    """Settle every EvaluationJudgeRun of a run from the rows it produced.

    Derives each judge_run's terminal status from its TaskEvaluation row
    count, never from its current status field — that field can be stale. A
    missing-only resume into the SAME EvaluationRun (the supported way to
    continue a cancelled run) reuses the cancelled attempt's judge_run,
    which the cancel left marked 'failed'. The resume then grades every
    cell under that very row. An early skip on status=='failed' would
    strand it as failed and flip the whole parent to 'failed' despite a
    complete, valid grade. Row count is authoritative: rows>0 means it
    graded; rows==0 means it produced nothing (covers the legitimate
    up-front "no AI service" failure, which never writes any rows). Error
    rows, which only record why a pair was not graded (an ``ungradeable``
    pair, a judge answer cut off at its budget, a failed call), do not
    count as grading: a judge run with nothing else ends failed with the
    first such row's reason, and a run whose judge runs all ended so is
    failed, not completed.

    Shared by the batch chord callback and the immediate single-sample
    path — the latter previously never revisited its 'running' judge_run
    rows at all, stranding every immediate grading's bookkeeping.

    Commits. Returns (any_completed, any_failed, child_runs).
    """
    from datetime import datetime as _dt, timezone as _timezone

    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

    child_runs = db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id == evaluation_id
    ).all()
    run_meta = (
        db.query(EvaluationRun.eval_metadata)
        .filter(EvaluationRun.id == evaluation_id)
        .scalar()
    )
    any_child_failed = False
    any_child_completed = False
    for child in child_runs:
        child_rows = db.query(TaskEvaluation).filter(
            TaskEvaluation.judge_run_id == child.id
        ).count()
        # Error rows (a truncated or failed judge call, an ``ungradeable``
        # pair) record why a grading is missing; only a row without an
        # error graded anything.
        graded_rows = db.query(TaskEvaluation).filter(
            TaskEvaluation.judge_run_id == child.id,
            TaskEvaluation.error_type.is_(None),
            TaskEvaluation.error_message.is_(None),
        ).count()
        child.samples_evaluated = child_rows
        child.completed_at = _dt.now(_timezone.utc)
        if graded_rows > 0:
            child.status = "completed"
            child.error_message = None
            any_child_completed = True
        elif child_rows > 0:
            child.status = "failed"
            child.error_message = (
                db.query(TaskEvaluation.error_message)
                .filter(TaskEvaluation.judge_run_id == child.id)
                .order_by(TaskEvaluation.created_at, TaskEvaluation.id)
                .limit(1)
                .scalar()
            )
            any_child_failed = True
        else:
            child.status = "failed"
            child.error_message = child.error_message or _no_rows_reason(run_meta)
            any_child_failed = True
    db.commit()
    return any_child_completed, any_child_failed, child_runs


@app.task(
    name="tasks.finalize_evaluation_run",
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def finalize_evaluation_run(
    self,
    _sub_task_results: Any,
    evaluation_id: str,
    batch_replay_group: Optional[str] = None,
) -> Dict[str, Any]:
    """Chord callback — runs exactly once after every cell sub-task finishes.

    Aggregates per-judge_run statuses from `TaskEvaluation` row counts,
    recomputes the `metrics` dict (mean of per-cell primary values), sets
    the parent `EvaluationRun.status` (`completed` if any judge produced
    rows, `failed` otherwise), and fires the report-section update and
    user notification — both of which used to live at the end of the
    monolithic `run_evaluation`.

    Idempotent: re-entry on a terminal evaluation is a no-op (chord
    callbacks can be redelivered if the worker dies).

    The leading `_sub_task_results` positional is the Celery chord
    convention — header sub-task return values are passed as the first
    arg; we don't consume them (we read from DB).

    A run in execution_mode ``batch`` stays running while a judge call
    waits for its provider batch job or for the replay of its cell
    (``provider_batches.has_open_requests``): the sweep sends those cells
    as another chord into this callback, with ``batch_replay_group``
    naming the calls that chord's cells have read.
    """
    from datetime import datetime as _dt, timezone as _timezone
    from sqlalchemy import text as _text

    db = tasks.SessionLocal()
    try:
        from models import EvaluationRun

        evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
        if not evaluation:
            tasks.logger.warning(f"finalize_evaluation_run: eval {evaluation_id} not found")
            return {"status": "skipped", "reason": "evaluation_not_found"}

        import provider_batches

        provider_batches.settle_replay_group(db, evaluation_id, batch_replay_group)

        if evaluation.status in ("completed", "failed", "cancelled"):
            if evaluation.status == "cancelled":
                tasks._settle_batch_rows_of_ended_run(db, evaluation_id)
            tasks.logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} already terminal "
                f"({evaluation.status}); no-op"
            )
            return {"status": "noop", "reason": "already_terminal",
                    "evaluation_id": evaluation_id, "current_status": evaluation.status}

        # Paused is NOT terminal but must also no-op (issue #198): when an
        # operator pauses mid-run, the in-flight cells skip themselves and
        # the chord still drains into this callback. Marking the run
        # completed/failed here would silently end the pause. Leave the run
        # 'paused' with its partial task_evaluations; the resume endpoint
        # re-dispatches missing-only and THAT run's chord finalizes.
        if evaluation.status == "paused":
            tasks.logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} is paused; "
                "leaving partial results for resume"
            )
            return {"status": "noop", "reason": "paused",
                    "evaluation_id": evaluation_id, "current_status": "paused"}

        if provider_batches.has_open_requests(db, "evaluation", evaluation_id):
            tasks.logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} waits for provider "
                "batch jobs; the sweep finalizes it once their cells are graded"
            )
            return {"status": "noop", "reason": "batch_pending",
                    "evaluation_id": evaluation_id, "current_status": evaluation.status}

        # Walk EvaluationJudgeRun children — row-derived statuses (see the
        # helper's docstring for the resume-into-cancelled-run rationale).
        any_child_completed, any_child_failed, child_runs = (
            tasks._finalize_judge_runs_by_rows(db, evaluation_id)
        )

        # Recompute aggregate metrics from TaskEvaluation rows. Replaces the
        # orchestrator's per-iteration `aggregate_metrics` accumulator; one
        # SQL pass instead of in-memory state-sharing between sub-tasks. The
        # rule is shared with the Notenschlüssel recompute, which rewrites
        # rows after the fact and has to refresh this aggregate the same way.
        from run_metrics_aggregate import aggregate_run_metrics

        rows = db.execute(
            _text(
                """
                SELECT field_name, metrics
                FROM task_evaluations
                WHERE evaluation_id = :eid
                """
            ),
            {"eid": evaluation_id},
        ).all()
        final_metrics = aggregate_run_metrics(rows)

        # Re-read parent counter (incrementally bumped by sub-tasks).
        db.refresh(evaluation)
        samples_evaluated_total = int(evaluation.samples_evaluated or 0)
        meta = evaluation.eval_metadata or {}
        samples_passed_total = int(meta.get("samples_passed", 0) or 0)
        samples_failed_total = int(meta.get("samples_failed", 0) or 0)

        _settle_run_outcome(db, evaluation, any_child_completed, child_runs)
        # samples_failed is the sub-tasks' running counter, an error row
        # included, and later regrades bump it by deltas on that basis, so it
        # stays as it is. An error row holds no grade: the failed grades
        # (samples_failed_graded) and the pass rate leave it out.
        samples_errored_total = int(
            (evaluation.eval_metadata or {}).get("samples_errored", 0) or 0
        )
        samples_failed_graded = max(0, samples_failed_total - samples_errored_total)
        samples_graded_total = samples_passed_total + samples_failed_graded
        evaluation.completed_at = _dt.now(_timezone.utc)
        evaluation.metrics = final_metrics
        evaluation.has_sample_results = True

        # judges_by_config summary — see ex-`tasks.py:3914-3934`.
        child_status_by_id = {c.id: c for c in child_runs}
        judge_models_summary: Dict[str, List[Dict[str, Any]]] = {}
        for cid, entries in (meta.get("judge_run_ids_by_config") or {}).items():
            judge_models_summary[cid] = [
                {
                    "judge_model_id": e["judge_model_id"],
                    "run_index": e["run_index"],
                    "judge_run_id": e["judge_run_id"],
                    "status": (
                        child_status_by_id[e["judge_run_id"]].status
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                    "samples_evaluated": (
                        child_status_by_id[e["judge_run_id"]].samples_evaluated
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                    "error_message": (
                        child_status_by_id[e["judge_run_id"]].error_message
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                }
                for e in entries
            ]

        evaluation.eval_metadata = {
            **(evaluation.eval_metadata or {}),
            "samples_passed": samples_passed_total,
            "samples_failed": samples_failed_total,
            "samples_failed_graded": samples_failed_graded,
            "pass_rate": (
                samples_passed_total / samples_graded_total
                if samples_graded_total > 0 else 0
            ),
            "any_judge_failed": any_child_failed,
            **({"judges_by_config": judge_models_summary} if judge_models_summary else {}),
        }
        # Label the run with the models its rows graded: dispatch only knows
        # the models in scope, so a run over several requested models of
        # which one had work left stayed "unknown".
        from evaluation_run_models import label_run_from_rows
        label_run_from_rows(db, evaluation)
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(evaluation, "eval_metadata")
        tasks._settle_batch_rows(db, evaluation)
        db.commit()

        # Event-driven recompute removed: leaderboards refresh on a fixed
        # 12:00 + 00:00 CEST schedule (see app.conf.beat_schedule above).
        # Users see a static "updated twice daily" hint on the page so the
        # contract is explicit. Reintroduce a send_task here if a future
        # surface needs sub-12h freshness — but coalesce via the Redis lock
        # the recompute task already takes.

        # Report section update — lifted from ex-`tasks.py:3956-3958`.
        # report_service lives in /shared so both API and workers import it
        # via top-level name. The previous code hacked services/api/ onto
        # sys.path from the worker container at runtime, but the worker
        # image has no api/ sibling, so the import always failed and the
        # report's evaluation section silently never auto-refreshed.
        try:
            from report_service import update_report_evaluation_section

            update_report_evaluation_section(db, evaluation.project_id)
            tasks.logger.info(f"✅ Updated report evaluation section for project {evaluation.project_id}")
        except Exception as e:
            tasks.logger.error(f"Failed to update report evaluation section: {e}")

        # Notification — lifted from ex-`tasks.py:3970-3995`.
        try:
            triggered_by = (
                evaluation.eval_metadata.get("triggered_by")
                if evaluation.eval_metadata
                else None
            )
            if evaluation.status == "failed":
                # A failed run used to go out as EVALUATION_COMPLETED titled
                # "Evaluation Failed" (green icon, success toast).
                tasks._notify_evaluation_failed(db, evaluation)
            elif triggered_by:
                from project_models import Project

                project = (
                    db.query(Project).filter(Project.id == evaluation.project_id).first()
                )
                tasks.NotificationService.create_notification(
                    db=db,
                    user_ids=[triggered_by],
                    notification_type=tasks.NotificationType.EVALUATION_COMPLETED,
                    title="Evaluation Completed",
                    message=(
                        f"Evaluation completed: {samples_evaluated_total} samples evaluated, "
                        f"pass rate {samples_passed_total/samples_graded_total:.1%}"
                        + (
                            f", {samples_errored_total} not graded (error)"
                            if samples_errored_total
                            else ""
                        )
                        if evaluation.status == "completed" and samples_graded_total > 0
                        else f"Evaluation {evaluation.status}"
                    ),
                    data={
                        "project_id": evaluation.project_id,
                        "evaluation_id": evaluation_id,
                        "samples_evaluated": samples_evaluated_total,
                        "samples_errored": samples_errored_total,
                        "pass_rate": (
                            samples_passed_total / samples_graded_total
                            if samples_graded_total > 0 else 0
                        ),
                        # For the localized text (notification_texts):
                        # the pass rate as a whole percent, only when
                        # something was graded.
                        "project_title": (
                            project.title if project else str(evaluation.project_id)
                        ),
                        **(
                            {
                                "pass_rate_percent": str(
                                    round(100 * samples_passed_total / samples_graded_total)
                                )
                            }
                            if evaluation.status == "completed" and samples_graded_total > 0
                            else {}
                        ),
                    },
                )
        except Exception as notif_err:
            tasks.logger.error(f"Failed to create completion notification: {notif_err}")

        if evaluation.status == "completed":
            tasks._notify_batch_grading_received(db, evaluation)

        tasks.logger.info(
            f"✅ finalize_evaluation_run: eval {evaluation_id} → {evaluation.status} "
            f"({samples_evaluated_total} samples, {samples_errored_total} errored, "
            f"{samples_passed_total/samples_graded_total:.2%} pass rate)"
            if samples_graded_total > 0
            else f"✅ finalize_evaluation_run: eval {evaluation_id} → {evaluation.status} (0 samples)"
        )

        return {
            "status": "success",
            "evaluation_id": evaluation_id,
            "final_status": evaluation.status,
            "samples_evaluated": samples_evaluated_total,
            "samples_passed": samples_passed_total,
            "samples_failed": samples_failed_total,
            "metrics": final_metrics,
        }
    except Exception as e:
        tasks.logger.error(f"finalize_evaluation_run failed for {evaluation_id}: {e}", exc_info=True)
        # Last-ditch: mark eval failed so it doesn't sit in 'running' forever.
        try:
            db.rollback()
            from models import EvaluationRun
            ev = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if ev and ev.status not in ("completed", "failed", "cancelled"):
                from datetime import datetime as _dt2, timezone as _timezone
                ev.status = "failed"
                ev.error_message = f"finalize_evaluation_run crashed: {str(e)[:500]}"
                ev.completed_at = _dt2.now(_timezone.utc)
                db.commit()
                tasks._notify_evaluation_failed(db, ev)
        except Exception:
            pass
        tasks._settle_batch_rows_of_ended_run(db, evaluation_id)
        return {"status": "error", "evaluation_id": evaluation_id, "error": str(e)}
    finally:
        db.close()
