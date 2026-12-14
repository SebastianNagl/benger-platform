"""``metric_parameters.facts_field`` names the task field with the case facts
an LLM judge sees (shared/case_facts.py). Saving never refuses a config over
it: a value that names no usable field means the automatic choice, and a judge
that would grade without facts only gets a save-time warning."""

import pytest

from case_facts import configured_facts_field
from routers.evaluations.config import validate_evaluation_config_entries


def _config(**params):
    return [{
        "id": "judge",
        "metric": "llm_judge_custom",
        "prediction_fields": ["__all_model__"],
        "reference_fields": ["Musterlösung"],
        "metric_parameters": params,
        "enabled": True,
    }]


@pytest.mark.parametrize("value", [None, "Aufgabe", "", "  ", 3, ["Aufgabe"]])
def test_any_facts_field_value_saves(value):
    validate_evaluation_config_entries(_config(facts_field=value))


@pytest.mark.parametrize(
    "value, expected",
    [("Aufgabe", "Aufgabe"), (" Fall ", "Fall"), ("", None), ("  ", None), (3, None), (None, None)],
)
def test_an_unusable_value_means_automatic(value, expected):
    assert configured_facts_field({"facts_field": value}) == expected


# ---------------------------------------------------------------------------
# Save-time warning: a judge that would grade without the case facts
# ---------------------------------------------------------------------------

import uuid  # noqa: E402

from project_models import Project, Task  # noqa: E402
from routers.evaluations.config import collect_evaluation_config_facts_warnings  # noqa: E402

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


def _project(test_db, user_id, rows, generation_config=None):
    project = Project(
        id=str(uuid.uuid4()),
        title="Facts warning",
        label_config='<View><Text name="t" value="$text"/></View>',
        created_by=user_id,
        generation_config=generation_config,
    )
    test_db.add(project)
    test_db.flush()
    for index, data in enumerate(rows, start=1):
        test_db.add(Task(
            id=str(uuid.uuid4()), project_id=project.id, inner_id=index, data=data,
            created_by=user_id, updated_by=user_id,
        ))
    test_db.flush()
    return project


def _falloesung(**params):
    return {
        "id": "fl",
        "metric": "llm_judge_falloesung",
        "display_name": "Falllösung",
        "prediction_fields": ["__all_model__"],
        "reference_fields": ["Musterlösung"],
        "metric_parameters": params,
        "enabled": True,
    }


@pytest.mark.integration
class TestFactsWarning:
    def test_warns_when_no_rule_finds_the_facts(self, test_db, test_users):
        project = _project(
            test_db, test_users[0].id,
            [{"Fall": "Der Fall.", "Musterlösung": "M"}, {"Fall": "Noch einer.", "Musterlösung": "M"}],
        )

        warnings = collect_evaluation_config_facts_warnings(test_db, project, [_falloesung()])

        assert len(warnings) == 1
        warning = warnings[0]
        assert warning["code"] == "judge_without_facts"
        assert warning["config_id"] == "fl"
        assert (warning["tasks_checked"], warning["tasks_without_facts"]) == (2, 2)
        assert warning["selectors"] == ["Fall"]
        assert "facts_field" in warning["message"]

    def test_the_facts_field_setting_clears_the_warning(self, test_db, test_users):
        project = _project(test_db, test_users[0].id, [{"Fall": "Der Fall."}])

        assert collect_evaluation_config_facts_warnings(
            test_db, project, [_falloesung(facts_field="Fall")]
        ) == []

    def test_zjs_aufgabe_via_the_prompt_and_benchathon_are_quiet(self, test_db, test_users):
        zjs = _project(
            test_db, test_users[0].id,
            [{"Aufgabe": "A", "Musterlösung": "M", "lexam_course": "Civil Law"}], ZJS_PROMPTS,
        )
        benchathon = _project(
            test_db, test_users[0].id,
            [{"bereich": "Strafrecht", "sachverhalt": "S", "musterlösung": "M"}],
        )

        assert collect_evaluation_config_facts_warnings(test_db, zjs, [_falloesung()]) == []
        assert collect_evaluation_config_facts_warnings(test_db, benchathon, [_falloesung()]) == []

    def test_judges_that_do_not_read_the_facts_are_skipped(self, test_db, test_users):
        project = _project(test_db, test_users[0].id, [{"Fall": "Der Fall."}])
        lexam = {
            **_falloesung(custom_prompt_template="Q {question}"),
            "metric": "llm_judge_lexam",
        }
        disabled = {**_falloesung(), "enabled": False}

        assert collect_evaluation_config_facts_warnings(test_db, project, [lexam, disabled]) == []
