"""The load-test harness of live gradings (``evaluation.grading_load``).

Percentiles follow the nearest-rank rule (p95 of 50 values is the 48th
smallest); a failed or unfinished grading counts as infinitely late; the
slot pool queues jobs that arrive at once; and the capacity rule says how
many slots a time per grading needs for the registered budget (50 answers,
p95 within 45 s).
"""

import math
import threading
import time

import pytest

from evaluation.grading_load import (
    Outcome,
    percentile,
    required_slots,
    run_with_slots,
    summarize,
)


def test_percentile_is_nearest_rank():
    values = list(range(1, 51))  # 1..50
    assert percentile(values, 95) == 48
    assert percentile(values, 50) == 25
    assert percentile(values, 100) == 50
    assert percentile([7.0], 95) == 7.0
    assert percentile([], 95) is None
    with pytest.raises(ValueError):
        percentile(values, 0)


def test_summary_counts_failures_as_late():
    fast = [Outcome(str(i), 1.0, True) for i in range(47)]
    report = summarize(fast + [Outcome("late", 50.0, True), Outcome("x", None, False, "timeout"),
                               Outcome("y", 2.0, False, "error")])
    assert (report.submissions, report.completed, report.failed) == (50, 48, 2)
    # p95 is the 48th value: the 50 s one, since the two failures rank last.
    assert report.p95_s == 50.0 and not report.within_budget
    assert report.max_s == 50.0
    assert [f["key"] for f in report.failures] == ["x", "y"]
    assert summarize(fast + [Outcome("a", 3.0, True)] * 3).within_budget


def test_more_failures_than_the_tail_leave_no_finite_p95():
    report = summarize([Outcome("a", 1.0, True)] + [Outcome(str(i), None, False) for i in range(4)])
    assert report.p95_s is None and not report.within_budget


@pytest.mark.parametrize(
    "job_s, slots",
    [
        (0.8, 1),  # 56 waves fit: one slot serves all 48
        (22.5, 24),  # two waves fit: 48 answers need 24 slots
        (45.0, 48),  # one wave: one slot per answer up to the 48th
        (60.0, None),  # a job longer than the budget never fits
    ],
)
def test_required_slots(job_s, slots):
    assert required_slots(50, job_s, 45.0) == slots


def test_the_slot_pool_queues_jobs_that_arrive_at_once():
    active, peak = [0], [0]
    lock = threading.Lock()

    def job():
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        return "ok"

    outcomes = run_with_slots([job] * 8, slots=2, ok=lambda r: r == "ok")
    assert peak[0] == 2
    latencies = sorted(o.latency_s for o in outcomes)
    # Four waves of 0.05 s: the last job ends after about four jobs' time.
    assert latencies[-1] >= 0.19 and latencies[0] < 0.1
    assert all(o.ok for o in outcomes)


def test_a_raising_or_unsuccessful_job_is_a_failed_outcome():
    def boom():
        raise RuntimeError("worker lost")

    outcomes = run_with_slots([boom, lambda: {"status": "error"}, lambda: {"status": "success"}],
                              slots=3, keys=["a", "b", "c"], ok=lambda r: r["status"] == "success")
    assert [(o.key, o.ok) for o in outcomes] == [("a", False), ("b", False), ("c", True)]
    assert "worker lost" in outcomes[0].detail
    with pytest.raises(ValueError):
        run_with_slots([boom], slots=0)
    assert not math.isnan(outcomes[2].latency_s)
