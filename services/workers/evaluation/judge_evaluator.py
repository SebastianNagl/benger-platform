"""Single-sample LLM-judge evaluation implementation (worker).

Extracted from ``services/workers/tasks.py`` as part of the structural
decomposition of that module. Behavior-preserving move: the function bodies
are byte-identical to the originals, except that references to ``tasks``-module
globals (``SessionLocal``, ``logger``, monkeypatched helpers, etc.) are
resolved through the ``tasks`` module at call time so that test monkeypatches
like ``patch("tasks.SessionLocal")`` continue to apply.

The public, decorated Celery task wrappers (with their original names, task
names, and decorator args) live in ``worker_tasks/immediate_grading.py``
(re-exported from ``tasks``) and delegate here.
"""

import tasks
from typing import Any, Dict, Optional


class JudgeFailedError(RuntimeError):
    """A judge that produced no score. The error row the caller writes
    (``evaluation.orchestration``) takes ``error_type`` and the judge's
    failure record (``_call_metadata``, ``_raw_output``) from it, as a batch
    row keeps them, so a timeout or a missing key is not a row without a
    type."""

    def __init__(
        self,
        message: str,
        failure: Optional[Dict[str, Any]] = None,
        error_type: Optional[str] = None,
    ):
        super().__init__(message)
        self.failure = failure if isinstance(failure, dict) else None
        meta = (self.failure or {}).get("_call_metadata")
        if not error_type and isinstance(meta, dict):
            error_type = meta.get("error_type")
        if not error_type:
            from ai_services.base_service import classify_error_type

            error_type = classify_error_type(self)
        self.error_type = error_type


def _immediate_judge_context(
    db, project_id, task_data, params, *, include_korrekturhinweise=True
) -> str:
    """The ``{context}`` block of a grading on submit: the bulk cells'
    builder, with the case facts found where the config or the project's
    generation prompts put them (``shared/case_facts.py``)."""
    from case_facts import configured_facts_field, prompt_facts_paths
    from evaluation.cell_evaluator import (
        _build_judge_context,
        _project_generation_config,
    )

    return _build_judge_context(
        task_data,
        facts_field=configured_facts_field(params),
        prompt_paths=prompt_facts_paths(_project_generation_config(db, project_id)),
        include_korrekturhinweise=include_korrekturhinweise,
    )


def build_immediate_judge(
    db,
    *,
    metric_type: str,
    params: Dict[str, Any],
    user_id: Optional[str],
    organization_id: Optional[str],
    project_id: Optional[str],
    org_billing_authorized: bool = False,
):
    """``(judge, provider)``: the LLM judge a grading on submit uses for a
    config of ``metric_type`` with ``params`` (its ``metric_parameters``):
    the judge model, the tiered sampling parameters, the model's temperature
    constraint, the metric's output-budget floor and the caller's key. The
    judge's ``ai_service`` is None when no key was found."""
    from ml_evaluation.llm_judge_evaluator import create_llm_judge_for_user
    from model_defaults import DEFAULT_JUDGE_MODEL_ID

    # `or`, not a .get default: a stored null model reached the provider
    # lookup below as None.
    judge_model = params.get("judge_model") or DEFAULT_JUDGE_MODEL_ID
    provider = tasks._get_provider_from_model(judge_model)

    # Tiered parameter resolution for the judge call (mode='evaluation').
    # Same precedence as generation but with metric_parameters as the
    # user_per_model tier. Catalog `recommended_parameters` becomes the
    # third tier so a judge call honors provider-recommended defaults
    # whenever metric_parameters doesn't pin a value.
    judge_model_obj = (
        db.query(tasks.DBLLMModel).filter(tasks.DBLLMModel.id == judge_model).first()
    )
    judge_recommended = (
        getattr(judge_model_obj, "recommended_parameters", None) or None
    )

    def _resolve_judge_with_source(key: str, fallback_default: Any = None):
        value, source, _rec = tasks._resolve_param(
            key=key,
            mode="evaluation",
            model_recommended=judge_recommended,
            project_cfg=None,
            per_model_cfg=params,
        )
        return (value if value is not None else fallback_default), source

    def _resolve_judge(key: str, fallback_default: Any = None):
        return _resolve_judge_with_source(key, fallback_default)[0]

    # Apply per-model temperature constraint (e.g. Opus 4.7 → 1.0, GPT-5
    # → 1.0, DeepSeek-R1 min 0.6). Mirror of the generation-side clamp.
    judge_constraints = (
        getattr(judge_model_obj, "parameter_constraints", None) or None
    )
    _judge_temp, _ = tasks.clamp_temperature_to_constraint(
        _resolve_judge("temperature", 0.0), judge_constraints
    )
    # Per-metric floor on the DEFAULT max_tokens: a Bewertungsbogen judge
    # emits 40-100 step reasons in one JSON object, which the 1500-token
    # system default truncates. An explicit metric_parameters.max_tokens
    # always wins (mirror of the bulk path in worker_tasks/evaluation_run.py).
    _judge_max_tokens, _max_tokens_source = _resolve_judge_with_source("max_tokens", 500)
    _judge_max_tokens = tasks._apply_metric_max_tokens_floor(
        metric_type, _judge_max_tokens, _max_tokens_source
    )

    llm_judge = create_llm_judge_for_user(
        db=db,
        user_id=user_id,
        provider=provider,
        judge_model=judge_model,
        temperature=_judge_temp,
        max_tokens=_judge_max_tokens,
        criteria=params.get("dimensions"),
        custom_criteria=params.get("custom_criteria"),
        custom_prompt_template=params.get("custom_prompt_template"),
        answer_type=params.get("answer_type"),
        field_mappings=params.get("field_mappings"),
        score_scale=params.get("score_scale", "1-5"),
        organization_id=organization_id,
        seed=_resolve_judge("seed", 42),
        # Forwarded like the bulk path does; the rubric judge falls back to
        # its own default when unset (see RUBRIC_JUDGE_DEFAULT_REASONING_EFFORT).
        reasoning_effort=params.get("reasoning_effort"),
        org_billing_authorized=org_billing_authorized,
        project_id=project_id,
    )
    return llm_judge, provider


def evaluate_inline_judge_single(
    db,
    judge,
    *,
    record_id: str,
    immediate_eval_id: str,
    judge_run_id: Optional[str],
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    user_id: Optional[str],
    field_name: str,
    metric_type: str,
    prediction: str,
    task_data: Dict[str, Any],
    metric_params: Optional[Dict[str, Any]],
    organization_id: Optional[str],
    evaluation_config_id: Optional[str] = None,
    org_billing_authorized: bool = False,
    task_rubric: Any = None,
) -> Dict[str, Any]:
    """Grade one answer on submit with an inline judge that aggregates runs
    (``evaluation/inline_judges.py``, "Aggregated runs") and write its row:
    the platform builds the judge (:func:`build_immediate_judge`), runs
    ``compute`` the configured number of times, lets the judge combine the
    runs and stores the row ``build_row`` makes of the aggregate, exactly as
    the bulk cells do. Raises :class:`JudgeFailedError` (``auth``) when no
    key is found for the judge's provider."""
    from evaluation.inline_judges import inline_judge_row
    from evaluation.orchestration import held_on_submit, write_grading_row, written_result
    from session_transactions import end_transaction

    params = metric_params or {}
    submit_config = {"id": evaluation_config_id, "metric": metric_type, "metric_parameters": params}
    evaluator, provider = build_immediate_judge(
        db,
        metric_type=metric_type,
        params=params,
        user_id=user_id,
        organization_id=organization_id,
        project_id=project_id,
        org_billing_authorized=org_billing_authorized,
    )
    if not evaluator.ai_service:
        raise JudgeFailedError(
            f"No AI service available for LLM judge ({provider})", error_type="auth"
        )
    # The exam's key for a sheet judge, read before the transaction ends.
    project_config = None
    if task_rubric is not None:
        from evaluation.cell_evaluator import _project_eval_config

        project_config = _project_eval_config(db, project_id)
    # The runs take minutes: no transaction stays open meanwhile. The sheet
    # stays loaded across the commit, so the concurrent runs read it without
    # a lazy reload on this (not thread-safe) session.
    end_transaction(db)
    row = inline_judge_row(
        judge,
        evaluator=evaluator,
        task_data=task_data,
        prediction=prediction,
        metric_params=params,
        task_rubric=task_rubric,
        metric=metric_type,
        project_config=project_config,
        row={
            "id": record_id,
            "evaluation_id": immediate_eval_id,
            "judge_run_id": judge_run_id,
            "task_id": task_id,
            "annotation_id": annotation_id,
            "generation_id": None,
            "field_name": field_name,
            "evaluation_config_id": evaluation_config_id,
            "answer_type": "text",
            "ground_truth": "",
            "prediction": prediction,
        },
    )
    row["metrics"] = held_on_submit(row.get("metrics") or {}, submit_config)
    blob = (row.get("metrics") or {}).get(metric_type) or {}
    value = blob.get("value") if isinstance(blob, dict) else None
    return written_result(
        write_grading_row(db, row),
        {
            "status": "error" if row.get("error_message") else "completed",
            "record_id": record_id,
            "metric": metric_type,
            "score": value,
            "error": row.get("error_message"),
        },
    )


def _evaluate_llm_judge_single_impl(
    db, record_id, immediate_eval_id, project_id, task_id,
    annotation_id, user_id, field_name, metric_type, prediction,
    reference, metric_params, organization_id,
    judge_run_id: Optional[str] = None,
    evaluation_config_id: Optional[str] = None,
    org_billing_authorized: bool = False,
):
    """Run generic LLM judge evaluation for a single sample.

    Args:
        judge_run_id: EvaluationJudgeRun id this row belongs to (migration 042).
            Optional for backwards compatibility with any caller that hasn't
            been updated; passing None leaves the column NULL until the
            judge_run_id NOT NULL migration lands.
        evaluation_config_id: Issue #111 / migration 057 — the evaluation
            config id this row belongs to, persisted discretely so
            downstream readers don't parse ``field_name``. Optional for
            backward compatibility; older callers leave it NULL.
    """
    from evaluation.orchestration import held_on_submit, write_grading_row, written_result
    from ml_evaluation.judge_notes import judge_notes_enabled
    from session_transactions import end_transaction

    params = metric_params or {}
    submit_config = {
        "id": evaluation_config_id,
        "metric": metric_type,
        "metric_parameters": params,
    }
    llm_judge, provider = build_immediate_judge(
        db,
        metric_type=metric_type,
        params=params,
        user_id=user_id,
        organization_id=organization_id,
        project_id=project_id,
        org_billing_authorized=org_billing_authorized,
    )

    if not llm_judge.ai_service:
        # No key for the judge's provider: the same bucket as a missing or
        # revoked key (evaluation_planning._RETRYABLE_ERROR_TYPES), fixed by
        # adding one or choosing another judge.
        raise JudgeFailedError(
            f"No AI service available for LLM judge ({provider})", error_type="auth"
        )

    # llm_judge_rubric: the criteria come from the task's own Bewertungsbogen
    # (task_rubrics row), not from the config. Injecting them here flips
    # is_multidim_mode() below, so the rubric metric always takes the
    # multi-dim path. Missing rubric raises — same failure convention as the
    # other terminal errors in this impl (caller persists the error row, with
    # the exception's ``code`` as the row's ``error_code``). The immediate
    # dispatch holds a sheet judge without a sheet, so this only fires when
    # the sheet went away between dispatch and grading.
    task_rubric = None
    if metric_type == "llm_judge_rubric":
        from evaluation.cell_evaluator import _resolve_task_rubric
        from project_models import Task as ProjectTask
        from task_rubric_resolution import NoUsableRubricError

        rubric_task_row = (
            db.query(ProjectTask).filter(ProjectTask.id == task_id).first()
        )
        task_rubric = (
            _resolve_task_rubric(db, rubric_task_row, params)
            if rubric_task_row is not None
            else None
        )
        if task_rubric is None:
            raise NoUsableRubricError(task_id)
        # Criteria + rubric mode (fixed roles, tagged inputs, verified
        # evidence), exactly as the bulk cell paths bind them.
        from evaluation.cell_evaluator import _rubric_score_unit_kwargs

        llm_judge.bind_task_rubric(
            task_rubric,
            margin_notes=judge_notes_enabled(params),
            **_rubric_score_unit_kwargs(params),
        )
        # Grade against the Musterlösung when the task carries one — mirrors
        # the bulk cell path's ground-truth swap.
        muster = tasks.get_insensitive(
            (rubric_task_row.data or {}), "musterloesung"
        ) or tasks.get_insensitive((rubric_task_row.data or {}), "musterlösung")
        if muster:
            reference = str(muster)

    # Multi-dim single-call mode: when custom_criteria carries max_score on
    # any dimension, the user's prompt is expected to score every dimension
    # in one LLM call (Grundprinzipien-style 4-dim rubric). Skip the
    # per-criterion fan-out and persist per-dim scores under
    # metrics[<metric>].details.scores.
    if llm_judge.is_multidim_mode():
        from project_models import Task as ProjectTask, Annotation
        from annotation_utils import extract_all_field_values
        task_row = db.query(ProjectTask).filter(ProjectTask.id == task_id).first()
        task_data = (task_row.data if task_row else {}) or {}
        # The same {context} block the bulk cell paths build: case text,
        # exam parts, and (outside rubric mode) the author's grading hints.
        from evaluation.cell_evaluator import (
            _multidim_row_passed,
            _project_eval_config,
            _rubric_text_for,
            _stamp_rubric_result,
        )

        judge_context = _immediate_judge_context(
            db, project_id, task_data, params,
            include_korrekturhinweise=task_rubric is None,
        )
        if task_rubric is not None:
            # Bind the rendered rubric so the grading template's
            # {bewertungsbogen} placeholder resolves (mirror of the bulk path).
            task_data = {
                **task_data,
                "bewertungsbogen": _rubric_text_for(llm_judge, task_rubric),
            }

        # Flatten the model/annotation output so the prompt can reference
        # individual fields by name (e.g. {{kurzantwort}}, {{begruendung}})
        # without forcing the user to write field_mappings for every one.
        # Branches by whichever target the eval is grading.
        field_outputs: Dict[str, Any] = {}
        if annotation_id:
            ann_row = db.query(Annotation).filter(Annotation.id == annotation_id).first()
            if ann_row and ann_row.result:
                field_outputs = extract_all_field_values(ann_row.result)
        # Generation case: parsed_annotation lives on the generation row
        # already in label-studio shape, so the same flattener works.
        gen_id_from_meta = (metric_params or {}).get("generation_id")
        if not field_outputs and gen_id_from_meta:
            gen_row = db.query(tasks.DBLLMResponse).filter(tasks.DBLLMResponse.id == gen_id_from_meta).first()
            parsed = getattr(gen_row, "parsed_annotation", None) if gen_row else None
            if parsed:
                field_outputs = extract_all_field_values(parsed)
        # The exam's key for the sheet stamp after the call, read now.
        project_eval_config = (
            _project_eval_config(db, project_id) if task_rubric is not None else None
        )

        # The judge call takes minutes: every input is read, and no
        # transaction stays open while the provider works
        # (session_transactions). The row is written in a short one below.
        end_transaction(db)
        multidim = llm_judge._evaluate_multidim_single_call(
            context=judge_context,
            ground_truth=reference,
            prediction=prediction,
            task_data=task_data,
            field_outputs=field_outputs,
        )
        if multidim is None or multidim.get("error") or "scores" not in multidim:
            err_msg = (
                (multidim or {}).get("error_message") or "multi-dim LLM judge produced no scores"
            )
            raise JudgeFailedError(err_msg, multidim)

        judge_prompts_used = multidim.get("_judge_prompts_used")
        # Tokens, latency, finish reason and the raw answer go into their
        # columns, as on a batch row: an immediate rubric row kept them only
        # inside metrics.details.call_metadata.
        call_columns = tasks._llm_judge_columns_from_result(multidim)
        judge_reasoning = tasks._pop_judge_reasoning(multidim)
        if task_rubric is not None:
            # rubric_id + Notenpunkte on the result, sheet provenance on the
            # prompts: the same stamp the bulk cell paths apply.
            _stamp_rubric_result(
                multidim,
                judge_prompts_used,
                task_rubric,
                project_eval_config,
                params,
            )
        # One row shape for bulk and immediate rows (details incl. the
        # <metric>_grade_points / <metric>_passed siblings, scrubbed text),
        # so every reader (exam card, score history, report snapshot) reads
        # one shape.
        row_metrics, normalized = tasks._build_multidim_judge_row_metrics(
            multidim, metric_type, None
        )
        multidim_details = row_metrics[metric_type]["details"]
        total = multidim_details["total_score"]
        total_max = multidim_details["total_max"]
        row_passed = _multidim_row_passed(row_metrics, metric_type, normalized)
        eval_row = dict(
            id=record_id,
            evaluation_id=immediate_eval_id,
            judge_run_id=judge_run_id,
            task_id=task_id,
            annotation_id=annotation_id,
            generation_id=None,
            field_name=field_name,
            # Issue #111 / migration 057: discrete carrier of the config id.
            evaluation_config_id=evaluation_config_id,
            answer_type="text",
            ground_truth=reference,
            prediction=prediction,
            metrics=held_on_submit(row_metrics, submit_config),
            judge_prompts_used=judge_prompts_used,
            raw_reasoning=judge_reasoning,
            passed=row_passed,
            **call_columns,
        )
        return written_result(
            write_grading_row(db, eval_row),
            {
                "status": "completed",
                "record_id": record_id,
                "metric": metric_type,
                "score": float(normalized),
                "total_score": total,
                "total_max": total_max,
                "grade_points": multidim_details.get("grade_points"),
                "passed": row_passed,
            },
        )

    # Derive the per-criterion key from the metric name. `llm_judge_helpfulness`
    # → criterion `helpfulness`. `llm_judge_classic` / `llm_judge_custom`
    # don't carry a single criterion in the name; fall back to the first
    # configured criterion on the evaluator.
    criterion = (
        metric_type.replace("llm_judge_", "")
        if metric_type.startswith("llm_judge_") and metric_type != "llm_judge_classic"
        and metric_type != "llm_judge_custom"
        else (llm_judge.criteria[0] if llm_judge.criteria else "helpfulness")
    )

    # Use the per-criterion path directly: this is the same call evaluate()
    # makes internally per (sample, criterion). The previous code called
    # llm_judge.evaluate_single(...) which never existed on LLMJudgeEvaluator
    # and would crash any non-Falllösung llm_judge metric in immediate-eval.
    # The same case context and task data the bulk cell paths pass.
    from project_models import Task as ProjectTask

    single_task_row = db.query(ProjectTask).filter(ProjectTask.id == task_id).first()
    single_task_data = getattr(single_task_row, "data", None)
    if not isinstance(single_task_data, dict):
        single_task_data = {}
    judge_context = _immediate_judge_context(db, project_id, single_task_data, params)
    # The judge call takes minutes: every input is read, and no transaction
    # stays open while the provider works (session_transactions). The row
    # is written in a short one below.
    end_transaction(db)
    raw = llm_judge._evaluate_single_criterion(
        context=judge_context,
        ground_truth=reference,
        prediction=prediction,
        criterion=criterion,
        task_data=single_task_data,
    )
    if raw is None or raw.get("error") or "score" not in raw:
        err_msg = (
            (raw or {}).get("error_message") or f"LLM judge produced no score for {criterion}"
        )
        raise JudgeFailedError(err_msg, raw)

    call_columns = tasks._llm_judge_columns_from_result(raw)
    judge_reasoning = tasks._pop_judge_reasoning(raw)
    raw_score = float(raw["score"])
    # Normalize to 0..1 the same way evaluate() does for the bulk path.
    score = raw_score if llm_judge.score_scale == "0-1" else (raw_score - 1) / 4
    eval_row = dict(
        id=record_id,
        evaluation_id=immediate_eval_id,
        judge_run_id=judge_run_id,
        task_id=task_id,
        annotation_id=annotation_id,
        generation_id=None,
        field_name=field_name,
        # Issue #111 / migration 057: discrete carrier of the config id.
        evaluation_config_id=evaluation_config_id,
        answer_type="text",
        ground_truth=reference,
        prediction=prediction,
        metrics=held_on_submit(
            {
                metric_type: float(score),
                f"{metric_type}_details": tasks._judge_response_blob(raw),
                "raw_score": float(score),
            },
            submit_config,
        ),
        raw_reasoning=judge_reasoning,
        passed=float(score) >= 0.5,
        **call_columns,
    )
    return written_result(
        write_grading_row(db, eval_row),
        {
            "status": "completed",
            "record_id": record_id,
            "metric": metric_type,
            "score": float(score),
        },
    )
