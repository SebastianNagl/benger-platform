"""Mutation-kill tests for the EMBEDDING / SCORE-EXTRACTION logic of the
semantic metrics in ``ml_evaluation/sample_evaluator.py`` and
``ml_evaluation/metrics/semantic.py``.

BERTScore F1 and semantic (cosine) similarity are headline academic metrics.
A flipped operator in the cosine formula, a wrong F1 unwrap, an argument-order
swap or a mis-routed metric name would each produce a *silently wrong
published score*. We therefore MOCK the model boundary so the arithmetic is
fully deterministic, and assert the EXACT hand-computed value, the provenance
and the documented error branches. The real models run in
test_semantic_cased_metrics.py and test_semantic_factuality_metrics.py.

Cosine reminder used throughout::

    cos(a, b) = dot(a, b) / (||a|| * ||b|| + 1e-12)

The cosine is reported as computed, also when negative (no clamp).
"""

import math
import os
import sys

import numpy as np
import pytest

workers_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if workers_root not in sys.path:
    sys.path.insert(0, workers_root)

from ml_evaluation import sample_evaluator as se  # noqa: E402
from ml_evaluation.sample_evaluator import SampleEvaluator  # noqa: E402


@pytest.fixture
def ev():
    """Same construction as the sibling mutation-kill suite."""
    return SampleEvaluator(evaluation_id="mut-test", field_configs={})


class FakeEmbeddingBackend:
    """Stand-in for ``selector.get_embedding_backend(model)``: maps each input
    string to a fixed vector, so the cosine is determined by the test."""

    backend_id = "fake"

    def __init__(self, vec_for, max_len=128):
        self.vec_for = vec_for
        self.max_len = max_len
        self.calls = []

    def encode(self, texts):
        self.calls.append(list(texts))
        return np.array([self.vec_for[t] for t in texts])

    def max_seq_length(self):
        return self.max_len

    def token_count(self, text):
        return len(text.split()) + 2


class FakeSelector:
    def __init__(self, backend):
        self.backend = backend
        self.models = []

    def get_embedding_backend(self, model_name=None):
        self.models.append(model_name)
        return self.backend


def _wire(monkeypatch, vec_for, **kw):
    backend = FakeEmbeddingBackend(vec_for, **kw)
    selector = FakeSelector(backend)
    monkeypatch.setattr(se, "_get_backend_selector", lambda: selector)
    return backend, selector


# ===========================================================================
# semantic similarity — COSINE MATH
# ===========================================================================


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ([1.0, 0.0, 0.0], [1.0, 0.0, 0.0], 1.0),
        ([1.0, 0.0], [0.0, 1.0], 0.0),
        ([1.0, 0.0], [1.0, 1.0], 1 / math.sqrt(2)),
        ([3.0, 4.0], [6.0, 8.0], 1.0),  # scale invariant
        ([1.0, 0.0], [-1.0, 0.0], -1.0),  # reported as computed, not clamped
    ],
)
def test_semantic_similarity_cosine(ev, monkeypatch, a, b, expected):
    _wire(monkeypatch, {"Ref": np.array(a), "Pred": np.array(b)})
    result = ev._semantic_similarity_with_details("Ref", "Pred", {})
    assert result["value"] == pytest.approx(expected, abs=1e-9)
    assert ev._compute_semantic_metric("semantic_similarity", "Ref", "Pred") == pytest.approx(
        expected, abs=1e-9
    )


def test_semantic_similarity_encodes_reference_then_prediction_once(ev, monkeypatch):
    backend, _ = _wire(monkeypatch, {"Der Käufer": np.array([1.0, 0.0]), "Die Sache": np.array([0.0, 1.0])})
    ev._semantic_similarity_with_details("Der Käufer", "Die Sache", {})
    assert backend.calls == [["Der Käufer", "Die Sache"]]


def test_semantic_similarity_model_parameter_selects_the_backend(ev, monkeypatch):
    _, selector = _wire(monkeypatch, {"a b": np.array([1.0]), "c d": np.array([1.0])})
    result = ev._semantic_similarity_with_details("a b", "c d", {"model": "my-sbert"})
    assert selector.models == ["my-sbert"]
    assert result["details"]["model"] == "my-sbert"


def test_semantic_similarity_default_model_is_recorded(ev, monkeypatch):
    _, selector = _wire(monkeypatch, {"a b": np.array([1.0]), "c d": np.array([1.0])})
    result = ev._semantic_similarity_with_details("a b", "c d", {})
    assert selector.models == ["paraphrase-multilingual-MiniLM-L12-v2"]
    assert result["details"]["model"] == "paraphrase-multilingual-MiniLM-L12-v2"
    assert result["details"]["backend"] == "fake"
    assert "host_arch" in result["details"]


@pytest.mark.parametrize(
    "words, truncated",
    [(3, False), (4, False), (5, True)],  # token_count = words + 2, limit 6
)
def test_semantic_similarity_truncation_flag(ev, monkeypatch, words, truncated):
    """``truncated`` is True exactly when a text has more tokens than the
    model reads (max_seq_length)."""
    long = " ".join(["Wort"] * words)
    _wire(monkeypatch, {"kurz": np.array([1.0]), long: np.array([1.0])}, max_len=6)
    details = ev._semantic_similarity_with_details("kurz", long, {})["details"]
    assert details["max_seq_length"] == 6
    assert details["prediction_tokens"] == words + 2
    assert details["truncated"] is truncated


# ===========================================================================
# BERTScore — F1 extraction from the shared module
# ===========================================================================


def test_bertscore_value_is_the_f1_of_the_module(ev, monkeypatch):
    from ml_evaluation.backends import bertscore_impl

    calls = []

    def fake_compute(reference, candidate, parameters):
        calls.append((reference, candidate, parameters))
        return {"value": 0.42, "details": {"precision": 0.4, "recall": 0.44, "f1": 0.42}}

    monkeypatch.setattr(bertscore_impl, "compute", fake_compute)
    result = ev._bertscore_with_details("Der Käufer", "Die Käuferin", {"lang": "de"})
    assert result["value"] == pytest.approx(0.42)
    assert result["method"] == "bertscore"
    assert result["details"]["precision"] == 0.4
    assert "host_arch" in result["details"]
    # reference first, candidate second, the stored text unchanged
    assert calls == [("Der Käufer", "Die Käuferin", {"lang": "de"})]
    assert ev._compute_semantic_metric("bertscore", "Der Käufer", "Die Käuferin") == pytest.approx(0.42)


def test_compute_semantic_metric_unknown_raises_valueerror(ev):
    """An unrouted metric name hits the final ``raise ValueError``.
    Kills a mutant that silently returns instead of raising — which would let an
    unsupported metric publish a bogus 0.0/None.
    """
    with pytest.raises(ValueError, match="Unknown semantic metric"):
        ev._compute_semantic_metric("not_a_real_metric", "gt", "pred")


def test_compute_semantic_metric_moverscore_empty_gt_raises(ev):
    """metric='moverscore' with empty/blank gt -> ValueError BEFORE any backend
    is touched. Pins the input-guard branch (non-empty gt required). No model
    download occurs because the guard short-circuits.
    """
    with pytest.raises(ValueError, match="non-empty ground truth"):
        ev._compute_semantic_metric("moverscore", "   ", "some prediction")


def test_compute_semantic_metric_moverscore_empty_pred_raises(ev):
    """Blank pred -> the prediction-side guard fires."""
    with pytest.raises(ValueError, match="non-empty prediction"):
        ev._compute_semantic_metric("moverscore", "some ground truth", "   ")


def test_compute_semantic_metric_moverscore_too_short_raises(ev):
    """gt/pred shorter than 3 chars -> the length guard fires (still no backend).
    'ab' is non-empty but len 2 < 3.
    """
    with pytest.raises(ValueError, match="longer than 3 characters"):
        ev._compute_semantic_metric("moverscore", "ab", "cd")


def test_compute_semantic_metric_moverscore_extracts_first_score(ev, monkeypatch):
    """metric='moverscore', valid inputs: ``computer.compute_moverscore`` returns
    [0.55, 0.99] -> the source returns ``float(scores[0])`` = 0.55.

    Kills a mutant that indexes the wrong element or averages. Also asserts the
    n_gram / remove_subwords defaults (1 / True) are forwarded.
    """

    captured = {}

    class _Computer:
        def compute_moverscore(self, gts, preds, n_gram=None, remove_subwords=None):
            captured.update(
                gts=gts, preds=preds, n_gram=n_gram, remove_subwords=remove_subwords
            )
            return [0.55, 0.99]

    class _Sel:
        def get_moverscore_computer(self):
            return _Computer()

    monkeypatch.setattr(se, "_get_backend_selector", lambda: _Sel())

    val = ev._compute_semantic_metric("moverscore", "ground truth text", "prediction text")
    assert val == pytest.approx(0.55)  # scores[0], not scores[1]/mean
    assert captured["n_gram"] == 1  # default
    assert captured["remove_subwords"] is True  # default
    # source passes ([gt], [pred]) in that order to compute_moverscore:
    assert captured["gts"] == ["ground truth text"]
    assert captured["preds"] == ["prediction text"]


def test_compute_semantic_metric_moverscore_empty_scores_returns_zero(ev, monkeypatch):
    """If the computer returns an empty list, the source's
    ``float(scores[0]) if scores else 0.0`` falls to 0.0.
    Kills a mutant that drops the ``if scores`` guard (which would IndexError).
    """

    class _Computer:
        def compute_moverscore(self, gts, preds, n_gram=None, remove_subwords=None):
            return []

    class _Sel:
        def get_moverscore_computer(self):
            return _Computer()

    monkeypatch.setattr(se, "_get_backend_selector", lambda: _Sel())
    val = ev._compute_semantic_metric("moverscore", "ground truth", "prediction")
    assert val == 0.0
