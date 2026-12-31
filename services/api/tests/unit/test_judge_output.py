"""``judge_output`` (core 2.134): control characters never reach persisted
judge text, and every judge records the same call metadata."""

import types

import judge_output
from judge_output import (
    CALL_METADATA_KEYS,
    attach_call_metadata,
    call_metadata,
    scrub_control_chars,
    strip_control_chars,
    with_call_columns,
)


class TestControlChars:
    def test_strips_control_characters_and_keeps_tab_newline_cr(self):
        assert strip_control_chars("a\x00b\x07c\x1fd\x7fe") == "abcde"
        assert strip_control_chars("a\tb\nc\rd") == "a\tb\nc\rd"

    def test_non_text_is_returned_unchanged(self):
        assert strip_control_chars(None) is None
        assert strip_control_chars(5) == 5

    def test_scrubs_nested_structures(self):
        data = {"a": "x\x01y", "b": ["\x02z", {"c": "\x7f"}], "n": 3}
        assert scrub_control_chars(data) == {"a": "xy", "b": ["z", {"c": ""}], "n": 3}


class TestCallMetadata:
    RESPONSE = {
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "metadata": {"seed": 7, "finish_reason": "stop", "reasoning_effort": "low", "other": 1},
    }

    def test_tokens_and_the_listed_metadata_only(self):
        assert call_metadata(self.RESPONSE) == {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "seed": 7,
            "finish_reason": "stop",
            "reasoning_effort": "low",
        }

    def test_missing_blocks(self):
        assert call_metadata({"usage": None, "metadata": None}) == {
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
        }

    def test_attach_stores_metadata_and_the_cleaned_raw_text(self):
        parsed = {"score": 1}
        attach_call_metadata(parsed, self.RESPONSE, "raw\x00 text")
        assert parsed["_call_metadata"] == call_metadata(self.RESPONSE)
        assert parsed["_raw_output"] == "raw text"
        assert parsed["score"] == 1

    def test_keys_are_unique(self):
        assert len(set(CALL_METADATA_KEYS)) == len(CALL_METADATA_KEYS)
        assert judge_output.CONTROL_CHARS.pattern == r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"


class TestWithCallColumns:
    """The detail view shows a judge's whole answer: what the row's columns
    hold (migration 203) is put back where the blob used to repeat it."""

    @staticmethod
    def row(**columns):
        base = {"raw_output": None, "seed": None, "finish_reason": None, "truncated": False,
                "refusal": False, "latency_ms": None, "input_tokens": None, "output_tokens": None}
        return types.SimpleNamespace(**{**base, **columns})

    COLUMNS = {"raw_output": '{"score": 4}', "seed": 7, "finish_reason": "stop",
               "latency_ms": 1234, "input_tokens": 900, "output_tokens": 300}
    FULL_CALL = {"seed": 7, "finish_reason": "stop", "truncated": False, "refusal": False,
                 "response_time_ms": 1234, "input_tokens": 900, "output_tokens": 300}

    def test_single_score_answer_gets_its_raw_text_and_call_back(self):
        metrics = {
            "llm_judge_custom": 0.75,
            "llm_judge_custom_response": {"score": 4, "_call_metadata": {"temperature": 0.0}},
        }
        shown = with_call_columns(metrics, self.row(**self.COLUMNS))
        assert shown["llm_judge_custom"] == 0.75
        assert shown["llm_judge_custom_response"] == {
            "score": 4,
            "_raw_output": '{"score": 4}',
            "_call_metadata": {**self.FULL_CALL, "temperature": 0.0},
        }
        # The stored blob itself is not changed.
        assert metrics["llm_judge_custom_response"] == {"score": 4, "_call_metadata": {"temperature": 0.0}}

    def test_multi_dimension_details_get_their_raw_text_and_call_back(self):
        metrics = {"llm_judge_rubric": {"value": 0.5, "details": {"scores": {}, "call_metadata": {"error_type": None}}}}
        shown = with_call_columns(metrics, self.row(**self.COLUMNS))
        assert shown["llm_judge_rubric"]["details"] == {
            "scores": {},
            "raw_output": '{"score": 4}',
            "call_metadata": {**self.FULL_CALL, "error_type": None},
        }

    def test_immediate_single_score_details_get_their_raw_text_and_call_back(self):
        metrics = {"m": 1.0, "m_details": {"score": 5, "_call_metadata": {"error_type": None}}}
        shown = with_call_columns(metrics, self.row(**self.COLUMNS))
        assert shown["m_details"] == {
            "score": 5,
            "_raw_output": '{"score": 4}',
            "_call_metadata": {**self.FULL_CALL, "error_type": None},
        }

    def test_values_still_in_the_blob_win(self):
        metrics = {"m_response": {"_raw_output": "older text", "_call_metadata": {"seed": 1}}}
        shown = with_call_columns(metrics, self.row(**self.COLUMNS))
        assert shown["m_response"]["_raw_output"] == "older text"
        assert shown["m_response"]["_call_metadata"]["seed"] == 1

    def test_rows_without_call_columns_and_other_metrics_are_unchanged(self):
        metrics = {"bleu": 0.4, "rouge": {"value": 0.5, "details": {"n": 2}}}
        assert with_call_columns(metrics, self.row(**self.COLUMNS)) == metrics
        judge = {"m_response": {"score": 1}}
        assert with_call_columns(judge, self.row()) is judge
        assert with_call_columns(None, self.row(**self.COLUMNS)) is None
