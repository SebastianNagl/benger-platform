"""Imported BERTScore and Semantic Similarity results computed on lowercased
text get their legacy ids, as migration 184 gave them to the stored ones.

Before core 2.119 the worker lowercased every string before BERTScore and
Semantic Similarity read it. Migration 184 relabelled the results then
stored, but an export made before 2.119 still carries them under the fixed
ids, and importing it would bring the lowercased numbers back as the fixed
metrics: as a config's score, as cells an "only missing" run skips, and on
the cross-project leaderboards. Exports carry no core version, so each
result's details decide (``metric_filters.is_cased_semantic_result``).

:func:`relabel_lowercased_imports` runs at the end of every import path
(nested, full and merge), before the commit, over the rows of the target
project: the rows' keys move to the legacy ids, the run records of their
runs follow (run metrics, metadata and config snapshots, judge-run
snapshots, run metric rows) and the project's configs of those rows move to
``<old id>-cased``, unless the config already holds cased results (then it
keeps its id, so those results stay with it). Rows computed on cased text,
and rows already moved, are left alone, so the pass is idempotent. The
post-rollout command ``scripts/relabel_lowercased_semantic_results.py``
runs the same pass over every project, for rows that workers of the previous release stored after
migration 184.
"""

import logging
from typing import Dict

from sqlalchemy import or_

from metric_filters import (
    LOWERCASED_LEGACY_METRICS,
    is_cased_semantic_result,
    move_lowercased_selection,
    relabel_lowercased_record,
    relabel_lowercased_results,
)
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    EvaluationRunMetric,
    EvaluationType,
    TaskEvaluation,
)
from project_models import Project


logger = logging.getLogger(__name__)


def relabel_lowercased_imports(db, project_id: str) -> Dict[str, int]:
    """Move the lowercased BERTScore and Semantic Similarity results of
    ``project_id`` to their legacy ids (see the module docstring). Returns
    the number of task results moved per fixed metric id; empty when none
    was moved."""
    if not project_id:
        return {}
    db.flush()
    run_ids = [
        row.id
        for row in db.query(EvaluationRun.id).filter(EvaluationRun.project_id == project_id)
    ]
    if not run_ids:
        return {}
    rows = (
        db.query(TaskEvaluation)
        .filter(TaskEvaluation.evaluation_id.in_(run_ids))
        .filter(or_(*(TaskEvaluation.metrics.has_key(m) for m in LOWERCASED_LEGACY_METRICS)))
        .all()
    )
    counts: Dict[str, int] = {}
    touched_runs = set()
    touched_configs = set()
    cased_configs = set()
    for row in rows:
        if row.evaluation_config_id and any(
            row.metrics.get(fixed) is not None and is_cased_semantic_result(fixed, row.metrics[fixed])
            for fixed in LOWERCASED_LEGACY_METRICS
        ):
            cased_configs.add(row.evaluation_config_id)
        metrics, moved = relabel_lowercased_results(row.metrics)
        if not moved:
            continue
        row.metrics = metrics
        touched_runs.add(row.evaluation_id)
        if row.evaluation_config_id:
            touched_configs.add(row.evaluation_config_id)
        for fixed in moved:
            counts[fixed] = counts.get(fixed, 0) + 1
    if not counts:
        return {}

    for run in db.query(EvaluationRun).filter(EvaluationRun.id.in_(touched_runs)):
        run.metrics = relabel_lowercased_record(run.metrics)
        run.eval_metadata = relabel_lowercased_record(run.eval_metadata)
        run.evaluation_type_ids = relabel_lowercased_record(run.evaluation_type_ids)
    for judge_run in db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id.in_(touched_runs)
    ):
        judge_run.metric_parameters_snapshot = relabel_lowercased_record(
            judge_run.metric_parameters_snapshot
        )
    # Run metric rows reference evaluation_types; migration 184 created the
    # legacy rows. Where one is missing the row keeps its id.
    legacy_types = {
        row.id
        for row in db.query(EvaluationType.id).filter(
            EvaluationType.id.in_(list(LOWERCASED_LEGACY_METRICS.values()))
        )
    }
    for metric_row in db.query(EvaluationRunMetric).filter(
        EvaluationRunMetric.evaluation_id.in_(touched_runs),
        EvaluationRunMetric.evaluation_type_id.in_(list(LOWERCASED_LEGACY_METRICS)),
    ):
        legacy = LOWERCASED_LEGACY_METRICS[metric_row.evaluation_type_id]
        if legacy in legacy_types:
            metric_row.evaluation_type_id = legacy

    for config_id in sorted(touched_configs & cased_configs):
        logger.info(
            "Project %s: config %s keeps its id because it already holds cased "
            "BERTScore or Semantic Similarity results",
            project_id,
            config_id,
        )
    project = db.query(Project).filter(Project.id == project_id).one_or_none()
    if project is not None and project.evaluation_config:
        moved_config = move_lowercased_selection(
            project.evaluation_config, touched_configs - cased_configs
        )
        if moved_config != project.evaluation_config:
            project.evaluation_config = moved_config
    db.flush()
    logger.info(
        "Project %s: lowercased results moved to legacy ids: %s",
        project_id,
        counts,
    )
    return counts
