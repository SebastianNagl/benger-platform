"""Corpus membership follows the same field-resolution contract as cells."""

from types import SimpleNamespace

from evaluation.moverscore_corpus import collect_pairs, corpus_key


def result(field, text):
    return [{"from_name": field, "type": "textarea", "value": {"text": [text]}}]


def test_model_and_human_corpora_keep_systems_and_fields_separate():
    configs = [{"id": "legal", "metric": "moverscore", "prediction_fields": ["model:answer", "human:answer"],
                "reference_fields": ["task.solution"]}]
    subjects = [
        ("model", "rent", "model:first", SimpleNamespace(parsed_annotation=result("answer", "The tenant paid."), response_content="raw first")),
        ("model", "rent", "model:second", SimpleNamespace(parsed_annotation=[], response_content="raw second")),
        ("human", "rent", "human:reader", SimpleNamespace(result=result("answer", "A rent claim."))),
    ]
    groups = collect_pairs(configs, subjects, {"rent": {"solution": "The rent was paid."}}, {})
    assert groups == {
        corpus_key("legal", "model:answer", "task.solution", "model:first"): [("The rent was paid.", "The tenant paid.")],
        corpus_key("legal", "model:answer", "task.solution", "model:second"): [("The rent was paid.", "raw second")],
        corpus_key("legal", "human:answer", "task.solution", "human:reader"): [("The rent was paid.", "A rent claim.")],
    }


def test_bulk_selectors_and_annotation_reference_fallback():
    configs = [
        {"id": "generation", "metric": "moverscore", "prediction_fields": ["__all_model__"], "reference_fields": ["solution"]},
        {"id": "annotation", "metric": "moverscore", "prediction_fields": ["__all_human__"], "reference_fields": ["task.solution"]},
    ]
    groups = collect_pairs(configs, [
        ("model", "task", "model:system", SimpleNamespace(response_content="full answer", parsed_annotation=[])),
        ("human", "task", "human:reader", SimpleNamespace(result=result("answer", "human answer"))),
    ], {"task": {"solution": "task reference"}}, {"task": result("solution", "annotated reference")})
    assert groups == {
        corpus_key("generation", "__all_model__", "solution", "model:system"): [("annotated reference", "full answer")],
        corpus_key("annotation", "human:answer", "task.solution", "human:reader"): [("task reference", "human answer")],
    }


def test_missing_or_blank_values_do_not_enter_the_corpus():
    config = {"id": "legal", "metric": "moverscore", "prediction_fields": ["__all_model__"], "reference_fields": ["task.solution"]}
    subject = SimpleNamespace(response_content="  ", parsed_annotation=[])
    assert not collect_pairs([config], [("model", "task", "model:system", subject)], {"task": {"solution": "reference"}}, {})
