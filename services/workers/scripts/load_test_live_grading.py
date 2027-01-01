#!/usr/bin/env python3
"""Measure live gradings of a rehearsal against the registered budget.

Run inside a worker container of the deployment under test (it reads the
database the workers use), after synthetic students submitted in a burst,
for example with ``scripts/load_test_annotation.py`` (the burst user: 50
users, spawn rate 50, one submission each)::

    python scripts/load_test_live_grading.py --project-id <id> \\
        --since 2027-02-05T09:00:00Z [--until ...] [--budget 45] [--expect 50] [--json]

Per answer submitted to the project in the window it reports the time from
submitting to the end of its grading on submit
(``evaluation.grading_load.submission_latencies``), then the summary: count,
completed, failed, p50, p95, max, whether p95 is within the budget, and how
many worker slots it would need at the measured time of one grading
(``required_slots``; the fastest finished answer stands for that time, as it
queued behind nothing). An answer without a finished grading counts as
infinitely late. Exit 0 when p95 is within the budget and at least
``--expect`` answers were found, else 1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WORKERS = os.path.dirname(HERE)
for path in (WORKERS, os.path.join(os.path.dirname(WORKERS), "shared")):
    if path not in sys.path:
        sys.path.insert(0, path)


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    from evaluation.grading_load import (
        DEFAULT_BUDGET_S,
        DEFAULT_SUBMISSIONS,
        required_slots,
        submission_latencies,
        summarize,
    )

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--since", required=True, type=_time, help="start of the burst (ISO 8601)")
    parser.add_argument("--until", type=_time, default=None, help="end of the window (ISO 8601)")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S, help="p95 budget in seconds")
    parser.add_argument("--expect", type=int, default=DEFAULT_SUBMISSIONS,
                        help="answers the burst submitted")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)

    from database import SessionLocal

    db = SessionLocal()
    try:
        outcomes = submission_latencies(db, args.project_id, args.since, args.until)
    finally:
        db.close()
    report = summarize(outcomes, args.budget)
    finished = [o.latency_s for o in outcomes if o.ok and o.latency_s is not None]
    job_s = min(finished) if finished else None
    result = {
        **report.as_dict(),
        "expected": args.expect,
        "one_grading_s": job_s,
        "slots_needed": required_slots(max(args.expect, 1), job_s, args.budget) if job_s else None,
    }
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        for key in ("submissions", "expected", "completed", "failed", "p50_s", "p95_s", "max_s",
                    "budget_s", "within_budget", "one_grading_s", "slots_needed"):
            print(f"{key}: {result[key]}")
        for failure in report.failures[:20]:
            print(f"failed: {failure['key']} {failure['detail']}")
    return 0 if report.within_budget and report.submissions >= args.expect else 1


if __name__ == "__main__":
    sys.exit(main())
