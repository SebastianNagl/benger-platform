"""``judge_output`` (core 2.132): control characters never reach persisted
judge text, and every judge records the same call metadata."""

import judge_output
from judge_output import (
    CALL_METADATA_KEYS,
    attach_call_metadata,
    call_metadata,
    scrub_control_chars,
    strip_control_chars,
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
