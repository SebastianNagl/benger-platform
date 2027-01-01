"""Single-sample / immediate evaluation orchestration (worker).

Extracted from ``services/workers/tasks.py`` as part of the structural
decomposition of that module. Behavior-preserving move: the function body is
byte-identical to the original, except that references to ``tasks``-module
globals (``SessionLocal``, ``logger``, monkeypatched helpers, etc.) are
resolved through the ``tasks`` module at call time so that test monkeypatches
like ``patch("tasks.SessionLocal")`` continue to apply.

``run_single_sample_evaluation`` lives in ``worker_tasks/immediate_grading.py``
(re-exported from ``tasks``); its parallel per-config worker,
``_run_immediate_config_job``, lives here and is invoked via the
``tasks._run_immediate_config_job`` wrapper.
"""

from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

import tasks
from grading_basis import holds_first_grading, stamp_grading_basis
from session_transactions import end_transaction
from evaluation.inline_judges import (
    accepts_keyword,
    aggregates_runs,
    feature_disabled_metrics,
    inactive_inline_judge_owner,
    resolve_inline_judge,
)
from extension_activation import ExtensionInactive
from task_rubric_resolution import NoUsableRubricError, is_rubric_judge


def held_on_submit(metrics: Any, config: Dict[str, Any]) -> Any:
    """``metrics`` with the held draft for a config that holds its grading
    on submit (``holds_first_grading``), else ``metrics`` unchanged."""
    if not holds_first_grading(config):
        return metrics
    return stamp_grading_basis(metrics, config, on_submit=True)


def _hold_written_row(db, record_id: str, config: Dict[str, Any]) -> None:
    """Store the held draft on the row an overlay writer just committed for a
    config that holds its grading on submit (``holds_first_grading``)."""
    if not holds_first_grading(config):
        return
    from sqlalchemy.orm.attributes import flag_modified

    from models import TaskEvaluation

    try:
        db.expire_all()
        row = db.query(TaskEvaluation).filter(TaskEvaluation.id == record_id).first()
        if row is None:
            return
        stamped = stamp_grading_basis(row.metrics, config, on_submit=True)
        if stamped is not row.metrics:
            row.metrics = stamped
            flag_modified(row, "metrics")
            db.commit()
    except Exception as err:
        tasks.logger.error(
            "[SingleSampleEval] held draft of row %s failed: %s", record_id, err
        )
        try:
            db.rollback()
        except Exception:
            pass


_FALLOESUNG_MISSING = (
    "Metric 'llm_judge_falloesung' requires the benger_extended package; it "
    "is not installed (or was refused) in this worker. Configure the project "
    "to use a different LLM-judge metric or load the extended edition."
)


def _falloesung_available() -> bool:
    """Whether the overlay's Falllösung surface may run for this task."""
    import extension_registry

    return extension_registry.first_worker_attr("get_falloesung_compute_fn") is not None


def _with_judge_max_tokens(
    db, metric_type: str, metric_params: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """``metric_params`` with the judge's ``max_tokens`` the bulk lane and the
    judge run's provenance snapshot use: tier-resolved against the judge
    model's recommendation, then lifted to the metric's floor. Only metrics
    with a floor get the key; an explicit ``max_tokens`` stays as given."""
    if metric_type not in tasks.METRIC_MAX_TOKENS_FLOOR:
        return metric_params
    params = metric_params or {}
    judge_model = params.get("judge_model")
    judges = params.get("judges")
    if isinstance(judges, list) and judges:
        judge_model = judges[0].get("judge_model_id") or judge_model
    judge_model_obj = (
        db.query(tasks.DBLLMModel).filter(tasks.DBLLMModel.id == judge_model).first()
        if judge_model
        else None
    )
    value, source, _rec = tasks._resolve_param(
        key="max_tokens",
        mode="evaluation",
        model_recommended=getattr(judge_model_obj, "recommended_parameters", None) or None,
        project_cfg=None,
        per_model_cfg=params,
    )
    value = tasks._apply_metric_max_tokens_floor(metric_type, value, source)
    if value is None or value == params.get("max_tokens"):
        return metric_params
    return {**params, "max_tokens": value}


#: The keyword an overlay judge hook names to receive the judge's AI
#: service from the platform (core 2.145): the Falllösung compute hook
#: (``get_falloesung_compute_fn``) and an inline judge's ``evaluate_single``.
READY_JUDGE_KEYWORD = "ai_service"


def takes_ready_judge(fn: Any) -> bool:
    """Whether the overlay hook ``fn`` names :data:`READY_JUDGE_KEYWORD` as a
    parameter of its own. A ``**kwargs`` catch-all does not count: such a
    hook resolves its key itself, as before, and must keep doing so."""
    import inspect

    try:
        return READY_JUDGE_KEYWORD in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def ready_judge_service(
    db,
    *,
    metric_type: str,
    params: Optional[Dict[str, Any]],
    user_id: Optional[str],
    organization_id: Optional[str],
    project_id: Optional[str],
    org_billing_authorized: bool,
):
    """The AI service of the judge ``params`` name, with the caller's key
    resolved by the platform, for an overlay hook that takes it
    (:func:`takes_ready_judge`). The same resolution as the platform's own
    judges (``judge_evaluator.build_immediate_judge``): the judge model row, a
    retired official judge refused, the user's, the group's or the org's key.
    Raises :class:`JudgeFailedError` (``auth``) when no key is found, so the
    config gets the auth error row the platform's judges write."""
    from evaluation.judge_evaluator import JudgeFailedError, build_immediate_judge

    evaluator, provider = build_immediate_judge(
        db,
        metric_type=metric_type,
        params=params or {},
        user_id=user_id,
        organization_id=organization_id,
        project_id=project_id,
        org_billing_authorized=org_billing_authorized,
    )
    if not evaluator.ai_service:
        raise JudgeFailedError(
            f"No AI service available for LLM judge ({provider})", error_type="auth"
        )
    return evaluator.ai_service


def _error_row_fields(error: Exception, metric_type: str) -> Dict[str, Any]:
    """``metrics`` and the call columns of the error row a failed config of a
    grading on submit writes.

    A judge that produced no score (:class:`JudgeFailedError`) gets the row
    a batch run writes for it (``_build_multidim_judge_row_metrics`` and
    ``_llm_judge_columns_from_result``): its ``error_type``, the call
    metadata with the retries, the raw answer and the reasoning. A package
    switched off gets its ``feature_disabled`` blob; anything else a blob
    with the error text.
    """
    from evaluation.judge_evaluator import JudgeFailedError

    if isinstance(error, ExtensionInactive):
        return {"metrics": feature_disabled_metrics(metric_type, error.package)}
    if isinstance(error, JudgeFailedError):
        failure = dict(error.failure or {})
        meta = failure.get("_call_metadata")
        failure["_call_metadata"] = {
            **(meta if isinstance(meta, dict) else {}),
            "error_type": error.error_type,
        }
        reasoning = tasks._pop_judge_reasoning(failure)
        metrics, _ = tasks._build_multidim_judge_row_metrics(
            failure, metric_type, str(error)
        )
        return {
            "metrics": metrics,
            "judge_prompts_used": failure.get("_judge_prompts_used"),
            "raw_reasoning": reasoning,
            **tasks._llm_judge_columns_from_result(failure),
        }
    return {
        "metrics": {
            metric_type: {
                "value": None,
                "method": metric_type,
                "details": {},
                "error": str(error),
                # A stable reason for readers that must not show the
                # developer text (participants).
                **(
                    {"error_code": error.code}
                    if isinstance(error, NoUsableRubricError)
                    else {}
                ),
            }
        }
    }


_GRADE_ROWS_OF_RUN = "grade_rows_of_run"


def _drop_rows_once_run_cancelled(db, evaluation_id: str) -> Callable[[], bool]:
    """Keep ``db`` from writing a grade row into run ``evaluation_id`` once
    the run was cancelled, and return whether it dropped one.

    Every writer of a grading on submit commits through the job's session:
    the deterministic and error rows here, the platform judges and the
    overlay writers (Falllösung, inline judges). Before a flush that adds a
    ``TaskEvaluation`` of this run, the run row is locked and its status
    read (``tasks._run_accepts_rows``, the check of the batch cells), so a
    cancel either lands before (the row is dropped) or waits for the commit.
    Any other row the session writes (usage, billing) is left alone.
    """
    dropped: List[Any] = []
    db.info[_GRADE_ROWS_OF_RUN] = (str(evaluation_id), dropped)
    return lambda: bool(dropped)


@event.listens_for(Session, "before_flush")
def _drop_grade_rows_of_cancelled_run(session, _context, _instances) -> None:
    guard = session.info.get(_GRADE_ROWS_OF_RUN)
    if guard is None:
        return
    evaluation_id, dropped = guard
    from models import TaskEvaluation

    rows = [
        obj
        for obj in session.new
        if isinstance(obj, TaskEvaluation) and str(obj.evaluation_id) == evaluation_id
    ]
    if rows and not tasks._run_accepts_rows(session, evaluation_id):
        for row in rows:
            session.expunge(row)
        dropped.extend(rows)


def write_grading_row(db, row: Dict[str, Any]) -> str:
    """Write one row of a grading on submit in a short transaction of its
    own and say what the row's cell holds afterwards.

    The judge ran with no transaction open (``session_transactions``), so
    another grading of the same cell may have written it meanwhile: a
    Celery redelivery, the sweep's retry of a run still in flight, or a
    concurrent duplicate of the job. The write is therefore the batch
    cells' upsert (``tasks._bulk_upsert_task_evaluations``) on the cell key
    (run, judge run, annotation, field): a grade already there stays, a
    retryable error row an earlier attempt left is replaced, and no second
    row lands. It starts by locking the run row (``tasks._run_accepts_rows``),
    which every writer of the run takes before it writes, so two writers of
    one cell take turns; a cancelled run takes no row (counted for
    :func:`_drop_rows_once_run_cancelled`).

    Returns ``"written"``, ``"graded"`` (the cell holds a grade another
    attempt stored), ``"error"`` (it holds an error row that stays) or
    ``"cancelled"``.
    """
    evaluation_id = str(row["evaluation_id"])
    if not tasks._run_accepts_rows(db, evaluation_id):
        db.commit()
        guard = db.info.get(_GRADE_ROWS_OF_RUN)
        if guard is not None and guard[0] == evaluation_id:
            guard[1].append(row)
        return "cancelled"
    _, _, _, written = tasks._bulk_upsert_task_evaluations(db, [row])
    outcome = "written" if written else _cell_state(db, row)
    db.commit()
    return outcome


def _cell_state(db, row: Dict[str, Any]) -> str:
    """``"graded"`` when the cell of ``row`` holds a row without an error,
    else ``"error"``."""
    from models import TaskEvaluation

    existing = (
        db.query(TaskEvaluation.error_message)
        .filter(
            TaskEvaluation.evaluation_id == row["evaluation_id"],
            TaskEvaluation.judge_run_id == row.get("judge_run_id"),
            TaskEvaluation.annotation_id.is_(None)
            if row.get("annotation_id") is None
            else TaskEvaluation.annotation_id == row["annotation_id"],
            TaskEvaluation.generation_id.is_(None)
            if row.get("generation_id") is None
            else TaskEvaluation.generation_id == row["generation_id"],
            TaskEvaluation.field_name == row.get("field_name"),
        )
        .first()
    )
    return "graded" if existing is not None and existing.error_message is None else "error"


def written_result(outcome: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """``result`` (the job's result for the row it computed) as the outcome
    of :func:`write_grading_row` makes it, which is what
    ``_settle_immediate_grading`` settles the grading on (any ``error``
    result: no successful grading, no "grade received" notice, the finalize
    hook voids a metered ledger row):

    * ``written``: ``result`` unchanged, the row landed.
    * ``graded``: ``completed`` with ``already_graded: True`` and no score,
      whether this job graded or failed: the cell holds the grade another
      attempt stored, which stands for this job as well.
    * ``error``: this job's error, or, when this job graded but the cell
      keeps a terminal error row of another attempt, an ``error`` result
      saying so (the stored row, not this job's computation, is what the
      student sees).
    * ``cancelled``: ``result`` unchanged here; the caller
      (:func:`_run_immediate_config_job_impl`) reports ``cancelled``.
    """
    if outcome == "graded":
        return {
            "status": "completed",
            "record_id": result.get("record_id"),
            "metric": result.get("metric"),
            "already_graded": True,
        }
    if outcome == "error" and result.get("status") != "error":
        return {
            "status": "error",
            "record_id": result.get("record_id"),
            "metric": result.get("metric"),
            "error": "the cell keeps an error row of another attempt",
        }
    return result


def _with_case_facts(db, project_id, task_data, config, evaluation_id) -> Dict[str, Any]:
    """``task_data`` with the case facts under ``sachverhalt``, the key the
    extension judges (Falllösung, feedback, Bewertungsbogen) read
    themselves: found where the config or the project's generation prompts
    put them (``shared/case_facts.py``), e.g. under ``Aufgabe`` in ZJS
    Fälle. Unchanged when no facts are found; a judge that reads facts and
    finds none although the task has a facts-like field is counted on the
    run (``eval_metadata.gradings_without_facts``)."""
    from case_facts import missing_facts_fields, prompt_facts_paths, with_case_facts
    from evaluation.cell_evaluator import _project_generation_config, _resolve_case_facts

    data = task_data if isinstance(task_data, dict) else {}
    prompt_paths = prompt_facts_paths(_project_generation_config(db, project_id))
    facts = _resolve_case_facts(data, config, prompt_paths)
    if not facts and missing_facts_fields(data, config, prompt_paths):
        tasks._record_gradings_without_facts(db, evaluation_id, 1)
    return with_case_facts(task_data, facts)


def _run_immediate_config_job_impl(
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
    """Compute + persist a single immediate-eval config in its OWN DB session.

    Run on a worker thread by ``run_single_sample_evaluation`` so multiple
    (I/O-bound) LLM-judge configs evaluate concurrently — wall-clock ≈ the
    slowest config, not the sum. Each thread owns its session (SQLAlchemy
    sessions are not thread-safe); the shared ``EvaluationRun`` +
    ``EvaluationJudgeRun`` rows were committed by the caller before fan-out,
    so the FKs resolve. ALWAYS returns a result dict (never raises) so one
    failing config can't poison its siblings or leave the run stuck.

    A run cancelled while the config graded gets no row from it
    (:func:`_drop_rows_once_run_cancelled`); the result is then
    ``cancelled``, neither a grade nor an error.
    """
    db = tasks.SessionLocal()
    # Loaded rows (the task's sheet) stay readable after the commits that end
    # a read transaction before slow judge calls, without a lazy reload on
    # this session from another thread (as the bulk cells do).
    db.expire_on_commit = False
    try:
        run_cancelled = _drop_rows_once_run_cancelled(db, dispatch_eval_id)
        result = _persist_config_job(
            db,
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
    finally:
        db.close()
    if run_cancelled():
        return {
            "status": "cancelled",
            "record_id": job["record_id"],
            "metric": job["metric_type"],
        }
    return result


def _persist_config_job(
    db,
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
    """Grade one config of a grading on submit in ``db`` and write its row
    (or its error row); see :func:`_run_immediate_config_job_impl`."""
    import inspect as _inspect

    metric_type = job["metric_type"]
    metric_params = job["metric_params"]
    field_name = job["field_name"]
    prediction_value = job["prediction_value"]
    reference_value = job["reference_value"]
    judge_run_id = job["judge_run_id"]
    evaluation_config_id = job.get("evaluation_config_id")
    record_id = job["record_id"]
    submit_config = {
        "id": evaluation_config_id,
        "metric": metric_type,
        "metric_parameters": metric_params,
    }

    # The task data an LLM judge receives, with the case facts resolved.
    judge_task_data = (
        _with_case_facts(db, project_id, task_data, submit_config, dispatch_eval_id)
        if metric_type.startswith("llm_judge_")
        else task_data
    )

    try:
        if metric_type == "llm_judge_falloesung":
            # Phase 5: delegate to the extended-registered Falllösung compute.
            # Community edition (no benger_extended) raises an informative
            # error rather than crashing.
            # Core 2.42: an inactive benger_extended (master flag off for
            # this task's caller/project) refuses instead of grading; a
            # package the registry refused is not used at all.
            import extension_registry

            falloesung_fn = extension_registry.require_worker_attr(
                "get_falloesung_compute_fn", missing=_FALLOESUNG_MISSING
            )()
            # Older extended packages may not accept judge_run_id /
            # evaluation_config_id; introspect and pass only what's supported.
            fn_params = set(_inspect.signature(falloesung_fn).parameters.keys())
            extra: Dict[str, Any] = {}
            if "judge_run_id" in fn_params:
                extra["judge_run_id"] = judge_run_id
            if "evaluation_config_id" in fn_params:
                extra["evaluation_config_id"] = evaluation_config_id
            if "org_billing_authorized" in fn_params:
                extra["org_billing_authorized"] = org_billing_authorized
            judge_params = _with_judge_max_tokens(db, metric_type, metric_params)
            if takes_ready_judge(falloesung_fn):
                # The platform resolves the key (inline_judges.py, "Ready
                # judge"); the hook then makes no read before its call.
                extra[READY_JUDGE_KEYWORD] = ready_judge_service(
                    db,
                    metric_type=metric_type,
                    params=judge_params,
                    user_id=user_id,
                    organization_id=organization_id,
                    project_id=project_id,
                    org_billing_authorized=org_billing_authorized,
                )
            # The judge call takes minutes: no transaction of the reads
            # above stays open meanwhile (session_transactions).
            end_transaction(db)
            outcome = falloesung_fn(
                db=db,
                record_id=record_id,
                immediate_eval_id=dispatch_eval_id,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                user_id=user_id,
                field_name=field_name,
                prediction=str(prediction_value),
                task_data=judge_task_data,
                metric_params=judge_params,
                organization_id=organization_id,
                **extra,
            )
            _hold_written_row(db, record_id, submit_config)
            return outcome

        elif (inline_judge := resolve_inline_judge(metric_type)) is not None:
            # Overlay judge without a score (see evaluation/inline_judges.py):
            # it persists its own row, like the Falllösung helper above. A
            # judge that aggregates runs is run by the platform instead
            # (below), through its compute.
            aggregating = aggregates_runs(inline_judge)
            entry_fn = inline_judge.compute if aggregating else inline_judge.evaluate_single
            fn_params = set(_inspect.signature(entry_fn).parameters.keys())
            extra = {}
            if "org_billing_authorized" in fn_params:
                extra["org_billing_authorized"] = org_billing_authorized
            if is_rubric_judge(
                {"metric": metric_type, "metric_parameters": metric_params}
            ) and accepts_keyword(entry_fn, "task_rubric"):
                # A sheet judge grades along the task's usable sheet; the
                # dispatch holds a grading without one, so a missing sheet
                # here (removed since) is the usual rubric_missing error row.
                from project_models import Task as _SheetTask
                from task_rubric_resolution import resolve_grading_rubric

                sheet_task = db.query(_SheetTask).filter(_SheetTask.id == task_id).first()
                task_rubric = (
                    resolve_grading_rubric(db, sheet_task, metric_params)
                    if sheet_task is not None
                    else None
                )
                if task_rubric is None:
                    raise NoUsableRubricError(task_id)
                extra["task_rubric"] = task_rubric
            judge_params = _with_judge_max_tokens(db, metric_type, metric_params)
            if aggregating:
                # A judge that combines several runs is run by the platform
                # itself (inline_judges.py, "Aggregated runs"), in this lane
                # as in the bulk cells.
                from evaluation.judge_evaluator import evaluate_inline_judge_single

                outcome = evaluate_inline_judge_single(
                    db,
                    inline_judge,
                    record_id=record_id,
                    immediate_eval_id=dispatch_eval_id,
                    judge_run_id=judge_run_id,
                    project_id=project_id,
                    task_id=task_id,
                    annotation_id=annotation_id,
                    user_id=user_id,
                    field_name=field_name,
                    metric_type=metric_type,
                    prediction=str(prediction_value),
                    task_data=judge_task_data,
                    metric_params=judge_params,
                    organization_id=organization_id,
                    evaluation_config_id=evaluation_config_id,
                    org_billing_authorized=org_billing_authorized,
                    task_rubric=extra.get("task_rubric"),
                )
                # evaluate_inline_judge_single held the row when it wrote it.
                return outcome
            if takes_ready_judge(inline_judge.evaluate_single):
                # The platform resolves the key (inline_judges.py, "Ready
                # judge"); the hook then makes no read before its call.
                extra[READY_JUDGE_KEYWORD] = ready_judge_service(
                    db,
                    metric_type=metric_type,
                    params=judge_params,
                    user_id=user_id,
                    organization_id=organization_id,
                    project_id=project_id,
                    org_billing_authorized=org_billing_authorized,
                )
            # The judge call takes minutes: no transaction of the reads
            # above stays open meanwhile (session_transactions).
            end_transaction(db)
            outcome = inline_judge.evaluate_single(
                db=db,
                record_id=record_id,
                immediate_eval_id=dispatch_eval_id,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                user_id=user_id,
                field_name=field_name,
                prediction=str(prediction_value),
                task_data=judge_task_data,
                metric_params=judge_params,
                organization_id=organization_id,
                judge_run_id=judge_run_id,
                evaluation_config_id=evaluation_config_id,
                metric=metric_type,
                **extra,
            )
            _hold_written_row(db, record_id, submit_config)
            return outcome

        elif (disabled_owner := inactive_inline_judge_owner(metric_type)) is not None:
            # The package that judges this metric is off for the task: refuse
            # (a feature_disabled row below) instead of a generic judge call.
            import extension_activation

            raise extension_activation.ExtensionInactive(disabled_owner)

        elif metric_type.startswith("llm_judge_"):
            # Other LLM judge metrics — LLMJudgeEvaluator persists its own row.
            return tasks._evaluate_llm_judge_single(
                db=db,
                record_id=record_id,
                immediate_eval_id=dispatch_eval_id,
                judge_run_id=judge_run_id,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                user_id=user_id,
                field_name=field_name,
                metric_type=metric_type,
                prediction=str(prediction_value),
                reference=str(reference_value) if reference_value else "",
                metric_params=metric_params,
                organization_id=organization_id,
                evaluation_config_id=evaluation_config_id,
                org_billing_authorized=org_billing_authorized,
            )

        else:
            # Deterministic metrics — SampleEvaluator with real implementations.
            from ml_evaluation.sample_evaluator import SampleEvaluator
            from ml_evaluation import extract_value

            field_configs = {field_name: {"type": "text"}}
            param_configs = (
                {field_name: {metric_type: metric_params}} if metric_params else {}
            )
            evaluator = SampleEvaluator(record_id, field_configs, param_configs)
            end_transaction(db)
            metric_result = evaluator._compute_metric_with_details(
                metric_name=metric_type,
                ground_truth=reference_value,
                prediction=prediction_value,
                answer_type="text",
                parameters=metric_params or None,
                task_data=task_data,
            )
            score_value = extract_value(metric_result) or 0.0

            eval_row = dict(
                id=record_id,
                evaluation_id=dispatch_eval_id,
                # This config's own judge_run (judge_model_id=None for
                # deterministic metrics) — distinct per config so the
                # per-row uq_task_evaluations_cell doesn't collide.
                judge_run_id=judge_run_id,
                task_id=task_id,
                annotation_id=annotation_id,
                generation_id=None,
                field_name=field_name,
                # Issue #111 / migration 057: discrete carrier of the config id.
                evaluation_config_id=evaluation_config_id,
                answer_type="text",
                ground_truth=str(reference_value) if reference_value else "",
                prediction=str(prediction_value) if prediction_value else "",
                metrics=held_on_submit(
                    {
                        metric_type: metric_result,  # Full {value, method, details}
                        "raw_score": float(score_value),
                    },
                    submit_config,
                ),
                passed=float(score_value) >= 0.5,
            )
            return written_result(
                write_grading_row(db, eval_row),
                {
                    "status": "completed",
                    "record_id": record_id,
                    "metric": metric_type,
                    "score": float(score_value),
                    "details": metric_result.get("details")
                    if isinstance(metric_result, dict)
                    else None,
                },
            )

    except Exception as e:
        tasks.logger.error(f"[SingleSampleEval] {metric_type} failed: {e}")
        try:
            db.rollback()
        except Exception:
            pass
        # Persist an error TaskEvaluation row for EVERY metric type so the
        # method shows as failed in the modal and the run still reaches a
        # terminal state (every expected config ends with a row). judge_run_id
        # is REQUIRED — the column is NOT NULL (migration 043), so omitting it
        # used to raise an IntegrityError that escaped and left the whole run
        # stuck "running". Falllösung routes through the extended helper (it
        # owns the canonical row shape); everything else writes a minimal row.
        # The overlay owns the canonical Falllösung row shape, but its code
        # runs only while its Falllösung surface is available for the task
        # (not refused, not switched off); otherwise the platform's row.
        if metric_type == "llm_judge_falloesung" and _falloesung_available():
            try:
                from benger_extended.workers.falloesung_tasks import (
                    _persist_falloesung_eval_error,
                )
                err_params = set(
                    _inspect.signature(_persist_falloesung_eval_error).parameters.keys()
                )
                err_kwargs: Dict[str, Any] = {
                    "eval_run_id": dispatch_eval_id,
                    "judge_run_id": judge_run_id,
                }
                if "evaluation_config_id" in err_params:
                    err_kwargs["evaluation_config_id"] = evaluation_config_id
                _persist_falloesung_eval_error(
                    db, record_id, project_id, task_id,
                    annotation_id, user_id or "system", field_name,
                    str(reference_value) if reference_value else "",
                    str(prediction_value) if prediction_value else "",
                    str(e),
                    **err_kwargs,
                )
            except ImportError:
                tasks.logger.warning(
                    "Falllösung error persistence skipped; benger_extended not installed"
                )
            except Exception as persist_err:
                tasks.logger.error(
                    "[SingleSampleEval] failed to persist falloesung error row: %s",
                    persist_err,
                )
        else:
            error_result = {
                "status": "error",
                "record_id": record_id,
                "metric": metric_type,
                "error": str(e),
            }
            try:
                return written_result(
                    write_grading_row(
                        db,
                        dict(
                            id=record_id,
                            evaluation_id=dispatch_eval_id,
                            judge_run_id=judge_run_id,
                            evaluation_config_id=evaluation_config_id,
                            task_id=task_id,
                            annotation_id=annotation_id,
                            generation_id=None,
                            field_name=field_name,
                            answer_type="text",
                            ground_truth=str(reference_value) if reference_value else "",
                            prediction=str(prediction_value) if prediction_value else "",
                            **_error_row_fields(e, metric_type),
                            error_message=str(e),
                            passed=False,
                        ),
                    ),
                    error_result,
                )
            except Exception as persist_err:
                tasks.logger.error(
                    "[SingleSampleEval] failed to persist error row for %s: %s",
                    metric_type,
                    persist_err,
                )
                try:
                    db.rollback()
                except Exception:
                    pass
        return {
            "status": "error",
            "record_id": record_id,
            "metric": metric_type,
            "error": str(e),
        }
