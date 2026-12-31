"""A grading of a sheet that carries a solution graph records the immutable
graph revision it was graded with (core 2.141): ``_stamp_rubric_result``
puts the sheet's ``graph_revision_id`` on the judge result and the row
builder keeps it in ``details`` next to ``rubric_id``. A sheet without a
graph adds nothing."""

from types import SimpleNamespace

import tasks  # noqa: F401  isort: skip  (resolves the tasks/evaluator import cycle)

from evaluation.cell_evaluator import _stamp_rubric_result
from tasks import _build_multidim_judge_row_metrics

REVISION = "a" * 64


def _result():
    return {
        "scores": {"s01_x": {"score": 80, "max": 100, "reason": "ok"}},
        "total_score": 80.0,
        "total_max": 100.0,
        "overall_assessment": "solide",
    }


def _sheet(revision):
    return SimpleNamespace(
        id="rub-1",
        generator_model_id=None,
        graph_revision_id=revision,
        criteria={"s01_x": {"name": "X", "max_score": 100}},
        total_points=100.0,
        grade_scale=None,
    )


def test_a_graph_sheet_stamps_its_revision_into_the_row():
    result, prompts = _result(), {}
    _stamp_rubric_result(result, prompts, _sheet(REVISION))
    assert result["rubric_id"] == "rub-1" and result["graph_revision_id"] == REVISION
    metrics, _ = _build_multidim_judge_row_metrics(result, "llm_judge_rubric", None)
    details = metrics["llm_judge_rubric"]["details"]
    assert details["rubric_id"] == "rub-1"
    assert details["graph_revision_id"] == REVISION


def test_a_sheet_without_a_graph_adds_nothing():
    result = _result()
    _stamp_rubric_result(result, {}, _sheet(None))
    assert "graph_revision_id" not in result
    metrics, _ = _build_multidim_judge_row_metrics(result, "llm_judge_rubric", None)
    assert "graph_revision_id" not in metrics["llm_judge_rubric"]["details"]


# The exam's own Notenschlüssel wins over the sheet's (rubric_structure.
# resolve_grade_scale) and may change after a grading. Expected grades are
# counted by hand: a grade is the number of thresholds at or below the points.
TASK = "task-1"
#: 5, 10, ..., 90 percent: 80 of 100 points reach 16 thresholds.
EXAM_KEY_AT_GRADING = {"unit": "percent", "thresholds": [5 * i for i in range(1, 19)]}
#: 15, 20, ..., 100 percent: 80 of 100 points reach 14 thresholds.
EXAM_KEY_LATER = {"unit": "percent", "thresholds": [10 + 5 * i for i in range(1, 19)]}


def _pinned_sheet():
    sheet = _sheet(REVISION)
    sheet.task_id = TASK
    return sheet


def _pin(**extra):
    entry = {"rubric_id": "rub-1", "revision_id": REVISION, **extra}
    return {"rubric_selector": {"graph_revisions": {TASK: entry}}}


def _details(result):
    metrics, _ = _build_multidim_judge_row_metrics(result, "llm_judge_rubric", None)
    return metrics["llm_judge_rubric"]["details"]


def test_a_grading_records_the_key_table_it_used():
    result = _result()
    _stamp_rubric_result(result, {}, _pinned_sheet(), {"grade_scale": EXAM_KEY_AT_GRADING})
    details = _details(result)
    assert details["grade_points"] == 16
    used = details["grade_scale_used"]
    assert used["source"] == "project"
    assert used["thresholds"] == [5 * i for i in range(1, 19)]
    assert len(details["grade_scale_sha256"]) == 64
    # An unpinned grading is no replay.
    assert "grade_scale_replayed" not in details


def test_a_pinned_replay_keeps_its_grade_after_the_exam_key_changed():
    graded = _result()
    _stamp_rubric_result(graded, {}, _pinned_sheet(), {"grade_scale": EXAM_KEY_AT_GRADING})
    recorded = _details(graded)

    replay = _result()
    pin = _pin(grade_scale_used=recorded["grade_scale_used"])
    _stamp_rubric_result(replay, {}, _pinned_sheet(), {"grade_scale": EXAM_KEY_LATER}, pin)
    details = _details(replay)
    assert details["grade_points"] == recorded["grade_points"] == 16
    assert details["grade_scale_replayed"] is True
    assert details["grade_scale_sha256"] == recorded["grade_scale_sha256"]
    assert details["grade_scale_source"] == "project"


def test_a_pin_without_a_recorded_key_grades_with_todays_and_says_so():
    for pin in (_pin(), _pin(grade_scale_used={"thresholds": [1, 2]})):
        result = _result()
        _stamp_rubric_result(result, {}, _pinned_sheet(), {"grade_scale": EXAM_KEY_LATER}, pin)
        details = _details(result)
        assert details["grade_points"] == 14
        assert details["grade_scale_replayed"] is False
        assert details["grade_scale_replay_reason"] == "grade_scale_not_recorded"
