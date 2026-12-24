"""Tests for scripts/pytest_workers.py, the default worker count of make test-api."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "pytest_workers.py"
_spec = importlib.util.spec_from_file_location("pytest_workers", SCRIPT)
pytest_workers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pytest_workers)

GB = 1024**3


@pytest.mark.parametrize(
    ("cpus", "memory", "expected"),
    [
        (8, 64 * GB, "8"),  # plenty of memory: one worker per CPU, as -n auto
        (4, 15 * GB, "4"),  # a CI runner: unchanged from -n auto
        (8, 5 * GB + GB // 2, "5"),  # small box: one worker per available GB
        (8, GB // 2, "1"),  # never below one worker
        (8, None, "auto"),  # memory unknown: keep the old behaviour
    ],
)
def test_default_workers(cpus: int, memory: int | None, expected: str) -> None:
    assert pytest_workers.default_workers(cpus, memory) == expected


def test_meminfo_available_reads_memavailable() -> None:
    text = "MemTotal:       16000000 kB\nMemFree:         1000000 kB\nMemAvailable:    6291456 kB\n"
    assert pytest_workers.meminfo_available(text) == 6 * GB


def test_meminfo_available_missing_field() -> None:
    assert pytest_workers.meminfo_available("MemTotal: 16000000 kB\n") is None


def test_script_prints_a_worker_count() -> None:
    out = subprocess.run(["python3", str(SCRIPT)], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "auto" or int(out) >= 1


def _make_dry_run(*args: str) -> str:
    # LTVM2_HEAVY_RUN=1 keeps the Makefile from re-running itself in a heavy-job wrapper.
    return subprocess.run(
        ["make", "-n", "--no-print-directory", "-C", str(REPO), "LTVM2_HEAVY_RUN=1", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_make_passes_explicit_workers_to_file_runs() -> None:
    out = _make_dry_run("test-api", "FILE=tests/unit", "PYTEST_WORKERS=2")
    assert "pytest -n 2 tests/unit" in out


def test_make_passes_workers_to_the_default_runner_command() -> None:
    out = _make_dry_run("test-api", "PYTEST_WORKERS=auto")
    assert "PYTEST_WORKERS=auto " in out
    assert "run --rm test-api-runner" in out


def test_compose_default_command_reads_pytest_workers() -> None:
    compose = (REPO / "infra" / "docker-compose.test.yml").read_text(encoding="utf-8")
    assert "pytest tests/ -n ${PYTEST_WORKERS:-auto}" in compose
