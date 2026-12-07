"""Freeze one reference/hypothesis IDF pair per config and reference field.

As in the original batch call, the corpus pools the whole run: every task
reference on the reference side, and every hypothesis of every evaluated
model and annotator on the hypothesis side. Scores therefore stay comparable
across systems, and a single answer never leaves an empty IDF. The snapshot
lives on the run so Celery cell boundaries, missing-only retries and later
project edits cannot change the corpus midway through a run. Only IDF weights,
document counts and a content hash travel to the scorer.
"""

import json
import logging
from collections import defaultdict
from hashlib import sha256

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
            human, model = classify_pred_fields("moverscore", config.get("prediction_fields", []))
            for field in (model if side == "model" else human):
                if side == "model":
                    value = (subject.response_content if field == "__all_model__" else
                             extract_field_value(subject.parsed_annotation, field.removeprefix("model:")))
                    if value is None:
                        value = subject.response_content
                    predictions = [value]
                elif field == "__all_human__":
                    predictions = [value for value in extract_all_field_values(subject.result or []).values()
                                   if isinstance(value, str)]
                else:
                    predictions = [extract_field_value(subject.result or [], field.removeprefix("human:"))]
                for reference_field in graded_reference_fields(config):
                    reference = None
                    if side == "model" and not reference_field.startswith("task."):
                        reference = extract_field_value(reference_annotations.get(task_id, []), reference_field)
                    if reference is None:
                        reference = task_data_value(data, reference_field)
                    if reference is None or not str(reference).strip():
                        continue
                    key = corpus_key(config["id"], reference_field)
                    for prediction in predictions:
                        if prediction is None or not str(prediction).strip():
                            continue
                        references[key].setdefault((task_id, str(reference)), str(reference))
                        hypotheses[key].append(str(prediction))
    return {key: {"references": list(references[key].values()), "hypotheses": hypotheses[key]}
            for key in hypotheses}


def freeze_corpora(corpora, configs):
    """Fit IDF per config; a config whose model cannot load fails alone."""
    from ml_evaluation.metrics.semantic import moverscore_computer

    by_config = defaultdict(list)
    for key in corpora:
        by_config[json.loads(key)[0]].append(key)
    parameters = {config["id"]: config.get("metric_parameters") or {} for config in configs}
    frozen = {}
    for config_id, keys in by_config.items():
        try:
            computer = moverscore_computer(parameters[config_id])
            for key in keys:
                corpus = corpora[key]
                frozen[key] = {
                    "model_name": computer.model_name, "revision": computer.revision,
                    "checkpoint_sha256": computer.checkpoint_sha256,
                    **{side: {"documents": len(texts), "weights": dict(computer.get_idf_dict(texts))}
                       for side, texts in (("reference", corpus["references"]),
                                           ("hypothesis", corpus["hypotheses"]))},
                    "provenance": {
                        "scope": json.loads(key),
                        "sha256": sha256(json.dumps(corpus, ensure_ascii=False).encode()).hexdigest(),
                        "weighting": "run-pooled-reference-and-hypothesis-document-idf",
                    },
                }
        except Exception as error:
            logger.warning("MoverScore IDF corpus for config %s failed: %s", config_id, error)
            frozen.update({key: {"error": str(error)} for key in keys})
    return frozen


def prepare_run_corpora(db, plan, configs):
    from models import Generation
    from project_models import Annotation, Task

    if not any(config.get("metric") == "moverscore" for config in configs):
        return {}
    data = {t.id: t.data for t in db.query(Task).filter(Task.id.in_(plan.task_ids))}
    refs = {}
    for annotation in db.query(Annotation).filter(
        Annotation.task_id.in_(plan.task_ids), Annotation.was_cancelled.is_(False)
    ):
        refs.setdefault(annotation.task_id, annotation.result or [])
    generations = {g.id: g for g in db.query(Generation).filter(
        Generation.id.in_([g for _t, g, _done in plan.gen_cells]))}
    annotations = {a.id: a for a in db.query(Annotation).filter(
        Annotation.id.in_([a for _t, a, _done in plan.ann_cells]))}
    subjects = [("model", tid, generations[gid]) for tid, gid, _done in plan.gen_cells]
    subjects += [("human", tid, annotations[aid]) for tid, aid, _done in plan.ann_cells]
    return freeze_corpora(collect_corpora(configs, subjects, data, refs), configs)


def load_run_corpora(db, evaluation_id, configs):
    if not any(config.get("metric") == "moverscore" for config in configs):
        return {}
    from models import EvaluationRun

    metadata = db.query(EvaluationRun.eval_metadata).filter(EvaluationRun.id == evaluation_id).scalar()
    return (metadata or {}).get(MOVERSCORE_CORPORA_KEY, {})


def install_cell_corpus(evaluator, config, field_key, corpora, reference, prediction):
    if config.get("metric") != "moverscore":
        return
    if not str(reference or "").strip() or not str(prediction or "").strip():
        raise ValueError("MoverScore requires non-empty reference and prediction text")
    config_id, _prediction_field, reference_field = field_key.split("|", 2)
    context = corpora.get(corpus_key(config_id, reference_field))
    if context is None:
        raise ValueError("MoverScore requires its frozen batch IDF corpus; start a new batch evaluation.")
    if "error" in context:
        raise ValueError(f"MoverScore IDF corpus could not be built: {context['error']}")
    params = {**(config.get("metric_parameters") or {}), "idf_context": context}
    evaluator.metric_parameters[field_key] = {"moverscore": params}
