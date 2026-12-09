#!/usr/bin/env python3
"""Move BERTScore and Semantic Similarity results computed on lowercased text
to their legacy ids, in every project with evaluation runs.

Migration 184 runs as a pre-upgrade hook, while worker pods of the previous
release may still finish batch runs and store lowercased results under the
fixed ids ``bertscore`` and ``semantic_similarity``. Run this command once
right after the rollout, when every worker runs core 2.119 or later and before
new batch runs start. It applies the same details-based pass the import paths
use (``lowercased_legacy_import.relabel_lowercased_imports``): lowercased rows
get the legacy ids, their run records follow and the project's configs of
those rows move to ``<old id>-cased``, except a config that already holds
cased results, which keeps its id so those results stay with it. Cased rows
and rows already moved are left alone, so a second run moves nothing.

Usage (inside the api container):
  python /app/scripts/relabel_lowercased_semantic_results.py --dry-run   # report only
  python /app/scripts/relabel_lowercased_semantic_results.py             # commit
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional, Sequence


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


def main(argv: Optional[Sequence[str]] = None, db=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would move and roll back instead of committing",
    )
    args = parser.parse_args(argv)

    _bootstrap_path()
    import models  # noqa: F401
    import project_models  # noqa: F401
    from lowercased_legacy_import import relabel_lowercased_imports
    from models import EvaluationRun

    owns_session = db is None
    if owns_session:
        from database import SessionLocal

        db = SessionLocal()
    totals: dict = {}
    try:
        if args.dry_run:
            print("=== DRY RUN (no changes will be committed) ===")
        project_ids = sorted(
            row.project_id
            for row in db.query(EvaluationRun.project_id).distinct()
            if row.project_id
        )
        for project_id in project_ids:
            counts = relabel_lowercased_imports(db, project_id)
            if args.dry_run:
                db.rollback()
            else:
                db.commit()
            if not counts:
                continue
            print(f"project={project_id}: {counts}")
            for metric, count in counts.items():
                totals[metric] = totals.get(metric, 0) + count
        print(f"projects scanned: {len(project_ids)}")
        print(f"task results moved in total: {totals or 'none'}")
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
