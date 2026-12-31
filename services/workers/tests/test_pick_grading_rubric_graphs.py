"""The second active sheet and the selector by graph revision (core 2.141).

``task_rubric_resolution.pick_grading_rubric`` is pure. ``rubric_selector``
``slot: 2`` grades with the task's second active sheet and never falls back;
``graph_revisions`` pins each task to the sheet whose current solution graph
is the named immutable revision, whatever its status, and grades nothing
where no sheet carries it.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from task_rubric_resolution import (
    pick_grading_rubric,
    selector_revisions,
    selector_slot,
)

SCORED = {"s01": {"name": "Zulässigkeit", "max_score": 10}}
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
REV_A = "a" * 64
REV_B = "b" * 64


def _row(
    rid,
    status="candidate",
    review_state=None,
    *,
    minutes=0,
    revision=None,
    criteria=SCORED,
    grade_scale=None,
):
    return SimpleNamespace(
        id=rid,
        status=status,
        review_state=review_state,
        created_at=NOW + timedelta(minutes=minutes),
        generator_model_id=None,
        criteria=criteria,
        graph_revision_id=revision,
        grade_scale=grade_scale,
    )


def _pick(rows, **kwargs):
    row = pick_grading_rubric(rows, **kwargs)
    return row.id if row is not None else None


class TestSecondSlot:
    def test_slot_two_takes_the_second_active_sheet(self):
        rows = [_row("act", "active"), _row("two", "second_active"), _row("cand", minutes=5)]
        assert _pick(rows, slot=2) == "two"
        assert _pick(rows, slot=2, review_required=True) == "two"

    def test_slot_one_still_takes_the_active_sheet(self):
        rows = [_row("act", "active"), _row("two", "second_active", minutes=5)]
        assert _pick(rows) == "act"
        assert _pick(rows, slot=1) == "act"

    def test_without_a_second_active_sheet_slot_two_has_none(self):
        rows = [_row("act", "active"), _row("cand", minutes=5)]
        # No fallback, also not with the check: an unreviewed candidate
        # would otherwise grade the second practice grade unannounced.
        assert _pick(rows, slot=2) is None
        assert _pick(rows, slot=2, review_required=True) is None

    def test_a_second_active_sheet_never_grades_the_default_path(self):
        rows = [_row("two", "second_active")]
        assert _pick(rows) is None
        # Also not through the unchecked fallback of a project with the check,
        # confirmed or not; a plain candidate still takes it.
        assert _pick(rows, review_required=True) is None
        assert _pick([_row("two", "second_active", "confirmed")], review_required=True) is None
        rows.append(_row("cand", minutes=-5))
        assert _pick(rows, review_required=True) == "cand"

    def test_a_scoreless_second_active_sheet_does_not_grade(self):
        rows = [_row("two", "second_active", criteria={"s01": {"name": "X"}})]
        assert _pick(rows, slot=2) is None


class TestPinnedRevision:
    def test_the_sheet_carrying_the_revision_grades(self):
        rows = [_row("act", "active", revision=REV_B), _row("cand", revision=REV_A)]
        assert _pick(rows, pinned=True, revision=REV_A) == "cand"

    def test_an_archived_sheet_still_grades_its_revision(self):
        rows = [_row("old", "archived", revision=REV_A), _row("act", "active", revision=REV_B)]
        assert _pick(rows, pinned=True, revision=REV_A) == "old"

    def test_no_sheet_with_the_revision_means_no_sheet(self):
        rows = [_row("act", "active", revision=REV_B), _row("plain", "active")]
        assert _pick(rows, pinned=True, revision=REV_A) is None
        assert _pick(rows, pinned=True, revision=None) is None

    def test_status_order_then_newest(self):
        rows = [
            _row("arch", "archived", revision=REV_A, minutes=9),
            _row("cand-old", revision=REV_A, minutes=1),
            _row("cand-new", revision=REV_A, minutes=3),
            _row("two", "second_active", revision=REV_A),
        ]
        assert _pick(rows, pinned=True, revision=REV_A) == "two"
        rows.append(_row("act", "active", revision=REV_A, minutes=-9))
        assert _pick(rows, pinned=True, revision=REV_A) == "act"
        assert _pick(rows[:3], pinned=True, revision=REV_A) == "cand-new"

    def test_with_the_check_confirmed_first_and_rejected_never(self):
        rows = [
            _row("unreviewed", "active", revision=REV_A),
            _row("confirmed", "archived", "confirmed", revision=REV_A),
        ]
        assert _pick(rows, pinned=True, revision=REV_A, review_required=True) == "confirmed"
        rejected = [_row("rejected", "active", "unusable", revision=REV_A)]
        assert _pick(rejected, pinned=True, revision=REV_A, review_required=True) is None
        assert _pick(rejected, pinned=True, revision=REV_A) == "rejected"

    def test_the_pin_keeps_the_key_of_the_oldest_sheet(self):
        # The archived sheet graded with the pinned revision under its key; a
        # newer active sheet carrying the same revision with another key must
        # not take the pinned grading over.
        old_key = {"unit": "BE", "thresholds": [10, 20]}
        new_key = {"unit": "BE", "thresholds": [30, 40]}
        rows = [
            _row("graded", "archived", revision=REV_A, grade_scale=old_key),
            _row("rekeyed", "active", revision=REV_A, minutes=5, grade_scale=new_key),
            _row("same-key", "candidate", revision=REV_A, minutes=3, grade_scale=old_key),
        ]
        assert _pick(rows, pinned=True, revision=REV_A) == "same-key"
        assert _pick(rows[:2], pinned=True, revision=REV_A) == "graded"
        rows[0].review_state = "unusable"
        rows[2].review_state = "unusable"
        assert _pick(rows, pinned=True, revision=REV_A, review_required=True) is None

    def test_the_pin_wins_over_generator_and_slot(self):
        rows = [_row("two", "second_active"), _row("pinned", revision=REV_A)]
        assert _pick(rows, pinned=True, revision=REV_A, slot=2, generator="g") == "pinned"


class TestSelectorParsing:
    @pytest.mark.parametrize(
        "params, slot",
        [
            (None, 1),
            ({}, 1),
            ({"rubric_selector": {"slot": 2}}, 2),
            ({"rubric_selector": {"slot": 1}}, 1),
            ({"rubric_selector": {"slot": "2"}}, 1),
            ({"rubric_selector": {"slot": True}}, 1),
            ({"rubric_selector": "x"}, 1),
        ],
    )
    def test_slot(self, params, slot):
        assert selector_slot(params) == slot

    def test_revisions_absent(self):
        assert selector_revisions({"rubric_selector": {"slot": 2}}) is None
        assert selector_revisions(None) is None

    def test_revisions_map(self):
        params = {"rubric_selector": {"graph_revisions": {"t1": REV_A, "t2": "", "t3": 5}}}
        assert selector_revisions(params) == {"t1": REV_A}

    def test_a_broken_map_pins_nothing(self):
        # A pin that is not a map must grade nothing, not fall back.
        assert selector_revisions({"rubric_selector": {"graph_revisions": [REV_A]}}) == {}
