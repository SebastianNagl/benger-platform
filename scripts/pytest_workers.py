#!/usr/bin/env python3
"""Print the default pytest-xdist worker count for ``make test-api``.

``pytest -n auto`` starts one worker per CPU, and every API test worker
builds its own database and peaks at about 1 GB of memory, so on a host with
many cores and little memory the suite can exhaust it. The default is
therefore the CPU count, capped at one worker per GB of available memory and
never below 1. ``make test-api PYTEST_WORKERS=<n|auto>`` overrides it.

Available memory is MemAvailable from /proc/meminfo on Linux; elsewhere
(Docker Desktop on macOS) it is the memory of the Docker VM. When neither
can be read the script prints ``auto``, so the run behaves as before.
Needs only the Python standard library.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

#: Peak memory of one API test worker, in bytes.
WORKER_MEMORY = 1024**3


def cpu_count() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def meminfo_available(text: str) -> int | None:
    """MemAvailable in bytes from the text of /proc/meminfo."""
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name == "MemAvailable":
            return int(value.split()[0]) * 1024
    return None


def available_memory() -> int | None:
    try:
        return meminfo_available(Path("/proc/meminfo").read_text(encoding="utf-8"))
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["docker", "info", "--format", "{{.MemTotal}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        return int(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def default_workers(cpus: int, memory: int | None) -> str:
    if memory is None:
        return "auto"
    return str(max(1, min(cpus, memory // WORKER_MEMORY)))


def main() -> None:
    print(default_workers(cpu_count(), available_memory()))


if __name__ == "__main__":
    main()
