"""Bring stored Notenpunkte onto the project's CURRENT Notenschlüssel.

The exam-level Notenschlüssel (``project.evaluation_config.grade_scale``) is
editable after the fact, but a grade is computed once at grading time and
persisted into ``TaskEvaluation.metrics``. Changing the key
therefore leaves every older grading on the old curve — the same submission
can end up with two different Notenpunkte depending on when it was graded.

This module is the scan + rewrite that closes that gap. It is deliberately
generic platform code: it walks rows of platform tables, recomputes a derived
number with the shared helpers in ``rubric_structure`` and writes it back.
Metric names appear only as STRING KEYS (a precedence list for picking the
row's headline grade); no proprietary grading logic lives here.

Scope rule — recompute only what is ALREADY a grade
---------------------------------------------------
A metric blob is in scope when its ``details`` carries a numeric
``grade_points``. Legacy ``llm_judge_custom`` rows store totals but never a
grade; minting one for them would invent an assessment that nobody made.
The French barème lanes (``llm_judge_feedback``, ``korrektur_feedback``)
are out of scope by the same rule: their note /20 lives in
``details.grade`` and is computed from the barème, not from the 0-18
Notenschlüssel, so they never carry ``grade_points`` and a key change can
never rewrite them.
The free human grade (``korrektur_frei``) does carry ``grade_points`` but
no points behind it: the grade is entered directly and passes at the fixed
4 Notenpunkte, so with nothing to recompute a key change leaves it alone.

Points and total per blob (the two grading lanes name them differently)::

    points = details.total_score ?? details.raw_score
    total  = rubric.total_points (when a rubric is referenced) ??
             details.total_max ?? 100.0

and the grade is ``rubric_structure.grade_for_rubric(rubric, points, total,
project.evaluation_config)`` — the exact call every writer makes
(``workers/evaluation/{cell,judge}_evaluator.py``, the extended Korrektur
grader), so a recomputed row is bit-identical to a freshly graded one.

Penalties (``rubric_penalties``): a grading with penalties stores its net
points as ``total_score``, so the grade is recomputed from them. A grading
in which a grader applied a cardinal error (``details.knockout`` true) is
different: its cardinal error deducts as many points as the key needs to
grade it one below the pass grade, so a new key means a new amount. Such a
grading is graded again from its step points and the lines the grader applied
(``rubric_penalties.regrade_with_penalties``, the same computation a fresh
grading makes), which also rewrites ``total_score``, ``penalty_points``,
``knockout_points``, the lines' computed amounts and ``value`` (and the
row's ``raw_score`` where it is the same score). Without that, a key change
would quietly turn a failed exam into a pass. ``gross_score``, the applied
lines and their own points are what the grader decided and are never
rewritten.

A pinned replay blob (``details.grade_scale_replayed: true``) graded with a
recorded key table on purpose; drift and recompute skip that blob, still
plan the other blobs of its row, and report how many rows held one
(``replays_skipped``). A row whose headline grade is a replayed blob keeps
its ``TaskEvaluation.passed``.

What is written back, per row:

* ``details.grade_points``
* ``details.passed`` — refreshed where the writer put it, added only when
  the grade itself moved
* ``details.grade_scale_source`` — only when the key already exists (the
  writers set it; a stale one would misreport which key won)
* ``details.grade_scale_used`` / ``details.grade_scale_sha256`` (the key
  table the grade was computed with, which a pinned replay grades with),
  only when the grading recorded them, and written with a row that changes
  for its grade (a row whose grade stays keeps a table that grades it the
  same)
* the sibling metrics ``<metric>_grade_points`` / ``<metric>_passed``, only
  when they already exist (bulk + immediate judge rows carry them)
* ``TaskEvaluation.passed`` from the row's headline grade, unless that
  grade is a replayed blob

and, per run whose rows carry a grade, the run summary
(``EvaluationRun.metrics``): its ``<metric>_grade_points`` /
``<metric>_passed`` means are re-aggregated from the rows with the rule the
evaluation worker uses when a run finishes
(``shared/run_metrics_aggregate``). Without that the run page's
"Zusammenfassung" kept the old Notenpunkte and pass rate next to rewritten
per-sample rows. The check compares the summary with the rows, not with what
this call rewrote, so a summary an earlier recompute left behind heals on
the next one too. Only those grade-derived keys move; every other mean of the
summary, and a run still being graded, is left as it is.

What is NEVER touched: ``details.judge_response``, ``raw_output``, ``scores``,
``call_metadata`` and everything else that records what a model or a human
actually produced. That is evidence, not a derived value.
"""

from __future__ import annotations

import copy
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from grade_scale_history import latest_grade_scale_change, mark_recomputed
from models import EvaluationRun, TaskEvaluation, User
from project_models import Project, TaskRubric
from rubric_penalties import regrade_with_penalties
from rubric_structure import (
    applied_grade_scale,
    grade_for_rubric,
    grade_scale_is_default,
    grade_scale_sha256,
)
from run_metrics_aggregate import aggregate_runs_metrics_from_db

logger = logging.getLogger(__name__)

# Falllösung grading runs on a 0–100 raw scale, where a blob carries no
# ``total_max`` at all; 100 is then the total, not a guess.
DEFAULT_TOTAL_POINTS = 100.0

# SQL prefilter: only rows that already carry a grade somewhere in their
# metrics blob can be in scope, and on a benchmark project those are a tiny
# minority. The jsonpath match runs in Postgres so the drift read never
# streams a project's whole (large, raw_output-carrying) metrics column.
_HAS_GRADE_POINTS = text("task_evaluations.metrics @? '$.*.details.grade_points'")

# Which blob's grade is the ROW's grade when a row somehow carries several.
# String keys only — a hook list, not grading logic. Mirrors the headline
# order of ``shared/report_snapshot._PRIMARY_PREFERENCE``; anything not
# listed sorts after it, alphabetically, so the pick is deterministic.
_ROW_GRADE_PRECEDENCE: Tuple[str, ...] = (
    "llm_judge_falloesung",
    "korrektur_falloesung",
    "llm_judge_rubric",
    "llm_judge_custom",
    "korrektur_custom",
)


# The run-summary keys a grade rewrite can move: the means of the sibling
# metrics ``<metric>_grade_points`` / ``<metric>_passed`` (the latter is the
# run's pass rate for that method).
_GRADE_DERIVED_SUFFIXES: Tuple[str, ...] = ("_grade_points", "_passed")

# A run whose summary the worker has not written yet (or will write again):
# its aggregate is the worker's to set when the run finishes.
_IN_FLIGHT_RUN_STATUSES = ("pending", "running", "paused")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass
class _RowPlan:
    """The rewritten metrics blob of one row that is off the current key."""

    row_id: str
    metrics: Dict[str, Any]
    passed: bool


@dataclass
class _RunPlan:
    """The refreshed summary of one run whose summary disagrees with its rows."""

    run: EvaluationRun
    metrics: Dict[str, Any]


@dataclass
class _Scan:
    graded: int = 0
    replays: int = 0
    scanned_rows: int = 0
    plans: List[_RowPlan] = field(default_factory=list)
    sources: Set[str] = field(default_factory=set)
    # Runs holding at least one graded row: the runs whose summary carries
    # grade-derived means.
    run_ids: Set[str] = field(default_factory=set)


def _blob_points_and_total(details: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """``(points, fallback_total)`` of an in-scope blob, or ``None``.

    ``total_score`` is the rubric lane (``llm_judge_rubric``,
    ``korrektur_custom``), ``raw_score`` the Falllösung lane
    (``llm_judge_falloesung``, ``korrektur_falloesung``, a 0–100 scale that
    stores no total).
    """
    points = details.get("total_score")
    if not _is_number(points):
        points = details.get("raw_score")
    if not _is_number(points):
        return None
    total = details.get("total_max")
    if not _is_number(total) or float(total) <= 0:
        total = DEFAULT_TOTAL_POINTS
    return float(points), float(total)


# The fields of a grading with a cardinal error that follow from the key
# (``rubric_penalties.regrade_with_penalties``) besides the grade itself.
_PENALTY_DERIVED_FIELDS: Tuple[str, ...] = (
    "total_score",
    "penalty_points",
    "knockout_points",
    "penalties",
)


def _rewrite_penalty_fields(
    metrics: Dict[str, Any],
    blob: Dict[str, Any],
    details: Dict[str, Any],
    grading: Dict[str, Any],
    total: float,
) -> bool:
    """Bring the key-dependent fields of a grading with a cardinal error onto
    the fresh ``grading``: its net points, the deduction totals, the lines
    (the cardinal error's computed amount) and the score the net points
    give, ``value`` and the row's ``raw_score`` where they are that score.
    Returns whether anything moved."""
    old_total = details.get("total_score")
    moved = False
    for name in _PENALTY_DERIVED_FIELDS:
        if name in grading and details.get(name) != grading[name]:
            details[name] = grading[name]
            moved = True
    if not moved or not _is_number(old_total) or total <= 0:
        return moved
    old_value, new_value = float(old_total) / total, float(grading["total_score"]) / total
    if _is_number(blob.get("value")) and math.isclose(float(blob["value"]), old_value):
        blob["value"] = new_value
        raw = metrics.get("raw_score")
        if _is_number(raw) and math.isclose(float(raw), old_value):
            metrics["raw_score"] = new_value
    return moved


def _row_grade_key(keys: List[str]) -> str:
    """The in-scope metric key whose grade is the row's grade."""

    def sort_key(key: str) -> Tuple[int, str]:
        try:
            return (_ROW_GRADE_PRECEDENCE.index(key), key)
        except ValueError:
            return (len(_ROW_GRADE_PRECEDENCE), key)

    return sorted(keys, key=sort_key)[0]


def _plan_row(
    metrics: Any,
    row_passed: Any,
    project_config: Any,
    rubrics: Dict[str, TaskRubric],
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[bool], Set[str]]:
    """``(in_scope, new_metrics, new_row_passed, scale_sources)`` for one row.

    ``new_metrics`` / ``new_row_passed`` are ``None`` when nothing changed —
    a row whose stored grade already matches the current key is NOT stale.
    """
    sources: Set[str] = set()
    if not isinstance(metrics, dict):
        return False, None, None, sources

    updated = copy.deepcopy(metrics)
    changed = False
    in_scope = False
    graded_keys: List[str] = []
    replayed_keys: List[str] = []
    passed_by_key: Dict[str, bool] = {}

    for key, blob in updated.items():
        if not isinstance(blob, dict):
            continue
        details = blob.get("details")
        if not isinstance(details, dict):
            continue
        stored_grade = details.get("grade_points")
        if not _is_number(stored_grade):
            continue
        if details.get("grade_scale_replayed") is True:
            replayed_keys.append(key)
            continue
        # From here on the blob IS a grade: it counts toward `graded` even
        # when it cannot be recomputed.
        in_scope = True
        measured = _blob_points_and_total(details)
        if measured is None:
            continue
        points, fallback_total = measured
        rubric = rubrics.get(details.get("rubric_id"))
        if details.get("knockout") is True:
            grading = regrade_with_penalties(rubric, details, fallback_total, project_config)
            grade, passed, source = (
                grading["grade_points"],
                grading["passed"],
                grading["grade_scale_source"],
            )
            if _rewrite_penalty_fields(updated, blob, details, grading, fallback_total):
                changed = True
        else:
            grade, passed, source = grade_for_rubric(
                rubric, points, fallback_total, project_config
            )
        sources.add(source)
        graded_keys.append(key)
        passed_by_key[key] = passed

        grade_changed = int(stored_grade) != int(grade)
        if grade_changed:
            details["grade_points"] = int(grade)
            changed = True
        # The blob's own pass flag follows the grade. Refreshed where the
        # writer put it; only ADDED when the grade itself moved, so a row
        # that merely predates the flag is not reported as "off the key".
        if "passed" in details:
            if details["passed"] != passed:
                details["passed"] = passed
                changed = True
        elif grade_changed:
            details["passed"] = passed
        # Derived provenance — refreshed, never invented.
        if "grade_scale_source" in details and details["grade_scale_source"] != source:
            details["grade_scale_source"] = source
            changed = True
        if "grade_scale_used" in details:
            applied = applied_grade_scale(rubric, fallback_total, project_config)
            details["grade_scale_used"] = applied
            details["grade_scale_sha256"] = grade_scale_sha256(applied)

        # Sibling metrics of the bulk / immediate judge rows. Only rewritten
        # where the writer put them; a row without them never grows them.
        sibling_grade = f"{key}_grade_points"
        if sibling_grade in updated and updated[sibling_grade] != float(grade):
            updated[sibling_grade] = float(grade)
            changed = True
        sibling_passed = f"{key}_passed"
        if sibling_passed in updated:
            flag = 1.0 if passed else 0.0
            if updated[sibling_passed] != flag:
                updated[sibling_passed] = flag
                changed = True

    if not in_scope:
        return False, None, None, sources

    new_row_passed = None
    headline = _row_grade_key(graded_keys + replayed_keys) if graded_keys else None
    if headline in passed_by_key:
        new_row_passed = passed_by_key[headline]
        if bool(row_passed) != new_row_passed:
            changed = True

    if not changed:
        return True, None, None, sources
    return True, updated, (new_row_passed if new_row_passed is not None else bool(row_passed)), sources


def _load_rubrics(db: Session, rubric_ids: Set[str]) -> Dict[str, TaskRubric]:
    """Every referenced Bewertungsbogen in ONE query (never per row)."""
    ids = [rid for rid in rubric_ids if isinstance(rid, str) and rid]
    if not ids:
        return {}
    rows = db.execute(select(TaskRubric).where(TaskRubric.id.in_(ids))).scalars().all()
    return {row.id: row for row in rows}


def _is_replay(metrics: Any) -> bool:
    """Whether a row holds a pinned replay blob that graded with a recorded
    key table (``details.grade_scale_replayed``): that blob is off today's
    key on purpose, so :func:`_plan_row` leaves it alone and plans only the
    row's other blobs."""
    if not isinstance(metrics, dict):
        return False
    return any(
        isinstance(blob, dict)
        and isinstance(blob.get("details"), dict)
        and blob["details"].get("grade_scale_replayed") is True
        for blob in metrics.values()
    )


def _scan(db: Session, project: Project) -> _Scan:
    """Walk the project's graded rows and plan the rewrite of the stale ones."""
    rows = db.execute(
        select(
            TaskEvaluation.id,
            TaskEvaluation.metrics,
            TaskEvaluation.passed,
            TaskEvaluation.evaluation_id,
        )
        .join(EvaluationRun, EvaluationRun.id == TaskEvaluation.evaluation_id)
        .where(EvaluationRun.project_id == project.id)
        .where(_HAS_GRADE_POINTS)
    ).all()

    rubric_ids: Set[str] = set()
    for _row_id, metrics, _passed, _run_id in rows:
        if not isinstance(metrics, dict):
            continue
        for blob in metrics.values():
            if isinstance(blob, dict) and isinstance(blob.get("details"), dict):
                rubric_id = blob["details"].get("rubric_id")
                if isinstance(rubric_id, str):
                    rubric_ids.add(rubric_id)
    rubrics = _load_rubrics(db, rubric_ids)

    project_config = project.evaluation_config
    scan = _Scan(scanned_rows=len(rows))
    for row_id, metrics, passed, run_id in rows:
        if _is_replay(metrics):
            scan.replays += 1
        in_scope, new_metrics, new_passed, sources = _plan_row(
            metrics, passed, project_config, rubrics
        )
        scan.sources |= sources
        if not in_scope:
            continue
        scan.graded += 1
        scan.run_ids.add(run_id)
        if new_metrics is not None:
            scan.plans.append(_RowPlan(row_id=row_id, metrics=new_metrics, passed=bool(new_passed)))
    return scan


def _same_mean(stored: Any, fresh: float) -> bool:
    """Equal up to float summation order: the rows' order is not fixed, so
    the same mean can differ in its last bit."""
    if not _is_number(stored):
        return False
    return math.isclose(float(stored), fresh, rel_tol=1e-9, abs_tol=1e-12)


def _plan_runs(db: Session, run_ids: Set[str]) -> List[_RunPlan]:
    """The finished runs whose summary disagrees with their rows on a
    grade-derived mean, with the refreshed summary.

    Reads the rows in the caller's session, so rows the caller has just
    rewritten count. A run whose summary carries no grade-derived mean (none
    written yet, or a human grading run that keeps none) is left alone and
    its rows are never read: the worker owns which means a run has. Two
    queries whatever the number of runs.
    """
    if not run_ids:
        return []
    runs = (
        db.execute(
            select(EvaluationRun)
            .where(EvaluationRun.id.in_(list(run_ids)))
            .where(EvaluationRun.status.notin_(_IN_FLIGHT_RUN_STATUSES))
        )
        .scalars()
        .all()
    )
    runs = [
        run
        for run in runs
        if isinstance(run.metrics, dict)
        and any(key.endswith(_GRADE_DERIVED_SUFFIXES) for key in run.metrics)
    ]
    fresh_by_run = aggregate_runs_metrics_from_db(
        db, [(run.id, run.eval_metadata) for run in runs]
    )
    plans: List[_RunPlan] = []
    for run in runs:
        refreshed = dict(run.metrics)
        changed = False
        for key, mean in fresh_by_run.get(run.id, {}).items():
            if not key.endswith(_GRADE_DERIVED_SUFFIXES):
                continue
            if not _same_mean(refreshed.get(key), mean):
                refreshed[key] = mean
                changed = True
        if changed:
            plans.append(_RunPlan(run=run, metrics=refreshed))
    return plans


def _scale_source(project: Project, scan: _Scan) -> str:
    """Which step of ``resolve_grade_scale`` governs this project's grades."""
    config = project.evaluation_config
    scale = config.get("grade_scale") if isinstance(config, dict) else None
    if isinstance(scale, dict) and not grade_scale_is_default(scale):
        return "project"
    if "rubric" in scan.sources:
        return "rubric"
    if isinstance(scale, dict):
        return "project"
    return "default"


def _display_name(db: Session, user_id: Optional[str], viewer=None, project_id=None) -> Optional[str]:
    """Who a ``changed_by`` id belongs to, for the card's audit line.

    Same rule as every other user-facing name on this surface
    (``routers/evaluations/metadata/models_methods.py``): the pseudonym when
    the user asked for it, else the real name, else the username. Falls back
    to the raw id when the row is gone (a deleted account still has to be
    attributable) and to ``None`` when nobody was recorded. An admin whose
    real-name switch covers the person (``real_name_access``) sees the
    real name.
    """
    if not user_id:
        return None
    row = db.execute(
        select(User.username, User.name, User.pseudonym, User.use_pseudonym).where(
            User.id == user_id
        )
    ).first()
    if row is None:
        return str(user_id)
    username, name, pseudonym, use_pseudonym = row
    display = pseudonym if (use_pseudonym and pseudonym) else (name or username)
    if viewer is not None and display != (name or username):
        from services.member_privacy import real_name_access_sync

        if real_name_access_sync(db, viewer, [user_id], project_id=project_id).reveals(user_id):
            display = name or username
    return display or str(user_id)


def _last_change(db: Session, project: Project, viewer=None) -> Optional[Dict[str, Any]]:
    """The newest ``grade_scale_history`` entry, resolved for the card.

    ``{changed_at, changed_by, changed_by_name, from_preset, to_preset,
    recomputed}`` or ``None`` when the exam's key was never changed. The
    thresholds themselves are deliberately NOT projected — the card shows one
    quiet line ("Zuletzt geändert am … von …"), not a diff.
    """
    entry = latest_grade_scale_change(project.evaluation_config)
    if not entry:
        return None

    def _preset(scale: Any) -> Optional[str]:
        preset = scale.get("preset") if isinstance(scale, dict) else None
        return preset if isinstance(preset, str) else None

    changed_by = entry.get("changed_by")
    changed_by = str(changed_by) if changed_by else None
    recomputed = entry.get("recomputed")
    return {
        "changed_at": entry.get("changed_at"),
        "changed_by": changed_by,
        "changed_by_name": _display_name(db, changed_by, viewer, project.id),
        "from_preset": _preset(entry.get("from")),
        "to_preset": _preset(entry.get("to")),
        "recomputed": recomputed if isinstance(recomputed, int) else None,
    }


def grade_scale_drift(db: Session, project: Project, viewer=None) -> Dict[str, Any]:
    """How many stored gradings are off the project's current Notenschlüssel.

    ``{"stale": int, "graded": int, "stale_runs": int, "replays_skipped":
    int, "scale_source": "project"|"rubric"|"default", "last_change":
    {…}|null}`` — ``replays_skipped`` counts the rows whose pinned replay
    blobs were left out (they reproduce a recorded key on purpose),
    ``graded``
    counts rows that carry a grade at all, ``stale`` the subset whose stored
    grade (or pass flag) differs from what the current key produces,
    ``stale_runs`` the finished runs whose summary disagrees with their rows
    on a Notenpunkte or pass-rate mean (a recompute fixes both),
    ``last_change`` the newest entry of the key's audit trail. Read-only.
    """
    scan = _scan(db, project)
    return {
        "stale": len(scan.plans),
        "graded": scan.graded,
        "stale_runs": len(_plan_runs(db, scan.run_ids)),
        "replays_skipped": scan.replays,
        "scale_source": _scale_source(project, scan),
        "last_change": _last_change(db, project, viewer),
    }


def _stamp_recompute(
    db: Session, project: Project, updated: int, *, commit: bool = True
) -> None:
    """Record the finished recompute on the newest history entry.

    A no-op for a project whose key was never changed (no entry to stamp).
    Never fatal: the rewrite of the grades themselves is the point, and a
    failure to annotate the audit must not roll it back.
    """
    try:
        stamped = mark_recomputed(project.evaluation_config, updated)
        if stamped == (project.evaluation_config or {}):
            return
        project.evaluation_config = stamped
        flag_modified(project, "evaluation_config")
        if commit:
            db.commit()
    except Exception:  # pragma: no cover - defensive, the grades already moved
        logger.warning("could not stamp the grade-scale recompute", exc_info=True)


def _refresh_run_summaries(db: Session, run_ids: Set[str]) -> int:
    """Write the refreshed summary of every run whose summary disagrees with
    its rows, in the caller's transaction (not committed here)."""
    plans = _plan_runs(db, run_ids)
    for plan in plans:
        plan.run.metrics = plan.metrics
        flag_modified(plan.run, "metrics")
    return len(plans)


def recompute_grade_scale(db: Session, project: Project) -> Dict[str, Any]:
    """Rewrite every stale grading onto the project's current Notenschlüssel.

    ``{"updated": int, "scanned": int, "runs_updated": int,
    "replays_skipped": int}`` — ``scanned`` counts the rows that carry a
    grade, ``replays_skipped`` the rows whose pinned replay blobs are never
    rewritten (they reproduce a recorded key on purpose), ``updated`` those actually rewritten,
    ``runs_updated`` the run summaries re-aggregated because they disagreed
    with their rows (after this call's rewrite, so including summaries an
    earlier recompute left stale). Idempotent: a second call over an
    unchanged key updates nothing. Commits once.

    The run is stamped onto the newest ``grade_scale_history`` entry
   , so the audit trail says not just who moved the key but how
    many grades that move actually moved.
    """
    scan = _scan(db, project)
    if not scan.plans:
        runs_updated = _refresh_run_summaries(db, scan.run_ids)
        _stamp_recompute(db, project, 0, commit=False)
        db.commit()
        return {
            "updated": 0,
            "scanned": scan.graded,
            "runs_updated": runs_updated,
            "replays_skipped": scan.replays,
        }

    by_id = {plan.row_id: plan for plan in scan.plans}
    records = (
        db.execute(select(TaskEvaluation).where(TaskEvaluation.id.in_(list(by_id)))).scalars().all()
    )
    updated = 0
    for record in records:
        plan = by_id.get(record.id)
        if plan is None:  # pragma: no cover - ids come straight from the scan
            continue
        record.metrics = plan.metrics
        record.passed = plan.passed
        # Native JSONB column: the whole document is reassigned, but the
        # explicit flag keeps this correct if a caller ever mutates in place.
        flag_modified(record, "metrics")
        updated += 1
    runs_updated = _refresh_run_summaries(db, scan.run_ids)
    _stamp_recompute(db, project, updated, commit=False)
    db.commit()
    logger.info(
        "grade scale recompute: project=%s updated=%s of %s graded rows, %s run summaries",
        project.id,
        updated,
        scan.graded,
        runs_updated,
    )
    return {
        "updated": updated,
        "scanned": scan.graded,
        "runs_updated": runs_updated,
        "replays_skipped": scan.replays,
    }
