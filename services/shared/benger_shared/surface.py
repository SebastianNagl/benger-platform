"""The recorded surface of benger_shared and the version it belongs to.

``surface.json`` next to this file holds the explicit exports of
``benger_shared`` (name -> "module:attribute images"), the schema modules,
the sorted names the schema rule exports from them (``schema``) and the
``CORE_API_VERSION`` the record was written at. The api and workers suites
compare it with the package (services/api/tests/unit/test_benger_shared.py,
services/workers/tests/test_benger_shared.py), so no name can be added or
removed without a new record. ``--write`` accepts additions at the current
version, but refuses a removed or renamed name, or an export narrowed from
``both`` images to ``api``, until ``CORE_API_VERSION`` is newer than the
recorded one:

    python3 services/shared/benger_shared/surface.py --check
    python3 services/shared/benger_shared/surface.py --write

The schema names come from importing the schema modules, so run it in the
api's Python environment (the api test runner or the api image, or on the
host with the api's dependencies installed); run as a script, it puts
services/api on the path itself when the repository layout has it. A plain
import of this module leaves the path alone.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECORD = HERE / "surface.json"

API_DIR = HERE.parent.parent / "api"

if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import benger_shared  # noqa: E402
from core_version import CORE_API_VERSION  # noqa: E402


def current() -> dict:
    """The surface of the package as it is now."""
    return {
        "exports": {
            name: f"{module}:{attribute} {images}"
            for name, (module, attribute, images) in sorted(
                benger_shared.exports().items()
            )
        },
        "schema_modules": list(benger_shared.SCHEMA_MODULES),
        "schema": benger_shared.schema_names(),
    }


def recorded() -> dict:
    return json.loads(RECORD.read_text(encoding="utf-8"))


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def problems(record: dict | None = None, version: str = CORE_API_VERSION) -> list[str]:
    """What keeps the record from matching the package and the version."""
    record = recorded() if record is None else record
    found = []
    now = current()
    if {k: record.get(k) for k in now} != now:
        found.append(
            "the benger_shared surface differs from surface.json: run "
            "python3 services/shared/benger_shared/surface.py --write (a removed or "
            "renamed name also needs a CORE_API_VERSION bump and a changelog entry)"
        )
    if record.get("core_api_version") != version:
        found.append(
            f"surface.json records CORE_API_VERSION {record.get('core_api_version')!r}, "
            f"the platform is at {version!r}: run python3 services/shared/benger_shared/surface.py --write"
        )
    return found


def breaking(record: dict, now: dict) -> list[str]:
    """The recorded names the package no longer offers as recorded."""
    found = []
    for name, entry in record.get("exports", {}).items():
        if name not in now["exports"]:
            found.append(f"export {name} removed")
        elif entry.split()[-1] == "both" and now["exports"][name].split()[-1] != "both":
            found.append(f"export {name} no longer resolves in both images")
    found += [
        f"schema name {name} removed"
        for name in record.get("schema", [])
        if name not in now["schema"]
    ]
    return found


def write(record: dict | None = None, version: str = CORE_API_VERSION) -> dict:
    """The new record; refuses a breaking change under the recorded version."""
    record = recorded() if record is None and RECORD.exists() else (record or {})
    now = current()
    broken = breaking(record, now)
    old_version = record.get("core_api_version")
    if (
        broken
        and old_version is not None
        and _version_key(version) <= _version_key(old_version)
    ):
        raise SystemExit(
            f"breaking change to the benger_shared surface ({'; '.join(broken)}), but "
            f"CORE_API_VERSION is still {version} (recorded: {old_version}); bump it in "
            "services/shared/core_version.py and log it in docs/core-api-changelog.md first"
        )
    return {"core_api_version": version, **now}


def main(argv: list[str] | None = None) -> int:
    if API_DIR.is_dir() and str(API_DIR) not in sys.path:
        sys.path.insert(0, str(API_DIR))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--check", action="store_true", help="exit 1 when surface.json is out of date"
    )
    group.add_argument("--write", action="store_true", help="rewrite surface.json")
    args = parser.parse_args(argv)
    if args.check:
        found = problems()
        for problem in found:
            print(problem, file=sys.stderr)
        return 1 if found else 0
    RECORD.write_text(
        json.dumps(write(), indent=2, sort_keys=False) + "\n", encoding="utf-8"
    )
    print(f"wrote {RECORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
