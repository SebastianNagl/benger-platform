"""The live grading mode of a project (core 2.143): two passes on the graph
or the one-pass fallback on its projection. The mode defaults to two passes,
only the two modes are valid, every change lands in a server-owned trail,
and an inline sheet judge gets the mode and records it on its row."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from evaluation.inline_judges import inline_judge_row
from live_grading_mode import (
    HISTORY_KEY,
    MODE_KEY,
    apply_live_grading_mode_write,
    live_grading_mode,
    validate_live_grading_mode,
)

NOW = datetime(2027, 2, 5, 9, 0, tzinfo=timezone.utc)


def test_the_default_is_two_passes():
    assert live_grading_mode(None) == "two_pass"
    assert live_grading_mode({}) == "two_pass"
    assert live_grading_mode({MODE_KEY: "one_pass"}) == "one_pass"
    assert live_grading_mode({MODE_KEY: "three_pass"}) == "two_pass"


def test_only_the_two_modes_are_valid():
    assert validate_live_grading_mode("two_pass") == []
    assert validate_live_grading_mode("one_pass") == []
    assert validate_live_grading_mode(None) == []
    assert validate_live_grading_mode("fast") == ["live_grading_mode must be one of two_pass, one_pass"]


def test_a_switch_is_recorded_and_the_trail_is_server_owned():
    stored = {}
    written = {MODE_KEY: "one_pass", HISTORY_KEY: [{"forged": True}]}
    out = apply_live_grading_mode_write(stored, written, actor_id="u1", now=NOW)
    assert out[MODE_KEY] == "one_pass"
    assert out[HISTORY_KEY] == [{"changed_at": NOW.isoformat(), "changed_by": "u1",
                                 "from": "two_pass", "to": "one_pass"}]
    assert written[HISTORY_KEY] == [{"forged": True}]  # input untouched
    # A write that does not change the mode keeps the trail as stored.
    again = apply_live_grading_mode_write(out, {**out, HISTORY_KEY: []}, actor_id="u2", now=NOW)
    assert again[HISTORY_KEY] == out[HISTORY_KEY]
    # Clearing the setting goes back to two passes, recorded too.
    back = apply_live_grading_mode_write(out, {k: v for k, v in out.items() if k != MODE_KEY},
                                         actor_id="u3", now=NOW)
    assert [e["to"] for e in back[HISTORY_KEY]] == ["one_pass", "two_pass"]
    assert apply_live_grading_mode_write({}, {"other": 1}, actor_id=None) == {"other": 1}


class _ModeJudge:
    def __init__(self):
        self.mode = "unset"

    def compute(self, *, grading_mode=None, task_rubric=None, **kwargs):
        self.mode = grading_mode
        return {"score": 0.5}

    def build_row(self, *, result, error_message):
        return {"metrics": {"m": {"value": 0.5, "details": {}}}, "passed": True}


SHEET = SimpleNamespace(id="rub-1", task_id="t", graph_revision_id="a" * 64, total_points=100.0,
                        grade_scale=None)
CHECKLIST = SimpleNamespace(id="rub-2", task_id="t", graph_revision_id=None, total_points=100.0,
                            grade_scale=None)


def _row(judge, sheet=SHEET, **kwargs):
    evaluator = MagicMock(ai_service="svc", judge_model="m", temperature=0.0, max_tokens=10,
                          thinking_budget=None, reasoning_effort=None, max_output_tokens=None, seed=42)
    with patch("rubric_structure.applied_grade_scale", return_value={"thresholds": [], "source": "default"}):
        return inline_judge_row(judge, evaluator=evaluator, task_data={}, prediction="P", metric_params={},
                                row={}, task_rubric=sheet, metric="m", **kwargs)


def test_the_sheet_judge_gets_and_records_the_projects_mode():
    judge = _ModeJudge()
    row = _row(judge, project_config={MODE_KEY: "one_pass"})
    assert judge.mode == "one_pass"
    assert row["metrics"]["m"]["details"]["grading_mode"] == "one_pass"
    default = _ModeJudge()
    assert _row(default)["metrics"]["m"]["details"]["grading_mode"] == "two_pass"
    assert default.mode == "two_pass"


def test_a_caller_named_mode_wins():
    judge = _ModeJudge()
    row = _row(judge, project_config={MODE_KEY: "one_pass"}, grading_mode="two_pass")
    assert judge.mode == "two_pass" and row["metrics"]["m"]["details"]["grading_mode"] == "two_pass"


def test_a_judge_that_takes_no_mode_records_none():
    class ModeBlind(_ModeJudge):
        def compute(self, *, ai_service, judge_model, temperature, max_tokens, thinking_budget,
                    reasoning_effort, task_data, prediction, metric_params, task_rubric=None,
                    run_index=0, seed=None, max_output_tokens=None):
            return {"score": 0.5}

    row = _row(ModeBlind(), project_config={MODE_KEY: "one_pass"})
    assert "grading_mode" not in row["metrics"]["m"]["details"]


def test_a_checklist_sheet_records_no_mode():
    judge = _ModeJudge()
    row = _row(judge, sheet=CHECKLIST, project_config={MODE_KEY: "one_pass"})
    assert judge.mode == "one_pass"
    assert "grading_mode" not in row["metrics"]["m"]["details"]
