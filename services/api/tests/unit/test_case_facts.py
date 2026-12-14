"""shared/case_facts.py: where an LLM judge finds the case facts, and when it
would grade without them although the task has them."""

import pytest

from case_facts import (
    facts_like_fields,
    judge_uses_facts,
    missing_facts_fields,
    prompt_facts_paths,
    resolve_case_facts,
    with_case_facts,
)

ZJS = {"Aufgabe": "Der Fall.", "Musterlösung": "M", "Titel": "T", "lexam_course": "Civil Law"}
BENCHATHON = {"bereich": "Strafrecht", "sachverhalt": "SV", "musterlösung": "M"}
ZJS_PROMPTS = {
    "prompt_structures": {
        "lexam": {
            "instruction_prompt": {
                "template": "{{course_name}} {{question}}",
                "fields": {"course_name": "$lexam_course", "question": "$Aufgabe"},
            }
        }
    }
}


def test_resolution_order():
    data = {"sachverhalt": "S", "fall": "Der längere Fall.", "Angabe": "A"}
    # explicit field first, case-insensitive
    assert resolve_case_facts(data, facts_field="angabe") == "A"
    # then the generation prompt's field named most like facts
    assert resolve_case_facts(data, prompt_paths=["Titel", "fall", "sachverhalt"]) == "S"
    assert resolve_case_facts(data, prompt_paths=["Titel", "fall"]) == "Der längere Fall."
    # no prompt field named like facts and no fallback key: the longest
    assert resolve_case_facts(
        {"kurz": "K", "lang": "Der lange Text."}, prompt_paths=["kurz", "lang"]
    ) == "Der lange Text."
    # then the fallback keys in order
    assert resolve_case_facts(data) == "S"
    assert resolve_case_facts({"Text": "T", "input": "I"}) == "T"
    assert resolve_case_facts({"aufgabe": "A", "text": "T"}) == "A"
    # an explicit field the task lacks falls through
    assert resolve_case_facts(data, facts_field="missing") == "S"
    assert resolve_case_facts(None) == ""


def test_prompt_question_field_does_not_displace_the_passage():
    data = {"question": "Q?", "text": "Long passage"}
    assert resolve_case_facts(data, prompt_paths=["question", "text"]) == "Long passage"
    assert resolve_case_facts({"frage": "F?", "Fall": "Der Fall."}, prompt_paths=["frage", "Fall"]) == "Der Fall."
    # a question alone is still better than nothing
    assert resolve_case_facts({"question": "Q?"}, prompt_paths=["question"]) == "Q?"


def test_prompt_reading_only_a_title_keeps_the_sachverhalt():
    data = {"Titel": "Fahrradfall", "sachverhalt": "A leiht B ein Fahrrad."}
    assert resolve_case_facts(data, prompt_paths=["Titel"]) == "A leiht B ein Fahrrad."


def test_benchathon_facts_come_from_sachverhalt():
    assert resolve_case_facts(BENCHATHON, prompt_paths=["bereich", "sachverhalt"]) == "SV"


def test_zjs_facts_come_from_the_prompt_placeholder():
    paths = prompt_facts_paths(ZJS_PROMPTS)
    assert paths == ["lexam_course", "Aufgabe"]
    assert resolve_case_facts(ZJS, prompt_paths=paths) == "Der Fall."


def test_separate_exam_parts_and_nested_paths():
    data = {"bearbeitervermerk": "a long instruction text", "case": {"text": "C"}}
    assert resolve_case_facts(data, prompt_paths=["bearbeitervermerk", "case.text"]) == "C"
    assert resolve_case_facts({"parts": ["P0"]}, prompt_paths=["parts[0]"]) == "P0"


def test_prompt_facts_paths_drop_sensitive_fields():
    config = {"prompt_structures": {"s": {"instruction_prompt": "Fall: $fall, Lösung: $musterloesung $Musterloesung"}}}
    assert prompt_facts_paths(config) == ["fall"]


@pytest.mark.parametrize(
    "config, expected",
    [
        ({"metric": "llm_judge_falloesung"}, True),
        ({"metric": "llm_judge_classic"}, True),
        ({"metric": "llm_judge_feedback"}, True),
        ({"metric": "llm_judge_custom", "metric_parameters": {"custom_prompt_template": "SV {context}"}}, True),
        ({"metric": "llm_judge_lexam", "metric_parameters": {"custom_prompt_template": "Q {question}"}}, False),
        ({"metric": "bleu"}, False),
        (None, False),
    ],
)
def test_judge_uses_facts(config, expected):
    assert judge_uses_facts(config) is expected


def test_missing_facts_fields():
    falloesung = {"metric": "llm_judge_falloesung"}
    # A field like the facts that no rule finds: the judge would grade blind.
    assert missing_facts_fields({"Fall": "F", "task": "T"}, falloesung) == ["Fall"]
    # Found by the fallback keys, by the prompt, by the config.
    assert missing_facts_fields(ZJS, falloesung) == []
    assert missing_facts_fields(BENCHATHON, falloesung) == []
    assert missing_facts_fields({"Fall": "F"}, falloesung, ["Fall"]) == []
    assert missing_facts_fields(
        {"Fall": "F"}, {**falloesung, "metric_parameters": {"facts_field": "Fall"}}
    ) == []
    # Nothing like the facts, or a judge that does not read them.
    assert missing_facts_fields({"Titel": "T"}, falloesung) == []
    assert missing_facts_fields({"Fall": "F"}, {"metric": "bleu"}) == []
    assert facts_like_fields({"Frage": "Q", "fall": " ", "_x": "y"}) == ["Frage"]


def test_with_case_facts():
    assert with_case_facts(ZJS, "Der Fall.")["sachverhalt"] == "Der Fall."
    assert with_case_facts(ZJS, "") is ZJS
