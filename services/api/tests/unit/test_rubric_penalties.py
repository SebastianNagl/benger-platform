"""Unit suite for ``rubric_penalties``: the penalty lines of a grading sheet,
the check of a grader's decisions and the grade with penalties.

Pinned here:
  * the document contract (points and/or knockout, fixed and up-to lines,
    stable keys, unknown fields refused, no lines = no penalties)
  * applying penalties: a reason for every applied line, exact points on a
    fixed line, 0..max on an up-to line, unknown keys refused
  * the grade: gross, net floored at 0, net points graded with the key
  * a cardinal error (``knockout``) is a deduction computed from the key:
    exactly the points down to the highest half-point score graded one
    below the pass grade, 0 when already there, never below 0, at grade-band
    boundaries, under both presets, every rounding mode, a custom key and
    the exam key over the sheet's, recorded on its line and in the totals
  * a stored grading regraded under a new key equals a fresh grading
  * without penalties the grade is exactly ``grade_for_rubric``'s
"""

from types import SimpleNamespace

import pytest

from rubric_penalties import (
    MAX_PENALTY_LINES,
    PenaltyApplicationError,
    PenaltyOutcome,
    apply_penalties,
    grade_with_penalties,
    has_knockout,
    has_penalties,
    knockout_deduction,
    knockout_grade_cap,
    normalize_penalties,
    penalties_equal,
    penalties_without_guidance,
    regrade_with_penalties,
    total_penalty_points,
    validate_penalties,
)
from rubric_structure import ROUNDING_MODES, grade_for_rubric, grade_scale_from_preset


def _doc(*lines):
    return {"version": 1, "lines": list(lines)}


def _sheet(total=100.0, grade_scale=None):
    return SimpleNamespace(total_points=total, grade_scale=grade_scale)


TRENNUNG = {
    "key": "p1",
    "text": "Verstoß gegen das Trennungs- und Abstraktionsprinzip",
    "points": 0,
    "knockout": True,
}
STYLE = {
    "key": "p2",
    "text": "Grobe Mängel im Gutachtenstil",
    "points": 5,
    "mode": "up_to",
}
SANCTION = {"key": "p3", "text": "Unzulässige Sanktion gefordert", "points": 10}


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def test_no_penalties_is_valid_and_stored_as_null():
    assert validate_penalties(None) == []
    assert normalize_penalties(None) is None
    assert normalize_penalties(_doc()) is None
    assert normalize_penalties({"version": 1}) is None
    assert not has_penalties(None)


def test_a_full_document_normalizes_with_defaults():
    doc = _doc(
        {"text": "  Kardinalfehler  ", "points": 2.5},
        {
            "text": "Knockout",
            "knockout": True,
            "boundary": "  nur bei tragendem Fehler ",
            "hints": [" erkennbar an X ", "  "],
        },
    )
    assert validate_penalties(doc) == []
    assert normalize_penalties(doc) == {
        "version": 1,
        "lines": [
            {
                "key": "p1",
                "text": "Kardinalfehler",
                "points": 2.5,
                "mode": "fixed",
                "knockout": False,
                "boundary": None,
                "hints": [],
            },
            {
                "key": "p2",
                "text": "Knockout",
                "points": 0,
                "mode": "fixed",
                "knockout": True,
                "boundary": "nur bei tragendem Fehler",
                "hints": ["erkennbar an X"],
            },
        ],
    }


def test_keys_are_kept_and_new_lines_get_the_next_free_key():
    doc = _doc(
        {"key": "p3", "text": "A", "points": 1},
        {"text": "B", "points": 1},
        {"key": "own", "text": "C", "points": 1},
        {"text": "D", "points": 1},
    )
    keys = [line["key"] for line in normalize_penalties(doc)["lines"]]
    assert keys == ["p3", "p4", "own", "p5"]
    # Normalizing twice changes nothing.
    once = normalize_penalties(doc)
    assert normalize_penalties(once) == once


@pytest.mark.parametrize(
    "doc, fragment",
    [
        ([], "must be an object"),
        ({"lines": "x"}, "lines must be a list"),
        ({"version": 2, "lines": []}, "version must be 1"),
        ({"lines": [], "anchor": 1}, "unknown field(s) anchor"),
        (_doc("x"), "line 1: must be an object"),
        (_doc({"points": 1}), "text is required"),
        (_doc({"text": "  ", "points": 1}), "text is required"),
        (_doc({"text": "x" * 501, "points": 1}), "longer than 500"),
        (_doc({"text": "A", "points": -1}), "points must be 0 to 1000"),
        (_doc({"text": "A", "points": 1.25}), "half points"),
        (_doc({"text": "A", "points": True}), "points must be"),
        (_doc({"text": "A", "points": 1001}), "points must be 0 to 1000"),
        (_doc({"text": "A", "points": float("nan")}), "points must be"),
        (_doc({"text": "A"}), "must deduct points or be a cardinal error"),
        (
            _doc({"text": "A", "points": 0, "knockout": False}),
            "must deduct points or be a cardinal error",
        ),
        (
            _doc({"text": "A", "points": 0, "mode": "up_to", "knockout": True}),
            "needs points above 0",
        ),
        (_doc({"text": "A", "points": 1, "mode": "percent"}), "mode must be one of"),
        (
            _doc({"text": "A", "points": 1, "knockout": "yes"}),
            "knockout must be true or false",
        ),
        (_doc({"text": "A", "points": 1, "key": "P 1"}), "key must be"),
        (
            _doc(
                {"text": "A", "points": 1, "key": "p1"},
                {"text": "B", "points": 1, "key": "p1"},
            ),
            "already used by line 1",
        ),
        (_doc({"text": "A", "points": 1, "boundary": 3}), "boundary must be text"),
        (_doc({"text": "A", "points": 1, "boundary": "x" * 1001}), "longer than 1000"),
        (_doc({"text": "A", "points": 1, "hints": "x"}), "hints must be a list"),
        (_doc({"text": "A", "points": 1, "hints": ["x"] * 21}), "at most 20 hints"),
        (_doc({"text": "A", "points": 1, "hints": ["x" * 1001]}), "hint is longer"),
        (_doc({"text": "A", "points": 1, "step": "s1"}), "unknown field(s) step"),
    ],
)
def test_invalid_documents_are_refused(doc, fragment):
    errors = validate_penalties(doc)
    assert any(fragment in error for error in errors), errors


def test_too_many_lines_are_refused():
    doc = _doc(*({"text": f"L{i}", "points": 1} for i in range(MAX_PENALTY_LINES + 1)))
    assert any("at most 50 lines" in e for e in validate_penalties(doc))


def test_points_only_knockout_only_and_both_are_valid():
    doc = _doc(
        {"text": "points", "points": 3},
        {"text": "knockout", "knockout": True},
        {"text": "both", "points": 3, "knockout": True},
        {"text": "up to", "points": 5, "mode": "up_to", "knockout": True},
    )
    assert validate_penalties(doc) == []
    assert has_knockout(normalize_penalties(doc))
    assert total_penalty_points(normalize_penalties(doc)) == 11


def test_equality_ignores_formatting_but_not_keys():
    a = _doc({"key": "p1", "text": " A ", "points": 1.0})
    assert penalties_equal(
        a, _doc({"key": "p1", "text": "A", "points": 1, "mode": "fixed"})
    )
    assert not penalties_equal(a, _doc({"key": "p2", "text": "A", "points": 1}))
    assert penalties_equal(None, _doc())
    assert not penalties_equal(None, a)


def test_without_guidance_keeps_the_rule_and_drops_how_to_recognise_it():
    doc = normalize_penalties(
        _doc({"text": "A", "points": 2, "boundary": "nicht bei X", "hints": ["Y"]})
    )
    stripped = penalties_without_guidance(doc)
    assert stripped["lines"][0] == {**doc["lines"][0], "boundary": None, "hints": []}
    assert doc["lines"][0]["hints"] == ["Y"]  # the input is not changed
    assert penalties_without_guidance(None) is None


# ---------------------------------------------------------------------------
# Applying penalties
# ---------------------------------------------------------------------------


SHEET_PENALTIES = normalize_penalties(_doc(TRENNUNG, STYLE, SANCTION))


def test_no_decisions_apply_nothing():
    outcome = apply_penalties(SHEET_PENALTIES, None)
    assert outcome.penalty_points == 0
    assert outcome.knockout is False
    assert [line["applied"] for line in outcome.lines] == [False, False, False]
    assert apply_penalties(None, {}).lines == []


def test_applied_lines_deduct_and_knock_out():
    outcome = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {
                "applied": True,
                "reason": "Eigentum geht mit dem Kaufvertrag über",
                "evidence": " Das Eigentum ging mit dem Kaufvertrag über. ",
            },
            "p2": {"applied": True, "points": 2.5, "reason": "Ergebnis vor Prüfung"},
            "p3": {"applied": False, "reason": "verworfen, nur als Gegenansicht"},
        },
    )
    assert outcome.penalty_points == 2.5
    assert outcome.knockout is True
    assert outcome.lines == [
        {
            "key": "p1",
            "text": TRENNUNG["text"],
            "mode": "fixed",
            "max_points": 0,
            "knockout": True,
            "applied": True,
            "points": 0,
            "knockout_points": 0,
            "reason": "Eigentum geht mit dem Kaufvertrag über",
            "evidence": "Das Eigentum ging mit dem Kaufvertrag über.",
            "source": "human",
        },
        {
            "key": "p2",
            "text": STYLE["text"],
            "mode": "up_to",
            "max_points": 5,
            "knockout": False,
            "applied": True,
            "points": 2.5,
            "knockout_points": 0,
            "reason": "Ergebnis vor Prüfung",
            "evidence": None,
            "source": "human",
        },
        {
            "key": "p3",
            "text": SANCTION["text"],
            "mode": "fixed",
            "max_points": 10,
            "knockout": False,
            "applied": False,
            "points": 0,
            "knockout_points": 0,
            "reason": "verworfen, nur als Gegenansicht",
            "evidence": None,
            "source": "human",
        },
    ]


def test_a_fixed_line_deducts_its_points_with_or_without_them_stated():
    for decision in (
        {"applied": True, "reason": "r"},
        {"applied": True, "reason": "r", "points": 10.0},
    ):
        assert apply_penalties(SHEET_PENALTIES, {"p3": decision}).penalty_points == 10


def test_a_knockout_that_is_not_applied_does_not_knock_out():
    outcome = apply_penalties(SHEET_PENALTIES, {"p1": {"applied": False}})
    assert outcome.knockout is False


def test_an_ai_proposal_keeps_its_source():
    outcome = apply_penalties(
        SHEET_PENALTIES, {"p3": {"applied": True, "reason": "r", "source": "ai"}}
    )
    assert outcome.lines[2]["source"] == "ai"


@pytest.mark.parametrize(
    "decisions, fragment",
    [
        ([], "must map line keys"),
        ({"p9": {"applied": True, "reason": "r"}}, "'p9': the sheet has no such line"),
        ({"p3": "yes"}, "the decision must be an object"),
        ({"p3": {"applied": "yes", "reason": "r"}}, "applied must be true or false"),
        ({"p3": {"applied": True}}, "needs a reason"),
        ({"p3": {"applied": True, "reason": "   "}}, "needs a reason"),
        ({"p3": {"applied": True, "reason": 5}}, "reason must be text"),
        ({"p3": {"applied": True, "reason": "x" * 2001}}, "reason is longer"),
        (
            {"p3": {"applied": True, "reason": "r", "evidence": 5}},
            "evidence must be text",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "evidence": "x" * 2001}},
            "evidence is longer",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "points": 4}},
            "deducts exactly 10 points",
        ),
        ({"p2": {"applied": True, "reason": "r"}}, "say how many points"),
        (
            {"p2": {"applied": True, "reason": "r", "points": 5.5}},
            "points must be 0 to 5",
        ),
        ({"p2": {"applied": True, "reason": "r", "points": 1.2}}, "in half points"),
        (
            {"p2": {"applied": True, "reason": "r", "points": -1}},
            "points must be 0 to 5",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "source": "model"}},
            "source must be one of",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "weight": 2}},
            "unknown field(s) weight",
        ),
    ],
)
def test_invalid_decisions_are_refused(decisions, fragment):
    with pytest.raises(PenaltyApplicationError) as caught:
        apply_penalties(SHEET_PENALTIES, decisions)
    assert any(fragment in error for error in caught.value.errors), caught.value.errors


def test_every_violation_is_reported_at_once():
    with pytest.raises(PenaltyApplicationError) as caught:
        apply_penalties(
            SHEET_PENALTIES,
            {"p1": {"applied": True}, "p2": {"applied": True, "reason": "r"}, "x": {}},
        )
    assert len(caught.value.errors) == 3
    assert "; " in str(caught.value)


# ---------------------------------------------------------------------------
# The grade
# ---------------------------------------------------------------------------


def _outcome(points=0, knockout=False, lines=None):
    return PenaltyOutcome(penalty_points=points, knockout=knockout, lines=lines or [])


def _brute_force_target(sheet, points, total, config):
    """The highest half-point score at most ``points`` that grades at most
    one below the pass grade, found by trying every step."""
    cap = knockout_grade_cap(
        (config or {}).get("grade_scale", {}).get("pass_grade", 4)
        if config
        else (getattr(sheet, "grade_scale", None) or {}).get("pass_grade", 4)
    )
    if grade_for_rubric(sheet, points, total, config)[0] <= cap:
        return points
    best = 0.0
    k = 0
    while k / 2 < points:
        if grade_for_rubric(sheet, k / 2, total, config)[0] <= cap:
            best = k / 2
        k += 1
    return best


def test_net_points_are_gross_minus_penalties_floored_at_zero():
    result = grade_with_penalties(_sheet(), 62, 100, None, _outcome(10))
    assert result["gross_score"] == 62
    assert result["penalty_points"] == 10
    assert result["knockout_points"] == 0
    assert result["total_score"] == 52
    assert (result["grade_points"], result["passed"]) == grade_for_rubric(
        _sheet(), 52, 100
    )[:2]
    floored = grade_with_penalties(_sheet(), 8, 100, None, _outcome(10))
    assert floored["total_score"] == 0
    assert (floored["grade_points"], floored["passed"]) == (0, False)


def test_without_penalties_the_grade_is_grade_for_rubric():
    sheet = _sheet(72.5)
    for points in (0, 20, 36.5, 50, 72.5):
        result = grade_with_penalties(sheet, points, 72.5)
        grade, passed, source = grade_for_rubric(sheet, points, 72.5)
        assert result == {
            "gross_score": points,
            "penalty_points": 0,
            "knockout_points": 0,
            "total_score": points,
            "knockout": False,
            "grade_points": grade,
            "passed": passed,
            "grade_scale_source": source,
            "penalties": [],
        }


def test_a_cardinal_error_deducts_down_to_the_top_of_grade_three():
    """Standard key on 100 BE: grade 4 starts at 50 BE, so the highest score
    graded 3 is 49.5 BE. 95 BE lose 45.5 BE and end at 49.5 BE, grade 3."""
    result = grade_with_penalties(_sheet(), 95, 100, None, _outcome(0, knockout=True))
    assert grade_for_rubric(_sheet(), 95, 100)[0] == 17
    assert result["knockout_points"] == 45.5
    assert result["penalty_points"] == 45.5
    assert result["total_score"] == 49.5
    assert (result["grade_points"], result["passed"], result["knockout"]) == (
        3,
        False,
        True,
    )


@pytest.mark.parametrize(
    "points, deducted, net, grade",
    [
        (50, 0.5, 49.5, 3),  # the first score of grade 4: one half point
        (50.5, 1, 49.5, 3),
        (49.5, 0, 49.5, 3),  # the top of grade 3: nothing
        (49, 0, 49, 3),
        (39, 0, 39, 3),  # the first score of grade 3
        (30, 0, 30, 2),  # a lower grade is never raised
        (0, 0, 0, 0),
    ],
)
def test_the_deduction_at_the_grade_band_boundary(points, deducted, net, grade):
    result = grade_with_penalties(
        _sheet(), points, 100, None, _outcome(0, knockout=True)
    )
    assert (
        result["knockout_points"],
        result["total_score"],
        result["grade_points"],
    ) == (
        deducted,
        net,
        grade,
    )
    assert result["passed"] is False


def test_other_deductions_come_first_and_the_cardinal_error_tops_them_up():
    lines = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {"applied": True, "reason": "Kardinalfehler"},
            "p3": {"applied": True, "reason": "Sanktion"},
        },
    )
    result = grade_with_penalties(_sheet(), 80, 100, None, lines)
    # 80 - 10 = 70, then 20.5 more down to 49.5.
    assert result["penalty_points"] == 30.5
    assert result["knockout_points"] == 20.5
    assert result["total_score"] == 49.5
    by_key = {line["key"]: line for line in result["penalties"]}
    assert (by_key["p1"]["points"], by_key["p1"]["knockout_points"]) == (20.5, 20.5)
    assert (by_key["p3"]["points"], by_key["p3"]["knockout_points"]) == (10, 0)
    # The outcome itself is not changed.
    assert lines.lines[0]["knockout_points"] == 0


def test_a_cardinal_error_line_with_own_points_adds_the_computed_amount():
    doc = normalize_penalties(_doc({"text": "beides", "points": 5, "knockout": True}))
    outcome = apply_penalties(doc, {"p1": {"applied": True, "reason": "r"}})
    result = grade_with_penalties(_sheet(), 70, 100, None, outcome)
    assert result["total_score"] == 49.5
    assert result["penalties"][0]["points"] == 20.5
    assert result["penalties"][0]["knockout_points"] == 15.5


def test_two_cardinal_errors_deduct_once():
    doc = normalize_penalties(
        _doc({"text": "A", "knockout": True}, {"text": "B", "knockout": True})
    )
    outcome = apply_penalties(
        doc,
        {
            "p1": {"applied": True, "reason": "a"},
            "p2": {"applied": True, "reason": "b"},
        },
    )
    result = grade_with_penalties(_sheet(), 90, 100, None, outcome)
    assert result["total_score"] == 49.5
    assert [line["knockout_points"] for line in result["penalties"]] == [40.5, 0]


@pytest.mark.parametrize("preset", ["standard", "uebungsklausur"])
@pytest.mark.parametrize("rounding", ROUNDING_MODES)
def test_the_deduction_is_minimal_for_every_preset_and_rounding(preset, rounding):
    config = {"grade_scale": {**grade_scale_from_preset(preset), "rounding": rounding}}
    for total in (100, 72.5):
        sheet = _sheet(total)
        for k in range(0, int(total * 2) + 1, 3):
            points = k / 2
            result = grade_with_penalties(
                sheet, points, total, config, _outcome(0, knockout=True)
            )
            target = _brute_force_target(sheet, points, total, config)
            assert result["total_score"] == target, (total, points)
            assert result["knockout_points"] == points - target
            assert result["grade_points"] == min(
                grade_for_rubric(sheet, points, total, config)[0], 3
            )
            assert result["passed"] is False


def test_the_deduction_follows_a_custom_pass_grade_and_the_key_that_grades():
    custom = {
        **grade_scale_from_preset("standard"),
        "preset": "custom",
        "pass_grade": 7,
    }
    # Grade 7 starts at 60 BE: the cardinal error brings 95 BE to 59.5 BE, grade 6.
    result = grade_with_penalties(
        _sheet(), 95, 100, {"grade_scale": custom}, _outcome(0, knockout=True)
    )
    assert (result["total_score"], result["grade_points"]) == (59.5, 6)
    # The sheet's own key (pass grade 10, from 70 BE) when the exam has none ...
    sheet = _sheet(grade_scale={**custom, "pass_grade": 10, "unit": "BE"})
    assert knockout_deduction(sheet, 95, 100) == 25.5
    # ... and the exam's key over the sheet's when the exam has one.
    assert knockout_deduction(sheet, 95, 100, {"grade_scale": custom}) == 35.5


def test_a_pass_grade_of_zero_takes_everything_and_still_fails():
    assert knockout_grade_cap(4) == 3
    assert knockout_grade_cap(0) == 0
    assert knockout_grade_cap(None) == 0
    custom = {
        **grade_scale_from_preset("standard"),
        "preset": "custom",
        "pass_grade": 0,
    }
    result = grade_with_penalties(
        _sheet(), 95, 100, {"grade_scale": custom}, _outcome(0, knockout=True)
    )
    # Grade 0 ends below 13 BE, so 12.5 BE stay.
    assert (result["total_score"], result["grade_points"], result["passed"]) == (
        12.5,
        0,
        False,
    )


def test_a_sheet_without_a_usable_total_uses_the_fallback_total():
    sheet = SimpleNamespace(total_points=None, grade_scale=None)
    # 50 BE total: grade 4 starts at 25 BE.
    assert knockout_deduction(sheet, 40, 50) == 15.5


def test_garbage_points_count_as_zero():
    for gross in (None, "12", float("nan"), float("inf"), -5):
        result = grade_with_penalties(_sheet(), gross, 100)
        assert (
            result["gross_score"],
            result["total_score"],
            result["grade_points"],
        ) == (0, 0, 0)
        assert knockout_deduction(_sheet(), gross, 100) == 0


def test_the_outcome_lines_travel_into_the_grading():
    outcome = apply_penalties(SHEET_PENALTIES, {"p3": {"applied": True, "reason": "r"}})
    result = grade_with_penalties(_sheet(), 60, 100, None, outcome)
    assert result["penalties"] == outcome.lines
    assert result["total_score"] == 50


# ---------------------------------------------------------------------------
# Grading again under a new key
# ---------------------------------------------------------------------------


UEBUNG = {"grade_scale": grade_scale_from_preset("uebungsklausur")}


@pytest.mark.parametrize("gross", [95, 60, 45, 20])
def test_a_regrade_under_a_new_key_equals_a_fresh_grading(gross):
    outcome = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {"applied": True, "reason": "Kardinalfehler"},
            "p2": {"applied": True, "points": 2.5, "reason": "Stil"},
        },
    )
    stored = grade_with_penalties(_sheet(), gross, 100, None, outcome)
    fresh = grade_with_penalties(_sheet(), gross, 100, UEBUNG, outcome)
    assert regrade_with_penalties(_sheet(), stored, 100, UEBUNG) == fresh
    # And back: nothing of the first key is left over.
    assert regrade_with_penalties(_sheet(), fresh, 100, None) == stored


def test_a_regrade_under_the_same_key_changes_nothing():
    outcome = apply_penalties(SHEET_PENALTIES, {"p1": {"applied": True, "reason": "r"}})
    stored = grade_with_penalties(_sheet(), 88, 100, None, outcome)
    assert regrade_with_penalties(_sheet(), stored, 100, None) == stored


def test_a_grading_stored_without_its_step_points_counts_net_plus_deductions():
    details = {"total_score": 60, "penalty_points": 5, "knockout": True}
    result = regrade_with_penalties(_sheet(), details, 100)
    assert result["gross_score"] == 65
    assert result["total_score"] == 49.5
    assert result["penalty_points"] == 15.5
