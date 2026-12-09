"""Neural-metric ORCHESTRATION mutation-kill tests for
``ml_evaluation/sample_evaluator.py``.

MoverScore is a headline academic-benchmark number. We cannot unit-test the
underlying ML model, but the VALIDATION logic *around* the backend is fully
deterministic and is exactly where a silent off-by-one turns into a wrong
published score. Every test here MOCKS the backend to fixed values and
asserts the EXACT orchestration output.

  _moverscore_with_details— the three input-validation RAISES (empty gt, empty
                            pred, <3 chars), the ``if not scores`` empty-backend
                            branch (value 0.0 + error + backend_returned_scores
                            False) vs. the score passthrough ``float(scores[0])``.

FactCC, SummaC-ZS, QAGS and Coherence have their own reference tests
(tests/test_factuality_metrics.py).
"""

import os
import sys
from unittest.mock import patch

import pytest

workers_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if workers_root not in sys.path:
    sys.path.insert(0, workers_root)

from ml_evaluation.sample_evaluator import SampleEvaluator  # noqa: E402


@pytest.fixture
def ev():
    return SampleEvaluator(evaluation_id="mut-test", field_configs={})



# ---------------------------------------------------------------------------
# Backend fake for _moverscore_with_details.
# The metric resolves its backend through the module-level
# `_get_backend_selector()`; patching that one function swaps the whole chain.
# ---------------------------------------------------------------------------


class _FakeSelector:
    def __init__(self, moverscore_computer=None):
        self._moverscore_computer = moverscore_computer

    def get_moverscore_computer(self):
        return self._moverscore_computer


class _FakeMoverScoreComputer:
    """Returns a fixed `scores` list, ignoring inputs."""

    def __init__(self, scores):
        self._scores = scores
        self.calls = []

    def compute_moverscore(self, refs, preds, n_gram=1, remove_subwords=True):
        self.calls.append((refs, preds, n_gram, remove_subwords))
        return list(self._scores)


def _patch_selector(selector):
    """Patch the module-level _get_backend_selector to yield `selector`."""
    return patch(
        "ml_evaluation.sample_evaluator._get_backend_selector",
        return_value=selector,
    )


# ===========================================================================
# _moverscore_with_details
#   Input validation RAISES before the backend is touched; otherwise
#   value = float(scores[0]) on a non-empty backend result, else the
#   explicit empty-output branch (value 0.0, error set, flag False).
# ===========================================================================


def test_moverscore_empty_gt_raises(ev):
    """Blank ground truth -> ValueError('non-empty ground truth') BEFORE the
    backend is consulted. Kills a mutant that drops the gt-empty guard."""
    sel = _FakeSelector(moverscore_computer=_FakeMoverScoreComputer([0.9]))
    with _patch_selector(sel):
        with pytest.raises(ValueError, match="non-empty ground truth"):
            ev._moverscore_with_details("   ", "valid prediction text", {})


def test_moverscore_empty_pred_raises(ev):
    """Blank prediction -> ValueError('non-empty prediction'). Kills the
    pred-empty guard removal."""
    sel = _FakeSelector(moverscore_computer=_FakeMoverScoreComputer([0.9]))
    with _patch_selector(sel):
        with pytest.raises(ValueError, match="non-empty prediction"):
            ev._moverscore_with_details("valid ground truth text", "", {})


def test_moverscore_too_short_text_raises(ev):
    """gt 'ab' has len 2 (< 3) after strip -> ValueError('3 characters').
    Kills the `< 3` boundary on the length check."""
    sel = _FakeSelector(moverscore_computer=_FakeMoverScoreComputer([0.9]))
    with _patch_selector(sel):
        with pytest.raises(ValueError, match="3 characters"):
            ev._moverscore_with_details("ab", "valid prediction text", {})


def test_moverscore_three_chars_is_allowed(ev):
    """len == 3 passes the `< 3` guard (boundary is exclusive). 'abc' (3) is
    accepted and the backend score flows through. Kills `< 3` -> `<= 3`."""
    comp = _FakeMoverScoreComputer([0.55])
    sel = _FakeSelector(moverscore_computer=comp)
    with _patch_selector(sel):
        out = ev._moverscore_with_details("abc", "xyz", {})
    assert out["value"] == pytest.approx(0.55)
    assert out["error"] is None


def test_moverscore_score_passthrough(ev):
    """Backend returns [0.73] -> value = float(scores[0]) = 0.73,
    backend_returned_scores True, error None. Pins the `scores[0]` index and
    the float() coercion."""
    comp = _FakeMoverScoreComputer([0.73, 0.11])  # only [0] is used
    sel = _FakeSelector(moverscore_computer=comp)
    with _patch_selector(sel):
        out = ev._moverscore_with_details(
            "ground truth sentence here", "predicted sentence here", {}
        )
    assert out["value"] == pytest.approx(0.73)
    assert out["details"]["backend_returned_scores"] is True
    assert out["error"] is None
    # default parameters forwarded to the backend
    assert comp.calls[0][2] == 1  # n_gram default
    assert comp.calls[0][3] is True  # remove_subwords default


def test_moverscore_empty_backend_result_explicit_zero(ev):
    """Backend returns [] -> the explicit empty-output branch: value 0.0,
    error 'MoverScore backend returned no scores', backend_returned_scores
    False. This is the whole point of the method: distinguish a genuine 0 from
    an empty backend. Kills a mutant that drops the `if not scores` guard
    (-> IndexError on scores[0]) or sets the flag/error wrong."""
    comp = _FakeMoverScoreComputer([])
    sel = _FakeSelector(moverscore_computer=comp)
    with _patch_selector(sel):
        out = ev._moverscore_with_details(
            "ground truth sentence here", "predicted sentence here", {}
        )
    assert out["value"] == 0.0
    assert out["details"]["backend_returned_scores"] is False
    assert out["error"] == "MoverScore backend returned no scores"


def test_moverscore_parameters_forwarded(ev):
    """Custom n_gram / remove_subwords flow into compute_moverscore and into
    the details audit. Pins the parameter plumbing."""
    comp = _FakeMoverScoreComputer([0.42])
    sel = _FakeSelector(moverscore_computer=comp)
    with _patch_selector(sel):
        out = ev._moverscore_with_details(
            "ground truth sentence here",
            "predicted sentence here",
            {"n_gram": 2, "remove_subwords": False},
        )
    assert out["value"] == pytest.approx(0.42)
    assert out["details"]["n_gram"] == 2
    assert out["details"]["remove_subwords"] is False
    assert comp.calls[0][2] == 2
    assert comp.calls[0][3] is False
