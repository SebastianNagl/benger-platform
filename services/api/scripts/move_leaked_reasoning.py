#!/usr/bin/env python3
"""Move reasoning that leaked into stored answers into the reasoning field.

vLLM's reasoning parser passed the tail of the reasoning into the answer of
some Bienenelfe generations on ZJS Fälle (2026-12-13), followed by a stray
``</think>`` and then the real answer. The leaked part (a median of about
7,000 characters, about 60% of the text) was stored and scored as answer.
The generation worker now splits new answers with
``ai_services.base_service.split_leaked_reasoning``; this command applies the
same rule to the rows stored before.

A row is listed when its ``response_content`` holds a ``</think>`` with no
``<think>`` before it. A listed row with nothing after the stray tag (the
stored answer is only reasoning, which the worker now rejects as an empty
answer) is listed apart for review and never changed. ``--apply`` changes
the other listed rows only, in one transaction:

* ``response_content`` keeps the text after the last stray closing tag;
* everything up to and including that tag is appended to ``reasoning``;
* each text value of ``parsed_annotation`` that holds the stray tag is split
  the same way (free-text answers are stored there whole, and scoring reads
  them from there);
* ``response_metadata`` gets ``leaked_reasoning_moved``,
  ``leaked_reasoning_chars`` (as new generations get them) and
  ``leaked_reasoning_backfilled_at``.

Nothing is deleted, and scores are not recomputed: the affected answers need
a new evaluation run afterwards. ``first_response_content`` (the discarded
first answer of a format retry) stays as stored.

Before it writes, ``--apply`` saves the listed rows' ``response_content``,
``reasoning``, ``parsed_annotation`` and ``response_metadata`` as they are
to a JSON file (``--backup-file``, default
``/tmp/move_leaked_reasoning_<UTC time>.json``); if that file cannot be
written, nothing is changed. ``--restore FILE`` puts those values back:
like ``--apply`` it is a dry run unless ``--apply`` is given too.

The command sets its own ``statement_timeout`` and
``idle_in_transaction_session_timeout`` for its transaction: finding the rows
reads every stored answer, which takes longer than the API's 15 s default.

Usage (inside the api container):
  python /app/scripts/move_leaked_reasoning.py            # dry run
  python /app/scripts/move_leaked_reasoning.py --apply    # write
  python /app/scripts/move_leaked_reasoning.py --restore FILE --apply

On production, once this code is deployed, the dry run is
  kubectl exec -n benger deployment/benger-api -- \\
      python /app/scripts/move_leaked_reasoning.py
``--apply`` changes stored benchmark data: run it only once the dry-run
counts are reviewed and the change is approved. Copy the backup out of the
pod right after (``kubectl cp benger/<api pod>:/tmp/<file> <file>``): the
pod's /tmp does not survive a restart.

The rule is general: ``--apply`` changes every row the dry run lists, across
the whole database and all models. On production 18 rows are expected: on
ZJS Fälle 3 Bienenelfe-Mini and 14 Bienenelfe-1.1 answers, and on
Grundprinzipien (structure ``default``) 1 Qwen3.5-397B answer.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

#: Time limits of this command's own transaction (the API sets 15 s / 30 s).
STATEMENT_TIMEOUT = "30min"
IDLE_IN_TRANSACTION_TIMEOUT = "30min"

#: Fields of each row saved before ``--apply`` and put back by ``--restore``.
BACKUP_FIELDS = ("response_content", "reasoning", "parsed_annotation", "response_metadata")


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


def _generation_model():
    """The ``Generation`` ORM model, with the models its foreign keys point
    to (``tasks``, ``projects``) registered, as a script run alone needs."""
    import project_models  # noqa: F401
    from models import Generation

    return Generation


# A </think> before the first <think> (or with none at all): the first
# </think> then comes before the first <think>. split_leaked_reasoning
# decides again on each row found.
_CANDIDATES_SQL = """
SELECT
    g.id,
    g.model_id,
    m.name AS model_name,
    rg.project_id,
    p.title AS project_title,
    rg.structure_key,
    g.retried,
    g.response_content,
    g.reasoning,
    g.parsed_annotation
FROM generations g
JOIN response_generations rg ON rg.id = g.generation_id
LEFT JOIN projects p ON p.id = rg.project_id
LEFT JOIN llm_models m ON m.id = g.model_id
WHERE strpos(g.response_content, '</think>') > 0
  AND (
      strpos(g.response_content, '<think>') = 0
      OR strpos(g.response_content, '</think>') < strpos(g.response_content, '<think>')
  )
ORDER BY rg.project_id, g.model_id, rg.structure_key, g.id
"""


@dataclass(frozen=True)
class Candidate:
    id: str
    model_id: str
    model_name: str | None
    project_id: str | None
    project_title: str | None
    structure_key: str | None
    retried: bool
    response_content: str
    reasoning: str | None
    parsed_annotation: Any
    answer: str
    leaked: str

    @property
    def model(self) -> str:
        return f"{self.model_name} ({self.model_id})" if self.model_name else self.model_id

    @property
    def project(self) -> str:
        return f"{self.project_title or '-'} ({self.project_id})"

    @property
    def group(self) -> tuple[str, str, str]:
        return (self.project, self.model, self.structure_key or "-")

    @property
    def new_reasoning(self) -> str | None:
        from ai_services.base_service import append_reasoning

        return append_reasoning(self.reasoning, self.leaked)

    @property
    def new_parsed_annotation(self) -> Any:
        return _split_values(self.parsed_annotation)


def _split_values(value: Any) -> Any:
    """``value`` with every string that holds a stray ``</think>`` cut to the
    text after it, at any depth of lists and dicts."""
    from ai_services.base_service import split_leaked_reasoning

    if isinstance(value, str):
        return split_leaked_reasoning(value)[0]
    if isinstance(value, list):
        return [_split_values(item) for item in value]
    if isinstance(value, dict):
        return {key: _split_values(item) for key, item in value.items()}
    return value


def _set_time_limits(db) -> None:
    from sqlalchemy import text

    db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
    db.execute(
        text(f"SET LOCAL idle_in_transaction_session_timeout = '{IDLE_IN_TRANSACTION_TIMEOUT}'")
    )


def find_candidates(db) -> list[Candidate]:
    """Generations whose stored answer holds leaked reasoning."""
    from ai_services.base_service import split_leaked_reasoning
    from sqlalchemy import text

    found = []
    for row in db.execute(text(_CANDIDATES_SQL)):
        answer, leaked = split_leaked_reasoning(row.response_content)
        if leaked is None:
            continue
        found.append(
            Candidate(
                id=row.id,
                model_id=row.model_id,
                model_name=row.model_name,
                project_id=row.project_id,
                project_title=row.project_title,
                structure_key=row.structure_key,
                retried=bool(row.retried),
                response_content=row.response_content,
                reasoning=row.reasoning,
                parsed_annotation=row.parsed_annotation,
                answer=answer,
                leaked=leaked,
            )
        )
    return found


def _print_counts(title: str, counts: Counter) -> None:
    print(title)
    for key, count in sorted(counts.items()):
        print(f"  {count:>6}  {' | '.join(key) if isinstance(key, tuple) else key}")


def report(candidates: list[Candidate], only_reasoning: list[Candidate]) -> dict[str, Any]:
    """Print the counts and the rows of ``candidates`` (to move) and the rows
    of ``only_reasoning`` (left for review); returns the counts for the tests."""
    by_group = Counter(c.group for c in candidates)
    by_model = Counter(c.model for c in candidates)
    by_project = Counter(c.project for c in candidates)
    by_structure = Counter(c.structure_key or "-" for c in candidates)
    print(f"generations with leaked reasoning to move: {len(candidates)}")
    if candidates:
        _print_counts("per project | model | structure:", by_group)
        _print_counts("per model:", by_model)
        _print_counts("per project:", by_project)
        _print_counts("per structure:", by_structure)
        print("rows (id | model | leaked chars of stored chars | parsed_annotation changes | retried):")
        for c in candidates:
            total = len(c.response_content)
            share = len(c.leaked) / total if total else 0.0
            annotation_changes = c.new_parsed_annotation != c.parsed_annotation
            print(
                f"  {c.id} | {c.model} | {len(c.leaked)} of {total} ({share:.0%}) "
                f"| {'yes' if annotation_changes else 'no'} | {'yes' if c.retried else 'no'}"
            )
    print(
        "generations whose answer is only leaked reasoning, left for review: "
        f"{len(only_reasoning)}"
    )
    for c in only_reasoning:
        print(
            f"  {c.id} | {c.model} | {c.project} | {c.structure_key or '-'} "
            f"| {len(c.leaked)} chars"
        )
    return {
        "total": len(candidates),
        "by_group": dict(by_group),
        "by_model": dict(by_model),
        "by_project": dict(by_project),
        "by_structure": dict(by_structure),
        "only_reasoning": [c.id for c in only_reasoning],
    }


def _with_move_recorded(metadata: Any, leaked_chars: int, now: str) -> Any:
    """``response_metadata`` with the move recorded, in its stored shape (an
    object, or the worker's JSON string holding one)."""
    as_string = isinstance(metadata, str)
    data = json.loads(metadata) if as_string else metadata
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return metadata
    data = {
        **data,
        "leaked_reasoning_moved": True,
        "leaked_reasoning_chars": leaked_chars,
        "leaked_reasoning_backfilled_at": now,
    }
    return json.dumps(data) if as_string else data


def write_backup(db, ids: Sequence[str], path: str) -> int:
    """Save the rows' fields as stored to ``path``; the row count."""
    Generation = _generation_model()

    rows = []
    for gid in ids:
        generation = db.get(Generation, gid)
        rows.append({"id": gid, **{f: getattr(generation, f) for f in BACKUP_FIELDS}})
    payload = {
        "written_at": datetime.now(timezone.utc).isoformat(),
        "command": "move_leaked_reasoning",
        "fields": list(BACKUP_FIELDS),
        "rows": rows,
    }
    # "x": never overwrite an earlier backup.
    with open(path, "x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    return len(rows)


def move(db, candidates: Sequence[Candidate]) -> int:
    """Move the leaked part of each row; the number of rows changed.

    A row whose answer changed since it was read is left alone.
    """
    Generation = _generation_model()

    now = datetime.now(timezone.utc).isoformat()
    changed = 0
    for c in candidates:
        generation = db.get(Generation, c.id)
        if generation is None or generation.response_content != c.response_content:
            continue
        generation.response_content = c.answer
        generation.reasoning = c.new_reasoning
        if c.parsed_annotation is not None:
            generation.parsed_annotation = c.new_parsed_annotation
        generation.response_metadata = _with_move_recorded(
            generation.response_metadata, len(c.leaked), now
        )
        changed += 1
    db.flush()
    return changed


def restore(db, path: str, apply: bool) -> int:
    """Put the fields saved in the backup at ``path`` back; the row count."""
    Generation = _generation_model()

    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    rows = payload["rows"]
    print(f"generations to restore from {path}: {len(rows)}")
    restored = 0
    for saved in rows:
        generation = db.get(Generation, saved["id"])
        if generation is None:
            print(f"  {saved['id']}: not found, skipped")
            continue
        print(f"  {saved['id']}")
        if apply:
            for field in BACKUP_FIELDS:
                setattr(generation, field, saved[field])
            restored += 1
    db.flush()
    return restored


def _default_backup_file() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"/tmp/move_leaked_reasoning_{stamp}.json"


def main(argv: Sequence[str] | None = None, db=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "change every row the dry run lists, all models and projects "
            "(default: dry run, report only)"
        ),
    )
    parser.add_argument(
        "--backup-file",
        help="where --apply saves the rows as stored (default: /tmp/move_leaked_reasoning_<UTC time>.json)",
    )
    parser.add_argument(
        "--restore",
        metavar="FILE",
        help="put back the rows saved in FILE by an earlier --apply (with --apply; else a dry run)",
    )
    args = parser.parse_args(argv)

    _bootstrap_path()
    owns_session = db is None
    if owns_session:
        from database import SessionLocal

        db = SessionLocal()
    try:
        _set_time_limits(db)
        if args.restore:
            if not args.apply:
                print("=== DRY RUN (nothing is written; --apply restores the rows) ===")
            restored = restore(db, args.restore, args.apply)
            if args.apply:
                db.commit()
                print(f"restored: {restored}")
            else:
                db.rollback()
            return 0

        if not args.apply:
            print("=== DRY RUN (nothing is written; --apply moves the leaked reasoning) ===")
        found = find_candidates(db)
        to_move = [c for c in found if c.answer]
        report(to_move, [c for c in found if not c.answer])
        if args.apply and to_move:
            backup_file = args.backup_file or _default_backup_file()
            saved = write_backup(db, [c.id for c in to_move], backup_file)
            print(f"before-state of {saved} rows saved to {backup_file}")
            changed = move(db, to_move)
            db.commit()
            print(f"moved leaked reasoning: {changed}")
        else:
            db.rollback()
            if args.apply:
                print("moved leaked reasoning: 0")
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
