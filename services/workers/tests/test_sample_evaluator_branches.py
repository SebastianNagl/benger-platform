"""
Branch-coverage tests for ml_evaluation/sample_evaluator.py.

Targets the uncovered branches the deep-coverage suite doesn't reach:

  * the provenance helper ``_moverscore_with_details`` (BERTScore and
    semantic similarity: test_semantic_cased_metrics.py; the factuality
    metrics: test_factuality_metrics.py), including its empty-input guards
    and audit-trail dict shape,
  * ``_compute_metric_with_details`` dispatch (registry hit, korrektur no-op,
    legacy fall-through wrapper),
  * ``_optimal_span_matching`` Hungarian assignment with label compatibility,
  * the semantic dispatch error and validation branches,
  * ``_compute_metric`` registry-first dispatch + korrektur no-op.

All neural backends are mocked through ``_get_backend_selector`` so NO
model is downloaded. Pure-math helpers are
driven with crafted inputs and asserted to known values within epsilon.
Mirrors the idioms in test_ml_evaluation_deep_coverage.py.
"""

import os
import sys
from unittest.mock import MagicMock, patch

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
# _compute_metric_with_details dispatch
# ============================================================================


class TestComputeMetricWithDetails:
    def test_registry_handler_returns_standard_shape(self):
        """exact_match is registered via _LegacyMetricHandler; the details
        path should return the standard {value, method, details, error} dict."""
        ev = _make_evaluator()
        result = ev._compute_metric_with_details(
            "exact_match", "hello", "hello", "text", {}
        )
        assert result["value"] == 1.0
        assert result["method"] == "exact_match"
        assert isinstance(result["details"], dict)
        assert result["error"] is None

    def test_registry_handler_mismatch_zero(self):
        ev = _make_evaluator()
        result = ev._compute_metric_with_details(
            "exact_match", "hello", "world", "text", {}
        )
        assert result["value"] == 0.0

    def test_korrektur_metric_is_human_graded_noop(self):
        """korrektur_* metrics are human-graded: worker returns a skipped
        no-op dict, never computes anything."""
        ev = _make_evaluator()
        result = ev._compute_metric_with_details(
            "korrektur_falloesung", "gt", "pred", "text", {}
        )
        assert result["value"] == 0.0
        assert result["details"]["human_graded"] is True
        assert result["details"]["skipped"] is True
        assert "API" in result["details"]["reason"]

    def test_none_parameters_default_to_empty(self):
        ev = _make_evaluator()
        result = ev._compute_metric_with_details(
            "accuracy", "x", "x", "text", None
        )
        assert result["value"] == 1.0


# ============================================================================
# _compute_metric registry-first dispatch + korrektur no-op
# ============================================================================


class TestComputeMetricDispatch:
    def test_registry_first_returns_float(self):
        ev = _make_evaluator()
        assert ev._compute_metric("exact_match", "a", "a", "text") == 1.0
        assert ev._compute_metric("exact_match", "a", "b", "text") == 0.0

    def test_korrektur_metric_returns_zero_noop(self):
        """korrektur_* dispatched through the legacy chain is a NaN-safe 0."""
        ev = _make_evaluator()
        # Direct legacy path (registry has no korrektur_ handler on platform side)
        assert ev._compute_metric_legacy(
            "korrektur_classic", "gt", "pred", "text", {}
        ) == 0.0

    def test_unknown_metric_raises_value_error(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="Unknown metric"):
            ev._compute_metric_legacy("nonexistent_xyz", "a", "a", "text", {})


# ============================================================================
# _moverscore_with_details — empty guards + backend provenance
# ============================================================================


class TestMoverScoreWithDetails:
    def test_empty_ground_truth_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="non-empty ground truth"):
            ev._moverscore_with_details("   ", "prediction text", {})

    def test_empty_prediction_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="non-empty prediction"):
            ev._moverscore_with_details("ground truth text", "  ", {})

    def test_too_short_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="longer than 3 characters"):
            ev._moverscore_with_details("ab", "cd", {})

    def test_backend_returns_score_provenance(self):
        ev = _make_evaluator()
        mock_selector = MagicMock()
        mock_computer = MagicMock()
        mock_computer.compute_moverscore.return_value = [0.73]
        mock_selector.get_moverscore_computer.return_value = mock_computer
        with patch(f"{SE_MOD}._get_backend_selector", return_value=mock_selector):
            result = ev._moverscore_with_details(
                "ground truth text", "prediction text", {"n_gram": 2}
            )
        assert abs(result["value"] - 0.73) < 1e-9
        assert result["method"] == "moverscore"
        assert result["details"]["backend_returned_scores"] is True
        assert result["details"]["n_gram"] == 2
        assert result["error"] is None

    def test_backend_empty_scores_surfaces_error(self):
        ev = _make_evaluator()
        mock_selector = MagicMock()
        mock_computer = MagicMock()
        mock_computer.compute_moverscore.return_value = []
        mock_selector.get_moverscore_computer.return_value = mock_computer
        with patch(f"{SE_MOD}._get_backend_selector", return_value=mock_selector):
            result = ev._moverscore_with_details(
                "ground truth text", "prediction text", {}
            )
        assert result["value"] == 0.0
        assert result["details"]["backend_returned_scores"] is False
        assert "no scores" in result["error"]


# ============================================================================
# _compute_semantic_metric dispatch errors
# ============================================================================


class TestSemanticDispatch:
    def test_moverscore_metric_empty_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="non-empty ground truth"):
            ev._compute_semantic_metric("moverscore", "", "pred", {})

    def test_unknown_semantic_metric_raises(self):
        ev = _make_evaluator()
        with pytest.raises(ValueError, match="Unknown semantic metric"):
            ev._compute_semantic_metric("not_a_metric", "a", "b", {})

# ============================================================================
# _optimal_span_matching — Hungarian assignment + label compatibility
# ============================================================================


class TestOptimalSpanMatching:
    def test_perfect_one_to_one_iou(self):
        ev = _make_evaluator()
        gt = [{"start": 0, "end": 10}, {"start": 20, "end": 30}]
        pred = [{"start": 20, "end": 30}, {"start": 0, "end": 10}]  # shuffled
        total = ev._optimal_span_matching(gt, pred, ev._span_iou)
        # Optimal assignment matches each pair exactly -> total IoU == 2.0
        assert abs(total - 2.0) < 1e-9

    def test_label_incompatible_pairs_score_zero(self):
        """Spans with disjoint labels are excluded from the score matrix, so a
        perfect-position-overlap but wrong-label pair scores 0."""
        ev = _make_evaluator()
        gt = [{"start": 0, "end": 10, "labels": ["PER"]}]
        pred = [{"start": 0, "end": 10, "labels": ["ORG"]}]
        total = ev._optimal_span_matching(gt, pred, ev._span_iou)
        assert total == 0.0

    def test_iou_metric_uses_optimal_matching(self):
        """End-to-end: _compute_span_metric('iou') divides total by max(len)."""
        ev = _make_evaluator()
        gt = [{"start": 0, "end": 10}]
        pred = [{"start": 5, "end": 15}]
        # IoU(0-10, 5-15) = 5/15 = 1/3; max(len)=1 -> 1/3
        score = ev._compute_span_metric("iou", gt, pred)
        assert abs(score - 1 / 3) < 1e-9


# ============================================================================
# evaluate_sample — primary_value dict extraction + error envelope
# ============================================================================


class TestEvaluateSampleBranches:
    def test_annotation_id_skips_parse_status_check(self):
        """For annotation-based evaluation the parse_status gate is skipped."""
        ev = _make_evaluator()
        result = ev.evaluate_sample(
            task_id="t1",
            field_name="f",
            ground_truth="hello",
            prediction="hello",
            metrics_to_compute=["exact_match"],
            generation_id="gen-1",
            annotation_id="ann-1",
            parse_status="failed",  # would normally raise, but annotation_id present
        )
        assert result["metrics"]["exact_match"]["value"] == 1.0
        assert result["passed"] is True

    def test_failure_metric_marks_sample_not_passed(self):
        ev = _make_evaluator()
        result = ev.evaluate_sample(
            task_id="t1",
            field_name="f",
            ground_truth="hello",
            prediction="world",
            metrics_to_compute=["exact_match"],
        )
        assert result["metrics"]["exact_match"]["value"] == 0.0
        assert result["passed"] is False

    def test_answer_type_from_field_config(self):
        ev = _make_evaluator(field_configs={"f": {"type": "span_selection"}})
        result = ev.evaluate_sample(
            task_id="t1",
            field_name="f",
            ground_truth="hello",
            prediction="hello",
            metrics_to_compute=["exact_match"],
        )
        assert result["answer_type"] == "span_selection"
