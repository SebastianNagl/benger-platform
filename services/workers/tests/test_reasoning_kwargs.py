"""Which reasoning knobs of a run's model_config reach the provider call.

A custom model's row declares its thinking switch (``reasoning_config``
``parameter: enable_thinking``), and the generation settings offer it as a
"Thinking" select. The run's choice must reach the request whatever the
``variant_experiments`` flag says; for catalog (DeepInfra) models the
switch stays an experiment feature behind that flag.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")

import pytest
import tasks  # noqa: F401  (the generation service imports through tasks)
from generation.llm_generation_service import _reasoning_kwargs

CUSTOM = "custom-3f2b6a9e-0000-4111-8222-333344445555"
CATALOG = "Qwen/Qwen3-235B-A22B"


def test_custom_models_thinking_choice_is_sent_with_the_flag_off():
    kwargs = _reasoning_kwargs({"enable_thinking": "on"}, 7, False, CUSTOM)
    assert kwargs == {"seed": 7, "enable_thinking": "on"}


def test_catalog_models_thinking_choice_needs_the_flag():
    assert _reasoning_kwargs({"enable_thinking": "on"}, 7, False, CATALOG) == {"seed": 7}
    assert _reasoning_kwargs({"enable_thinking": "on"}, 7, True, CATALOG) == {
        "seed": 7,
        "enable_thinking": "on",
    }


@pytest.mark.parametrize("experiments", [False, True])
def test_other_knobs_are_sent_either_way(experiments):
    config = {
        "reasoning_effort": "high",
        "thinking_budget": 2048,
        "prompt_mode": "reasoning",
        "thinking_token_budget": 1024,
        "temperature": 0.2,
    }
    assert _reasoning_kwargs(config, None, experiments, CATALOG) == {
        "seed": None,
        "reasoning_effort": "high",
        "thinking_budget": 2048,
        "prompt_mode": "reasoning",
        "thinking_token_budget": 1024,
    }


def test_no_model_config_sends_only_the_seed():
    assert _reasoning_kwargs(None, 3, True, CUSTOM) == {"seed": 3}
