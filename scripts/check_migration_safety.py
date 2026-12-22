#!/usr/bin/env python3
"""Flag migrations that break the release still running during a deploy.

Migrations run before the new pods start, while the previous release keeps
serving for the length of the rollout (and again after a ``helm rollback``).
That release must keep working against the new schema, so a schema change is
done expand-then-contract: first ship code that no longer uses the old shape,
then remove the old shape in a later release.

This check reads the ``upgrade()`` side of every revision (the functions and
module-level SQL strings ``upgrade`` reaches; ``downgrade`` is ignored) and
flags the steps the old release cannot survive:

- ``drop_column`` / ``DROP COLUMN``: old code still selects or inserts it;
- ``drop_table`` / ``DROP TABLE``: old code still reads it;
- ``alter_column(..., nullable=False)`` / ``SET NOT NULL``: old code still
  inserts rows without the column;
- renames (``rename_table``, ``alter_column(new_column_name=...)``,
  ``ALTER TABLE ... RENAME``): old code still uses the old name;
- ``create_index`` / ``CREATE INDEX`` on an existing table without
  ``CONCURRENTLY``: it blocks every write to the table while it builds.

A table the same revision creates is exempt from the drop and index rules.

A revision that is the contract phase of such a change says so explicitly
with a module-level ``contract_phase`` string naming why it is safe, e.g.::

    contract_phase = "release 2026-12-20 stopped reading projects.legacy_flag"

Revisions numbered below ``FIRST_CHECKED_REVISION`` shipped before this check
and are not re-examined.

Every revision, old ones included, whose ``upgrade()`` does autocommit work
(``autocommit_block()``, ``postgresql_concurrently=True`` or ``CONCURRENTLY``
in its SQL) must be flagged ``concurrently = True``: alembic/env.py then runs
it without the 60 s statement_timeout, which would otherwise cut off its
transactional steps (a ``SET NOT NULL`` after a batched fill) on a large
database. A ``contract_phase`` marker does not accept a missing flag.

Usage: check_migration_safety.py [VERSIONS_DIR]   (exit 1 on a finding)
Stdlib only; run by scripts/check_migrations_health.sh in CI.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_VERSIONS = REPO / "services" / "api" / "alembic" / "versions"

# The first revision number this check applies to (200 was the head when it
# was introduced).
FIRST_CHECKED_REVISION = 201

MARKER = "contract_phase"

# utils/migration_timeouts.py CONCURRENTLY_FLAG.
CONCURRENTLY_FLAG = "concurrently"

_REVISION_FILE = re.compile(r"^(\d+)_\w+\.py$")

_SQL_RULES = [
    ("drop_column", re.compile(r"\bDROP\s+COLUMN\b", re.IGNORECASE)),
    ("drop_table", re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<table>[\w.\"{}]+)", re.IGNORECASE)),
    ("not_null", re.compile(r"\bSET\s+NOT\s+NULL\b", re.IGNORECASE)),
    ("rename", re.compile(r"\bALTER\s+TABLE\b[^;]*?\bRENAME\b", re.IGNORECASE | re.DOTALL)),
]
_CONCURRENTLY = re.compile(r"\bCONCURRENTLY\b", re.IGNORECASE)
_CREATE_TABLE = re.compile(
    r"\bCREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<table>[\w.\"]+)", re.IGNORECASE
)
_CREATE_INDEX = re.compile(
    r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?P<concurrently>CONCURRENTLY\s+)?"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?:[\w\"{}]+\s+)?ON\s+(?:ONLY\s+)?(?P<table>[\w.\"{}]+)",
    re.IGNORECASE,
)

_REASONS = {
    "drop_column": "drops a column the running release may still select or insert",
    "drop_table": "drops a table the running release may still read",
    "not_null": "makes a column NOT NULL; the running release may still insert rows without it",
    "rename": "renames a table or column the running release still uses by its old name",
    "index": "builds an index on an existing table without CONCURRENTLY, blocking its writes",
    "concurrently_flag": (
        f"does autocommit work without `{CONCURRENTLY_FLAG} = True`, so statement_timeout"
        " cuts off its transactional steps"
    ),
}


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    rule: str
    detail: str

    def render(self, root: Path) -> str:
        try:
            shown = self.path.relative_to(root)
        except ValueError:
            shown = self.path
        return f"{shown}:{self.line}: {self.rule}: {_REASONS[self.rule]} ({self.detail})"


def _table_name(raw: str) -> str:
    return raw.strip('"').split(".")[-1].strip('"').lower()


# Module-level ``NAME = "text"`` constants of the revision being checked, so
# ``op.create_index(INDEX, TABLE, ...)`` resolves its table name.
_constants: dict[str, str] = {}


def _module_constants(tree: ast.Module) -> dict[str, str]:
    constants = {}
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = stmt.value.value
    return constants


def _string_value(node: ast.AST, resolve_names: bool = False) -> str | None:
    """A string constant, or an f-string with its placeholders as ``{}``.
    With ``resolve_names``, a name bound to a module-level string too."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if resolve_names and isinstance(node, ast.Name):
        return _constants.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def _skipped_strings(tree: ast.AST) -> set[int]:
    """Docstrings, and the constant pieces of f-strings (the f-string itself
    is read whole)."""
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            ids.update(id(value) for value in node.values)
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for stmt in body:
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, (ast.Constant, ast.JoinedStr)):
                    ids.add(id(stmt.value))
    return ids


def _reachable_from_upgrade(tree: ast.Module) -> list[ast.AST]:
    """The module-level functions and assignments ``upgrade`` reaches."""
    defs: dict[str, ast.AST] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs[stmt.name] = stmt
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    defs[target.id] = stmt
    if "upgrade" not in defs:
        return []
    seen: set[str] = set()
    queue = ["upgrade"]
    while queue:
        name = queue.pop()
        if name in seen or name not in defs or name.startswith("downgrade"):
            continue
        seen.add(name)
        for node in ast.walk(defs[name]):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                queue.append(node.id)
    return [defs[name] for name in seen]


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _is_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _call_table(call: ast.Call, position: int, keyword: str) -> str | None:
    node = _keyword(call, keyword)
    if node is None and len(call.args) > position:
        node = call.args[position]
    value = _string_value(node, resolve_names=True) if node is not None else None
    return _table_name(value) if value and "{}" not in value else None


def _created_tables(nodes: Iterable[ast.AST], docstrings: set[int]) -> set[str]:
    tables = set()
    for root in nodes:
        for node in ast.walk(root):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "create_table"
            ):
                table = _call_table(node, 0, "table_name")
                if table:
                    tables.add(table)
            text = _string_value(node) if id(node) not in docstrings else None
            if text:
                for match in _CREATE_TABLE.finditer(text):
                    tables.add(_table_name(match.group("table")))
    return tables


def _findings_in(path: Path, tree: ast.Module) -> Iterator[Finding]:
    docstrings = _skipped_strings(tree)
    nodes = _reachable_from_upgrade(tree)
    created = _created_tables(nodes, docstrings)
    for root in nodes:
        for node in ast.walk(root):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                yield from _call_findings(path, node, created)
            if id(node) in docstrings:
                continue
            text = _string_value(node)
            if text:
                yield from _sql_findings(path, node.lineno, text, created)


def _call_findings(path: Path, call: ast.Call, created: set[str]) -> Iterator[Finding]:
    attr = call.func.attr
    line = call.lineno
    if attr == "drop_column":
        table = _call_table(call, 0, "table_name") or "?"
        column = _call_table(call, 1, "column_name") or "?"
        yield Finding(path, line, "drop_column", f"drop_column({table}.{column})")
    elif attr == "drop_table":
        table = _call_table(call, 0, "table_name")
        if table not in created or table is None:
            yield Finding(path, line, "drop_table", f"drop_table({table or '?'})")
    elif attr == "rename_table":
        yield Finding(path, line, "rename", "rename_table()")
    elif attr == "alter_column":
        nullable = _keyword(call, "nullable")
        if isinstance(nullable, ast.Constant) and nullable.value is False:
            yield Finding(path, line, "not_null", "alter_column(nullable=False)")
        if _keyword(call, "new_column_name") is not None:
            yield Finding(path, line, "rename", "alter_column(new_column_name=...)")
    elif attr == "create_index":
        if _is_true(_keyword(call, "postgresql_concurrently")):
            return
        table = _call_table(call, 1, "table_name")
        if table is None or table not in created:
            yield Finding(path, line, "index", f"create_index on {table or '?'}")


def _sql_findings(path: Path, line: int, text: str, created: set[str]) -> Iterator[Finding]:
    for rule, pattern in _SQL_RULES:
        for match in pattern.finditer(text):
            if rule == "drop_table":
                table = match.group("table")
                if "{}" not in table and _table_name(table) in created:
                    continue
            yield Finding(path, line, rule, " ".join(match.group(0).split())[:60])
    for match in _CREATE_INDEX.finditer(text):
        if match.group("concurrently"):
            continue
        table = match.group("table")
        if "{}" not in table and _table_name(table) in created:
            continue
        yield Finding(path, line, "index", " ".join(match.group(0).split())[:60])


def _autocommit_findings(path: Path, tree: ast.Module) -> Iterator[Finding]:
    """The first autocommit step of an ``upgrade`` whose revision is not
    flagged ``concurrently = True``."""
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and _is_true(stmt.value)
            and any(isinstance(t, ast.Name) and t.id == CONCURRENTLY_FLAG for t in stmt.targets)
        ):
            return
    docstrings = _skipped_strings(tree)
    steps = []
    for root in _reachable_from_upgrade(tree):
        for node in ast.walk(root):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "autocommit_block":
                    steps.append((node.lineno, "autocommit_block()"))
                elif _is_true(_keyword(node, "postgresql_concurrently")):
                    steps.append((node.lineno, f"{node.func.attr}(postgresql_concurrently=True)"))
            if id(node) in docstrings:
                continue
            text = _string_value(node)
            if text and _CONCURRENTLY.search(text):
                steps.append((node.lineno, "CONCURRENTLY in SQL"))
    if steps:
        line, detail = min(steps)
        yield Finding(path, line, "concurrently_flag", detail)


def _marker(tree: ast.Module) -> str | None:
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == MARKER for t in stmt.targets
        ):
            value = _string_value(stmt.value)
            return value.strip() if value else ""
    return None


def check(versions: Path, first: int = FIRST_CHECKED_REVISION):
    """Returns ``(findings, accepted)``: unmarked findings, and the files whose
    findings a ``contract_phase`` marker accepts, with its text."""
    findings: list[Finding] = []
    accepted: list[tuple] = []
    for path in sorted(versions.glob("*.py")):
        match = _REVISION_FILE.match(path.name)
        if not match:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        findings.extend(_autocommit_findings(path, tree))
        if int(match.group(1)) < first:
            continue
        _constants.clear()
        _constants.update(_module_constants(tree))
        found = sorted(set(_findings_in(path, tree)), key=lambda f: (f.line, f.rule))
        if not found:
            continue
        marker = _marker(tree)
        if marker:
            accepted.append((path, marker, found))
        else:
            findings.extend(found)
    return findings, accepted


def main(argv: list[str]) -> int:
    versions = Path(argv[1]) if len(argv) > 1 else DEFAULT_VERSIONS
    findings, accepted = check(versions)
    for path, marker, found in accepted:
        rules = ", ".join(sorted({f.rule for f in found}))
        print(f"contract phase accepted: {path.name} ({rules}): {marker}")
    if not findings:
        print("Migration expand/contract check passed")
        return 0
    print("Migrations that break the release still running during a deploy:")
    for finding in findings:
        print("  " + finding.render(REPO))
    print(
        "\nSplit the change: first release code that no longer needs the old\n"
        "column/table/name (and give new NOT NULL columns a server default),\n"
        "then remove it in a later revision that sets\n"
        f'  {MARKER} = "<which release stopped using it>"\n'
        "Build indexes on existing tables with CONCURRENTLY in an\n"
        "autocommit_block() and flag every revision with autocommit work\n"
        f"`{CONCURRENTLY_FLAG} = True`."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
