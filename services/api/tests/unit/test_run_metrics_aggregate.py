"""Unit suite for ``shared/run_metrics_aggregate`` — the one rule that turns a
run's ``TaskEvaluation`` rows into its summary (``EvaluationRun.metrics``).

The evaluation worker writes the summary with it when a run finishes and the
Notenschlüssel recompute re-writes it after rewriting rows, so both must see
the same numbers. Pinned here: the batch shape (every numeric metric,
sibling keys included), the grading-on-submit shape (no ``raw_score`` or
``_details`` / ``_response`` / ``_raw`` / ``_passed`` keys, ``annotation`` for
a row without a field) and which values count as numbers.
"""

import pytest

from run_metrics_aggregate import aggregate_run_metrics, is_immediate_run


def _blob(value):
    return {
        "value": value,
        "method": "llm_judge_rubric",
        "details": {"grade_points": 9},
    }


ROWS = [
    (
        "answer",
        {
            "llm_judge_rubric": _blob(0.735),
            "llm_judge_rubric_grade_points": 10.0,
            "llm_judge_rubric_passed": 1.0,
            "raw_score": 0.735,
        },
    ),
    (
        "answer",
        {
            "llm_judge_rubric": _blob(0.42),
            "llm_judge_rubric_grade_points": 3.0,
            "llm_judge_rubric_passed": 0.0,
            "raw_score": 0.42,
        },
    ),
]


class TestBatchShape:
    def test_every_numeric_metric_is_averaged_per_field(self):
        assert aggregate_run_metrics(ROWS) == pytest.approx(
            {
                "answer|llm_judge_rubric": (0.735 + 0.42) / 2,
                "answer|llm_judge_rubric_grade_points": 6.5,
                "answer|llm_judge_rubric_passed": 0.5,
                "answer|raw_score": (0.735 + 0.42) / 2,
            }
        )

    def test_non_numeric_values_and_non_object_rows_are_skipped(self):
        rows = [
            (
                "answer",
                {"a": {"value": None}, "b": "text", "c": {"no": "value"}, "d": 2},
            ),
            ("answer", None),
            ("answer", ["not", "an", "object"]),
        ]
        assert aggregate_run_metrics(rows) == {"answer|d": 2.0}

    def test_fields_stay_apart(self):
        rows = [("a", {"m": 1.0}), ("b", {"m": 3.0})]
        assert aggregate_run_metrics(rows) == {"a|m": 1.0, "b|m": 3.0}


class TestImmediateShape:
    def test_leaves_out_raw_score_and_the_passed_siblings(self):
        assert aggregate_run_metrics(ROWS, immediate=True) == pytest.approx(
            {
                "answer|llm_judge_rubric": (0.735 + 0.42) / 2,
                "answer|llm_judge_rubric_grade_points": 6.5,
            }
        )

    def test_a_row_without_a_field_is_keyed_as_annotation(self):
        rows = [(None, {"m": 1.0}), ("", {"m": 3.0}), (None, {"m_details": 5.0})]
        assert aggregate_run_metrics(rows, immediate=True) == {"annotation|m": 2.0}


class TestRunShape:
    def test_only_an_immediate_evaluation_type_is_immediate(self):
        assert is_immediate_run({"evaluation_type": "immediate"})
        assert not is_immediate_run({"evaluation_type": "llm_judge"})
        assert not is_immediate_run({"regrade": True})
        assert not is_immediate_run(None)
