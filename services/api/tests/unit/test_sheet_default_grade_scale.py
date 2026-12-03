"""The 40 % Notenschlüssel a project gets with its first grading-sheet method.

``rubric_structure.with_sheet_default_grade_scale`` decides it for every
writer of ``evaluation_config``: a project that starts to grade on a sheet
without a key of its own gets the ``uebungsklausur`` key (pass at 40 %),
while a project that already grades on a sheet with the platform default
(no key, 50 %) keeps it, and a key someone chose is never replaced.
"""

import copy

import pytest

from grade_scale_history import GRADE_SCALE_KEY, HISTORY_KEY
from rubric_structure import (
    GRADE_SCALE_PRESETS,
    SHEET_DEFAULT_GRADE_PRESET,
    grade_scale_from_preset,
    grades_on_sheet,
    register_own_scale_metric,
    unregister_own_scale_metric,
    with_sheet_default_grade_scale,
)
from task_rubric_resolution import register_sheet_judge_metric, unregister_sheet_judge_metric

RUBRIC_JUDGE = {"id": "r1", "metric": "llm_judge_rubric", "enabled": True}
HUMAN_SHEET = {"id": "k1", "metric": "korrektur_custom", "enabled": True}
FALLOESUNG = {"id": "f1", "metric": "llm_judge_falloesung", "enabled": True}
BLEU = {"id": "b1", "metric": "bleu", "enabled": True}

OWN_SCALE_JUDGE = "test_own_scale_sheet_judge"


def _config(*configs, **extra):
    return {"evaluation_configs": [dict(c) for c in configs], **extra}


@pytest.fixture
def own_scale_sheet_judge():
    """A judge that reads the sheet but grades on a scale of its own (the
    French feedback judge in the extended edition)."""
    register_sheet_judge_metric(OWN_SCALE_JUDGE)
    register_own_scale_metric(OWN_SCALE_JUDGE)
    yield {
        "id": "o1",
        "metric": OWN_SCALE_JUDGE,
        "enabled": True,
        "metric_parameters": {"use_task_rubric": True},
    }
    unregister_own_scale_metric(OWN_SCALE_JUDGE)
    unregister_sheet_judge_metric(OWN_SCALE_JUDGE)


def test_the_default_is_the_40_percent_preset():
    assert SHEET_DEFAULT_GRADE_PRESET == "uebungsklausur"
    scale = grade_scale_from_preset(SHEET_DEFAULT_GRADE_PRESET)
    assert scale["thresholds"][3] == 40
    assert scale["pass_grade"] == 4
    assert scale["thresholds"] == GRADE_SCALE_PRESETS["uebungsklausur"]


class TestGradesOnSheet:
    def test_sheet_methods(self):
        assert grades_on_sheet(_config(RUBRIC_JUDGE))
        assert grades_on_sheet(_config(HUMAN_SHEET))
        assert grades_on_sheet(_config(BLEU, RUBRIC_JUDGE))

    def test_a_switched_off_sheet_method_counts(self):
        assert grades_on_sheet(_config({**RUBRIC_JUDGE, "enabled": False}))

    def test_no_sheet_method(self):
        assert not grades_on_sheet(None)
        assert not grades_on_sheet({})
        assert not grades_on_sheet({"evaluation_configs": "nope"})
        assert not grades_on_sheet(_config(FALLOESUNG, BLEU))

    def test_a_sheet_judge_on_its_own_scale_does_not_count(self, own_scale_sheet_judge):
        assert not grades_on_sheet(_config(own_scale_sheet_judge))

    def test_a_registered_judge_counts_only_when_it_reads_the_sheet(self):
        register_sheet_judge_metric(OWN_SCALE_JUDGE)
        try:
            reads = {"metric": OWN_SCALE_JUDGE, "metric_parameters": {"use_task_rubric": True}}
            own = {"metric": OWN_SCALE_JUDGE, "metric_parameters": {}}
            assert grades_on_sheet(_config(reads))
            assert not grades_on_sheet(_config(own))
        finally:
            unregister_sheet_judge_metric(OWN_SCALE_JUDGE)


class TestWithSheetDefaultGradeScale:
    def test_the_first_sheet_method_brings_the_40_percent_key(self):
        stored = _config(BLEU)
        written = _config(BLEU, RUBRIC_JUDGE)
        snapshot = copy.deepcopy((stored, written))

        out = with_sheet_default_grade_scale(stored, written)

        assert out[GRADE_SCALE_KEY] == grade_scale_from_preset("uebungsklausur")
        assert out["evaluation_configs"] == written["evaluation_configs"]
        # Pure: neither input is touched.
        assert (stored, written) == snapshot

    def test_a_new_project_without_a_stored_document(self):
        out = with_sheet_default_grade_scale(None, _config(HUMAN_SHEET))
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_project_that_already_grades_on_a_sheet_keeps_the_platform_default(self):
        """The projects that grade on a sheet without a key keep 50 %."""
        stored = _config(RUBRIC_JUDGE)
        written = _config(RUBRIC_JUDGE, HUMAN_SHEET)
        assert with_sheet_default_grade_scale(stored, written) is written
        assert GRADE_SCALE_KEY not in written

    def test_a_switched_off_sheet_method_counts_as_already_grading_on_a_sheet(self):
        stored = _config({**RUBRIC_JUDGE, "enabled": False})
        written = _config(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale(stored, written) is written

    def test_a_write_without_a_sheet_method_changes_nothing(self):
        written = _config(FALLOESUNG)
        assert with_sheet_default_grade_scale({}, written) is written

    @pytest.mark.parametrize("preset", ["standard", "uebungsklausur"])
    def test_a_written_key_is_never_replaced(self, preset):
        key = grade_scale_from_preset(preset)
        written = _config(RUBRIC_JUDGE, grade_scale=key)
        assert with_sheet_default_grade_scale({}, written) is written

    def test_a_stored_key_is_never_replaced(self):
        """Also when the written document lost it (a whole-document rebuild)."""
        stored = _config(BLEU, grade_scale=grade_scale_from_preset("standard"))
        written = _config(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale(stored, written) is written

    @pytest.mark.parametrize("sent", [None, {"preset": "custom"}])
    def test_a_request_that_sends_a_key_made_its_choice(self, sent):
        """An explicit null in the body clears the key on purpose."""
        written = _config(RUBRIC_JUDGE)
        body = {"evaluation_configs": written["evaluation_configs"], GRADE_SCALE_KEY: sent}
        assert with_sheet_default_grade_scale({}, written, body) is written

    def test_a_body_without_a_key_is_no_choice(self):
        written = _config(RUBRIC_JUDGE)
        body = {"evaluation_configs": written["evaluation_configs"]}
        out = with_sheet_default_grade_scale({}, written, body)
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_key_someone_set_and_cleared_stays_cleared(self):
        trail = [{"from": None, "to": {"preset": "standard"}}, {"from": {"preset": "standard"}, "to": None}]
        stored = _config(BLEU, **{HISTORY_KEY: trail})
        assert with_sheet_default_grade_scale(stored, _config(RUBRIC_JUDGE)) == _config(RUBRIC_JUDGE)
        written = _config(RUBRIC_JUDGE, **{HISTORY_KEY: trail})
        assert with_sheet_default_grade_scale(None, written) is written

    def test_a_sheet_judge_on_its_own_scale_gets_no_key(self, own_scale_sheet_judge):
        written = _config(own_scale_sheet_judge)
        assert with_sheet_default_grade_scale({}, written) is written

    def test_not_a_document(self):
        assert with_sheet_default_grade_scale({}, None) is None
        assert with_sheet_default_grade_scale({}, "x") == "x"
