"""The recorded surface of benger_shared and the version it belongs to.

``surface.json`` next to this file holds the explicit exports of
``benger_shared`` (name -> "module:attribute images"), the schema modules
whose own names it exports, and the ``CORE_API_VERSION`` that surface was
recorded at. The api and workers suites compare it with the package
(services/api/tests/unit/test_benger_shared.py,
services/workers/tests/test_benger_shared.py), so the surface cannot change
without a new record, and the record cannot be written for a changed surface
without a new ``CORE_API_VERSION``:

    python3 services/shared/benger_shared/surface.py --check
    python3 services/shared/benger_shared/surface.py --write

Stdlib only: it reads the export table, not the modules behind it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECORD = HERE / "surface.json"

if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import benger_shared  # noqa: E402
from core_version import CORE_API_VERSION  # noqa: E402


def current() -> dict:
    """The surface of the package as it is now."""
    return {
        "exports": {
            name: f"{module}:{attribute} {images}"
            for name, (module, attribute, images) in sorted(benger_shared.exports().items())
        },
        "schema_modules": list(benger_shared.SCHEMA_MODULES),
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
            "the benger_shared surface differs from surface.json: bump CORE_API_VERSION, "
            "log the change in docs/core-api-changelog.md and run "
            "python3 services/shared/benger_shared/surface.py --write"
        )
    if record.get("core_api_version") != version:
        found.append(
            f"surface.json records CORE_API_VERSION {record.get('core_api_version')!r}, "
            f"the platform is at {version!r}: run python3 services/shared/benger_shared/surface.py --write"
        )
    return found


def write(record: dict | None = None, version: str = CORE_API_VERSION) -> dict:
    """The new record; refuses a changed surface under the recorded version."""
    record = recorded() if record is None and RECORD.exists() else (record or {})
    now = current()
    changed = {k: record.get(k) for k in now} != now
    old_version = record.get("core_api_version")
    if changed and old_version is not None and _version_key(version) <= _version_key(old_version):
        raise SystemExit(
            f"the benger_shared surface changed, but CORE_API_VERSION is still {version} "
            f"(recorded: {old_version}); bump it in services/shared/core_version.py first"
        )
    return {"core_api_version": version, **now}


def main(argv: list[str] | None = None) -> int:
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
    RECORD.write_text(json.dumps(write(), indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(f"wrote {RECORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
