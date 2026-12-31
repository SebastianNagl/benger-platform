"""benger_shared, the stable extension API, in the api image.

- Every explicit export resolves here, to the very object its current home
  module holds.
- The schema rule exports the mapped classes and enums models,
  project_models and report_models define, and nothing they merely import;
  their other functions and constants are internal unless explicitly
  exported.
- The surface matches services/shared/benger_shared/surface.json, recorded at
  the current CORE_API_VERSION. An addition only rewrites the record; a
  removed name cannot be recorded without a new version.
- Importing the package costs nothing, and one schema name is enough to
  configure every mapper.
- Every router-internal import the extended overlay is still allowed
  (tests/contracts/overlay_import_allowlist.json) has a facade name, so the
  overlay can drop the router import.

services/workers/tests/test_benger_shared.py checks the worker image's half.
"""

from __future__ import annotations

import enum
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import benger_shared
from benger_shared import surface
from core_version import CORE_API_VERSION

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"


def _fresh(code: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


@pytest.mark.parametrize("name", sorted(benger_shared.exports()))
def test_every_export_resolves_to_its_source(name):
    module, attribute, images = benger_shared.exports()[name]
    assert images in (benger_shared.BOTH, benger_shared.API)
    expected = getattr(importlib.import_module(module), attribute)
    assert getattr(benger_shared, name) is expected


def test_schema_rule_exports_own_names_only():
    import models
    import project_models
    import report_models

    assert benger_shared.Project is project_models.Project
    assert benger_shared.Task is project_models.Task
    assert benger_shared.User is models.User
    assert benger_shared.ProjectReport is report_models.ProjectReport
    assert benger_shared.OrganizationRole is models.OrganizationRole
    assert issubclass(benger_shared.OrganizationRole, enum.Enum)
    assert benger_shared.project_not_deleted is project_models.project_not_deleted
    # Names the schema modules import rather than define, and their own
    # helpers that no explicit export names.
    for internal in (
        "Column",
        "relationship",
        "JSONB",
        "DATABASE_URL",
        "split_review_people",
    ):
        assert hasattr(models, internal) or hasattr(project_models, internal)
        with pytest.raises(AttributeError):
            getattr(benger_shared, internal)
    with pytest.raises(AttributeError):
        benger_shared._private_thing  # noqa: B018
    names = benger_shared.schema_names()
    assert {"Project", "Task", "User", "Organization", "ProjectReport"} <= set(names)
    assert not set(names) & set(
        benger_shared.exports()
    ), "a schema name shadows an explicit export"


def test_surface_record_matches_the_package_and_version():
    assert surface.problems() == []
    assert surface.recorded()["core_api_version"] == CORE_API_VERSION


def _newer(version: str) -> str:
    major, minor = version.split(".")
    return f"{major}.{int(minor) + 1}"


@pytest.mark.parametrize(
    "remove",
    [
        lambda r: {
            **r,
            "exports": {**r["exports"], "gone_helper": "models:gone_helper both"},
        },
        lambda r: {**r, "schema": sorted([*r["schema"], "GoneTable"])},
        # recorded for both images, resolving in the api image only now
        lambda r: {
            **r,
            "exports": {
                **r["exports"],
                "get_async_db": r["exports"]["get_async_db"].replace(" api", " both"),
            },
        },
    ],
    ids=["export", "schema-name", "images-narrowed"],
)
def test_an_unrecorded_removal_needs_a_new_version(remove):
    # The record names something the package no longer offers (as recorded):
    # what an overlay sees after a platform PR removes or renames it.
    record = surface.recorded()
    stale = remove(record)
    version = record["core_api_version"]

    assert surface.problems(stale, version=version)
    with pytest.raises(SystemExit, match="bump it"):
        surface.write(stale, version=version)
    assert surface.write(stale, version=_newer(version))["core_api_version"] == _newer(
        version
    )


def test_an_addition_rewrites_the_record_at_the_same_version():
    record = surface.recorded()
    version = record["core_api_version"]
    older = {
        **record,
        "exports": {k: v for k, v in record["exports"].items() if k != "get_db"},
        "schema": [n for n in record["schema"] if n != "Project"],
    }

    assert surface.problems(older, version=version)
    rewritten = surface.write(older, version=version)
    assert rewritten["core_api_version"] == version
    assert "get_db" in rewritten["exports"] and "Project" in rewritten["schema"]
    # Nothing changed: the record may follow a version bump on its own.
    assert (
        surface.write(record, version=_newer(version))["exports"] == record["exports"]
    )


def test_record_on_disk_is_what_write_produces():
    on_disk = json.loads(surface.RECORD.read_text(encoding="utf-8"))
    assert on_disk == surface.write(on_disk)


def test_importing_the_package_imports_nothing_else():
    result = _fresh(
        "import sys, benger_shared\n"
        "from benger_shared import surface\n"
        "heavy = [m for m in ('models', 'project_models', 'database', 'auth_module', "
        "'services.project_access', 'celery_client') if m in sys.modules]\n"
        "print(heavy)\n"
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]"


def test_one_schema_name_configures_every_mapper():
    result = _fresh(
        "from benger_shared import Project\n"
        "from sqlalchemy.orm import configure_mappers\n"
        "configure_mappers()\n"
        "print('configured')\n"
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "configured" in result.stdout


def test_unknown_name_raises_import_error():
    with pytest.raises(ImportError):
        exec("from benger_shared import definitely_not_exported", {})


def test_every_allowlisted_router_import_has_a_facade_name():
    allowlist = json.loads(
        (CONTRACTS / "overlay_import_allowlist.json").read_text(encoding="utf-8")
    )
    targets = {
        (module, attribute) for module, attribute, _ in benger_shared.exports().values()
    }
    missing = [
        f"{e['module']}:{e['name']}"
        for e in allowlist["entries"]
        if e["module"].startswith("routers") and (e["module"], e["name"]) not in targets
    ]
    assert not missing, f"no benger_shared name for {missing}"
