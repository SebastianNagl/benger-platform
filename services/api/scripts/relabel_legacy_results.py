#!/usr/bin/env python3
"""Move results of earlier metric implementations to their legacy ids, in
every project with evaluation runs.

Migrations 184 (BERTScore and Semantic Similarity on lowercased text) and 185
(FactCC, QAGS and Coherence before core 2.120) run as pre-upgrade hooks, while
worker pods of the previous release may still finish batch runs and store
such results under the fixed ids. Run this command once right after the
rollout, when every worker runs the new core and before new batch runs start.
It applies the same details-based pass the import paths use
(``legacy_result_import.relabel_legacy_imports``): earlier rows get the legacy
ids, their run records follow and the project's configs of those rows move
to ``<old id><suffix>`` (``-cased``, ``-kryscinski2020``, ``-wang2020``,
``-entitygraph``), except a config that already holds current results, which
keeps its id so those results stay with it. Current rows and rows already
moved are left alone, so a second run moves nothing.

Usage (inside the api container):
  python /app/scripts/relabel_legacy_results.py --dry-run   # report only
  python /app/scripts/relabel_legacy_results.py             # commit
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
    from legacy_result_import import relabel_legacy_imports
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
            counts = relabel_legacy_imports(db, project_id)
            if args.dry_run:
                db.rollback()
            else:
                db.commit()
            if not counts:
                continue
            print(f"project={project_id}: {dict(sorted(counts.items()))}")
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
