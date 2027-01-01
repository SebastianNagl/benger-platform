"""Pure rules around a task's second active sheet (core 2.141): the status
an exported sheet is imported with, and the order of a task's sheets in the
data table summaries."""

from import_stream import _imported_sheet_status
from task_rubric_service import ACTIVE_SLOT_STATUS, active_slot
from task_rubric_summaries import summaries


def _status(data, seen, review_required=False):
    return _imported_sheet_status(
        data, seen=seen, review_required=review_required, log_prefix="[test]"
    )


def test_the_first_of_each_active_status_is_kept_and_the_rest_demoted():
    seen = set()
    assert _status({"id": "a", "status": "active"}, seen) == "active"
    assert _status({"id": "b", "status": "second_active"}, seen) == "second_active"
    assert _status({"id": "c", "status": "second_active"}, seen) == "candidate"
    assert _status({"id": "d", "status": "active"}, seen) == "candidate"
    assert seen == {"active", "second_active"}


def test_other_statuses_pass_and_a_missing_one_is_a_candidate():
    seen = set()
    assert _status({"status": "archived"}, seen) == "archived"
    assert _status({}, seen) == "candidate"
    assert seen == set()


def test_an_unchecked_second_sheet_is_a_candidate_where_the_check_is_required():
    seen = set()
    assert _status({"status": "second_active"}, seen, review_required=True) == "candidate"
    confirmed = {"status": "second_active", "review_state": "confirmed"}
    assert _status(confirmed, seen, review_required=True) == "second_active"


def test_active_slots():
    assert ACTIVE_SLOT_STATUS == {1: "active", 2: "second_active"}
    assert active_slot("active") == 1 and active_slot("second_active") == 2
    assert active_slot("candidate") is None and active_slot(None) is None


def test_summaries_list_active_then_second_then_newest_candidate():
    rows = [
        {"id": "c-old", "status": "candidate", "created_at": "2026-12-01"},
        {"id": "two", "status": "second_active", "created_at": "2026-12-02"},
        {"id": "c-new", "status": "candidate", "created_at": "2026-12-05"},
        {"id": "gone", "status": "archived", "created_at": "2026-12-06"},
        {"id": "one", "status": "active", "created_at": "2026-11-01"},
    ]
    assert [s["id"] for s in summaries(rows)] == ["one", "two", "c-new", "c-old"]
