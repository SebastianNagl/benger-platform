#!/usr/bin/env python3
"""Flag stored generations whose output used up ``max_tokens`` as truncated.

Until the worker learned it, ``generations.truncated`` came from the finish
reason alone, so an answer cut off at ``max_tokens`` under a normal-stop
finish reason was stored and scored as complete. On DeepInfra,
``Qwen/Qwen3.5-122B-A10B`` returned its unclosed reasoning as the answer with
``finish_reason="stop"`` at exactly ``max_tokens``. New generations are
flagged by ``ai_services.base_service.reached_token_limit``; this command
applies the same rule to the rows stored before.

A row is flagged when ``truncated`` is false and its effective output tokens
(``completion_tokens``, or ``total_tokens - prompt_tokens`` where that is
larger, as on Gemini) reach the ``max_tokens`` recorded in its
``response_metadata``. Only the ``truncated`` column changes; the answer,
its scores and the ``response_metadata`` blob stay as stored.

Rows answered by a format retry (``retried``) store the usage of both calls
summed, so their usage cannot show whether the answer that was kept hit the
limit. They are listed for review and never flagged.

The default is a dry run: it reads, prints the rows it would flag per
project, model and prompt structure, and writes nothing. ``--apply`` flags
them in one transaction. A second run finds nothing left to flag.

Usage (inside the api container):
  python /app/scripts/mark_token_limit_truncations.py            # dry run
  python /app/scripts/mark_token_limit_truncations.py --apply    # write

On production, once this code is deployed, the dry run is
  kubectl exec -n benger deployment/benger-api -- \\
      python /app/scripts/mark_token_limit_truncations.py
``--apply`` changes stored benchmark data: run it only once the dry-run
counts are reviewed and the change is approved.

The rule is general: ``--apply`` flags every row the dry run lists, across
the whole database and all models, not only ``Qwen/Qwen3.5-122B-A10B``. On
production about 142 rows are expected: about 141 Qwen3.5-122B cells (ZJS
and Grundprinzipien) plus 1 ``claude-sonnet-4-6`` cell. The dry-run table is
what gets reviewed and approved before ``--apply`` is run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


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


# usage_stats and response_metadata are json columns; a row stores either an
# object or (response_metadata, written with json.dumps) a JSON string that
# holds the object. Postgres cannot read a field of a json value that holds a
# \u0000 escape anywhere (a stored prompt may), so the text is read with each
# \u0000 turned into \ufffd first: still valid JSON in every escaping, and
# only string values change, which are never read. Only the counts leave the
# database, not the prompts the metadata also carries.
_CANDIDATES_SQL = r"""
WITH raw AS (
    SELECT
        g.id,
        g.model_id,
        g.retried,
        rg.project_id,
        p.title AS project_title,
        rg.structure_key,
        replace(g.usage_stats::text, '\u0000', '\ufffd')::json AS usage,
        replace(g.response_metadata::text, '\u0000', '\ufffd')::json AS meta
    FROM generations g
    JOIN response_generations rg ON rg.id = g.generation_id
    LEFT JOIN projects p ON p.id = rg.project_id
    WHERE g.truncated IS FALSE
      AND g.usage_stats IS NOT NULL
      AND g.response_metadata IS NOT NULL
),
stored AS (
    SELECT
        id, model_id, retried, project_id, project_title, structure_key,
        CASE WHEN json_typeof(usage) = 'string'
             THEN (usage #>> '{}')::json ELSE usage END AS usage,
        CASE WHEN json_typeof(meta) = 'string'
             THEN (meta #>> '{}')::json ELSE meta END AS meta
    FROM raw
)
SELECT
    id, model_id, retried, project_id, project_title, structure_key,
    usage ->> 'prompt_tokens' AS prompt_tokens,
    usage ->> 'completion_tokens' AS completion_tokens,
    usage ->> 'total_tokens' AS total_tokens,
    meta ->> 'max_tokens' AS max_tokens
FROM stored
WHERE json_typeof(usage) = 'object' AND json_typeof(meta) = 'object'
ORDER BY project_id, model_id, structure_key, id
"""


@dataclass(frozen=True)
class Candidate:
    id: str
    model_id: str
    project_id: str | None
    project_title: str | None
    structure_key: str | None
    output_tokens: int
    max_tokens: float
    retried: bool

    @property
    def group(self) -> tuple[str, str, str]:
        project = self.project_title or "-"
        return (f"{project} ({self.project_id})", self.model_id, self.structure_key or "-")


def _number(text: str | None) -> float | None:
    """A count read with ``->>`` as text, or None."""
    if text is None:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def find_candidates(db) -> list[Candidate]:
    """Unflagged generations whose output reached their ``max_tokens``."""
    from ai_services.base_service import effective_output_tokens, reached_token_limit
    from sqlalchemy import text

    found = []
    for row in db.execute(text(_CANDIDATES_SQL)):
        usage = {
            key: value
            for key, value in (
                ("prompt_tokens", _number(row.prompt_tokens)),
                ("completion_tokens", _number(row.completion_tokens)),
                ("total_tokens", _number(row.total_tokens)),
            )
            if value is not None
        }
        max_tokens = _number(row.max_tokens)
        if not reached_token_limit(usage, max_tokens):
            continue
        found.append(
            Candidate(
                id=row.id,
                model_id=row.model_id,
                project_id=row.project_id,
                project_title=row.project_title,
                structure_key=row.structure_key,
                output_tokens=effective_output_tokens(usage),
                max_tokens=max_tokens,
                retried=bool(row.retried),
            )
        )
    return found


def _print_counts(title: str, counts: Counter) -> None:
    print(title)
    for key, count in sorted(counts.items()):
        print(f"  {count:>6}  {' | '.join(key) if isinstance(key, tuple) else key}")


def report(to_flag: list[Candidate], retried: list[Candidate]) -> dict[str, Any]:
    """Print the counts; returns them for the caller and the tests."""
    by_group = Counter(c.group for c in to_flag)
    by_model = Counter(c.model_id for c in to_flag)
    by_project = Counter(c.group[0] for c in to_flag)
    by_structure = Counter(c.structure_key or "-" for c in to_flag)
    print(f"generations to flag truncated: {len(to_flag)}")
    if to_flag:
        _print_counts("per project | model | structure:", by_group)
        _print_counts("per model:", by_model)
        _print_counts("per project:", by_project)
        _print_counts("per structure:", by_structure)
    print(f"format-retried generations at the limit, left for review: {len(retried)}")
    for c in retried:
        print(
            f"  {c.id}  {c.model_id} | {c.group[0]} | {c.group[2]} "
            f"| summed output {c.output_tokens} of max_tokens {c.max_tokens:g}"
        )
    return {
        "total": len(to_flag),
        "by_group": dict(by_group),
        "by_model": dict(by_model),
        "by_project": dict(by_project),
        "by_structure": dict(by_structure),
        "retried": [c.id for c in retried],
    }


def flag(db, ids: Sequence[str]) -> int:
    """Set ``truncated`` on ``ids`` that are still unflagged; the row count."""
    from sqlalchemy import bindparam, text

    if not ids:
        return 0
    statement = text(
        "UPDATE generations SET truncated = TRUE "
        "WHERE id IN :ids AND truncated IS FALSE"
    ).bindparams(bindparam("ids", expanding=True))
    return db.execute(statement, {"ids": list(ids)}).rowcount


def main(argv: Sequence[str] | None = None, db=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "flag every row the dry run lists, all models and projects "
            "(default: dry run, report only)"
        ),
    )
    args = parser.parse_args(argv)

    _bootstrap_path()
    owns_session = db is None
    if owns_session:
        from database import SessionLocal

        db = SessionLocal()
    try:
        if not args.apply:
            print("=== DRY RUN (nothing is written; --apply flags the rows) ===")
        candidates = find_candidates(db)
        to_flag = [c for c in candidates if not c.retried]
        retried = [c for c in candidates if c.retried]
        report(to_flag, retried)
        if args.apply:
            updated = flag(db, [c.id for c in to_flag])
            db.commit()
            print(f"flagged truncated: {updated}")
        else:
            db.rollback()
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
