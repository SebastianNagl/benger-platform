"""Exercise saved controls through both scoring routes and the real backends.

Model execution is an external boundary: a fake ``bert_score.BERTScorer``
lets us verify forwarding, default score preservation and unsupported-setting
errors without downloading weights. The reference and prediction are cased German: they must reach the
models as stored.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from ml_evaluation import sample_evaluator as se
from ml_evaluation.backends import bertscore_impl

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "semantic_parameters.json").read_text()
)




@pytest.fixture
def evaluator():
    return se.SampleEvaluator("saved-semantic-parameters", {})


def compute(evaluator, route, metric, reference, prediction, parameters):
    if route == "registry":
        return evaluator._compute_metric_with_details(
            metric, reference, prediction, "text", parameters
        )["value"]
    return evaluator._compute_semantic_metric(metric, reference, prediction, parameters)


class FakeTokenizer:
    model_max_length = 512

    def encode(self, text, add_special_tokens=True, truncation=False):
        return [101] + [7] * len(text.split()) + [102]

    def build_inputs_with_special_tokens(self, ids):
        return [101, *ids, 102]


@pytest.fixture
def native_scorer(monkeypatch):
    """A fake ``bert_score.BERTScorer``: records the constructor options and
    the scored text and answers the fixture's (P, R, F1)."""
    import bert_score

    built, scored = [], []

    class Scorer:
        def __init__(self, **kwargs):
            built.append(kwargs)
            self._tokenizer = FakeTokenizer()
            self.hash = "fixture-hash"

        def score(self, candidates, references, verbose=False):
            scored.append((candidates, references))
            response = FIXTURE["bertscore"]["native_response"]
            return tuple(np.array(response[key]) for key in ("precision", "recall", "f1"))

    monkeypatch.setattr(bert_score, "BERTScorer", Scorer)
    monkeypatch.setattr(bertscore_impl, "_scorers", {})
    monkeypatch.setattr(bertscore_impl, "_onnx_preferred", lambda: False)
    return built, scored


DEFAULT_OPTIONS = {
    "model_type": "bert-base-multilingual-cased",
    "num_layers": 9,
    "lang": "de",
    "rescale_with_baseline": True,
    "idf": False,
    "device": "cpu",
}


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize("parameters", [None, {}, {"lang": "de"}])
def test_native_bertscore_defaults(evaluator, native_scorer, route, parameters):
    """The defaults are explicit: multilingual cased BERT, layer 9, German
    baseline, no IDF. The cased text reaches the scorer unchanged."""
    case = FIXTURE["bertscore"]
    result = compute(
        evaluator, route, "bertscore", case["reference"], case["prediction"], parameters
    )
    assert result == case["native_score"]
    built, scored = native_scorer
    assert built == [DEFAULT_OPTIONS]
    assert scored == [([case["prediction"]], [case["reference"]])]


@pytest.mark.parametrize("route", ["scalar", "registry"])
@pytest.mark.parametrize(
    "controls, options",
    [
        ({"num_layers": 8}, {"num_layers": 8}),
        # Another model takes bert_score's own layer for it.
        ({"model_type": "roberta-large"}, {"model_type": "roberta-large", "num_layers": 17}),
        # Scores are always rescaled, so every stored BERTScore shares one
        # scale; a saved rescale_with_baseline changes nothing.
        ({"rescale_with_baseline": False}, {}),
        ({"lang": "fr"}, {"lang": "fr"}),
    ],
)
def test_native_bertscore_applies_saved_controls(
    evaluator, native_scorer, route, controls, options
):
    case = FIXTURE["bertscore"]
    result = compute(
        evaluator, route, "bertscore", case["reference"], case["prediction"], controls
    )
    assert result == case["native_score"]
    assert native_scorer[0] == [{**DEFAULT_OPTIONS, **options}]


def test_native_bertscore_loads_one_scorer_per_options(evaluator, native_scorer):
    """The model loads once per worker process and option set, not per sample."""
    case = FIXTURE["bertscore"]
    for _ in range(3):
        compute(evaluator, "registry", "bertscore", case["reference"], case["prediction"], {})
    compute(evaluator, "registry", "bertscore", case["reference"], case["prediction"], {"num_layers": 8})
    assert [b["num_layers"] for b in native_scorer[0]] == [9, 8]
    assert len(native_scorer[1]) == 4


def test_unknown_model_without_layer_is_refused(evaluator, native_scorer):
    with pytest.raises(ValueError, match="no default layer"):
        compute(evaluator, "registry", "bertscore", "Der Käufer", "Die Sache", {"model_type": "my/model"})
    assert native_scorer[0] == []


@pytest.mark.parametrize("route", ["scalar", "registry"])
def test_onnx_hosts_refuse_bertscore_before_loading(evaluator, monkeypatch, route):
    """ONNX has no faithful BERTScore path: a worker preferring ONNX computes
    nothing rather than substitute another score."""
    import bert_score

    def unexpected_load(**kwargs):
        pytest.fail("A refused BERTScore must not load a model")

    monkeypatch.setattr(bert_score, "BERTScorer", unexpected_load)
    monkeypatch.setattr(bertscore_impl, "_scorers", {})
    monkeypatch.setattr(bertscore_impl, "_onnx_preferred", lambda: True)
    with pytest.raises(bertscore_impl.BERTScoreUnavailable, match="No substitute"):
        compute(evaluator, route, "bertscore", "Der Käufer", "Die Sache", {})


@pytest.mark.parametrize("route", ["scalar", "registry"])
def test_the_historical_word_mover_label_is_never_computed(evaluator, monkeypatch, route):
    """word_mover_legacy only labels historical results (migrations 182 and
    183): neither scoring route computes it, and no model is loaded."""

    def unexpected_selector():
        pytest.fail("A historical metric must fail before any backend is chosen")

    monkeypatch.setattr(se, "_get_backend_selector", unexpected_selector)
    with pytest.raises(ValueError, match="word_mover_legacy"):
        compute(evaluator, route, "word_mover_legacy", "reference", "candidate", {})
