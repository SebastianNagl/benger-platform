"""Corpus membership follows the same field-resolution contract as cells.

Like the original batch call ``word_mover_score(refs, hyps, idf(refs),
idf(hyps))``, one run fits one reference and one hypothesis IDF: every task
reference once, and every answer of every model and annotator.
"""

import json
from math import log
from types import SimpleNamespace

import pytest
from evaluation.moverscore_corpus import (
    collect_corpora,
    corpus_key,
    freeze_corpora,
    install_cell_corpus,
)
from ml_evaluation import sample_evaluator as se


def result(field, text):
    return [{"from_name": field, "type": "textarea", "value": {"text": [text]}}]


def test_models_and_annotators_share_one_run_corpus():
    configs = [{"id": "legal", "metric": "moverscore", "prediction_fields": ["model:answer", "human:answer"],
                "reference_fields": ["task.solution"]}]
    subjects = [
        ("model", "rent", SimpleNamespace(parsed_annotation=result("answer", "The tenant paid."), response_content="raw first")),
        ("model", "rent", SimpleNamespace(parsed_annotation=[], response_content="raw second")),
        ("human", "rent", SimpleNamespace(result=result("answer", "A rent claim."))),
        ("human", "sale", SimpleNamespace(result=result("answer", "A sale."))),
    ]
    tasks = {"rent": {"solution": "The rent was paid."}, "sale": {"solution": "The goods were sold."}}
    assert collect_corpora(configs, subjects, tasks, {}) == {
        corpus_key("legal", "task.solution"): {
            "references": ["The rent was paid.", "The goods were sold."],
            "hypotheses": ["The tenant paid.", "raw second", "A rent claim.", "A sale."],
        },
    }


def test_bulk_selectors_and_annotation_reference_fallback():
    configs = [
        {"id": "generation", "metric": "moverscore", "prediction_fields": ["__all_model__"], "reference_fields": ["solution"]},
        {"id": "annotation", "metric": "moverscore", "prediction_fields": ["__all_human__"], "reference_fields": ["task.solution"]},
    ]
    corpora = collect_corpora(configs, [
        ("model", "task", SimpleNamespace(response_content="full answer", parsed_annotation=[])),
        ("human", "task", SimpleNamespace(result=result("answer", "human answer"))),
    ], {"task": {"solution": "task reference"}}, {"task": result("solution", "annotated reference")})
    assert corpora == {
        corpus_key("generation", "solution"): {"references": ["annotated reference"], "hypotheses": ["full answer"]},
        corpus_key("annotation", "task.solution"): {"references": ["task reference"], "hypotheses": ["human answer"]},
    }


def test_missing_or_blank_values_do_not_enter_the_corpus():
    config = {"id": "legal", "metric": "moverscore", "prediction_fields": ["__all_model__"], "reference_fields": ["task.solution"]}
    subject = SimpleNamespace(response_content="  ", parsed_annotation=[])
    assert not collect_corpora([config], [("model", "task", subject)], {"task": {"solution": "reference"}}, {})


class WordTokenizer:
    """IDF over whitespace tokens: log((N + 1) / (df + 1)), as upstream."""
    model_name, revision, checkpoint_sha256 = "fixture", "r1", None

    def get_idf_dict(self, texts):
        documents = [set(text.split()) for text in texts]
        return {token: log((len(texts) + 1) / (sum(token in d for d in documents) + 1))
                for token in set().union(*documents)}


def test_a_single_answer_gets_positive_idf_from_the_pooled_run(monkeypatch):
    """Regression: an annotator who answered one task used to get a corpus of
    one document, where every token's IDF is log(2/2) = 0 and the cell fails."""
    computer = WordTokenizer()
    monkeypatch.setattr(se, "_get_backend_selector", lambda: SimpleNamespace(get_moverscore_computer=lambda: computer))
    configs = [{"id": "exam", "metric": "moverscore", "prediction_fields": ["human:answer"],
                "reference_fields": ["task.solution"]}]
    subjects = [("human", "one", SimpleNamespace(result=result("answer", "contract void"))),
                ("human", "two", SimpleNamespace(result=result("answer", "tenant pays")))]
    tasks = {"one": {"solution": "contract void"}, "two": {"solution": "tenant pays rent"}}
    frozen = freeze_corpora(collect_corpora(configs, subjects, tasks, {}), configs)
    context = frozen[corpus_key("exam", "task.solution")]
    assert context["hypothesis"]["documents"] == 2
    assert context["hypothesis"]["weights"]["contract"] == pytest.approx(log(3 / 2))
    assert context["reference"]["weights"]["rent"] == pytest.approx(log(3 / 2))


def test_a_config_whose_model_fails_fails_only_its_own_cells(monkeypatch):
    def computer(model_name=None, revision=None):
        if model_name == "not-bert":
            raise ValueError("MoverScore supports BERT checkpoints only")
        return WordTokenizer()

    monkeypatch.setattr(se, "_get_backend_selector", lambda: SimpleNamespace(get_moverscore_computer=computer))
    broken = {"id": "broken", "metric": "moverscore", "metric_parameters": {"model_name": "not-bert"}}
    working = {"id": "working", "metric": "moverscore"}
    corpus = {"references": ["a b", "c d"], "hypotheses": ["a c", "b d"]}
    frozen = json.loads(json.dumps(freeze_corpora(
        {corpus_key("broken", "task.r"): corpus, corpus_key("working", "task.r"): corpus}, [broken, working])))
    evaluator = SimpleNamespace(metric_parameters={})
    install_cell_corpus(evaluator, working, "working|model:a|task.r", frozen, "a b", "a c")
    assert evaluator.metric_parameters["working|model:a|task.r"]["moverscore"]["idf_context"]["hypothesis"]["documents"] == 2
    with pytest.raises(ValueError, match="could not be built: MoverScore supports BERT checkpoints only"):
        install_cell_corpus(evaluator, broken, "broken|model:a|task.r", frozen, "a b", "a c")


@pytest.mark.parametrize("reference, prediction", [("  ", "answer"), ("reference", ""), (None, "answer")])
def test_blank_cell_text_is_reported_as_such_not_as_a_missing_corpus(reference, prediction):
    config = {"id": "legal", "metric": "moverscore"}
    with pytest.raises(ValueError, match="non-empty reference and prediction"):
        install_cell_corpus(SimpleNamespace(metric_parameters={}), config, "legal|model:a|task.r", {},
                            reference, prediction)


def test_other_metrics_load_no_corpus():
    evaluator = SimpleNamespace(metric_parameters={})
    install_cell_corpus(evaluator, {"id": "b", "metric": "bleu"}, "b|model:a|task.r", {}, "", "")
    assert evaluator.metric_parameters == {}
