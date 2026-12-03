"""The 40 % Notenschlüssel a project gets with its first grading-sheet method.

``rubric_structure.with_sheet_default_grade_scale`` decides it for every
writer of ``evaluation_config``: a project created from 2.109 on (marked with
``SHEET_DEFAULT_MARKER_KEY``) that starts to grade on a sheet without a key
of its own gets the ``uebungsklausur`` key (pass at 40 %). A project created
before, or one that already grades on a sheet or with another method on the
platform default (no key, 50 %), keeps it, and a key someone chose is never
replaced.
"""

import copy

import pytest
from grade_scale_history import GRADE_SCALE_KEY, HISTORY_KEY
from rubric_structure import (
    GRADE_SCALE_PRESETS,
    SHEET_DEFAULT_GRADE_PRESET,
    SHEET_DEFAULT_MARKER_KEY,
    grade_for_rubric,
    grade_scale_from_preset,
    grade_scale_is_default,
    grades_on_sheet,
    normalize_grade_scale,
    register_key_grading_metric,
    register_own_scale_metric,
    resolve_grade_scale,
    unregister_key_grading_metric,
    unregister_own_scale_metric,
    with_sheet_default_grade_scale,
    with_sheet_default_marker,
)
from task_rubric_resolution import (
    register_sheet_judge_metric,
    unregister_sheet_judge_metric,
)

RUBRIC_JUDGE = {"id": "r1", "metric": "llm_judge_rubric", "enabled": True}
HUMAN_SHEET = {"id": "k1", "metric": "korrektur_custom", "enabled": True}
FALLOESUNG = {"id": "f1", "metric": "llm_judge_falloesung", "enabled": True}
BLEU = {"id": "b1", "metric": "bleu", "enabled": True}

OWN_SCALE_JUDGE = "test_own_scale_sheet_judge"


MARK = {SHEET_DEFAULT_MARKER_KEY: "uebungsklausur"}


def _config(*configs, **extra):
    return {"evaluation_configs": [dict(c) for c in configs], **extra}


def _marked(*configs, **extra):
    """A stored document of a project created from 2.109 on."""
    return {**_config(*configs, **extra), **MARK}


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
            reads = {
                "metric": OWN_SCALE_JUDGE,
                "metric_parameters": {"use_task_rubric": True},
            }
            own = {"metric": OWN_SCALE_JUDGE, "metric_parameters": {}}
            assert grades_on_sheet(_config(reads))
            assert not grades_on_sheet(_config(own))
        finally:
            unregister_sheet_judge_metric(OWN_SCALE_JUDGE)


class TestWithSheetDefaultGradeScale:
    def test_the_first_sheet_method_brings_the_40_percent_key(self):
        stored = _marked({**BLEU, "enabled": False})
        written = _marked(BLEU, RUBRIC_JUDGE)
        snapshot = copy.deepcopy((stored, written))

        out = with_sheet_default_grade_scale(stored, written)

        assert out[GRADE_SCALE_KEY] == {
            **grade_scale_from_preset("uebungsklausur"),
            "origin": "default",
        }
        assert out["evaluation_configs"] == written["evaluation_configs"]
        # Pure: neither input is touched.
        assert (stored, written) == snapshot

    def test_a_new_project_without_a_stored_document(self):
        out = with_sheet_default_grade_scale(None, _marked(HUMAN_SHEET))
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_project_that_already_grades_on_a_sheet_keeps_the_platform_default(self):
        """The projects that grade on a sheet without a key keep 50 %."""
        stored = _marked(RUBRIC_JUDGE)
        written = _marked(RUBRIC_JUDGE, HUMAN_SHEET)
        assert with_sheet_default_grade_scale(stored, written) is written
        assert GRADE_SCALE_KEY not in written

    def test_a_switched_off_sheet_method_counts_as_already_grading_on_a_sheet(self):
        stored = _marked({**RUBRIC_JUDGE, "enabled": False})
        written = _config(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale(stored, written) is written

    def test_a_write_without_a_sheet_method_changes_nothing(self):
        written = _config(FALLOESUNG)
        assert with_sheet_default_grade_scale(MARK, written) is written

    @pytest.mark.parametrize("preset", ["standard", "uebungsklausur"])
    def test_a_written_key_is_never_replaced(self, preset):
        key = grade_scale_from_preset(preset)
        written = _config(RUBRIC_JUDGE, grade_scale=key)
        assert with_sheet_default_grade_scale(MARK, written) is written

    def test_a_stored_key_is_never_replaced(self):
        """Also when the written document lost it (a whole-document rebuild)."""
        stored = _marked(BLEU, grade_scale=grade_scale_from_preset("standard"))
        written = _config(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale(stored, written) is written

    @pytest.mark.parametrize("sent", [None, {"preset": "custom"}])
    def test_a_request_that_sends_a_key_made_its_choice(self, sent):
        """An explicit null in the body clears the key on purpose."""
        written = _config(RUBRIC_JUDGE)
        body = {
            "evaluation_configs": written["evaluation_configs"],
            GRADE_SCALE_KEY: sent,
        }
        assert with_sheet_default_grade_scale(MARK, written, body) is written

    def test_a_body_without_a_key_is_no_choice(self):
        written = _config(RUBRIC_JUDGE)
        body = {"evaluation_configs": written["evaluation_configs"]}
        out = with_sheet_default_grade_scale(MARK, written, body)
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_key_someone_set_and_cleared_stays_cleared(self):
        trail = [
            {"from": None, "to": {"preset": "standard"}},
            {"from": {"preset": "standard"}, "to": None},
        ]
        stored = _marked(BLEU, **{HISTORY_KEY: trail})
        assert with_sheet_default_grade_scale(stored, _config(RUBRIC_JUDGE)) == _config(
            RUBRIC_JUDGE
        )
        written = _marked(RUBRIC_JUDGE, **{HISTORY_KEY: trail})
        assert with_sheet_default_grade_scale(None, written) is written

    def test_a_sheet_judge_on_its_own_scale_gets_no_key(self, own_scale_sheet_judge):
        written = _config(own_scale_sheet_judge)
        assert with_sheet_default_grade_scale(MARK, written) is written

    def test_a_project_created_before_never_gets_the_key(self):
        """No mark: the 297 projects without a key keep 50 %."""
        written = _config(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale({}, written) is written
        assert with_sheet_default_grade_scale(_config(BLEU), written) is written

    def test_the_mark_counts_on_the_stored_document(self):
        """A written mark marks only a project being created (no stored
        document); a request cannot mark a project created before."""
        written = _marked(RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale({}, written) is written
        assert with_sheet_default_grade_scale(None, _config(RUBRIC_JUDGE)) == _config(
            RUBRIC_JUDGE
        )

    def test_a_project_graded_by_falloesung_keeps_its_key(self):
        """Falllösung reads the key, so a sheet judge added later does not
        move the grades it already gave (``key_graded``), and a caller that
        did not check keeps the project on its key too."""
        stored = _marked(FALLOESUNG)
        written = _marked(FALLOESUNG, RUBRIC_JUDGE)
        assert with_sheet_default_grade_scale(stored, written, key_graded=True) is written
        assert with_sheet_default_grade_scale(stored, written) is written

    def test_a_falloesung_method_without_gradings_does_not_hold_the_key_back(self):
        """No stored grade can move, so the new exam gets the 40 % key."""
        out = with_sheet_default_grade_scale(
            _marked(FALLOESUNG), _marked(FALLOESUNG, RUBRIC_JUDGE), key_graded=False
        )
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_an_unmarked_project_never_gets_the_key_without_gradings_either(self):
        written = _config(FALLOESUNG, RUBRIC_JUDGE)
        assert (
            with_sheet_default_grade_scale(_config(FALLOESUNG), written, key_graded=False)
            is written
        )

    @pytest.mark.parametrize(
        "metric", ["bleu", "rouge", "exact_match", "llm_judge_classic"]
    )
    def test_a_metric_without_notenpunkte_does_not_block_it(self, metric):
        """BLEU and the like give no grade off the key, so nothing moves."""
        method = {"id": "m1", "metric": metric, "enabled": True}
        out = with_sheet_default_grade_scale(
            _marked(method), _marked(method, RUBRIC_JUDGE)
        )
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_the_falloesung_korrektur_keeps_its_key(self):
        stored = _marked(
            {"id": "kf", "metric": "korrektur_falloesung", "enabled": True}
        )
        written = {
            **stored,
            "evaluation_configs": stored["evaluation_configs"] + [RUBRIC_JUDGE],
        }
        assert with_sheet_default_grade_scale(stored, written) is written

    def test_a_registered_key_grading_metric_keeps_its_key(self):
        metric = "test_overlay_key_grading_metric"
        method = {"id": "x1", "metric": metric, "enabled": True}
        register_key_grading_metric(metric)
        try:
            written = _marked(method, RUBRIC_JUDGE)
            assert with_sheet_default_grade_scale(_marked(method), written) is written
        finally:
            unregister_key_grading_metric(metric)
        out = with_sheet_default_grade_scale(
            _marked(method), _marked(method, RUBRIC_JUDGE)
        )
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_method_on_its_own_scale_does_not_block_it(self, own_scale_sheet_judge):
        stored = _marked(own_scale_sheet_judge)
        out = with_sheet_default_grade_scale(
            stored, _marked(own_scale_sheet_judge, RUBRIC_JUDGE)
        )
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_a_switched_off_method_reads_no_key(self):
        stored = _marked({**FALLOESUNG, "enabled": False})
        out = with_sheet_default_grade_scale(stored, _marked(RUBRIC_JUDGE))
        assert out[GRADE_SCALE_KEY]["preset"] == "uebungsklausur"

    def test_not_a_document(self):
        assert with_sheet_default_grade_scale(MARK, None) is None
        assert with_sheet_default_grade_scale(MARK, "x") == "x"


def test_the_marker_is_stamped_on_a_copy():
    config = _config(BLEU)
    out = with_sheet_default_marker(config)
    assert out == {**config, SHEET_DEFAULT_MARKER_KEY: "uebungsklausur"}
    assert SHEET_DEFAULT_MARKER_KEY not in config
    assert with_sheet_default_marker(None) == MARK


# A sheet's own (absolute) key: passes at 20 of 100 points (4th threshold).
SHEET_KEY = {
    "unit": "BE",
    "thresholds": [5 * i for i in range(1, 19)],
    "rounding": "floor",
    "pass_grade": 4,
}


class TestDefaultKeyPrecedence:
    """The default key yields to a sheet's own key; a chosen key does not."""

    def _default_config(self):
        return with_sheet_default_grade_scale(None, _marked(RUBRIC_JUDGE))

    def test_the_written_key_is_marked_as_the_default(self):
        assert grade_scale_is_default(self._default_config()[GRADE_SCALE_KEY])

    def test_a_sheet_key_grades_over_the_default(self):
        config = self._default_config()
        sheet = {"grade_scale": SHEET_KEY, "total_points": 100}
        assert resolve_grade_scale(config, sheet) is SHEET_KEY
        assert grade_for_rubric(sheet, 20, 100.0, config) == (4, True, "rubric")

    def test_without_a_sheet_key_the_default_grades_at_40_percent(self):
        config = self._default_config()
        assert grade_for_rubric(None, 40, 100.0, config) == (4, True, "project")
        assert grade_for_rubric(None, 39, 100.0, config)[:2] == (3, False)
        assert resolve_grade_scale(config)["preset"] == "uebungsklausur"

    def test_a_chosen_key_grades_over_a_sheet_key(self):
        config = {GRADE_SCALE_KEY: grade_scale_from_preset("uebungsklausur")}
        sheet = {"grade_scale": SHEET_KEY, "total_points": 100}
        assert grade_for_rubric(sheet, 20, 100.0, config) == (2, False, "project")

    def test_normalizing_keeps_only_the_default_origin(self):
        scale = grade_scale_from_preset("uebungsklausur")
        assert (
            normalize_grade_scale({**scale, "origin": "default"})["origin"] == "default"
        )
        assert "origin" not in normalize_grade_scale({**scale, "origin": "user"})
