"""The workers use the shared judge output helpers (``shared/judge_output.py``,
core 2.132) rather than copies of their own: the control-character cleaning
of ``tasks`` is the shared one, and the call metadata the platform judge
records lists the same fields every other judge records."""

import judge_output
import tasks
from ml_evaluation import llm_judge_evaluator


def test_tasks_cleans_judge_text_with_the_shared_helpers():
    assert tasks._strip_control_chars is judge_output.strip_control_chars
    assert tasks._scrub_control_chars is judge_output.scrub_control_chars


def test_the_platform_judge_records_the_shared_call_metadata_fields():
    assert llm_judge_evaluator._CALL_METADATA_KEYS == judge_output.CALL_METADATA_KEYS
    response = {
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        "metadata": {key: key for key in judge_output.CALL_METADATA_KEYS},
    }
    assert llm_judge_evaluator._extract_call_metadata(response) == judge_output.call_metadata(response)
