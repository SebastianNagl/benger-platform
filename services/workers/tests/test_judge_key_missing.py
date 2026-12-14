"""Recognizing a judge without an API key, and the owner's notice text."""

import pytest

from immediate_eval_dispatch import missing_judge_key_model
from notification_texts import localized_notification


@pytest.mark.parametrize(
    "error, judge_model, expected",
    [
        # The extended edition's judges name the model.
        ("No API key found for judge model 'gpt-6-luna'", None, "gpt-6-luna"),
        ("No API key found for judge model 'gpt-6-luna'", "other", "gpt-6-luna"),
        # As it reaches the run's error message.
        (
            "all judge_runs failed: No API key found for judge model 'gpt-6-luna'",
            None,
            "gpt-6-luna",
        ),
        (RuntimeError("No API key found for judge model \"m-1\""), None, "m-1"),
        # The platform's judge names the provider; the config names the model.
        ("No AI service available for LLM judge (openai)", "gpt-6-luna", "gpt-6-luna"),
        ("No AI service available for LLM judge (openai)", None, "unknown"),
        # Anything else is no missing key: a revoked key, an outage.
        ("Error code: 401 - invalid api key", "gpt-6-luna", None),
        ("provider error 503", "gpt-6-luna", None),
        ("", "gpt-6-luna", None),
        (None, "gpt-6-luna", None),
    ],
)
def test_missing_judge_key_model(error, judge_model, expected):
    assert missing_judge_key_model(error, judge_model) == expected


@pytest.mark.parametrize("language", ["de", "en", "fr"])
def test_owner_notice_names_project_and_judge(language):
    title, message = localized_notification(
        "model_api_key_invalid",
        {
            "text_key": "judge_key_missing",
            "project_title": "HK 754 (Zivilrecht)",
            "judge_model": "gpt-6-luna",
        },
        language,
    )
    assert "gpt-6-luna" in title
    assert "HK 754 (Zivilrecht)" in message
    assert "gpt-6-luna" in message
