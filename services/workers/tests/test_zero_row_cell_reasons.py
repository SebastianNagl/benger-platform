"""The pieces that let a run which grades nothing say why (no database).

The end-to-end behaviour is pinned in ``integration/test_zero_row_cells_e2e.py``.
"""

import types


from evaluation.cell_evaluator import (
    SKIP_ALREADY_GRADED,
    SKIP_MISSING_REFERENCE,
    SKIP_NO_JUDGE_RUN,
    SKIP_NO_PREDICTION,
    SKIP_VALUE_ERROR,
    _describe_skips,
    _first_judge_init_error,
    _judge_init_message,
    _note_skip,
    _rows_for_unproduced_cell,
)
from evaluation_planning import _error_is_retryable, _row_is_terminal_error
from tasks import _all_failed_message, _no_rows_reason


class TestNoKeyIsRetryable:
    """A judge with no key at all is fixed by adding one, like a revoked key:
    a later run grades the cell instead of skipping it as graded for good."""

    BLOB = {"value": None, "method": "llm_judge_rubric",
            "error": "No AI service available for LLM judge (openai)", "details": {}}

    def test_the_immediate_grading_error_is_retryable(self):
        assert _error_is_retryable(self.BLOB) is True
        assert _row_is_terminal_error({"llm_judge_rubric": self.BLOB}) is False

    def test_a_schema_error_still_ends_the_cell(self):
        blob = {**self.BLOB, "error": "judge response missing parseable score"}
        assert _row_is_terminal_error({"llm_judge_rubric": blob}) is True


class TestJudgeAnswerBlobs:
    """A single-criterion judge stores its failed answer under
    ``<metric>_response``: ``error: true`` with the message in
    ``error_message`` and the call in ``_call_metadata``. A timeout there is
    retryable like in the unified blob; it used to count as a terminal error,
    so neither a cell retry nor a missing-only run graded it again."""

    TIMEOUT = {
        "error": True,
        "error_message": "Custom model call timed out: the endpoint sent nothing within 300 s",
        "_call_metadata": {"error_type": "timeout"},
    }

    def test_a_timed_out_judge_answer_is_retryable(self):
        assert _error_is_retryable(self.TIMEOUT) is True
        assert _row_is_terminal_error({
            "raw_score": None,
            "llm_judge_correctness": None,
            "llm_judge_correctness_response": self.TIMEOUT,
        }) is False

    def test_its_type_alone_is_enough(self):
        blob = {**self.TIMEOUT, "error_message": "provider gave up"}
        assert _error_is_retryable(blob) is True

    def test_its_message_alone_is_enough(self):
        blob = {"error": True, "error_message": "Read timed out"}
        assert _error_is_retryable(blob) is True

    def test_a_judge_answer_that_failed_for_good_stays_terminal(self):
        blob = {
            "error": True,
            "error_message": "judge response missing parseable score",
            "_call_metadata": {"error_type": "parse_error"},
        }
        assert _error_is_retryable(blob) is False
        assert _row_is_terminal_error({"llm_judge_correctness_response": blob}) is True


class TestSkips:
    def test_describe_names_the_distinct_reasons_and_caps_them(self):
        skips = []
        for i in range(5):
            _note_skip(skips, SKIP_NO_PREDICTION, "c", "m", "", f"reason {i % 4}")
        text = _describe_skips(skips)
        assert text == "reason 0; reason 1; reason 2; and 1 more"

    def test_describe_says_so_when_nothing_was_there_to_grade(self):
        assert "nothing to grade" in _describe_skips([])

    def test_only_ungradeable_pairs_become_rows(self):
        skips = []
        _note_skip(skips, SKIP_ALREADY_GRADED, "c", "llm_judge_x", "c|human:a|r", "graded before")
        _note_skip(skips, SKIP_NO_PREDICTION, "c", "llm_judge_x", "", "no value")
        _note_skip(skips, SKIP_MISSING_REFERENCE, "c", "llm_judge_x", "c|human:a|r", "no reference",
                   prediction="answer")
        rows = _rows_for_unproduced_cell(
            new_id=lambda: "row-1", evaluation_id="e", task_id="t",
            subject={"generation_id": None, "annotation_id": "a"},
            skips=skips, judge_runs_by_config={}, default_judge_run_id="default-run",
        )
        assert len(rows) == 1
        (row,) = rows
        assert row["judge_run_id"] == "default-run"
        assert row["annotation_id"] == "a" and row["generation_id"] is None
        assert row["field_name"] == "c|human:a|r"
        assert row["error_message"] == "no reference"
        assert row["metrics"]["llm_judge_x"]["error"] == "no reference"
        assert row["passed"] is False
        assert row["prediction"] == "answer"
        # It explains a failure; a later missing-only run must grade the pair.
        assert _error_is_retryable(row["metrics"]["llm_judge_x"]) is True
        assert _row_is_terminal_error(row["metrics"]) is False

    def test_a_judge_config_gets_one_row_per_judge_run(self):
        skips = []
        _note_skip(skips, SKIP_NO_JUDGE_RUN, "c", "llm_judge_x", "c|human:a|r", "no judge run")
        ids = iter(["r1", "r2", "r3"])
        rows = _rows_for_unproduced_cell(
            new_id=lambda: next(ids), evaluation_id="e", task_id="t",
            subject={"generation_id": "g"}, skips=skips,
            judge_runs_by_config={"c": [{"judge_run_id": "jr-a"}, {"judge_run_id": "jr-b"}]},
            default_judge_run_id="default-run",
        )
        assert [r["judge_run_id"] for r in rows] == ["jr-a", "jr-b"]
        assert {r["generation_id"] for r in rows} == {"g"}

    def test_a_pair_skipped_twice_is_one_row_per_judge_run(self):
        skips = []
        for _ in range(2):
            _note_skip(skips, SKIP_VALUE_ERROR, "c", "exact_match", "c|human:a|r", "bad value")
        rows = _rows_for_unproduced_cell(
            new_id=lambda: "x", evaluation_id="e", task_id="t",
            subject={"generation_id": "g"}, skips=skips,
            judge_runs_by_config={}, default_judge_run_id="d",
        )
        assert len(rows) == 1


class TestJudgeInitError:
    def test_the_first_init_error_of_a_config_is_found(self):
        runs = {"c": [{"init_error": None}, {"init_error": "no key for custom model"}]}
        assert _first_judge_init_error(runs, "c") == "no key for custom model"
        assert _first_judge_init_error(runs, "other") == ""

    def test_message_carries_the_reason_when_known(self):
        assert _judge_init_message("judge x run 0 not initialized", "no key") == (
            "judge x run 0 not initialized: no key"
        )
        assert _judge_init_message("judge x run 0 not initialized", "") == (
            "judge x run 0 not initialized"
        )


class TestRunLevelReasons:
    def test_details_come_first(self):
        meta = {"failure_details": ["  a1: no value  ", "", 7], "failures_by_reason": {"other": 1}}
        assert _no_rows_reason(meta) == "no rows produced: a1: no value"

    def test_at_most_three_details(self):
        meta = {"failure_details": ["a", "b", "c", "d"]}
        assert _no_rows_reason(meta) == "no rows produced: a; b; c"

    def test_buckets_when_no_detail_was_kept(self):
        assert _no_rows_reason({"failures_by_reason": {"timeout": 2}}) == (
            "no rows produced; cells failed: timeout x2"
        )

    def test_nothing_recorded_says_so(self):
        for meta in (None, {}, {"failures_by_reason": {}}):
            assert _no_rows_reason(meta) == (
                "no rows produced: no cell wrote a result or recorded a reason"
            )

    def test_all_failed_message_leads_with_the_judge_run_reasons(self):
        runs = [types.SimpleNamespace(error_message="no rows produced: HTTP 400: too long"),
                types.SimpleNamespace(error_message="no rows produced: HTTP 400: too long"),
                types.SimpleNamespace(error_message="no rows produced: key revoked"),
                types.SimpleNamespace(error_message="third")]
        assert _all_failed_message(runs) == (
            "all judge_runs failed: no rows produced: HTTP 400: too long; no rows produced: key revoked"
        )

    def test_all_failed_message_without_reasons_keeps_the_old_sentence(self):
        assert _all_failed_message([types.SimpleNamespace(error_message=None)]) == "all judge_runs failed"

    def test_all_failed_message_is_bounded(self):
        runs = [types.SimpleNamespace(error_message="x" * 5000)]
        assert len(_all_failed_message(runs)) == 1000
