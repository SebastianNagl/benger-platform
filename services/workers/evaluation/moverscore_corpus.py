"""Freeze one reference/hypothesis IDF pair per config and reference field.

As in the original batch call, the corpus pools the project field: every task
reference on the reference side, and every hypothesis of every model and
annotator on the hypothesis side. Scores therefore stay comparable across
systems, and a single answer never leaves an empty IDF. When the corpus
changes, the run re-scores the project's stored MoverScores of that config
(``plan_rescoring``). The snapshot lives on the run so Celery cell
boundaries, missing-only retries and later project edits cannot change the
corpus midway through a run. Only IDF weights, document counts and the IDF
version travel to the scorer.
"""

import json
import logging
from collections import defaultdict
from hashlib import sha256
from itertools import chain

from annotation_utils import extract_all_field_values, extract_field_value
from eval_field_classification import classify_pred_fields
from evaluation_run_models import MOVERSCORE_CORPORA_KEY
from metric_filters import graded_reference_fields, task_data_value

logger = logging.getLogger(__name__)


def corpus_key(config_id, reference_field):
    return json.dumps([config_id, reference_field], ensure_ascii=False)


def collect_corpora(configs, subjects, task_data, reference_annotations):
    """Resolve precisely the field values the generation/annotation cells use.

    ``subjects`` carries (side, task_id, subject). The subject is a generation
    or annotation object; all inputs are read-only snapshots. Each task's
    reference counts once per resolved text, however many systems answered it.
    """
    references = defaultdict(dict)
    hypotheses = defaultdict(list)
    for side, task_id, subject in subjects:
        data = task_data[task_id]
        for config in configs:
            if config.get("metric") != "moverscore":
                continue
            human, model = classify_pred_fields(
                "moverscore", config.get("prediction_fields", [])
            )
            for field in (model if side == "model" else human):
                if side == "model":
                    value = (
                        subject.response_content
                        if field == "__all_model__"
                        else extract_field_value(
                            subject.parsed_annotation, field.removeprefix("model:")
                        )
                    )
                    if value is None:
                        value = subject.response_content
                    predictions = [value]
                elif field == "__all_human__":
                    predictions = [
                        value
                        for value in extract_all_field_values(
                            subject.result or []
                        ).values()
                        if isinstance(value, str)
                    ]
                else:
                    predictions = [
                        extract_field_value(
                            subject.result or [], field.removeprefix("human:")
                        )
                    ]
                for reference_field in graded_reference_fields(config):
                    reference = None
                    if side == "model" and not reference_field.startswith("task."):
                        reference = extract_field_value(
                            reference_annotations.get(task_id, []), reference_field
                        )
                    if reference is None:
                        reference = task_data_value(data, reference_field)
                    if reference is None or not str(reference).strip():
                        continue
                    key = corpus_key(config["id"], reference_field)
                    for prediction in predictions:
                        if prediction is None or not str(prediction).strip():
                            continue
                        references[key].setdefault(
                            (task_id, str(reference)), str(reference)
                        )
                        hypotheses[key].append(str(prediction))
    return {
        key: {
            "references": list(references[key].values()),
            "hypotheses": hypotheses[key],
        }
        for key in hypotheses
    }


def corpus_version(identity, corpus):
    """SHA-256 of ``json.dumps([identity, corpus], ensure_ascii=False)``,
    hashed piece by piece. The joined dump of a project's pooled answers
    would be one string as large as all of them together, and four times
    that when one answer holds a character outside the BMP."""
    digest = sha256()
    for chunk in json.JSONEncoder(ensure_ascii=False).iterencode([identity, corpus]):
        digest.update(chunk.encode())
    return digest.hexdigest()


def freeze_corpora(corpora, configs):
    """Fit IDF per config; a config whose model cannot load fails alone.

    ``idf_version`` hashes the model identity and the corpus, so two scores
    rest on the same IDF exactly when they carry the same version.
    """
    from ml_evaluation.metrics.semantic import moverscore_computer

    by_config = defaultdict(list)
    for key in corpora:
        by_config[json.loads(key)[0]].append(key)
    parameters = {
        config["id"]: config.get("metric_parameters") or {} for config in configs
    }
    frozen = {}
    for config_id, keys in by_config.items():
        try:
            computer = moverscore_computer(parameters[config_id])
            for key in keys:
                corpus = corpora[key]
                sides = {
                    side: {
                        "documents": len(texts),
                        "weights": dict(computer.get_idf_dict(texts)),
                    }
                    for side, texts in (
                        ("reference", corpus["references"]),
                        ("hypothesis", corpus["hypotheses"]),
                    )
                }
                # Read after fitting: loading resolves the revision and hash.
                identity = {
                    "model_name": computer.model_name,
                    "revision": computer.revision,
                    "checkpoint_sha256": computer.checkpoint_sha256,
                }
                version = corpus_version(identity, corpus)
                frozen[key] = {
                    **identity,
                    **sides,
                    "idf_version": version,
                    "provenance": {
                        "scope": json.loads(key),
                        "idf_version": version,
                        "weighting": "project-pooled-reference-and-hypothesis-document-idf",
                    },
                }
        except Exception as error:
            logger.warning(
                "MoverScore IDF corpus for config %s failed: %s", config_id, error
            )
            frozen.update({key: {"error": str(error)} for key in keys})
    return frozen


def corpus_plan(db, project_id, configs):
    """Every subject of the project the MoverScore configs grade, unfiltered."""
    from evaluation_planning import plan_evaluation

    return plan_evaluation(
        db,
        project_id,
        [c for c in configs if c.get("metric") == "moverscore"],
        missing_only=False,
    )


#: Subjects loaded per query while the corpus is collected.
SUBJECT_CHUNK = 500


def _subjects(db, side, cells, columns):
    """(side, task id, subject) per cell in plan order, read ``SUBJECT_CHUNK``
    rows at a time and only the columns :func:`collect_corpora` reads. A
    project's generations carry the prompt, the reasoning and the request
    record besides the answer; loading them whole for every answer of every
    model at once is what ran a worker out of memory on ZJS Fälle."""
    for start in range(0, len(cells), SUBJECT_CHUNK):
        chunk = cells[start : start + SUBJECT_CHUNK]
        rows = {
            row.id: row
            for row in db.query(*columns).filter(columns[0].in_([s for _t, s, _d in chunk]))
        }
        for task_id, subject_id, _done in chunk:
            if subject_id in rows:
                yield side, task_id, rows[subject_id]


def prepare_run_corpora(db, plan, configs):
    from models import Generation
    from project_models import Annotation, Task

    if not any(config.get("metric") == "moverscore" for config in configs):
        return {}
    data = dict(db.query(Task.id, Task.data).filter(Task.id.in_(plan.task_ids)))
    refs = {}
    for task_id, result in db.query(Annotation.task_id, Annotation.result).filter(
        Annotation.task_id.in_(plan.task_ids), Annotation.was_cancelled.is_(False)
    ):
        refs.setdefault(task_id, result or [])
    subjects = chain(
        _subjects(
            db,
            "model",
            plan.gen_cells,
            (Generation.id, Generation.response_content, Generation.parsed_annotation),
        ),
        _subjects(db, "human", plan.ann_cells, (Annotation.id, Annotation.result)),
    )
    return freeze_corpora(collect_corpora(configs, subjects, data, refs), configs)


def stale_configs_by_subject(rows, corpora):
    """Configs per subject whose stored MoverScore rests on another IDF.

    ``rows`` are (subject id, config id, field name, metrics) of stored rows.
    A subject is stale for a config when it has a MoverScore there but none
    under the run's frozen version, so a resumed run does not repeat it.
    """
    versions = defaultdict(set)
    for subject_id, config_id, field_name, metrics in rows:
        result = (metrics or {}).get("moverscore")
        if (
            not isinstance(result, dict)
            or not isinstance(field_name, str)
            or field_name.count("|") != 2
        ):
            continue
        context = corpora.get(corpus_key(config_id, field_name.split("|")[2]))
        if not context or "error" in context:
            continue
        version = (result.get("details") or {}).get("idf_version")
        versions[(subject_id, config_id)].add(version == context["idf_version"])
    stale = defaultdict(set)
    for (subject_id, config_id), current in versions.items():
        if True not in current:
            stale[subject_id].add(config_id)
    return stale


def plan_rescoring(db, project_id, plan, corpus_scope, corpora, configs):
    """Re-score every stored MoverScore of the project's fields whose IDF
    differs from the run's, so all current MoverScores of a project field
    rest on one IDF. Only the stale configs run in the added cells."""
    from evaluation_planning import _COUNTED_RUN_STATUSES
    from models import EvaluationRun, TaskEvaluation
    from project_models import Task

    config_ids = [c["id"] for c in configs if c.get("metric") == "moverscore"]
    if not config_ids:
        return
    query = (
        db.query(
            TaskEvaluation.generation_id,
            TaskEvaluation.annotation_id,
            TaskEvaluation.evaluation_config_id,
            TaskEvaluation.field_name,
            TaskEvaluation.metrics,
        )
        .join(EvaluationRun, TaskEvaluation.evaluation_id == EvaluationRun.id)
        .join(Task, Task.id == TaskEvaluation.task_id)
        .filter(
            Task.project_id == project_id,
            TaskEvaluation.evaluation_config_id.in_(config_ids),
            EvaluationRun.status.in_(_COUNTED_RUN_STATUSES),
        )
    )
    stale = stale_configs_by_subject(
        [(g or a, c, f, m) for g, a, c, f, m in query.all()], corpora
    )
    add_rescoring_cells(plan, corpus_scope, stale, configs)


def add_rescoring_cells(plan, corpus_scope, stale, configs):
    if not stale:
        return
    if plan.cell_config_ids is None:
        every = [c.get("id", "unknown") for c in configs]
        plan.cell_config_ids = {
            sid: every for _t, sid, _d in plan.gen_cells + plan.ann_cells
        }
    for cells, scope_cells in (
        (plan.gen_cells, corpus_scope.gen_cells),
        (plan.ann_cells, corpus_scope.ann_cells),
    ):
        index = {sid: i for i, (_t, sid, _d) in enumerate(cells)}
        for task_id, sid, _done in scope_cells:
            config_ids = stale.get(sid)
            if not config_ids:
                continue
            if sid in index:
                _t, _s, done = cells[index[sid]]
                cells[index[sid]] = (
                    task_id,
                    sid,
                    [k for k in done if k.split("|", 1)[0] not in config_ids],
                )
            else:
                cells.append((task_id, sid, []))
            plan.cell_config_ids[sid] = sorted(
                set(plan.cell_config_ids.get(sid, ())) | config_ids
            )


def load_run_corpora(db, evaluation_id, configs):
    if not any(config.get("metric") == "moverscore" for config in configs):
        return {}
    from models import EvaluationRun

    metadata = (
        db.query(EvaluationRun.eval_metadata)
        .filter(EvaluationRun.id == evaluation_id)
        .scalar()
    )
    return (metadata or {}).get(MOVERSCORE_CORPORA_KEY, {})


def install_cell_corpus(evaluator, config, field_key, corpora, reference, prediction):
    if config.get("metric") != "moverscore":
        return
    if not str(reference or "").strip() or not str(prediction or "").strip():
        raise ValueError("MoverScore requires non-empty reference and prediction text")
    config_id, _prediction_field, reference_field = field_key.split("|", 2)
    context = corpora.get(corpus_key(config_id, reference_field))
    if context is None:
        raise ValueError(
            "MoverScore requires its frozen batch IDF corpus; start a new batch evaluation."
        )
    if "error" in context:
        raise ValueError(
            f"MoverScore IDF corpus could not be built: {context['error']}"
        )
    params = {**(config.get("metric_parameters") or {}), "idf_context": context}
    evaluator.metric_parameters[field_key] = {"moverscore": params}
