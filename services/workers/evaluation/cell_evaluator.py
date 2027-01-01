"""Cell-level evaluation task bodies (worker).

Extracted from ``services/workers/tasks.py`` as part of the structural
decomposition of that module. Behaviour-preserving move: each function body is
byte-identical to the original; references to ``tasks``-module globals
(``SessionLocal``, ``logger``, the per-cell helpers) are re-bound at
the top of each ``_impl`` from the ``tasks`` module **at call time**, so test
monkeypatches like ``patch("tasks.SessionLocal")`` keep applying and the import
graph stays one-way (``tasks`` imports this module; this module imports
``tasks`` only lazily inside the functions).

The ``@app.task`` wrappers (and every per-cell helper they call) live in
``worker_tasks/evaluation_cells.py`` (re-exported from ``tasks``) — only the
~1100-line bodies live here. The registered task names
(``tasks.evaluate_generation_cell`` / ``tasks.evaluate_annotation_cell``) are
unchanged.
"""
from typing import Any, Dict, List, Optional  # noqa: F401  (used by the bodies)

from case_facts import (
    configured_facts_field,
    facts_like_fields,
    missing_facts_fields,
    prompt_facts_paths,
    resolve_case_facts,
    with_case_facts,
)
from evaluation.inline_judges import (
    feature_disabled_row,
    inactive_inline_judge_owner,
    inline_judge_row,
    resolve_inline_judge,
)
from evaluation_planning import UNGRADEABLE_ERROR_TYPE
from grading_basis import stamp_rows as stamp_grading_basis_rows
import provider_batches
from metric_filters import (
    graded_reference_fields,
    is_reference_free,
    judge_reads_references_itself,
    task_data_value,
)
from task_rubric_resolution import (
    NO_RUBRIC_ERROR,
    RUBRIC_JUDGE_METRIC,
    RUBRIC_MISSING,
    is_rubric_judge,
)


def _first_task_reference(task, reference_fields) -> Any:
    """The first of ``reference_fields`` the task's data carries."""
    data = task.data or {}
    for ref in reference_fields or []:
        if not ref:
            continue
        value = task_data_value(data, ref)
        if value is not None:
            return value
    return None


def _resolve_task_rubric(db, task, metric_parameters):
    """Resolve the Bewertungsbogen row for an ``llm_judge_rubric`` cell.

    Default: the task's single ``status='active'`` rubric (enforced unique by
    ``ux_task_rubrics_one_active``). ``metric_parameters.rubric_selector``
    with ``{"generator_model_id": ...}`` overrides that and grades with a
    specific generator's newest non-archived candidate instead — the lever
    for crossed rubric-source × judge designs; on a project that requires the
    check only a confirmed one.

    Returns ``None`` when no usable rubric exists, including rubrics whose
    ``criteria`` carry no ``max_score`` (those cannot drive multi-dim mode).
    Thin delegate of ``task_rubric_resolution.resolve_grading_rubric``, the
    one lookup the immediate dispatch shares.
    """
    from task_rubric_resolution import resolve_grading_rubric

    return resolve_grading_rubric(db, task, metric_parameters)


_NO_RUBRIC_ERROR = NO_RUBRIC_ERROR


def _config_judge_run_id(judge_runs_by_config, config_id, default_judge_run_id):
    """The judge run a row of one LLM judge config belongs to: the config's
    first judge run. ``default_judge_run_id`` (the run of the non-judge
    metrics) exists only when the evaluation has such a metric, so a judge
    config's own error row (a sheet judge without a sheet) must not rely on
    it: ``judge_run_id`` is NOT NULL."""
    for entry in judge_runs_by_config.get(config_id) or []:
        if entry.get("judge_run_id"):
            return entry["judge_run_id"]
    return default_judge_run_id


# A cell that grades nothing must say why. Every place a cell passes over a
# (config, prediction field, reference field) pair records a skip with one of
# these kinds. A cell that ends without a single row turns the skips that mean
# "asked to grade, could not" into error rows, one per judge run, so the run
# shows the reason; the others are only logged and attached to the run, so a
# run that ends with no rows names them instead of "no rows produced".
SKIP_MISSING_REFERENCE = "missing_reference"
SKIP_NO_JUDGE_RUN = "no_judge_run"
SKIP_VALUE_ERROR = "value_error"
SKIP_NO_PREDICTION = "no_prediction"
SKIP_ALREADY_GRADED = "already_graded"
SKIP_NOT_APPLICABLE = "not_applicable"
_SKIPS_WITH_ROW = frozenset({SKIP_MISSING_REFERENCE, SKIP_NO_JUDGE_RUN, SKIP_VALUE_ERROR})
_SKIP_TEXT_MAX = 300


def _task_retries(task) -> int:
    """How often Celery retried this cell task (``task.request.retries``)."""
    retries = getattr(getattr(task, "request", None), "retries", 0)
    return retries if isinstance(retries, int) and not isinstance(retries, bool) else 0


def _retry_filter(retry_pairs):
    """``(pairs, field_keys)`` a timeout retry is limited to, as sets of
    ``(judge_run_id, field_key)`` and of field keys; ``(None, None)`` on a
    cell's first attempt, which runs everything."""
    if retry_pairs is None:
        return None, None
    pairs = {(str(jr), str(fk)) for jr, fk in retry_pairs}
    return pairs, {fk for _jr, fk in pairs}


def _timed_out_pairs(rows) -> List[List[str]]:
    """``[judge_run_id, field_key]`` of the cell's rows whose judge call ran
    out of time (``call_deadline.is_timeout_error``): what a timeout retry of
    the cell grades again."""
    from ai_services.call_deadline import is_timeout_error

    pairs: List[List[str]] = []
    for row in rows:
        if row.get("passed") is True or not row.get("judge_run_id"):
            continue
        if not is_timeout_error(row.get("error_type"), row.get("error_message")):
            continue
        pair = [str(row["judge_run_id"]), str(row.get("field_name"))]
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def _note_skip(skips, kind, config_id, metric, field_key, message, ground_truth=None, prediction=None):
    skips.append({
        "kind": kind,
        "config_id": config_id,
        "metric": metric,
        "field_key": field_key,
        "message": str(message)[:_SKIP_TEXT_MAX],
        "ground_truth": ground_truth,
        "prediction": prediction,
    })


def _describe_skips(skips) -> str:
    """One line naming why a cell passed over everything it was given."""
    messages = []
    for skip in skips:
        if skip["message"] not in messages:
            messages.append(skip["message"])
    if not messages:
        return "the cell had nothing to grade (no config grades this subject)"
    text = "; ".join(messages[:3])
    if len(messages) > 3:
        text += f"; and {len(messages) - 3} more"
    return text[:_SKIP_TEXT_MAX * 2]


def _rows_for_unproduced_cell(
    *, new_id, evaluation_id, task_id, subject, skips, judge_runs_by_config, default_judge_run_id
):
    """Error rows for a cell that was asked to grade and produced none.

    ``subject`` carries the cell's ``annotation_id`` or ``generation_id``.
    One row per judge run of the skipped config (a judge config's rows belong
    to its judge runs, the others to the default run), keyed like every other
    error row of the cell so a retry replaces it. They carry the
    ``ungradeable`` error type: a later missing-only run grades the pair
    again, and a judge run with nothing but such rows ends failed.
    """
    rows, seen = [], set()
    for skip in skips:
        if skip["kind"] not in _SKIPS_WITH_ROW:
            continue
        metric = skip["metric"] or ""
        run_ids = []
        if metric.startswith("llm_judge_"):
            run_ids = [
                entry["judge_run_id"]
                for entry in judge_runs_by_config.get(skip["config_id"]) or []
                if entry.get("judge_run_id")
            ]
        for judge_run_id in run_ids or [default_judge_run_id]:
            key = (judge_run_id, skip["field_key"])
            if key in seen:
                continue
            seen.add(key)
            ground_truth, prediction = skip["ground_truth"], skip["prediction"]
            rows.append({
                "id": new_id(),
                "evaluation_id": evaluation_id,
                "judge_run_id": judge_run_id,
                "task_id": task_id,
                **subject,
                "field_name": skip["field_key"],
                "evaluation_config_id": skip["config_id"],
                "answer_type": "text",
                "ground_truth": str(ground_truth) if ground_truth else "",
                "prediction": str(prediction) if prediction else "",
                "metrics": {
                    metric: {
                        "value": None,
                        "method": metric,
                        "error": skip["message"],
                        "details": {"call_metadata": {"error_type": UNGRADEABLE_ERROR_TYPE}},
                    },
                },
                "passed": False,
                "error_message": skip["message"],
                "error_type": UNGRADEABLE_ERROR_TYPE,
            })
    return rows


def _warn_cell_without_rows(logger, task_name, evaluation_id, subject, configs_for_cell, skips, wrote_rows):
    """Never end a cell with zero rows without a line in the log."""
    config_ids = [c.get("id", "unknown") for c in configs_for_cell]
    outcome = (
        f"wrote {wrote_rows} error row(s)" if wrote_rows else "wrote no row"
    )
    logger.warning(
        f"{task_name}: {outcome} for {subject} (eval {evaluation_id}, configs {config_ids}): "
        f"{_describe_skips(skips)}"
    )


def _first_judge_init_error(judge_runs_by_config, config_id) -> str:
    """Why the judge of a config could not be built (empty when unknown)."""
    for entry in judge_runs_by_config.get(config_id) or []:
        if entry.get("init_error"):
            return str(entry["init_error"])
    return ""


def _judge_init_message(base: str, init_error: str) -> str:
    return f"{base}: {init_error}" if init_error else base


def _rubric_score_unit_kwargs(metric_parameters) -> Dict[str, Any]:
    """``{"score_unit": …}`` for ``LLMJudgeEvaluator.bind_task_rubric`` when
    the Bewertungsbogen judge config sets
    ``metric_parameters.rubric_score_unit``; empty otherwise, so the judge
    applies its own default."""
    unit = metric_parameters.get("rubric_score_unit") if isinstance(metric_parameters, dict) else None
    return {"score_unit": unit.strip()} if isinstance(unit, str) and unit.strip() else {}


def _render_rubric_text(rubric, alternatives: str = "branch") -> str:
    """Plain-text rendering of a rubric for prompt injection.

    The multi-dim JSON schema carries only step keys and score bounds — the
    grading guidance prose must reach the judge through the prompt. Because
    per-task criteria vary, the user's ``custom_prompt_template`` cannot
    contain them; instead this rendering is bound to the ``{bewertungsbogen}``
    template variable at eval time.

    Thin wrapper over ``rubric_structure.rubric_prompt_text`` (kept here by
    name — tests and ``judge_evaluator`` import it from this module).
    Precedence: a pre-rendered ``generation_metadata.rendered_text`` (written
    by the extended generation worker; carries document-level context like
    alternative Lösungswege) → the structure outline (uploaded / edited
    rubrics) → the flat criteria with the ``[Schlüssel: …]`` mapping suffix.
    The Notenschlüssel is deliberately NOT rendered: the grade is derived
    server-side (``grade_for_rubric``), and a scale in the prompt would only
    bias the model.

    ``alternatives`` is what the judge that reads the text says it needs
    (``LLMJudgeEvaluator.rubric_text_alternatives``): a generated sheet with
    alternative solution paths is stored with one text per judge lane.
    """
    from rubric_structure import rubric_prompt_text

    return rubric_prompt_text(
        rubric,
        include_grade_scale=False,
        alternatives=alternatives if alternatives in ("branch", "replace") else "branch",
    )


def _rubric_text_for(evaluator, rubric) -> str:
    """The rubric's text for the lane ``evaluator`` grades in: a judge that
    scores every solution path under its own keys reads another text of a
    generated sheet than one that scores the regular steps only
    (``LLMJudgeEvaluator.rubric_text_alternatives``). An evaluator that
    cannot say reads the stored default."""
    alternatives = getattr(evaluator, "rubric_text_alternatives", None)
    return _render_rubric_text(rubric, alternatives() if callable(alternatives) else "branch")


def _project_generation_config(db, project_id):
    """The project's ``generation_config`` document, or ``None``. Read once
    per cell, in its read phase, for ``case_facts.prompt_facts_paths``."""
    if not project_id:
        return None
    try:
        from project_models import Project as _Project

        row = db.query(_Project).filter(_Project.id == project_id).first()
    except Exception:  # pragma: no cover - defensive, grading must not break
        return None
    config = getattr(row, "generation_config", None)
    return config if isinstance(config, dict) else None


def _resolve_case_facts(task_data, config, prompt_paths) -> str:
    """The case facts a judge of ``config`` sees for ``task_data`` (see
    ``shared/case_facts.py``)."""
    return resolve_case_facts(
        task_data,
        facts_field=configured_facts_field((config or {}).get("metric_parameters")),
        prompt_paths=prompt_paths,
    )


def _build_judge_context(
    task_data,
    *,
    facts_field=None,
    prompt_paths=(),
    include_case=True,
    include_korrekturhinweise=True,
) -> str:
    """The ``{context}`` block an LLM judge sees for a task.

    One builder for every judge lane (bulk generation cell, bulk annotation
    cell, immediate single-sample), so the same task always renders the same
    context: the case facts (the config's ``facts_field``, else the
    facts-like field the generation prompt reads among ``prompt_paths``,
    ranked ``sachverhalt`` | ``aufgabe`` | ``text`` | ``input`` first and
    question names last, else the first of those four keys the task carries,
    else the longest prompt field; see ``shared/case_facts.py``),
    then the case-side exam parts stored under their own task-data keys
    (never composed into the sachverhalt string — highlight spans anchor to
    its offsets) as labeled blocks, then the author's grading hints. Tasks
    without the keys keep a bare case text; a task without any key renders
    ``""``.

    ``include_korrekturhinweise=False`` is for the Bewertungsbogen judge,
    which receives the hints as their own ``<korrekturhinweise>`` block (see
    ``LLMJudgeEvaluator._evaluate_multidim_single_call``) instead of inside
    the case text, where its rules tell it to ignore instructions.
    """
    import tasks

    get_insensitive = tasks.get_insensitive
    data = task_data or {}
    context = ""
    if include_case:
        context = resolve_case_facts(
            data, facts_field=facts_field, prompt_paths=prompt_paths
        )
    for key, heading in (
        ("bearbeitervermerk", "## Bearbeitervermerk"),
        ("zusatzmaterial", "## Zusatzmaterial"),
    ):
        value = str(get_insensitive(data, key) or "").strip()
        if value:
            block = f"{heading}\n\n{value}"
            context = f"{context}\n\n{block}" if context else block
    if include_korrekturhinweise:
        hints = str(get_insensitive(data, "korrekturhinweise") or "").strip()
        if hints:
            hint_block = (
                "Zusätzliche Hinweise für die Korrektur "
                "(vom Aufgabensteller):\n"
                f"{hints}"
            )
            context = f"{context}\n\n{hint_block}" if context else hint_block
    return context


def _project_eval_config(db, project_id):
    """The project's ``evaluation_config`` document, or ``None``.

    Read lazily, once per cell, only when a Bewertungsbogen grade is about
    to be computed: the exam-level Notenschlüssel
    (``evaluation_config.grade_scale``) beats the sheet's own scale — see
    ``rubric_structure.resolve_grade_scale``.
    """
    if not project_id:
        return None
    try:
        from project_models import Project as _Project

        row = db.query(_Project).filter(_Project.id == project_id).first()
    except Exception:  # pragma: no cover - defensive, grading must not break
        return None
    config = getattr(row, "evaluation_config", None)
    return config if isinstance(config, dict) else None


def _falloesung_grade_scale_kwargs(fn, db, project_id) -> Dict[str, Any]:
    """``{"grade_scale": …}`` when the extended Falllösung compute accepts it.

    The exam-level Notenschlüssel governs the Falllösung lane too (its raw
    total is a 0-100 score). Older extended packages have no ``grade_scale``
    parameter, so probe the signature first — the same forward/backward
    compatibility convention as ``_supported_extra_kwargs``.
    """
    import inspect as _inspect

    try:
        params = _inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
        return {}
    if "grade_scale" not in params:
        return {}
    from rubric_structure import resolve_grade_scale

    scale = resolve_grade_scale(_project_eval_config(db, project_id))
    return {"grade_scale": scale} if scale else {}


def _stamp_rubric_grade(
    result, task_rubric, project_config=None, metric_parameters=None
) -> None:
    """Add ``grade_points`` / ``passed`` / ``grade_scale_source`` and the
    key table it graded with (``grade_scale_used``, ``grade_scale_sha256``)
    to a scored multi-dim result of an ``llm_judge_rubric`` cell (in place).

    Notenpunkte come from the exam's Notenschlüssel
    (``project_config["grade_scale"]``), else the rubric's own, else the
    default table scaled to its total (``rubric_structure.grade_for_rubric``).
    A replay (a ``rubric_selector.graph_revisions`` entry marked
    ``"replay": true``) grades with the ``grade_scale_used`` of the grading
    it replays instead, whatever key applies today, and is marked
    ``grade_scale_replayed: true``; any other grading carries no replay
    flag. ``_build_multidim_judge_row_metrics``
    lifts the fields into the row shape. Error results and results without
    scores are left untouched.
    """
    if not isinstance(result, dict) or result.get("error") or "scores" not in result:
        return
    from rubric_structure import (
        applied_grade_scale,
        grade_scale_sha256,
        grade_with_applied_scale,
    )
    from task_rubric_resolution import replay_grade_scale

    total = float(result.get("total_score") or 0.0)
    total_max = float(result.get("total_max") or 0.0)
    recorded = replay_grade_scale(metric_parameters, getattr(task_rubric, "task_id", None))
    used = recorded if recorded is not None else applied_grade_scale(
        task_rubric, total_max, project_config
    )
    grade_points, passed = grade_with_applied_scale(total, used)
    result["grade_points"] = grade_points
    result["passed"] = passed
    result["grade_scale_source"] = used.get("source")
    result["grade_scale_used"] = used
    result["grade_scale_sha256"] = grade_scale_sha256(used)
    if recorded is not None:
        result["grade_scale_replayed"] = True


def _stamp_rubric_result(
    result, judge_prompts, task_rubric, project_config=None, metric_parameters=None
) -> None:
    """Stamp an ``llm_judge_rubric`` judge result with its rubric provenance
    and grade (in place), for every lane that grades against a task rubric.

    ``result`` gets ``rubric_id`` (and ``graph_revision_id`` when the sheet
    carries a solution graph: the immutable revision it was graded with)
    plus the Notenpunkte fields from ``_stamp_rubric_grade`` (which reads
    the pin of ``metric_parameters``);
    ``judge_prompts`` (the ``_judge_prompts_used`` dict) gets
    ``task_rubric_id`` / ``task_rubric_generator`` so a reader can tell
    which sheet and generator the row was scored against.
    Non-dict inputs (error paths) are left untouched.
    """
    revision = getattr(task_rubric, "graph_revision_id", None)
    if isinstance(result, dict):
        result["rubric_id"] = task_rubric.id
        if revision:
            result["graph_revision_id"] = revision
        _stamp_rubric_grade(result, task_rubric, project_config, metric_parameters)
    if isinstance(judge_prompts, dict):
        judge_prompts["task_rubric_id"] = task_rubric.id
        judge_prompts["task_rubric_generator"] = task_rubric.generator_model_id


def _multidim_row_passed(metrics_dict, metric, normalized) -> bool:
    """Row-level pass flag for a multi-dim judge row: the rubric-derived
    ``details.passed`` when present, else the legacy ``value >= 0.5``."""
    details = ((metrics_dict or {}).get(metric) or {}).get("details") or {}
    if isinstance(details.get("passed"), bool):
        return details["passed"]
    return (normalized or 0.0) >= 0.5


def _falloesung_margin_notes_kwargs(fn, metric_parameters) -> Dict[str, Any]:
    """``{"margin_notes": bool}`` when the extended Falllösung compute accepts it.

    Probed like :func:`_falloesung_grade_scale_kwargs`: older extended
    packages have no ``margin_notes`` parameter.
    """
    import inspect as _inspect

    try:
        params = _inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
        return {}
    if "margin_notes" not in params:
        return {}
    return {"margin_notes": _margin_notes_enabled(metric_parameters)}


def _margin_notes_enabled(metric_parameters) -> bool:
    """Whether the judge writes margin notes: the overlay's notes provider
    decides (``ml_evaluation.judge_notes``); none means no notes.

    Imported here, not at module level, like every ml_evaluation use in
    these bodies.
    """
    from ml_evaluation.judge_notes import judge_notes_enabled

    return judge_notes_enabled(metric_parameters)


def _supported_extra_kwargs(fn, pairs) -> Dict[str, Any]:
    """Filter (name, value) pairs down to kwargs ``fn`` actually accepts.

    Older benger_extended versions predate the newer Falllösung context
    kwargs (korrekturhinweise / bearbeitervermerk / zusatzmaterial); passing
    one their hook doesn't know would TypeError, so probe the signature and
    pass each key only when it is accepted. Values are stringified with
    ``""`` for falsy inputs, matching the hook's expectations.
    """
    import inspect

    params = inspect.signature(fn).parameters
    return {name: str(value or "") for name, value in pairs if name in params}


def _end_read_transaction(db) -> None:
    """End the cell session's open transaction before slow non-DB work.

    A cell reads its inputs, then spends minutes in judge calls. Without this
    the pooled connection sits idle in transaction for the whole fan-out and
    holds AccessShareLocks on every table it read, which is what blocked the
    2026-10-15 migration on ``users``. The cell sessions set
    ``expire_on_commit = False`` so the loaded rows stay readable afterwards
    (only plain columns are used; no lazy relationship is touched). Any later
    read opens a fresh short transaction, and the call sites release it
    again right after. Commit (not rollback) so a write made while loading
    the inputs, if any helper ever does one, is kept. The rule and its
    helper live in ``session_transactions``.
    """
    from session_transactions import end_transaction

    end_transaction(db)


def evaluate_generation_cell_impl(
    self,
    evaluation_id: str,
    task_id: str,
    generation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    label_config_version: Optional[str] = None,
    already_evaluated_field_keys: Optional[List[str]] = None,
    *,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
    batch_round: int = 0,
) -> Dict[str, Any]:
    """Per-(task, generation) sub-task dispatched by the eval orchestrator.

    Loads the generation, task (and ground-truth annotation when needed),
    reconstructs its own LLM judge evaluators per process, runs all
    `configs_for_cell` × field_pairs × judges, and writes the resulting
    TaskEvaluation rows via `_bulk_upsert_task_evaluations` (a conflict is
    dropped unless it replaces a retryable error row) so retries are
    idempotent. At the end, atomically bumps the parent EvaluationRun's
    `samples_evaluated`/`samples_passed`/`samples_failed` counters.

    Returns a small breadcrumb dict for the chord header; the finalizer
    doesn't consume the return value — it reads from the DB.

    In a run in execution_mode ``batch`` (``provider_batches``) a judge
    whose call waits for its provider batch job writes no row; the cell
    returns it in ``batch_deferred_pairs``, and the sweep sends the cell
    again with those pairs as ``retry_pairs`` once the job has ended
    (``batch_round`` counts these executions).
    """
    # Resolve tasks-module globals at call time: keeps the import one-way
    # (tasks -> cell_evaluator, never back) and preserves test monkeypatches
    # like patch("tasks.SessionLocal") / patch("tasks._record_cell_attempt").
    import tasks

    SessionLocal = tasks.SessionLocal
    logger = tasks.logger
    _CELL_ATTEMPT_LIMIT = tasks._CELL_ATTEMPT_LIMIT
    _build_multidim_judge_row_metrics = tasks._build_multidim_judge_row_metrics
    _build_sample_evaluator_for_cell = tasks._build_sample_evaluator_for_cell
    _bulk_upsert_task_evaluations = tasks._bulk_upsert_task_evaluations
    _bump_evaluation_counters = tasks._bump_evaluation_counters
    _run_accepts_rows = tasks._run_accepts_rows
    _classify_cell_failure = tasks._classify_cell_failure
    _extract_field_value_from_annotation = tasks._extract_field_value_from_annotation
    _extract_field_value_from_parsed_annotation = tasks._extract_field_value_from_parsed_annotation
    get_insensitive = tasks.get_insensitive
    _llm_judge_columns_from_result = tasks._llm_judge_columns_from_result
    _judge_response_blob = tasks._judge_response_blob
    _pop_judge_reasoning = tasks._pop_judge_reasoning
    _normalize_field_key = tasks._normalize_field_key
    _publish_progress = tasks._publish_progress
    _reconstruct_judge_evaluators_for_cell = tasks._reconstruct_judge_evaluators_for_cell
    _record_cell_attempt = tasks._record_cell_attempt
    _record_cell_failure_reason = tasks._record_cell_failure_reason
    _record_cell_failure_detail = tasks._record_cell_failure_detail
    _record_gradings_without_facts = tasks._record_gradings_without_facts

    import uuid as _gen_uuid

    db = SessionLocal()
    # Loaded rows must stay usable after _end_read_transaction commits.
    db.expire_on_commit = False
    try:
        from models import EvaluationRun, Generation
        from project_models import Annotation, Task

        # Parent-status short-circuit. The legacy bundled task checked
        # `EvaluationRun.status` at the top of each iteration and bailed
        # if the user/admin cancelled mid-run; with chord fan-out, the
        # ~6940 cells are already in-flight when cancel happens, so each
        # sub-task must re-check itself or the cancellation does nothing
        # but mark the parent terminal. Avoid burning LLM quota on
        # cancelled work.
        parent_status = db.query(EvaluationRun.status).filter(
            EvaluationRun.id == evaluation_id
        ).scalar()
        # 'paused' (issue #198) skips like the terminal states: cells drain
        # without burning judge quota, the chord finalizer no-ops on paused,
        # and resume re-dispatches whatever is still missing.
        if parent_status in ("cancelled", "failed", "completed", "paused"):
            return {"status": "skipped", "reason": f"parent_{parent_status}",
                    "evaluation_id": evaluation_id, "generation_id": generation_id}

        # Poison-cell guard: cap broker-level redeliveries via Redis
        # counter so a deterministic-OOM cell doesn't loop forever.
        # Each batch round of the cell (execution_mode "batch") is its own
        # execution with its own redeliveries.
        cell_key = f"gen:{generation_id}" + (f":batch{batch_round}" if batch_round else "")
        attempts = _record_cell_attempt(evaluation_id, cell_key)
        if attempts > _CELL_ATTEMPT_LIMIT + _task_retries(self):
            logger.error(
                f"evaluate_generation_cell: poison cell — gen {generation_id} "
                f"hit attempt #{attempts} for eval {evaluation_id}; bailing"
            )
            _record_cell_failure_reason(db, evaluation_id, "poison_cell_max_attempts")
            _bump_evaluation_counters(
                db, evaluation_id=evaluation_id,
                samples_evaluated=0, samples_passed=0, samples_failed=1,
            )
            db.commit()
            return {"status": "poisoned", "evaluation_id": evaluation_id,
                    "generation_id": generation_id, "attempts": attempts}

        gen = db.query(Generation).filter(Generation.id == generation_id).first()
        if not gen:
            logger.warning(
                f"evaluate_generation_cell: generation {generation_id} not found; "
                f"skipping (eval {evaluation_id})"
            )
            return {"status": "skipped", "reason": "generation_not_found",
                    "evaluation_id": evaluation_id, "generation_id": generation_id}
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            logger.warning(
                f"evaluate_generation_cell: task {task_id} not found; skipping"
            )
            return {"status": "skipped", "reason": "task_not_found",
                    "evaluation_id": evaluation_id, "task_id": task_id}

        uses_annotation_fields = any(
            any(ref and not ref.startswith("task.") for ref in graded_reference_fields(c))
            for c in configs_for_cell
        )
        ground_truth_annotation = None
        if uses_annotation_fields:
            ann = (
                db.query(Annotation)
                .filter(Annotation.task_id == task_id, Annotation.was_cancelled == False)  # noqa: E712
                .first()
            )
            ground_truth_annotation = ann

        # Reconstruct evaluators + sample_evaluator scoped to this cell's configs.
        judge_runs_by_config, llm_judge_evaluators = _reconstruct_judge_evaluators_for_cell(
            configs_for_cell=configs_for_cell,
            judge_run_ids_by_config=judge_run_ids_by_config,
            triggered_by_user_id=triggered_by_user_id,
            organization_id=organization_id,
            db=db,
            project_id=project_id,
        )
        sample_evaluator = _build_sample_evaluator_for_cell(evaluation_id, configs_for_cell)
        from evaluation.moverscore_corpus import install_cell_corpus, load_run_corpora
        moverscore_corpora = load_run_corpora(db, evaluation_id, configs_for_cell)
        # The fields this answer's generation prompt read: where a judge
        # finds the case facts unless the config names the field.
        facts_prompt_paths = prompt_facts_paths(
            _project_generation_config(db, project_id),
            getattr(gen, "structure_key", None),
        )
        # All inputs are loaded: release the connection before the judge calls.
        _end_read_transaction(db)

        # Pre-normalize the orchestrator-supplied "already done" set so the
        # per-field-pair skip check below is a cheap set membership lookup
        # instead of re-normalizing each iteration. Skipping here avoids the
        # wasted LLM-judge call that would otherwise happen (the upsert
        # would drop the row on a graded cell, but the LLM call already
        # happened — burning quota). Mirror of the legacy skip at
        # ex-`tasks.py:2906-2909`.
        _already_done_normalized = {
            _normalize_field_key(fk, is_annotation=False)
            for fk in (already_evaluated_field_keys or [])
        }
        # A retry after judge timeouts (tasks._retry_cell_after_timeout)
        # calls only the judges that timed out; the cell's other rows stand.
        _retry_pairs, _retry_field_keys = _retry_filter(retry_pairs)

        # Local accumulators (returned to caller via counter bump at end).
        sample_results: List[Dict[str, Any]] = []
        # [judge_run_id, field_key] of the judges whose call waits for its
        # provider batch job (execution_mode "batch").
        batch_deferred: List[List[str]] = []
        skips: List[Dict[str, Any]] = []
        local_samples_evaluated = 0
        local_samples_passed = 0
        local_samples_failed = 0
        # Judge gradings that would see no case facts although the task has
        # a facts-like field (shown on the run, see case_facts).
        local_gradings_without_facts = 0

        # Inner loop — lifted from orchestrator's per-generation block at
        # ex-`tasks.py` ~lines 2882-3355. Logic preserved as-is except for:
        #   * `evaluation_id` is a closure capture (not orchestrator-local)
        #   * `evaluation.samples_evaluated = ...` per-batch commits removed
        #     (counter bump happens atomically at end via _bump_evaluation_counters)
        #   * Sample rows are accumulated and bulk-upserted at end
        for config in configs_for_cell:
            config_id = config.get("id", "unknown")
            metric = config.get("metric", "")
            prediction_fields = config.get("prediction_fields", [])
            reference_fields = graded_reference_fields(config)
            reference_free = is_reference_free(metric)
            # One grading per prediction field: the judge reads its reference
            # fields itself, so the cell grades under the first one and falls
            # back to the next when the task lacks it.
            reads_references_itself = judge_reads_references_itself(config)

            if metric.startswith("korrektur_"):
                _note_skip(
                    skips, SKIP_NOT_APPLICABLE, config_id, metric, "",
                    f"config {config_id} ({metric}) does not grade model generations",
                )
                continue

            for pred_field in prediction_fields:
                if pred_field.startswith("human:") or pred_field == "__all_human__":
                    _note_skip(
                        skips, SKIP_NOT_APPLICABLE, config_id, metric, "",
                        f"config {config_id}: prediction field '{pred_field}' grades submitted "
                        "answers, not model generations",
                    )
                    continue

                for ref_field in reference_fields:
                    field_key = f"{config_id}|{pred_field}|{ref_field}"

                    # Per-field-pair skip when this cell already has a row
                    # for this (config, pred, ref). Lifted from legacy
                    # ex-`tasks.py:2906-2909`. Without this, partial-cell
                    # retries would re-call the LLM judge for already-done
                    # field_keys (ON CONFLICT only stops the INSERT, not
                    # the upstream LLM call).
                    if _normalize_field_key(field_key, is_annotation=False) in _already_done_normalized:
                        _note_skip(
                            skips, SKIP_ALREADY_GRADED, config_id, metric, field_key,
                            f"{field_key} was already graded by an earlier run",
                        )
                        continue
                    if _retry_field_keys is not None and field_key not in _retry_field_keys:
                        continue

                    # Ground truth extraction.
                    if not ref_field:
                        ground_truth = None
                    elif ref_field.startswith("task."):
                        ground_truth = task_data_value(task.data, ref_field)
                    elif ground_truth_annotation:
                        ground_truth = _extract_field_value_from_annotation(
                            ground_truth_annotation.result or [], ref_field
                        )
                        if ground_truth is None:
                            ground_truth = task_data_value(task.data, ref_field)
                    else:
                        ground_truth = task_data_value(task.data, ref_field)
                    if ground_truth is None and reads_references_itself:
                        ground_truth = _first_task_reference(
                            task, config.get("reference_fields")[1:]
                        )
                    if ground_truth is None and not reference_free:
                        logger.warning(
                            f"Evaluation skip: reference field '{ref_field}' not found "
                            f"for task {task.id} (config {config_id})"
                        )
                        _note_skip(
                            skips, SKIP_MISSING_REFERENCE, config_id, metric, field_key,
                            f"reference field '{ref_field}' not found on the task "
                            f"(config {config_id}): nothing to grade against",
                        )
                        continue

                    # Prediction extraction.
                    base_field = pred_field
                    if pred_field.startswith("model:"):
                        base_field = pred_field[6:]
                    if pred_field == "__all_model__":
                        prediction = gen.response_content
                    else:
                        prediction = _extract_field_value_from_parsed_annotation(
                            gen.parsed_annotation, base_field
                        )
                        if prediction is None and gen.response_content:
                            prediction = gen.response_content
                    if prediction is None:
                        logger.warning(
                            f"Evaluation skip: prediction field '{pred_field}' not found "
                            f"for task {task.id}, model {gen.model_id} (config {config_id})"
                        )
                        _note_skip(
                            skips, SKIP_NO_PREDICTION, config_id, metric, field_key,
                            f"config {config_id}: the generation has no value for field '{pred_field}'",
                        )
                        continue

                    allow_unparsed = pred_field == "__all_model__"
                    try:
                        # Terminal-error row when an llm_judge_* config has no init'd evaluator.
                        if metric.startswith("llm_judge_") and config_id not in llm_judge_evaluators:
                            sample_results.append({
                                "id": str(_gen_uuid.uuid4()),
                                "evaluation_id": evaluation_id,
                                "judge_run_id": _config_judge_run_id(
                                    judge_runs_by_config, config_id, default_judge_run_id
                                ),
                                "task_id": task.id,
                                "generation_id": gen.id,
                                "field_name": field_key,
                                "evaluation_config_id": config_id,
                                "answer_type": "text",
                                "ground_truth": str(ground_truth) if ground_truth else "",
                                "prediction": str(prediction) if prediction else "",
                                "metrics": {
                                    metric: {
                                        "value": None,
                                        "method": metric,
                                        "error": _judge_init_message(
                                            "LLM judge evaluator not initialized for config "
                                            f"{config_id} — likely missing API key for the "
                                            "triggering user/org. Run skipped this metric.",
                                            _first_judge_init_error(judge_runs_by_config, config_id),
                                        ),
                                        "details": {"call_metadata": {"error_type": UNGRADEABLE_ERROR_TYPE}},
                                    },
                                },
                                "passed": False,
                                "error_type": UNGRADEABLE_ERROR_TYPE,
                                "error_message": _judge_init_message(
                                    f"LLM judge evaluator not initialized for config {config_id}",
                                    _first_judge_init_error(judge_runs_by_config, config_id),
                                ),
                            })
                            local_samples_evaluated += 1
                            local_samples_failed += 1
                            continue

                        if metric.startswith("llm_judge_") and config_id in llm_judge_evaluators:
                            # ── Multi-judge / multi-run fan-out (intra-cell) ──
                            per_judge_results: List[Dict[str, Any]] = []
                            # Case text plus the case-side exam parts. The
                            # rubric judge gets the author's grading hints
                            # as their own tagged block instead of inside
                            # the case (see _build_judge_context).
                            facts_text = _resolve_case_facts(
                                task.data, config, facts_prompt_paths
                            )
                            if not facts_text and missing_facts_fields(
                                task.data, config, facts_prompt_paths
                            ):
                                local_gradings_without_facts += 1
                            context = _build_judge_context(
                                task.data,
                                facts_field=configured_facts_field(
                                    config.get("metric_parameters")
                                ),
                                prompt_paths=facts_prompt_paths,
                                include_korrekturhinweise=metric != "llm_judge_rubric",
                            )
                            # The Falllösung hook takes the exam parts and
                            # the hints as separate kwargs.
                            bearbeitervermerk = (
                                get_insensitive(task.data, "bearbeitervermerk")
                                if task.data
                                else ""
                            ) or ""
                            zusatzmaterial = (
                                get_insensitive(task.data, "zusatzmaterial")
                                if task.data
                                else ""
                            ) or ""
                            korrekturhinweise = (
                                get_insensitive(task.data, "korrekturhinweise")
                                if task.data
                                else ""
                            ) or ""
                            eval_ground_truth = str(ground_truth) if ground_truth else ""
                            if metric in ("llm_judge_falloesung", "llm_judge_rubric") and task.data:
                                muster = (
                                    get_insensitive(task.data, "musterloesung")
                                    or get_insensitive(task.data, "musterlösung")
                                )
                                if muster:
                                    eval_ground_truth = str(muster)

                            criterion = metric.replace("llm_judge_", "")
                            if criterion in ("custom", "overall"):
                                criterion = "correctness"

                            # A sheet judge (llm_judge_rubric, or a config
                            # with use_task_rubric) grades against the task's
                            # own Bewertungsbogen; without a usable rubric the
                            # cell is a terminal config error (mirrors the
                            # evaluator-not-initialized row above).
                            task_rubric = None
                            if is_rubric_judge(config):
                                task_rubric = _resolve_task_rubric(
                                    db, task, config.get("metric_parameters")
                                )
                                _end_read_transaction(db)
                                if task_rubric is None:
                                    err = _NO_RUBRIC_ERROR.format(task_id=task.id)
                                    sample_results.append({
                                        "id": str(_gen_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": _config_judge_run_id(
                                            judge_runs_by_config, config_id, default_judge_run_id
                                        ),
                                        "task_id": task.id,
                                        "generation_id": gen.id,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                        "metrics": {
                                            metric: {
                                                "value": None,
                                                "method": metric,
                                                "error": err,
                                                "error_code": RUBRIC_MISSING,
                                                "details": {},
                                            },
                                        },
                                        "passed": False,
                                        "error_message": err,
                                    })
                                    local_samples_evaluated += 1
                                    local_samples_failed += 1
                                    continue

                            if not judge_runs_by_config.get(config_id):
                                _note_skip(
                                    skips, SKIP_NO_JUDGE_RUN, config_id, metric, field_key,
                                    f"no judge run is registered for config {config_id}: "
                                    "the run's dispatch carried none for it",
                                    ground_truth=ground_truth, prediction=prediction,
                                )
                            for jr_entry in judge_runs_by_config.get(config_id, []):
                                jr_evaluator = jr_entry["evaluator"]
                                jr_id = jr_entry["judge_run_id"]
                                jr_judge_model = jr_entry["judge_model_id"]
                                jr_run_index = jr_entry["run_index"]
                                if _retry_pairs is not None and (str(jr_id), field_key) not in _retry_pairs:
                                    continue

                                if jr_evaluator is None:
                                    not_initialized = _judge_init_message(
                                        f"judge {jr_judge_model} run {jr_run_index} not initialized",
                                        jr_entry.get("init_error") or "",
                                    )
                                    per_judge_results.append({
                                        "id": str(_gen_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": jr_id,
                                        "task_id": task.id,
                                        "generation_id": gen.id,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                        "metrics": {
                                            metric: {
                                                "value": None,
                                                "method": metric,
                                                "error": not_initialized,
                                                "details": {"call_metadata": {"error_type": UNGRADEABLE_ERROR_TYPE}},
                                            },
                                        },
                                        "passed": False,
                                        "error_type": UNGRADEABLE_ERROR_TYPE,
                                        "error_message": not_initialized,
                                    })
                                    continue

                                # A run in execution_mode "batch": a judge whose call waits for
                                # its provider batch job is left out of this execution and
                                # graded when the sweep sends the cell again (retry_pairs).
                                try:
                                    with provider_batches.call_label(f"{jr_id}|{field_key}"):
                                        inline_judge = resolve_inline_judge(metric)
                                        if task_rubric is not None and metric == RUBRIC_JUDGE_METRIC:
                                            jr_evaluator.bind_task_rubric(
                                                task_rubric,
                                                margin_notes=_margin_notes_enabled(config.get("metric_parameters")),
                                                **_rubric_score_unit_kwargs(config.get("metric_parameters")),
                                            )

                                        inline_row = {
                                            "id": str(_gen_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": jr_id,
                                            "task_id": task.id,
                                            "generation_id": gen.id,
                                            "annotation_id": None,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                        }
                                        if inline_judge is not None:
                                            # The exam's key for a sheet judge (short read).
                                            _inline_project_config = None
                                            if task_rubric is not None:
                                                _inline_project_config = _project_eval_config(db, project_id)
                                                _end_read_transaction(db)
                                            per_judge_results.append(inline_judge_row(
                                                inline_judge,
                                                evaluator=jr_evaluator,
                                                task_data=with_case_facts(task.data, facts_text),
                                                prediction=prediction,
                                                metric_params=config.get("metric_parameters"),
                                                task_rubric=task_rubric,
                                                row=inline_row,
                                                metric=metric,
                                                project_config=_inline_project_config,
                                            ))
                                            continue
                                        disabled_owner = inactive_inline_judge_owner(metric)
                                        if disabled_owner is not None:
                                            # The judging package is off for this task:
                                            # no generic judge call in its place.
                                            per_judge_results.append(
                                                feature_disabled_row(inline_row, metric, disabled_owner)
                                            )
                                            continue

                                        multidim_mode = (
                                            metric != "llm_judge_falloesung"
                                            and jr_evaluator.is_multidim_mode()
                                        )

                                        if metric == "llm_judge_falloesung":
                                            # Inactive for the task: refuses (ExtensionInactive); refused
                                            # by the registry or absent: not used at all.
                                            import extension_registry

                                            falloesung_bulk_fn = extension_registry.require_worker_attr(
                                                "get_falloesung_bulk_compute_fn",
                                                missing=(
                                                    "Metric 'llm_judge_falloesung' requires the "
                                                    "benger_extended package; it is not installed (or was refused)."
                                                ),
                                            )()
                                            _falloesung_extra = _supported_extra_kwargs(
                                                falloesung_bulk_fn,
                                                (
                                                    ("korrekturhinweise", korrekturhinweise),
                                                    ("bearbeitervermerk", bearbeitervermerk),
                                                    ("zusatzmaterial", zusatzmaterial),
                                                ),
                                            )
                                            _grade_scale_kw = _falloesung_grade_scale_kwargs(
                                                falloesung_bulk_fn, db, project_id
                                            )
                                            _end_read_transaction(db)
                                            result = falloesung_bulk_fn(
                                                ai_service=jr_evaluator.ai_service,
                                                judge_model=jr_evaluator.judge_model,
                                                temperature=jr_evaluator.temperature,
                                                max_tokens=jr_evaluator.max_tokens,
                                                sachverhalt=facts_text,
                                                musterloesung=eval_ground_truth,
                                                prediction=str(prediction) if prediction else "",
                                                thinking_budget=jr_evaluator.thinking_budget,
                                                reasoning_effort=jr_evaluator.reasoning_effort,
                                                **_falloesung_extra,
                                                **_falloesung_margin_notes_kwargs(
                                                    falloesung_bulk_fn, config.get("metric_parameters")
                                                ),
                                                **_grade_scale_kw,
                                            )
                                        elif multidim_mode:
                                            # Flatten the model's per-field output
                                            # (parsed_annotation is in label-studio
                                            # shape) so the user's prompt can
                                            # reference {{kurzantwort}} /
                                            # {{begruendung}} directly without
                                            # field_mappings.
                                            from annotation_utils import extract_all_field_values
                                            gen_field_outputs = (
                                                extract_all_field_values(gen.parsed_annotation)
                                                if getattr(gen, "parsed_annotation", None)
                                                else {}
                                            )
                                            multidim_task_data = task.data
                                            if task_rubric is not None:
                                                # Bind the rendered rubric so the
                                                # grading template's {bewertungsbogen}
                                                # placeholder resolves per task.
                                                multidim_task_data = {
                                                    **(task.data or {}),
                                                    "bewertungsbogen": _rubric_text_for(
                                                        jr_evaluator, task_rubric
                                                    ),
                                                }
                                            result = jr_evaluator._evaluate_multidim_single_call(
                                                context=context,
                                                ground_truth=eval_ground_truth,
                                                prediction=str(prediction) if prediction else "",
                                                task_data=multidim_task_data,
                                                field_outputs=gen_field_outputs,
                                            )
                                        else:
                                            result = jr_evaluator._evaluate_single_criterion(
                                                context=context,
                                                ground_truth=eval_ground_truth,
                                                prediction=str(prediction) if prediction else "",
                                                criterion=criterion,
                                                task_data=task.data,
                                            )
                                except provider_batches.BatchPending:
                                    batch_deferred.append([str(jr_id), field_key])
                                    continue

                                judge_prompts = (
                                    result.pop("_judge_prompts_used", None)
                                    if result
                                    else None
                                )
                                # The judge model's own reasoning goes to the raw_reasoning
                                # column, not into the metrics blob.
                                judge_reasoning = _pop_judge_reasoning(result)

                                if multidim_mode:
                                    if task_rubric is not None:
                                        _proj_cfg = _project_eval_config(db, project_id)
                                        _end_read_transaction(db)
                                        _stamp_rubric_result(
                                            result,
                                            judge_prompts,
                                            task_rubric,
                                            _proj_cfg,
                                            config.get("metric_parameters"),
                                        )
                                    error_msg = (
                                        result.get("error_message")
                                        if result and result.get("error")
                                        else None
                                    )
                                    metrics_dict, normalized = _build_multidim_judge_row_metrics(
                                        result, metric, error_msg,
                                    )
                                    per_judge_results.append({
                                        "id": str(_gen_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": jr_id,
                                        "task_id": task.id,
                                        "generation_id": gen.id,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                        "metrics": metrics_dict,
                                        "passed": _multidim_row_passed(metrics_dict, metric, normalized),
                                        "error_message": error_msg,
                                        "judge_prompts_used": judge_prompts,
                                        "raw_reasoning": judge_reasoning,
                                        **_llm_judge_columns_from_result(result),
                                    })
                                    continue

                                raw_score = result.get("score") if result is not None else None
                                error_msg = None
                                if raw_score is not None:
                                    if jr_evaluator.score_scale == "0-1":
                                        score = raw_score
                                    elif jr_evaluator.score_scale == "0-100":
                                        score = raw_score / 100.0
                                    else:
                                        score = (raw_score - 1) / 4
                                else:
                                    score = None
                                    error_msg = (
                                        (result.get("error_message") if result else None)
                                        or "LLM judge evaluation failed"
                                    )
                                    logger.warning(
                                        f"LLM judge {jr_judge_model} run {jr_run_index} returned None "
                                        f"for task {task.id}, field {field_key}"
                                    )

                                if metric == "llm_judge_falloesung":
                                    from benger_extended.workers.falloesung_tasks import (
                                        build_falloesung_row_dict,
                                    )
                                    per_judge_results.append({
                                        "id": str(_gen_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": jr_id,
                                        "task_id": task.id,
                                        "generation_id": gen.id,
                                        "annotation_id": None,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                        "error_message": error_msg,
                                        "judge_prompts_used": judge_prompts,
                                        "raw_reasoning": judge_reasoning,
                                        **build_falloesung_row_dict(result=result, error_message=error_msg),
                                    })
                                else:
                                    per_judge_results.append({
                                        "id": str(_gen_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": jr_id,
                                        "task_id": task.id,
                                        "generation_id": gen.id,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                        "metrics": {
                                            metric: score,
                                            "raw_score": raw_score,
                                            f"{metric}_response": _judge_response_blob(result),
                                            **(
                                                {f"{metric}_grade_points": result["grade_points"]}
                                                if result and result.get("grade_points") is not None
                                                else {}
                                            ),
                                            **(
                                                {f"{metric}_passed": 1.0 if result["passed"] else 0.0}
                                                if result and "passed" in result
                                                else {}
                                            ),
                                        },
                                        "passed": (
                                            result.get("passed", score > 0.5)
                                            if result and "passed" in result
                                            else (score > 0.5 if score is not None else False)
                                        ),
                                        "error_message": error_msg,
                                        "judge_prompts_used": judge_prompts,
                                        "raw_reasoning": judge_reasoning,
                                        **_llm_judge_columns_from_result(result),
                                    })

                            for sr in per_judge_results:
                                sample_results.append(sr)
                                local_samples_evaluated += 1
                                if sr["passed"]:
                                    local_samples_passed += 1
                                else:
                                    local_samples_failed += 1
                            continue

                        # Deterministic metric (BLEU/ROUGE/METEOR/etc.) — SampleEvaluator path.
                        install_cell_corpus(sample_evaluator, config, field_key, moverscore_corpora,
                                            ground_truth, prediction)
                        sample_result = sample_evaluator.evaluate_sample(
                            task_id=task.id,
                            field_name=field_key,
                            ground_truth=ground_truth,
                            prediction=prediction,
                            metrics_to_compute=[metric],
                            generation_id=gen.id,
                            parse_status=gen.parse_status,
                            allow_unparsed=allow_unparsed,
                            task_data=task.data,
                        )
                        if isinstance(sample_result, dict):
                            sample_result["judge_run_id"] = default_judge_run_id
                            # Issue #111 / migration 057: discrete config-id carrier.
                            sample_result["evaluation_config_id"] = config_id

                        sample_results.append(sample_result)
                        local_samples_evaluated += 1
                        if sample_result.get("passed"):
                            local_samples_passed += 1
                        elif sample_result.get("passed") is False:
                            local_samples_failed += 1

                    except ValueError as e:
                        logger.warning(f"Skipping sample: {e}")
                        _note_skip(
                            skips, SKIP_VALUE_ERROR, config_id, metric, field_key,
                            f"{field_key} could not be graded: {e}",
                            ground_truth=ground_truth, prediction=prediction,
                        )
                        continue
                    except Exception as e:
                        logger.error(f"Error evaluating sample: {e}")
                        sample_results.append({
                            "id": str(_gen_uuid.uuid4()),
                            "evaluation_id": evaluation_id,
                            "judge_run_id": default_judge_run_id,
                            "task_id": task.id,
                            "generation_id": gen.id,
                            "field_name": field_key,
                            "evaluation_config_id": config_id,
                            "answer_type": "text",
                            "ground_truth": str(ground_truth) if ground_truth else "",
                            "prediction": str(prediction) if prediction else "",
                            "metrics": {},
                            "passed": False,
                            "error_message": str(e),
                        })
                        local_samples_evaluated += 1
                        local_samples_failed += 1

        # Bulk upsert + atomic counter bump. One commit per sub-task.
        # Bump by the *actually inserted* row count (from RETURNING),
        # not by the locally-tallied counts. On Celery message
        # redelivery, all rows conflict and `n_inserted == 0`, so the
        # redelivered task contributes nothing to the parent counters
        # — defense against the `acks_late=True` double-bump path.
        # Every row records the grading scheme it was graded on
        # (grading_basis); a model generation's row never becomes a draft.
        if not sample_results and _retry_pairs is None and not batch_deferred:
            sample_results.extend(_rows_for_unproduced_cell(
                new_id=lambda: str(_gen_uuid.uuid4()),
                evaluation_id=evaluation_id,
                task_id=task.id,
                subject={"generation_id": gen.id},
                skips=skips,
                judge_runs_by_config=judge_runs_by_config,
                default_judge_run_id=default_judge_run_id,
            ))
            _warn_cell_without_rows(
                logger, "evaluate_generation_cell", evaluation_id, f"generation {gen.id}",
                configs_for_cell, skips, wrote_rows=len(sample_results),
            )
            if not sample_results:
                _record_cell_failure_detail(db, evaluation_id, _describe_skips(skips))
        if not _run_accepts_rows(db, evaluation_id):
            # Cancelled while this cell's judge calls ran: its rows would
            # become grades of a run the user stopped.
            db.rollback()
            return {"status": "skipped", "reason": "parent_cancelled",
                    "evaluation_id": evaluation_id, "generation_id": generation_id}
        stamp_grading_basis_rows(sample_results, configs_for_cell, regrade=regrade)
        n_inserted, n_passed, n_failed, n_written = _bulk_upsert_task_evaluations(
            db, sample_results
        )
        _bump_evaluation_counters(
            db,
            evaluation_id=evaluation_id,
            samples_evaluated=n_inserted,
            samples_passed=n_passed,
            samples_failed=n_failed,
        )
        if n_inserted and local_gradings_without_facts:
            logger.warning(
                f"evaluation {evaluation_id}: {local_gradings_without_facts} judge "
                f"grading(s) of task {task.id} saw no case facts although the task has "
                f"{', '.join(facts_like_fields(task.data))}; set the evaluation's "
                "facts field (metric_parameters.facts_field)"
            )
            _record_gradings_without_facts(db, evaluation_id, local_gradings_without_facts)
        db.commit()
        # Tell the API WS handler this cell landed so it can push a
        # `tick` to connected EvaluationResults clients. The handler
        # subscribes to `evaluation:progress:{project_id}` and re-fetches
        # the task-model view on each tick.
        if n_written:
            _publish_progress(
                f"evaluation:progress:{project_id}",
                {
                    "type": "cell_complete",
                    "evaluation_id": evaluation_id,
                    "task_id": task_id,
                    "generation_id": generation_id,
                    "samples_added": n_inserted,
                },
            )
        return {
            "status": "ok",
            "evaluation_id": evaluation_id,
            "task_id": task_id,
            "generation_id": generation_id,
            "samples_added": n_inserted,
            "samples_passed": n_passed,
            "samples_failed": n_failed,
            "timed_out_pairs": _timed_out_pairs(sample_results),
            "batch_deferred_pairs": batch_deferred,
        }
    except Exception as e:
        logger.error(
            f"evaluate_generation_cell failed (eval {evaluation_id}, gen {generation_id}): {e}",
            exc_info=True,
        )
        db.rollback()
        # Don't propagate — the chord finalizer must still fire. Best-effort
        # increment of `samples_failed` and record the failure reason so
        # the UI can surface *why* the cell silently produced no row.
        try:
            _record_cell_failure_reason(
                db, evaluation_id, _classify_cell_failure(e), detail=f"{type(e).__name__}: {e}"
            )
            _bump_evaluation_counters(
                db,
                evaluation_id=evaluation_id,
                samples_evaluated=0,
                samples_passed=0,
                samples_failed=1,
            )
            db.commit()
        except Exception as bump_err:
            logger.error(f"Failed to bump failed counter: {bump_err}")
        return {
            "status": "error",
            "evaluation_id": evaluation_id,
            "task_id": task_id,
            "generation_id": generation_id,
            "error": str(e),
        }
    finally:
        db.close()

def evaluate_annotation_cell_impl(
    self,
    evaluation_id: str,
    task_id: str,
    annotation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    already_evaluated_field_keys: Optional[List[str]] = None,
    *,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
) -> Dict[str, Any]:
    """Per-(task, annotation) sub-task dispatched by the eval orchestrator.

    Mirror of `evaluate_generation_cell` for the human-annotation
    evaluation path (configs whose `prediction_fields` contain
    `human:<field>` or `__all_human__`). Same structure: load + reconstruct
    + run inner block + bulk upsert + atomic counter bump.
    """
    # Resolve tasks-module globals at call time: keeps the import one-way
    # (tasks -> cell_evaluator, never back) and preserves test monkeypatches
    # like patch("tasks.SessionLocal") / patch("tasks._record_cell_attempt").
    import tasks

    SessionLocal = tasks.SessionLocal
    logger = tasks.logger
    _CELL_ATTEMPT_LIMIT = tasks._CELL_ATTEMPT_LIMIT
    _build_multidim_judge_row_metrics = tasks._build_multidim_judge_row_metrics
    _build_sample_evaluator_for_cell = tasks._build_sample_evaluator_for_cell
    _bulk_upsert_task_evaluations = tasks._bulk_upsert_task_evaluations
    _bump_evaluation_counters = tasks._bump_evaluation_counters
    _run_accepts_rows = tasks._run_accepts_rows
    _classify_cell_failure = tasks._classify_cell_failure
    _extract_field_value_from_annotation = tasks._extract_field_value_from_annotation
    get_insensitive = tasks.get_insensitive
    _llm_judge_columns_from_result = tasks._llm_judge_columns_from_result
    _judge_response_blob = tasks._judge_response_blob
    _pop_judge_reasoning = tasks._pop_judge_reasoning
    _normalize_field_key = tasks._normalize_field_key
    _publish_progress = tasks._publish_progress
    _reconstruct_judge_evaluators_for_cell = tasks._reconstruct_judge_evaluators_for_cell
    _record_cell_attempt = tasks._record_cell_attempt
    _record_cell_failure_reason = tasks._record_cell_failure_reason
    _record_cell_failure_detail = tasks._record_cell_failure_detail
    _record_gradings_without_facts = tasks._record_gradings_without_facts

    import uuid as _ann_uuid

    db = SessionLocal()
    # Loaded rows must stay usable after _end_read_transaction commits.
    db.expire_on_commit = False
    try:
        from models import EvaluationRun
        from project_models import Annotation, Task
        from annotation_utils import extract_all_field_values as _extract_all_fields
        from eval_field_classification import classify_pred_fields

        # Parent-status short-circuit — mirror of evaluate_generation_cell
        # (incl. 'paused', issue #198).
        parent_status = db.query(EvaluationRun.status).filter(
            EvaluationRun.id == evaluation_id
        ).scalar()
        if parent_status in ("cancelled", "failed", "completed", "paused"):
            return {"status": "skipped", "reason": f"parent_{parent_status}",
                    "evaluation_id": evaluation_id, "annotation_id": annotation_id}

        # Poison-cell guard — mirror of evaluate_generation_cell.
        attempts = _record_cell_attempt(evaluation_id, f"ann:{annotation_id}")
        if attempts > _CELL_ATTEMPT_LIMIT + _task_retries(self):
            logger.error(
                f"evaluate_annotation_cell: poison cell — ann {annotation_id} "
                f"hit attempt #{attempts} for eval {evaluation_id}; bailing"
            )
            _record_cell_failure_reason(db, evaluation_id, "poison_cell_max_attempts")
            _bump_evaluation_counters(
                db, evaluation_id=evaluation_id,
                samples_evaluated=0, samples_passed=0, samples_failed=1,
            )
            db.commit()
            return {"status": "poisoned", "evaluation_id": evaluation_id,
                    "annotation_id": annotation_id, "attempts": attempts}

        annotation = db.query(Annotation).filter(Annotation.id == annotation_id).first()
        if not annotation:
            logger.warning(
                f"evaluate_annotation_cell: annotation {annotation_id} not found; skipping"
            )
            return {"status": "skipped", "reason": "annotation_not_found",
                    "evaluation_id": evaluation_id, "annotation_id": annotation_id}
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            logger.warning(f"evaluate_annotation_cell: task {task_id} not found; skipping")
            return {"status": "skipped", "reason": "task_not_found",
                    "evaluation_id": evaluation_id, "task_id": task_id}

        judge_runs_by_config, llm_judge_evaluators = _reconstruct_judge_evaluators_for_cell(
            configs_for_cell=configs_for_cell,
            judge_run_ids_by_config=judge_run_ids_by_config,
            triggered_by_user_id=triggered_by_user_id,
            organization_id=organization_id,
            db=db,
            project_id=project_id,
        )
        sample_evaluator = _build_sample_evaluator_for_cell(evaluation_id, configs_for_cell)
        from evaluation.moverscore_corpus import install_cell_corpus, load_run_corpora
        moverscore_corpora = load_run_corpora(db, evaluation_id, configs_for_cell)
        # The fields the project's generation prompts read: where a judge
        # finds the case facts unless the config names the field.
        facts_prompt_paths = prompt_facts_paths(_project_generation_config(db, project_id))
        # All inputs are loaded: release the connection before the judge calls.
        _end_read_transaction(db)

        # Pre-normalize per-cell already-done set (annotation-side mirror of
        # the generation-side skip). Same rationale — avoid the wasted
        # LLM-judge call on partial-cell retries.
        _already_done_normalized = {
            _normalize_field_key(fk, is_annotation=True)
            for fk in (already_evaluated_field_keys or [])
        }
        # A retry after judge timeouts (tasks._retry_cell_after_timeout)
        # calls only the judges that timed out; the cell's other rows stand.
        _retry_pairs, _retry_field_keys = _retry_filter(retry_pairs)

        sample_results: List[Dict[str, Any]] = []
        skips: List[Dict[str, Any]] = []
        local_samples_evaluated = 0
        local_samples_passed = 0
        local_samples_failed = 0
        # Judge gradings that would see no case facts although the task has
        # a facts-like field (shown on the run, see case_facts).
        local_gradings_without_facts = 0
        gt_cache: Dict[tuple, Any] = {}

        for config in configs_for_cell:
            config_id = config.get("id", "unknown")
            metric = config.get("metric", "")
            prediction_fields = config.get("prediction_fields", [])
            reference_fields = graded_reference_fields(config)
            reference_free = is_reference_free(metric)
            # One grading per prediction field: the judge reads its reference
            # fields itself, so the cell grades under the first one and falls
            # back to the next when the task lacks it.
            reads_references_itself = judge_reads_references_itself(config)

            if metric.startswith("korrektur_"):
                _note_skip(
                    skips, SKIP_NOT_APPLICABLE, config_id, metric, "",
                    f"config {config_id} ({metric}) does not grade submitted answers",
                )
                continue

            human_fields_raw, _llm_fields = classify_pred_fields(metric, prediction_fields)
            human_pred_fields = []
            for pf in human_fields_raw:
                if pf == "__all_human__":
                    human_pred_fields.append(("__all_human__", "__all_human__"))
                elif pf.startswith("human:"):
                    human_pred_fields.append((pf, pf[6:]))
                else:
                    human_pred_fields.append((f"human:{pf}", pf))

            if not human_pred_fields:
                _note_skip(
                    skips, SKIP_NOT_APPLICABLE, config_id, metric, "",
                    f"config {config_id}: none of its prediction fields {prediction_fields} "
                    "names a submitted-answer field",
                )
                continue

            for pred_field_prefixed, base_field in human_pred_fields:
                # Extract prediction from THIS annotation.
                if base_field == "__all_human__":
                    all_values = _extract_all_fields(annotation.result or [])
                    field_predictions = [
                        (f"human:{fn}", v) for fn, v in all_values.items()
                        if isinstance(v, str)
                    ]
                else:
                    value = _extract_field_value_from_annotation(
                        annotation.result or [], base_field
                    )
                    field_predictions = [(pred_field_prefixed, value)] if value else []
                if not field_predictions:
                    _note_skip(
                        skips, SKIP_NO_PREDICTION, config_id, metric, "",
                        f"config {config_id}: the answer has no value for field '{base_field}'",
                    )

                for actual_pred_field, prediction in field_predictions:
                    for ref_field in reference_fields:
                        field_key = f"{config_id}|{actual_pred_field}|{ref_field}"

                        # Per-field-pair skip — mirror of legacy
                        # ex-`tasks.py:3485-3488`. Same wasted-LLM-call
                        # rationale as the gen-side sub-task.
                        if _normalize_field_key(field_key, is_annotation=True) in _already_done_normalized:
                            _note_skip(
                                skips, SKIP_ALREADY_GRADED, config_id, metric, field_key,
                                f"{field_key} was already graded by an earlier run",
                            )
                            continue
                        if _retry_field_keys is not None and field_key not in _retry_field_keys:
                            continue

                        gt_key = (task.id, ref_field)
                        if gt_key not in gt_cache:
                            if not ref_field:
                                gt_cache[gt_key] = None
                            else:
                                gt_cache[gt_key] = task_data_value(task.data, ref_field)
                        ground_truth = gt_cache[gt_key]
                        if ground_truth is None and reads_references_itself:
                            ground_truth = _first_task_reference(
                                task, config.get("reference_fields")[1:]
                            )
                        if ground_truth is None and not reference_free:
                            _note_skip(
                                skips, SKIP_MISSING_REFERENCE, config_id, metric, field_key,
                                f"reference field '{ref_field}' not found on the task "
                                f"(config {config_id}): nothing to grade against",
                                prediction=prediction,
                            )
                            continue

                        try:
                            if metric.startswith("llm_judge_") and config_id not in llm_judge_evaluators:
                                sample_results.append({
                                    "id": str(_ann_uuid.uuid4()),
                                    "evaluation_id": evaluation_id,
                                    "judge_run_id": _config_judge_run_id(
                                        judge_runs_by_config, config_id, default_judge_run_id
                                    ),
                                    "task_id": task.id,
                                    "generation_id": None,
                                    "annotation_id": annotation.id,
                                    "field_name": field_key,
                                    "evaluation_config_id": config_id,
                                    "answer_type": "text",
                                    "ground_truth": str(ground_truth) if ground_truth else "",
                                    "prediction": str(prediction) if prediction else "",
                                    "metrics": {
                                        metric: {
                                            "value": None,
                                            "method": metric,
                                            "error": _judge_init_message(
                                                f"LLM judge evaluator not initialized for config {config_id}",
                                                _first_judge_init_error(judge_runs_by_config, config_id),
                                            ),
                                            "details": {"call_metadata": {"error_type": UNGRADEABLE_ERROR_TYPE}},
                                        },
                                    },
                                    "passed": False,
                                    "error_type": UNGRADEABLE_ERROR_TYPE,
                                    "error_message": _judge_init_message(
                                        f"LLM judge evaluator not initialized for config {config_id}",
                                        _first_judge_init_error(judge_runs_by_config, config_id),
                                    ),
                                })
                                local_samples_evaluated += 1
                                local_samples_failed += 1
                                continue

                            if metric.startswith("llm_judge_") and config_id in llm_judge_evaluators:
                                # Same context as the generation cell: case
                                # text plus exam parts; the rubric judge gets
                                # the hints as its own tagged block.
                                facts_text = _resolve_case_facts(
                                    task.data, config, facts_prompt_paths
                                )
                                if not facts_text and missing_facts_fields(
                                    task.data, config, facts_prompt_paths
                                ):
                                    local_gradings_without_facts += 1
                                context = _build_judge_context(
                                    task.data,
                                    facts_field=configured_facts_field(
                                        config.get("metric_parameters")
                                    ),
                                    prompt_paths=facts_prompt_paths,
                                    include_korrekturhinweise=metric != "llm_judge_rubric",
                                )
                                eval_ground_truth = str(ground_truth) if ground_truth else ""
                                if metric in ("llm_judge_falloesung", "llm_judge_rubric") and task.data:
                                    muster = (
                                        get_insensitive(task.data, "musterloesung")
                                        or get_insensitive(task.data, "musterlösung")
                                    )
                                    if muster:
                                        eval_ground_truth = str(muster)
                                criterion = metric.replace("llm_judge_", "")
                                if criterion in ("custom", "overall"):
                                    criterion = "correctness"

                                # A sheet judge (llm_judge_rubric, or a config
                                # with use_task_rubric) grades against the
                                # task's own Bewertungsbogen; without a usable
                                # rubric the cell is a terminal config error
                                # (mirrors the evaluator-not-initialized row).
                                task_rubric = None
                                if is_rubric_judge(config):
                                    task_rubric = _resolve_task_rubric(
                                        db, task, config.get("metric_parameters")
                                    )
                                    _end_read_transaction(db)
                                    if task_rubric is None:
                                        err = _NO_RUBRIC_ERROR.format(task_id=task.id)
                                        sample_results.append({
                                            "id": str(_ann_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": _config_judge_run_id(
                                                judge_runs_by_config, config_id, default_judge_run_id
                                            ),
                                            "task_id": task.id,
                                            "generation_id": None,
                                            "annotation_id": annotation.id,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                            "metrics": {
                                                metric: {
                                                    "value": None,
                                                    "method": metric,
                                                    "error": err,
                                                    "error_code": RUBRIC_MISSING,
                                                    "details": {},
                                                },
                                            },
                                            "passed": False,
                                            "error_message": err,
                                        })
                                        local_samples_evaluated += 1
                                        local_samples_failed += 1
                                        continue

                                per_judge_results: List[Dict[str, Any]] = []
                                if not judge_runs_by_config.get(config_id):
                                    _note_skip(
                                        skips, SKIP_NO_JUDGE_RUN, config_id, metric, field_key,
                                        f"no judge run is registered for config {config_id}: "
                                        "the run's dispatch carried none for it",
                                        ground_truth=ground_truth, prediction=prediction,
                                    )
                                for jr_entry in judge_runs_by_config.get(config_id, []):
                                    jr_evaluator = jr_entry["evaluator"]
                                    jr_id = jr_entry["judge_run_id"]
                                    jr_judge_model = jr_entry["judge_model_id"]
                                    jr_run_index = jr_entry["run_index"]
                                    if _retry_pairs is not None and (str(jr_id), field_key) not in _retry_pairs:
                                        continue

                                    if jr_evaluator is None:
                                        not_initialized = _judge_init_message(
                                            f"judge {jr_judge_model} run {jr_run_index} not initialized",
                                            jr_entry.get("init_error") or "",
                                        )
                                        per_judge_results.append({
                                            "id": str(_ann_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": jr_id,
                                            "task_id": task.id,
                                            "generation_id": None,
                                            "annotation_id": annotation.id,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                            "metrics": {
                                                metric: {
                                                    "value": None,
                                                    "method": metric,
                                                    "error": not_initialized,
                                                    "details": {"call_metadata": {"error_type": UNGRADEABLE_ERROR_TYPE}},
                                                },
                                            },
                                            "passed": False,
                                            "error_type": UNGRADEABLE_ERROR_TYPE,
                                            "error_message": not_initialized,
                                        })
                                        continue

                                    inline_judge = resolve_inline_judge(metric)
                                    if task_rubric is not None and metric == RUBRIC_JUDGE_METRIC:
                                        jr_evaluator.bind_task_rubric(
                                            task_rubric,
                                            margin_notes=_margin_notes_enabled(config.get("metric_parameters")),
                                            **_rubric_score_unit_kwargs(config.get("metric_parameters")),
                                        )

                                    inline_row = {
                                        "id": str(_ann_uuid.uuid4()),
                                        "evaluation_id": evaluation_id,
                                        "judge_run_id": jr_id,
                                        "task_id": task.id,
                                        "generation_id": None,
                                        "annotation_id": annotation.id,
                                        "field_name": field_key,
                                        "evaluation_config_id": config_id,
                                        "answer_type": "text",
                                        "ground_truth": str(ground_truth) if ground_truth else "",
                                        "prediction": str(prediction) if prediction else "",
                                    }
                                    if inline_judge is not None:
                                        # The exam's key for a sheet judge (short read).
                                        _inline_project_config = None
                                        if task_rubric is not None:
                                            _inline_project_config = _project_eval_config(db, project_id)
                                            _end_read_transaction(db)
                                        per_judge_results.append(inline_judge_row(
                                            inline_judge,
                                            evaluator=jr_evaluator,
                                            task_data=with_case_facts(task.data, facts_text),
                                            prediction=prediction,
                                            metric_params=config.get("metric_parameters"),
                                            task_rubric=task_rubric,
                                            row=inline_row,
                                            metric=metric,
                                            project_config=_inline_project_config,
                                        ))
                                        continue
                                    disabled_owner = inactive_inline_judge_owner(metric)
                                    if disabled_owner is not None:
                                        # The judging package is off for this
                                        # task: no generic judge call in its place.
                                        per_judge_results.append(
                                            feature_disabled_row(inline_row, metric, disabled_owner)
                                        )
                                        continue

                                    multidim_mode = (
                                        metric != "llm_judge_falloesung"
                                        and jr_evaluator.is_multidim_mode()
                                    )

                                    if metric == "llm_judge_falloesung":
                                        # Inactive for the task: refuses (ExtensionInactive); refused
                                        # by the registry or absent: not used at all.
                                        import extension_registry

                                        falloesung_bulk_fn = extension_registry.require_worker_attr(
                                            "get_falloesung_bulk_compute_fn",
                                            missing=(
                                                "Metric 'llm_judge_falloesung' requires the "
                                                "benger_extended package; it is not installed (or was refused)."
                                            ),
                                        )()
                                        _grade_scale_kw = _falloesung_grade_scale_kwargs(
                                            falloesung_bulk_fn, db, project_id
                                        )
                                        _end_read_transaction(db)
                                        result = falloesung_bulk_fn(
                                            ai_service=jr_evaluator.ai_service,
                                            judge_model=jr_evaluator.judge_model,
                                            temperature=jr_evaluator.temperature,
                                            max_tokens=jr_evaluator.max_tokens,
                                            sachverhalt=facts_text,
                                            musterloesung=eval_ground_truth,
                                            prediction=str(prediction) if prediction else "",
                                            thinking_budget=jr_evaluator.thinking_budget,
                                            reasoning_effort=jr_evaluator.reasoning_effort,
                                            **_falloesung_margin_notes_kwargs(
                                                falloesung_bulk_fn, config.get("metric_parameters")
                                            ),
                                            **_grade_scale_kw,
                                        )
                                    elif multidim_mode:
                                        # Same as the gen-cell side: flatten
                                        # the human annotator's per-field
                                        # outputs so the user's prompt can
                                        # reference {{kurzantwort}} /
                                        # {{begruendung}} directly.
                                        from annotation_utils import extract_all_field_values
                                        ann_field_outputs = (
                                            extract_all_field_values(annotation.result)
                                            if getattr(annotation, "result", None)
                                            else {}
                                        )
                                        multidim_task_data = task.data
                                        if task_rubric is not None:
                                            # Bind the rendered rubric so the
                                            # grading template's
                                            # {bewertungsbogen} resolves.
                                            multidim_task_data = {
                                                **(task.data or {}),
                                                "bewertungsbogen": _rubric_text_for(
                                                    jr_evaluator, task_rubric
                                                ),
                                            }
                                        result = jr_evaluator._evaluate_multidim_single_call(
                                            context=context,
                                            ground_truth=eval_ground_truth,
                                            prediction=str(prediction) if prediction else "",
                                            task_data=multidim_task_data,
                                            field_outputs=ann_field_outputs,
                                        )
                                    else:
                                        result = jr_evaluator._evaluate_single_criterion(
                                            context=context,
                                            ground_truth=eval_ground_truth,
                                            prediction=str(prediction) if prediction else "",
                                            criterion=criterion,
                                            task_data=task.data,
                                        )

                                    judge_prompts = (
                                        result.pop("_judge_prompts_used", None)
                                        if result
                                        else None
                                    )
                                    # The judge model's own reasoning goes to the raw_reasoning
                                    # column, not into the metrics blob.
                                    judge_reasoning = _pop_judge_reasoning(result)

                                    if multidim_mode:
                                        if task_rubric is not None:
                                            _proj_cfg = _project_eval_config(db, project_id)
                                            _end_read_transaction(db)
                                            _stamp_rubric_result(
                                                result,
                                                judge_prompts,
                                                task_rubric,
                                                _proj_cfg,
                                                config.get("metric_parameters"),
                                            )
                                        error_msg = (
                                            result.get("error_message")
                                            if result and result.get("error")
                                            else None
                                        )
                                        metrics_dict, normalized = _build_multidim_judge_row_metrics(
                                            result, metric, error_msg,
                                        )
                                        per_judge_results.append({
                                            "id": str(_ann_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": jr_id,
                                            "task_id": task.id,
                                            "generation_id": None,
                                            "annotation_id": annotation.id,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                            "metrics": metrics_dict,
                                            "passed": _multidim_row_passed(metrics_dict, metric, normalized),
                                            "error_message": error_msg,
                                            "judge_prompts_used": judge_prompts,
                                            "raw_reasoning": judge_reasoning,
                                            **_llm_judge_columns_from_result(result),
                                        })
                                        continue

                                    raw_score = result.get("score") if result is not None else None
                                    error_msg = None
                                    if raw_score is not None:
                                        if jr_evaluator.score_scale == "0-1":
                                            score = raw_score
                                        elif jr_evaluator.score_scale == "0-100":
                                            score = raw_score / 100.0
                                        else:
                                            score = (raw_score - 1) / 4
                                    else:
                                        score = None
                                        error_msg = (
                                            (result.get("error_message") if result else None)
                                            or "LLM judge evaluation failed"
                                        )

                                    if metric == "llm_judge_falloesung":
                                        from benger_extended.workers.falloesung_tasks import (
                                            build_falloesung_row_dict,
                                        )
                                        per_judge_results.append({
                                            "id": str(_ann_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": jr_id,
                                            "task_id": task.id,
                                            "generation_id": None,
                                            "annotation_id": annotation.id,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                            "error_message": error_msg,
                                            "judge_prompts_used": judge_prompts,
                                            "raw_reasoning": judge_reasoning,
                                            **build_falloesung_row_dict(result=result, error_message=error_msg),
                                        })
                                    else:
                                        per_judge_results.append({
                                            "id": str(_ann_uuid.uuid4()),
                                            "evaluation_id": evaluation_id,
                                            "judge_run_id": jr_id,
                                            "task_id": task.id,
                                            "generation_id": None,
                                            "annotation_id": annotation.id,
                                            "field_name": field_key,
                                            "evaluation_config_id": config_id,
                                            "answer_type": "text",
                                            "ground_truth": str(ground_truth) if ground_truth else "",
                                            "prediction": str(prediction) if prediction else "",
                                            "metrics": {
                                                metric: score,
                                                "raw_score": raw_score,
                                                f"{metric}_response": _judge_response_blob(result),
                                                **(
                                                    {f"{metric}_grade_points": result["grade_points"]}
                                                    if result and result.get("grade_points") is not None
                                                    else {}
                                                ),
                                                **(
                                                    {f"{metric}_passed": 1.0 if result["passed"] else 0.0}
                                                    if result and "passed" in result
                                                    else {}
                                                ),
                                            },
                                            "passed": (
                                                result.get("passed", score > 0.5)
                                                if result and "passed" in result
                                                else (score > 0.5 if score is not None else False)
                                            ),
                                            "error_message": error_msg,
                                            "judge_prompts_used": judge_prompts,
                                            "raw_reasoning": judge_reasoning,
                                            **_llm_judge_columns_from_result(result),
                                        })

                                for sr in per_judge_results:
                                    sample_results.append(sr)
                                    local_samples_evaluated += 1
                                    if sr["passed"]:
                                        local_samples_passed += 1
                                    else:
                                        local_samples_failed += 1
                                continue

                            # Deterministic annotation metric.
                            install_cell_corpus(sample_evaluator, config, field_key, moverscore_corpora,
                                                ground_truth, prediction)
                            annotation_result = sample_evaluator.evaluate_sample(
                                task_id=task.id,
                                field_name=field_key,
                                ground_truth=ground_truth,
                                prediction=prediction,
                                metrics_to_compute=[metric],
                                annotation_id=annotation.id,
                                task_data=task.data,
                            )
                            annotation_result["annotation_id"] = annotation.id
                            annotation_result["generation_id"] = None
                            if isinstance(annotation_result, dict):
                                annotation_result["judge_run_id"] = default_judge_run_id
                                # Issue #111 / migration 057: discrete config-id carrier.
                                annotation_result["evaluation_config_id"] = config_id

                            sample_results.append(annotation_result)
                            local_samples_evaluated += 1
                            if annotation_result.get("passed"):
                                local_samples_passed += 1
                            elif annotation_result.get("passed") is False:
                                local_samples_failed += 1

                        except ValueError as e:
                            logger.warning(f"Skipping annotation sample: {e}")
                            _note_skip(
                                skips, SKIP_VALUE_ERROR, config_id, metric, field_key,
                                f"{field_key} could not be graded: {e}",
                                ground_truth=ground_truth, prediction=prediction,
                            )
                            continue
                        except Exception as e:
                            logger.warning(
                                f"Annotation eval failed for annotation {annotation.id}: {e}"
                            )
                            sample_results.append({
                                "id": str(_ann_uuid.uuid4()),
                                "evaluation_id": evaluation_id,
                                "judge_run_id": default_judge_run_id,
                                "task_id": task.id,
                                "generation_id": None,
                                "annotation_id": annotation.id,
                                "field_name": field_key,
                                "evaluation_config_id": config_id,
                                "answer_type": "text",
                                "ground_truth": str(ground_truth) if ground_truth else "",
                                "prediction": str(prediction) if prediction else "",
                                "metrics": {},
                                "passed": False,
                                "error_message": str(e),
                            })
                            local_samples_evaluated += 1
                            local_samples_failed += 1

        if not sample_results and _retry_pairs is None:
            sample_results.extend(_rows_for_unproduced_cell(
                new_id=lambda: str(_ann_uuid.uuid4()),
                evaluation_id=evaluation_id,
                task_id=task.id,
                subject={"generation_id": None, "annotation_id": annotation.id},
                skips=skips,
                judge_runs_by_config=judge_runs_by_config,
                default_judge_run_id=default_judge_run_id,
            ))
            _warn_cell_without_rows(
                logger, "evaluate_annotation_cell", evaluation_id, f"annotation {annotation.id}",
                configs_for_cell, skips, wrote_rows=len(sample_results),
            )
            if not sample_results:
                _record_cell_failure_detail(db, evaluation_id, _describe_skips(skips))

        if not _run_accepts_rows(db, evaluation_id):
            # Cancelled while this cell's judge calls ran (see the gen cell).
            db.rollback()
            return {"status": "skipped", "reason": "parent_cancelled",
                    "evaluation_id": evaluation_id, "annotation_id": annotation_id}

        # Bump by RETURNING-derived counts — see gen sub-task for rationale.
        # The grading scheme on every row, and a re-grade writes its rows as
        # drafts a teacher releases (grading_basis).
        stamp_grading_basis_rows(sample_results, configs_for_cell, regrade=regrade)
        n_inserted, n_passed, n_failed, n_written = _bulk_upsert_task_evaluations(
            db, sample_results
        )
        _bump_evaluation_counters(
            db,
            evaluation_id=evaluation_id,
            samples_evaluated=n_inserted,
            samples_passed=n_passed,
            samples_failed=n_failed,
        )
        if n_inserted and local_gradings_without_facts:
            logger.warning(
                f"evaluation {evaluation_id}: {local_gradings_without_facts} judge "
                f"grading(s) of task {task.id} saw no case facts although the task has "
                f"{', '.join(facts_like_fields(task.data))}; set the evaluation's "
                "facts field (metric_parameters.facts_field)"
            )
            _record_gradings_without_facts(db, evaluation_id, local_gradings_without_facts)
        db.commit()
        # Same as the gen cell — broadcast so the API WS pushes a tick.
        if n_written:
            _publish_progress(
                f"evaluation:progress:{project_id}",
                {
                    "type": "cell_complete",
                    "evaluation_id": evaluation_id,
                    "task_id": task_id,
                    "annotation_id": annotation_id,
                    "samples_added": n_inserted,
                },
            )
        return {
            "status": "ok",
            "evaluation_id": evaluation_id,
            "task_id": task_id,
            "annotation_id": annotation_id,
            "samples_added": n_inserted,
            "samples_passed": n_passed,
            "samples_failed": n_failed,
            "timed_out_pairs": _timed_out_pairs(sample_results),
        }
    except Exception as e:
        logger.error(
            f"evaluate_annotation_cell failed (eval {evaluation_id}, ann {annotation_id}): {e}",
            exc_info=True,
        )
        db.rollback()
        try:
            _record_cell_failure_reason(
                db, evaluation_id, _classify_cell_failure(e), detail=f"{type(e).__name__}: {e}"
            )
            _bump_evaluation_counters(
                db,
                evaluation_id=evaluation_id,
                samples_evaluated=0,
                samples_passed=0,
                samples_failed=1,
            )
            db.commit()
        except Exception as bump_err:
            logger.error(f"Failed to bump failed counter: {bump_err}")
        return {
            "status": "error",
            "evaluation_id": evaluation_id,
            "task_id": task_id,
            "annotation_id": annotation_id,
            "error": str(e),
        }
    finally:
        db.close()
