"""Every platform symbol the extended overlay imports in the worker image
still exists.

``tests/contracts/overlay_imports.json`` (the same document as the api
copy under services/api/tests/contracts/, duplicated because this container
mounts only services/workers and services/shared) lists each import in
``benger_extended`` that targets a platform module. The ``workers`` section
holds worker-only roots (``tasks``, ``ml_evaluation``, the worker
``database``); shared modules imported from ``benger_extended/workers/`` are
resolved here too, because they run in this image. sys.path is set up by
tests/conftest.py (workers root and services/shared first).

The additional overlay for rubric functionality (``benger_rubric``) has a
pin pair of its own, ``tests/contracts/overlay_imports_rubric.json`` (core
2.133); its entries are resolved here the same way, with importers under
``benger_rubric/workers/`` in place of ``benger_extended/workers/``.

If an entry fails, either keep the symbol (or a compatible alias) or land the
matching change in the overlay first, then regenerate the list there.
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path

import pytest

CONTRACT = Path(__file__).resolve().parent / "contracts" / "overlay_imports.json"
RUBRIC_CONTRACT = CONTRACT.with_name("overlay_imports_rubric.json")
REGENERATE = "make update-overlay-surface PLATFORM_DIR=<path to benger-platform> (run in the overlay)"
#: Pinned overlay package -> its contract document.
CONTRACTS = {"benger_extended": CONTRACT, "benger_rubric": RUBRIC_CONTRACT}

# Names the overlay uses as objects, not as modules: (module, name) -> an
# attribute the overlay calls on it. A package attribute that shares its name
# with a submodule can silently become that submodule, and the from-import
# fallback would still succeed.
OBJECT_ATTRIBUTES = {
    ("ai_services", "user_aware_ai_service"): "get_ai_service_for_model_row",
}

_WORKERS_ROOT = Path(__file__).resolve().parent.parent
_SHARED_DIR = Path("/shared") if os.path.isdir("/shared") else _WORKERS_ROOT.parent / "shared"


def _document(path: Path = CONTRACT) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_shared(module: str) -> bool:
    root = module.split(".", 1)[0]
    return (_SHARED_DIR / root).is_dir() or (_SHARED_DIR / f"{root}.py").is_file()


def _worker_entries(package: str = "benger_extended") -> list[dict]:
    doc = _document(CONTRACTS[package])
    prefix = f"{package}/workers/"
    shared_from_workers = [
        entry
        for entry in doc["api_shared"]
        if _is_shared(entry["module"])
        and any(importer.startswith(prefix) for importer in entry["importers"])
    ]
    return doc["workers"] + shared_from_workers


def _all_worker_entries() -> list[tuple[str, dict]]:
    return [(package, entry) for package in CONTRACTS for entry in _worker_entries(package)]


def resolve(module: str, name: str | None) -> object:
    """Import ``module`` and look up ``name`` the way ``from module import
    name`` does, including the fallback to a submodule of a package."""
    mod = importlib.import_module(module)
    if name is None:
        return mod
    if hasattr(mod, name):
        return getattr(mod, name)
    try:
        return importlib.import_module(f"{module}.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"{module}.{name}":
            raise
        raise AttributeError(f"module {module!r} has no attribute {name!r}") from None


def check_object(module: str, name: str | None, value: object) -> None:
    """Raise AttributeError when an entry the overlay uses as an object
    resolves to something without the attribute the overlay calls."""
    attribute = OBJECT_ATTRIBUTES.get((module, name))
    if attribute is not None and not hasattr(value, attribute):
        raise AttributeError(
            f"{module}:{name} resolves to {type(value).__name__} {value!r}, "
            f"which has no {attribute!r}"
        )


def test_object_attribute_entries_are_in_the_contract():
    listed = {(entry["module"], entry["name"]) for entry in _worker_entries()}
    assert set(OBJECT_ATTRIBUTES) <= listed


def test_check_object_rejects_a_submodule_in_place_of_the_object():
    submodule = importlib.import_module("ai_services.user_aware_ai_service")
    with pytest.raises(AttributeError):
        check_object("ai_services", "user_aware_ai_service", submodule)


def test_contract_file_is_present_and_non_empty():
    assert CONTRACT.is_file(), f"{CONTRACT} is missing; regenerate it: {REGENERATE}"
    assert _document()["workers"], "the workers section is empty"


def test_the_rubric_contract_file_is_present():
    assert RUBRIC_CONTRACT.is_file(), f"{RUBRIC_CONTRACT} is missing; regenerate it: {REGENERATE}"
    doc = _document(RUBRIC_CONTRACT)
    assert {"api_shared", "workers"} <= set(doc)


@pytest.mark.parametrize(
    "package,entry",
    _all_worker_entries(),
    ids=lambda v: v
    if isinstance(v, str)
    else (v["module"] if v["name"] is None else f"{v['module']}:{v['name']}"),
)
def test_overlay_import_resolves(package, entry):
    module, name = entry["module"], entry["name"]
    target = module if name is None else f"{module}:{name}"
    try:
        check_object(module, name, resolve(module, name))
    except (ImportError, AttributeError) as exc:
        importers = "\n  ".join(entry["importers"])
        pytest.fail(
            f"{package} imports {target}, which no longer resolves ({type(exc).__name__}: {exc}).\n"
            f"Importers:\n  {importers}\n"
            "Keep the symbol (or an alias) or change the overlay's importers first, then regenerate "
            f"tests/contracts/{CONTRACTS[package].name}: {REGENERATE}"
        )
