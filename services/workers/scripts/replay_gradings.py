#!/usr/bin/env python3
"""Replay the stored gradings of a sheet judge and compare them.

Run inside a worker container of the deployment (it reads the workers'
database and sends real, paid judge calls; it writes nothing)::

    python scripts/replay_gradings.py --evaluation-id <run id> --config-id <config id> \\
        [--limit N] [--user-id <whose key pays>] [--organization-id <org>] [--json]

Every row of the config in the run is graded again under its replay pin:
the sheet and graph revision that graded it and the key table its grade
came from (``evaluation.grading_replay``). The report lists per row whether
the result is identical or what changed, and which rows could not be
replayed losslessly (no graph revision or no recorded key). Exit 0 when
every row was replayed, else 1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORKERS = os.path.dirname(HERE)
for path in (WORKERS, os.path.join(os.path.dirname(WORKERS), "shared")):
    if path not in sys.path:
        sys.path.insert(0, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--evaluation-id", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--user-id", default=None, help="whose judge key pays (default: project creator)")
    parser.add_argument("--organization-id", default=None, help="billing organization (default: the run's)")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = parser.parse_args(argv)

    import tasks  # noqa: F401  (registers the worker's models and overlays)
    from database import SessionLocal
    from evaluation.grading_replay import replay_evaluation

    db = SessionLocal()
    db.expire_on_commit = False
    try:
        report = replay_evaluation(
            db, args.evaluation_id, args.config_id, user_id=args.user_id,
            organization_id=args.organization_id, limit=args.limit,
        )
    finally:
        db.close()
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        for key in ("evaluation_id", "config_id", "metric", "rows", "replayed", "identical",
                    "changed", "failed", "skipped", "all_replayed"):
            print(f"{key}: {report[key]}")
        for result in report["results"]:
            if result["status"] != "identical":
                print(f"{result['status']}: row {result['row_id']} task {result['task_id']} "
                      f"{result.get('reason') or result.get('changed')}")
    return 0 if report["all_replayed"] else 1


if __name__ == "__main__":
    sys.exit(main())
