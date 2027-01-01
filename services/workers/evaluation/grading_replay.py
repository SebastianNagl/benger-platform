"""Replay stored gradings of a solution-graph sheet judge and compare.

Before a campaign opens, every signed pair (a sheet's immutable graph
revision and the judge that grades along it) is replayed: the stored
gradings of a rehearsal are graded again with exactly what they were
graded with, and the new result is compared with the stored one. This
module does that without writing anything: a replay never becomes anyone's
grade and never shows in a view.

What a grading was graded with is on its row (``details`` of the sheet
judge's metric): the sheet (``rubric_id``), its graph revision
(``graph_revision_id``) and the key table the grade came from
(``grade_scale_used``). :func:`replay_pin` turns that into a replay pin of
``rubric_selector.graph_revisions`` (``{rubric_id, revision_id, replay:
true, grade_scale_used}``, ``task_rubric_resolution``), so the sheet is the
one that graded and the Notenpunkte come from the recorded key, whatever
has changed since. A row without a revision or without a recorded key
cannot be replayed losslessly and is reported as skipped with its reason.

:func:`replay_row` grades one stored answer again through the same lane a
grading on submit uses for an inline judge (the platform builds the judge,
runs its ``compute`` the configured number of times and lets it aggregate,
``evaluation.inline_judges``), and :func:`compare` sets the stored and the
new result side by side: the score, the points, the Notenpunkte, the pass
flag and the revision. :func:`replay_evaluation` does that for every
sheet-judge row of one config of a run and returns the report
(``scripts/replay_gradings.py`` prints it). The judge calls are real and
paid; nothing else is written.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The result fields a replay compares.
COMPARED = ("value", "total_score", "total_max", "grade_points", "passed", "graph_revision_id")

SKIP_NO_DETAILS = "no_sheet_judge_result"
SKIP_NO_REVISION = "no_graph_revision"
SKIP_NO_KEY = "no_recorded_grade_scale"
SKIP_NO_JUDGE = "no_inline_judge"
SKIP_NO_SHEET = "pinned_sheet_missing"


def _details(metrics: Any, metric: str) -> Optional[Dict[str, Any]]:
    blob = (metrics or {}).get(metric) if isinstance(metrics, dict) else None
    details = blob.get("details") if isinstance(blob, dict) else None
    return details if isinstance(details, dict) else None


def replay_pin(metrics: Any, metric: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """``(pin, None)`` for a stored row's ``metrics`` of ``metric``, or
    ``(None, reason)`` when the row cannot be replayed losslessly."""
    details = _details(metrics, metric)
    if not details or not details.get("rubric_id"):
        return None, SKIP_NO_DETAILS
    if not details.get("graph_revision_id"):
        return None, SKIP_NO_REVISION
    if not isinstance(details.get("grade_scale_used"), dict):
        return None, SKIP_NO_KEY
    return (
        {
            "rubric_id": str(details["rubric_id"]),
            "revision_id": details["graph_revision_id"],
            "replay": True,
            "grade_scale_used": details["grade_scale_used"],
        },
        None,
    )


def pinned_params(metric_params: Any, task_id: str, pin: Dict[str, Any]) -> Dict[str, Any]:
    """``metric_params`` with its sheet selector replaced by the replay pin
    of ``task_id``."""
    params = copy.deepcopy(metric_params) if isinstance(metric_params, dict) else {}
    selector = params.get("rubric_selector") if isinstance(params.get("rubric_selector"), dict) else {}
    params["rubric_selector"] = {**selector, "graph_revisions": {str(task_id): pin}}
    return params


def _summary(metrics: Any, metric: str) -> Dict[str, Any]:
    blob = (metrics or {}).get(metric) if isinstance(metrics, dict) else None
    blob = blob if isinstance(blob, dict) else {}
    details = blob.get("details") if isinstance(blob.get("details"), dict) else {}
    out = {"value": blob.get("value"), "error": blob.get("error")}
    for key in COMPARED:
        if key != "value":
            out[key] = details.get(key)
    return out


def compare(stored: Any, replayed: Any, metric: str) -> Dict[str, Any]:
    """The stored and the replayed result of ``metric`` side by side, with
    the fields that differ (``changed``) and the score difference."""
    before, after = _summary(stored, metric), _summary(replayed, metric)
    changed = [key for key in COMPARED if before.get(key) != after.get(key)]
    delta = None
    if isinstance(before.get("total_score"), (int, float)) and isinstance(after.get("total_score"), (int, float)):
        delta = after["total_score"] - before["total_score"]
    return {"stored": before, "replayed": after, "changed": changed,
            "identical": not changed and not after.get("error"), "total_delta": delta}


def _case_facts(db, project_id: str, task_data: Any, config: Dict[str, Any]) -> Dict[str, Any]:
    """The task data with the case facts as a grading on submit binds them,
    without counting anything on a run."""
    from case_facts import prompt_facts_paths, with_case_facts
    from evaluation.cell_evaluator import _project_generation_config, _resolve_case_facts

    data = task_data if isinstance(task_data, dict) else {}
    paths = prompt_facts_paths(_project_generation_config(db, project_id))
    return with_case_facts(data, _resolve_case_facts(data, config, paths))


def replay_row(db, row: Any, config: Dict[str, Any], *, user_id: Optional[str],
               organization_id: Optional[str]) -> Dict[str, Any]:
    """Grade the stored answer of ``row`` (a ``task_evaluations`` row of the
    sheet judge ``config``) again under its replay pin and compare; writes
    nothing. The judge's key is resolved for ``user_id`` / ``organization_id``."""
    from evaluation.inline_judges import inline_judge_row, resolve_inline_judge
    from evaluation.judge_evaluator import build_immediate_judge
    from project_models import Task
    from task_rubric_resolution import resolve_grading_rubric

    metric = config.get("metric")
    base = {"row_id": row.id, "task_id": row.task_id, "metric": metric}
    pin, reason = replay_pin(row.metrics, metric)
    if pin is None:
        return {**base, "status": "skipped", "reason": reason}
    judge = resolve_inline_judge(metric)
    if judge is None:
        return {**base, "status": "skipped", "reason": SKIP_NO_JUDGE}
    task = db.query(Task).filter(Task.id == row.task_id).first()
    params = pinned_params(config.get("metric_parameters"), row.task_id, pin)
    sheet = resolve_grading_rubric(db, task, params) if task is not None else None
    if sheet is None:
        return {**base, "status": "skipped", "reason": SKIP_NO_SHEET, "pin": {k: pin[k] for k in ("rubric_id", "revision_id")}}
    evaluator, _provider = build_immediate_judge(
        db, metric_type=metric, params=params, user_id=user_id,
        organization_id=organization_id, project_id=task.project_id,
    )
    if not evaluator.ai_service:
        return {**base, "status": "failed", "reason": "no_judge_key"}
    from evaluation.cell_evaluator import _project_eval_config

    task_data = _case_facts(db, task.project_id, task.data, config)
    project_config = _project_eval_config(db, task.project_id)
    prediction = row.prediction  # loaded with the row, read before the commit expires it
    db.commit()  # no transaction stays open during the judge calls
    replayed = inline_judge_row(
        judge, evaluator=evaluator, task_data=task_data, prediction=prediction,
        metric_params=params, task_rubric=sheet, row={}, metric=metric,
        project_config=project_config,
        # The mode the grading ran in, whatever the project is set to now.
        grading_mode=(_details(row.metrics, metric) or {}).get("grading_mode"),
    )
    result = compare(row.metrics, replayed.get("metrics"), metric)
    return {**base, "status": "identical" if result["identical"] else "changed",
            "pin": {k: pin[k] for k in ("rubric_id", "revision_id")}, **result}


def _config_of(run: Any, config_id: str, project: Any) -> Optional[Dict[str, Any]]:
    """The config a run graded with (its dispatched configs), else the
    project's current one of that id."""
    meta = run.eval_metadata if isinstance(getattr(run, "eval_metadata", None), dict) else {}
    for source in (meta.get("evaluation_configs"),
                   (getattr(project, "evaluation_config", None) or {}).get("evaluation_configs")):
        for config in source or []:
            if isinstance(config, dict) and config.get("id") == config_id:
                return config
    return None


def replay_evaluation(db, evaluation_id: str, config_id: str, *, user_id: Optional[str] = None,
                      organization_id: Optional[str] = None, limit: Optional[int] = None) -> Dict[str, Any]:
    """Replay every row of ``config_id`` in the evaluation run
    ``evaluation_id`` (at most ``limit``) and report per row and in sum.
    ``user_id`` defaults to the project's creator, ``organization_id`` to
    the run's billing organization."""
    import content_blobs
    from models import EvaluationRun, TaskEvaluation
    from project_models import Project

    run = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
    if run is None:
        raise ValueError(f"evaluation run {evaluation_id} not found")
    project = db.query(Project).filter(Project.id == run.project_id).first()
    config = _config_of(run, config_id, project)
    if config is None:
        raise ValueError(f"config {config_id} not found on run {evaluation_id} or its project")
    meta = run.eval_metadata if isinstance(run.eval_metadata, dict) else {}
    user_id = user_id or getattr(project, "created_by", None)
    organization_id = organization_id or meta.get("organization_id")
    query = (
        db.query(TaskEvaluation)
        .options(*content_blobs.undefer_texts(TaskEvaluation, "prediction"))
        .filter(TaskEvaluation.evaluation_id == evaluation_id,
                TaskEvaluation.evaluation_config_id == config_id)
        .order_by(TaskEvaluation.created_at, TaskEvaluation.id)
    )
    rows = query.limit(limit).all() if limit else query.all()
    results: List[Dict[str, Any]] = []
    for row in rows:
        try:
            results.append(replay_row(db, row, config, user_id=user_id, organization_id=organization_id))
        except Exception as exc:  # one broken row must not stop the replay
            logger.exception("replay of row %s failed", row.id)
            results.append({"row_id": row.id, "task_id": row.task_id, "status": "failed",
                            "reason": f"{type(exc).__name__}: {exc}"})
    counts: Dict[str, int] = {}
    skipped: Dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
        if result["status"] == "skipped":
            skipped[result["reason"]] = skipped.get(result["reason"], 0) + 1
    replayed = counts.get("identical", 0) + counts.get("changed", 0)
    return {
        "evaluation_id": evaluation_id,
        "config_id": config_id,
        "metric": config.get("metric"),
        "rows": len(results),
        "replayed": replayed,
        "identical": counts.get("identical", 0),
        "changed": counts.get("changed", 0),
        "failed": counts.get("failed", 0),
        "skipped": skipped,
        # Every row was graded again with exactly what graded it: nothing
        # skipped or failed. ``identical`` counts the rows whose result is
        # also the same (a judge that samples may differ run to run).
        "all_replayed": bool(results) and replayed == len(results),
        "results": results,
    }


__all__ = [
    "COMPARED",
    "compare",
    "pinned_params",
    "replay_evaluation",
    "replay_pin",
    "replay_row",
]
