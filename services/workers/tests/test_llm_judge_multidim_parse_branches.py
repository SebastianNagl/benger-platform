"""Residual parse-fallback branches for ml_evaluation/llm_judge_evaluator.py.

``_parse_multidim_response`` has a three-stage extraction strategy
(direct json.loads -> fenced ```json block -> the last complete object with
a top-level "scores" key, decoded from every ``{``).
test_llm_judge_evaluator_branches.py covers the *success* of each stage and
the all-fail None return; this file covers the failure arms inside a stage
(an invalid fenced block, an object without "scores", a "scores" object that
does not decode) and the shapes long reasoning-model answers take (an
abandoned first attempt, braces inside strings, two complete answers).

Pure string-in / dict-or-None-out. No AI service, no model. Mirrors the
direct-call idiom in test_llm_judge_evaluator_branches.py::TestParseMultidimResponse.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ml_evaluation.llm_judge_evaluator import _parse_multidim_response  # noqa: E402


class TestParseMultidimFallbackArms:
    def test_fenced_block_with_invalid_json_falls_through(self):
        """A ```json fence whose contents are not valid JSON trips the fenced
        except-pass (172-173). With no scores-bearing brace candidate after it,
        the function returns None."""
        content = "Here:\n```json\n{not: valid, json here}\n```\n"
        assert _parse_multidim_response(content) is None

    def test_fenced_invalid_then_valid_brace_candidate_recovers(self):
        """The fenced block is invalid (172-173), but a later brace-matched
        object carrying "scores" parses successfully -> stage 3 recovers it."""
        content = (
            "```json\n{broken}\n```\n"
            'and the real one: {"scores": {"d": {"score": 4}}, "total_score": 4}'
        )
        out = _parse_multidim_response(content)
        assert out is not None
        assert out["scores"]["d"]["score"] == 4

    def test_brace_candidate_without_scores_key_is_skipped(self):
        """Top-level text makes direct json.loads fail; the only brace object
        lacks "scores" -> the `continue` at 192 runs and the function returns
        None."""
        content = 'preamble {"note": 1, "other": 2} trailing'
        assert _parse_multidim_response(content) is None

    def test_brace_candidate_with_scores_but_invalid_json_continues(self):
        """A brace object that contains the substring "scores" but is not valid
        JSON trips the stage-3 except-continue (195-196). No other valid
        candidate -> None."""
        content = 'noise {"scores": this-is-not-json} tail'
        assert _parse_multidim_response(content) is None

    def test_invalid_scores_candidate_then_valid_one_recovers(self):
        """An invalid scores-bearing candidate is skipped (195-196) and a later
        valid scores-bearing candidate is returned. The valid one is longer so
        it sorts first AND parses, but we still assert recovery semantics by
        making the invalid candidate the longer string."""
        # Longer invalid candidate sorts first -> hits 195-196 -> continue;
        # shorter valid candidate parses next.
        content = (
            '{"scores": COMPLETELY BROKEN LONGER CANDIDATE HERE!!!} '
            '{"scores": {"x": 1}}'
        )
        out = _parse_multidim_response(content)
        assert out == {"scores": {"x": 1}}


def _rubric_answer(status: str, grund: str) -> str:
    """A pretty-printed rubric answer as a reasoning model streams it after
    its thinking: two newlines, then indented JSON."""
    import json

    body = {
        "scores": {
            "s01_problemerkennung": {
                "anforderungen": {
                    "b1": {"evidence": "", "status": status, "grund": grund},
                },
                "abweichender_weg": False,
            }
        },
        "overall_assessment": "Insgesamt lückenhaft.",
    }
    return "\n\n" + json.dumps(body, ensure_ascii=False, indent=2)


class TestEmbeddedScoresObject:
    """Stage 3 decodes from every ``{`` with the JSON decoder, so the shapes a
    long reasoning-model answer takes do not hide a complete answer."""

    def test_abandoned_first_attempt_before_a_complete_answer(self):
        """The model starts the JSON, breaks off mid-object and starts over.
        The unclosed first attempt swallowed the complete one in a plain
        brace count, so the answer was rejected though it is all there."""
        abandoned = _rubric_answer("nicht_erfuellt", "Es fehlt")[: -200]
        complete = _rubric_answer("erfuellt", "Vollständig")
        out = _parse_multidim_response(abandoned + "\n\n" + complete)
        assert out is not None
        b1 = out["scores"]["s01_problemerkennung"]["anforderungen"]["b1"]
        assert b1["status"] == "erfuellt"

    def test_braces_inside_strings_with_text_around(self):
        """A reason that quotes a brace unbalanced the plain brace count."""
        answer = _rubric_answer("erfuellt", "Formel {a, b und ein } zu viel }")
        out = _parse_multidim_response("Hier die Bewertung:" + answer + "\nEnde.")
        assert out is not None
        assert out["overall_assessment"] == "Insgesamt lückenhaft."

    def test_two_complete_answers_take_the_last(self):
        first = _rubric_answer("nicht_erfuellt", "erster Versuch")
        second = _rubric_answer("erfuellt", "korrigiert")
        out = _parse_multidim_response(first + "\nKorrektur:\n" + second)
        b1 = out["scores"]["s01_problemerkennung"]["anforderungen"]["b1"]
        assert b1["grund"] == "korrigiert"

    def test_missing_closing_brace_is_not_repaired(self):
        answer = _rubric_answer("erfuellt", "ok").rstrip()[:-1]
        assert _parse_multidim_response(answer) is None
