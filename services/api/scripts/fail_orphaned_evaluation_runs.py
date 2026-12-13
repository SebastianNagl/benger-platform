#!/usr/bin/env python3
"""List batch evaluation runs left ``running`` by a killed orchestrator, and
mark named ones failed.

``tasks.run_evaluation`` acknowledges its message on receipt, so a worker
process killed during its setup (the OOM killer, the hard time limit) left its
run ``running`` forever with nothing dispatched. Runs started since the worker
stamps ``eval_metadata.orchestrator_started_at`` are failed by the beat task
``tasks.reap_orphaned_evaluation_runs`` on its own
(``shared/orphaned_evaluation_runs.py``). Runs set ``running`` by an earlier
release carry no stamp, so nothing tells when their orchestrator started and
the reaper leaves them alone; this command handles those.

The default is a dry run: it lists every ``running`` batch run that never
dispatched cells in its latest attempt, with its project, age, scored rows and
judge runs, and writes nothing. A run without the stamp is listed once it is
older than ``--min-age-hours`` (24 by default), well past any orchestrator's
time limit. ``--apply --run-id ID`` marks only the named runs failed, with the
reaper's error message, and their ``running`` judge runs failed, in one
transaction. It refuses, and writes nothing, when a named run is not listed or
already has scored rows (such a run needs its rows settled by the worker).

Usage (inside the api container):
  python /app/scripts/fail_orphaned_evaluation_runs.py                 # dry run
  python /app/scripts/fail_orphaned_evaluation_runs.py --apply \\
      --run-id 205bcf15-1247-497e-b87a-7c968b8508d1                   # write

On production, once this code is deployed, the dry run is
  kubectl exec -n benger deployment/benger-api -- \\
      python /app/scripts/fail_orphaned_evaluation_runs.py
``--apply`` changes production data: run it only for runs the dry run lists
and after the change is approved.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta


def _bootstrap_path() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (
        "/shared",
        "/app",
        os.path.dirname(here),
        os.path.join(os.path.dirname(os.path.dirname(here)), "shared"),
    ):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)


@dataclass(frozen=True)
class Candidate:
    id: str
    project_id: str
    project_title: str | None
    model_id: str
    created_at: datetime
    stamped: bool
    scored_rows: int
    judge_runs: tuple[str, ...]


def _undispatched_unstamped(meta, created_at, now, min_age) -> bool:
    from orphaned_evaluation_runs import DISPATCHED_KEY, STARTED_KEY

    meta = meta if isinstance(meta, dict) else {}
    return (
        STARTED_KEY not in meta
        and DISPATCHED_KEY not in meta
        and meta.get("evaluation_type") != "immediate"
        and now - created_at > min_age
    )


def find_candidates(db, min_age: timedelta) -> list[Candidate]:
    """``running`` batch runs with no cells dispatched in their latest attempt."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from orphaned_evaluation_runs import STARTED_KEY, is_orphaned
    from project_models import Project
    from sqlalchemy import func

    now = db.query(func.now()).scalar()
    found = []
    rows = (
        db.query(EvaluationRun, Project.title)
        .outerjoin(Project, Project.id == EvaluationRun.project_id)
        .filter(EvaluationRun.status == "running")
        .order_by(EvaluationRun.created_at)
    )
    for run, title in rows:
        meta = run.eval_metadata if isinstance(run.eval_metadata, dict) else {}
        if not (
            is_orphaned(meta, now)
            or _undispatched_unstamped(meta, run.created_at, now, min_age)
        ):
            continue
        found.append(
            Candidate(
                id=run.id,
                project_id=run.project_id,
                project_title=title,
                model_id=run.model_id,
                created_at=run.created_at,
                stamped=STARTED_KEY in meta,
                scored_rows=db.query(TaskEvaluation)
                .filter(TaskEvaluation.evaluation_id == run.id)
                .count(),
                judge_runs=tuple(
                    status
                    for (status,) in db.query(EvaluationJudgeRun.status).filter(
                        EvaluationJudgeRun.evaluation_id == run.id
                    )
                ),
            )
        )
    return found


def report(candidates: Sequence[Candidate]) -> None:
    print(f"running batch runs that never dispatched: {len(candidates)}")
    for c in candidates:
        kind = "reaper fails it" if c.stamped else "no start stamp, needs this command"
        print(
            f"  {c.id}  {c.project_title or '-'} ({c.project_id}) | {c.model_id} | "
            f"created {c.created_at.isoformat()} | scored rows {c.scored_rows} | "
            f"judge runs {list(c.judge_runs)} | {kind}"
        )


def fail_runs(db, run_ids: Sequence[str]) -> int:
    """Mark ``run_ids`` failed, each re-read under a row lock and still
    ``running``, and their ``running`` judge runs; returns the runs failed."""
    from models import EvaluationJudgeRun, EvaluationRun
    from orphaned_evaluation_runs import ERROR_MESSAGE
    from sqlalchemy import func

    now = db.query(func.now()).scalar()
    failed = 0
    for run_id in run_ids:
        run = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == run_id)
            .with_for_update()
            .first()
        )
        if run is None or run.status != "running":
            continue
        run.status = "failed"
        run.error_message = ERROR_MESSAGE
        run.completed_at = now
        for judge_run in db.query(EvaluationJudgeRun).filter(
            EvaluationJudgeRun.evaluation_id == run_id,
            EvaluationJudgeRun.status == "running",
        ):
            judge_run.status = "failed"
            judge_run.error_message = ERROR_MESSAGE
            judge_run.completed_at = now
            judge_run.samples_evaluated = 0
        failed += 1
    return failed


def main(argv: Sequence[str] | None = None, db=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help="mark the runs named with --run-id failed (default: dry run)",
    )
    parser.add_argument(
        "--run-id",
        action="append",
        default=[],
        help="a listed run to mark failed with --apply; repeat for several",
    )
    parser.add_argument(
        "--min-age-hours",
        type=float,
        default=24.0,
        help="list a run without a start stamp only once it is this old",
    )
    args = parser.parse_args(argv)
    if args.apply and not args.run_id:
        parser.error("--apply needs at least one --run-id from the dry run")
    _bootstrap_path()
    owns_session = db is None
    if owns_session:
        from database import SessionLocal

        db = SessionLocal()
    try:
        if not args.apply:
            print("=== DRY RUN (nothing is written; --apply --run-id ID writes) ===")
        candidates = find_candidates(db, timedelta(hours=args.min_age_hours))
        report(candidates)
        if not args.apply:
            db.rollback()
            return 0
        listed = {c.id: c for c in candidates}
        refused = [
            f"{run_id}: not listed above" if run_id not in listed
            else f"{run_id}: has {listed[run_id].scored_rows} scored rows"
            for run_id in args.run_id
            if run_id not in listed or listed[run_id].scored_rows
        ]
        if refused:
            db.rollback()
            print("REFUSED, nothing written:")
            for line in refused:
                print(f"  {line}")
            return 1
        failed = fail_runs(db, args.run_id)
        db.commit()
        print(f"marked failed: {failed}")
        return 0
    except Exception as e:  # noqa: BLE001
        db.rollback()
        print(f"ERROR: {e}")
        return 2
    finally:
        if owns_session:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
