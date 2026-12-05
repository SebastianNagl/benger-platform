"""What a rubric judge row records about the code that graded it.

* every row of the multi-dim / rubric lane names the deployed version and
  the SHA-256 of the modules that set its points (verifier, checklist
  scoring, evaluator): ``judge_prompts_used.grading_code``;
* it names how the sheet was bound (requirement lane or step lane, and
  why): ``judge_prompts_used.rubric_binding``;
* a judgment that leaves a step unscored is retried and then an error, so
  the step never counts 0 points silently.
"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import ml_evaluation
from ml_evaluation.grading_provenance import SCORING_MODULES, grading_code, module_sha256
from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator
from rubric_structure import criteria_from_structure, normalize_structure


def _structure(with_requirements=False):
    nodes = [
        {"id": "a", "level": 0, "kind": "section", "label": "I.", "title": "Teil eins"},
        {"id": "s1", "level": 1, "kind": "step", "label": "", "title": "Zulässigkeit", "max_score": 1},
        {"id": "s2", "level": 1, "kind": "step", "label": "", "title": "Begründetheit", "max_score": 1.5},
    ]
    if with_requirements:
        nodes[1]["requirements"] = [{"text": "Rechtsweg", "points": 0.5}, {"text": "Klageart", "points": 0.5}]
        nodes[2]["requirements"] = [{"text": "Ermächtigung", "points": 1}, {"text": "Ermessen", "points": 0.5}]
    return normalize_structure({"version": 1, "nodes": nodes})


def _row(with_requirements=False):
    structure = _structure(with_requirements)
    return SimpleNamespace(
        id="rubric-1", structure=structure, criteria=criteria_from_structure(structure),
        total_points=2.5, title=None, grade_scale=None, generation_metadata=None, generator_model_id=None,
    )


def _judge():
    return LLMJudgeEvaluator(
        ai_service=MagicMock(), judge_model="gpt-5.4-mini", custom_prompt_template="{prediction}"
    )


ANSWER = "Der Verwaltungsrechtsweg ist eröffnet. Die Klage ist begründet."


def _answer(scores):
    return {"success": True, "content": json.dumps({"scores": scores}), "usage": {}, "metadata": {}}


class TestGradingCode:
    def test_each_scoring_module_is_hashed_as_deployed(self):
        package = Path(ml_evaluation.__file__).parent
        code = grading_code()
        assert set(SCORING_MODULES) == {"evidence_check", "checklist_scoring", "llm_judge_evaluator"}
        for name in SCORING_MODULES:
            expected = hashlib.sha256((package / f"{name}.py").read_bytes()).hexdigest()
            assert code[f"{name}_sha256"] == expected

    def test_a_module_that_cannot_be_read_has_no_hash(self):
        assert module_sha256("no_such_module_here") is None

    def test_the_deployed_version_comes_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("BENGER_APP_VERSION", " v20261204-aaaaaaa-bbbbbbb ")
        assert grading_code()["app_version"] == "v20261204-aaaaaaa-bbbbbbb"
        monkeypatch.delenv("BENGER_APP_VERSION")
        assert grading_code()["app_version"] is None


class TestRubricBinding:
    def test_a_sheet_without_requirements_is_graded_per_step(self):
        ev = _judge()
        ev.bind_task_rubric(_row(), margin_notes=False)
        assert ev.checklist is None
        assert ev.rubric_binding == {"unit": "binary", "lane": "step", "spec_source": None, "reason": "no_requirements"}

    def test_a_sheet_with_requirements_takes_the_requirement_lane(self):
        ev = _judge()
        ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False)
        assert ev.checklist is not None
        assert ev.rubric_binding == {"unit": "binary", "lane": "requirement", "spec_source": "outline"}

    def test_the_step_unit_is_recorded_as_the_reason(self):
        ev = _judge()
        ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False, score_unit="step")
        assert ev.checklist is None
        assert ev.rubric_binding["reason"] == "unit_step"
        assert ev.rubric_binding["unit"] == "step"

    def test_an_unknown_unit_is_recorded_as_the_reason(self):
        ev = _judge()
        ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False, score_unit="rating")
        assert ev.checklist is None
        assert ev.rubric_binding["reason"] == "unit_unknown"

    def test_unusable_scoring_data_falls_back_with_its_problem_recorded(self):
        ev = _judge()
        with patch.object(LLMJudgeEvaluator, "configure_checklist", side_effect=ValueError("broken spec")):
            ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False)
        assert ev.checklist is None
        assert ev.rubric_binding["lane"] == "step"
        assert ev.rubric_binding["reason"] == "spec_unusable"
        assert ev.rubric_binding["problems"] == ["the outline: ValueError: broken spec"]

    def test_an_unreadable_outline_is_recorded(self):
        ev = _judge()
        with patch("rubric_structure.checklist_spec_from_structure", side_effect=KeyError("nodes")):
            ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False)
        assert ev.checklist is None
        assert ev.rubric_binding["reason"] == "outline_unreadable"
        assert ev.rubric_binding["problems"] == ["the outline: KeyError: 'nodes'"]


class TestRowProvenance:
    def test_a_step_lane_row_records_the_code_and_the_binding(self, monkeypatch):
        monkeypatch.setenv("BENGER_APP_VERSION", "v20261204-aaaaaaa-bbbbbbb")
        ev = _judge()
        ev.bind_task_rubric(_row(), margin_notes=False)
        ev.ai_service.generate_structured.return_value = _answer(
            {key: {"score": 0, "evidence": "", "reason": ""} for key in ev.custom_criteria}
        )
        result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction=ANSWER)
        assert not result.get("error")
        used = result["_judge_prompts_used"]
        assert used["grading_code"] == grading_code()
        assert used["grading_code"]["app_version"] == "v20261204-aaaaaaa-bbbbbbb"
        assert used["rubric_binding"]["lane"] == "step"

    def test_a_requirement_lane_row_records_the_code_and_the_binding(self):
        ev = _judge()
        ev.bind_task_rubric(_row(with_requirements=True), margin_notes=False)
        ev.ai_service.generate_structured.return_value = _answer({})
        with patch("ml_evaluation.llm_judge_evaluator.time.sleep"):
            result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction=ANSWER)
        # The answer scores nothing, so the row is an error; it still says
        # which code and which binding produced it.
        assert result["error"] is True
        used = result["_judge_prompts_used"]
        assert used["grading_code"] == grading_code()
        assert used["rubric_binding"] == {"unit": "binary", "lane": "requirement", "spec_source": "outline"}

    def test_an_unbound_judge_records_no_binding(self):
        ev = LLMJudgeEvaluator(
            ai_service=MagicMock(), judge_model="gpt-4o",
            custom_criteria={"a": {"name": "A", "max_score": 2}},
            custom_prompt_template="{prediction}",
        )
        ev.ai_service.generate_structured.return_value = _answer({"a": {"score": 1, "reason": ""}})
        result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction="x")
        assert "rubric_binding" not in result["_judge_prompts_used"]
        assert result["_judge_prompts_used"]["grading_code"] == grading_code()


class TestUnscoredSteps:
    def _bound(self):
        ev = _judge()
        ev.bind_task_rubric(_row(), margin_notes=False)
        return ev, list(ev.custom_criteria)

    def test_a_missing_step_is_retried_with_its_key_named(self):
        ev, (first, second) = self._bound()
        partial = _answer({first: {"score": 1, "evidence": "Der Verwaltungsrechtsweg ist eröffnet.", "reason": ""}})
        complete = _answer({
            first: {"score": 1, "evidence": "Der Verwaltungsrechtsweg ist eröffnet.", "reason": ""},
            second: {"score": 1, "evidence": "Die Klage ist begründet.", "reason": ""},
        })
        ev.ai_service.generate_structured.side_effect = [partial, complete]
        with patch("ml_evaluation.llm_judge_evaluator.time.sleep"):
            result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction=ANSWER)
        assert not result.get("error")
        assert result["total_score"] == 2.0
        (retry,) = result["_call_metadata"]["judge_retries"]
        assert retry == {"attempt": 1, "error_type": "missing_keys", "missing": 1}
        second_prompt = ev.ai_service.generate_structured.call_args_list[1].kwargs["prompt"]
        assert f"scores.{second}" in second_prompt
        assert f"scores.{first}," not in second_prompt

    @pytest.mark.parametrize("entry", [None, {}, {"score": None}, {"reason": "nur Begründung"}, True, "2"])
    def test_an_entry_without_a_score_counts_as_missing(self, entry):
        ev, (first, second) = self._bound()
        scores = {first: {"score": 0, "evidence": "", "reason": ""}}
        if entry is not None:
            scores[second] = entry
        ev.ai_service.generate_structured.return_value = _answer(scores)
        with patch("ml_evaluation.llm_judge_evaluator.time.sleep"):
            result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction=ANSWER)
        assert result["error"] is True
        assert result["_call_metadata"]["error_type"] == "parse_error"
        assert result["error_message"] == f"judge response lacks scored items: {second}"
        assert ev.ai_service.generate_structured.call_count == ev.max_retries

    def test_a_bare_number_is_a_score(self):
        ev, (first, second) = self._bound()
        ev.ai_service.generate_structured.return_value = _answer(
            {first: 0, second: {"score": 0, "evidence": "", "reason": ""}}
        )
        result = ev._evaluate_multidim_single_call(context="", ground_truth="", prediction=ANSWER)
        assert not result.get("error")
        assert ev.ai_service.generate_structured.call_count == 1
