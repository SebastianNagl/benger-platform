"""A judge answer whose German quote is closed by an ASCII quote still parses.

German typography quotes „so“. Qwen3.8-27B-Fast, judging a German exam on a
self-hosted endpoint, closed such quotes with the ASCII ``"`` inside the JSON
strings of its answer (prod rows of 2026-12-10: ``ist „im Verkehr
wesentlich" (§ 119 ...``). That quote ends the JSON string, so every one of
its four complete answers failed with "Expecting ',' delimiter" and the
grading ended with "judge response missing parseable scores dict", after
about five minutes of the endpoint's time per answer.

``_parse_multidim_response`` and the single-criterion parser
(``LLMJudgeEvaluator._parse_evaluation_response``) now repair such quotes
before they give up.
Pure string-in / dict-or-None-out, plus one judge call with a stubbed
service, as in test_llm_judge_evaluator.py.
"""

import json
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ml_evaluation.llm_judge_evaluator import (  # noqa: E402
    LLMJudgeEvaluator,
    _json_decode_error,
    _parse_multidim_response,
    _repair_german_quotes,
)

#: A checklist judgment shaped like the prod answers (indent 2, prose
#: before the JSON, German reasons with quotes).
JUDGMENT = {
    "scores": {
        "s01_kaufvertrag": {
            "anforderungen": {
                "b1": {
                    "evidence": "Der Irrtum betrifft eine verkehrswesentliche Eigenschaft.",
                    "status": "erfuellt",
                    "grund": "Die Eigenschaft ist „im Verkehr wesentlich“ (§ 119 II BGB).",
                },
                "b2": {
                    "evidence": "",
                    "status": "nicht_erfuellt",
                    "grund": "Die „Anfechtungserklärung“ fehlt.",
                },
            },
            "reason": "Teilweise erfüllt.",
        }
    },
    "overall_assessment": "Die Lösung erkennt den „Eigenschaftsirrtum“.",
}
VALID = "\n\n" + json.dumps(JUDGMENT, ensure_ascii=False, indent=2)
# Qwen's variant: the ASCII quote closes the German one.
QWEN = VALID.replace("wesentlich“", 'wesentlich"')


def test_the_prod_answer_did_not_parse_before():
    assert "Expecting ',' delimiter" in _json_decode_error(QWEN)


def test_a_german_quote_closed_by_an_ascii_quote_parses():
    parsed = _parse_multidim_response(QWEN)

    assert parsed == JUDGMENT
    grund = parsed["scores"]["s01_kaufvertrag"]["anforderungen"]["b1"]["grund"]
    assert grund == "Die Eigenschaft ist „im Verkehr wesentlich“ (§ 119 II BGB)."


def test_every_broken_quote_of_an_answer_is_repaired():
    broken = (
        VALID.replace("wesentlich“", 'wesentlich"')
        .replace("Anfechtungserklärung“", 'Anfechtungserklärung"')
        .replace("Eigenschaftsirrtum“", 'Eigenschaftsirrtum"')
    )
    assert _parse_multidim_response(broken) == JUDGMENT


def test_valid_json_is_left_unchanged():
    assert _repair_german_quotes(VALID) == VALID
    assert _parse_multidim_response(VALID) == JUDGMENT


def test_a_quote_at_the_end_of_a_string_closes_the_german_quote_first():
    """„nein" at the very end of a reason: the first ASCII quote closes the
    German one, the second ends the string."""
    text = '{"scores": {"a": {"score": 1, "reason": "Er sagte „nein""}}}'
    assert _parse_multidim_response(text) == {
        "scores": {"a": {"score": 1, "reason": "Er sagte „nein“"}}
    }


def test_an_unclosed_german_quote_does_not_swallow_the_next_member():
    """A „ the model never closed, in a string that ends normally, next to a
    broken quote elsewhere: the string end is kept, only the broken quote is
    repaired."""
    text = (
        '{"scores": {"a": {"score": 1, "reason": "Stichwort „Irrtum"}, '
        '"b": {"score": 0, "reason": "ist „wesentlich" (§ 119)"}}}'
    )
    assert _parse_multidim_response(text) == {
        "scores": {
            "a": {"score": 1, "reason": "Stichwort „Irrtum"},
            "b": {"score": 0, "reason": "ist „wesentlich“ (§ 119)"},
        }
    }


def test_escaped_quotes_and_prose_around_the_json_are_kept():
    text = (
        'Hier ist die Bewertung „wie verlangt":\n```json\n'
        '{"scores": {"a": {"score": 1, "reason": "Zitat \\"x\\" und „y" passt"}}}\n```'
    )
    assert _parse_multidim_response(text) == {
        "scores": {"a": {"score": 1, "reason": 'Zitat "x" und „y“ passt'}}
    }


def test_an_answer_broken_otherwise_still_fails():
    assert _parse_multidim_response('{"scores": {"a": {"score": 1, "reason": "x"') is None
    assert _parse_multidim_response('{"scores": {"a": „kaputt"}}') is None


def test_the_judge_grades_the_answer_instead_of_asking_again():
    judge = LLMJudgeEvaluator(
        ai_service=MagicMock(),
        judge_model="custom-qwen-fast",
        custom_criteria={
            "s01_kaufvertrag": {"name": "Kaufvertrag", "description": "", "rubric": "", "max_score": 10}
        },
        custom_prompt_template="Antwort: {{answer}}",
    )
    answer = json.dumps(
        {
            "scores": {
                "s01_kaufvertrag": {
                    "score": 6,
                    "max": 10,
                    "reason": "Die Eigenschaft ist „im Verkehr wesentlich“ (§ 119 II BGB).",
                }
            },
            "overall_assessment": "solide",
        },
        ensure_ascii=False,
        indent=2,
    ).replace("wesentlich“", 'wesentlich"')
    judge.ai_service.generate_structured.return_value = {
        "success": True,
        "content": answer,
        "usage": {},
        "metadata": {"finish_reason": "stop"},
    }

    with patch("ml_evaluation.llm_judge_evaluator._sleep"):
        result = judge._evaluate_multidim_single_call(
            context="", ground_truth="", prediction="", task_data={"answer": "Ja."}
        )

    assert not result.get("error"), result.get("error_message")
    assert result["scores"]["s01_kaufvertrag"]["score"] == 6.0
    assert judge.ai_service.generate_structured.call_count == 1
    assert result["_call_metadata"]["judge_retries"] == []


#: A single-criterion answer (llm_judge_correctness) with the same broken
#: quote; it closes as a German quote, ending the string.
SINGLE_VALID = (
    '{"score": 0.8, "reasoning": "Die Eigenschaft ist „im Verkehr wesentlich“ (§ 119 II BGB)."}'
)
SINGLE_QWEN = SINGLE_VALID.replace("wesentlich“", 'wesentlich"')


def _single_criterion_judge(content):
    judge = LLMJudgeEvaluator(
        ai_service=MagicMock(),
        judge_model="custom-qwen-fast",
        criteria=["correctness"],
        score_scale="0-1",
    )
    judge.ai_service.generate.return_value = {
        "success": True,
        "content": content,
        "usage": {},
        "metadata": {"finish_reason": "stop"},
    }
    return judge


def test_a_single_criterion_answer_with_a_broken_quote_is_graded_on_the_first_call():
    judge = _single_criterion_judge(SINGLE_QWEN)

    with patch("ml_evaluation.llm_judge_evaluator._sleep"):
        result = judge._evaluate_single_criterion(
            context="", ground_truth="", prediction="Ja.", criterion="correctness"
        )

    assert not result.get("error"), result.get("error_message")
    assert result["score"] == 0.8
    assert result["reasoning"] == "Die Eigenschaft ist „im Verkehr wesentlich“ (§ 119 II BGB)."
    assert judge.ai_service.generate.call_count == 1


def test_a_valid_single_criterion_answer_parses_as_it_is():
    judge = _single_criterion_judge(SINGLE_VALID)
    assert judge._parse_evaluation_response(SINGLE_VALID) == json.loads(SINGLE_VALID)
    assert judge._parse_evaluation_response('{"score": 0.8, "reasoning": „kaputt"}') is None
