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
    vocab = {token: number for row in dataset["texts"] for token, number in zip(row["tokens"], row["ids"])}
    computer._tokenizer = SimpleNamespace(
        pad_token_id=0,
        tokenize=lambda text: by_text[text]["tokens"][1:-1],
        convert_tokens_to_ids=lambda tokens: [vocab[token] for token in tokens],
    )
    with np.load(DIRECTORY / f'{dataset["name"]}.npz') as arrays:
        states = {tuple(row["ids"]): torch.tensor(arrays[f"states_{i}"])
                  for i, row in enumerate(dataset["texts"])}

    def encode(ids, attention_mask=None, output_hidden_states=True):
        output = torch.zeros(5, len(ids), ids.shape[1], 768)
        for i, values in enumerate(ids):
            tokens = tuple(values[:int(attention_mask[i].sum())].tolist())
            output[:, i, :len(tokens)] = states[tokens]
        return SimpleNamespace(hidden_states=tuple(output))

    computer._model = encode
    return computer


@pytest.mark.parametrize("dataset", ORACLE["datasets"], ids=lambda dataset: dataset["name"])
@pytest.mark.parametrize("case_index", range(4))
def test_original_reference_scores(dataset, case_index):
    computer = frozen_computer(dataset)
    case = dataset["cases"][case_index]
    actual = computer.compute_moverscore(dataset["references"], dataset["hypotheses"],
        n_gram=case["n_gram"], remove_subwords=case["remove_subwords"], stop_words=case["stop_words"])
    assert actual == pytest.approx(case["expected"], abs=ORACLE["tolerance"])


@pytest.mark.parametrize("dataset", ORACLE["datasets"], ids=lambda dataset: dataset["name"])
def test_cell_score_uses_complete_corpus_and_exposes_provenance(dataset, monkeypatch):
    computer = frozen_computer(dataset)
    monkeypatch.setattr(se, "_load_heavy", lambda: None)
    monkeypatch.setattr(se, "_get_backend_selector", lambda: SimpleNamespace(get_moverscore_computer=lambda *a: computer))
    evaluator = se.SampleEvaluator("reference-run", {})
    parameters = {"model_name": dataset["model_name"], "revision": dataset["revision"],
                  "idf_reference_texts": dataset["references"], "idf_hypothesis_texts": dataset["hypotheses"]}
    ref, hyp = dataset["references"][0], dataset["hypotheses"][0]
    scalar = evaluator._compute_semantic_metric("moverscore", ref, hyp, parameters)
    detail = evaluator._compute_metric_with_details("moverscore", ref, hyp, "text", parameters)
    assert scalar == pytest.approx(dataset["cases"][0]["expected"][0], abs=ORACLE["tolerance"])
    assert detail["value"] == scalar
    assert detail["details"]["model_name"] == dataset["model_name"]
    assert detail["details"]["reference_commit"] == ORACLE["reference_commit"]
    assert detail["method"] == "moverscore"


def test_single_document_idf_is_an_error_not_a_perfect_score():
    dataset = ORACLE["datasets"][0]
    with pytest.raises(ValueError, match="no positive token mass"):
        frozen_computer(dataset).compute_moverscore(dataset["references"][:1], dataset["hypotheses"][:1])


@pytest.mark.parametrize("controls", [{"n_gram": 0}, {"n_gram": True}, {"remove_subwords": "false"}])
def test_invalid_controls_fail_before_loading(controls):
    with pytest.raises((ValueError, TypeError)):
        MoverScoreComputer().compute_moverscore(["reference"], ["hypothesis"], **controls)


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
    from evaluation.moverscore_corpus import (
        corpus_key,
        freeze_groups,
        install_cell_corpus,
    )
    dataset = ORACLE["datasets"][1]
    computer = frozen_computer(dataset)
    monkeypatch.setattr(se, "_get_backend_selector", lambda: SimpleNamespace(get_moverscore_computer=lambda: computer))
    config = {"id": "legal-text", "metric": "moverscore"}
    key = corpus_key(config["id"], "model:answer", "task.solution", "model:system")
    context = json.loads(json.dumps(freeze_groups({key: list(zip(dataset["references"], dataset["hypotheses"]))}, [config])))
    evaluator = SimpleNamespace(metric_parameters={})
    field = "legal-text|model:answer|task.solution"
    install_cell_corpus(evaluator, config, field, "model:system", context)
    params = evaluator.metric_parameters[field]["moverscore"]
    actual = computer.compute_moverscore(dataset["references"][:1], dataset["hypotheses"][:1], **params)
    assert actual[0] == pytest.approx(dataset["cases"][0]["expected"][0], abs=ORACLE["tolerance"])
    with pytest.raises(ValueError, match="frozen batch IDF corpus"):
        install_cell_corpus(evaluator, config, field, "model:another-system", context)


def test_frozen_corpus_from_another_model_is_rejected(monkeypatch):
    from evaluation.moverscore_corpus import corpus_key, freeze_groups
    dataset = ORACLE["datasets"][1]
    computer = frozen_computer(dataset)
    monkeypatch.setattr(se, "_get_backend_selector", lambda: SimpleNamespace(get_moverscore_computer=lambda: computer))
    config = {"id": "legal-text", "metric": "moverscore"}
    key = corpus_key(config["id"], "model:answer", "task.solution", "model:system")
    context = freeze_groups({key: list(zip(dataset["references"], dataset["hypotheses"]))}, [config])[key]
    context["model_name"] = "authors-mnli-bert"
    with pytest.raises(ValueError, match="IDF corpus model does not match"):
        computer.compute_moverscore(dataset["references"][:1], dataset["hypotheses"][:1], idf_context=context)
