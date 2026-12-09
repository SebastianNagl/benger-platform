"""Compute-internals branch coverage for ml_evaluation/sample_evaluator.py.

The existing test_sample_evaluator_branches.py and
test_sample_evaluator_legacy_dispatch.py cover the ``*_with_details``
provenance helpers and the ``_compute_metric_legacy`` dispatch chain. They do
NOT reach the *direct* compute methods that production code touches through a
different path:

  * ``_compute_semantic_metric`` compute branches (bertscore and
    semantic_similarity through the shared metric functions, moverscore,
    unknown-metric ValueError), distinct from the ``_with_details`` wrappers.
  * ``_compute_ranking_metric`` computed-correlation branches (spearman/kendall
    multi-element, ndcg non-empty) — the legacy_dispatch suite only hits the
    identical / mismatch / single-element guards.
  * ``_compute_structured_metric`` schema SchemaError arm, ``_compute_span_metric``
    unknown-metric return, ``_compute_metric_with_details`` legacy
    fall-through wrapper.

All neural backends are mocked (``_get_backend_selector``, the BERTScore
module) so NO model downloads. Mirrors the patch idioms in
test_sample_evaluator_branches.py (SE_MOD module-global targets).
"""

import os
import sys
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SE_MOD = "ml_evaluation.sample_evaluator"


def _make_evaluator(**kwargs):
    from ml_evaluation.sample_evaluator import SampleEvaluator

    defaults = {
        "evaluation_id": "test-eval",
        "field_configs": {"f": {"type": "text"}},
    }
    defaults.update(kwargs)
    return SampleEvaluator(**defaults)


# ============================================================================
# _compute_semantic_metric — direct compute branches
# ============================================================================


class TestComputeSemanticMetric:
    def test_bertscore_returns_f1_of_the_text_as_given(self):
        ev = _make_evaluator()
        with patch(
            "ml_evaluation.backends.bertscore_impl.compute",
            return_value={"value": 0.88, "details": {}},
        ) as compute:
            val = ev._compute_semantic_metric(
                "bertscore", "Der Käufer", "Die Käuferin", {"lang": "de"}
            )
        assert val == pytest.approx(0.88)
        compute.assert_called_once_with("Der Käufer", "Die Käuferin", {"lang": "de"})

    def test_semantic_similarity_cosine_of_the_backend_embeddings(self):
        ev = _make_evaluator()
        backend = MagicMock()
        backend.encode.return_value = np.array([[1.0, 0.0], [0.6, 0.8]])
        backend.max_seq_length.return_value = 128
        backend.token_count.return_value = 5
        sel = MagicMock()
        sel.get_embedding_backend.return_value = backend
        with patch(f"{SE_MOD}._get_backend_selector", return_value=sel):
            val = ev._compute_semantic_metric(
                "semantic_similarity", "Der Käufer", "Die Käuferin", {}
            )
        assert val == pytest.approx(0.6)
        backend.encode.assert_called_once_with(["Der Käufer", "Die Käuferin"])

    def test_moverscore_returns_first_score(self):
        ev = _make_evaluator()
        computer = MagicMock()
        computer.compute_moverscore.return_value = [0.42]
        sel = MagicMock()
        sel.get_moverscore_computer.return_value = computer
        with patch(f"{SE_MOD}._get_backend_selector", return_value=sel):
            val = ev._compute_semantic_metric("moverscore", "ground truth", "prediction", {})
        assert val == pytest.approx(0.42)

    def test_moverscore_empty_scores_returns_zero(self):
        ev = _make_evaluator()
        computer = MagicMock()
        computer.compute_moverscore.return_value = []
        sel = MagicMock()
        sel.get_moverscore_computer.return_value = computer
        with patch(f"{SE_MOD}._get_backend_selector", return_value=sel):
            val = ev._compute_semantic_metric("moverscore", "ground truth", "prediction", {})
        assert val == 0.0

    def test_moverscore_empty_text_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="non-empty ground truth"):
            ev._compute_semantic_metric("moverscore", "", "prediction", {})




    def test_unknown_semantic_metric_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="Unknown semantic metric"):
            ev._compute_semantic_metric("not_real", "a", "b", {})


# ============================================================================
# _compute_ranking_metric — computed-correlation branches
# ============================================================================


class TestComputeRankingMetricComputed:
    def test_spearman_multi_element_reversed(self):
        """len>1, unequal lists -> real spearmanr. [1,2,3] vs [3,2,1] = -1 ->
        max(0.0, -1) = 0.0 (line 1213-1215)."""
        ev = _make_evaluator()
        val = ev._compute_ranking_metric("spearman", [1, 2, 3], [3, 2, 1], {})
        assert val == 0.0

    def test_spearman_multi_element_partial_positive(self):
        """A partially-correlated pair yields a positive coefficient."""
        ev = _make_evaluator()
        val = ev._compute_ranking_metric("spearman", [1, 2, 3, 4], [1, 2, 4, 3], {})
        assert val > 0.0

    def test_kendall_multi_element_reversed(self):
        ev = _make_evaluator()
        val = ev._compute_ranking_metric("kendall", [1, 2, 3], [3, 2, 1], {})
        assert val == 0.0

    def test_kendall_multi_element_partial_positive(self):
        ev = _make_evaluator()
        val = ev._compute_ranking_metric("kendall", [1, 2, 3, 4], [1, 2, 4, 3], {})
        assert val > 0.0

    def test_ndcg_non_empty_perfect_order(self):
        """Non-empty relevance lists route through sklearn ndcg_score
        (lines 1246-1248)."""
        ev = _make_evaluator()
        val = ev._compute_ranking_metric("ndcg", [3, 2, 1], [3, 2, 1], {})
        assert val == pytest.approx(1.0)


# ============================================================================
# _compute_structured_metric — schema error arm
# ============================================================================


class TestComputeStructuredSchemaError:
    def test_invalid_schema_raises_runtime_error(self):
        """A malformed JSON schema (type is an int) makes jsonschema raise
        SchemaError -> wrapped RuntimeError (lines 1660-1661)."""
        ev = _make_evaluator()
        with pytest.raises(RuntimeError, match="Invalid JSON schema"):
            ev._compute_structured_metric(
                "schema_validation",
                "{}",
                '{"a": 1}',
                {"schema": {"type": 123}},
            )


# ============================================================================
# _compute_span_metric — unknown metric returns 0.0
# ============================================================================


class TestComputeSpanMetricUnknown:
    def test_unknown_span_metric_returns_zero(self):
        ev = _make_evaluator()
        gt = [{"start": 0, "end": 5}]
        val = ev._compute_span_metric("not_a_span_metric", gt, gt)
        assert val == 0.0


# ============================================================================
# _compute_metric_with_details — legacy fall-through wrapper
# ============================================================================


class TestComputeMetricWithDetailsLegacyFallThrough:
    def test_unregistered_metric_uses_legacy_wrapper(self):
        """With the registry forced to miss, a plain metric falls through to
        the legacy chain and is wrapped in the standard dict with
        details.legacy_path == True (lines 624-635)."""
        ev = _make_evaluator()
        with patch("ml_evaluation.metric_registry.get", return_value=None):
            result = ev._compute_metric_with_details(
                "exact_match", "hello", "hello", "text", {"unused": 1}
            )
        assert result["value"] == 1.0
        assert result["method"] == "exact_match"
        assert result["details"]["legacy_path"] is True
        assert result["details"]["parameters_applied"] == {"unused": 1}
        assert result["error"] is None
