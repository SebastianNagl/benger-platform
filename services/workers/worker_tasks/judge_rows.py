"""Row builders for LLM-judge results: the columns, the stored blob and the multi-dimension metrics of one judge answer.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Optional

from judge_output import CALL_METADATA_COLUMNS as _CALL_METADATA_COLUMNS, scrub_control_chars as _scrub_control_chars, strip_control_chars as _strip_control_chars


def get_insensitive(d: dict, key: str, default=""):
    """Get a value from dict with case-insensitive key lookup. Prefers exact match."""
    if key in d:
        return d[key]
    lower = key.lower()
    for k in d:
        if k.lower() == lower:
            return d[k]
    return default


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_get_insensitive = get_insensitive


def _pop_judge_reasoning(result: Optional[dict]) -> Optional[str]:
    """Move the judge model's reasoning out of a judge ``result`` dict.

    The evaluator puts the reasoning text the judge's provider returned
    (``response["reasoning"]``) under ``_raw_reasoning``. It belongs in the
    ``task_evaluations.raw_reasoning`` column, not in the metrics blob the
    score readers parse, so the row builders pop it here, next to the
    ``_judge_prompts_used`` pop. ``None`` when the judge returned none.
    """
    if not isinstance(result, dict):
        return None
    reasoning = result.pop("_raw_reasoning", None)
    if not isinstance(reasoning, str) or not reasoning:
        return None
    return _strip_control_chars(reasoning)


def _llm_judge_columns_from_result(result: Optional[dict]) -> dict:
    """Phase 6.6: pull the eight academic-rigor column values + raw_output
    out of an LLM-judge ``result`` dict (which carries ``_call_metadata``
    and ``_raw_output`` after the evaluator change).

    Returns a kwargs dict suitable for splatting into the ``TaskEvaluation``
    constructor. Empty dict for non-LLM-judge results so deterministic
    metrics keep writing a row with NULL columns.
    """
    if not result or not isinstance(result, dict):
        return {}
    call_meta = result.get("_call_metadata") or {}
    if not isinstance(call_meta, dict):
        return {}
    return {
        "seed": call_meta.get("seed"),
        "finish_reason": call_meta.get("finish_reason"),
        "truncated": bool(call_meta.get("truncated", False)),
        "refusal": bool(call_meta.get("refusal", False)),
        "error_type": call_meta.get("error_type"),
        "latency_ms": call_meta.get("response_time_ms"),
        "input_tokens": call_meta.get("input_tokens"),
        "output_tokens": call_meta.get("output_tokens"),
        "raw_output": _strip_control_chars(result.get("_raw_output")),
    }


def _call_metadata_without_columns(meta):
    """``meta`` without the keys the row's columns hold
    (``judge_output.CALL_METADATA_COLUMNS``; ``error_type`` and every key no
    column holds stay); anything but a dict unchanged."""
    if isinstance(meta, dict):
        return {k: v for k, v in meta.items() if k not in _CALL_METADATA_COLUMNS}
    return meta


def _judge_response_blob(result: Optional[dict]):
    """The judge ``result`` as stored whole in a row's metrics (under
    ``<metric>_response`` or ``<metric>_details`` of a single-score judge).

    The same rule as :func:`_judge_call_details`: when
    ``_llm_judge_columns_from_result`` of it fills the row's columns, the raw
    answer and the column-held call keys live only there. The blob keeps its
    ``_call_metadata`` object, which marks it as a judge result
    (``judge_output.with_call_columns``, migration 203). The caller's
    ``result`` is not changed.
    """
    if not isinstance((result or {}).get("_call_metadata"), dict) or not (
        _llm_judge_columns_from_result(result)
    ):
        return result
    blob = {k: v for k, v in result.items() if k != "_raw_output"}
    blob["_call_metadata"] = _call_metadata_without_columns(blob["_call_metadata"])
    return blob


def _judge_call_details(multidim: Optional[dict]) -> dict:
    """The ``raw_output`` / ``call_metadata`` part of a judge row's ``details``.

    Every row builder also writes ``_llm_judge_columns_from_result`` of the
    same result into the row's columns. When that fills them, the raw answer
    lives only in ``task_evaluations.raw_output`` and ``details.call_metadata``
    keeps only the keys no column holds (temperature, retries, provider,
    billing ids, ``error_type``). Storing both copied the 10-30 KB judge
    answer into the metrics blob of nearly every judge row, which every score
    reader then de-TOASTed. A result that yields no columns (none, or a
    malformed ``_call_metadata``) keeps both in ``details`` as before.
    """
    src = multidim if isinstance(multidim, dict) else {}
    meta = src.get("_call_metadata", {})
    if not _llm_judge_columns_from_result(src):
        return {
            "raw_output": _strip_control_chars(src.get("_raw_output", "")),
            "call_metadata": meta,
        }
    return {"call_metadata": _call_metadata_without_columns(meta)}


def _build_multidim_judge_row_metrics(
    multidim: Optional[dict],
    metric: str,
    error_msg: Optional[str],
) -> tuple[dict, Optional[float]]:
    """Build the canonical ``TaskEvaluation.metrics`` dict for a multi-dim LLM judge row.

    Mirrors the shape produced by the immediate-eval path in
    ``_evaluate_llm_judge_single`` so bulk-eval and immediate-eval rows
    are queryable with the same JSON path. Returns ``(metrics_dict, normalized_value)``
    where ``normalized_value`` is in ``[0, 1]`` (total_score / total_max)
    or ``None`` on error / missing scores.

    For error cases the metrics blob still carries the metric key with
    ``value=None`` and the ``error`` message, so downstream consumers
    (``_row_has_score`` / ``_row_is_terminal_error``) treat it as a
    terminal failure instead of an unscored row.
    """
    if not multidim or multidim.get("error") or "scores" not in multidim:
        return (
            {
                metric: {
                    "value": None,
                    "method": metric,
                    "details": {
                        **_judge_call_details(multidim),
                        # A judge that found the inputs not evaluable says why.
                        **(
                            {"assessment": _scrub_control_chars(multidim["assessment"])}
                            if isinstance((multidim or {}).get("assessment"), dict)
                            else {}
                        ),
                    },
                    "error": _strip_control_chars(
                        error_msg
                        or (multidim or {}).get("error_message")
                        or "multi-dim LLM judge produced no scores"
                    ),
                },
            },
            None,
        )

    total = float(multidim.get("total_score") or 0.0)
    total_max = float(multidim.get("total_max") or 0.0)
    normalized = total / total_max if total_max > 0 else 0.0
    details = {
        "scores": _scrub_control_chars(multidim["scores"]),
        "total_score": total,
        "total_max": total_max,
        "overall_assessment": _strip_control_chars(
            multidim.get("overall_assessment", "")
        ),
        **_judge_call_details(multidim),
    }
    # Notes the rubric judge set through an overlay (ml_evaluation.judge_notes),
    # anchored to passages of the answer.
    if multidim.get("annotations") is not None:
        details["annotations"] = _scrub_control_chars(multidim["annotations"])
    # A sheet graded per requirement (ml_evaluation.checklist_scoring): how it
    # was scored (unit, totals of every reading, the path counted at each
    # Weichenstellung) and the judge's findings beside the points (status,
    # review reasons, error chains, improvements). The requirement marks
    # themselves are part of ``scores``.
    for key in ("checklist", "assessment"):
        if isinstance(multidim.get(key), dict):
            details[key] = _scrub_control_chars(multidim[key])
    # llm_judge_rubric provenance: which task_rubrics row produced the
    # criteria this row was scored against.
    if multidim.get("rubric_id"):
        details["rubric_id"] = multidim["rubric_id"]
    # ... and, for a sheet that carries a solution graph, the immutable
    # graph revision (task_rubric_graphs) it was graded with.
    if multidim.get("graph_revision_id"):
        details["graph_revision_id"] = multidim["graph_revision_id"]
    metrics: dict = {
        metric: {
            "value": float(normalized),
            "method": metric,
            "details": details,
            "error": None,
        },
        "raw_score": float(normalized),
    }
    # Notenpunkte from the rubric's Notenschlüssel (stamped by the cell path
    # via rubric_structure.grade_for_rubric): nested under details AND as the
    # <metric>_grade_points / <metric>_passed siblings, mirroring the
    # falloesung row shape so the report snapshot, score history and exam
    # cards read one shape.
    grade_points = multidim.get("grade_points")
    if isinstance(grade_points, (int, float)) and not isinstance(grade_points, bool):
        details["grade_points"] = grade_points
        metrics[f"{metric}_grade_points"] = float(grade_points)
    if isinstance(multidim.get("passed"), bool):
        details["passed"] = multidim["passed"]
        metrics[f"{metric}_passed"] = 1.0 if multidim["passed"] else 0.0
    if multidim.get("grade_scale_source"):
        details["grade_scale_source"] = multidim["grade_scale_source"]
    # The key table the grade was computed with, so a pinned replay can
    # grade with exactly it (cell_evaluator._stamp_rubric_grade).
    for key in (
        "grade_scale_used",
        "grade_scale_sha256",
        "grade_scale_replayed",
    ):
        if key in multidim:
            details[key] = multidim[key]
    return metrics, float(normalized)
