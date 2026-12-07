"""Oracle regression: original complete moverscore.py, commit 0459a3b3.

Frozen BERT states replace only the external model boundary. Real IDF,
aggregation, n-grams, subword/stopword filtering and POT execute in every test.
The generator also checks both independent live BERT encoders against upstream.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from ml_evaluation import sample_evaluator as se
from ml_evaluation.backends import moverscore_impl as implementation
from ml_evaluation.backends.moverscore_impl import MoverScoreComputer

DIRECTORY = Path(__file__).parent / "moverscore_reference"
ORACLE = json.loads((DIRECTORY / "scores.json").read_text())


def frozen_computer(dataset):
    computer = MoverScoreComputer(dataset["model_name"], revision=dataset["revision"])
    computer._config = SimpleNamespace(max_position_embeddings=512)
    by_text = {text["text"]: text for text in dataset["texts"]}
    vocab = {
        token: number
        for row in dataset["texts"]
        for token, number in zip(row["tokens"], row["ids"])
    }
    computer._tokenizer = SimpleNamespace(
        pad_token_id=0,
        tokenize=lambda text: by_text[text]["tokens"][1:-1],
        convert_tokens_to_ids=lambda tokens: [vocab[token] for token in tokens],
    )
    with np.load(DIRECTORY / f'{dataset["name"]}.npz') as arrays:
        states = {
            tuple(row["ids"]): torch.tensor(arrays[f"states_{i}"])
            for i, row in enumerate(dataset["texts"])
        }

    def encode(ids, attention_mask=None, output_hidden_states=True):
        output = torch.zeros(5, len(ids), ids.shape[1], 768)
        for i, values in enumerate(ids):
            tokens = tuple(values[: int(attention_mask[i].sum())].tolist())
            output[:, i, : len(tokens)] = states[tokens]
        return SimpleNamespace(hidden_states=tuple(output))

    computer._model = encode
    return computer


@pytest.mark.parametrize(
    "dataset", ORACLE["datasets"], ids=lambda dataset: dataset["name"]
)
@pytest.mark.parametrize("case_index", range(4))
def test_original_reference_scores(dataset, case_index):
    computer = frozen_computer(dataset)
    case = dataset["cases"][case_index]
    actual = computer.compute_moverscore(
        dataset["references"],
        dataset["hypotheses"],
        n_gram=case["n_gram"],
        remove_subwords=case["remove_subwords"],
        stop_words=case["stop_words"],
    )
    assert actual == pytest.approx(case["expected"], abs=ORACLE["tolerance"])


def frozen_context(dataset, computer, monkeypatch, config_id="legal-text"):
    """The run's frozen corpus, built by the production freezer."""
    from evaluation.moverscore_corpus import corpus_key, freeze_corpora

    monkeypatch.setattr(
        se,
        "_get_backend_selector",
        lambda: SimpleNamespace(get_moverscore_computer=lambda *a: computer),
    )
    config = {
        "id": config_id,
        "metric": "moverscore",
        "metric_parameters": {
            "model_name": dataset["model_name"],
            "revision": dataset["revision"],
        },
    }
    key = corpus_key(config_id, "task.solution")
    corpus = {"references": dataset["references"], "hypotheses": dataset["hypotheses"]}
    return config, json.loads(json.dumps(freeze_corpora({key: corpus}, [config])))


@pytest.mark.parametrize(
    "dataset", ORACLE["datasets"], ids=lambda dataset: dataset["name"]
)
def test_cell_score_uses_complete_corpus_and_exposes_provenance(dataset, monkeypatch):
    computer = frozen_computer(dataset)
    monkeypatch.setattr(se, "_load_heavy", lambda: None)
    config, corpora = frozen_context(dataset, computer, monkeypatch)
    parameters = {
        **config["metric_parameters"],
        "idf_context": next(iter(corpora.values())),
    }
    evaluator = se.SampleEvaluator("reference-run", {})
    ref, hyp = dataset["references"][0], dataset["hypotheses"][0]
    scalar = evaluator._compute_semantic_metric("moverscore", ref, hyp, parameters)
    detail = evaluator._compute_metric_with_details(
        "moverscore", ref, hyp, "text", parameters
    )
    assert scalar == pytest.approx(
        dataset["cases"][0]["expected"][0], abs=ORACLE["tolerance"]
    )
    assert detail["value"] == scalar
    assert detail["details"]["model_name"] == dataset["model_name"]
    assert detail["details"]["reference_commit"] == ORACLE["reference_commit"]
    assert detail["details"]["idf_corpus"]["scope"] == ["legal-text", "task.solution"]
    assert detail["method"] == "moverscore"


def test_single_document_idf_is_an_error_not_a_perfect_score():
    dataset = ORACLE["datasets"][0]
    with pytest.raises(ValueError, match="no positive token mass"):
        frozen_computer(dataset).compute_moverscore(
            dataset["references"][:1], dataset["hypotheses"][:1]
        )


def test_text_without_content_tokens_is_not_blamed_on_the_corpus():
    """'...' keeps only [CLS]/[SEP], whose IDF is zero in every corpus."""
    tokens = ["[CLS]", ".", ".", ".", "[SEP]"]
    with pytest.raises(ValueError, match="no tokens left after removing punctuation"):
        MoverScoreComputer._ngrams(
            tokens, torch.zeros(5, 4), torch.ones(5), 1, True, ()
        )


@pytest.mark.parametrize(
    "controls", [{"n_gram": 0}, {"n_gram": True}, {"remove_subwords": "false"}]
)
def test_invalid_controls_fail_before_loading(controls):
    with pytest.raises((ValueError, TypeError)):
        MoverScoreComputer().compute_moverscore(
            ["reference"], ["hypothesis"], **controls
        )


def test_arm_rejects_contextual_metric_without_substitution(monkeypatch):
    monkeypatch.setattr(implementation, "IS_ARM64", True)
    with pytest.raises(RuntimeError, match="ARM/ONNX execution is not validated"):
        MoverScoreComputer()


def test_empty_and_mismatched_corpora():
    computer = MoverScoreComputer()
    assert computer.compute_moverscore([], []) == []
    with pytest.raises(ValueError, match="same length"):
        computer.compute_moverscore(["reference"], [])


def test_frozen_corpus_controls_serialized_cell_scores(monkeypatch):
    """Every cell of a run, of any system, scores against the run's pooled
    corpus and so reproduces the original batch call's scores."""
    from evaluation.moverscore_corpus import install_cell_corpus

    dataset = ORACLE["datasets"][1]
    computer = frozen_computer(dataset)
    config, corpora = frozen_context(dataset, computer, monkeypatch)
    evaluator = SimpleNamespace(metric_parameters={})
    for index, system_field in enumerate(
        ["model:answer", "human:answer", "model:answer"]
    ):
        field = f"legal-text|{system_field}|task.solution"
        reference, hypothesis = (
            dataset["references"][index],
            dataset["hypotheses"][index],
        )
        install_cell_corpus(evaluator, config, field, corpora, reference, hypothesis)
        params = evaluator.metric_parameters[field]["moverscore"]
        assert params["model_name"] == dataset["model_name"]
        actual = computer.compute_moverscore(
            [reference], [hypothesis], idf_context=params["idf_context"]
        )
        assert actual[0] == pytest.approx(
            dataset["cases"][0]["expected"][index], abs=ORACLE["tolerance"]
        )
    with pytest.raises(ValueError, match="frozen batch IDF corpus"):
        install_cell_corpus(
            evaluator, config, "legal-text|model:answer|task.other", corpora, "a", "b"
        )


def test_frozen_corpus_from_another_model_is_rejected(monkeypatch):
    dataset = ORACLE["datasets"][1]
    computer = frozen_computer(dataset)
    _config, corpora = frozen_context(dataset, computer, monkeypatch)
    context = next(iter(corpora.values()))
    context["model_name"] = "authors-mnli-bert"
    with pytest.raises(ValueError, match="IDF corpus model does not match"):
        computer.compute_moverscore(
            dataset["references"][:1], dataset["hypotheses"][:1], idf_context=context
        )
