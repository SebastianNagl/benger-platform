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
