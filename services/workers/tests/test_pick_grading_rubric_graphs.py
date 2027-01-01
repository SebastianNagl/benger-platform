"""The second active sheet and the selector by graph revision (core 2.141).

``task_rubric_resolution.pick_grading_rubric`` is pure. ``rubric_selector``
``slot: 2`` grades with the task's second active sheet and never falls back;
``graph_revisions`` pins each task to the named sheet when its current
solution graph is the named immutable revision, whatever its status (a bare
revision id: the one sheet that carries it), and grades nothing otherwise.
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
):
    return SimpleNamespace(
        id=rid,
        status=status,
        review_state=review_state,
        created_at=NOW + timedelta(minutes=minutes),
        generator_model_id=None,
        criteria=criteria,
        graph_revision_id=revision,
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

    def test_a_named_sheet_grades_only_with_its_revision(self):
        rows = [
            _row("graded", "archived", revision=REV_A),
            _row("other", "active", revision=REV_A, minutes=5),
            _row("moved", "active", revision=REV_B, minutes=9),
        ]
        # Either sheet that carries the revision, whichever graded.
        assert _pick(rows, pinned=True, revision=REV_A, rubric_id="graded") == "graded"
        assert _pick(rows, pinned=True, revision=REV_A, rubric_id="other") == "other"
        # Sheet and revision disagree: nothing, not the sheet's newer content
        # and not the other sheet with the revision.
        assert _pick(rows, pinned=True, revision=REV_A, rubric_id="moved") is None
        assert _pick(rows, pinned=True, revision=REV_B, rubric_id="graded") is None
        assert _pick(rows, pinned=True, revision=REV_A, rubric_id="gone") is None

    def test_a_bare_revision_needs_exactly_one_sheet(self):
        one = [_row("only", "archived", revision=REV_A), _row("act", "active", revision=REV_B)]
        assert _pick(one, pinned=True, revision=REV_A) == "only"
        two = one + [_row("twin", "active", revision=REV_A, minutes=3)]
        assert _pick(two, pinned=True, revision=REV_A) is None

    def test_with_the_check_a_rejected_sheet_never_grades(self):
        rows = [
            _row("rejected", "archived", "unusable", revision=REV_A),
            _row("confirmed", "active", "confirmed", revision=REV_A, minutes=5),
            _row("unreviewed", "candidate", revision=REV_A, minutes=3),
        ]
        pick = dict(pinned=True, revision=REV_A, review_required=True)
        assert _pick(rows, rubric_id="rejected", **pick) is None
        assert _pick(rows, rubric_id="confirmed", **pick) == "confirmed"
        assert _pick(rows, rubric_id="unreviewed", **pick) == "unreviewed"
        assert _pick(rows, rubric_id="rejected", pinned=True, revision=REV_A) == "rejected"

    def test_a_scoreless_pinned_sheet_does_not_grade(self):
        rows = [_row("bare", revision=REV_A, criteria={"s01": {"name": "X"}})]
        assert _pick(rows, pinned=True, revision=REV_A, rubric_id="bare") is None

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
        params = {
            "rubric_selector": {
                "graph_revisions": {
                    "t1": {"rubric_id": "r1", "revision_id": REV_A},
                    "t2": REV_B,
                    "t3": "",
                    "t4": 5,
                    "t5": {"rubric_id": "r5"},
                    "t6": {"revision_id": REV_A},
                    "t7": {"rubric_id": "", "revision_id": REV_A},
                }
            }
        }
        assert selector_revisions(params) == {"t1": ("r1", REV_A), "t2": (None, REV_B)}

    def test_a_broken_map_pins_nothing(self):
        # A pin that is not a map must grade nothing, not fall back.
        assert selector_revisions({"rubric_selector": {"graph_revisions": [REV_A]}}) == {}
