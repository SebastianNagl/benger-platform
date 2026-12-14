"""Behavioural tests for the Makefile's heavy-job wrapping (ltvm2-heavy-run).

On a host that has the heavy-job wrapper `ltvm2-heavy-run` on PATH, a make
call whose goals include a heavy test target must re-run itself exactly once
inside the wrapper. The wrapper's contract (fleet, 2026-12-14): it takes
`[--project <compose project>] -- <command...>`, exports LTVM2_HEAVY_RUN=1 to
the command, and a call made while LTVM2_HEAVY_RUN=1 is set just runs the
command. So the inner make, and make calls inside an already wrapped job, must
run the targets directly, as must hosts without the wrapper (CI, other
machines). `--project` makes the wrapper tear the stack down on exit, so it is
only passed for goals that remove their stack anyway, and never for the
owner's own test projects.

The real make targets run here against a fake `docker` and a fake wrapper
placed first on PATH; both record their calls and touch no real daemon.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

FAKE_DOCKER = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"tool": "docker", "argv": sys.argv[1:],
        "heavy": os.environ.get("LTVM2_HEAVY_RUN")}}) + "\\n")
"""

# Mirrors the real wrapper's contract: nested calls just run the command,
# otherwise it marks the child with LTVM2_HEAVY_RUN=1.
FAKE_WRAPPER = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"tool": "wrapper", "argv": args,
        "heavy": os.environ.get("LTVM2_HEAVY_RUN")}}) + "\\n")
cmd = args[args.index("--") + 1:]
os.environ["LTVM2_HEAVY_RUN"] = "1"
os.execvp(cmd[0], cmd)
"""


def _run_make(
    tmp_path: Path,
    *args: str,
    wrapper: bool = True,
    compose_project_name: str | None = "nm-run1",
    heavy_env: str | None = None,
) -> tuple[subprocess.CompletedProcess, list[dict]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stubs = {
        "docker": FAKE_DOCKER,
        "npm": "#!/bin/sh\nexit 0\n",
        "npx": "#!/bin/sh\nexit 0\n",
        "sleep": "#!/bin/sh\nexit 0\n",
    }
    if wrapper:
        stubs["ltvm2-heavy-run"] = FAKE_WRAPPER
    for name, body in stubs.items():
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    log.unlink(missing_ok=True)

    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "MAKEFLAGS",
            "MAKELEVEL",
            "MFLAGS",
            "COMPOSE_PROJECT_NAME",
            "LTVM2_HEAVY_RUN",
        }
    }
    # Only the stub directory and the system tools: a real ltvm2-heavy-run
    # elsewhere on PATH must not be found when the test has none.
    env["PATH"] = f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"
    env["FAKE_LOG"] = str(log)
    if compose_project_name is not None:
        env["COMPOSE_PROJECT_NAME"] = compose_project_name
    if heavy_env is not None:
        env["LTVM2_HEAVY_RUN"] = heavy_env

    result = subprocess.run(
        ["make", "-C", str(REPO), "--no-print-directory", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    calls = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if log.exists()
        else []
    )
    return result, calls


def _wrapper_calls(calls: list[dict]) -> list[list[str]]:
    return [c["argv"] for c in calls if c["tool"] == "wrapper"]


def _compose_calls(calls: list[dict]) -> list[dict]:
    return [
        c
        for c in calls
        if c["tool"] == "docker"
        and c["argv"][:1] == ["compose"]
        and c["argv"][1:2] != ["version"]
    ]


@pytest.mark.parametrize(
    "goals",
    [
        ["test-start-lite"],
        ["test-api", "FILE=tests/unit/test_x.py"],
        ["test-workers"],
        ["test-workers-gate"],
        ["test-e2e"],
        ["test-start-lite", "test-api"],
    ],
)
def test_heavy_goal_runs_once_inside_the_wrapper_without_project(tmp_path, goals):
    result, calls = _run_make(tmp_path, *goals)

    assert result.returncode == 0, result.stdout + result.stderr
    wrapped = _wrapper_calls(calls)
    assert len(wrapped) == 1, wrapped
    # These goals leave the stack running for the next make call, so the
    # wrapper must not tear it down on exit.
    assert "--project" not in wrapped[0]
    targets = [a for a in goals if "=" not in a]
    assert wrapped[0][wrapped[0].index("--") + 1 :][-len(targets) :] == targets
    # Every compose call ran inside the wrapped job (the outer make only
    # probes `docker compose version` while reading the Makefile).
    assert all(c["heavy"] == "1" for c in _compose_calls(calls)), calls


def test_smoke_goal_wraps_its_prerequisites_once(tmp_path):
    # The smoke checks fail here (the fake runner writes no results); what
    # matters is that the three smoke suites share one wrapped job.
    _, calls = _run_make(tmp_path, "test-smoke")

    wrapped = _wrapper_calls(calls)
    assert len(wrapped) == 1 and wrapped[0][-1] == "test-smoke", wrapped
    assert _compose_calls(calls), calls
    assert all(c["heavy"] == "1" for c in _compose_calls(calls)), calls


def test_targeted_run_keeps_its_command_line_variables(tmp_path):
    result, calls = _run_make(tmp_path, "test-api", "FILE=tests/unit/test_x.py")

    assert result.returncode == 0, result.stdout + result.stderr
    runs = [c["argv"] for c in _compose_calls(calls) if "run" in c["argv"]]
    assert runs and "tests/unit/test_x.py" in runs[0][-1], runs
    assert runs[0][runs[0].index("-p") + 1] == "nm-run1-test"


@pytest.mark.parametrize("goal", ["test", "test-quiet"])
def test_self_cleaning_goal_hands_its_test_project_to_the_wrapper(tmp_path, goal):
    result, calls = _run_make(tmp_path, goal)

    wrapped = _wrapper_calls(calls)
    assert len(wrapped) == 1, result.stdout + result.stderr
    assert wrapped[0][:3] == ["--project", "nm-run1-test", "--"], wrapped


@pytest.mark.parametrize("project", [None, "benger-risky"])
def test_owner_test_project_is_never_handed_to_the_wrapper(tmp_path, project):
    result, calls = _run_make(tmp_path, "test-quiet", compose_project_name=project)

    wrapped = _wrapper_calls(calls)
    assert len(wrapped) == 1, result.stdout + result.stderr
    assert "--project" not in wrapped[0], wrapped


@pytest.mark.parametrize(
    ("wrapper", "heavy_env"),
    [
        (False, None),  # CI and other machines: no wrapper on PATH
        (True, "1"),  # nested: already inside a wrapped job
    ],
)
def test_runs_directly_without_wrapper_or_when_nested(tmp_path, wrapper, heavy_env):
    result, calls = _run_make(
        tmp_path, "test-start-lite", wrapper=wrapper, heavy_env=heavy_env
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _wrapper_calls(calls) == []
    ups = [c for c in _compose_calls(calls) if "up" in c["argv"]]
    assert ups and ups[0]["argv"][ups[0]["argv"].index("-p") + 1] == "nm-run1-test"


@pytest.mark.parametrize("goal", ["help", "test-status", "lint"])
def test_light_goals_are_not_wrapped(tmp_path, goal):
    _, calls = _run_make(tmp_path, "-n", goal)

    assert _wrapper_calls(calls) == []


def test_default_project_names_are_unchanged(tmp_path):
    result, calls = _run_make(
        tmp_path, "test-start-lite", wrapper=False, compose_project_name=None
    )

    assert result.returncode == 0, result.stdout + result.stderr
    ups = [c for c in _compose_calls(calls) if "up" in c["argv"]]
    assert ups and ups[0]["argv"][ups[0]["argv"].index("-p") + 1] == "benger-test"
