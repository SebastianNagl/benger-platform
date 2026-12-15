"""The label rule of shared/result_judges.py (mirrored by the frontend's
``resultEvalConfigName`` in ``lib/evaluation/evalName.ts``)."""

from result_judges import (
    configured_judges,
    group_result_judges,
    result_config_label,
    result_judge_label,
    unnamed_result_judges,
)

#: A config migration 161 moved from gpt-5-nano to gpt-6-luna and renamed.
MOVED = {
    "id": "cfg",
    "metric": "llm_judge_falloesung",
    "display_name": "Falllösung LLM Judge (gpt-6-luna)",
    "metric_parameters": {"judge_model": "gpt-6-luna"},
}
NANO = [{"judge_model_id": "gpt-5-nano", "rows": 9638}]


def test_group_result_judges_orders_by_rows():
    rows = [
        {"config_id": "a", "judge_model_id": "x", "n": 1},
        {"config_id": "a", "judge_model_id": "y", "n": 5},
        {"config_id": "b", "judge_model_id": "z", "n": 2},
    ]
    assert group_result_judges(rows) == {
        "a": [{"judge_model_id": "y", "rows": 5}, {"judge_model_id": "x", "rows": 1}],
        "b": [{"judge_model_id": "z", "rows": 2}],
    }


def test_configured_judges_reads_judges_then_judge_model():
    assert configured_judges(MOVED) == ["gpt-6-luna"]
    ensemble = {"metric_parameters": {"judges": [
        {"judge_model_id": "a", "runs": 3}, {"judge_model_id": "b"}, {"judge_model_id": "a"},
    ], "judge_model": "ignored"}}
    assert configured_judges(ensemble) == ["a", "b"]
    assert configured_judges({}) == []


def test_names_the_judge_that_graded_instead_of_the_moved_one():
    assert unnamed_result_judges(MOVED, NANO) == ["gpt-5-nano"]
    assert result_config_label(MOVED, NANO) == "Falllösung LLM Judge (gpt-5-nano)"


def test_marks_a_mixed_history():
    judges = NANO + [{"judge_model_id": "gpt-6-luna", "rows": 3}]
    assert (
        result_config_label(MOVED, judges)
        == "Falllösung LLM Judge (gpt-5-nano / gpt-6-luna, mixed)"
    )
    assert result_judge_label(judges) == "gpt-5-nano / gpt-6-luna, mixed"


def test_keeps_the_label_while_its_own_judges_graded():
    assert result_config_label(MOVED, [{"judge_model_id": "gpt-6-luna", "rows": 1}]) == (
        "Falllösung LLM Judge (gpt-6-luna)"
    )
    assert result_config_label(MOVED, None) == "Falllösung LLM Judge (gpt-6-luna)"
    assert result_config_label(MOVED, []) == "Falllösung LLM Judge (gpt-6-luna)"
    ensemble = {
        "display_name": "J (a ×3 + b)",
        "metric_parameters": {"judges": [
            {"judge_model_id": "a", "runs": 3}, {"judge_model_id": "b", "runs": 1},
        ]},
    }
    both = [{"judge_model_id": "a", "rows": 3}, {"judge_model_id": "b", "rows": 1}]
    assert result_config_label(ensemble, both) == "J (a ×3 + b)"
    assert result_config_label(ensemble, [{"judge_model_id": "old", "rows": 1}]) == "J (old)"


def test_typed_names_and_given_names():
    typed = {**MOVED, "display_name": "Mein Judge"}
    assert result_config_label(typed, NANO) == "Mein Judge (gpt-5-nano)"
    assert result_config_label(MOVED, NANO, name="Spalte (gpt-6-luna)") == "Spalte (gpt-5-nano)"
    assert (
        result_config_label(MOVED, [{"judge_model_id": "custom-1", "rows": 1}],
                            model_names={"custom-1": "Mein Modell"})
        == "Falllösung LLM Judge (Mein Modell)"
    )
    assert result_config_label({"id": "x", "metric": "bleu"}, NANO) == "bleu (gpt-5-nano)"


def test_result_judge_label_without_judges():
    assert result_judge_label(None) is None
    assert result_judge_label([]) is None
    assert result_judge_label(NANO) == "gpt-5-nano"
