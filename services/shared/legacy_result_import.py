"""Imported results of earlier metric implementations get their legacy ids,
as migrations 184 and 185 gave them to the stored ones.

Before core 2.119 the worker lowercased every string before BERTScore and
Semantic Similarity read it; before core 2.120 FactCC, QAGS and Coherence
ran implementations that did not compute what their names claim. Migrations
184 and 185 relabelled the results then stored, but an export made earlier
still carries them under the fixed ids, and importing it would bring those
numbers back as the fixed metrics: as a config's score, as cells an "only
missing" run skips, and on the cross-project leaderboards. Exports carry no
core version, so each result's details decide
(``metric_filters.is_current_result``).

:func:`relabel_legacy_imports` runs at the end of every import path (nested,
full and merge), before the commit, over the rows of the target project: the
rows' keys move to the legacy ids, the run records of their runs follow (run
metrics, metadata and config snapshots, judge-run snapshots, run metric rows,
each for the metrics moved in that run) and the project's configs of those
rows move to ``<old id><suffix>``
(``metric_filters.RELABELLED_CONFIG_ID_SUFFIXES``), unless the config already
holds current results (then it keeps its id, so those results stay with it).
FactCC configs lose the ``method`` parameter, which used to pick a SummaC
variant (``metric_filters.without_factcc_method``). Current rows, and rows
already moved, are left alone, so the pass is
idempotent. The post-rollout command ``scripts/relabel_legacy_results.py``
runs the same pass over every project, for rows that workers of the previous
release stored after the migration.
"""

import logging
from typing import Dict, Set

from sqlalchemy import or_

from metric_filters import (
    RELABELLED_LEGACY_METRICS,
    is_current_result,
    move_relabelled_selection,
    relabel_legacy_record,
    relabel_legacy_results,
    without_factcc_method,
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


def relabel_legacy_imports(db, project_id: str) -> Dict[str, int]:
    """Move the earlier results of the relabelled metrics of ``project_id``
    to their legacy ids (see the module docstring). Returns the number of
    task results moved per fixed metric id; empty when none was moved."""
    if not project_id:
        return {}
    db.flush()
    project = db.query(Project).filter(Project.id == project_id).one_or_none()
    if project is not None and project.evaluation_config:
        cleaned = without_factcc_method(project.evaluation_config)
        if cleaned != project.evaluation_config:
            project.evaluation_config = cleaned
    run_ids = [
        row.id
        for row in db.query(EvaluationRun.id).filter(EvaluationRun.project_id == project_id)
    ]
    if not run_ids:
        return {}
    rows = (
        db.query(TaskEvaluation)
        .filter(TaskEvaluation.evaluation_id.in_(run_ids))
        .filter(or_(*(TaskEvaluation.metrics.has_key(m) for m in RELABELLED_LEGACY_METRICS)))
        .all()
    )
    counts: Dict[str, int] = {}
    moved_per_run: Dict[str, Set[str]] = {}
    touched_configs = set()
    current_configs = set()
    for row in rows:
        if row.evaluation_config_id and any(
            row.metrics.get(fixed) is not None and is_current_result(fixed, row.metrics[fixed])
            for fixed in RELABELLED_LEGACY_METRICS
        ):
            current_configs.add(row.evaluation_config_id)
        metrics, moved = relabel_legacy_results(row.metrics)
        if not moved:
            continue
        row.metrics = metrics
        moved_per_run.setdefault(row.evaluation_id, set()).update(moved)
        if row.evaluation_config_id:
            touched_configs.add(row.evaluation_config_id)
        for fixed in moved:
            counts[fixed] = counts.get(fixed, 0) + 1
    if not counts:
        return {}

    for run in db.query(EvaluationRun).filter(EvaluationRun.id.in_(list(moved_per_run))):
        moved = moved_per_run[run.id]
        run.metrics = relabel_legacy_record(run.metrics, moved)
        run.eval_metadata = relabel_legacy_record(run.eval_metadata, moved)
        run.evaluation_type_ids = relabel_legacy_record(run.evaluation_type_ids, moved)
    for judge_run in db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id.in_(list(moved_per_run))
    ):
        judge_run.metric_parameters_snapshot = relabel_legacy_record(
            judge_run.metric_parameters_snapshot, moved_per_run[judge_run.evaluation_id]
        )
    # Run metric rows reference evaluation_types; migrations 184 and 185
    # created the legacy rows. Where one is missing the row keeps its id.
    legacy_types = {
        row.id
        for row in db.query(EvaluationType.id).filter(
            EvaluationType.id.in_(list(RELABELLED_LEGACY_METRICS.values()))
        )
    }
    for metric_row in db.query(EvaluationRunMetric).filter(
        EvaluationRunMetric.evaluation_id.in_(list(moved_per_run)),
        EvaluationRunMetric.evaluation_type_id.in_(list(RELABELLED_LEGACY_METRICS)),
    ):
        if metric_row.evaluation_type_id not in moved_per_run[metric_row.evaluation_id]:
            continue
        legacy = RELABELLED_LEGACY_METRICS[metric_row.evaluation_type_id]
        if legacy in legacy_types:
            metric_row.evaluation_type_id = legacy

    for config_id in sorted(touched_configs & current_configs):
        logger.info(
            "Project %s: config %s keeps its id because it already holds results "
            "of the current implementation",
            project_id,
            config_id,
        )
    if project is not None and project.evaluation_config:
        moved_config = move_relabelled_selection(
            project.evaluation_config, touched_configs - current_configs
        )
        if moved_config != project.evaluation_config:
            project.evaluation_config = moved_config
    db.flush()
    logger.info(
        "Project %s: results of earlier implementations moved to legacy ids: %s",
        project_id,
        counts,
    )
    return counts
