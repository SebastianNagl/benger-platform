"""Every platform symbol an overlay imports still exists.

``tests/contracts/overlay_imports.json`` lists each ``from X import Y`` /
``import X`` in ``benger_extended`` that targets a platform module (most of
them lazy imports inside functions). Platform PR CI never runs the overlay
suites, so a renamed or removed helper would otherwise pass here and only
fail at request time in production. This test resolves the ``api_shared``
section in the api environment; ``services/workers/tests/test_overlay_surface.py``
does the same for the worker image.

The additional overlay for rubric functionality (``benger_rubric``) has a
pin pair of its own, ``tests/contracts/overlay_imports_rubric.json`` here
and in the workers tree (core 2.132), written by that overlay's copy of the
generator, so neither overlay rewrites the other's section. Both documents
have the same shape and are resolved the same way.

If an entry fails, either keep the symbol (or a compatible alias) or land the
matching change in the overlay first, then regenerate the list there.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

CONTRACTS_DIR = Path(__file__).resolve().parent.parent / "contracts"
CONTRACT = CONTRACTS_DIR / "overlay_imports.json"
RUBRIC_CONTRACT = CONTRACTS_DIR / "overlay_imports_rubric.json"
REGENERATE = "make update-overlay-surface PLATFORM_DIR=<path to benger-platform> (run in the overlay)"
#: Pinned overlay package -> its contract document.
CONTRACTS = {"benger_extended": CONTRACT, "benger_rubric": RUBRIC_CONTRACT}
SECTIONS = ("api_shared", "workers")


def _document(path: Path = CONTRACT) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _entries(section: str, path: Path = CONTRACT) -> list[dict]:
    return _document(path)[section]


def _all_api_entries() -> list[tuple[str, dict]]:
    return [
        (package, entry)
        for package, path in CONTRACTS.items()
        for entry in _entries("api_shared", path)
    ]


def resolve(module: str, name: str | None) -> None:
    """Import ``module`` and look up ``name`` the way ``from module import
    name`` does, including the fallback to a submodule of a package."""
    mod = importlib.import_module(module)
    if name is None or hasattr(mod, name):
        return
    try:
        importlib.import_module(f"{module}.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"{module}.{name}":
            raise
        raise AttributeError(f"module {module!r} has no attribute {name!r}") from None


def _check(entry: dict, package: str = "benger_extended") -> None:
    module, name = entry["module"], entry["name"]
    target = module if name is None else f"{module}:{name}"
    try:
        resolve(module, name)
    except (ImportError, AttributeError) as exc:
        importers = "\n  ".join(entry["importers"])
        pytest.fail(
            f"{package} imports {target}, which no longer resolves ({type(exc).__name__}: {exc}).\n"
            f"Importers:\n  {importers}\n"
            "Keep the symbol (or an alias) or change the overlay's importers first, then regenerate "
            f"tests/contracts/{CONTRACTS[package].name}: {REGENERATE}"
        )


def test_contract_file_is_present_and_non_empty():
    assert CONTRACT.is_file(), f"{CONTRACT} is missing; regenerate it: {REGENERATE}"
    assert _entries("api_shared"), "the api_shared section is empty"


@pytest.mark.parametrize("package", sorted(CONTRACTS))
def test_each_pinned_overlay_has_a_well_formed_document(package):
    path = CONTRACTS[package]
    assert path.is_file(), f"{path} is missing; regenerate it: {REGENERATE}"
    doc = _document(path)
    assert set(SECTIONS) <= set(doc), f"{path.name} needs the sections {SECTIONS}"
    prefix = f"{package}/"
    for section in SECTIONS:
        for entry in doc[section]:
            assert set(entry) == {"module", "name", "importers"}, entry
            assert entry["importers"], entry
            wrong = [i for i in entry["importers"] if not i.startswith(prefix)]
            assert not wrong, f"{path.name} lists importers outside {package}: {wrong}"


@pytest.mark.parametrize(
    "package,entry",
    _all_api_entries(),
    ids=lambda v: v
    if isinstance(v, str)
    else (v["module"] if v["name"] is None else f"{v['module']}:{v['name']}"),
)
def test_overlay_import_resolves(package, entry):
    _check(entry, package)
