"""Evaluation run orchestrator: the run_evaluation task and the helpers that mark an immediate run failed.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import os
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import SQLAlchemyError

import tasks
from worker_celery import app


def _mark_immediate_run_failed(
    db,
    evaluation_record_id: str,
    message: str,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Flip a stuck immediate-eval run to ``failed``.

    Every error path used to leave the row on ``running``. That is not a cosmetic
    detail: the frontend poller keeps spinning until its own 540s ceiling and
    only then soft-fails, AND ``existing_immediate_run`` treats ``running`` as
    in-flight, so the hourly sweep never retries the annotation either. The
    dispatch path in shared/immediate_eval_dispatch.py already guards this same
    case; this is the worker-side half.

    Best-effort by construction — it runs while handling another exception, so a
    failure here must never mask the original error.

    ``extra_metadata`` is merged into ``eval_metadata`` (e.g. the
    ``billing_block`` of a grading the dispatch policy refused).
    """
    try:
        # Imported here, not at module scope: tasks.py keeps model + SQLAlchemy
        # imports lazy so `from tasks import app` stays ~1.7s and pulls no ML
        # (guarded by tests/test_tasks_import_lightness.py).
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        stuck = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == evaluation_record_id)
            .first()
        )
        if stuck and stuck.status == "running":
            stuck.status = "failed"
            meta = dict(stuck.eval_metadata or {})
            meta["error"] = message[:500]
            if extra_metadata:
                meta.update(extra_metadata)
            stuck.eval_metadata = meta
            flag_modified(stuck, "eval_metadata")
            db.commit()
            # Settle the run's judge_runs too (rows>0 → completed, else
            # failed) so a failed immediate run never strands children on
            # 'running' — same best-effort contract as the parent flip.
            tasks._finalize_judge_runs_by_rows(db, evaluation_record_id)
    except Exception as exc:  # pragma: no cover - defensive
        # Deliberately no rollback here: every caller has already rolled back
        # before calling this, and closes the session immediately afterwards in
        # its `finally`. Rolling back again would just add a confusing second
        # call on a session that is about to be discarded.
        tasks.logger.warning(
            "Could not mark immediate run %s failed: %s", evaluation_record_id, exc
        )


def _fail_blocked_immediate_run(
    db,
    evaluation_record_id: str,
    message: str,
    *,
    extra_metadata: Dict[str, Any],
    new_run_fields: Dict[str, Any],
) -> None:
    """Record an immediate run the grading dispatch policy refused as failed.

    The policy runs on the task session without a savepoint. When one of its
    queries fails, it still answers with a fail-closed block
    (``billing_check_failed``), but the transaction is aborted. So roll back
    first: the dispatchers commit the run as ``running`` before they queue
    the task, and :func:`_mark_immediate_run_failed` re-reads it. Without the
    rollback that write failed silently and the run stayed ``running``
    forever, which every retry path treats as in flight.

    The rollback also drops a run row this task only flushed (no dispatcher
    pre-created it). That row is written again, already failed, so the
    refusal stays visible.
    """
    try:
        db.rollback()
    except Exception as rollback_err:  # pragma: no cover - defensive
        tasks.logger.warning(
            "Rollback before marking blocked run %s failed: %s",
            evaluation_record_id,
            rollback_err,
        )
    try:
        from models import EvaluationRun

        exists = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == evaluation_record_id)
            .first()
            is not None
        )
        if not exists:
            meta = dict(new_run_fields.get("eval_metadata") or {})
            meta.update(extra_metadata)
            meta["error"] = message[:500]
            db.add(
                EvaluationRun(
                    id=evaluation_record_id,
                    project_id=new_run_fields["project_id"],
                    model_id="immediate",
                    evaluation_type_ids=new_run_fields.get("evaluation_type_ids")
                    or [],
                    status="failed",
                    created_by=new_run_fields.get("created_by") or "system",
                    eval_metadata=meta,
                    metrics={},
                )
            )
            db.commit()
            return
    except Exception as exc:
        tasks.logger.warning(
            "Could not record blocked immediate run %s: %s", evaluation_record_id, exc
        )
        try:
            db.rollback()
        except Exception:
            pass
        return
    tasks._mark_immediate_run_failed(
        db, evaluation_record_id, message, extra_metadata=extra_metadata
    )


# =============================================================================
# Evaluation Task (Issue #763)
# =============================================================================


DISPATCH_STAMP_ATTEMPTS = 3


def _stamp_dispatched(db, evaluation, evaluation_id, dispatched_at) -> bool:
    """Merge ``dispatched_at`` into the run's current metadata once its chord
    is published. The cells are live by then, so a database error here must
    not fail the run: it is retried, then logged."""
    from sqlalchemy.orm.attributes import flag_modified

    from orphaned_evaluation_runs import DISPATCHED_KEY

    for attempt in range(1, DISPATCH_STAMP_ATTEMPTS + 1):
        try:
            db.refresh(evaluation, with_for_update=True)
            evaluation.eval_metadata = {
                **(evaluation.eval_metadata or {}),
                DISPATCHED_KEY: dispatched_at,
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()
            return True
        except SQLAlchemyError:
            tasks.logger.warning(
                f"[evaluation {evaluation_id}] could not stamp {DISPATCHED_KEY} "
                f"(attempt {attempt}/{DISPATCH_STAMP_ATTEMPTS})",
                exc_info=True,
            )
            try:
                db.rollback()
            except SQLAlchemyError:
                tasks.logger.warning(
                    f"[evaluation {evaluation_id}] rollback failed", exc_info=True
                )
    tasks.logger.error(
        f"[evaluation {evaluation_id}] its chord is published but "
        f"{DISPATCHED_KEY} could not be stored; the orphaned-run reaper will "
        "treat it as undispatched once its orchestrator lease has passed."
    )
    return False


@app.task(name="tasks.run_evaluation")
def run_evaluation(
    evaluation_id: str,
    project_id: str,
    evaluation_configs: List[Dict[str, Any]],
    batch_size: int = 100,
    label_config_version: Optional[str] = None,
    evaluate_missing_only: bool = False,
    organization_id: Optional[str] = None,
    task_ids: Optional[List[str]] = None,
    model_ids: Optional[List[str]] = None,
    annotator_user_ids: Optional[List[str]] = None,
    structure_keys: Optional[List[str]] = None,
    outdated_only: bool = False,
    execution_mode: str = "realtime",
) -> Dict[str, Any]:
    """
    Run evaluation based on configured field mappings.

    This task processes evaluations where users configure N:M mappings between
    prediction fields (from LLM generations) and reference fields (from annotations).

    Args:
        evaluation_id: Database ID of Evaluation record
        project_id: Project to evaluate
        evaluation_configs: List of evaluation configurations, each containing:
            - id: Config identifier
            - metric: Metric name (bleu, rouge, bertscore, etc.)
            - prediction_fields: List of fields containing predictions
            - reference_fields: List of fields containing ground truth
            - metric_parameters: Optional dict of metric-specific parameters
            - enabled: Whether this config is active
        batch_size: Number of samples to process per batch
        label_config_version: Optional version filter for generations
        outdated_only: A re-grade: grade only the cells whose current row
            rests on an older grading basis (``grading_basis``), and write
            the rows of submitted answers as drafts a teacher releases.
        execution_mode: ``batch`` sends the OpenAI and Anthropic judge calls
            of the model-generation cells through the providers' Batch APIs
            (``provider_batches``); the cells of submitted answers always
            grade in real time.

    Returns:
        Dictionary with evaluation results and statistics
    """
    version_filter_msg = (
        f" (label_config_version={label_config_version})" if label_config_version else ""
    )
    tasks.logger.info(
        f"🎯 Starting evaluation for project {project_id}, "
        f"evaluation {evaluation_id}{version_filter_msg}"
    )
    # E3: surface scope filters at the start of the run so debugging
    # "why did this score only N cells" needs only the log, not the
    # eval_metadata blob. Cheap (just lengths), fires once per run.
    if task_ids or model_ids or annotator_user_ids or structure_keys:
        tasks.logger.info(
            f"[evaluation {evaluation_id}] scope filters active: "
            f"task_ids={len(task_ids) if task_ids else 0}, "
            f"model_ids={len(model_ids) if model_ids else 0}, "
            f"annotator_user_ids={len(annotator_user_ids) if annotator_user_ids else 0}, "
            f"structure_keys={len(structure_keys) if structure_keys else 0}"
        )

    try:
        from datetime import datetime, timezone

        db = tasks.SessionLocal()

        try:
            # Import models here to avoid circular imports
            from models import EvaluationRun, Generation
            from project_models import Annotation, Project, Task

            # Update evaluation status to running
            evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if not evaluation:
                return {
                    "status": "error",
                    "message": f"Evaluation {evaluation_id} not found",
                    "evaluation_id": evaluation_id,
                }

            # Entry guard (issue #198): never flip a terminal or paused run
            # back to 'running'. Covers (a) a pause/cancel landing while the
            # orchestrator message sat in the queue and (b) broker-level
            # redelivery of the orchestrator after the run already finished.
            # Resume/retry flip the run to 'pending' before re-dispatching,
            # so legitimate re-runs pass this guard.
            if evaluation.status in ("completed", "failed", "cancelled", "paused"):
                tasks.logger.info(
                    f"run_evaluation: eval {evaluation_id} is '{evaluation.status}' "
                    "at orchestrator entry; skipping dispatch."
                )
                return {
                    "status": "skipped",
                    "reason": f"status_{evaluation.status}",
                    "evaluation_id": evaluation_id,
                }

            # The start, from the database clock like `dispatched_at`, is
            # this orchestrator's lease: a run still undispatched once the
            # hard time limit has passed since then lost its worker process
            # (OOM kill, hard limit), and the beat reaper fails it
            # (shared/orphaned_evaluation_runs.py).
            from sqlalchemy import func as _sql_func
            from sqlalchemy.orm.attributes import flag_modified

            from orphaned_evaluation_runs import DISPATCHED_KEY, STARTED_KEY

            evaluation.status = "running"
            evaluation.eval_metadata = {
                **(evaluation.eval_metadata or {}),
                STARTED_KEY: db.query(_sql_func.clock_timestamp()).scalar().isoformat(),
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()

            # Load project (soft-deleted projects don't run queued jobs).
            project = db.query(Project).filter(Project.id == project_id).first()
            if project is not None and getattr(project, "deleted_at", None) is not None:
                project = None
            if not project:
                evaluation.status = "failed"
                evaluation.error_message = f"Project {project_id} not found"
                db.commit()
                tasks._notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": f"Project {project_id} not found",
                    "evaluation_id": evaluation_id,
                }

            # Filter enabled configs. A metric of a feature flag that is off
            # for the run's owner (text_pattern, variant_experiments, core
            # 2.69) does not run.
            from feature_flags.worker import flag_enabled_or_default
            from metric_filters import without_flagged_metrics

            enabled_configs = without_flagged_metrics(
                [c for c in evaluation_configs if c.get("enabled", True)],
                lambda name: flag_enabled_or_default(db, evaluation.created_by, name),
            )
            # The project's release mode decides, for every config alike,
            # whether its gradings of submitted answers (first gradings and
            # re-gradings) are released or wait for a teacher
            # (grading_basis.apply_release_mode).
            from grading_basis import apply_release_mode, project_release_mode

            enabled_configs = apply_release_mode(
                enabled_configs, project_release_mode(project, enabled_configs)
            )
            if not enabled_configs:
                evaluation.status = "failed"
                evaluation.error_message = "No enabled evaluation configurations"
                db.commit()
                tasks._notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No enabled evaluation configurations",
                    "evaluation_id": evaluation_id,
                }

            # Billing (extended edition): the policy may name the org whose
            # keys this run spends, or refuse the run when that org cannot
            # pay. A refused run fails with the reason before any judge run.
            (
                organization_id,
                batch_billing_block,
                batch_billing_authorized,
            ) = tasks._apply_batch_billing(
                db,
                evaluation=evaluation,
                project=project,
                organization_id=organization_id,
                configs=enabled_configs,
            )
            if batch_billing_block:
                return {
                    "status": "blocked",
                    "evaluation_id": evaluation_id,
                    "block": batch_billing_block,
                }

            # Probe the task set up-front so we can short-circuit before
            # creating any EvaluationJudgeRun rows. Avoids leaving orphan
            # judge_runs behind when the project has no tasks at all.
            _probe_tasks_query = db.query(Task).filter(Task.project_id == project_id)
            if task_ids:
                _probe_tasks_query = _probe_tasks_query.filter(Task.id.in_(task_ids))
            _probe_tasks_count = _probe_tasks_query.limit(1).all()
            if not _probe_tasks_count:
                evaluation.status = "failed"
                evaluation.error_message = "No tasks found in project"
                db.commit()
                tasks._notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No tasks found in project",
                    "evaluation_id": evaluation_id,
                }

            # ── Resolve judge config to (judge_model_id, run_index) pairs ──
            # The `metric_parameters.judges` shape (migration 042) is a list of
            # `{judge_model_id, runs}` entries: supports same-model multi-run
            # AND judge ensembles under one schema. Migration 042 backfilled
            # any pre-existing `judge_model` keys to this shape; the soft
            # fallback below covers projects whose evaluation_config wasn't
            # touched since the migration ran.
            #
            # For each (config, judge_model, run_index) we:
            #   1. Insert one `EvaluationJudgeRun` row (status=running).
            #   2. Instantiate one `LLMJudgeEvaluator` scoped to that judge.
            #   3. Stash both in `judge_runs_by_config[config_id]` so the
            #      per-task loop can iterate and emit one TaskEvaluation per
            #      judge_run.
            # At the end of evaluation we walk the list and mark each judge_run
            # `completed`/`failed`; the parent EvaluationRun status is then
            # aggregated from these children.
            from model_defaults import DEFAULT_JUDGE_MODEL_ID
            from models import EvaluationJudgeRun
            import uuid as _uuid_judge

            # Shared with the cost estimate, so both read a config's judges
            # the same way.
            from evaluation_planning import resolve_judges as _resolve_judges

            # Cache (judge_model_id, run_index) -> judge_run_id within this
            # evaluation so multiple metrics that share the same judge reuse
            # the same EvaluationJudgeRun row instead of colliding on the
            # uq_evaluation_judge_runs unique constraint.
            _judge_run_cache: Dict[tuple, str] = {}

            def _create_judge_run(judge_model_id: Optional[str], run_index: int,
                                  params_snapshot: Optional[Dict[str, Any]]) -> str:
                cache_key = (judge_model_id, run_index)
                if cache_key in _judge_run_cache:
                    return _judge_run_cache[cache_key]
                existing = db.query(EvaluationJudgeRun).filter(
                    EvaluationJudgeRun.evaluation_id == evaluation_id,
                    EvaluationJudgeRun.judge_model_id == judge_model_id,
                    EvaluationJudgeRun.run_index == run_index,
                ).first()
                if existing:
                    # Reusing a judge_run a prior cancel left terminal
                    # (status='failed'/'cancelled') — e.g. a missing-only resume
                    # into the same EvaluationRun. Revive it to 'running' so it
                    # reflects the in-progress regrade and the finalizer
                    # reconciles it from produced rows rather than carrying a
                    # stale terminal status into this run.
                    if existing.status in ("failed", "cancelled"):
                        existing.status = "running"
                        existing.error_message = None
                        existing.completed_at = None
                        existing.started_at = datetime.now(timezone.utc)
                        db.commit()
                    _judge_run_cache[cache_key] = existing.id
                    return existing.id
                jr_id = str(_uuid_judge.uuid4())
                jr = EvaluationJudgeRun(
                    id=jr_id,
                    evaluation_id=evaluation_id,
                    judge_model_id=judge_model_id,
                    run_index=run_index,
                    status="running",
                    started_at=datetime.now(timezone.utc),
                    metric_parameters_snapshot=params_snapshot or None,
                )
                db.add(jr)
                db.commit()
                _judge_run_cache[cache_key] = jr_id
                return jr_id

            # judge_runs_by_config[config_id] = list of dicts with keys:
            #   judge_model_id, run_index, judge_run_id, evaluator (or None)
            #
            # Order matters — preserves the user-configured judges list so the
            # UI's "first judge" / "second judge" labelling stays stable.
            judge_runs_by_config: Dict[str, List[Dict[str, Any]]] = {}
            # Legacy single-judge dicts kept for guard logic + backwards-compat
            # in code paths that haven't been ported to iterate `judge_runs_by_config`
            # yet (e.g. annotation-evaluation and immediate-eval paths). They
            # always point at the FIRST judge_run for the config.
            llm_judge_evaluators: Dict[str, Any] = {}
            llm_judge_run_ids: Dict[str, str] = {}
            default_judge_run_id: Optional[str] = None

            for config in enabled_configs:
                metric = config.get("metric", "")
                if metric.startswith("llm_judge_"):
                    config_id = config.get("id", "unknown")
                    # `or {}`: the key is often PRESENT with a null value
                    # (EvaluationConfigItem.metric_parameters is Optional and
                    # serializes as None) — a plain dict default only covers
                    # the absent-key case and `_resolve_judges(None)` crashed
                    # the whole orchestrator (AttributeError on .get).
                    params = config.get("metric_parameters") or {}
                    judges_list = _resolve_judges(params)

                    triggered_by = (
                        evaluation.eval_metadata.get("triggered_by")
                        if evaluation.eval_metadata
                        else None
                    )
                    if not triggered_by:
                        tasks.logger.warning(
                            f"LLM judge config {config_id} has no triggered_by user - skipping"
                        )
                        continue

                    judge_runs_by_config.setdefault(config_id, [])

                    # One EvaluationJudgeRun + one evaluator per (judge, run).
                    for judge_entry in judges_list:
                        judge_model = judge_entry.get("judge_model_id") or DEFAULT_JUDGE_MODEL_ID
                        runs = max(1, int(judge_entry.get("runs", 1) or 1))
                        # Tiered parameter resolution for judges (mode='evaluation').
                        # Pulls model.recommended_parameters from the catalog so
                        # the judge call honors provider-recommended defaults
                        # when metric_parameters doesn't pin a value. Snapshots
                        # the same _param_provenance shape into the judge_run
                        # for academic-rigor traceability.
                        judge_model_obj = (
                            db.query(tasks.DBLLMModel).filter(tasks.DBLLMModel.id == judge_model).first()
                        )
                        judge_recommended = (
                            getattr(judge_model_obj, "recommended_parameters", None) or None
                        )
                        for run_index in range(runs):
                            judge_provenance: Dict[str, Dict[str, Any]] = {}

                            def _resolve_judge(key: str, fallback_default: Any = None):
                                value, source, rec_at_trigger = tasks._resolve_param(
                                    key=key,
                                    mode="evaluation",
                                    model_recommended=judge_recommended,
                                    project_cfg=None,        # eval defaults are per-config
                                    per_model_cfg=params,    # metric_parameters wins
                                )
                                if value is None and fallback_default is not None:
                                    value = fallback_default
                                judge_provenance[key] = {
                                    "value": value,
                                    "source": source,
                                    "recommended_at_trigger": rec_at_trigger,
                                }
                                return value

                            judge_temp = _resolve_judge("temperature", 0.0)
                            judge_max_tokens = tasks._apply_metric_max_tokens_floor(
                                metric,
                                _resolve_judge("max_tokens", 500),
                                (judge_provenance.get("max_tokens") or {}).get("source"),
                                judge_provenance,
                            )
                            judge_seed_base = _resolve_judge("seed", 42)
                            # Apply per-model temperature constraint (e.g. Opus
                            # 4.7 requires 1.0, GPT-5 forces 1.0, DeepSeek-R1
                            # min 0.6). Mirror of the generation-side clamp so
                            # the judge call respects the same hard limits.
                            judge_constraints = (
                                getattr(judge_model_obj, "parameter_constraints", None) or None
                            )
                            judge_temp, _temp_clamped_from = tasks.clamp_temperature_to_constraint(
                                judge_temp, judge_constraints
                            )
                            if _temp_clamped_from is not None and "temperature" in judge_provenance:
                                judge_provenance["temperature"]["clamped_from"] = _temp_clamped_from
                                judge_provenance["temperature"]["value"] = judge_temp
                            judge_seed = int(judge_seed_base or 42) + run_index
                            # Record the actual seed sent to the judge in
                            # provenance, plus the pre-perturbation base
                            # so an analyst can see the multi-run offset.
                            if "seed" in judge_provenance and run_index > 0:
                                judge_provenance["seed"]["value"] = judge_seed
                                judge_provenance["seed"]["multi_run_offset"] = run_index
                                judge_provenance["seed"]["pre_perturbation"] = judge_seed_base

                            jr_id = _create_judge_run(
                                judge_model_id=judge_model,
                                run_index=run_index,
                                params_snapshot={
                                    **params,
                                    "_resolved_judge": judge_model,
                                    "_run_index": run_index,
                                    "_param_provenance": judge_provenance,
                                },
                            )
                            evaluator = None
                            init_failure = "judge initialization failed"
                            try:
                                from ml_evaluation.llm_judge_evaluator import create_llm_judge_for_user

                                provider = tasks._get_provider_from_model(judge_model)
                                evaluator = create_llm_judge_for_user(
                                    db=db,
                                    user_id=triggered_by,
                                    provider=provider,
                                    judge_model=judge_model,
                                    temperature=judge_temp,
                                    max_tokens=judge_max_tokens,
                                    criteria=params.get("dimensions"),
                                    custom_criteria=params.get("custom_criteria"),
                                    custom_prompt_template=params.get("custom_prompt_template"),
                                    answer_type=params.get("answer_type"),
                                    field_mappings=params.get("field_mappings"),
                                    score_scale=params.get("score_scale", "1-5"),
                                    reasoning_effort=params.get("reasoning_effort"),
                                    organization_id=organization_id,
                                    seed=judge_seed,
                                    project_id=project_id,
                                    org_billing_authorized=batch_billing_authorized,
                                )
                                e2e_test_mode = os.environ.get("E2E_TEST_MODE") == "true"
                                if not (evaluator.ai_service or e2e_test_mode):
                                    tasks.logger.warning(
                                        f"LLM judge for config {config_id} judge {judge_model} run {run_index} has no AI service - judge_run will be marked failed"
                                    )
                                    evaluator = None
                                else:
                                    key_source = f"org {organization_id}" if organization_id else f"user {triggered_by}"
                                    mode = " (mock/E2E)" if not evaluator.ai_service else ""
                                    tasks.logger.info(
                                        f"Initialized LLM judge for config {config_id} model {judge_model} run {run_index} (key via {key_source}){mode}"
                                    )
                            except Exception as init_err:
                                from model_availability import InactiveModelError

                                if isinstance(init_err, InactiveModelError):
                                    # A retired judge: no mock stands in, and
                                    # the judge run says why it failed.
                                    init_failure = str(init_err)
                                    tasks.logger.error(
                                        f"LLM judge for config {config_id} run {run_index}: {init_err}"
                                    )
                                elif os.environ.get("E2E_TEST_MODE") == "true":
                                    from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator

                                    evaluator = LLMJudgeEvaluator(
                                        criteria=params.get("dimensions") if params else None,
                                        score_scale="0-1",
                                    )
                                    tasks.logger.info(
                                        f"Using mock LLM judge for E2E test config {config_id} {judge_model} run {run_index} (init failed: {init_err})"
                                    )
                                else:
                                    tasks.logger.error(
                                        f"Failed to initialize LLM judge for config {config_id} {judge_model} run {run_index}: {init_err}"
                                    )

                            if evaluator is None:
                                # Mark this judge_run failed up front so the
                                # parent aggregator sees the truth.
                                _jr = db.query(EvaluationJudgeRun).filter(
                                    EvaluationJudgeRun.id == jr_id
                                ).first()
                                if _jr:
                                    _jr.status = "failed"
                                    _jr.error_message = init_failure
                                    _jr.completed_at = datetime.now(timezone.utc)
                                    db.commit()

                            # Stash the construction kwargs alongside the
                            # in-memory evaluator. Sub-tasks (post-fan-out)
                            # need to re-instantiate the evaluator per worker
                            # process via `create_llm_judge_for_user` — they
                            # can't be passed the already-built evaluator
                            # instance (not picklable across Celery). The
                            # orchestrator is the one place all the param
                            # resolution (`_resolve_judge`, temperature
                            # clamping, per-run seed perturbation) happens;
                            # stashing the resolved kwargs here threads the
                            # decision through to sub-tasks unchanged.
                            judge_evaluator_kwargs = {
                                "judge_model": judge_model,
                                "provider": provider,
                                "temperature": judge_temp,
                                "max_tokens": judge_max_tokens,
                                "criteria": params.get("dimensions"),
                                "custom_criteria": params.get("custom_criteria"),
                                "custom_prompt_template": params.get("custom_prompt_template"),
                                "answer_type": params.get("answer_type"),
                                "field_mappings": params.get("field_mappings"),
                                "score_scale": params.get("score_scale", "1-5"),
                                "thinking_budget": params.get("thinking_budget"),
                                "reasoning_effort": params.get("reasoning_effort"),
                                "seed": judge_seed,
                            }
                            judge_runs_by_config[config_id].append({
                                "judge_model_id": judge_model,
                                "run_index": run_index,
                                "judge_run_id": jr_id,
                                "evaluator": evaluator,
                                "judge_evaluator_kwargs": judge_evaluator_kwargs,
                            })

                    # Populate legacy single-judge maps from the first
                    # successfully-initialized judge_run for backwards-compat
                    # with code paths that still index by config_id (the guard
                    # at the top of the per-task loop, the annotation-eval and
                    # immediate-eval paths). Skips configs whose every judge
                    # failed to init — the guard then writes a terminal-error
                    # row instead of silently corrupting the run.
                    for entry in judge_runs_by_config.get(config_id, []):
                        if entry["evaluator"] is not None:
                            llm_judge_evaluators[config_id] = entry["evaluator"]
                            llm_judge_run_ids[config_id] = entry["judge_run_id"]
                            break
                else:
                    if default_judge_run_id is None:
                        default_judge_run_id = _create_judge_run(
                            judge_model_id=None,
                            run_index=0,
                            params_snapshot=None,
                        )

            # ── Work-unit enumeration ───────────────────────────────────────────
            #
            # Replaces the prior in-process loop that did the actual evaluation
            # work. The orchestrator now ONLY enumerates what's left to do
            # (tasks × generations and tasks × annotations after applying
            # scope filters + `evaluate_missing_only` skip set), then
            # dispatches one Celery sub-task per cell via a chord. Cell
            # sub-tasks run in parallel across the worker pool; the chord
            # callback (`finalize_evaluation_run`) aggregates child statuses
            # and computes the final metrics dict exactly once when every
            # header sub-task has finished.

            # What to grade comes from the shared planner, which the cost
            # estimate also prices (services/shared/evaluation_planning.py):
            # the run's tasks, each config's side, and one cell per subject
            # left after the scope filters and the missing-only skip set.
            # Every task of the project is planned; this used to load at most
            # batch_size * 10 tasks in no fixed order, so larger projects
            # (EKK 27.06: 3273 tasks) were graded only partly per run.
            from evaluation_planning import plan_evaluation

            plan = plan_evaluation(
                db,
                project_id,
                enabled_configs,
                task_ids=task_ids,
                model_ids=model_ids,
                annotator_user_ids=annotator_user_ids,
                structure_keys=structure_keys,
                label_config_version=label_config_version,
                missing_only=evaluate_missing_only,
                outdated_only=outdated_only,
            )
            run_task_ids = plan.task_ids

            if not run_task_ids:
                evaluation.status = "failed"
                evaluation.error_message = "No tasks found in project"
                db.commit()
                tasks._notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No tasks found in project",
                    "evaluation_id": evaluation_id,
                }

            tasks.logger.info(f"Loaded {len(run_task_ids)} tasks for evaluation enumeration")
            if annotator_user_ids:
                tasks.logger.info(
                    f"[evaluation {evaluation_id}] annotator_user_ids filter active "
                    f"({len(annotator_user_ids)} ids); annotation pool reduced from "
                    f"{plan.ann_pre_filter} to {plan.ann_pool_scoped}"
                )

            config_sides = plan.config_sides
            classifier_unavailable = plan.classifier_unavailable
            gen_cells = plan.gen_cells
            ann_cells = plan.ann_cells
            gen_pool_scoped = plan.gen_pool_scoped
            ann_pool_scoped = plan.ann_pool_scoped
            ann_pre_filter = plan.ann_pre_filter
            generation_filters_active = plan.generation_filters_active
            has_human_config = any(s["human_fields"] for s in config_sides)
            has_llm_config = any(s["llm_fields"] for s in config_sides)

            # Fit IDF over the project field's whole corpus, pooled across
            # systems, then add the cells whose stored MoverScore rests on
            # another IDF, so the field's current scores share one IDF.
            # Resume reuses the frozen weights. A failing config fails alone.
            from evaluation_run_models import MOVERSCORE_CORPORA_KEY

            moverscore_corpora = (evaluation.eval_metadata or {}).get(MOVERSCORE_CORPORA_KEY)
            if any(c.get("metric") == "moverscore" for c in enabled_configs):
                from evaluation.moverscore_corpus import (
                    corpus_plan,
                    plan_rescoring,
                    prepare_run_corpora,
                )

                corpus_scope = corpus_plan(db, project_id, enabled_configs)
                if moverscore_corpora is None:
                    moverscore_corpora = prepare_run_corpora(db, corpus_scope, enabled_configs)
                plan_rescoring(db, project_id, plan, corpus_scope, moverscore_corpora, enabled_configs)

            # ── Build serialized judge_run_ids_by_config for Celery kwargs ────
            # The full `judge_runs_by_config` dict (built upstream during judge
            # setup, lines 2516-2724) carries non-serializable `evaluator`
            # instances. Sub-tasks reconstruct evaluators per-process via
            # `_reconstruct_judge_evaluators_for_cell` — orchestrator only
            # needs to pass the IDs they should attach to.
            judge_run_ids_by_config_serializable = {
                cid: [
                    {
                        "judge_model_id": e.get("judge_model_id"),
                        "run_index": e.get("run_index"),
                        "judge_run_id": e.get("judge_run_id"),
                        # Threaded through to sub-tasks so each worker process
                        # can re-instantiate the LLMJudgeEvaluator without
                        # redoing param resolution. See orchestrator's
                        # judge-init block for the source of these values.
                        "judge_evaluator_kwargs": e.get("judge_evaluator_kwargs"),
                    }
                    for e in entries
                ]
                for cid, entries in judge_runs_by_config.items()
            }

            # Persist dispatch metadata so finalize can find judge_run IDs
            # when building the `judges_by_config` summary.
            cells_dispatched = len(gen_cells) + len(ann_cells)
            # A resume or retry dispatches only the cells left; the run's
            # progress counts the cells it graded before against its total.
            from models import TaskEvaluation

            dispatched_gen_ids = {gen_id for _t, gen_id, _d in gen_cells}
            dispatched_ann_ids = {ann_id for _t, ann_id, _d in ann_cells}
            graded_gen_ids = set()
            graded_ann_ids = set()
            for graded_gen_id, graded_ann_id in (
                db.query(TaskEvaluation.generation_id, TaskEvaluation.annotation_id)
                .filter(TaskEvaluation.evaluation_id == evaluation_id)
                .distinct()
            ):
                if graded_gen_id is not None:
                    graded_gen_ids.add(graded_gen_id)
                if graded_ann_id is not None:
                    graded_ann_ids.add(graded_ann_id)
            cells_graded_before_dispatch = len(graded_gen_ids - dispatched_gen_ids) + len(
                graded_ann_ids - dispatched_ann_ids
            )
            dispatched_at = db.query(_sql_func.clock_timestamp()).scalar().isoformat()

            # Raw pool counts distinguish "the filters excluded everything"
            # from "there was nothing there". Only queried when a side
            # produced no subject, so the happy path costs nothing.
            gen_pool_raw = 0
            ann_pool_raw = 0
            if has_llm_config and gen_pool_scoped == 0:
                gen_pool_raw = (
                    db.query(Generation)
                    .filter(Generation.task_id.in_(run_task_ids))
                    .count()
                )
            if has_human_config and ann_pool_scoped == 0:
                ann_pool_raw = (
                    db.query(Annotation)
                    .filter(Annotation.task_id.in_(run_task_ids))
                    .count()
                )

            match_records = []
            for side in config_sides:
                reason = tasks._classify_config_match(
                    side,
                    gen_cells=gen_cells,
                    ann_cells=ann_cells,
                    gen_pool_scoped=gen_pool_scoped,
                    gen_pool_raw=gen_pool_raw,
                    ann_pool_scoped=ann_pool_scoped,
                    ann_pool_raw=ann_pool_raw,
                    ann_pre_filter=ann_pre_filter,
                    # A re-grade with nothing outdated left is "already
                    # graded" too: every cell rests on the current basis.
                    missing_only=evaluate_missing_only or outdated_only,
                    generation_filters_active=generation_filters_active,
                    annotator_filter_active=bool(annotator_user_ids),
                    classifier_unavailable=classifier_unavailable,
                )
                match_records.append({**side, "reason": reason})

            # What the run's tasks hold on EACH side, so a config that matched
            # nothing can say what it could have graded instead. The scoped
            # pools above are 0 for a side this run never enumerated, which
            # made a model-side run over an exam log `ann_pool=0` although the
            # exam had answers. Counted only when some config matched nothing,
            # so the happy path runs no extra query.
            subject_counts = None
            if any(r["reason"] is not None for r in match_records):
                subject_counts = {
                    "generations": (
                        db.query(Generation)
                        .filter(Generation.task_id.in_(run_task_ids))
                        .count()
                    ),
                    "answers": (
                        db.query(Annotation)
                        .filter(
                            Annotation.task_id.in_(run_task_ids),
                            Annotation.was_cancelled == False,  # noqa: E712
                        )
                        .count()
                    ),
                }
                for rec in match_records:
                    if rec["reason"] is None:
                        continue
                    tasks.logger.warning(
                        f"[evaluation {evaluation_id}] config "
                        f"{rec['config_id']} ({rec['metric']}) matched 0 "
                        f"cells: {rec['reason']} (human={rec['human_fields']}, "
                        f"llm={rec['llm_fields']}, "
                        f"generations={subject_counts['generations']}, "
                        f"answers={subject_counts['answers']})"
                    )
                tasks._attach_subject_counts(match_records, subject_counts)

            evaluation.eval_metadata = {
                **{
                    key: value
                    for key, value in (evaluation.eval_metadata or {}).items()
                    if key != DISPATCHED_KEY
                },
                MOVERSCORE_CORPORA_KEY: moverscore_corpora or {},
                "cells_dispatched": cells_dispatched,
                "cells_graded_before_dispatch": cells_graded_before_dispatch,
                "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                "gen_cells_dispatched": len(gen_cells),
                "ann_cells_dispatched": len(ann_cells),
                "match_by_config": {r["config_id"]: r for r in match_records},
                "configs_matched": sum(1 for r in match_records if r["reason"] is None),
                "configs_unmatched": sum(
                    1 for r in match_records if r["reason"] is not None
                ),
                # Cells the missing-only skip removed. The UI already renders
                # this when non-zero; nothing wrote it until now, which is part
                # of why a legitimate no-op looked identical to a broken run.
                "samples_skipped": max(0, gen_pool_scoped - len(gen_cells))
                + max(0, ann_pool_scoped - len(ann_cells)),
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()

            # Nothing dispatched. Two very different situations used to land
            # here and both reported success: everything was already graded
            # (legitimate), or the configuration asks for something that
            # cannot exist (a misconfiguration nobody was told about).
            if cells_dispatched == 0:
                should_fail, diagnostic = tasks._summarize_config_match(
                    match_records, subject_counts=subject_counts
                )
                evaluation.completed_at = datetime.now(timezone.utc)
                evaluation.samples_evaluated = 0
                evaluation.metrics = {}
                from evaluation_run_models import label_run_from_rows
                label_run_from_rows(db, evaluation)
                eval_meta_after = evaluation.eval_metadata or {}
                eval_meta_after.update({
                    DISPATCHED_KEY: dispatched_at,
                    "samples_passed": 0,
                    "samples_failed": 0,
                    "pass_rate": 0,
                    "any_judge_failed": False,
                })

                if should_fail:
                    evaluation.status = "failed"
                    evaluation.error_message = diagnostic
                    # Claiming results exist when none do is what made the
                    # empty results panel look like a rendering problem.
                    evaluation.has_sample_results = False
                    eval_meta_after["note"] = (
                        "no cells matched the evaluation configuration"
                    )
                    # Children were created `running` and never settled; a
                    # terminal parent with running children is exactly the
                    # drift `_finalize_judge_runs_by_rows` exists to kill.
                    try:
                        tasks._finalize_judge_runs_by_rows(db, evaluation_id)
                    except Exception:  # pragma: no cover - defensive
                        tasks.logger.warning(
                            f"[evaluation {evaluation_id}] could not settle "
                            f"judge runs after a zero-match run",
                            exc_info=True,
                        )
                else:
                    evaluation.status = "completed"
                    evaluation.has_sample_results = True
                    eval_meta_after["note"] = (
                        "no cells to dispatch (missing-only short-circuit)"
                    )
                    tasks._settle_judge_runs_as_noop(db, evaluation_id)

                evaluation.eval_metadata = eval_meta_after
                flag_modified(evaluation, "eval_metadata")
                db.commit()

                if should_fail:
                    tasks.logger.error(
                        f"❌ Eval {evaluation_id} matched nothing: {diagnostic}"
                    )
                    tasks._notify_evaluation_failed(db, evaluation)
                    return {
                        "status": "error",
                        "message": diagnostic,
                        "evaluation_id": evaluation_id,
                        "cells_dispatched": 0,
                        "samples_evaluated": 0,
                    }

                tasks.logger.info(
                    f"Eval {evaluation_id} short-circuited: 0 cells to dispatch "
                    f"(every config already fully evaluated)"
                )
                return {
                    "status": "success",
                    "evaluation_id": evaluation_id,
                    "cells_dispatched": 0,
                    "samples_evaluated": 0,
                }

            # ── Chord dispatch ────────────────────────────────────────────────
            # One Celery sub-task per cell, all dispatched to the dedicated
            # `evaluation` queue. The chord callback `finalize_evaluation_run`
            # runs exactly once after every header sub-task finishes (success
            # or failure — chord doesn't gate on success).
            from celery import chord

            triggered_by = (
                evaluation.eval_metadata.get("triggered_by")
                if evaluation.eval_metadata else None
            )

            # A re-grade cell runs only the configs it re-grades; in a review
            # project it writes its answer rows as drafts, in an immediate
            # one they replace the visible grading (grading_basis.stamp_rows).
            regrade_kwargs = {"regrade": True} if outdated_only else {}
            # Batch execution applies to the model-generation cells only:
            # a submitted answer (an exam, a solver) is never graded late.
            import provider_batches

            batch_kwargs = (
                {"execution_mode": provider_batches.BATCH}
                if provider_batches.is_batch_mode(execution_mode)
                else {}
            )
            header_sigs = []
            for (cell_task_id, cell_gen_id, cell_already_done) in gen_cells:
                header_sigs.append(
                    tasks.evaluate_generation_cell.signature(
                        kwargs={
                            "evaluation_id": evaluation_id,
                            "task_id": cell_task_id,
                            "generation_id": cell_gen_id,
                            "project_id": project_id,
                            "configs_for_cell": plan.configs_for_cell(cell_gen_id, enabled_configs),
                            "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                            "default_judge_run_id": default_judge_run_id,
                            "organization_id": organization_id,
                            "triggered_by_user_id": triggered_by,
                            "label_config_version": label_config_version,
                            "already_evaluated_field_keys": cell_already_done,
                            **regrade_kwargs,
                            **batch_kwargs,
                        },
                    )
                )
            for (cell_task_id, cell_ann_id, cell_already_done) in ann_cells:
                header_sigs.append(
                    tasks.evaluate_annotation_cell.signature(
                        kwargs={
                            "evaluation_id": evaluation_id,
                            "task_id": cell_task_id,
                            "annotation_id": cell_ann_id,
                            "project_id": project_id,
                            "configs_for_cell": plan.configs_for_cell(cell_ann_id, enabled_configs),
                            "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                            "default_judge_run_id": default_judge_run_id,
                            "organization_id": organization_id,
                            "triggered_by_user_id": triggered_by,
                            "already_evaluated_field_keys": cell_already_done,
                            **regrade_kwargs,
                        },
                    )
                )

            # Final cancel check just before chord dispatch. The
            # orchestrator's setup phase (judge_run creation, work-unit
            # enumeration, missing-only preload) can run for ~25 s on a
            # ZJS-scale eval; an admin or operator hitting Cancel during
            # that window should stop us BEFORE we fan out 6940 sub-tasks
            # that each immediately short-circuit on their own
            # parent-status check. Saves Celery message churn + worker
            # CPU for no useful work.
            db.refresh(evaluation)
            if evaluation.status in ("cancelled", "failed", "completed", "paused"):
                tasks.logger.info(
                    f"Eval {evaluation_id} reached status "
                    f"'{evaluation.status}' during orchestrator setup; "
                    "skipping chord dispatch."
                )
                return {
                    "status": "cancelled_before_dispatch",
                    "evaluation_id": evaluation_id,
                    "current_status": evaluation.status,
                    "cells_would_have_dispatched": cells_dispatched,
                }

            callback_sig = tasks.finalize_evaluation_run.signature(
                kwargs={"evaluation_id": evaluation_id},
            )

            chord_result = chord(header_sigs)(callback_sig)

            _stamp_dispatched(db, evaluation, evaluation_id, dispatched_at)

            tasks.logger.info(
                f"✅ Dispatched {len(header_sigs)} eval cell sub-tasks for evaluation "
                f"{evaluation_id} (gen: {len(gen_cells)}, ann: {len(ann_cells)}); "
                f"chord callback id={chord_result.id}"
            )

            return {
                "status": "dispatched",
                "evaluation_id": evaluation_id,
                "project_id": project_id,
                "cells_dispatched": cells_dispatched,
                "gen_cells": len(gen_cells),
                "ann_cells": len(ann_cells),
                "chord_id": chord_result.id,
            }

        finally:
            db.close()

    except Exception as e:
        tasks.logger.error(f"Error in run_evaluation: {e}", exc_info=True)

        # Update evaluation status to failed
        try:
            db = tasks.SessionLocal()
            from datetime import datetime, timezone

            from models import EvaluationRun

            evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if evaluation:
                evaluation.status = "failed"
                evaluation.error_message = str(e)
                evaluation.completed_at = datetime.now(timezone.utc)
                db.commit()

                tasks._notify_evaluation_failed(db, evaluation, str(e))

            db.close()
        except Exception as update_error:
            tasks.logger.error(f"Failed to update evaluation status: {update_error}")

        return {
            "status": "error",
            "message": str(e),
            "evaluation_id": evaluation_id,
        }


# Backward-compatible alias so in-flight Celery messages with the old task name still work
run_multi_field_evaluation = app.task(name="tasks.run_multi_field_evaluation")(run_evaluation)


def _get_provider_from_model(model_id: str) -> str:
    """Determine LLM provider from model ID."""
    from ai_services.provider_capabilities import get_provider_from_model
    return get_provider_from_model(model_id)


# =============================================================================
# Immediate Falllösung Evaluation Task
# =============================================================================


def _immediate_eval_metadata():
    """Return standard eval_metadata and metrics for immediate EvaluationRun records."""
    return {
        "metrics": {"llm_judge_falloesung": True},
        "eval_metadata": {
            "evaluation_type": "llm_judge",
            "evaluation_configs": [{
                "id": "immediate_llm_judge_falloesung",
                "metric": "llm_judge_falloesung",
                "display_name": "LLM Judge Falllösung",
                "enabled": True,
            }],
        },
    }
