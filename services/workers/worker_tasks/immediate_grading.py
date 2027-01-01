"""Immediate (single-sample) grading: completion, the single-sample tasks, the slow lane, regrading and the heavy-lane close.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict, List, Optional

from celery.exceptions import SoftTimeLimitExceeded

import tasks
from celery_queues import HEAVY_LANE_TASK, SLOW_GRADING_TASK, queue_for as _queue_for
from worker_celery import app


def _complete_immediate_run(
    db,
    dispatch_eval_id: str,
    eligible_configs: List[Dict[str, Any]],
    *,
    graded: bool,
    skipped_configs: List[Dict[str, Any]],
    annotation_id: Optional[str],
) -> bool:
    """End a grading on submit once all its methods have written their rows:
    settle its judge runs, set the run's status from them
    (:func:`_settle_run_outcome`: failed when every row is an error row),
    stamp the grading basis on its rows and roll their scores up into
    ``EvaluationRun.metrics``.

    ``graded`` False: no config found an answer, the run stays completed and
    records ``nothing_to_grade`` with ``skipped_configs``. Called by
    ``run_single_sample_evaluation``, and by :func:`close_retired_heavy_lane`
    for a run of an older release.

    A run cancelled meanwhile keeps its ``cancelled`` status and the judge
    runs the cancel settled; returns False then, else True. The run is
    checked twice, each time locked: before its judge runs are settled, and
    again before its status is set, since settling the judge runs commits
    and so releases the first lock.
    """
    from models import EvaluationRun, TaskEvaluation
    from task_rubric_resolution import RUBRIC_MISSING

    if not tasks._run_accepts_rows(db, dispatch_eval_id):
        db.rollback()
        return False

    # Settle the judge_run children from their produced rows BEFORE the
    # parent flips terminal — the immediate path used to skip this
    # entirely, stranding every immediate grading's judge_runs at
    # 'running' with NULL completed_at/samples_evaluated forever.
    any_child_completed, _any_child_failed, child_runs = tasks._finalize_judge_runs_by_rows(
        db, dispatch_eval_id
    )

    eval_run = (
        db.query(EvaluationRun)
        .filter(EvaluationRun.id == dispatch_eval_id)
        .with_for_update()
        .first()
    )
    if eval_run is not None and eval_run.status == "cancelled":
        db.rollback()
        return False
    if eval_run:
        from datetime import datetime as _dt_now, timezone as _timezone

        if graded:
            tasks._settle_run_outcome(db, eval_run, any_child_completed, child_runs)
        else:
            eval_run.status = "completed"
        eval_run.completed_at = _dt_now.now(_timezone.utc)

        if not graded:
            # Nothing to grade: no config found an answer (empty
            # submission, missing field, or model-only configs). Say so
            # on the run instead of finishing silently. It stays
            # `completed`, so the results modal lists the methods as
            # skipped rather than as a failed grading.
            eval_run.samples_evaluated = 0
            skip_reasons = {c.get("reason") for c in skipped_configs}
            eval_run.eval_metadata = {
                **(eval_run.eval_metadata or {}),
                "nothing_to_grade": {
                    # Every config waited for a sheet: say so, the
                    # grading is not empty, it is not possible yet.
                    "reason": (
                        RUBRIC_MISSING
                        if skip_reasons == {RUBRIC_MISSING}
                        else "no_prediction_value"
                    ),
                    "skipped_configs": skipped_configs,
                },
            }
            tasks.logger.warning(
                "[SingleSampleEval] run %s annotation %s: nothing to grade, "
                "all %d config(s) skipped",
                dispatch_eval_id,
                annotation_id,
                len(skipped_configs),
            )

        # Aggregate TaskEvaluation scores into EvaluationRun.metrics
        # so the comparison table on /evaluations can display them.
        # Re-query in this session — the rows were written by the worker
        # threads' sessions and committed.
        task_evals = db.query(TaskEvaluation).filter(
            TaskEvaluation.evaluation_id == dispatch_eval_id
        ).all()
        tasks._stamp_immediate_grading_basis(task_evals, eligible_configs)

        if task_evals:
            # `f"{field_name}|{metric_name}"` is the key shape the
            # /evaluations comparison table already parses for batch runs,
            # so it renders immediate runs with no extra parser. Note this
            # rollup is a lossy SUMMARY, not byte-parity with batch: batch
            # encodes the config id into field_name, so two configs grading
            # the same field with the same metric stay distinct there,
            # whereas here they average into one bucket. The per-config
            # breakdown is preserved in the TaskEvaluation rows (and surfaced
            # per-method by the modal); this map is only the headline number
            # for the comparison table.
            from run_metrics_aggregate import aggregate_run_metrics

            aggregated = aggregate_run_metrics(
                ((te.field_name, te.metrics) for te in task_evals), immediate=True
            )

            eval_run.metrics = aggregated
            eval_run.samples_evaluated = len(task_evals)
            # Unlocks the per-sample drill-down on the eval detail page
            # (frontend gates the samples fetch on this flag) — batch
            # finalization sets it, the immediate path never did.
            eval_run.has_sample_results = True

            # Normalize eval_metadata to include evaluation_configs with full structure
            if eval_run.eval_metadata and "configs" in eval_run.eval_metadata and "evaluation_configs" not in eval_run.eval_metadata:
                eval_run.eval_metadata = {
                    **eval_run.eval_metadata,
                    "evaluation_configs": [
                        {
                            "id": c.get("metric", ""),
                            "metric": c.get("metric", ""),
                            "display_name": c.get("display_name", c.get("metric", "")),
                            "prediction_fields": [],
                            "reference_fields": [],
                            "enabled": True,
                        }
                        for c in eval_run.eval_metadata["configs"]
                    ],
                }

        db.commit()
    return True


def _settle_immediate_grading(
    db,
    dispatch_eval_id: str,
    results: List[Any],
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    *,
    graded: bool,
) -> None:
    """Settle a grading on submit once (the extension's finalize hook) and,
    when it succeeded, tell the student it arrived.

    A run that graded nothing is not a successful grading: the finalize
    hook voids a metered ledger row (no charge, a claimed free slot is
    released) and no "grade received" notice goes out. A grading whose
    semantic metrics still run on the evaluation lane is settled by the
    lane that graded its other methods, as soon as their results are in;
    the evaluation lane settles it only when it had no other method.
    """
    grading_succeeded = graded and not any(
        isinstance(r, dict) and r.get("status") == "error" for r in results
    )
    tasks._run_grading_finalize_hook(dispatch_eval_id, grading_succeeded)
    if grading_succeeded:
        tasks._notify_immediate_grading_received(
            db, dispatch_eval_id, project_id, task_id, annotation_id
        )


def _job_judge_model(job: Dict[str, Any]) -> Optional[str]:
    """The judge model a config job of a grading on submit calls, if any."""
    params = job.get("metric_params") or {}
    judges = params.get("judges")
    if isinstance(judges, list) and judges and isinstance(judges[0], dict):
        if judges[0].get("judge_model_id"):
            return judges[0]["judge_model_id"]
    if params.get("judge_model"):
        return params["judge_model"]
    if str(job.get("metric_type") or "").startswith("llm_judge_"):
        from model_defaults import DEFAULT_JUDGE_MODEL_ID

        return DEFAULT_JUDGE_MODEL_ID
    return None


def _report_missing_judge_keys(
    db,
    dispatch_eval_id: str,
    jobs: List[Dict[str, Any]],
    results: List[Any],
    project,
    task_id: str,
) -> None:
    """When judges of a grading on submit failed because no API key resolved
    for them, mark the run (``judge_key_missing``) and tell the project owner
    once per project and judge per outage. A judge that graded successfully
    ends its outage, so a later one is reported again.

    The run is left alone by the hourly sweep when every failed method of a
    run that graded nothing failed for that reason. Never raises: the
    grading is settled already.
    """
    from immediate_eval_dispatch import (
        missing_judge_key_model,
        notify_missing_judge_key,
        record_missing_judge_key,
        resolve_judge_key_outage,
        unmark_judge_key_notified,
    )
    from models import EvaluationRun

    try:
        missing: List[str] = []
        succeeded = set()
        other_errors = False
        for job, result in zip(jobs, results):
            status = result.get("status") if isinstance(result, dict) else None
            if status == "completed" and _job_judge_model(job):
                succeeded.add(_job_judge_model(job))
            if status != "error":
                continue
            model = missing_judge_key_model(result.get("error"), _job_judge_model(job))
            if model is None:
                other_errors = True
            else:
                missing.append(model)
        if succeeded:
            try:
                resolve_judge_key_outage(db, dispatch_eval_id, succeeded)
            except Exception:
                tasks.logger.exception(
                    "[SingleSampleEval] closing the key outage of %s on run %s failed",
                    sorted(succeeded),
                    dispatch_eval_id,
                )
                db.rollback()
        if not missing:
            return
        db.expire_all()
        run = db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        only_cause = run is not None and run.status == "failed" and not other_errors
        new = record_missing_judge_key(db, dispatch_eval_id, missing, only_cause=only_cause)
        tasks.logger.warning(
            "[SingleSampleEval] run %s: no API key for judge(s) %s (only cause: %s)",
            dispatch_eval_id,
            sorted(set(missing)),
            only_cause,
        )
        if project is None:
            return
        for model in new:
            try:
                delivered = notify_missing_judge_key(db, project, model, task_id=task_id)
            except Exception:
                tasks.logger.exception(
                    "[SingleSampleEval] missing-key notice for %s on project %s raised",
                    model,
                    getattr(project, "id", None),
                )
                delivered = False
            if delivered:
                continue
            tasks.logger.warning(
                "[SingleSampleEval] missing-key notice for %s on project %s was not "
                "stored; the sweep retries the answer and the notice",
                model,
                getattr(project, "id", None),
            )
            try:
                db.rollback()
                unmark_judge_key_notified(db, dispatch_eval_id, model)
            except Exception:
                tasks.logger.exception(
                    "[SingleSampleEval] unmarking the notice for %s on run %s failed",
                    model,
                    dispatch_eval_id,
                )
                db.rollback()
    except Exception:
        tasks.logger.exception(
            "[SingleSampleEval] recording the missing judge keys of run %s failed",
            dispatch_eval_id,
        )
        try:
            db.rollback()
        except Exception:
            pass

#: Task that grades an answer again on the slow lane after its grading timed
#: out.
REGRADE_TIMED_OUT_TASK = "tasks.regrade_timed_out_grading"
#: Seconds before an answer whose grading timed out on the slow lane is
#: graded again: time for an overloaded endpoint to recover. A quick-lane
#: timeout is regraded at once, since the slow lane alone may be enough.
SLOW_LANE_REGRADE_DELAY_SECONDS = 600


@app.task(name="tasks.run_single_sample_evaluation", bind=True)
def run_single_sample_evaluation(
    self,
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Grade one answer on submit, on the quick lane (``interactive``, 420 s).

    A grading whose judge's request timeout the quick lane cannot hold
    (``immediate_eval_dispatch.slow_judge_models``) is handed to
    :func:`run_single_sample_evaluation_slow` under the same run id instead
    (:func:`_hand_off_to_slow_lane`). The shared dispatch already sends those
    there, and an answer whose last grading timed out too; this catches a
    dispatcher that sent the quick task anyway."""
    return _run_single_sample_evaluation(
        evaluation_record_id=evaluation_record_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        evaluation_configs=evaluation_configs,
        annotation_results=annotation_results,
        task_data=task_data,
        organization_id=organization_id,
        user_id=user_id,
    )


@app.task(
    name=SLOW_GRADING_TASK,
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def run_single_sample_evaluation_slow(
    self,
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Grade one answer on submit on the slow lane: its own queue with the
    evaluation queue's long limits (``celery_queues.SLOW_GRADING_TASK``), so
    a judge's calls are bounded by the model's own request timeout (up to
    ``MAX_REQUEST_TIMEOUT_SECONDS``) and the longest streamed answer, not by
    the quick lane's 390 s.

    ``acks_late``: a grading longer than a worker's shutdown grace comes
    back after the worker is lost. A message whose run has finished
    meanwhile (``immediate_eval_dispatch.reap_lost_immediate_runs`` failed
    it, and the sweep grades the answer again) grades nothing."""
    return _run_single_sample_evaluation(
        evaluation_record_id=evaluation_record_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        evaluation_configs=evaluation_configs,
        annotation_results=annotation_results,
        task_data=task_data,
        organization_id=organization_id,
        user_id=user_id,
        lane="slow",
    )


def _hand_off_to_slow_lane(db, kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Send a grading on the quick lane whose judge's request timeout does
    not fit it to the slow lane, under the same run (``eval_metadata.lane``).
    Returns the task result when it did, None to grade here. Any failure
    grades here: a lookup or a broker hiccup must not lose the grading."""
    from immediate_eval_dispatch import (
        LANE_KEY,
        LANE_SLOW,
        SLOW_LANE_REASON_KEY,
        _dispatch_task,
        judge_model_ids,
        slow_judge_models,
    )

    if not judge_model_ids(kwargs["evaluation_configs"]):
        return None
    try:
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        slow = slow_judge_models(db, kwargs["evaluation_configs"])
        if not slow:
            return None
        reason = {"slow_judge_models": slow}
        run = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == kwargs["evaluation_record_id"])
            .first()
        )
        if run is not None:
            meta = dict(run.eval_metadata or {})
            meta[LANE_KEY] = LANE_SLOW
            meta[SLOW_LANE_REASON_KEY] = reason
            run.eval_metadata = meta
            flag_modified(run, "eval_metadata")
            db.commit()
        _dispatch_task(
            SLOW_GRADING_TASK, kwargs, _queue_for(SLOW_GRADING_TASK)
        )
        tasks.logger.info(
            "[SingleSampleEval] run %s handed to the slow lane: %s",
            kwargs["evaluation_record_id"],
            reason,
        )
        return {
            "status": "handed_off",
            "evaluation_record_id": kwargs["evaluation_record_id"],
            "lane": LANE_SLOW,
        }
    except Exception as exc:  # noqa: BLE001 - grade on the quick lane instead
        tasks.logger.warning(
            "[SingleSampleEval] slow-lane check failed for run %s, grading here: %s",
            kwargs.get("evaluation_record_id"),
            exc,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return None


def _grading_timed_out(db, dispatch_eval_id: str) -> bool:
    """Whether a judge call of the grading ran into a time limit: one of its
    rows records a timeout (``call_deadline.is_timeout_error``)."""
    from ai_services.call_deadline import is_timeout_error
    from models import TaskEvaluation

    rows = (
        db.query(TaskEvaluation.error_type, TaskEvaluation.error_message)
        .filter(
            TaskEvaluation.evaluation_id == dispatch_eval_id,
            TaskEvaluation.error_message.isnot(None),
        )
        .all()
    )
    return any(is_timeout_error(row[0], row[1]) for row in rows)


def _record_grading_timeout(
    db,
    dispatch_eval_id: str,
    *,
    lane: str,
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    only_if_rows_timed_out: bool = False,
) -> None:
    """Mark a finished grading that timed out (``eval_metadata.timed_out``)
    and queue its regrade on the slow lane (:func:`regrade_timed_out_grading`),
    which grades the configs still without a grade and nothing when there is
    none (``immediate_eval_dispatch.timed_out_configs``): at once after a quick-lane
    timeout, after :data:`SLOW_LANE_REGRADE_DELAY_SECONDS` after a slow-lane
    one, so the retry runs well within the hour without waiting for the
    hourly sweep (which stays the backstop). ``only_if_rows_timed_out``: a
    grading that ran to its end, marked only when one of its rows records a
    timeout (:func:`_grading_timed_out`). Best-effort: the grading is
    settled already."""
    try:
        from immediate_eval_dispatch import LANE_QUICK, TIMED_OUT_KEY, _dispatch_task
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        if only_if_rows_timed_out and not _grading_timed_out(db, dispatch_eval_id):
            return
        run = db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        if run is None:
            return
        meta = dict(run.eval_metadata or {})
        meta[TIMED_OUT_KEY] = True
        run.eval_metadata = meta
        flag_modified(run, "eval_metadata")
        db.commit()
        if not annotation_id:
            return
        delay = 0 if lane == LANE_QUICK else SLOW_LANE_REGRADE_DELAY_SECONDS
        _dispatch_task(
            REGRADE_TIMED_OUT_TASK,
            {
                "project_id": str(project_id),
                "task_id": str(task_id),
                "annotation_id": str(annotation_id),
            },
            _queue_for(REGRADE_TIMED_OUT_TASK),
            countdown=delay,
        )
        tasks.logger.info(
            "[SingleSampleEval] run %s timed out on the %s lane; regrade on the "
            "slow lane queued in %d s",
            dispatch_eval_id,
            lane,
            delay,
        )
    except Exception as exc:  # noqa: BLE001
        tasks.logger.warning(
            "[SingleSampleEval] could not record the timeout of run %s: %s",
            dispatch_eval_id,
            exc,
        )
        try:
            db.rollback()
        except Exception:
            pass


@app.task(name=REGRADE_TIMED_OUT_TASK, bind=True)
def regrade_timed_out_grading(
    self, project_id: str, task_id: str, annotation_id: str
) -> Dict[str, Any]:
    """Grade an answer again after its grading timed out.

    ``ensure_immediate_evaluation_outcome`` sends it to the slow lane, since
    its last grading timed out (``grading_lane``), grades only the configs
    of a partly graded answer still without a grade, and skips it when it
    was graded or is in flight meanwhile. Nothing is dispatched once
    ``SLOW_LANE_MAX_TIMEOUTS`` slow gradings of the answer timed out."""
    from immediate_eval_dispatch import (
        SLOW_LANE_MAX_TIMEOUTS,
        TIMEOUT_RETRY_TRIGGER,
        ensure_immediate_evaluation_outcome,
        slow_lane_timeout_counts,
    )
    from project_models import Annotation, Project, Task

    db = tasks.SessionLocal()
    try:
        project = (
            db.query(Project)
            .filter(Project.id == project_id, Project.deleted_at.is_(None))
            .first()
        )
        task = db.query(Task).filter(Task.id == task_id).first()
        annotation = db.query(Annotation).filter(Annotation.id == annotation_id).first()
        if project is None or task is None or annotation is None:
            return {"status": "skipped", "reason": "not_found"}
        if (
            slow_lane_timeout_counts(db, project.id, [annotation]).get(
                str(annotation.id), 0
            )
            >= SLOW_LANE_MAX_TIMEOUTS
        ):
            return {"status": "skipped", "reason": "slow_lane_timeouts"}
        outcome = ensure_immediate_evaluation_outcome(
            db, project, task, annotation, trigger=TIMEOUT_RETRY_TRIGGER
        )
        return {"status": outcome.status, "evaluation_record_id": outcome.run_id}
    except Exception as exc:  # noqa: BLE001 - the hourly sweep is the backstop
        tasks.logger.warning(
            "regrade_timed_out_grading: annotation %s failed: %s", annotation_id, exc
        )
        db.rollback()
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


def _run_single_sample_evaluation(
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
    lane: str = "quick",
) -> Dict[str, Any]:
    """
    Run evaluation for a single annotation against configured metrics via Celery.

    This is the unified immediate evaluation task that replaces both the synchronous
    compute_metric_value() approximations and the specialized run_immediate_falloesung task.
    All metrics use real implementations (NLTK BLEU, rouge-score, bert-score, etc.).

    Args:
        evaluation_record_id: UUID for the TaskEvaluation record
        project_id: Project ID
        task_id: Task ID
        annotation_id: Annotation ID
        evaluation_configs: List of evaluation config dicts with metric, prediction_fields, reference_fields
        annotation_results: Dict mapping from_name -> extracted annotation value
        task_data: Task data dict for reference field lookup
        organization_id: Organization ID for API key resolution
        user_id: User ID for API key resolution
    """
    import uuid
    from datetime import datetime, timezone

    db = tasks.SessionLocal()
    try:
        if lane == "slow":
            from immediate_eval_dispatch import IN_FLIGHT_RUN_STATUSES
            from models import EvaluationRun

            status = (
                db.query(EvaluationRun.status)
                .filter(EvaluationRun.id == evaluation_record_id)
                .scalar()
            )
            if status is not None and status not in IN_FLIGHT_RUN_STATUSES:
                tasks.logger.info(
                    "[SingleSampleEval] run %s is %s already; nothing to grade",
                    evaluation_record_id,
                    status,
                )
                return {
                    "status": "skipped",
                    "reason": "run_finished",
                    "evaluation_record_id": evaluation_record_id,
                }
        if lane == "quick":
            handed_off = _hand_off_to_slow_lane(
                db,
                dict(
                    evaluation_record_id=evaluation_record_id,
                    project_id=project_id,
                    task_id=task_id,
                    annotation_id=annotation_id,
                    evaluation_configs=evaluation_configs,
                    annotation_results=annotation_results,
                    task_data=task_data,
                    organization_id=organization_id,
                    user_id=user_id,
                ),
            )
            if handed_off is not None:
                return handed_off

        from app_version import app_version
        from models import EvaluationRun
        from project_models import Project

        # Phase 6.4: snapshot the project's schema state at run-start so
        # historical evaluations stay reproducible even if label_config or
        # evaluation_config is edited later. Without this, a paper citing
        # a benchmark score has no way to reconstruct which schema
        # produced the number.
        project_for_snapshot = (
            db.query(Project).filter(Project.id == project_id).first()
        )
        # The project's release mode decides, for every config alike,
        # whether this grading is released or waits for a teacher
        # (grading_basis.apply_release_mode); the failure handlers below hold
        # committed rows with the same configs.
        if project_for_snapshot is not None:
            from grading_basis import apply_release_mode, project_release_mode

            evaluation_configs = apply_release_mode(
                evaluation_configs,
                project_release_mode(project_for_snapshot, evaluation_configs),
            )
        run_provenance: Dict[str, Any] = {}
        if project_for_snapshot is not None:
            run_provenance = {
                "label_config_version": getattr(
                    project_for_snapshot, "label_config_version", None
                ),
                "evaluation_config_snapshot": project_for_snapshot.evaluation_config,
                # The deployed image tag (shared/app_version.py); None in
                # tests and bare local runs. WORKER_IMAGE_TAG, read here
                # before, was set by no deployment, so every run said
                # "unknown".
                "app_version": app_version(),
                "spacy_de_model_version": "de_core_news_md@3.7.0",
            }

        # The one rule for what a grading on submit runs
        # (immediate_eval_dispatch.immediate_configs): every automatic method
        # except human Korrektur and a metric whose feature flag is off for
        # the submitter. The dispatcher lists the same configs; a run listed
        # by another path loses the ones left out here (below), so the
        # polling endpoint's completion detection stays exact.
        from immediate_eval_dispatch import immediate_configs

        eligible_configs = immediate_configs(db, user_id, evaluation_configs)

        # Per-dispatch EvaluationRun. The API pre-creates this row at dispatch
        # (so polling finds the expected method list immediately); get-or-create
        # here so the worker is robust whether or not it already exists. The
        # worker additionally stamps run_provenance (worker image tag, schema
        # snapshot) which the API can't know.
        from immediate_eval_dispatch import GRADING_STARTED_KEY
        from sqlalchemy.orm.attributes import flag_modified

        run_provenance[GRADING_STARTED_KEY] = datetime.now(timezone.utc).isoformat()
        dispatch_eval_id = evaluation_record_id
        configs_meta = [
            {
                "id": c.get("id", c.get("metric", "")),
                "metric": c.get("metric", ""),
                "display_name": c.get("display_name", c.get("metric", "")),
            }
            for c in eligible_configs
        ]
        eval_run = (
            db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        )
        if eval_run is None:
            eval_run = EvaluationRun(
                id=dispatch_eval_id,
                project_id=project_id,
                model_id="immediate",
                evaluation_type_ids=[c.get("metric", "") for c in eligible_configs],
                status="running",
                created_by=user_id or "system",
                eval_metadata={
                    "evaluation_type": "immediate",
                    "expected_config_count": len(eligible_configs),
                    "configs": configs_meta,
                    **run_provenance,
                },
                metrics={},
            )
            db.add(eval_run)
            db.flush()
        else:
            # Pre-created by the API — fold in worker-only provenance and make
            # sure the expected-config list is present for completion detection.
            meta = dict(eval_run.eval_metadata or {})
            meta.update(run_provenance)
            meta.setdefault("evaluation_type", "immediate")
            if not meta.get("configs"):
                meta["configs"] = configs_meta
                meta["expected_config_count"] = len(eligible_configs)
            else:
                # A listed method this grading does not run (e.g. a metric of
                # a feature flag that is off for the submitter) is no method
                # of this run: the modal would show it as skipped for a
                # reason it never had.
                run_ids = {c["id"] for c in configs_meta}
                listed = [
                    c
                    for c in meta["configs"]
                    if isinstance(c, dict) and (c.get("id") or c.get("metric")) in run_ids
                ]
                if len(listed) != len(meta["configs"]):
                    meta["configs"] = listed
                    meta["expected_config_count"] = len(listed)
            eval_run.eval_metadata = meta
            eval_run.status = "running"
            flag_modified(eval_run, "eval_metadata")
            db.flush()

        # Extension hook: grading dispatch policy (see helper above). Runs
        # BEFORE judge runs / jobs are built so an overridden judge model is
        # what actually grades AND what EvaluationJudgeRun.judge_model_id
        # records. On policy failure we log and keep the dispatched values —
        # a metered grading then fails loud on key resolution rather than
        # silently spending the wrong key.
        _policy_fn = tasks._get_grading_dispatch_policy_fn()
        org_billing_authorized = False
        billing_block = None
        if _policy_fn is not None:
            try:
                _policy_res = _policy_fn(
                    db,
                    project=project_for_snapshot,
                    user_id=user_id,
                    organization_id=organization_id,
                    configs=eligible_configs,
                    evaluation_run_id=dispatch_eval_id,
                    eval_metadata=eval_run.eval_metadata or {},
                )
                (
                    organization_id,
                    eligible_configs,
                    org_billing_authorized,
                    billing_block,
                ) = tasks._unpack_grading_dispatch_policy(_policy_res)
            except Exception as policy_err:  # defensive — see comment above
                tasks.logger.error(
                    f"[SingleSampleEval] grading dispatch policy failed for "
                    f"{dispatch_eval_id}: {policy_err}"
                )

        if billing_block:
            # The policy refused this grading (e.g. nobody may pay for it).
            # Fail the run with the reason instead of grading on some other
            # key: no judge runs, no jobs. The finalize hook still runs, like
            # on every other failure, so a claimed slot is released.
            reason = billing_block.get("reason") or "blocked"
            tasks.logger.warning(
                "[SingleSampleEval] grading %s blocked by the dispatch policy: %s",
                dispatch_eval_id,
                reason,
            )
            tasks._fail_blocked_immediate_run(
                db,
                dispatch_eval_id,
                f"billing_blocked:{reason}",
                extra_metadata={
                    **run_provenance,
                    "billing_block": {
                        **billing_block,
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                    },
                },
                new_run_fields={
                    "project_id": project_id,
                    "evaluation_type_ids": [
                        c.get("metric", "") for c in eligible_configs
                    ],
                    "created_by": user_id or "system",
                    "eval_metadata": {
                        "evaluation_type": "immediate",
                        "expected_config_count": len(eligible_configs),
                        "configs": configs_meta,
                    },
                },
            )
            tasks._run_grading_finalize_hook(dispatch_eval_id, False)
            return {
                "status": "blocked",
                "evaluation_record_id": evaluation_record_id,
                "block": billing_block,
            }

        # Every TaskEvaluation row needs a judge_run_id (NOT NULL since
        # migration 043). CRITICAL: the unique constraint uq_task_evaluations_cell
        # keys on (evaluation_id, judge_run_id, generation_id, annotation_id,
        # field_name, created_by). Immediate eval writes a BARE field_name and
        # all configs grade the SAME annotation, so every config here shares
        # (annotation_id, field_name) — the ONLY field left to differentiate
        # rows is judge_run_id. So each config gets its OWN judge_run with a
        # distinct run_index; sharing one catch-all judge_run would make the
        # 2nd+ config on a field collide and silently drop. (Batch eval instead
        # encodes the config id into field_name; immediate keeps the bare name
        # so the modal can group by the real field.)
        from models import EvaluationJudgeRun

        # Per-dispatch cache so a config resolved once (or revisited on a retry
        # within the same dispatch) reuses the judge_run it already created
        # instead of issuing a second INSERT.
        _judge_run_by_idx: Dict[int, str] = {}

        def _get_or_create_judge_run_for_config(cfg: Dict[str, Any], idx: int) -> str:
            if idx in _judge_run_by_idx:
                return _judge_run_by_idx[idx]
            params = cfg.get("metric_parameters") or {}
            judge_model = params.get("judge_model")
            judges = params.get("judges")
            if isinstance(judges, list) and judges:
                judge_model = judges[0].get("judge_model_id") or judge_model

            # run_index doubles as a per-config disambiguator: each config gets a
            # distinct (evaluation_id, judge_model_id, run_index), hence a
            # distinct judge_run_id — what keeps the per-row
            # uq_task_evaluations_cell from colliding across configs. Look first
            # for a judge_run a prior dispatch already created for THIS config
            # (a resume reuses the same dispatch_eval_id), so we don't violate
            # uq_evaluation_judge_runs by re-inserting the same triple.
            existing = db.query(EvaluationJudgeRun).filter(
                EvaluationJudgeRun.evaluation_id == dispatch_eval_id,
                EvaluationJudgeRun.judge_model_id == judge_model,
                EvaluationJudgeRun.run_index == idx,
            ).first()
            if existing:
                # See _create_judge_run: revive a judge_run a prior cancel left
                # terminal so a resume regrades into a 'running' row, not a stale
                # 'failed'/'cancelled' one the finalizer would misread.
                if existing.status in ("failed", "cancelled"):
                    existing.status = "running"
                    existing.error_message = None
                    existing.completed_at = None
                    existing.started_at = datetime.now(timezone.utc)
                    db.commit()
                _judge_run_by_idx[idx] = existing.id
                return existing.id

            # LLM-judge configs capture the same _param_provenance snapshot as
            # run_evaluation (academic-rigor traceability). Deterministic
            # metrics have no judge model, so they skip that resolution and
            # store judge_model_id=NULL.
            snapshot = None
            if judge_model:
                judge_model_obj = (
                    db.query(tasks.DBLLMModel).filter(tasks.DBLLMModel.id == judge_model).first()
                )
                judge_recommended = (
                    getattr(judge_model_obj, "recommended_parameters", None) or None
                )
                judge_provenance: Dict[str, Dict[str, Any]] = {}
                for _k in ("temperature", "max_tokens", "seed"):
                    value, source, rec_at_trigger = tasks._resolve_param(
                        key=_k,
                        mode="evaluation",
                        model_recommended=judge_recommended,
                        project_cfg=None,
                        per_model_cfg=params,
                    )
                    judge_provenance[_k] = {
                        "value": value,
                        "source": source,
                        "recommended_at_trigger": rec_at_trigger,
                    }
                # The two post-resolution steps the bulk lane records too
                # (run_evaluation), so the snapshot shows what the judge is
                # actually sent: the per-metric max_tokens floor and the
                # per-model temperature constraint. The immediate compute
                # (_evaluate_llm_judge_single_impl) applies the same two.
                tasks._apply_metric_max_tokens_floor(
                    cfg.get("metric"),
                    judge_provenance["max_tokens"]["value"],
                    judge_provenance["max_tokens"]["source"],
                    judge_provenance,
                )
                judge_constraints = (
                    getattr(judge_model_obj, "parameter_constraints", None) or None
                )
                _clamped_temp, _temp_clamped_from = tasks.clamp_temperature_to_constraint(
                    judge_provenance["temperature"]["value"], judge_constraints
                )
                if _temp_clamped_from is not None:
                    judge_provenance["temperature"]["clamped_from"] = _temp_clamped_from
                    judge_provenance["temperature"]["value"] = _clamped_temp
                snapshot = dict(params)
                snapshot["_param_provenance"] = judge_provenance

            jr = EvaluationJudgeRun(
                id=str(uuid.uuid4()),
                evaluation_id=dispatch_eval_id,
                judge_model_id=judge_model,  # None for deterministic metrics
                run_index=idx,
                status="running",
                started_at=datetime.now(timezone.utc),
                metric_parameters_snapshot=snapshot,
            )
            db.add(jr)
            db.flush()
            _judge_run_by_idx[idx] = jr.id
            return jr.id

        # ---- Resolve each config into a self-contained job (main session) ----
        #
        # Everything that needs THIS session (judge_run get-or-create, which
        # races under parallelism) is done here, serially, before fan-out.
        # Prediction/reference resolution needs no DB, so it happens here too.
        # `prediction_fields` carries a literal field name, a
        # `human:<field>` / `model:<field>` prefix, or the bulk selectors
        # `__all_human__` / `__all_model__`. The shared resolver is the same
        # one the dispatcher uses to decide whether there is anything to
        # grade, so the two cannot disagree. Model-side selectors never
        # resolve: single-sample immediate eval has no model generations.
        from immediate_eval_dispatch import resolve_human_prediction_field
        from task_rubric_resolution import (
            RUBRIC_MISSING,
            is_rubric_judge,
            resolve_grading_rubric,
        )

        jobs: List[Dict[str, Any]] = []
        skipped_configs: List[Dict[str, Any]] = []
        rubric_task = None
        for idx, eval_cfg in enumerate(eligible_configs):
            metric_type = eval_cfg.get("metric", "")
            pred_fields = eval_cfg.get("prediction_fields", [])
            ref_fields = eval_cfg.get("reference_fields", [])
            metric_params = eval_cfg.get("metric_parameters") or {}

            # A sheet judge without a usable Bewertungsbogen would only write
            # an error row (the judge raises NoUsableRubricError). The shared
            # dispatch already holds such configs; this catches runs that
            # were dispatched another way, or a sheet that went away since.
            if is_rubric_judge(eval_cfg):
                if rubric_task is None:
                    from project_models import Task as _RubricTask

                    rubric_task = (
                        db.query(_RubricTask).filter(_RubricTask.id == task_id).first()
                    )
                if (
                    rubric_task is None
                    or resolve_grading_rubric(db, rubric_task, metric_params) is None
                ):
                    tasks.logger.warning(
                        "[SingleSampleEval] Skipping %s - no usable Bewertungsbogen "
                        "for task %s",
                        metric_type,
                        task_id,
                    )
                    skipped_configs.append({
                        "id": eval_cfg.get("id", metric_type),
                        "metric": metric_type,
                        "prediction_fields": list(pred_fields or []),
                        "reason": RUBRIC_MISSING,
                    })
                    continue

            prediction_field, prediction_value = resolve_human_prediction_field(
                eval_cfg, annotation_results
            )
            reference_value = None

            from metric_filters import task_data_value

            for rf in ref_fields:
                reference_value = task_data_value(task_data, rf)
                if reference_value is not None:
                    break

            if prediction_value is None:
                tasks.logger.warning(f"[SingleSampleEval] Skipping {metric_type} - no prediction value")
                skipped_configs.append({
                    "id": eval_cfg.get("id", metric_type),
                    "metric": metric_type,
                    "prediction_fields": list(pred_fields or []),
                    "reason": "no_prediction_value",
                })
                continue

            # Each config gets its OWN judge_run (distinct run_index) so the
            # per-row uq_task_evaluations_cell stays unique even though every
            # config grades the same annotation+field. Created here in the main
            # session (committed before fan-out) so worker threads resolve the FK.
            judge_run_id = _get_or_create_judge_run_for_config(eval_cfg, idx)

            jobs.append({
                "metric_type": metric_type,
                "metric_params": metric_params,
                # The selector that resolved, not the config's first one:
                # a config listing ``__all_model__`` first graded the answer
                # field, and the row says so (shared/current_scores.py keys
                # older rows by that field too).
                "field_name": prediction_field or (pred_fields[0] if pred_fields else "field"),
                "prediction_value": prediction_value,
                "reference_value": reference_value,
                "judge_run_id": judge_run_id,
                "evaluation_config_id": eval_cfg.get("id"),
                "record_id": str(uuid.uuid4()),
            })

        # Commit the setup rows (EvaluationRun, default + per-config judge_runs)
        # so the worker threads' own sessions can resolve them as FK targets.
        db.commit()

        # ---- Fan out: each job computes + persists in its OWN session on a
        # worker thread. LLM judges are I/O-bound, so wall-clock ≈ slowest
        # job, not the sum — which keeps a multi-method submit inside the
        # frontend's poll budget. No job loads an embedding model: the
        # semantic and factuality metrics are batch only
        # (metric_filters.BATCH_ONLY_METRICS, left out by immediate_configs). ----
        results = []
        if jobs:
            results = tasks._run_immediate_jobs_in_threads(
                jobs,
                dispatch_eval_id=dispatch_eval_id,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                organization_id=organization_id,
                user_id=user_id,
                task_data=task_data,
                org_billing_authorized=org_billing_authorized,
            )

        if not _complete_immediate_run(
            db,
            dispatch_eval_id,
            eligible_configs,
            graded=bool(jobs),
            skipped_configs=skipped_configs,
            annotation_id=annotation_id,
        ):
            tasks._hold_committed_gradings(db, dispatch_eval_id, eligible_configs)
            tasks._run_grading_finalize_hook(dispatch_eval_id, False)
            return {
                "status": "cancelled",
                "evaluation_record_id": evaluation_record_id,
                "results": results,
            }
        _settle_immediate_grading(
            db, dispatch_eval_id, results, project_id, task_id, annotation_id,
            graded=bool(jobs),
        )
        _report_missing_judge_keys(
            db, dispatch_eval_id, jobs, results, project_for_snapshot, task_id
        )
        if jobs:
            _record_grading_timeout(
                db,
                dispatch_eval_id,
                lane=lane,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                only_if_rows_timed_out=True,
            )

        return {
            "status": "completed",
            "evaluation_record_id": evaluation_record_id,
            "results": results,
        }

    except SoftTimeLimitExceeded:
        # The soft time limit fired (celery_queues: 420s on the quick lane);
        # the hard kill is 60s out. Do the minimum and get out: flag the row
        # so the frontend's 2s poller reports a real failure inside its 540s
        # ceiling, and have the answer graded again on the slow lane.
        tasks.logger.error(
            "[SingleSampleEval] soft time limit exceeded for run %s (%s lane)",
            evaluation_record_id,
            lane,
        )
        db.rollback()
        tasks._hold_committed_gradings(db, evaluation_record_id, evaluation_configs)
        tasks._mark_immediate_run_failed(
            db, evaluation_record_id, "Evaluation timed out"
        )
        tasks._run_grading_finalize_hook(evaluation_record_id, False)
        _record_grading_timeout(
            db,
            evaluation_record_id,
            lane=lane,
            project_id=project_id,
            task_id=task_id,
            annotation_id=annotation_id,
        )
        return {"status": "error", "message": "Evaluation timed out"}
    except Exception as e:
        tasks.logger.error(f"[SingleSampleEval] Task failed: {e}")
        db.rollback()
        tasks._hold_committed_gradings(db, evaluation_record_id, evaluation_configs)
        tasks._mark_immediate_run_failed(db, evaluation_record_id, str(e))
        tasks._run_grading_finalize_hook(evaluation_record_id, False)
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.task(name=HEAVY_LANE_TASK, bind=True)
def close_retired_heavy_lane(
    self,
    evaluation_record_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_id: Optional[str] = None,
    settled: bool = False,
    **_: Any,
) -> Dict[str, Any]:
    """Close a grading on submit whose semantic metrics an older release
    handed to the evaluation lane (``eval_metadata["heavy_lane"]``).

    Until core 2.118 the on-submit worker queued the semantic and factuality
    metrics of a grading here, and the run stayed open until they were in.
    They are batch only now (``metric_filters.BATCH_ONLY_METRICS``), so a
    message still queued when 2.118 is deployed computes nothing: each of
    its metrics without a row gets an error row saying so, and the run is
    completed with the rows it has. ``settled``: the interactive lane already
    settled the grading and told the student; otherwise it is settled as
    failed. A run no longer in flight is left alone. Remove this task once
    no deployment can hold such a message.
    """
    from immediate_eval_dispatch import (
        HEAVY_LANE_RETIRED,
        lock_in_flight_run,
        write_heavy_lane_error_rows,
    )

    db = tasks.SessionLocal()
    try:
        run = lock_in_flight_run(db, evaluation_record_id)
        if run is None:
            return {"status": "skipped", "evaluation_record_id": evaluation_record_id}
        write_heavy_lane_error_rows(db, run, HEAVY_LANE_RETIRED)
        _complete_immediate_run(
            db,
            run.id,
            evaluation_configs,
            graded=True,
            skipped_configs=[],
            annotation_id=annotation_id,
        )
        if not settled:
            tasks._run_grading_finalize_hook(run.id, False)
        return {"status": "closed", "evaluation_record_id": evaluation_record_id}
    finally:
        db.close()


# Phase 5: _evaluate_falloesung_single moved to
# benger-extended/benger_extended/workers/falloesung_tasks.evaluate_falloesung_single
# and dispatched via the metric registry hook. See the
# llm_judge_falloesung branch in run_single_sample_evaluation above.


def _run_immediate_jobs_in_threads(
    jobs: List[Dict[str, Any]], **job_kwargs: Any
) -> List[Dict[str, Any]]:
    """Run the config jobs of one grading on submit side by side, one thread
    each (at most 8), and return their results in job order.

    Two things keep a slow or hanging judge from leaving the run ``running``
    for good, as Bewertungsbogen gradings on a custom endpoint did in
    production (hours, until someone cancelled them):

    - Each job runs in a copy of the task's context, so the provider-call
      deadline the worker sets for the task (``worker_celery`` task_prerun,
      ``ai_services.call_deadline``) caps its calls too. A new thread starts
      with an empty context, so before this the jobs' calls ran on their
      clients' own limits (a custom endpoint: 300 s per attempt and one
      retry), past the task's 420 s soft limit.
    - When the soft limit fires anyway, ``SoftTimeLimitExceeded`` (raised in
      this thread, which waits for the jobs) is no job's error: it propagates,
      and the pool is left without waiting for the jobs still running, so the
      task's handler marks the run failed before the hard kill. Waiting for
      them, as leaving a ``with ThreadPoolExecutor()`` block does, ran into the
      hard kill, which ends the process before anything is recorded.
    """
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=min(len(jobs), 8))
    finished = False
    try:
        futures = [
            pool.submit(
                contextvars.copy_context().run,
                tasks._run_immediate_config_job,
                job=job,
                **job_kwargs,
            )
            for job in jobs
        ]
        results = []
        for fut in futures:
            try:
                results.append(fut.result())
            except SoftTimeLimitExceeded:
                raise
            except Exception as e:  # defensive — the job fn catches its own
                tasks.logger.error(f"[SingleSampleEval] config job crashed: {e}")
                results.append({"status": "error", "error": str(e)})
        finished = True
        return results
    finally:
        pool.shutdown(wait=finished, cancel_futures=not finished)


def _run_immediate_config_job(
    *,
    job: Dict[str, Any],
    dispatch_eval_id: str,
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    organization_id: Optional[str],
    user_id: Optional[str],
    task_data: Dict[str, Any],
    org_billing_authorized: bool = False,
) -> Dict[str, Any]:
    return tasks._run_immediate_config_job_impl(
        job=job,
        dispatch_eval_id=dispatch_eval_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        organization_id=organization_id,
        user_id=user_id,
        task_data=task_data,
        org_billing_authorized=org_billing_authorized,
    )


def _evaluate_llm_judge_single(
    db, record_id, immediate_eval_id, project_id, task_id,
    annotation_id, user_id, field_name, metric_type, prediction,
    reference, metric_params, organization_id,
    judge_run_id: Optional[str] = None,
    evaluation_config_id: Optional[str] = None,
    org_billing_authorized: bool = False,
):
    return tasks._evaluate_llm_judge_single_impl(
        db, record_id, immediate_eval_id, project_id, task_id,
        annotation_id, user_id, field_name, metric_type, prediction,
        reference, metric_params, organization_id,
        judge_run_id=judge_run_id,
        evaluation_config_id=evaluation_config_id,
        org_billing_authorized=org_billing_authorized,
    )
