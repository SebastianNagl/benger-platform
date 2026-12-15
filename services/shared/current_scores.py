"""One current score per evaluation method and subject.

A subject (a submitted answer or a model generation) can carry several
``task_evaluations`` rows of the same evaluation method: the grading on
submit, a later batch run, a forced re-run, rows a multi-reference judge
wrote per reference field before the worker graded it once, or a failed
retry. Every reader that shows "the score" of a method used its own key to
collapse them: the results grid partitioned by ``(subject, field_name)``,
the cell modal deduplicated by ``field_name``, the comprehensive export did
not collapse at all, and the batch skip rule (``evaluation_planning``)
treated the bare ``field_name`` of an on-submit row and the composite
``{config_id}|{pred}|{ref}`` of a batch row as the same cell while the views
did not. This module is the one definition all of them use.

The cell of a row is ``(subject, evaluation config, prediction field,
reference field)``:

* subject: the generation, else the annotation, else the task.
* evaluation config: ``evaluation_config_id``, else the config part of a
  composite ``field_name`` (rows written before migration 057), else ``""``.
* prediction field: the prediction part of a composite ``field_name``, or
  the bare ``field_name`` of an on-submit row, without its ``human:`` /
  ``model:`` role prefix.
* reference field (:func:`cell_ref_field`): ``""`` for a config that grades
  once per prediction field (``metric_filters.graded_reference_fields`` has
  one entry or none, such as a judge that reads its reference fields itself),
  so the rows it wrote per reference field before the worker graded it once
  are one cell. A config that grades once per reference field keeps the
  reference part: those rows are different gradings, each with its own
  current score. A bare on-submit row of such a config belongs to the cell
  of the config's first reference field, the one the on-submit grader
  tries first. A row whose config is unknown (a deleted config) keeps the
  reference part of its composite ``field_name``, so rows that may be
  different gradings are never merged.

On-submit rows written before the label fix carry the config's first
prediction selector even when that selector names model outputs
(``__all_model__``) although the row graded the submitted answer. For an
annotation row with a model-side label the cell takes the config's first
answer-side selector instead (:func:`cell_pred_field`), so those rows meet
the batch rows of the same cell without rewriting stored data.

The current row of a cell is chosen among the rows its student may see:
rows that were released (``review.status = "released"``) or never held. A
row that waits for its release (a held grading or a re-grade draft, see
``grading_basis``; ``metric_filters.row_review_status``) is never current,
however new: it is the cell's waiting draft when it is newer than the
current row (:func:`pick_cells`), and views show it next to the current
grade, labelled as a draft. Among the visible rows the current one is the
newest row that carries a result (a score, or a successful feedback-only
judge result, :func:`row_has_result`); when none does (every attempt
failed) the newest row is current, so the failure stays visible. Older
rows are history.

A plain batch run never replaces a student's grade (core 2.101): a row of a
submitted answer whose ``grading_origin`` is ``batch`` and that no teacher
released (:func:`gap_fill_only`) ranks below every other row of its cell
that carries a result as well, however new. It is the current row only
where no on-submit, re-grade, legacy or human row of the cell has a result:
a gap the batch run filled (the student's first grade, which follows the
project's release mode like a grading on submit). An on-submit or re-grade
row that failed is no grade, so a batch result fills that gap too. A batch
row a teacher released ranks like any other row. Teacher views label a
batch row that is not current as a batch result (:func:`is_batch_result`).
Rows of model generations carry no origin and rank as before. A row of a feedback-only human method (peer review,
``human_graded_metrics``) never stands in for a score: it ranks below
every other row of its cell, also when it is newer, and is current only in
a cell that holds nothing else.

A row's release state and whether it carries a result are read from its
full metrics, or, for a row read from the ``task_evaluation_metric_keys``
mirror (whose ``metrics_lite`` lacks the ``details`` both live in), from
the mirror's ``review_status``, ``has_result`` and ``gap_fill_only``
columns, which the mirror's trigger computes from the full metrics with the
SQL twins of the same rules (``models.TASK_EVALUATION_REVIEW_STATUS_FUNCTION``,
``TASK_EVALUATION_HAS_RESULT_FUNCTION`` and
``TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION``). A reader of the mirror must
select those columns under those names (and ``grading_origin`` for
:func:`is_batch_result`); a reader of ``task_evaluations`` must select
``grading_origin`` with the full metrics. A row without either reads as a
row without an origin.

Pure functions over plain rows (ORM objects, SQLAlchemy rows or dicts); the
SQL twins at the end let a query rank rows by the same key.
"""

from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from eval_field_classification import BULK_SELECTORS, bare_field_name
from evaluation_planning import _row_has_score
from grading_basis import ORIGIN_BATCH
from human_graded_metrics import FEEDBACK_ONLY_HUMAN_METRICS
from metric_filters import (
    graded_reference_fields,
    review_status_awaits_release,
)
from metric_filters import row_review_status as metrics_review_status
from metric_values import coerce_metric_value

SUBJECT_GENERATION = "generation"
SUBJECT_ANNOTATION = "annotation"
SUBJECT_TASK = "task"

_MODEL_SIDE_SELECTORS = ("__all_model__",)
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

CellKey = Tuple[str, str, str, str, str]
_MISSING = object()

#: Mirror columns (``task_evaluation_metric_keys``) a lite row carries.
REVIEW_STATUS_ATTR = "review_status"
HAS_RESULT_ATTR = "has_result"
GAP_FILL_ONLY_ATTR = "gap_fill_only"
#: ``task_evaluations.grading_origin`` (``grading_basis.ORIGINS``).
GRADING_ORIGIN_ATTR = "grading_origin"


def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _is_composite(field_name: str) -> bool:
    # Same test as the SQL twin (``LIKE '%|%|%'``): two separators or more.
    return field_name.count("|") >= 2


def split_field_name(field_name: Optional[str]) -> Tuple[str, str]:
    """``(config part, prediction part)`` of a stored ``field_name``.

    A composite ``{config_id}|{pred}|{ref}`` yields its first two parts; a
    bare on-submit name yields ``("", field_name)``.
    """
    value = field_name or ""
    if _is_composite(value):
        parts = value.split("|")
        return parts[0], parts[1]
    return "", value


def _is_model_side(selector: str) -> bool:
    return selector in _MODEL_SIDE_SELECTORS or selector.startswith("model:")


def _canonical_pred(selector: str) -> str:
    if selector in BULK_SELECTORS:
        return selector
    return bare_field_name(selector) or selector


def cell_pred_field(
    field_name: Optional[str],
    *,
    is_annotation: bool,
    config: Optional[Mapping[str, Any]] = None,
) -> str:
    """The prediction field of a row's cell, without the role prefix.

    For an annotation row labelled with a model-side selector (the on-submit
    rows written before the label fix), ``config`` supplies the answer-side
    selector the row actually graded: the first of its prediction fields
    that does not name model outputs, the same order the on-submit grader
    tries them in.
    """
    _, pred = split_field_name(field_name)
    if is_annotation and _is_model_side(pred) and config:
        for selector in config.get("prediction_fields") or []:
            if isinstance(selector, str) and selector and not _is_model_side(selector):
                pred = selector
                break
    return _canonical_pred(pred)


def cell_config_id(evaluation_config_id: Optional[str], field_name: Optional[str]) -> str:
    """The evaluation config of a row's cell (``""`` when none is known)."""
    if evaluation_config_id:
        return evaluation_config_id
    config_part, _ = split_field_name(field_name)
    return config_part


def _bare_row_ref(config: Mapping[str, Any]) -> Optional[str]:
    """The reference field of a bare row of a known config: ``""`` for a
    config that grades once per prediction field, else its first reference
    field (whose composite rows keep their own reference part)."""
    refs = graded_reference_fields(config)
    return str(refs[0]) if len(refs) > 1 else ""


def cell_ref_field(field_name: Optional[str], config: Optional[Mapping[str, Any]]) -> str:
    """The reference field of a row's cell (see the module docstring)."""
    value = field_name or ""
    composite = _is_composite(value)
    if config is not None:
        bare_ref = _bare_row_ref(config)
        if bare_ref == "" or not composite:
            return bare_ref
    return value.split("|")[2] if composite else ""


def cell_subject(row: Any) -> Tuple[str, str]:
    generation_id = _get(row, "generation_id")
    if generation_id:
        return SUBJECT_GENERATION, str(generation_id)
    annotation_id = _get(row, "annotation_id")
    if annotation_id:
        return SUBJECT_ANNOTATION, str(annotation_id)
    return SUBJECT_TASK, str(_get(row, "task_id") or "")


def cell_key(row: Any, configs_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None) -> CellKey:
    """``(subject kind, subject id, config id, prediction field, reference
    field)`` of a row."""
    kind, subject_id = cell_subject(row)
    field_name = _get(row, "field_name")
    config_id = cell_config_id(_get(row, "evaluation_config_id"), field_name)
    config = (configs_by_id or {}).get(config_id) if config_id else None
    pred = cell_pred_field(
        field_name, is_annotation=kind == SUBJECT_ANNOTATION, config=config
    )
    return kind, subject_id, config_id, pred, cell_ref_field(field_name, config)


def row_has_score(metrics: Any) -> bool:
    """Whether a row's metrics carry a score: the batch skip rule's test,
    plus the older Korrektur blob whose number sits under ``score``."""
    if not isinstance(metrics, Mapping):
        return False
    if _row_has_score(dict(metrics)):
        return True
    return any(
        isinstance(value, Mapping) and coerce_metric_value(dict(value)) is not None
        for key, value in metrics.items()
        if key != "error" and not str(key).endswith("_response")
    )


def row_is_feedback_only(metrics: Any) -> bool:
    """Whether a row holds a feedback-only human method (peer review), which
    is feedback and never a score of its subject."""
    return isinstance(metrics, Mapping) and any(
        key in FEEDBACK_ONLY_HUMAN_METRICS for key in metrics
    )


def row_review_status(row: Any, metrics_attr: str = "metrics") -> Optional[str]:
    """The release state of a row: ``None`` (never held), ``"released"``,
    or the status of a draft waiting for its release
    (``metric_filters.row_review_status``). A row read from the mirror
    carries it as ``review_status``; otherwise it is read from the full
    metrics."""
    stored = _get(row, REVIEW_STATUS_ATTR, _MISSING)
    if stored is not _MISSING:
        return stored
    return metrics_review_status(_get(row, metrics_attr))


def row_awaits_release(row: Any, metrics_attr: str = "metrics") -> bool:
    """Whether a row is a draft waiting for its release, which is never the
    current row of its cell. A row of a feedback-only human method (peer
    review) is feedback, never a draft of a grade: it keeps its own rank
    (below every other row of its cell)."""
    if row_is_feedback_only(_get(row, metrics_attr)):
        return False
    return review_status_awaits_release(row_review_status(row, metrics_attr))


def row_has_result(row: Any, metrics_attr: str = "metrics") -> bool:
    """Whether a row carries a result: a score (:func:`row_has_score`) or
    a successful feedback-only judge result. A row read from the mirror
    carries it as ``has_result``; otherwise it is read from the full
    metrics."""
    stored = _get(row, HAS_RESULT_ATTR, _MISSING)
    if stored is not _MISSING:
        return bool(stored)
    return row_has_score(_get(row, metrics_attr))


def _details_released_by_teacher(details: Any) -> bool:
    if not isinstance(details, Mapping):
        return False
    review = details.get("review")
    return (
        isinstance(review, Mapping)
        and review.get("status") == "released"
        and review.get("released_by") == "teacher"
    )


def released_by_teacher(metrics: Any) -> bool:
    """Whether a row's metrics record a teacher's release: a metric's
    details (a blob's ``details``, or a flat ``<metric>_details`` sibling)
    hold ``review.status = "released"`` and ``review.released_by =
    "teacher"``."""
    if not isinstance(metrics, Mapping):
        return False
    for key, blob in metrics.items():
        if not isinstance(blob, Mapping):
            continue
        if _details_released_by_teacher(blob.get("details")):
            return True
        if isinstance(key, str) and key.endswith("_details") and _details_released_by_teacher(blob):
            return True
    return False


def gap_fill_only(origin: Any, metrics: Any) -> bool:
    """Whether a row may only fill a gap: a plain batch row
    (``grading_origin`` ``batch``) no teacher released. The SQL twin is
    ``task_evaluation_gap_fill_only(origin, metrics)``
    (``models.TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION``), stored per row in
    the mirror as ``gap_fill_only``."""
    return origin == ORIGIN_BATCH and not released_by_teacher(metrics)


def row_gap_fill_only(row: Any, metrics_attr: str = "metrics") -> bool:
    """:func:`gap_fill_only` of a row: the mirror's ``gap_fill_only`` when
    the row carries it, else read from its ``grading_origin`` and full
    metrics."""
    stored = _get(row, GAP_FILL_ONLY_ATTR, _MISSING)
    if stored is not _MISSING:
        return bool(stored)
    return gap_fill_only(_get(row, GRADING_ORIGIN_ATTR), _get(row, metrics_attr))


class _Reversed:
    """A sort key that orders its value backwards (oldest first among the
    gap-filling rows of :func:`_rank`)."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, _Reversed) and self.value == other.value

    def __lt__(self, other: "_Reversed") -> bool:
        return self.value > other.value

    def __gt__(self, other: "_Reversed") -> bool:
        return self.value < other.value


def _created_at(row: Any) -> datetime:
    created_at = _get(row, "created_at") or _EPOCH
    if isinstance(created_at, datetime) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at


def _rank(row: Any, metrics_attr: str) -> tuple:
    metrics = _get(row, metrics_attr)
    gap_fill = row_gap_fill_only(row, metrics_attr)
    created_at: Any = _created_at(row)
    row_key: Any = str(_get(row, "id") or _get(row, "task_evaluation_id") or "")
    if gap_fill:
        created_at, row_key = _Reversed(created_at), _Reversed(row_key)
    return (
        not row_is_feedback_only(metrics),
        row_has_result(row, metrics_attr),
        not gap_fill,
        created_at,
        row_key,
    )


_RANK_HAS_RESULT = 1


@dataclass
class CellPick:
    """The current row of a cell and its waiting draft.

    ``current``: the best row the student may see (None when every row of
    the cell waits for its release). ``draft``: the best row waiting for its
    release that is not overtaken (None when there is none); a draft no
    newer than a current row with a result was overtaken and is history,
    while a newer failed row overtakes nothing.
    """

    current: Any = None
    draft: Any = None


def pick_cells(
    rows: Iterable[Any],
    configs_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None,
    *,
    metrics_attr: str = "metrics",
) -> Dict[CellKey, CellPick]:
    """The current row and the waiting draft of every cell among ``rows``.

    Ranking per cell, among the visible rows for the current one and among
    the drafts for the draft: rows of a scored method before feedback-only
    human rows, then rows with a result, then rows that are not
    :func:`gap_fill_only` (a plain batch row never replaces another grade),
    then the newest ``created_at``, then the larger id (so equal timestamps
    stay deterministic). Among :func:`gap_fill_only` rows the oldest
    ``created_at``, then the smaller id, comes first instead: the first
    batch row that filled a gap stays the grade until a re-grade or a
    teacher's release. A :func:`gap_fill_only` row that waits for its
    release (a held batch row of a review project that filled no gap, a
    batch row whose write-time release was taken back) is neither: it is
    never the waiting draft (:func:`is_batch_result`). A held ``gap_fill``
    row is not :func:`gap_fill_only` and is the waiting draft.
    """
    best: Dict[CellKey, List[Optional[Tuple[tuple, Any, datetime]]]] = {}
    for row in rows:
        key = cell_key(row, configs_by_id)
        held = best.setdefault(key, [None, None])
        if row_awaits_release(row, metrics_attr):
            if row_gap_fill_only(row, metrics_attr):
                continue
            slot = 1
        else:
            slot = 0
        rank = _rank(row, metrics_attr)
        if held[slot] is None or rank > held[slot][0]:
            held[slot] = (rank, row, _created_at(row))
    out: Dict[CellKey, CellPick] = {}
    for key, (current, draft) in best.items():
        if draft is not None and current is not None:
            if current[0][_RANK_HAS_RESULT] and draft[2] <= current[2]:
                draft = None
        out[key] = CellPick(
            current=current[1] if current is not None else None,
            draft=draft[1] if draft is not None else None,
        )
    return out


def pick_current(
    rows: Iterable[Any],
    configs_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None,
    *,
    metrics_attr: str = "metrics",
) -> Dict[CellKey, Any]:
    """The current row of every cell among ``rows`` that has one
    (:func:`pick_cells`): a cell whose rows all wait for their release has
    none."""
    return {
        key: pick.current
        for key, pick in pick_cells(rows, configs_by_id, metrics_attr=metrics_attr).items()
        if pick.current is not None
    }


def is_batch_result(row: Any, current_ids: Any, draft_ids: Any = ()) -> bool:
    """Whether a teacher view labels ``row`` a batch result: a plain batch
    row (``grading_origin`` ``batch``) that is neither the current row nor
    the waiting draft of its cell (``current_ids`` / ``draft_ids``: the ids
    :func:`pick_cells` chose)."""
    if _get(row, GRADING_ORIGIN_ATTR) != ORIGIN_BATCH:
        return False
    rid = row_id(row)
    return rid not in current_ids and rid not in draft_ids


def row_id(row: Any) -> Optional[str]:
    value = _get(row, "id")
    if value is None:
        value = _get(row, "task_evaluation_id")
    return str(value) if value is not None else None


def current_row_ids(
    rows: Iterable[Any],
    configs_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None,
    *,
    metrics_attr: str = "metrics",
) -> set:
    """Ids of the current rows among ``rows`` (see :func:`pick_current`)."""
    return {
        row_id(row)
        for row in pick_current(rows, configs_by_id, metrics_attr=metrics_attr).values()
    }


def configs_by_id(evaluation_config: Any) -> Dict[str, Dict[str, Any]]:
    """``{config id: config}`` of a project's stored ``evaluation_config``."""
    if not isinstance(evaluation_config, Mapping):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for config in evaluation_config.get("evaluation_configs") or []:
        if isinstance(config, Mapping) and config.get("id"):
            out[str(config["id"])] = dict(config)
    return out


def extract_grade_points(metrics: Any) -> Optional[float]:
    """The grade points a row's metrics carry, if any.

    Judges store them as a ``<metric>_grade_points`` key beside the score or
    under ``<metric>.details.grade_points``.
    """
    if not isinstance(metrics, Mapping):
        return None
    for key, value in metrics.items():
        if isinstance(key, str) and key.endswith("_grade_points"):
            points = coerce_metric_value(value)
            if points is not None:
                return points
    for value in metrics.values():
        if isinstance(value, Mapping):
            details = value.get("details")
            if isinstance(details, Mapping):
                points = details.get("grade_points")
                if isinstance(points, (int, float)) and not isinstance(points, bool):
                    return float(points)
    return None


# --------------------------------------------------------------------------- #
# SQL twins: rank rows by the same cell key inside a query.
# --------------------------------------------------------------------------- #
# The jsonpath of the batch skip set (evaluation_planning._SCORED_METRICS_SQL):
# a non-error metric that is a number or a {"value": <number>} dict.
_SCORED_JSONPATH = (
    '$.keyvalue() ? (@.key != "error" && '
    '(@.value.type() == "number" || @.value.value.type() == "number"))'
)


def sql_cell_config(config_col, field_col):
    """SQL twin of :func:`cell_config_id`."""
    from sqlalchemy import case, func, literal

    return func.coalesce(
        config_col,
        case(
            (field_col.like("%|%|%"), func.split_part(field_col, "|", 1)),
            else_=literal(""),
        ),
    )


def sql_cell_pred(field_col):
    """SQL twin of :func:`cell_pred_field` for generation rows (whose label
    always names what they graded): the prediction part without its role
    prefix. The bulk selectors keep their name, as in Python."""
    from sqlalchemy import case, func

    pred = case(
        (field_col.like("%|%|%"), func.split_part(field_col, "|", 2)),
        else_=field_col,
    )
    return func.regexp_replace(pred, "^(human|model):", "")


def sql_cell_ref(config_col, field_col, configs_by_id: Mapping[str, Mapping[str, Any]]):
    """SQL twin of :func:`cell_ref_field`; ``configs_by_id`` are the
    project's configs (:func:`configs_by_id`)."""
    from sqlalchemy import and_, case, func, literal, not_

    composite = field_col.like("%|%|%")
    config = sql_cell_config(config_col, field_col)
    whens = []
    for config_id, config_value in (configs_by_id or {}).items():
        bare_ref = _bare_row_ref(config_value)
        if bare_ref == "":
            whens.append((config == config_id, literal("")))
        else:
            whens.append((and_(config == config_id, not_(composite)), literal(bare_ref)))
    whens.append((composite, func.split_part(field_col, "|", 3)))
    return case(*whens, else_=literal(""))


def sql_has_score(metrics_col):
    """Whether a row's (lite) metrics carry a bare or ``{"value": n}``
    score, in SQL (the batch skip set's test)."""
    from sqlalchemy import func, literal_column

    return func.jsonb_path_exists(
        metrics_col,
        literal_column(f"'{_SCORED_JSONPATH}'::jsonpath"),
        literal_column("'{}'::jsonb"),
        True,
    )


def sql_is_feedback_only(metrics_col):
    """SQL twin of :func:`row_is_feedback_only` over a JSONB metrics column."""
    from sqlalchemy import literal_column

    keys = ", ".join(f"'{key}'" for key in sorted(FEEDBACK_ONLY_HUMAN_METRICS))
    return metrics_col.op("?|")(literal_column(f"ARRAY[{keys}]::text[]"))


def sql_review_status(metrics_col):
    """SQL twin of ``metric_filters.row_review_status`` over a full JSONB
    metrics column (``task_evaluation_review_status``, the function whose
    result the mirror stores as ``review_status``)."""
    from sqlalchemy import String, func

    return func.task_evaluation_review_status(metrics_col, type_=String)


def sql_has_result(metrics_col):
    """SQL twin of :func:`row_has_score` over a full JSONB metrics column
    (``task_evaluation_has_result``, the function whose result the mirror
    stores as ``has_result``)."""
    from sqlalchemy import Boolean, func

    return func.task_evaluation_has_result(metrics_col, type_=Boolean)


def sql_gap_fill_only(metrics_col, origin_col):
    """SQL twin of :func:`gap_fill_only` over a full JSONB metrics column and
    the ``grading_origin`` column (``task_evaluation_gap_fill_only``, the
    function whose result the mirror stores as ``gap_fill_only``)."""
    from sqlalchemy import Boolean, func

    return func.task_evaluation_gap_fill_only(origin_col, metrics_col, type_=Boolean)


def sql_awaits_release(review_col, metrics_col):
    """SQL twin of the draft test of :func:`pick_cells`: the row waits for
    its release and is not a feedback-only human row."""
    from sqlalchemy import Boolean, and_, func, not_

    return func.coalesce(
        and_(
            review_col.isnot(None),
            review_col != "released",
            not_(sql_is_feedback_only(metrics_col)),
        ),
        False,
        type_=Boolean,
    )


def sql_current_rank_order(
    metrics_col, created_col, id_col, *, review_col, has_result_col, gap_fill_col
) -> List[Any]:
    """``ORDER BY`` of a ``row_number()`` window whose first row per cell is
    the current one (see :func:`pick_cells`), when it does not await its
    release (:func:`sql_awaits_release`; a cell whose first row does has no
    current row). ``review_col``, ``has_result_col`` and ``gap_fill_col``
    are the mirror's ``review_status``, ``has_result`` and ``gap_fill_only``
    columns, or :func:`sql_review_status`, :func:`sql_has_result` and
    :func:`sql_gap_fill_only` of a full metrics column; ``metrics_col`` may
    be the lite metrics. Among gap-filling rows the oldest comes first, as
    in :func:`pick_cells`."""
    from sqlalchemy import Boolean, case, func

    gap_fill = func.coalesce(gap_fill_col, False, type_=Boolean)
    return [
        sql_awaits_release(review_col, metrics_col).asc(),
        sql_is_feedback_only(metrics_col).asc(),
        has_result_col.desc(),
        gap_fill.asc(),
        case((gap_fill, created_col)).asc(),
        created_col.desc(),
        case((gap_fill, id_col)).asc(),
        id_col.desc(),
    ]


def sql_cell_partition(
    subject_col, config_col, field_col, configs_by_id: Mapping[str, Mapping[str, Any]]
) -> Sequence[Any]:
    """``PARTITION BY`` of that window for one subject column, given the
    project's configs (:func:`configs_by_id`)."""
    return [
        subject_col,
        sql_cell_config(config_col, field_col),
        sql_cell_pred(field_col),
        sql_cell_ref(config_col, field_col, configs_by_id),
    ]


def sql_current_generation_ids(*filters):
    """The current generation of every (task, model, prompt structure): the
    newest completed one. A subquery with one column, ``gen_id``; the
    subjects whose generation rows the results grid shows.

    A model answers a task once per prompt structure (ZJS Fälle: the
    Falllösung prompt and the LEXam prompt), and each method grades the
    answers of its structure. The newest answer of a (task, model) pair
    across structures hid every other structure's answer and its scores
    (the Falllösung judge scores of most models under the newer LEXam runs),
    and a regenerated answer of one structure would hide the others'. Within
    a structure the newest answer still wins, so a regenerated answer leaves
    its cell empty until it is graded. Generations without a structure
    (``structure_key`` NULL) share one partition. ``filters`` narrow the
    generations (a project's tasks, one task and model).
    """
    from sqlalchemy import func, select

    from models import Generation, ResponseGeneration

    ranked = (
        select(
            Generation.id.label("gen_id"),
            func.row_number()
            .over(
                partition_by=[
                    Generation.task_id,
                    Generation.model_id,
                    ResponseGeneration.structure_key,
                ],
                order_by=[Generation.created_at.desc(), Generation.id.desc()],
            )
            .label("rn"),
        )
        .join(ResponseGeneration, Generation.generation_id == ResponseGeneration.id)
        .where(Generation.status == "completed", *filters)
        .subquery()
    )
    return select(ranked.c.gen_id).where(ranked.c.rn == 1).subquery()


def sql_latest_annotation_ids(*filters):
    """Every submitter's newest non-cancelled annotation per task. A
    subquery with one column, ``ann_id``; the subjects whose annotation
    rows the results grid shows. ``filters`` narrow the annotations (a
    project's tasks)."""
    from sqlalchemy import func, select

    from project_models import Annotation

    ranked = (
        select(
            Annotation.id.label("ann_id"),
            func.row_number()
            .over(
                partition_by=[Annotation.task_id, Annotation.completed_by],
                order_by=Annotation.created_at.desc(),
            )
            .label("rn"),
        )
        .where(
            Annotation.completed_by.isnot(None),
            Annotation.was_cancelled == False,  # noqa: E712
            *filters,
        )
        .subquery()
    )
    return select(ranked.c.ann_id).where(ranked.c.rn == 1).subquery()
