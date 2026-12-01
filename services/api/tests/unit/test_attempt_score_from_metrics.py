"""Unit tests for the unified attempt-score extractor.

Guards the nested-canonical contract: ``TaskEvaluation.metrics`` is always
``{"<metric_key>": {"value": <0..1>, ...}}`` (no writer produces a top-level
``value``), and the roster/dashboard readers extract through this helper.
"""

from routers.projects.helpers import (
    attempt_grade_points_from_metrics,
    attempt_score_from_metrics,
)


def test_nested_canonical_falloesung_shape():
    metrics = {
        "llm_judge_falloesung": {
            "value": 0.83,
            "method": "llm_judge_falloesung",
            "details": {"raw_score": 83, "grade_points": 12, "passed": True},
            "error": None,
        }
    }
    assert attempt_score_from_metrics(metrics) == 0.83


def test_top_level_value_wins_for_forward_compat():
    assert attempt_score_from_metrics({"value": 0.5, "x": {"value": 0.9}}) == 0.5


def test_multiple_metrics_take_max():
    metrics = {
        "korrektur_falloesung": {"value": 0.66},
        "llm_judge_falloesung": {"value": 0.83},
    }
    assert attempt_score_from_metrics(metrics) == 0.83


def test_error_row_yields_none():
    metrics = {
        "llm_judge_falloesung": {"value": None, "details": {}, "error": "timeout"}
    }
    assert attempt_score_from_metrics(metrics) is None


def test_noise_keys_are_ignored():
    # metric_filters excludes bookkeeping keys ("error", "raw_score", noise
    # suffixes); a stray dict-valued one must not be mistaken for a score.
    assert attempt_score_from_metrics({"error": {"value": 1.0}}) is None
    assert attempt_score_from_metrics({"loesung_details": {"value": 1.0}}) is None
    assert (
        attempt_score_from_metrics(
            {"error": {"value": 1.0}, "korrektur_falloesung": {"value": 0.4}}
        )
        == 0.4
    )


def test_non_dict_inputs():
    assert attempt_score_from_metrics(None) is None
    assert attempt_score_from_metrics([]) is None
    assert attempt_score_from_metrics({}) is None
    # booleans are not scores
    assert attempt_score_from_metrics({"m": {"value": True}}) is None


def _feedback(review=None, value=0.55):
    details = {"feedback_only": True, "grade": {"note": 11.0}}
    if review is not None:
        details["review"] = review
    return {"value": value, "method": "llm_judge_feedback", "details": details, "error": None}


def test_unreleased_feedback_draft_is_no_attempt_score():
    assert attempt_score_from_metrics({"llm_judge_feedback": _feedback()}) is None
    draft = _feedback(review={"status": "draft"})
    assert attempt_score_from_metrics({"llm_judge_feedback": draft}) is None


def test_released_feedback_note_is_an_attempt_score():
    released = _feedback(review={"status": "released"})
    assert attempt_score_from_metrics({"llm_judge_feedback": released}) == 0.55


def test_unreleased_feedback_never_outranks_a_score_on_the_same_row():
    metrics = {
        "llm_judge_feedback": _feedback(value=0.9),
        "llm_judge_falloesung": {"value": 0.65, "details": {"grade_points": 8}},
    }
    assert attempt_score_from_metrics(metrics) == 0.65
    assert attempt_grade_points_from_metrics(metrics) == 8


def test_a_metric_that_is_not_feedback_only_needs_no_release():
    assert attempt_score_from_metrics({"m": {"value": 0.4, "details": {"review": {}}}}) == 0.4


def test_unreleased_feedback_has_no_grade_points():
    draft = _feedback()
    draft["details"]["grade_points"] = 12
    assert attempt_grade_points_from_metrics({"llm_judge_feedback": draft}) is None


def test_a_regraded_draft_is_no_attempt_score_until_released():
    draft = {"status": "draft", "reason": "regrade"}
    unified = {
        "llm_judge_rubric": {"value": 0.6, "details": {"grade_points": 9, "review": draft}},
        "llm_judge_rubric_grade_points": 9,
    }
    assert attempt_score_from_metrics(unified) is None
    assert attempt_grade_points_from_metrics(unified) is None
    flat = {
        "llm_judge_custom": 0.6,
        "llm_judge_custom_grade_points": 9,
        "llm_judge_custom_details": {"review": draft},
    }
    assert attempt_grade_points_from_metrics(flat) is None
    released = {"llm_judge_rubric": {"value": 0.6, "details": {
        "grade_points": 9, "review": {"status": "released"}}}}
    assert attempt_score_from_metrics(released) == 0.6
    assert attempt_grade_points_from_metrics(released) == 9.0


# --- The flat row shape (core 2.102) -----------------------------------------
# The judge's grading on submit stores its score flat, next to a
# ``<metric>_details`` sibling: ``{"llm_judge_custom": 0.71,
# "llm_judge_custom_details": {...}, "raw_score": 0.71}``. One reader serves
# both shapes (``metric_values.row_score``), so every student surface that
# reads a row's score sees the judge as it sees the lexical metrics.


def test_flat_judge_row_is_an_attempt_score():
    flat = {
        "llm_judge_custom": 0.71,
        "llm_judge_custom_details": {"score": 4, "reasoning": "ok"},
        "raw_score": 0.71,
    }
    assert attempt_score_from_metrics(flat) == 0.71


def test_flat_and_nested_rows_read_alike():
    nested = {"bleu": {"value": 0.32, "method": "bleu", "details": {}}, "raw_score": 0.32}
    flat = {"bleu": 0.32, "raw_score": 0.32}
    assert attempt_score_from_metrics(nested) == attempt_score_from_metrics(flat) == 0.32


def test_flat_noise_siblings_are_no_score():
    # The grade-points twin is the same grading on another scale, and the
    # pass flag is a boolean; neither is a 0..1 score.
    assert attempt_score_from_metrics({
        "llm_judge_rubric": 0.6,
        "llm_judge_rubric_grade_points": 9,
        "llm_judge_rubric_passed": True,
        "raw_score": 0.6,
    }) == 0.6
    assert attempt_score_from_metrics({"llm_judge_rubric_grade_points": 9}) is None
    assert attempt_score_from_metrics({"raw_score": 0.6}) is None
    assert attempt_score_from_metrics({"llm_judge_custom": True}) is None


def test_flat_draft_waits_for_its_release():
    draft = {
        "llm_judge_custom": 0.6,
        "llm_judge_custom_details": {"review": {"status": "draft", "reason": "regrade"}},
    }
    assert attempt_score_from_metrics(draft) is None
    released = {
        "llm_judge_custom": 0.6,
        "llm_judge_custom_details": {"review": {"status": "released"}},
    }
    assert attempt_score_from_metrics(released) == 0.6


def test_one_shared_reader():
    from metric_values import row_score

    assert attempt_score_from_metrics is row_score
