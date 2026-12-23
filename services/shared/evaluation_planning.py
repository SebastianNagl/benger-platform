"""What an evaluation run grades, shared by the worker and the cost estimate.

The worker's ``run_evaluation`` dispatches one cell per subject (a model
generation or a submitted answer) and each cell calls the judges for the
field pairs it has not graded yet. The cost estimate used to count those
calls with its own copy of the rules and drifted from the worker more than
once. Both now ask :func:`plan_evaluation` which cells a run grades and
:func:`judge_call_counts` how many judge calls those cells make, so the
estimate prices exactly what the run dispatches.

Pure query code over the shared models with a sync ``Session``; no Celery,
no LLM calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from metric_filters import graded_reference_fields


def _row_has_score(metrics: dict | None) -> bool:
    """A TaskEvaluation row counts as 'already evaluated' if any non-error
    metric carries a numeric value — either as a bare float (legacy shape)
    or under the unified ``{value, method, details, error}`` dict produced
    by SampleEvaluator after the academic-rigor overhaul.

    Without the dict-aware branch, every recently persisted row reads as
    "missing" and ``evaluate_missing_only=True`` silently re-runs every
    successful evaluation — burning API quota and shifting scores via LLM
    nondeterminism. Mirrors ``_coerce_metric_value`` from
    ``services/api/routers/evaluations/results.py``.
    """
    if not metrics:
        return False
    for k, v in metrics.items():
        if k == "error":
            continue
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            return True
        if isinstance(v, dict):
            inner = v.get("value")
            if isinstance(inner, (int, float)) and not isinstance(inner, bool):
                return True
            # A score-less judge result (inline judges, core 2.41): written
            # feedback counts as evaluated, so a "missing only" re-run does
            # not pay for it again.
            details = v.get("details")
            if (
                isinstance(details, dict)
                and details.get("feedback_only") is True
                and not v.get("error")
            ):
                return True
    return False


def _row_is_terminal_error(metrics: dict | None) -> bool:
    """A row that's been tried and failed in a non-recoverable way must NOT
    be re-tried on the next ``evaluate_missing_only=True`` run. The worker
    writes such rows with the unified ``{value: None, ..., error: "<msg>"}``
    blob shape, OR with a non-None top-level ``error_message`` on the row.

    Without this gate, every retry would re-attempt the same hopeless target,
    accumulate another stub row each time, and (if it's an LLM judge call)
    burn API budget on a call we already know fails. Pairs with
    ``_row_has_score`` — both must be considered when populating the
    "already evaluated" set in missing-only logic.
    """
    if not metrics:
        return False
    for k, v in metrics.items():
        if k == "error":
            continue
        if isinstance(v, dict) and v.get("error") and not _error_is_retryable(v):
            return True
    return False


# Provider-side failures that a later run can get past: rate limits and an
# exhausted credit balance (429), timeouts, a missing or revoked key (401/403,
# or no key configured at all).
# The same buckets as ``ai_services.base_service.classify_error_type``, which
# this module can't import without loading every provider SDK, plus the rows
# a cell writes when it could not grade a pair at all (no reference field, no
# judge run, a config error): they explain a failure, so once the cause is
# fixed a later run must grade the pair.
UNGRADEABLE_ERROR_TYPE = "ungradeable"
_RETRYABLE_ERROR_TYPES = frozenset({"rate_limit", "timeout", "auth", UNGRADEABLE_ERROR_TYPE})
_RETRYABLE_ERROR_MARKERS = (
    "error code: 429", "rate limit", "rate_limit", "insufficient_quota", "quota",
    "timed out", "timeout", "error code: 401", "error code: 403", "unauthorized",
    "invalid api key", "incorrect api key",
    # The judge had no key at all (``judge_evaluator``: "No AI service
    # available for LLM judge (<provider>)"): fixed by adding a key or choosing
    # another judge, so a later run must grade the cell instead of skipping it.
    "no ai service available",
)


def _error_is_retryable(blob: dict) -> bool:
    """Whether a failed metric blob failed for a reason the provider side can
    fix (credit topped up, rate limit passed, key replaced). Those rows must
    not count as graded: a run on a key without credit used to mark every
    cell as a terminal error, and missing-only skipped them for good.

    Two blob shapes carry the reason: the unified one (``error`` holds the
    message, ``details.call_metadata`` the call) and the judge's own answer
    stored under ``<metric>_response`` (``error: true``, the message in
    ``error_message``, the call in ``_call_metadata``). Reading only the
    first made a timed-out single-criterion judge a terminal error, so
    neither a retry nor a missing-only run graded it again."""
    details = blob.get("details")
    metas = [
        details.get("call_metadata") if isinstance(details, dict) else None,
        blob.get("_call_metadata"),
    ]
    if any(
        isinstance(meta, dict) and meta.get("error_type") in _RETRYABLE_ERROR_TYPES
        for meta in metas
    ):
        return True
    error = blob.get("error")
    msg = str(
        error if isinstance(error, str) and error else blob.get("error_message") or ""
    ).lower()
    return any(marker in msg for marker in _RETRYABLE_ERROR_MARKERS)


def _normalize_field_key(field_name: str | None, *, is_annotation: bool) -> str | None:
    """Normalize a stored ``TaskEvaluation.field_name`` to the canonical
    pipe format ``{config_id}|{pred_field}|{ref_field}`` so missing-only
    matching tolerates legacy colon-separated rows and rows missing the
    ``human:`` annotation prefix.

    The worker has changed the separator from ``:`` to ``|`` and the
    annotation prefix convention at least once; without this normalization,
    rows persisted before the change get classified as "missing" and
    re-evaluated on every missing-only run — wasting API quota and
    polluting score history with duplicates under the new format.

    Bare legacy names (e.g. ``'loesung'``) without a separator are returned
    unchanged: recovering ``config_id`` requires project context that this
    helper doesn't have. The matching backfill ``migrate_field_names.py``
    should be run once per project to bring those rows up to canonical.
    """
    if not field_name:
        return field_name
    if "|" in field_name:
        parts = field_name.split("|")
    elif ":" in field_name:
        parts = field_name.split(":")
    else:
        return field_name  # bare legacy — caller should have backfilled
    if len(parts) != 3:
        return field_name
    cfg, pred, ref = parts
    if is_annotation and not pred.startswith("human:") and not pred.startswith("model:"):
        pred = f"human:{pred}"
    return f"{cfg}|{pred}|{ref}"


def _pred_field_matches(row_field_name: str | None, config_pred_field: str) -> bool:
    """Does a stored *bare* ``TaskEvaluation.field_name`` correspond to a
    config's ``prediction_fields`` entry, for missing-only key reconstruction?

    Immediate eval persists the BARE prediction field as ``field_name`` (e.g.
    ``"human:loesung"`` or ``"loesung"`` — see the immediate-eval block in
    ``run_single_sample_evaluation``), whereas the missing-only matcher keys on
    the 3-part ``{config_id}|{pred}|{ref}`` form. 3-part rows are already handled
    by :func:`_normalize_field_key`; this helper only bridges the bare form so a
    row whose ``evaluation_config_id`` is known can be mapped back to the exact
    expected key. The ``human:``/``model:`` role prefix is tolerated on either
    side so a bare ``"loesung"`` row matches a ``"human:loesung"`` config field.
    """
    if not row_field_name:
        return False
    # 3-part rows are the _normalize_field_key path, not this one.
    if "|" in row_field_name:
        return False

    from eval_field_classification import same_field

    return same_field(row_field_name, config_pred_field)


def _reconstruct_expected_keys(row, configs_by_id: dict) -> set:
    """Expected-key strings an existing ``TaskEvaluation`` row satisfies, derived
    from its discrete ``evaluation_config_id`` (Issue #111 / migration 057).

    Immediate eval stores a bare ``field_name`` that the 3-part missing-only
    matcher misses, but it also stores ``evaluation_config_id``; from that we
    rebuild the exact ``{config_id}|{pred}|{ref}`` strings that
    ``all_expected_field_keys`` is built from, so an immediate-graded unit counts
    as "done" without changing what immediate writes. Returns an empty set when
    the row carries no config id, or a config id not among the current run's
    configs (a re-saved config gets a new id — those rows aren't recognized).

    Wildcard prediction fields (``__all_human__``/``__all_model__``) are skipped:
    the expected set holds the literal wildcard string while rows hold the
    expanded field, so wildcard configs are a pre-existing missing-only
    limitation this must not silently change.
    """
    keys: set = set()
    cfg = configs_by_id.get(getattr(row, "evaluation_config_id", None))
    if not cfg:
        return keys
    for pf in cfg.get("prediction_fields", []):
        if pf in ("__all_human__", "__all_model__"):
            continue
        if _pred_field_matches(row.field_name, pf):
            for rf in graded_reference_fields(cfg):
                keys.add(f"{cfg.get('id', 'unknown')}|{pf}|{rf}")
    return keys


# Statuses of the runs whose rows count as "already graded" for missing-only.
_COUNTED_RUN_STATUSES = ("completed", "running", "pending", "cancelled", "paused")


def resolve_judges(params: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The judges a config runs, as ``[{judge_model_id, runs}, ...]``.

    ``metric_parameters.judges`` when set, else the legacy single-judge keys,
    else the platform default judge. ``or``, not a .get default: writers also
    store the keys with a null or empty value.
    """
    params = params or {}
    judges = params.get("judges")
    if isinstance(judges, list) and judges:
        return judges
    from model_defaults import DEFAULT_JUDGE_MODEL_ID

    legacy = params.get("judge_model") or DEFAULT_JUDGE_MODEL_ID
    runs = int(params.get("runs_per_judge", 1) or 1)
    return [{"judge_model_id": legacy, "runs": runs}]


def judge_runs(config: Dict[str, Any]) -> List[Tuple[str, int]]:
    """``(judge_model_id, runs)`` per judge of an ``llm_judge_*`` config, with
    the same defaults the worker applies when it sets up the judge runs."""
    from model_defaults import DEFAULT_JUDGE_MODEL_ID

    out: List[Tuple[str, int]] = []
    for entry in resolve_judges(config.get("metric_parameters")):
        judge = (entry or {}).get("judge_model_id") or DEFAULT_JUDGE_MODEL_ID
        out.append((judge, max(1, int((entry or {}).get("runs", 1) or 1))))
    return out


@dataclass
class EvaluationPlan:
    """The cells one evaluation run grades, plus the pool counts its
    diagnostics need. A cell is ``(task_id, subject_id, already_done_keys)``.

    ``cell_config_ids`` is set by an ``outdated_only`` plan: per subject id,
    the ids of the configs the cell re-grades (the others are not run there
    at all); ``None`` means every config runs in every cell."""

    task_ids: List[str]
    config_sides: List[dict]
    classifier_unavailable: bool
    gen_cells: List[tuple] = field(default_factory=list)
    ann_cells: List[tuple] = field(default_factory=list)
    gen_pool_scoped: int = 0
    ann_pool_scoped: int = 0
    ann_pre_filter: int = 0
    generation_filters_active: bool = False
    all_expected_field_keys: Set[str] = field(default_factory=set)
    cell_config_ids: Optional[Dict[str, List[str]]] = None

    def configs_for_cell(self, subject_id: str, configs: Sequence[dict]) -> List[dict]:
        """The configs a subject's cell runs (see ``cell_config_ids``)."""
        if self.cell_config_ids is None:
            return list(configs)
        wanted = set(self.cell_config_ids.get(subject_id, ()))
        return [c for c in configs if c.get("id", "unknown") in wanted]


def _classify_config_sides(enabled_configs: Sequence[dict]) -> Tuple[List[dict], bool]:
    """Which side (submitted answers, model generations) each config grades."""
    try:
        from eval_field_classification import classify_pred_fields

        sides = []
        for c in enabled_configs:
            metric = c.get("metric", "") or ""
            pred = c.get("prediction_fields", []) or []
            if metric.startswith("korrektur_"):
                human_pfs, llm_pfs = [], []
            else:
                human_pfs, llm_pfs = classify_pred_fields(metric, pred)
            sides.append({
                "config_id": c.get("id") or metric or "unknown",
                "metric": metric,
                "display_name": c.get("display_name"),
                "human_fields": list(human_pfs),
                "llm_fields": list(llm_pfs),
            })
        return sides, False
    except Exception:
        # The worker cannot tell which side to grade; reported as a blocking
        # reason instead of silently grading nothing.
        return [
            {
                "config_id": c.get("id") or c.get("metric") or "unknown",
                "metric": c.get("metric", "") or "",
                "display_name": c.get("display_name"),
                "human_fields": [],
                "llm_fields": [],
            }
            for c in enabled_configs
        ], True


# Rows whose metrics blob carries a numeric score, decided in SQL so the
# blob (mostly judge prose under ``details``) never leaves the database for
# them: on ZJS Fälle the skip set read 88k blobs, 336 MB of JSON, and ran the
# cost estimate past the API's 15 s statement timeout. The path matches a
# subset of what ``_row_has_score`` accepts (a non-``error`` metric that is a
# number or a ``{"value": <number>}`` dict; jsonpath types booleans
# separately), so every other row still gets the full Python check.
_SCORED_METRICS_SQL = (
    "jsonb_path_exists(task_evaluations.metrics, "
    "'$.keyvalue() ? (@.key != \"error\" && "
    "(@.value.type() == \"number\" || @.value.value.type() == \"number\"))', "
    "'{}', true)"
)


# SQL twin of ``_row_is_terminal_error`` over ``task_evaluations.metrics``:
# a metric blob carries an error that ``_error_is_retryable`` does not accept
# (its message in ``error``, or with ``error: true`` in ``error_message``;
# its type in ``details.call_metadata`` or ``_call_metadata``).
_RETRYABLE_TYPES_SQL = " || ".join(f'@ == "{t}"' for t in sorted(_RETRYABLE_ERROR_TYPES))
_RETRYABLE_MARKERS_SQL = "|".join(_RETRYABLE_ERROR_MARKERS)
_TERMINAL_ERROR_SQL = (
    "jsonb_path_exists(task_evaluations.metrics, "
    "'$.keyvalue() ? (@.key != \"error\" "
    "&& exists(@.value.error ? ((@.type() == \"string\" && @ != \"\") "
    "|| @.type() == \"object\" || @.type() == \"array\" || @ == true)) "
    "&& !exists(@.value.error ? (@.type() == \"string\" && @ like_regex \""
    + _RETRYABLE_MARKERS_SQL
    + "\" flag \"i\")) "
    "&& !(exists(@.value.error ? (@.type() != \"string\" || @ == \"\")) "
    "&& exists(@.value.error_message ? (@ like_regex \""
    + _RETRYABLE_MARKERS_SQL
    + "\" flag \"i\"))) "
    "&& !exists(@.value.details.call_metadata.error_type ? ("
    + _RETRYABLE_TYPES_SQL
    + ")) "
    "&& !exists(@.value._call_metadata.error_type ? ("
    + _RETRYABLE_TYPES_SQL
    + ")))', '{}', true)"
)


# Bound ids per query when fetching the blobs of unscored rows.
_METRICS_FETCH_CHUNK = 1000


def _graded_keys(db, subject_col, subject_ids, configs_by_id, *, is_annotation) -> Dict[str, set]:
    """Field keys already graded per subject (missing-only skip set). Rows
    with a score or a terminal error count, so hopeless retries are skipped.

    ``subject_ids`` is a subquery of the run's subjects, so a run scoped to
    one model reads that model's rows only, without an id list that grows
    with the project. Scored rows are recognised in SQL; only the others
    (unscored or failed, usually a few) have their metrics blob read for the
    full check."""
    from sqlalchemy import literal_column

    from models import EvaluationRun, TaskEvaluation

    rows = (
        db.query(
            TaskEvaluation.id,
            subject_col,
            TaskEvaluation.field_name,
            literal_column(_SCORED_METRICS_SQL).label("scored"),
            TaskEvaluation.evaluation_config_id,
        )
        .join(EvaluationRun, TaskEvaluation.evaluation_id == EvaluationRun.id)
        .filter(
            subject_col.in_(subject_ids),
            EvaluationRun.status.in_(_COUNTED_RUN_STATUSES),
        )
        .all()
    )
    unscored = [r.id for r in rows if not r.scored]
    metrics_by_id: Dict[str, Any] = {}
    for i in range(0, len(unscored), _METRICS_FETCH_CHUNK):
        chunk = unscored[i:i + _METRICS_FETCH_CHUNK]
        metrics_by_id.update(
            db.query(TaskEvaluation.id, TaskEvaluation.metrics)
            .filter(TaskEvaluation.id.in_(chunk))
            .all()
        )
    done_by_subject: Dict[str, set] = {}
    for r in rows:
        metrics = None if r.scored else metrics_by_id.get(r.id)
        if r.scored or _row_has_score(metrics) or _row_is_terminal_error(metrics):
            done = done_by_subject.setdefault(r[1], set())
            done.add(_normalize_field_key(r.field_name, is_annotation=is_annotation))
            # Bare-field_name rows (immediate eval) via their discrete
            # evaluation_config_id. Normalized like every other key of the
            # set: a config that names its answer field without the
            # ``human:`` prefix (``["loesung"]``) rebuilds ``cfg|loesung|ref``,
            # which never equals the planner's expected ``cfg|human:loesung|ref``
            # and never reaches the cell's own normalized skip check as the
            # same string. The plan then dispatched a cell whose every field
            # key the cell skipped as done: a run that graded nothing.
            done |= {
                _normalize_field_key(key, is_annotation=is_annotation)
                for key in _reconstruct_expected_keys(r, configs_by_id)
            }
    return done_by_subject


def plan_evaluation(
    db,
    project_id: str,
    enabled_configs: Sequence[dict],
    *,
    task_ids: Optional[List[str]] = None,
    model_ids: Optional[List[str]] = None,
    annotator_user_ids: Optional[List[str]] = None,
    structure_keys: Optional[List[str]] = None,
    label_config_version: Optional[str] = None,
    missing_only: bool = True,
    outdated_only: bool = False,
) -> EvaluationPlan:
    """Enumerate the cells a run over ``enabled_configs`` grades.

    Scope filters narrow the subjects: ``task_ids``; ``model_ids``,
    ``structure_keys`` and ``label_config_version`` the generations;
    ``annotator_user_ids`` the answers. An explicitly empty ``model_ids`` or
    ``annotator_user_ids`` (not None) deselects that side ("model generations
    only"), which also covers plain fields that grade both sides. Under
    ``missing_only`` a subject whose expected field keys are all graded is
    left out; the rest carry their graded keys so the cell skips them.

    ``outdated_only`` (a re-grade, which ignores ``missing_only``) plans
    exactly the cells whose current row rests on an older grading basis
    (``grading_basis``, measured against ``enabled_configs``): a subject
    without one is left out, and a kept subject's cell runs only the configs
    with an outdated row there and skips every other field key of theirs. A
    config whose prediction field is a wildcard also grades a field of that
    subject it never graded, since the plan cannot expand the wildcard.
    """
    from models import Generation, ResponseGeneration
    from project_models import Annotation, Task

    tq = db.query(Task.id).filter(Task.project_id == project_id)
    if task_ids:
        tq = tq.filter(Task.id.in_(task_ids))
    run_task_ids = [r[0] for r in tq.all()]
    # The subject queries take the tasks as a subquery: a bound id per task
    # outgrows the driver's parameter limit on a large project (asyncpg:
    # 32,767, and the cost estimate runs on the async connection).
    run_task_scope = tq.scalar_subquery()

    config_sides, classifier_unavailable = _classify_config_sides(enabled_configs)
    plan = EvaluationPlan(
        task_ids=run_task_ids,
        config_sides=config_sides,
        classifier_unavailable=classifier_unavailable,
        generation_filters_active=bool(label_config_version or model_ids or structure_keys),
        all_expected_field_keys={
            f"{c.get('id', 'unknown')}|{pf}|{rf}"
            for c in enabled_configs
            for pf in c.get("prediction_fields", [])
            for rf in graded_reference_fields(c)
        },
    )
    if not run_task_ids:
        return plan

    skip_generations = model_ids is not None and len(model_ids) == 0
    skip_annotations = annotator_user_ids is not None and len(annotator_user_ids) == 0
    if skip_generations or skip_annotations:
        for side in config_sides:
            had_fields = bool(side["human_fields"] or side["llm_fields"])
            if skip_annotations:
                side["human_fields"] = []
            if skip_generations:
                side["llm_fields"] = []
            if had_fields and not (side["human_fields"] or side["llm_fields"]):
                side["side_not_selected"] = True

    has_human_config = any(s["human_fields"] for s in config_sides)
    has_llm_config = any(s["llm_fields"] for s in config_sides)
    configs_by_id = {c.get("id", "unknown"): c for c in enabled_configs}
    # What a subject must carry to count as fully graded, per side. Checking
    # a subject against the keys of BOTH sides (the run's whole expected set)
    # never matched for a config that grades answers and generations
    # (``["__all_model__", "human:loesung"]``): an answer never carries the
    # model-side key, so every answer was dispatched again on every
    # missing-only run (the cell then skipped its graded keys, but the run
    # counted and queued all of them).
    expected_gen: set = set()
    expected_ann: set = set()
    for c in enabled_configs:
        if (c.get("metric", "") or "").startswith("korrektur_"):
            continue
        gk, ak = _side_field_keys(c)
        expected_gen.update(_normalize_field_key(k, is_annotation=False) for k in gk)
        expected_ann.update(_normalize_field_key(k, is_annotation=True) for k in ak)

    def _keep(done: set, expected: set) -> bool:
        return not (missing_only and expected and expected.issubset(done))

    outdated = (
        _outdated_by_subject(db, project_id, enabled_configs, run_task_scope)
        if outdated_only
        else None
    )
    if outdated is not None:
        plan.cell_config_ids = {}

    if has_llm_config:
        from models import TaskEvaluation

        uses_all_model = any(
            "__all_model__" in c.get("prediction_fields", []) for c in enabled_configs
        )
        gq = db.query(Generation.id, Generation.task_id).filter(
            Generation.task_id.in_(run_task_scope)
        )
        if not uses_all_model:
            gq = gq.filter(Generation.parse_status == "success")
        if label_config_version:
            gq = gq.filter(Generation.label_config_version == label_config_version)
        if model_ids:
            gq = gq.filter(Generation.model_id.in_(model_ids))
        if structure_keys:
            # SQL IN never matches NULL, so legacy generations without a
            # structure_key are left out of a structure-scoped run.
            gq = gq.join(
                ResponseGeneration, Generation.generation_id == ResponseGeneration.id
            ).filter(ResponseGeneration.structure_key.in_(structure_keys))
        gens = gq.order_by(Generation.task_id, Generation.id).all()
        plan.gen_pool_scoped = len(gens)
        if outdated is not None:
            for gen_id, task_id in gens:
                cell = _outdated_cell(outdated.get(("generation", str(gen_id))), enabled_configs,
                                      gen_id, is_annotation=False)
                if cell is not None:
                    plan.cell_config_ids[gen_id], done = cell
                    plan.gen_cells.append((task_id, gen_id, done))
        else:
            done_by_gen = (
                _graded_keys(db, TaskEvaluation.generation_id,
                             gq.with_entities(Generation.id).scalar_subquery(), configs_by_id,
                             is_annotation=False)
                if missing_only else {}
            )
            for gen_id, task_id in gens:
                done = done_by_gen.get(gen_id, set())
                if _keep(done, expected_gen):
                    plan.gen_cells.append((task_id, gen_id, sorted(done) if done else []))

    if has_human_config:
        from models import TaskEvaluation

        aq = db.query(Annotation.id, Annotation.task_id).filter(
            Annotation.task_id.in_(run_task_scope),
            Annotation.was_cancelled == False,  # noqa: E712
        )
        plan.ann_pre_filter = aq.count()
        if annotator_user_ids:
            aq = aq.filter(Annotation.completed_by.in_(annotator_user_ids))
        anns = aq.order_by(Annotation.task_id, Annotation.id).all()
        plan.ann_pool_scoped = len(anns)
        if outdated is not None:
            for ann_id, task_id in anns:
                cell = _outdated_cell(outdated.get(("annotation", str(ann_id))), enabled_configs,
                                      ann_id, is_annotation=True)
                if cell is not None:
                    plan.cell_config_ids[ann_id], done = cell
                    plan.ann_cells.append((task_id, ann_id, done))
        else:
            done_by_ann = (
                _graded_keys(db, TaskEvaluation.annotation_id,
                             aq.with_entities(Annotation.id).scalar_subquery(), configs_by_id,
                             is_annotation=True)
                if missing_only else {}
            )
            for ann_id, task_id in anns:
                done = done_by_ann.get(ann_id, set())
                if _keep(done, expected_ann):
                    plan.ann_cells.append((task_id, ann_id, sorted(done) if done else []))

    return plan


def _outdated_by_subject(db, project_id, enabled_configs, task_scope) -> Dict[tuple, Dict[str, list]]:
    """``{(subject kind, subject id): {config id: [BasisRow, ...]}}`` of the
    current rows of the run's model-graded configs (``grading_basis``); a
    subject with no outdated row is left out."""
    from grading_basis import grading_basis_by_config

    configs = [
        c for c in enabled_configs if not (c.get("metric", "") or "").startswith("korrektur_")
    ]
    by_subject: Dict[tuple, Dict[str, list]] = {}
    for basis in grading_basis_by_config(db, project_id, configs, task_scope=task_scope):
        for row in basis.rows:
            by_subject.setdefault(row.subject, {}).setdefault(basis.config_id, []).append(row)
    return {
        subject: rows_by_config
        for subject, rows_by_config in by_subject.items()
        if any(row.outdated for rows in rows_by_config.values() for row in rows)
    }


def _outdated_cell(rows_by_config, enabled_configs, subject_id, *, is_annotation):
    """``(config ids, already done keys)`` of a re-grade cell, None when the
    subject has no outdated row. The done keys are every field key of the
    re-graded configs except those of an outdated cell, plus the keys of
    their current rows (so a wildcard config skips the fields it already
    graded on the current basis)."""
    if not rows_by_config:
        return None
    from current_scores import cell_key

    configs_by_id = {c.get("id", "unknown"): c for c in enabled_configs}
    subject_col = "annotation_id" if is_annotation else "generation_id"
    config_ids: List[str] = []
    done: set = set()
    for config_id, rows in rows_by_config.items():
        config = configs_by_id.get(config_id)
        outdated_cells = {row.cell for row in rows if row.outdated}
        if config is None or not outdated_cells:
            continue
        config_ids.append(config_id)
        gen_keys, ann_keys = _side_field_keys(config)
        for key in ann_keys if is_annotation else gen_keys:
            pseudo = {subject_col: subject_id, "field_name": key, "evaluation_config_id": config_id}
            if cell_key(pseudo, configs_by_id) not in outdated_cells:
                done.add(_normalize_field_key(key, is_annotation=is_annotation))
        done.update(row.field_key for row in rows if not row.outdated and row.field_key)
    if not config_ids:
        return None
    return sorted(config_ids), sorted(done)


def _side_field_keys(config: dict) -> Tuple[List[str], List[str]]:
    """The ``{config_id}|{pred}|{ref}`` keys one config grades on a generation
    and on an answer, mirroring the cell evaluators
    (``evaluation/cell_evaluator.py``): a generation cell grades every
    non-human prediction field, an answer cell the config's human fields
    (``human:``-prefixed)."""
    from eval_field_classification import classify_pred_fields

    cid = config.get("id", "unknown")
    refs = graded_reference_fields(config)
    preds = config.get("prediction_fields", []) or []
    gen_keys = [
        f"{cid}|{pf}|{rf}"
        for pf in preds
        if not (pf.startswith("human:") or pf == "__all_human__")
        for rf in refs
    ]
    human, _llm = classify_pred_fields(config.get("metric"), preds)
    prefixed = [
        pf if pf.startswith("human:") or pf == "__all_human__" else f"human:{pf}"
        for pf in human
    ]
    ann_keys = [f"{cid}|{pf}|{rf}" for pf in prefixed for rf in refs]
    return gen_keys, ann_keys


def judge_call_counts(plan: EvaluationPlan, enabled_configs: Sequence[dict]) -> Dict[str, int]:
    """LLM judge calls per judge model that the plan's cells make.

    Mirrors the cell evaluators (``evaluation/cell_evaluator.py``): a
    generation cell grades every non-human prediction field of every config,
    an answer cell the config's human fields; each (config, prediction,
    reference) pair the cell has not graded yet costs one call per judge run.
    Fields missing from a given answer or generation at run time are skipped
    there and can make the run slightly cheaper than this count.
    """
    counts: Dict[str, int] = {}
    judged = [
        c for c in enabled_configs if (c.get("metric") or "").startswith("llm_judge_")
    ]
    if not judged:
        return counts

    def _add(config, keys, done_normalized, is_annotation):
        judges = judge_runs(config)
        for key in keys:
            if _normalize_field_key(key, is_annotation=is_annotation) in done_normalized:
                continue
            for judge, runs in judges:
                counts[judge] = counts.get(judge, 0) + runs

    gen_keys = {}
    ann_keys = {}
    for c in judged:
        cid = c.get("id", "unknown")
        gen_keys[cid], ann_keys[cid] = _side_field_keys(c)

    for _task_id, gen_id, done in plan.gen_cells:
        done_n = {_normalize_field_key(k, is_annotation=False) for k in done}
        for c in plan.configs_for_cell(gen_id, judged):
            _add(c, gen_keys[c.get("id", "unknown")], done_n, False)
    for _task_id, ann_id, done in plan.ann_cells:
        done_n = {_normalize_field_key(k, is_annotation=True) for k in done}
        for c in plan.configs_for_cell(ann_id, judged):
            _add(c, ann_keys[c.get("id", "unknown")], done_n, True)
    return counts
