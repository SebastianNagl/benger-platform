"""Single source of truth for the "real metric key" noise filter.

Used to be a private helper in `routers/projects/helpers.py`, but the
projects-list, dashboard, leaderboard and worker recompute paths all need
the same predicate to agree on what counts as a "real" metric. Hosting it
here lets both the API (which has /shared on sys.path) and the worker
(ditto) import the same definition without one reaching into the other's
package surface.
"""

import json
import re
from typing import Any, List, Optional, Tuple

# Metric-key noise stripped out of the "scored (subject, metric) pairs" tally.
# Mirrors the dropdown filter in routers/evaluations/metadata.py so the tile
# and the metric list agree on what counts as a "real" metric.
_METRIC_NOISE_SUFFIXES: Tuple[str, ...] = (
    "_details",
    "_raw",
    "_passed",
    "_grade_points",
    "_response",
)
_METRIC_EXCLUDED_KEYS = frozenset({"raw_score", "error"})

# Sub-metric names that look like noise (end in a suffix above) but are
# registered as displayable standalone metrics in the frontend metric
# registry. Without this override the aggregator + tile counters would drop
# them on the floor and the leaderboard column shows n/a for everyone even
# though the per-row value exists (see aggregate_summaries.py — the
# UNION ALL that lifts grade_points out of `details`).
_METRIC_REGISTERED_OVERRIDES = frozenset(
    {
        "llm_judge_falloesung_grade_points",
        # The rubric judge's twin. Same reason, same consequence: without
        # it a Bewertungsbogen-graded project shows n/a in the Notenpunkte
        # column while every row carries the value.
        "llm_judge_rubric_grade_points",
    }
)


_GRADE_POINTS_SUFFIX = "_grade_points"

# Base metrics whose Notenpunkte twin is a registered standalone metric,
# derived from the overrides so the leaderboard SQL that lifts
# `details.grade_points` (aggregate_summaries.py) and this filter cannot
# disagree on which metrics carry one.
GRADE_POINT_LIFT_BASES: Tuple[str, ...] = tuple(
    sorted(
        key[: -len(_GRADE_POINTS_SUFFIX)]
        for key in _METRIC_REGISTERED_OVERRIDES
        if key.endswith(_GRADE_POINTS_SUFFIX)
    )
)


def metric_key_is_real(key: Optional[str]) -> bool:
    """True for keys that are displayable / aggregatable metrics."""
    if not key or key in _METRIC_EXCLUDED_KEYS:
        return False
    if key in _METRIC_REGISTERED_OVERRIDES:
        return True
    return not key.endswith(_METRIC_NOISE_SUFFIXES)


# Legacy underscore alias — many call sites already use this name.
_metric_key_is_real = metric_key_is_real


def metric_key_counts_as_evaluation(key: Optional[str]) -> bool:
    """True for keys that are an evaluation of their own.

    Narrower than :func:`metric_key_is_real`: a registered override is a
    second view of its base metric (the Notenpunkte of the same judge call),
    so it gets a leaderboard column but must not count as a second
    evaluation. Counting it made every judged answer show up twice in the
    project tile.
    """
    return metric_key_is_real(key) and key not in _METRIC_REGISTERED_OVERRIDES


# ---------------------------------------------------------------------------
# Historical-only metrics
# ---------------------------------------------------------------------------
#: BERTScore and Semantic Similarity results computed before core 2.119 read
#: lowercased text (``SampleEvaluator._normalize_value``) through cased
#: models. Migration 184 relabelled every stored result of them to these
#: ids, so the numbers stay readable but never pass as the fixed metric;
#: saved selections kept the fixed metric. Mirrored on the frontend in
#: evaluation-types.ts.
LOWERCASED_LEGACY_METRICS = {
    "bertscore": "bertscore_lowercased_legacy",
    "semantic_similarity": "semantic_similarity_lowercased_legacy",
}

#: FactCC, QAGS and Coherence results computed before core 2.120 came from
#: implementations that did not compute what the names claim (FactCC ran an
#: entailment-only SummaC variant or read the wrong class, QAGS asked an
#: untrained t5-small, Coherence was a presence heuristic on lowercased
#: text). Migration 185 relabelled every stored result of them to these ids;
#: saved selections kept the fixed metric. Mirrored on the frontend in
#: evaluation-types.ts.
FACTUALITY_LEGACY_METRICS = {
    "factcc": "factcc_legacy",
    "qags": "qags_legacy",
    "coherence": "coherence_legacy",
}

#: Every fixed metric whose earlier results moved to a legacy id, with that id.
RELABELLED_LEGACY_METRICS = {**LOWERCASED_LEGACY_METRICS, **FACTUALITY_LEGACY_METRICS}

#: Metrics only historical results carry: migration 182 relabelled the old
#: word-level MoverScore to ``word_mover_legacy`` and migration 183 moved
#: every saved selection of it to ``moverscore``; migrations 184 and 185
#: relabelled the earlier results of the metrics in
#: :data:`RELABELLED_LEGACY_METRICS`. Nothing selects or computes them any
#: more: the API refuses a config that names one and the worker computes none.
HISTORICAL_METRICS = frozenset({"word_mover_legacy"}) | frozenset(
    RELABELLED_LEGACY_METRICS.values()
)


def is_historical_metric(metric_name: Any) -> bool:
    """Whether ``metric_name`` only labels historical results
    (:data:`HISTORICAL_METRICS`)."""
    return isinstance(metric_name, str) and metric_name in HISTORICAL_METRICS


#: The metric each historical label's results were meant to be, which a
#: config selects instead.
HISTORICAL_METRIC_REPLACEMENTS = {
    "word_mover_legacy": "moverscore",
    **{legacy: fixed for fixed, legacy in RELABELLED_LEGACY_METRICS.items()},
}


def historical_metric_message(metric_name: str) -> str:
    """Why a config may not select the historical label ``metric_name``, for
    the API's 422 and the worker's refusal."""
    return (
        f"Metric '{metric_name}' only labels historical results and is no "
        f"longer computed; select '{HISTORICAL_METRIC_REPLACEMENTS[metric_name]}' instead"
    )


#: A saved config of a fixed metric whose results were relabelled gets this
#: suffix on its id (migrations 184 and 185 and the import of an older
#: export), so the legacy rows never count as the fixed metric's results of
#: that config.
RELABELLED_CONFIG_ID_SUFFIXES = {
    "bertscore": "-cased",
    "semantic_similarity": "-cased",
    "factcc": "-kryscinski2020",
    "qags": "-wang2020",
    "coherence": "-entitygraph",
}

#: Display names of the legacy ids (the frontend's evaluation-types.ts and
#: report_snapshot.py name them the same).
LEGACY_METRIC_NAMES = {
    "bertscore_lowercased_legacy": "BERTScore on lowercased text (legacy)",
    "semantic_similarity_lowercased_legacy": "Semantic Similarity on lowercased text (legacy)",
    "factcc_legacy": "FactCC, earlier implementation (legacy)",
    "qags_legacy": "QAGS, earlier implementation (legacy)",
    "coherence_legacy": "Coherence, earlier heuristic (legacy)",
}

#: The ``details`` key only a result of the current implementation records,
#: per relabelled metric (exports carry no core version, so the details tell
#: a current result from an earlier one).
_CURRENT_RESULT_KEYS = {
    "factcc": "revision",
    "qags": "qg_model",
    "coherence": "edge_count",
}


def is_current_result(metric_name: str, blob: Any) -> bool:
    """Whether a stored result of a relabelled metric
    (:data:`RELABELLED_LEGACY_METRICS`) comes from its current
    implementation. The result's details tell: a cased BERTScore result
    (core 2.119 or later) records ``backend: "bert_score"`` and the scorer
    ``hash``, a cased Semantic Similarity result its ``max_seq_length`` and
    ``truncated`` flag, and a FactCC, QAGS or Coherence result of core 2.120
    or later its checkpoint ``revision``, its ``qg_model`` or its entity
    graph's ``edge_count``. Earlier results never recorded these. True for
    any other metric."""
    if metric_name not in RELABELLED_LEGACY_METRICS:
        return True
    details = blob.get("details") if isinstance(blob, dict) else None
    if not isinstance(details, dict):
        return False
    if metric_name == "bertscore":
        return details.get("backend") == "bert_score" and "hash" in details
    if metric_name == "semantic_similarity":
        return "max_seq_length" in details and "truncated" in details
    return _CURRENT_RESULT_KEYS[metric_name] in details


def relabel_legacy_results(metrics: Any) -> Tuple[Any, List[str]]:
    """``metrics`` (one ``task_evaluations.metrics`` dict) with each earlier
    result of a relabelled metric (:func:`is_current_result` false) moved to
    its legacy id, as migrations 184 and 185 moved the stored ones: the key
    and the ``method`` its result names. A ``None`` result (a failed
    computation) carries nothing to mislabel and stays. Returns the metrics
    and the fixed ids moved; idempotent."""
    if not isinstance(metrics, dict):
        return metrics, []
    moved = [
        fixed
        for fixed, legacy in RELABELLED_LEGACY_METRICS.items()
        if metrics.get(fixed) is not None
        and legacy not in metrics
        and not is_current_result(fixed, metrics[fixed])
    ]
    if not moved:
        return metrics, []
    result = {}
    for key, blob in metrics.items():
        if key in moved:
            legacy = RELABELLED_LEGACY_METRICS[key]
            if isinstance(blob, dict) and "method" in blob:
                blob = {**blob, "method": legacy}
            result[legacy] = blob
        else:
            result[key] = blob
    return result, moved


def relabel_legacy_record(value: Any, metrics: Any = None) -> Any:
    """``value`` (a run-level record of what was computed: run metrics, run
    metadata and config snapshots, judge-run snapshots) with the relabelled
    metrics moved to their legacy ids, as migrations 184 and 185 moved them:
    metric names, the metric part of ``<config>|...|<metric>`` run keys, and
    the display name of a config snapshot. ``metrics`` limits the move to
    those fixed ids (default: all of :data:`RELABELLED_LEGACY_METRICS`).
    Numbers and config ids stay; idempotent."""
    mapping = (
        RELABELLED_LEGACY_METRICS
        if metrics is None
        else {fixed: RELABELLED_LEGACY_METRICS[fixed] for fixed in metrics}
    )
    return _relabel_record(value, mapping)


def _relabel_record(value: Any, mapping: dict) -> Any:
    if isinstance(value, list):
        return [_relabel_record(item, mapping) for item in value]
    if isinstance(value, str):
        return mapping.get(value, value)
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        new_key = key
        if isinstance(key, str):
            parts = key.split("|")
            parts[-1] = mapping.get(parts[-1], parts[-1])
            new_key = "|".join(parts)
        # "id" is a config id here, which may equal a metric name.
        result[new_key] = item if key == "id" else _relabel_record(item, mapping)
    legacy = mapping.get(value.get("metric"))
    if legacy:
        result["display_name"] = LEGACY_METRIC_NAMES[legacy]
    return result


def move_relabelled_selection(value: Any, config_ids: Any) -> Any:
    """``value`` (a saved selection such as a project ``evaluation_config``)
    with each config of a relabelled metric whose id is in ``config_ids``
    (configs with relabelled results) under the id ``<old id><suffix>``
    (:data:`RELABELLED_CONFIG_ID_SUFFIXES`), unless that id is taken. The
    metric and every other key stay; idempotent."""
    config_ids = set(config_ids or ())
    if not config_ids:
        return value
    if isinstance(value, list):
        taken = {item.get("id") for item in value if isinstance(item, dict)}
        result = []
        for item in value:
            moved = move_relabelled_selection(item, config_ids)
            if (
                isinstance(item, dict)
                and item.get("metric") in RELABELLED_CONFIG_ID_SUFFIXES
                and item.get("id") in config_ids
                and isinstance(item.get("id"), str)
                and item["id"] + RELABELLED_CONFIG_ID_SUFFIXES[item["metric"]] not in taken
            ):
                moved = {**moved, "id": item["id"] + RELABELLED_CONFIG_ID_SUFFIXES[item["metric"]]}
            result.append(moved)
        return result
    if isinstance(value, dict):
        return {key: move_relabelled_selection(item, config_ids) for key, item in value.items()}
    return value


def without_factcc_method(value: Any) -> Any:
    """``value`` (a saved selection) without the ``method`` parameter of its
    FactCC configs. Before core 2.120 it chose between an entailment-only
    SummaC variant (``"summac"``, the default) and FactCC; FactCC now always
    runs the paper's model, and SummaC-ZS is its own metric (``summac_zs``).
    Idempotent."""
    if isinstance(value, list):
        return [without_factcc_method(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: without_factcc_method(item) for key, item in value.items()}
    params = value.get("metric_parameters")
    if value.get("metric") == "factcc" and isinstance(params, dict) and "method" in params:
        result["metric_parameters"] = {k: v for k, v in params.items() if k != "method"}
    return result


#: Metrics never ranked on the cross-project leaderboards: MoverScore's IDF
#: is fitted per project field, and the historical labels are not what the
#: metric names claim.
CROSS_PROJECT_EXCLUDED_METRICS = frozenset({"moverscore"}) | HISTORICAL_METRICS


# ---------------------------------------------------------------------------
# Immediate-evaluation eligibility and the metric groups
# ---------------------------------------------------------------------------
#: The semantic metrics (the frontend's "Semantic Metrics" group, plus the
#: historical labels of that group).
SEMANTIC_METRICS = frozenset(
    {"bertscore", "moverscore", "semantic_similarity", "word_mover_legacy"}
) | frozenset(LOWERCASED_LEGACY_METRICS.values())

#: The factuality and coherence metrics (the frontend's "Factuality Metrics"
#: and "Coherence Metrics" groups, plus their historical labels).
FACTUALITY_METRICS = frozenset({"factcc", "summac_zs", "qags", "coherence"}) | frozenset(
    FACTUALITY_LEGACY_METRICS.values()
)


_LEGACY_MOVERSCORE = "word_mover_legacy"
_LEGACY_MOVERSCORE_NAME = "Word-level mover distance (legacy)"
_PAPER_MOVERSCORE = "moverscore"
_PAPER_MOVERSCORE_NAME = "MoverScore (Zhao et al., 2019)"
_MOVED_CONFIG_ID_SUFFIX = "-zhao2019"


def _mover_fields_key(config: dict) -> str:
    return json.dumps(
        [config.get("prediction_fields"), config.get("reference_fields")],
        sort_keys=True,
    )


def move_legacy_selection(value: Any) -> Any:
    """``value`` (a saved selection document such as a project
    ``evaluation_config``) with every selection of the legacy word-level
    MoverScore moved to the paper ``moverscore``, as migration 183 moved the
    stored ones. A moved config gets the id ``<old id>-zhao2019``; a legacy
    config whose prediction and reference fields a ``moverscore`` config of
    the same list already covers is dropped, and a metric-name list names
    ``moverscore`` once. Idempotent; a document without a legacy selection
    comes back equal."""
    if isinstance(value, list):
        had_legacy_name = _LEGACY_MOVERSCORE in value
        covered = {
            _mover_fields_key(item)
            for item in value
            if isinstance(item, dict) and item.get("metric") == _PAPER_MOVERSCORE
        }
        result = []
        for item in value:
            if isinstance(item, dict) and item.get("metric") == _LEGACY_MOVERSCORE:
                key = _mover_fields_key(item)
                if key in covered:
                    continue
                covered.add(key)
            moved = move_legacy_selection(item)
            if had_legacy_name and moved == _PAPER_MOVERSCORE and moved in result:
                continue
            result.append(moved)
        return result
    if isinstance(value, str):
        return _PAPER_MOVERSCORE if value == _LEGACY_MOVERSCORE else value
    if not isinstance(value, dict):
        return value
    result = {key: move_legacy_selection(item) for key, item in value.items()}
    if value.get("metric") == _LEGACY_MOVERSCORE and isinstance(value.get("id"), str):
        result["id"] = value["id"] + _MOVED_CONFIG_ID_SUFFIX
    if _LEGACY_MOVERSCORE in (value.get("metric"), value.get("name")) and (
        value.get("display_name") == _LEGACY_MOVERSCORE_NAME
    ):
        result["display_name"] = _PAPER_MOVERSCORE_NAME
    return result


def details_await_release(details: Any) -> bool:
    """Whether a metric's details hold a result its student may not see yet.

    Two shapes wait for a release: a review whose status is not released
    (``details.review.status`` other than ``"released"``: a re-graded row
    starts as a draft, core 2.84, and the overlay's teacher review writes the
    same key) and a feedback-only judge result (``details.feedback_only``,
    core 2.41) without a released review. A judge that releases on writing,
    or a teacher who released later, stores ``review.status = "released"``.
    A review without a status on any other result is no release state. The
    overlay owns the review workflow; this only reads the stored shape,
    because the attempt-score surfaces and the grading notices live in the
    platform.
    """
    if not isinstance(details, dict):
        return False
    review = details.get("review")
    status = review.get("status") if isinstance(review, dict) else None
    if status is not None:
        return status != "released"
    return details.get("feedback_only") is True


def blob_awaits_release(blob: Any) -> bool:
    """:func:`details_await_release` for a ``{value, method, details}``
    metric blob: such a blob is a draft for the teacher, not a score, so no
    attempt score or student-facing number may read it."""
    return isinstance(blob, dict) and details_await_release(blob.get("details"))


def metric_awaits_release(metrics: Any, key: Any) -> bool:
    """Whether the result of metric ``key`` in a row's metrics awaits its
    release: its blob (:func:`blob_awaits_release`) or, for a flat row, its
    ``<key>_details`` sibling."""
    if not isinstance(metrics, dict):
        return False
    if blob_awaits_release(metrics.get(key)):
        return True
    return isinstance(key, str) and details_await_release(metrics.get(f"{key}_details"))


#: ``review.status`` of a grading its student may see.
REVIEW_RELEASED = "released"
#: The review status a waiting result without a status string reports (a
#: feedback-only judge result without a review, a non-string status).
REVIEW_WAITING_DEFAULT = "draft"


def details_review_status(details: Any) -> Optional[str]:
    """The release state one metric's details record: ``None`` when they
    record none, ``"released"``, or the status of a result still waiting
    for its release (:func:`details_await_release`): the stored
    ``review.status`` when it is a string, else ``"draft"``."""
    if not isinstance(details, dict):
        return None
    review = details.get("review")
    status = review.get("status") if isinstance(review, dict) else None
    if status is not None:
        if isinstance(status, str):
            return status
        return REVIEW_WAITING_DEFAULT
    return REVIEW_WAITING_DEFAULT if details.get("feedback_only") is True else None


def row_review_status(metrics: Any) -> Optional[str]:
    """The release state of a ``task_evaluations`` row: ``None`` for a row
    that was never held (no metric of it records a review or waits), else
    the first (alphabetically) waiting status of its metrics
    (:func:`details_review_status`), else ``"released"``.

    Reads every metric blob's ``details`` and every flat
    ``<metric>_details`` sibling, as :func:`row_awaits_release` does. The
    SQL twin is ``task_evaluation_review_status(jsonb)``
    (``models.TASK_EVALUATION_REVIEW_STATUS_FUNCTION``), which the trigger
    of ``task_evaluation_metric_keys`` stores per row as ``review_status``.
    """
    if not isinstance(metrics, dict):
        return None
    statuses = []
    for key, blob in metrics.items():
        if isinstance(blob, dict):
            statuses.append(details_review_status(blob.get("details")))
            if isinstance(key, str) and key.endswith("_details"):
                statuses.append(details_review_status(blob))
    waiting = sorted(s for s in statuses if s is not None and s != REVIEW_RELEASED)
    if waiting:
        return waiting[0]
    return REVIEW_RELEASED if REVIEW_RELEASED in statuses else None


def review_status_awaits_release(status: Optional[str]) -> bool:
    """Whether a row with release state ``status``
    (:func:`row_review_status`) still waits for its release."""
    return status is not None and status != REVIEW_RELEASED


def row_awaits_release(metrics: Any) -> bool:
    """Whether a ``task_evaluations`` row holds a result still waiting for its
    release (:func:`details_await_release`), in a metric blob or in the flat
    ``<metric>_details`` sibling of a flat row (:func:`row_review_status`).

    Its submitter cannot see such a row yet, so no "grading received" notice
    may announce it; the release itself is the moment to tell them. The
    batch notice (``tasks._notify_batch_grading_received``) is stricter in
    SQL: it counts a row with a review only when the judge released it.
    """
    return review_status_awaits_release(row_review_status(metrics))


#: Automatic metrics that run in batch evaluation only, never in a grading on
#: submit: the semantic and factuality metrics. They compare meaning through
#: embedding or NLI models rather than grade an answer, and MoverScore weights
#: tokens by IDF over a run's pooled answers, which a single submission does
#: not have. Mirrored on the frontend as ``immediate_eligible: false``; the
#: shared contract ``contracts/batch_only_metrics/metrics.json`` pins both.
BATCH_ONLY_METRICS = SEMANTIC_METRICS | FACTUALITY_METRICS


def is_immediate_eligible(metric_name: Optional[str]) -> bool:
    """Whether a metric may run in immediate (post-submit) evaluation.

    Every automatic metric may (deterministic metrics and LLM judges), except
    :data:`BATCH_ONLY_METRICS`. Human-graded Korrektur metrics
    (``korrektur_*``, scored by a person, never computed by the worker) are
    left out too. The single source for the dispatcher, the on-submit worker
    and the frontend mirror; which configs one grading runs also depends on
    the submitter's feature flags
    (``immediate_eval_dispatch.immediate_configs``).
    """
    return (
        bool(metric_name)
        and not metric_name.startswith("korrektur_")
        and metric_name not in BATCH_ONLY_METRICS
    )


#: Metric families a student's grade comes from: the LLM judges and the human
#: Korrektur. Lexical, semantic, classification and code metrics still reach
#: the student (evaluation modal, results), but they are never the grade.
GRADE_BEARING_PREFIXES: Tuple[str, ...] = ("llm_judge_", "korrektur_")


def is_grade_bearing_metric(metric_name: Any) -> bool:
    """Whether a metric (key or config ``metric``) yields a student's grade:
    an LLM judge (``llm_judge_*``) or a Korrektur (``korrektur_*``)."""
    return isinstance(metric_name, str) and metric_name.startswith(GRADE_BEARING_PREFIXES)


def row_is_grade_bearing(metrics: Any, run_model_id: Any = None) -> bool:
    """Whether a ``task_evaluations`` row is a grade: a row of a human
    grading run (``model_id`` ``"human"``) or one carrying a grade-bearing
    metric (:func:`is_grade_bearing_metric`)."""
    if run_model_id == "human":
        return True
    if not isinstance(metrics, dict):
        return False
    return any(
        metric_key_counts_as_evaluation(key) and is_grade_bearing_metric(key) for key in metrics
    )


def config_has_grade_bearing_metric(evaluation_config: Any) -> bool:
    """Whether a project's ``evaluation_config`` has an enabled grade-bearing
    method. Without one, a student's score falls back to the project's other
    metrics."""
    if not isinstance(evaluation_config, dict):
        return False
    return any(
        isinstance(config, dict)
        and config.get("enabled", True)
        and is_grade_bearing_metric(config.get("metric"))
        for config in evaluation_config.get("evaluation_configs")
        or evaluation_config.get("multi_field_evaluations")
        or []
    )


# Metrics that grade the prediction alone (codes such as ``text_pattern``,
# and Coherence, the entity graph of the prediction).
# A config of one runs once per prediction field, under the reference part
# ``""`` of its ``{config_id}|{pred}|{ref}`` key, whatever reference fields
# it lists. The worker also honours a metric handler's ``reference_free``
# attribute, so an overlay's handler can declare it.
REFERENCE_FREE_METRICS = frozenset({"text_pattern", "coherence"})

#: Platform metrics that belong to a feature flag (core 2.75): with the flag
#: off for the caller or the run's owner they are neither offered nor run;
#: stored configs naming them stay as they are.
FLAGGED_METRICS = {"text_pattern": "variant_experiments"}


def without_flagged_metrics(configs: Any, is_on) -> list:
    """``configs`` without the entries whose metric belongs to a flag
    ``is_on(name)`` answers False for (:data:`FLAGGED_METRICS`)."""
    kept = []
    for config in configs or []:
        metric = config.get("metric") if isinstance(config, dict) else getattr(config, "metric", None)
        flag = FLAGGED_METRICS.get(metric) if isinstance(metric, str) else None
        if flag is None or is_on(flag):
            kept.append(config)
    return kept


def is_reference_free(metric_name: Optional[str]) -> bool:
    if not metric_name:
        return False
    if metric_name in REFERENCE_FREE_METRICS:
        return True
    try:
        from ml_evaluation import metric_registry
    except ImportError:
        return False
    return bool(getattr(metric_registry.get(metric_name), "reference_free", False))


# Judges that take their reference solution from the task itself rather
# than from the reference field a cell passes them: every reference field
# would send the judge the same input.
JUDGES_WITH_OWN_REFERENCE = frozenset({"llm_judge_falloesung", "llm_judge_rubric"})

_PROMPT_PLACEHOLDER = re.compile(r"\{\{?\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}?\}")


def _reference_field_name(ref: str) -> str:
    return ref[5:] if ref.startswith("task.") else ref


_FOLD_TABLE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def fold_field_key(name: str) -> str:
    """A data column name as compared across spellings: lower case, umlauts
    and eszett written out, so ``musterlösung`` and ``musterloesung`` are one
    column. Keep in step with ``foldFieldKey`` in the frontend's
    ``evaluation-types.ts``, which ticks the same column in the config wizard."""
    return name.lower().translate(_FOLD_TABLE)


def task_data_value(data: Any, reference: str) -> Any:
    """The value a reference field (``task.<column>`` or a bare column) reads
    from a task's data, or ``None``.

    An exact key wins; otherwise the first column that folds to the same name
    (:func:`fold_field_key`) is read, so a stored ``task.musterloesung`` finds
    a ``musterlösung`` column. The one lookup the wizard, the batch worker and
    the cost estimate share.
    """
    if not isinstance(data, dict) or not isinstance(reference, str) or not reference:
        return None
    key = _reference_field_name(reference)
    if key in data:
        return data[key]
    folded = fold_field_key(key)
    for column, value in data.items():
        if isinstance(column, str) and fold_field_key(column) == folded:
            return value
    return None


def judge_reads_references_itself(config: Any) -> bool:
    """Whether an LLM judge with several reference fields reads them itself.

    True for a judge that takes its reference from the task
    (:data:`JUDGES_WITH_OWN_REFERENCE`) and for one whose prompt template
    names a reference field as a placeholder (``{bewertungsbogen}``): the
    judge sees every reference in one call, so grading the answer once per
    reference field only repeats the same grading. Such a config grades
    once per prediction field (:func:`graded_reference_fields`).
    """
    metric = config.get("metric") or ""
    if not isinstance(metric, str) or not metric.startswith("llm_judge_"):
        return False
    refs = [r for r in config.get("reference_fields") or [] if isinstance(r, str) and r]
    if len(refs) < 2:
        return False
    if metric in JUDGES_WITH_OWN_REFERENCE:
        return True
    template = (config.get("metric_parameters") or {}).get("custom_prompt_template")
    if not isinstance(template, str):
        return False
    names = set(_PROMPT_PLACEHOLDER.findall(template))
    return any(_reference_field_name(ref) in names for ref in refs)


def graded_reference_fields(config: Any) -> list:
    """The reference parts of the field keys a config grades: ``[""]`` for a
    reference-free metric, the first reference field for a judge that reads
    its references itself (:func:`judge_reads_references_itself`; the cell
    falls back to the next one when the first is missing on a task), else
    every one of its ``reference_fields``."""
    if is_reference_free(config.get("metric")):
        return [""]
    refs = list(config.get("reference_fields") or [])
    if refs and judge_reads_references_itself(config):
        return refs[:1]
    return refs
