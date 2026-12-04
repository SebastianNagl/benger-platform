"""The one selection rule of a sheet judge's sheet (core 2.113).

``task_rubric_resolution.pick_grading_rubric`` is pure: it picks from a
task's ``task_rubrics`` rows. On a project that requires the check, a task
whose sheets all still wait for it grades with its newest usable sheet
nobody reviewed yet (a confirmed one first, a rejected one never) instead of
holding the sheet judge; a project without
the check keeps the strict rule (the active sheet, or the selector's newest
sheet of its generator).
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from task_rubric_resolution import is_unchecked_fallback, pick_grading_rubric

SCORED = {"s01": {"name": "Zulässigkeit", "max_score": 10}}
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _row(rid, status="candidate", review_state=None, *, minutes=0, generator=None, criteria=SCORED):
    return SimpleNamespace(
        id=rid,
        status=status,
        review_state=review_state,
        created_at=NOW + timedelta(minutes=minutes),
        generator_model_id=generator,
        criteria=criteria,
    )


def _pick(rows, **kwargs):
    row = pick_grading_rubric(rows, **kwargs)
    return row.id if row is not None else None


class TestDefaultPath:
    def test_the_active_sheet_wins_with_or_without_the_check(self):
        rows = [_row("new", minutes=5), _row("act", "active", minutes=-5)]
        assert _pick(rows) == "act"
        assert _pick(rows, review_required=True) == "act"

    def test_without_the_check_a_candidate_never_grades(self):
        assert _pick([_row("c1"), _row("c2", minutes=1)]) is None

    def test_with_the_check_the_newest_unchecked_sheet_grades(self):
        rows = [_row("old"), _row("newest", minutes=2), _row("mid", minutes=1)]
        assert _pick(rows, review_required=True) == "newest"

    def test_a_confirmed_sheet_comes_before_a_newer_unchecked_one(self):
        rows = [_row("checked", review_state="confirmed"), _row("newer", minutes=3)]
        assert _pick(rows, review_required=True) == "checked"

    @pytest.mark.parametrize(
        "unusable",
        [
            _row("archived", "archived", minutes=9),
            _row("scoreless", minutes=9, criteria={"s01": {"name": "X"}}),
            _row("no-criteria", minutes=9, criteria=None),
        ],
    )
    def test_archived_and_scoreless_sheets_never_grade(self, unusable):
        assert _pick([unusable, _row("ok")], review_required=True) == "ok"
        assert _pick([unusable], review_required=True) is None

    def test_an_active_sheet_without_a_scored_step_falls_back_with_the_check(self):
        rows = [_row("act", "active", criteria={"s01": {"name": "X"}}), _row("cand")]
        assert _pick(rows) is None
        assert _pick(rows, review_required=True) == "cand"

    def test_a_rejected_sheet_loses_to_an_older_unreviewed_one(self):
        rows = [_row("unreviewed"), _row("rejected", review_state="unusable", minutes=5)]
        assert _pick(rows, review_required=True) == "unreviewed"

    def test_a_task_whose_only_sheets_were_rejected_has_no_sheet(self):
        rows = [_row("r1", review_state="unusable"), _row("r2", review_state="unusable", minutes=1)]
        assert _pick(rows, review_required=True) is None

    def test_no_rows_no_sheet(self):
        assert _pick([], review_required=True) is None
        assert _pick(None) is None


class TestSelectorPath:
    def test_without_the_check_the_newest_sheet_of_the_generator(self):
        rows = [
            _row("a-old", generator="gen-a"),
            _row("a-new", generator="gen-a", minutes=2),
            _row("b", "active", generator="gen-b", minutes=5),
        ]
        assert _pick(rows, generator="gen-a") == "a-new"

    def test_with_the_check_a_confirmed_sheet_first(self):
        rows = [
            _row("a-checked", review_state="confirmed", generator="gen-a"),
            _row("a-new", generator="gen-a", minutes=2),
        ]
        assert _pick(rows, generator="gen-a", review_required=True) == "a-checked"

    def test_with_the_check_and_nothing_confirmed_the_newest_unchecked_one(self):
        rows = [
            _row("a-old", generator="gen-a"),
            _row("a-new", generator="gen-a", minutes=2),
            _row("b", "active", review_state="confirmed", generator="gen-b", minutes=5),
        ]
        assert _pick(rows, generator="gen-a", review_required=True) == "a-new"

    def test_with_the_check_a_rejected_sheet_loses_to_an_older_unreviewed_one(self):
        rows = [
            _row("a-unreviewed", generator="gen-a"),
            _row("a-rejected", review_state="unusable", generator="gen-a", minutes=5),
        ]
        assert _pick(rows, generator="gen-a", review_required=True) == "a-unreviewed"

    def test_with_the_check_only_rejected_sheets_of_the_generator_give_none(self):
        rows = [
            _row("a-rejected", review_state="unusable", generator="gen-a"),
            _row("b", "active", review_state="confirmed", generator="gen-b"),
        ]
        assert _pick(rows, generator="gen-a", review_required=True) is None

    def test_another_generator_never_stands_in(self):
        rows = [_row("b", "active", review_state="confirmed", generator="gen-b")]
        assert _pick(rows, generator="gen-a", review_required=True) is None


class TestIsUncheckedFallback:
    def test_only_an_unconfirmed_sheet_of_a_check_required_project(self):
        unchecked = _row("u", "active")
        confirmed = _row("c", review_state="confirmed")
        assert is_unchecked_fallback(unchecked, review_required=True) is True
        assert is_unchecked_fallback(confirmed, review_required=True) is False
        assert is_unchecked_fallback(unchecked, review_required=False) is False
        assert is_unchecked_fallback(None, review_required=True) is False
        rejected = _row("r", "active", review_state="unusable")
        assert is_unchecked_fallback(rejected, review_required=True) is False
