"""Routes an extension package may keep outside its own namespace (core 2.132).

Every package other than ``benger_extended`` mounts its routers under
``/api/ext/<EXTENSION_ID>`` (``services/api/extensions.py``). A package that
takes over routes from another package keeps their original paths, because
the frontend, API keys and scripts call them there. Such a package declares
the ``(METHOD, path template)`` pairs it took over in ``LEGACY_ROUTES``, and
the platform lists the pairs it accepts per package in
``legacy_overlay_routes.json`` next to this module. A router outside the
namespace is mounted only when every one of its routes is in both lists, so
a route added to such a router later is refused unless it moves under
``/api/ext/<EXTENSION_ID>``.

The JSON file is part of the shipped code on purpose: the startup check
reads it in production, and the api image leaves ``tests/`` out.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, Tuple

MANIFEST = Path(__file__).resolve().parent / "legacy_overlay_routes.json"

#: HTTP methods a manifest entry may name.
METHODS: FrozenSet[str] = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})

Signature = Tuple[str, str]


def _pairs(entries: Iterable, source: str) -> FrozenSet[Signature]:
    out = set()
    for entry in entries or ():
        try:
            method, path = entry
        except (TypeError, ValueError):
            raise ValueError(f"{source}: {entry!r} is not a (METHOD, path) pair") from None
        out.add((str(method).upper(), str(path)))
    return frozenset(out)


@lru_cache(maxsize=1)
def manifest() -> Dict[str, FrozenSet[Signature]]:
    """``{package name: {(METHOD, path template)}}`` from the shipped file."""
    doc = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {
        str(package): _pairs(entries, f"{MANIFEST.name} [{package}]")
        for package, entries in dict(doc.get("packages") or {}).items()
    }


def allowed_routes(package: str) -> FrozenSet[Signature]:
    """The legacy routes the platform accepts for ``package`` (empty when it
    lists none)."""
    return manifest().get(package, frozenset())


def declared_routes(module) -> FrozenSet[Signature]:
    """A package's ``LEGACY_ROUTES`` as ``{(METHOD, path template)}``."""
    return _pairs(getattr(module, "LEGACY_ROUTES", None) or (), "LEGACY_ROUTES")
