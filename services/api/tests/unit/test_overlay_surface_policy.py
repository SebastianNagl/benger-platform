"""The extended overlay imports only public platform modules from now on.

``tests/contracts/overlay_imports.json`` pins every platform symbol
``benger_extended`` imports (``test_overlay_surface.py`` resolves them). The
platform's contract with the overlay is its public modules: a router module
(``routers.*``) or a private name (a module path part or symbol starting
with ``_``) can change with any refactor. The imports of that kind the overlay
had when this rule came in are listed in
``tests/contracts/overlay_import_allowlist.json``; this test fails

- on a pinned private or ``routers.*`` import missing from that list, so a new
  one never lands: the overlay's ``scripts/overlay_imports.py --check`` fails
  for every import the platform does not pin, and pinning it here fails this
  test, and
- on a listed entry the overlay no longer imports, so the list only shrinks as
  the overlay moves to the public modules (``services.project_access``,
  ``auth_module.auth_cookies`` and the public names next to the old private
  ones).

A new need is met by making the symbol public in a non-router module, not by
extending the list.

The section covers both halves of the document (``api_shared`` and
``workers``); the workers copy under services/workers/tests/contracts/ is the
same document, written by the same command.
"""

from __future__ import annotations

import json
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"
SECTIONS = ("api_shared", "workers")


def reaches_in(module: str, name: str | None) -> bool:
    """A ``routers.*`` module or a private module part or symbol."""
    parts = module.split(".") + ([name] if name else [])
    if parts[0] == "routers":
        return True
    return any(part.startswith("_") and not part.startswith("__") for part in parts)


def _key(entry: dict) -> tuple[str, str, str]:
    return entry["section"], entry["module"], entry["name"] or ""


def _label(key: tuple[str, str, str]) -> str:
    section, module, name = key
    return f"[{section}] {module}" + (f":{name}" if name else "")


def _pinned() -> dict[tuple[str, str, str], list[str]]:
    doc = json.loads((CONTRACTS / "overlay_imports.json").read_text(encoding="utf-8"))
    return {
        (section, e["module"], e["name"] or ""): e["importers"]
        for section in SECTIONS
        for e in doc[section]
        if reaches_in(e["module"], e["name"])
    }


def _allowed() -> set[tuple[str, str, str]]:
    doc = json.loads((CONTRACTS / "overlay_import_allowlist.json").read_text(encoding="utf-8"))
    return {_key(e) for e in doc["entries"]}


def test_reaches_in():
    assert reaches_in("routers.projects.helpers", "check_project_accessible")
    assert reaches_in("routers", None)
    assert reaches_in("tasks", "_get_insensitive")
    assert reaches_in("services._private", "thing")
    assert not reaches_in("services.project_access", "check_project_accessible")
    assert not reaches_in("module", "__version__")
    assert not reaches_in("app.routers_like", "x")


def test_allowlist_entries_are_private_or_router_imports():
    wrong = sorted(k for k in _allowed() if not reaches_in(k[1], k[2] or None))
    assert not wrong, "allowlist entries that are public imports: " + ", ".join(map(_label, wrong))


def test_no_new_private_or_router_import():
    pinned = _pinned()
    new = sorted(pinned.keys() - _allowed())
    assert not new, (
        "benger_extended imports private or routers.* platform symbols that are not "
        "on the shrinking list in tests/contracts/overlay_import_allowlist.json:\n"
        + "\n".join(f"  {_label(k)} (imported by {', '.join(pinned[k])})" for k in new)
        + "\nMake the symbol public in a non-router module (services/, auth_module/, "
        "a shared module) and import it from there instead."
    )


def test_allowlist_only_shrinks():
    gone = sorted(_allowed() - _pinned().keys())
    assert not gone, (
        "benger_extended no longer imports these listed symbols; drop them from "
        "tests/contracts/overlay_import_allowlist.json (and any compatibility alias "
        "kept only for them):\n" + "\n".join(f"  {_label(k)}" for k in gone)
    )


def test_the_rubric_overlay_imports_no_private_or_router_symbol():
    """The additional overlay for rubric functionality has its own pin pair
    (``overlay_imports_rubric.json``, core 2.134) and no allowlist: it
    starts on the public modules, so a ``routers.*`` or private import it
    pins fails here (and its own ``--check`` fails before it is pinned)."""
    doc = json.loads((CONTRACTS / "overlay_imports_rubric.json").read_text(encoding="utf-8"))
    reaching = sorted(
        _label((section, e["module"], e["name"] or ""))
        for section in SECTIONS
        for e in doc[section]
        if reaches_in(e["module"], e["name"])
    )
    assert not reaching, (
        "benger_rubric imports private or routers.* platform symbols:\n  "
        + "\n  ".join(reaching)
        + "\nMake the symbol public in a non-router module and import it from there."
    )
