"""Overlay-provided LLM judges that bypass the generic judge parser.

The generic ``LLMJudgeEvaluator`` path needs a parseable score; a judge
whose result is something else (e.g. the extended edition's feedback-only
``llm_judge_feedback``, which returns written feedback and no score) plugs
in here instead. An overlay exposes::

    <package>.workers.get_inline_judge(metric) -> InlineJudge | None

(looked up through ``extension_registry``, gating class gated, so it only
answers while the package is active for the task; while the package that
answers for a metric is off for the task, the cell records the
``feature_disabled`` result instead of running the generic judge, see
:func:`inactive_inline_judge_owner`)

where an ``InlineJudge`` provides

* ``compute(*, ai_service, judge_model, temperature, max_tokens,
  thinking_budget, reasoning_effort, task_data, prediction,
  metric_params) -> dict`` — the judge call. Returns the result dict, or an
  error wrapper ``{"error": True, "error_message": ...}``. A
  ``_judge_prompts_used`` key is moved to the row's audit column, a
  ``_raw_reasoning`` key (the judge model's reasoning text, e.g. the
  service response's ``reasoning``) to the row's ``raw_reasoning`` column.
* ``build_row(*, result, error_message) -> dict`` — the metric-specific
  ``TaskEvaluation`` kwargs (``metrics``, ``passed`` and the discrete
  call-metadata columns).
* ``evaluate_single(**kwargs) -> dict`` — the immediate-evaluation lane:
  same keyword arguments as the Falllösung single-sample helper; persists
  its own row and returns the run-result dict. With an ``ai_service``
  parameter it gets the judge's service from the platform ("Ready judge"
  below).

A config of a metric registered with
``task_rubric_resolution.register_sheet_judge_metric`` whose
``metric_parameters`` say ``use_task_rubric: true`` (see
``task_rubric_resolution.is_rubric_judge``) is a sheet judge: the platform
resolves the task's usable ``task_rubrics`` row and hands it to ``compute``
and ``evaluate_single`` as ``task_rubric`` (core 2.81). Without a usable
sheet the cell gets the platform's ``rubric_missing`` error row and the judge
is not called; the immediate dispatch holds such a grading until the sheet is
ready. A judge whose functions take no ``task_rubric`` keyword never
receives it.

Aggregated runs (core 2.142). An inline judge may also provide

* ``aggregate(results, *, requested) -> dict`` — combine the results of
  several ``compute`` calls on one answer into the one result the row
  stores (``build_row`` then reads it as it reads a single result).

Such a judge is run by the platform in both lanes, the immediate one
included (its ``evaluate_single`` is not called): ``compute`` runs
:func:`aggregated_runs` times on the same answer, at once, each run in its
own thread, and ``aggregate`` receives the results in run order, a failed
run as its error wrapper, with ``requested`` the number of runs asked for.
``metric_parameters.aggregated_runs`` sets the number (1 by default, at most
:data:`MAX_AGGREGATED_RUNS`); a ``compute`` that takes ``run_index``
receives the run's index (0, 1, ...), so it can draw each run with its own
seed, one that takes ``seed`` the seed the platform resolved for the judge,
and one that takes ``max_output_tokens`` the judge model's recorded output
limit (``ml_evaluation.judge_calls.judge_for`` takes both). The
aggregate's ``_call_metadata`` is what the row meters, so it must cover
every run's calls (``ml_evaluation.judge_calls.CallLedger``). A judge
without ``aggregate`` keeps one ``compute`` per row and its own
``evaluate_single``.

Ready judge (core 2.145). A judge call takes minutes, and no worker may wait
on a provider inside a database transaction (``session_transactions``; the
workers end a transaction idle for ``WORKER_IDLE_IN_TX_TIMEOUT_MS``). An
``evaluate_single`` (or the Falllösung compute hook, which takes the same
keywords) that names an ``ai_service`` parameter receives the judge's AI
service with the caller's key resolved by the platform, exactly as for the
platform's own judges (``orchestration.ready_judge_service``: the judge
model of ``metric_parameters``, a retired official judge refused, the
user's, the group's or the organization's key), and ``db`` with no
transaction open. Without a key the config gets the platform's ``auth``
error row and the hook is not called. Such a hook makes no read on ``db``
before its provider call, or ends the read with
``session_transactions.end_transaction`` before the call, and writes its row
afterwards in a short transaction of its own (``db.add`` + ``db.commit``).
A hook that takes only ``**kwargs``, or no ``ai_service``, is called as
before: it resolves its key itself and must end its transaction before the
call the same way.

The platform owns everything around it: judge construction and key
resolution, the row context (ids, fields, prediction), bulk upsert and the
run counters. ``llm_judge_falloesung`` keeps its older dedicated hooks.
"""

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

# The signature check lives with the hook registry (orchestration imports
# it from here too).
from extension_registry import accepts_keyword

#: ``metric_parameters`` key: how often an inline judge that aggregates runs
#: on one answer (see the module doc).
AGGREGATED_RUNS_PARAM = "aggregated_runs"
#: Upper bound of :data:`AGGREGATED_RUNS_PARAM`.
MAX_AGGREGATED_RUNS = 5


def aggregates_runs(judge: Any) -> bool:
    """Whether ``judge`` combines several runs itself (has ``aggregate``)."""
    return callable(getattr(judge, "aggregate", None))


def aggregated_runs(judge: Any, metric_params: Optional[Dict[str, Any]]) -> int:
    """How many runs of ``judge`` one row combines: 1 for a judge without
    ``aggregate``, else ``metric_parameters.aggregated_runs`` (an integer,
    clamped to 1..:data:`MAX_AGGREGATED_RUNS`; anything else counts as 1)."""
    if not aggregates_runs(judge):
        return 1
    value = (metric_params or {}).get(AGGREGATED_RUNS_PARAM)
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    return max(1, min(MAX_AGGREGATED_RUNS, value))


def _failed_run(exc: BaseException) -> Dict[str, Any]:
    return {
        "error": True,
        "error_message": f"judge run failed: {type(exc).__name__}: {exc}",
        "error_type": "exception",
    }


def compute_judgment(judge: Any, *, runs: int, **compute_kwargs: Any) -> Dict[str, Any]:
    """The result a row stores for ``judge`` on one answer: one ``compute``
    for a judge without ``aggregate``, else ``runs`` runs combined by its
    ``aggregate`` (see the module doc). A run that raises is passed to
    ``aggregate`` as an error wrapper."""
    if not aggregates_runs(judge):
        return judge.compute(**compute_kwargs)
    takes_index = accepts_keyword(judge.compute, "run_index")

    def one(index: int) -> Dict[str, Any]:
        kwargs = dict(compute_kwargs)
        if takes_index:
            kwargs["run_index"] = index
        try:
            result = judge.compute(**kwargs)
        except Exception as exc:  # a run that raises is a failed run
            logging.getLogger(__name__).exception("inline judge run %s failed", index)
            return _failed_run(exc)
        return (
            result if isinstance(result, dict) else _failed_run(TypeError("no result"))
        )

    if runs <= 1:
        results: List[Dict[str, Any]] = [one(0)]
    else:
        # Each run in a copy of the caller's context, so context-bound
        # settings (the batch mode's call label) reach every run.
        # An exception in this waiting thread (the task's soft time limit)
        # leaves the pool without joining the runs still calling the provider.
        pool = ThreadPoolExecutor(
            max_workers=runs, thread_name_prefix="inline-judge-run"
        )
        finished = False
        try:
            futures = [
                pool.submit(contextvars.copy_context().run, one, i) for i in range(runs)
            ]
            results = [f.result() for f in futures]
            finished = True
        finally:
            pool.shutdown(wait=finished, cancel_futures=not finished)
    return judge.aggregate(results, requested=runs)


def resolve_inline_judge(metric: str) -> Optional[Any]:
    """The overlay's inline judge for ``metric``, or None (generic path).

    Every active package that provides ``get_inline_judge`` is asked in load
    order (``BENGER_EXTENSIONS``), and the first judge that is not None wins:
    several overlays ship inline judges for different metrics (the rubric
    overlay its graph judge, the extended overlay its feedback judge). A
    package whose lookup raises is logged and the next one is asked."""
    if not metric or metric == "llm_judge_falloesung":
        return None
    import extension_registry

    # Through the registry so the judge follows the package's runtime switch
    # (WORKER_ATTR_GATING: gated): while the owning package is off for the
    # task, the metric falls back to the generic path.
    for package, get_inline_judge in extension_registry.worker_attrs(
        "get_inline_judge"
    ):
        try:
            judge = get_inline_judge(metric)
        except Exception:  # pragma: no cover - a broken overlay must not stop grading
            logging.getLogger(__name__).exception(
                "inline judge lookup of %s failed for %s", package, metric
            )
            continue
        if judge is not None:
            return judge
    return None


def inactive_inline_judge_owner(metric: str) -> Optional[str]:
    """The package whose inline judge answers for ``metric`` while that
    package is switched off for the task, or None.

    :func:`resolve_inline_judge` returns None both when no package judges the
    metric (it takes the generic judge path) and when the package that does
    is inactive. In the second case the generic path would make a paid judge
    call with a prompt the metric was never meant for and store a junk score;
    the caller records ``feature_disabled_result(owner)`` instead, as the
    registered metric handlers do.
    """
    if not metric or metric == "llm_judge_falloesung":
        return None
    import extension_registry

    for package, get_inline_judge in extension_registry.inactive_worker_attrs(
        "get_inline_judge"
    ):
        try:
            if get_inline_judge(metric) is not None:
                return package
        except Exception:  # pragma: no cover - a broken overlay must not stop grading
            import logging

            logging.getLogger(__name__).exception(
                "inline judge lookup failed for %s", metric
            )
    return None


def feature_disabled_metrics(metric: str, package: str) -> Dict[str, Any]:
    """The ``metrics`` of the row a cell writes for ``metric`` while its
    owning ``package`` is inactive for the task."""
    import extension_activation

    result = extension_activation.feature_disabled_result(package)
    result["method"] = metric
    return {metric: result}


def feature_disabled_row(
    row: Dict[str, Any], metric: str, package: str
) -> Dict[str, Any]:
    """The full ``TaskEvaluation`` row dict of a bulk cell for ``metric``
    while its owning ``package`` is inactive (``row`` carries the context)."""
    import extension_activation

    return {
        **row,
        "metrics": feature_disabled_metrics(metric, package),
        "passed": False,
        "error_message": str(extension_activation.ExtensionInactive(package)),
    }


def sheet_grade_scale(task_rubric: Any, metric_params: Any, project_config: Any) -> Tuple[Dict[str, Any], bool]:
    """``(table, replayed)``: the complete key table a sheet judge grades
    ``task_rubric`` with, the one ``llm_judge_rubric`` applies too
    (``rubric_structure.applied_grade_scale``: the exam's key over the
    sheet's over the default, projected onto the sheet total), or on a
    replay the recorded one (``task_rubric_resolution.replay_grade_scale``)."""
    from rubric_structure import applied_grade_scale
    from task_rubric_resolution import replay_grade_scale

    recorded = replay_grade_scale(metric_params, getattr(task_rubric, "task_id", None))
    if recorded is not None:
        return recorded, True
    total = getattr(task_rubric, "total_points", None) or 100.0
    return applied_grade_scale(task_rubric, float(total), project_config), False


def _stamp_sheet_provenance(metrics: Any, metric: Optional[str], task_rubric: Any,
                            scale: Optional[Dict[str, Any]], replayed: bool,
                            grading_mode: Optional[str] = None) -> None:
    """Record on the row of a sheet judge what it graded with: the sheet,
    its graph revision, the key table and the live grading mode of a graph
    sheet (in the metric's ``details``, where ``llm_judge_rubric`` keeps
    them), unless the judge set them. ``scale`` and ``grading_mode`` are
    what ``compute`` received, None when it did not take them."""
    blob = metrics.get(metric) if isinstance(metrics, dict) and metric else None
    if not isinstance(blob, dict):
        return
    details = blob.get("details")
    if not isinstance(details, dict):
        details = blob["details"] = {}
    details.setdefault("rubric_id", getattr(task_rubric, "id", None))
    revision = getattr(task_rubric, "graph_revision_id", None)
    if revision:
        details.setdefault("graph_revision_id", revision)
    if scale is not None:
        details.setdefault("grade_scale_used", scale)
        if replayed:
            details.setdefault("grade_scale_replayed", True)
    if grading_mode and revision:
        details.setdefault("grading_mode", grading_mode)


def inline_judge_row(
    judge: Any,
    *,
    evaluator: Any,
    task_data: Optional[Dict[str, Any]],
    prediction: Any,
    metric_params: Optional[Dict[str, Any]],
    row: Dict[str, Any],
    task_rubric: Any = None,
    metric: Optional[str] = None,
    project_config: Any = None,
    grading_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Run ``judge`` with the bulk-cell evaluator's model settings and return
    the full ``TaskEvaluation`` row dict (``row`` carries the context).
    ``task_rubric`` is the sheet a sheet judge grades along (see the module
    doc); it reaches ``compute`` only when ``compute`` takes it, as does
    the key table the platform grades it with (``grade_scale``,
    :func:`sheet_grade_scale`, from ``project_config``, the project's
    ``evaluation_config``) and its live grading mode (``grading_mode``,
    ``live_grading_mode``; the caller's ``grading_mode`` wins). A successful row of a sheet judge then records
    the sheet, its graph revision and, when ``compute`` took them, that
    table and (on a graph sheet) that mode in the ``details`` of
    ``metric`` (the replay of ``evaluation.grading_replay`` reads them). A
    judge that aggregates runs is run :func:`aggregated_runs` times
    (:func:`compute_judgment`)."""
    extra: Dict[str, Any] = {}
    if task_rubric is not None and accepts_keyword(judge.compute, "task_rubric"):
        extra["task_rubric"] = task_rubric
    scale, replayed = (None, False)
    if task_rubric is not None:
        # One key for the judge and the record: the platform's rule, or on a
        # replay the recorded table.
        scale, replayed = sheet_grade_scale(task_rubric, metric_params, project_config)
        if accepts_keyword(judge.compute, "grade_scale"):
            extra["grade_scale"] = scale
        # The project's live grading mode (two passes, or the one-pass
        # fallback), unless the caller names one (a replay: the row's).
        if grading_mode is None:
            from live_grading_mode import live_grading_mode

            grading_mode = live_grading_mode(project_config)
        if accepts_keyword(judge.compute, "grading_mode"):
            extra["grading_mode"] = grading_mode
    if accepts_keyword(judge.compute, "max_output_tokens"):
        # The model's recorded output limit: the ceiling of a raised budget.
        extra["max_output_tokens"] = getattr(evaluator, "max_output_tokens", None)
    if accepts_keyword(judge.compute, "seed"):
        # The seed the platform resolved for the judge (metric parameters,
        # judge settings, the judge run); a run adds its run_index to it.
        extra["seed"] = getattr(evaluator, "seed", None)
    result = compute_judgment(
        judge,
        runs=aggregated_runs(judge, metric_params),
        ai_service=evaluator.ai_service,
        judge_model=evaluator.judge_model,
        temperature=evaluator.temperature,
        max_tokens=evaluator.max_tokens,
        thinking_budget=evaluator.thinking_budget,
        reasoning_effort=evaluator.reasoning_effort,
        task_data=task_data or {},
        prediction=str(prediction) if prediction else "",
        metric_params=metric_params or {},
        **extra,
    )
    judge_prompts = result.pop("_judge_prompts_used", None) if result else None
    import tasks

    judge_reasoning = tasks._pop_judge_reasoning(result)
    error_msg = None
    if not result or result.get("error"):
        error_msg = (result or {}).get("error_message") or "LLM judge evaluation failed"
    built = judge.build_row(result=result, error_message=error_msg)
    if task_rubric is not None and not error_msg:
        _stamp_sheet_provenance(built.get("metrics"), metric, task_rubric, extra.get("grade_scale"),
                                replayed, extra.get("grading_mode"))
    return {
        **row,
        "error_message": error_msg,
        "judge_prompts_used": judge_prompts,
        "raw_reasoning": judge_reasoning,
        **built,
    }
