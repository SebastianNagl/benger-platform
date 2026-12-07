"""Exercise saved controls through both scoring routes and the real backends.

Model execution is an external boundary: fixed vectors and native responses
let us verify forwarding, default score preservation and unsupported-setting
errors without downloading weights. Transport and pooled ONNX scoring run
their real implementations against independently worked numeric fixtures.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from ml_evaluation import sample_evaluator as se
from ml_evaluation.backends.emd_backend import POTEMDBackend
from ml_evaluation.backends.word_mover_legacy import LegacyWordMoverComputer
from ml_evaluation.backends.onnx_backend import ONNXBERTScoreBackend
from ml_evaluation.backends.torch_backend import TorchBERTScoreBackend

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "semantic_parameters.json").read_text()
)


class FixtureEmbeddings:
    def encode(self, texts):
        return np.array([FIXTURE["embeddings"][text] for text in texts], dtype=float)


@pytest.fixture
def evaluator(monkeypatch):
    monkeypatch.setattr(se, "_load_heavy", lambda: None)
    return se.SampleEvaluator("saved-semantic-parameters", {})


def compute(evaluator, route, metric, reference, prediction, parameters):
    if route == "registry":
        return evaluator._compute_metric_with_details(
            metric, reference, prediction, "text", parameters
        )["value"]
    return evaluator._compute_semantic_metric(metric, reference, prediction, parameters)


@pytest.fixture
def native_score(monkeypatch):
    calls = []

    def score(candidates, references, **kwargs):
        calls.append((candidates, references, kwargs))
        response = FIXTURE["bertscore"]["native_response"]
        return tuple(np.array(response[key]) for key in ("precision", "recall", "f1"))

    monkeypatch.setattr(se, "IS_ARM64", False)
    monkeypatch.setattr(se, "bert_score_compute", score)
    return score, calls


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("parameters", [None, {}, {"lang": "de"}])
def test_native_bertscore_defaults(evaluator, native_score, route, parameters):
    case = FIXTURE["bertscore"]
    result = compute(
        evaluator, route, "bertscore", case["reference"], case["prediction"], parameters
    )
    assert result == case["native_score"]
    assert native_score[1] == [
        ([case["prediction"]], [case["reference"]],
         {"lang": "de", "rescale_with_baseline": True, "verbose": False})
    ]


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize(
    "controls",
    [{"model_type": "bert-base-multilingual-cased"}, {"num_layers": 8},
     {"model_type": "bert-base-multilingual-cased", "num_layers": 8}],
)
def test_native_bertscore_forwards_saved_controls(evaluator, native_score, route, controls):
    case = FIXTURE["bertscore"]
    result = compute(
        evaluator, route, "bertscore", case["reference"], case["prediction"],
        {"lang": "fr", **controls},
    )
    assert result == case["native_score"]
    assert native_score[1] == [
        ([case["prediction"]], [case["reference"]],
         {"lang": "fr", "rescale_with_baseline": True, "verbose": False, **controls})
    ]


@pytest.mark.parametrize("controls", [{}, {"model_type": "bert-base-cased", "num_layers": 7}])
def test_torch_backend_preserves_defaults_and_forwards_controls(native_score, monkeypatch, controls):
    # Native backend is also selectable on ARM when ONNX is unavailable.
    import bert_score

    monkeypatch.setattr(bert_score, "score", native_score[0])
    actual = TorchBERTScoreBackend().compute(
        ["answer"], ["reference"], lang="de", **controls
    )
    assert actual == (0.11, 0.22, 0.73)
    assert native_score[1] == [
        (["answer"], ["reference"],
         {"lang": "de", "verbose": False, **controls})
    ]


@pytest.fixture
def onnx_selector(monkeypatch):
    backend = ONNXBERTScoreBackend()
    backend._embedding_backend = FixtureEmbeddings()
    monkeypatch.setattr(se, "IS_ARM64", True)
    monkeypatch.setattr(
        se, "_get_backend_selector", lambda: SimpleNamespace(get_bertscore_backend=lambda: backend)
    )
    return backend


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("parameters", [None, {}, {"lang": "de"}])
def test_onnx_bertscore_defaults(evaluator, onnx_selector, route, parameters):
    case = FIXTURE["bertscore"]
    assert compute(
        evaluator, route, "bertscore", case["reference"], case["prediction"], parameters
    ) == pytest.approx(case["onnx_score"])


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("controls", [{"model_type": "bert-base-cased"}, {"num_layers": 7}])
def test_onnx_rejects_saved_controls_before_loading(
    evaluator, onnx_selector, monkeypatch, route, controls
):
    def unexpected_load():
        pytest.fail("Unsupported ONNX controls must fail before loading a model")

    monkeypatch.setattr(onnx_selector, "_get_embedding_backend", unexpected_load)
    with pytest.raises(ValueError, match="ONNX BERTScore.*model or layer controls"):
        compute(evaluator, route, "bertscore", "reference", "candidate", controls)


@pytest.fixture
def moverscore_selector(monkeypatch):
    computer = LegacyWordMoverComputer()
    computer._embedding_backend = FixtureEmbeddings()
    computer._emd_backend = POTEMDBackend()
    monkeypatch.setattr(
        se, "_get_backend_selector", lambda: SimpleNamespace(get_legacy_word_mover_computer=lambda: computer)
    )
    return computer


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("parameters", [None, {}, {"n_gram": 1, "remove_subwords": True}])
@pytest.mark.parametrize("case", FIXTURE["moverscore"])
def test_moverscore_defaults(evaluator, moverscore_selector, route, parameters, case):
    assert compute(
        evaluator, route, "word_mover_legacy", case["reference"], case["prediction"], parameters
    ) == pytest.approx(case["score"], abs=1e-8)


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("parameters", [{"n_gram": 2}, {"remove_subwords": False}])
def test_moverscore_rejects_saved_controls_before_loading(
    evaluator, moverscore_selector, monkeypatch, route, parameters
):
    def unexpected_load():
        pytest.fail("Unsupported MoverScore controls must fail before loading a model")

    monkeypatch.setattr(moverscore_selector, "_get_embedding_backend", unexpected_load)
    with pytest.raises(ValueError, match="supports only n_gram=1 and remove_subwords=True"):
        compute(evaluator, route, "word_mover_legacy", "reference", "candidate", parameters)
