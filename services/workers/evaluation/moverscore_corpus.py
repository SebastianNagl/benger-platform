"""Freeze reference/hypothesis IDF per config, field pair and evaluated system.

The snapshot lives on the run so Celery cell boundaries, missing-only retries
and later project edits cannot change the metric's corpus midway through a run.
Only IDF weights, document counts and a content hash travel to the scorer.
"""

import json
from collections import defaultdict
from hashlib import sha256

from annotation_utils import extract_all_field_values, extract_field_value
from eval_field_classification import classify_pred_fields
from metric_filters import graded_reference_fields, task_data_value


def corpus_key(config_id, prediction_field, reference_field, system):
    return json.dumps([config_id, prediction_field, reference_field, system], ensure_ascii=False)


def collect_pairs(configs, subjects, task_data, reference_annotations):
    """Resolve precisely the field values the generation/annotation cells use.

    ``subjects`` carries (side, task_id, system, subject). The subject is a
    generation or annotation object; all inputs are read-only snapshots.
    """
    groups = defaultdict(list)
    for side, task_id, system, subject in subjects:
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
                    predictions = [(field, value)]
                elif field == "__all_human__":
                    predictions = [(f"human:{name}", value) for name, value in
                                   extract_all_field_values(subject.result or []).items()
                                   if isinstance(value, str)]
                else:
                    predictions = [(field if field.startswith("human:") else f"human:{field}",
                                    extract_field_value(subject.result or [], field.removeprefix("human:")))]
                for reference_field in graded_reference_fields(config):
                    reference = None
                    if side == "model" and not reference_field.startswith("task."):
                        reference = extract_field_value(reference_annotations.get(task_id, []), reference_field)
                    if reference is None:
                        reference = task_data_value(data, reference_field)
                    for prediction_field, prediction in predictions:
                        if reference is None or prediction is None:
                            continue
                        if not str(reference).strip() or not str(prediction).strip():
                            continue
                        key = corpus_key(config["id"], prediction_field, reference_field, system)
                        groups[key].append((str(reference), str(prediction)))
    return groups


def freeze_groups(groups, configs):
    from ml_evaluation.metrics.semantic import moverscore_computer

    by_id = {config["id"]: config for config in configs}
    frozen = {}
    for key, pairs in groups.items():
        config_id = json.loads(key)[0]
        computer = moverscore_computer(by_id[config_id].get("metric_parameters") or {})
        references, hypotheses = map(list, zip(*pairs))
        def fit(texts, computer=computer):
            return {"documents": len(texts), "weights": dict(computer.get_idf_dict(texts))}
        reference, hypothesis = fit(references), fit(hypotheses)
        frozen[key] = {
            "model_name": computer.model_name, "revision": computer.revision,
            "reference": reference, "hypothesis": hypothesis,
            "checkpoint_sha256": computer.checkpoint_sha256,
            "provenance": {
                "scope": json.loads(key), "pairs": len(pairs),
                "sha256": sha256(json.dumps(pairs, ensure_ascii=False).encode()).hexdigest(),
                "weighting": "separate-reference-and-hypothesis-document-idf",
            },
        }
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
    subjects = [("model", tid, f"model:{generations[gid].model_id}", generations[gid])
                for tid, gid, _done in plan.gen_cells]
    subjects += [("human", tid, f"human:{annotations[aid].completed_by}", annotations[aid])
                 for tid, aid, _done in plan.ann_cells]
    return freeze_groups(collect_pairs(configs, subjects, data, refs), configs)


def load_run_corpora(db, evaluation_id, configs):
    if not any(config.get("metric") == "moverscore" for config in configs):
        return {}
    from models import EvaluationRun

    metadata = db.query(EvaluationRun.eval_metadata).filter(EvaluationRun.id == evaluation_id).scalar()
    return (metadata or {}).get("moverscore_corpora", {})


def install_cell_corpus(evaluator, config, field_key, system, corpora):
    if config.get("metric") != "moverscore":
        return
    config_id, prediction_field, reference_field = field_key.split("|", 2)
    key = corpus_key(config_id, prediction_field, reference_field, system)
    if key not in corpora:
        raise ValueError("MoverScore requires its frozen batch IDF corpus; start a new batch evaluation.")
    params = {**(config.get("metric_parameters") or {}), "idf_context": corpora[key]}
    evaluator.metric_parameters[field_key] = {"moverscore": params}
