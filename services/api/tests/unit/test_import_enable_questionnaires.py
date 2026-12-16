"""The Fragebögen card switch of an imported project (projects.enable_questionnaires).

An export that carries the key keeps its value. An export from before the
switch shows the card only when it carries a switched-on questionnaire, the
same rule migration 195 applied to existing projects.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))

from import_stream import _exports_enabled_questionnaire, _setting  # noqa: E402


@pytest.mark.parametrize(
    "project_data,expected",
    [
        ({}, False),
        ({"questionnaires": []}, False),
        ({"questionnaires": [{"trigger": "before_task", "enabled": False}]}, False),
        (
            {
                "questionnaires": [
                    {"trigger": "before_task", "enabled": False},
                    {"trigger": "after_submit", "enabled": True},
                ]
            },
            True,
        ),
        # Exports before the questionnaire store: the project's own flag.
        ({"questionnaire_enabled": True}, True),
        ({"questionnaire_enabled": False, "questionnaire_config": "<View/>"}, False),
        # A malformed entry never counts as switched on.
        ({"questionnaires": ["x", None]}, False),
    ],
)
def test_older_export_default(project_data, expected):
    assert _exports_enabled_questionnaire(project_data) is expected


def test_stored_value_wins_over_the_default():
    data = {
        "enable_questionnaires": False,
        "questionnaires": [{"trigger": "after_submit", "enabled": True}],
    }
    assert (
        _setting(data, "enable_questionnaires", _exports_enabled_questionnaire(data))
        is False
    )
