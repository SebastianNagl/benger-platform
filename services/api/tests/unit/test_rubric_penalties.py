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
    knockout_deduction,
    knockout_grade_cap,
    normalize_penalties,
    penalties_equal,
    penalties_without_guidance,
    reanchor_penalties,
    regrade_with_penalties,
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
                "anchor": None,
            },
            {
                "key": "p2",
                "text": "Knockout",
                "points": 0,
                "mode": "fixed",
                "knockout": True,
                "boundary": "nur bei tragendem Fehler",
                "hints": ["erkennbar an X"],
                "anchor": None,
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
# Lines anchored to a step
# ---------------------------------------------------------------------------


def _outline(*titles):
    """An outline whose steps have these titles, in this order. The step keys
    the platform derives are ``s<position>_<title in lower case>``."""
    return {
        "version": 1,
        "nodes": [
            {"kind": "step", "level": 0, "title": title, "max_score": 10}
            for title in titles
        ],
    }


OUTLINE = _outline("Kaufvertrag", "Übereignung", "Rechtsfolge")


def test_an_anchor_names_a_step_and_takes_its_title_from_the_outline():
    doc = _doc(
        {
            "text": "Trennungsprinzip verletzt",
            "knockout": True,
            "anchor": {"step_key": "s02_uebereignung", "step_title": "veraltet"},
        },
        {"text": "Stil", "points": 2, "anchor": None},
    )
    assert validate_penalties(doc, OUTLINE) == []
    lines = normalize_penalties(doc, OUTLINE)["lines"]
    assert lines[0]["anchor"] == {
        "step_key": "s02_uebereignung",
        "step_title": "Übereignung",
    }
    assert lines[1]["anchor"] is None
    # Without the outline the given title is kept, trimmed.
    doc["lines"][0]["anchor"]["step_title"] = "  Übereignung  "
    assert normalize_penalties(doc)["lines"][0]["anchor"]["step_title"] == "Übereignung"


@pytest.mark.parametrize(
    "anchor, fragment",
    [
        ("s01_kaufvertrag", "anchor must be an object"),
        ({}, "anchor needs the step_key"),
        ({"step_key": "  "}, "anchor needs the step_key"),
        ({"step_key": "s01_kaufvertrag", "node": "n1"}, "unknown field(s) node"),
        ({"step_key": "s01_kaufvertrag", "step_title": 3}, "step_title must be text"),
        (
            {"step_key": "s01_kaufvertrag", "step_title": "x" * 501},
            "step_title is longer than 500",
        ),
    ],
)
def test_malformed_anchors_are_refused(anchor, fragment):
    doc = _doc({"text": "A", "points": 1, "anchor": anchor})
    errors = validate_penalties(doc)
    assert any(fragment in error for error in errors), errors


def test_an_anchor_naming_no_step_of_the_outline_is_refused():
    doc = _doc(
        {"text": "A", "points": 1},
        {"text": "B", "points": 1, "anchor": {"step_key": "s09_weg"}},
    )
    assert validate_penalties(doc) == []  # nothing to check it against
    errors = validate_penalties(doc, OUTLINE)
    assert len(errors) == 1 and errors[0].startswith("penalty line 2:")
    assert "anchor the line to another step or remove it" in errors[0]
    # A sheet without an outline has no step to anchor to.
    assert validate_penalties(doc, {}) == errors


def test_reanchoring_follows_the_step_by_its_title():
    doc = normalize_penalties(
        _doc(
            {"text": "A", "points": 1, "anchor": {"step_key": "s02_uebereignung"}},
            {"text": "B", "points": 1, "anchor": {"step_key": "s03_rechtsfolge"}},
        ),
        OUTLINE,
    )
    reordered = _outline("Übereignung", "Kaufvertrag", " rechtsfolge ")
    moved = reanchor_penalties(doc, reordered)
    assert [line["anchor"]["step_key"] for line in moved["lines"]] == [
        "s01_uebereignung",
        "s03_rechtsfolge",
    ]
    assert validate_penalties(moved, reordered) == []
    assert doc["lines"][0]["anchor"]["step_key"] == "s02_uebereignung"  # a copy


@pytest.mark.parametrize(
    "outline",
    [
        _outline("Kaufvertrag", "Rechtsfolge"),  # the step is gone
        _outline("Übereignung", "Rechtsfolge", "Übereignung"),  # which one?
    ],
)
def test_an_anchor_whose_step_cannot_be_told_apart_is_left_for_refusal(outline):
    doc = normalize_penalties(
        _doc({"text": "A", "points": 1, "anchor": {"step_key": "s02_uebereignung"}}),
        OUTLINE,
    )
    moved = reanchor_penalties(doc, outline)
    assert moved["lines"][0]["anchor"]["step_key"] == "s02_uebereignung"
    assert any(
        "not a step of the outline" in e for e in validate_penalties(moved, outline)
    )


def test_the_outcome_line_carries_the_anchor():
    doc = normalize_penalties(
        _doc({"text": "A", "points": 4, "anchor": {"step_key": "s02_uebereignung"}}),
        OUTLINE,
    )
    outcome = apply_penalties(
        doc, {"p1": {"applied": True, "reason": "r"}}, actor_id="grader-1"
    )
    assert outcome.lines[0]["anchor"] == {
        "step_key": "s02_uebereignung",
        "step_title": "Übereignung",
    }
    # It deducts from the sheet total like a case-wide line.
    assert grade_with_penalties(_sheet(), 60, 100, None, outcome)["total_score"] == 56


# ---------------------------------------------------------------------------
# Applying penalties
# ---------------------------------------------------------------------------


SHEET_PENALTIES = normalize_penalties(_doc(TRENNUNG, STYLE, SANCTION))


def test_no_decisions_apply_nothing():
    outcome = apply_penalties(SHEET_PENALTIES, None, actor_id="grader-1")
    assert outcome.penalty_points == 0
    assert outcome.knockout is False
    assert [line["applied"] for line in outcome.lines] == [False, False, False]
    assert apply_penalties(None, {}, actor_id="grader-1").lines == []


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
        actor_id="grader-1",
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
            "anchor": None,
            "applied": True,
            "points": 0,
            "knockout_points": 0,
            "reason": "Eigentum geht mit dem Kaufvertrag über",
            "evidence": "Das Eigentum ging mit dem Kaufvertrag über.",
            "source": "human",
            "state": "confirmed",
            "confirmed_by": "grader-1",
            "proposed": False,
            "proposed_points": 0,
        },
        {
            "key": "p2",
            "text": STYLE["text"],
            "mode": "up_to",
            "max_points": 5,
            "knockout": False,
            "anchor": None,
            "applied": True,
            "points": 2.5,
            "knockout_points": 0,
            "reason": "Ergebnis vor Prüfung",
            "evidence": None,
            "source": "human",
            "state": "confirmed",
            "confirmed_by": "grader-1",
            "proposed": False,
            "proposed_points": 0,
        },
        {
            "key": "p3",
            "text": SANCTION["text"],
            "mode": "fixed",
            "max_points": 10,
            "knockout": False,
            "anchor": None,
            "applied": False,
            "points": 0,
            "knockout_points": 0,
            "reason": "verworfen, nur als Gegenansicht",
            "evidence": None,
            "source": "human",
            "state": "confirmed",
            "confirmed_by": "grader-1",
            "proposed": False,
            "proposed_points": 0,
        },
    ]


def test_a_fixed_line_deducts_its_points_with_or_without_them_stated():
    for decision in (
        {"applied": True, "reason": "r"},
        {"applied": True, "reason": "r", "points": 10.0},
    ):
        assert (
            apply_penalties(
                SHEET_PENALTIES, {"p3": decision}, actor_id="grader-1"
            ).penalty_points
            == 10
        )


def test_a_knockout_that_is_not_applied_does_not_knock_out():
    outcome = apply_penalties(
        SHEET_PENALTIES, {"p1": {"applied": False}}, actor_id="grader-1"
    )
    assert outcome.knockout is False


def test_an_ai_proposal_deducts_nothing_and_does_not_fail_the_answer():
    outcome = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {
                "applied": True,
                "reason": "Eigentum mit Kaufvertrag",
                "source": "ai",
            },
            "p3": {
                "applied": True,
                "reason": "Todesstrafe gefordert",
                "evidence": "Er ist zum Tode zu verurteilen.",
                "source": "ai",
            },
        },
        actor_id="grader-1",
    )
    assert outcome.penalty_points == 0
    assert outcome.knockout is False
    assert outcome.proposals_pending == 2
    cardinal, _, sanction = outcome.lines
    assert sanction["applied"] is False and sanction["points"] == 0
    assert sanction["proposed"] is True and sanction["proposed_points"] == 10
    assert sanction["state"] == "proposed" and sanction["confirmed_by"] is None
    assert sanction["reason"] == "Todesstrafe gefordert"
    assert sanction["evidence"] == "Er ist zum Tode zu verurteilen."
    assert cardinal["proposed"] is True and cardinal["proposed_points"] == 0
    # The grade is exactly the grade without any penalty.
    result = grade_with_penalties(_sheet(), 60, 100, None, outcome)
    assert result["total_score"] == 60 and result["penalty_points"] == 0
    assert result["passed"] is True and result["knockout"] is False
    assert result["proposals_pending"] == 2
    assert result["grade_points"] == grade_for_rubric(_sheet(), 60, 100, None)[0]


def test_a_confirmed_proposal_counts_exactly_like_a_persons_decision():
    confirmed = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {
                "applied": True,
                "reason": "Eigentum mit Kaufvertrag",
                "source": "ai",
                "state": "confirmed",
                "confirmed_by": "examiner-7",
            },
            "p3": {
                "applied": True,
                "reason": "Todesstrafe gefordert",
                "source": "ai",
                "state": "confirmed",
                "confirmed_by": "examiner-7",
            },
        },
    )
    human = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {"applied": True, "reason": "Eigentum mit Kaufvertrag"},
            "p3": {"applied": True, "reason": "Todesstrafe gefordert"},
        },
        actor_id="examiner-7",
    )
    assert confirmed.proposals_pending == 0
    assert confirmed.penalty_points == human.penalty_points == 10
    assert confirmed.knockout is human.knockout is True
    a = grade_with_penalties(_sheet(), 80, 100, None, confirmed)
    b = grade_with_penalties(_sheet(), 80, 100, None, human)
    assert a["passed"] is False and a["grade_points"] == 3
    for name in ("total_score", "penalty_points", "knockout_points", "grade_points"):
        assert a[name] == b[name]
    assert [line["confirmed_by"] for line in a["penalties"]] == [
        "examiner-7",
        None,
        "examiner-7",
    ]
    assert [line["state"] for line in a["penalties"]] == [
        "confirmed",
        None,
        "confirmed",
    ]


def test_a_persons_decision_is_confirmed_by_the_actor_unless_it_names_someone():
    outcome = apply_penalties(
        SHEET_PENALTIES,
        {
            "p2": {"applied": True, "points": 1, "reason": "r"},
            "p3": {"applied": True, "reason": "r", "confirmed_by": "head-examiner"},
        },
        actor_id="grader-1",
    )
    assert [line["confirmed_by"] for line in outcome.lines] == [
        None,
        "grader-1",
        "head-examiner",
    ]
    assert [line["state"] for line in outcome.lines] == [None, "confirmed", "confirmed"]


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
        (
            {"p3": {"applied": True, "reason": "r", "state": "proposed"}},
            "cannot be a proposal",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "state": "maybe"}},
            "state must be one of",
        ),
        (
            {"p3": {"applied": True, "reason": "r", "confirmed_by": 7}},
            "confirmed_by must be the id of a person",
        ),
        (
            {
                "p3": {
                    "applied": True,
                    "reason": "r",
                    "source": "ai",
                    "state": "confirmed",
                }
            },
            "needs confirmed_by",
        ),
        (
            {
                "p3": {
                    "applied": True,
                    "reason": "r",
                    "source": "ai",
                    "state": "confirmed",
                    "confirmed_by": "   ",
                }
            },
            "needs confirmed_by",
        ),
        (
            {
                "p3": {
                    "applied": False,
                    "source": "ai",
                    "state": "confirmed",
                    "confirmed_by": "examiner-7",
                }
            },
            "a confirmed proposal needs a reason",
        ),
    ],
)
def test_invalid_decisions_are_refused(decisions, fragment):
    with pytest.raises(PenaltyApplicationError) as caught:
        apply_penalties(SHEET_PENALTIES, decisions, actor_id="grader-1")
    assert any(fragment in error for error in caught.value.errors), caught.value.errors


def test_a_persons_decision_without_anyone_to_confirm_it_is_refused():
    with pytest.raises(PenaltyApplicationError) as caught:
        apply_penalties(SHEET_PENALTIES, {"p3": {"applied": True, "reason": "r"}})
    assert caught.value.errors == [
        "penalty 'p3': a confirmed decision needs confirmed_by"
    ]


def test_every_violation_is_reported_at_once():
    with pytest.raises(PenaltyApplicationError) as caught:
        apply_penalties(
            SHEET_PENALTIES,
            {"p1": {"applied": True}, "p2": {"applied": True, "reason": "r"}, "x": {}},
            actor_id="grader-1",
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
            "proposals_pending": 0,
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
        actor_id="grader-1",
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
    outcome = apply_penalties(
        doc, {"p1": {"applied": True, "reason": "r"}}, actor_id="grader-1"
    )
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
        actor_id="grader-1",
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
    outcome = apply_penalties(
        SHEET_PENALTIES, {"p3": {"applied": True, "reason": "r"}}, actor_id="grader-1"
    )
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
        actor_id="grader-1",
    )
    stored = grade_with_penalties(_sheet(), gross, 100, None, outcome)
    fresh = grade_with_penalties(_sheet(), gross, 100, UEBUNG, outcome)
    assert regrade_with_penalties(_sheet(), stored, 100, UEBUNG) == fresh
    # And back: nothing of the first key is left over.
    assert regrade_with_penalties(_sheet(), fresh, 100, None) == stored


def test_a_regrade_under_the_same_key_changes_nothing():
    outcome = apply_penalties(
        SHEET_PENALTIES, {"p1": {"applied": True, "reason": "r"}}, actor_id="grader-1"
    )
    stored = grade_with_penalties(_sheet(), 88, 100, None, outcome)
    assert regrade_with_penalties(_sheet(), stored, 100, None) == stored


def test_a_grading_stored_without_its_step_points_counts_net_plus_deductions():
    details = {"total_score": 60, "penalty_points": 5, "knockout": True}
    result = regrade_with_penalties(_sheet(), details, 100)
    assert result["gross_score"] == 65
    assert result["total_score"] == 49.5
    assert result["penalty_points"] == 15.5


def test_a_regrade_keeps_open_proposals_as_proposals():
    outcome = apply_penalties(
        SHEET_PENALTIES,
        {
            "p1": {"applied": True, "reason": "Kardinalfehler"},
            "p3": {"applied": True, "reason": "Sanktion", "source": "ai"},
        },
        actor_id="grader-1",
    )
    stored = grade_with_penalties(_sheet(), 80, 100, None, outcome)
    assert stored["proposals_pending"] == 1
    again = regrade_with_penalties(_sheet(), stored, 100, UEBUNG)
    assert again == grade_with_penalties(_sheet(), 80, 100, UEBUNG, outcome)
    assert again["proposals_pending"] == 1
    sanction = again["penalties"][2]
    assert sanction["proposed"] is True and sanction["applied"] is False
    assert sanction["points"] == 0 and sanction["proposed_points"] == 10
