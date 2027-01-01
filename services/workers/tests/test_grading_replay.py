"""Replay of stored sheet-judge gradings, and the provenance an inline sheet
judge's row carries so it can be replayed (core 2.143).

A row records the sheet, its graph revision and the key table its grade came
from; ``grading_replay.replay_pin`` turns that into a replay pin
(``task_rubric_resolution``: ``{rubric_id, revision_id, replay: true,
grade_scale_used}``), and a row missing any of them is not replayable
losslessly. ``inline_judge_row`` gives an inline sheet judge the key the
platform grades with (the recorded one on a replay) and stamps the
provenance on its row.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from evaluation.grading_replay import compare, pinned_params, replay_pin
from evaluation.inline_judges import inline_judge_row, sheet_grade_scale

METRIC = "llm_judge_graph"
REV = "a" * 64
TABLE = {"unit": "BE", "thresholds": [10 * i for i in range(1, 19)], "rounding": "floor",
         "pass_grade": 4, "source": "sheet"}


def _row_metrics(**details):
    return {METRIC: {"value": 0.6, "details": details}}


class TestReplayPin:
    def test_a_complete_row_pins_sheet_revision_and_key(self):
        pin, reason = replay_pin(_row_metrics(rubric_id="rub-1", graph_revision_id=REV,
                                              grade_scale_used=TABLE), METRIC)
        assert reason is None
        assert pin == {"rubric_id": "rub-1", "revision_id": REV, "replay": True, "grade_scale_used": TABLE}

    def test_what_a_row_lacks_is_the_reason(self):
        assert replay_pin({}, METRIC) == (None, "no_sheet_judge_result")
        assert replay_pin(_row_metrics(rubric_id="r"), METRIC) == (None, "no_graph_revision")
        assert replay_pin(_row_metrics(rubric_id="r", graph_revision_id=REV), METRIC) == (
            None, "no_recorded_grade_scale")

    def test_the_pin_replaces_only_the_sheet_selector(self):
        params = {"judge_model": "m", "aggregated_runs": 3, "rubric_selector": {"slot": 2}}
        pinned = pinned_params(params, "task-1", {"rubric_id": "r", "revision_id": REV, "replay": True,
                                                  "grade_scale_used": TABLE})
        assert pinned["judge_model"] == "m" and pinned["aggregated_runs"] == 3
        assert pinned["rubric_selector"]["graph_revisions"]["task-1"]["revision_id"] == REV
        assert params["rubric_selector"] == {"slot": 2}  # the config is not changed


def test_compare_names_what_changed():
    stored = {METRIC: {"value": 0.6, "details": {"total_score": 60, "grade_points": 10,
                                                 "graph_revision_id": REV}}}
    same = compare(stored, stored, METRIC)
    assert same["identical"] and same["changed"] == [] and same["total_delta"] == 0
    moved = {METRIC: {"value": 0.62, "details": {"total_score": 62, "grade_points": 10,
                                                 "graph_revision_id": REV}}}
    diff = compare(stored, moved, METRIC)
    assert not diff["identical"] and diff["changed"] == ["value", "total_score"]
    assert diff["total_delta"] == 2
    failed = compare(stored, {METRIC: {"value": None, "error": "judge call failed"}}, METRIC)
    assert not failed["identical"]


class _SheetJudge:
    def __init__(self):
        self.seen = None

    def compute(self, *, task_rubric=None, grade_scale=None, **kwargs):
        self.seen = grade_scale
        return {"score": 0.6}

    def build_row(self, *, result, error_message):
        if error_message:
            return {"metrics": {METRIC: {"value": None, "error": error_message}}, "passed": False}
        return {"metrics": {METRIC: {"value": result["score"], "details": {"total_score": 60}}},
                "passed": True}


def _evaluator():
    return MagicMock(ai_service="svc", judge_model="m", temperature=0.0, max_tokens=100,
                     thinking_budget=None, reasoning_effort=None, max_output_tokens=None, seed=42)


SHEET = SimpleNamespace(id="rub-1", task_id="task-1", graph_revision_id=REV, total_points=100.0,
                        grade_scale=None)


class TestSheetProvenance:
    def test_the_judge_gets_the_platforms_key_and_the_row_records_it(self):
        judge = _SheetJudge()
        with patch("rubric_structure.applied_grade_scale", return_value=TABLE) as applied:
            row = inline_judge_row(judge, evaluator=_evaluator(), task_data={}, prediction="P",
                                   metric_params={}, row={}, task_rubric=SHEET, metric=METRIC,
                                   project_config={"grade_scale": "exam"})
        applied.assert_called_once_with(SHEET, 100.0, {"grade_scale": "exam"})
        assert judge.seen == TABLE
        details = row["metrics"][METRIC]["details"]
        assert details["rubric_id"] == "rub-1" and details["graph_revision_id"] == REV
        assert details["grade_scale_used"] == TABLE and "grade_scale_sha256" not in details
        assert "grade_scale_replayed" not in details
        assert details["total_score"] == 60  # the judge's own fields stay

    def test_a_replay_grades_with_the_recorded_key(self):
        judge = _SheetJudge()
        recorded = {**TABLE, "thresholds": [5 * i for i in range(1, 19)]}
        params = {"rubric_selector": {"graph_revisions": {"task-1": {
            "rubric_id": "rub-1", "revision_id": REV, "replay": True, "grade_scale_used": recorded}}}}
        scale, replayed = sheet_grade_scale(SHEET, params, {"grade_scale": "exam"})
        assert replayed and scale == recorded
        with patch("rubric_structure.applied_grade_scale", side_effect=AssertionError("not asked")):
            row = inline_judge_row(judge, evaluator=_evaluator(), task_data={}, prediction="P",
                                   metric_params=params, row={}, task_rubric=SHEET, metric=METRIC)
        assert judge.seen == recorded
        assert row["metrics"][METRIC]["details"]["grade_scale_replayed"] is True

    def test_a_judge_that_takes_no_key_records_none_and_is_not_replayable(self):
        class KeyBlind(_SheetJudge):
            def compute(self, *, ai_service, judge_model, temperature, max_tokens, thinking_budget,
                        reasoning_effort, task_data, prediction, metric_params, task_rubric=None,
                        run_index=0, seed=None, max_output_tokens=None):
                return {"score": 0.6}

        with patch("rubric_structure.applied_grade_scale", return_value=TABLE):
            row = inline_judge_row(KeyBlind(), evaluator=_evaluator(), task_data={}, prediction="P",
                                   metric_params={}, row={}, task_rubric=SHEET, metric=METRIC)
        details = row["metrics"][METRIC]["details"]
        assert details["rubric_id"] == "rub-1" and details["graph_revision_id"] == REV
        assert "grade_scale_used" not in details and "grade_scale_replayed" not in details
        assert replay_pin(row["metrics"], METRIC) == (None, "no_recorded_grade_scale")

    def test_a_judge_without_a_sheet_gets_no_key_and_no_stamp(self):
        judge = _SheetJudge()
        row = inline_judge_row(judge, evaluator=_evaluator(), task_data={}, prediction="P",
                               metric_params={}, row={}, metric=METRIC)
        assert judge.seen is None
        assert "rubric_id" not in row["metrics"][METRIC]["details"]

    def test_a_failed_row_is_not_stamped(self):
        class Failing(_SheetJudge):
            def compute(self, **kwargs):
                return {"error": True, "error_message": "boom"}

        with patch("rubric_structure.applied_grade_scale", return_value=TABLE):
            row = inline_judge_row(Failing(), evaluator=_evaluator(), task_data={}, prediction="P",
                                   metric_params={}, row={}, task_rubric=SHEET, metric=METRIC)
        assert "details" not in row["metrics"][METRIC]
