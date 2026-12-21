"""The shipped legacy route manifest (``shared/legacy_overlay_routes.json``).

The startup check in ``extensions.include_extension_routers`` reads this
file in production, so it lives in shipped code; only this drift test lives
under ``tests/``. It keeps the file well-formed and reviewable: every entry
is a ``[METHOD, path template]`` pair outside the ``/api/ext/`` namespace,
listed once, in order, and no listed route is one the platform serves
itself (the platform's route would win and the package's would be dead).
"""

from __future__ import annotations

import json

import pytest

import legacy_overlay_routes

DOC = json.loads(legacy_overlay_routes.MANIFEST.read_text(encoding="utf-8"))
ENTRIES = [
    (package, tuple(entry))
    for package, entries in DOC["packages"].items()
    for entry in entries
]


def test_the_manifest_ships_next_to_its_loader_outside_tests():
    path = legacy_overlay_routes.MANIFEST
    assert path.is_file()
    assert "tests" not in path.parts


def test_the_document_has_a_description_and_packages():
    assert set(DOC) == {"description", "packages"}
    assert DOC["description"].strip()
    assert DOC["packages"], "an empty manifest needs no file"


def test_benger_extended_needs_no_entry():
    # It may mount anywhere (extensions._check_route_prefix); listing it here
    # would suggest otherwise.
    assert "benger_extended" not in DOC["packages"]


@pytest.mark.parametrize("package,entry", ENTRIES, ids=lambda v: str(v))
def test_entries_are_method_and_path_pairs_outside_the_namespace(package, entry):
    assert package.isidentifier(), package
    assert len(entry) == 2, entry
    method, path = entry
    assert method in legacy_overlay_routes.METHODS, entry
    assert path.startswith("/api/") and not path.startswith("/api/ext/"), entry
    assert path == path.strip() and not path.endswith("/"), entry


@pytest.mark.parametrize("package", sorted(DOC["packages"]))
def test_each_package_lists_its_routes_once_sorted_by_path_and_method(package):
    entries = [tuple(e) for e in DOC["packages"][package]]
    assert len(entries) == len(set(entries)), "duplicate entries"
    assert entries == sorted(entries, key=lambda e: (e[1], e[0])), "keep the list sorted by path, then method"


def test_the_loader_reads_the_same_pairs():
    legacy_overlay_routes.manifest.cache_clear()
    for package, entries in DOC["packages"].items():
        assert legacy_overlay_routes.allowed_routes(package) == {tuple(e) for e in entries}
    assert legacy_overlay_routes.allowed_routes("benger_unknown") == frozenset()


def test_declared_routes_normalise_the_method():
    class Package:
        LEGACY_ROUTES = [("get", "/api/x"), ["POST", "/api/x"]]

    assert legacy_overlay_routes.declared_routes(Package) == {("GET", "/api/x"), ("POST", "/api/x")}
    assert legacy_overlay_routes.declared_routes(object()) == frozenset()


def test_a_malformed_declaration_is_refused():
    class Package:
        LEGACY_ROUTES = ["GET /api/x"]

    with pytest.raises(ValueError, match="not a \\(METHOD, path\\) pair"):
        legacy_overlay_routes.declared_routes(Package)


def test_no_listed_route_is_served_by_the_platform():
    import extensions
    from main import app

    platform = extensions._route_signatures(app.routes)
    listed = {entry for _package, entry in ENTRIES}
    assert not sorted(listed & platform)
