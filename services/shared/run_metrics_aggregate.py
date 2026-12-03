"""The run-level metric aggregate (``EvaluationRun.metrics``) from its rows.

A run's summary (the run page's "Zusammenfassung", the comparison table on
/evaluations, the report's evaluation section) reads ``EvaluationRun.metrics``:
one mean per ``"<field_name>|<metric_name>"`` over the run's
``TaskEvaluation`` rows. The evaluation worker writes it when a run finishes,
and anything that later rewrites the rows (the Notenschlüssel recompute) has
to write it again with the SAME rule, or the summary and the per-sample rows
disagree. This module is that one rule, shared by the worker and the API.

Two writers, two shapes:

* a batch run (``finalize_evaluation_run``) averages every numeric metric of
  every row, including the ``<metric>_grade_points`` / ``<metric>_passed``
  sibling keys, keyed by the row's ``field_name``;
* a grading on submit (``eval_metadata.evaluation_type == "immediate"``,
  ``_complete_immediate_run``) leaves out ``raw_score`` and the
  ``_details`` / ``_response`` / ``_raw`` / ``_passed`` keys and keys a row
  without a field as ``annotation``.

A metric value is the numeric ``value`` of the unified
``{value, method, details}`` blob or a bare number; anything else is not
aggregatable and is skipped.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

IMMEDIATE_EVALUATION_TYPE = "immediate"

# Metric keys a grading on submit leaves out of its summary.
_IMMEDIATE_SKIPPED_METRIC = "raw_score"
_IMMEDIATE_SKIPPED_SUFFIXES = ("_details", "_response", "_raw", "_passed")


def is_immediate_run(eval_metadata: Any) -> bool:
    """Whether the run's aggregate follows the grading-on-submit shape."""
    return (
        isinstance(eval_metadata, Mapping)
        and eval_metadata.get("evaluation_type") == IMMEDIATE_EVALUATION_TYPE
    )


def _metric_number(value: Any) -> Optional[float]:
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, (int, float)):
        return float(value)
    return None


def aggregate_run_metrics(
    rows: Iterable[Tuple[Optional[str], Any]], *, immediate: bool = False
) -> Dict[str, float]:
    """``{"<field_name>|<metric_name>": mean}`` over ``(field_name, metrics)``
    rows, in the batch shape or, with ``immediate``, the grading-on-submit
    shape (see the module docstring)."""
    values: Dict[str, List[float]] = {}
    for field_name, metrics in rows:
        if not isinstance(metrics, Mapping):
            continue
        if immediate:
            field_name = field_name or "annotation"
        for metric_name, metric_value in metrics.items():
            if immediate and (
                metric_name == _IMMEDIATE_SKIPPED_METRIC
                or metric_name.endswith(_IMMEDIATE_SKIPPED_SUFFIXES)
            ):
                continue
            number = _metric_number(metric_value)
            if number is None:
                continue
            values.setdefault(f"{field_name}|{metric_name}", []).append(number)
    return {key: sum(vals) / len(vals) for key, vals in values.items() if vals}


def aggregate_runs_metrics_from_db(
    db: Session, runs: Iterable[Tuple[str, Any]]
) -> Dict[str, Dict[str, float]]:
    """``{run_id: aggregate}`` for ``(run_id, eval_metadata)`` pairs, read in
    the caller's session (so rows it rewrote but has not committed count).

    Reads the rows' ``metrics_lite`` from the ``task_evaluation_metric_keys``
    mirror instead of the full metrics blob: the projection drops only the
    nested ``details`` / ``method`` / ``raw`` / ``justification`` of each
    metric and keeps its ``value`` and every bare number, so the aggregate is
    the same while a run's judge prose is never read.
    """
    from models import TaskEvaluationMetricKeys

    metadata_by_run = dict(runs)
    if not metadata_by_run:
        return {}
    db.flush()
    rows_by_run: Dict[str, List[Tuple[Optional[str], Any]]] = {
        run_id: [] for run_id in metadata_by_run
    }
    for run_id, field_name, metrics in db.execute(
        select(
            TaskEvaluationMetricKeys.evaluation_id,
            TaskEvaluationMetricKeys.field_name,
            TaskEvaluationMetricKeys.metrics_lite,
        ).where(TaskEvaluationMetricKeys.evaluation_id.in_(list(metadata_by_run)))
    ):
        rows_by_run[run_id].append((field_name, metrics))
    return {
        run_id: aggregate_run_metrics(
            rows, immediate=is_immediate_run(metadata_by_run[run_id])
        )
        for run_id, rows in rows_by_run.items()
    }
