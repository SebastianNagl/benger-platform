"""Metric value coercion shared by the API and the workers.

TaskEvaluation.metrics and EvaluationRun.metrics carry either the legacy
bare-float shape or the ``{"value": float|dict, "details": {...}}`` shape.
``coerce_metric_value`` turns one stored value into a float for display and
aggregation. It lives in /shared so code that runs in the worker image
(report_service, export_stream) can use it; the worker image has no
``routers`` package.

``routers.evaluations.results._coerce_metric_value`` re-exports this
function under its historical name.

Note: ``aggregate_summaries._coerce_metric_value`` is a separate, more lenient
variant (it also parses numeric strings and recurses into nested dicts) that
backs the leaderboard SQL twin. The two are intentionally not merged here.
"""

from typing import Any


def run_metric_scores(metrics: Any) -> dict:
    """An evaluation run's ``metrics`` as the dict of scores it normally is.

    Two backfill runs of the development data (model ``wm-semantic-backfill``)
    stored a list of metric names instead; such a value, or any other
    non-dict, holds no scores and reads as an empty dict, so the run counts
    without crashing the endpoints that iterate its scores."""
    return metrics if isinstance(metrics, dict) else {}


def coerce_metric_value(val: Any) -> float | None:
    """Accept either the legacy bare-float persistence shape OR the
    ``{"value": float|dict, "details": {...}}`` shape produced by
    ``SampleEvaluator._compute_metric_with_details``.

    For multi-output metrics (precision/recall/f1 from one compute call),
    the inner value is a dict: surface ``primary_metric_key`` if set,
    otherwise the first numeric value in insertion order.

    Also accepts the pre-unified-shape Korrektur Falllösung blob
    (``{"score": 51.5, "total_score": 51.5, "dimensions": {...}, ...}``)
    that earlier submit_falloesung_grade calls wrote: surface
    ``total_score`` (or ``score``) as the primary number so legacy rows
    don't render as n/a in the eval results table.
    """
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        inner = val.get("value")
        if isinstance(inner, (int, float)) and not isinstance(inner, bool):
            return float(inner)
        if isinstance(inner, dict):
            primary = val.get("primary_metric_key") or next(iter(inner), None)
            inner_v = inner.get(primary) if primary else None
            if isinstance(inner_v, (int, float)) and not isinstance(inner_v, bool):
                return float(inner_v)
        # Legacy Korrektur Falllösung shape fallback.
        for legacy_key in ("total_score", "score"):
            legacy_v = val.get(legacy_key)
            if isinstance(legacy_v, (int, float)) and not isinstance(legacy_v, bool):
                return float(legacy_v)
    return None


def row_score(metrics: Any) -> float | None:
    """The 0..1 score a ``task_evaluations`` row gives its subject, or None.

    The one reader of a row's score for every student-facing surface (score
    history, cohort roster and leaderboard). It reads both stored shapes:

    * nested: ``{"<metric>": {"value": <0..1>, "details": {...}}}``, written
      by the lexical, semantic and classification metrics and most judges;
    * flat: ``{"<metric>": <0..1>, "<metric>_details": {...}}``, written by
      the generic LLM judge's grading on submit.

    Only keys that are an evaluation of their own count
    (``metric_filters.metric_key_counts_as_evaluation``): ``raw_score``,
    ``error``, the ``_details``/``_passed``/``_raw``/``_response`` siblings
    and the Notenpunkte twin (``<judge>_grade_points``, another scale of the
    same grading) are not scores. A result that waits for its release
    (``metric_filters.metric_awaits_release``, in its blob or in the flat
    ``<metric>_details`` sibling) is not the student's yet. A top-level
    numeric ``value`` wins first; when a row carries several scores the
    largest counts. Booleans are never scores.
    """
    from metric_filters import metric_awaits_release, metric_key_counts_as_evaluation

    if not isinstance(metrics, dict):
        return None
    top = metrics.get("value")
    if _is_number(top):
        return float(top)
    best: float | None = None
    for key, stored in metrics.items():
        if key == "value" or not metric_key_counts_as_evaluation(key):
            continue
        if metric_awaits_release(metrics, key):
            continue
        value = stored.get("value") if isinstance(stored, dict) else stored
        if _is_number(value):
            best = float(value) if best is None else max(best, float(value))
    return best


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
