""".github/workflows/overlay-check.yml: the platform PR check for the overlays.

The workflow hands a platform PR's head commit to the private release
repository, whose handler runs the overlays' smoke tests and reports the
commit status "Overlay Smoke". The rules checked here keep it safe in a
public repository:

- it runs on PRs into dev and main that touch the backend, and the paths it
  watches exist;
- it never runs for a fork's PR, and dispatches nothing without secrets;
- the event type is platform-pr-check, never core-updated (which starts a
  release build), and the payload names the PR's head commit and base;
- the token comes from the dispatch App, scoped to the release repository,
  and the workflow's own token can only read;
- no `${{ }}` expression is pasted into a shell script, where a crafted
  value could run as code.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml  # installed in CI's Python Lint job (pip install ruff pyyaml)

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/overlay-check.yml"


@pytest.fixture(scope="module")
def workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML reads the key `on` as the boolean True.
    data["on"] = data.pop(True, data.get("on"))
    return data


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["request"]["steps"]


def _step(steps: list[dict], name: str) -> dict:
    return next(s for s in steps if s["name"] == name)


def test_runs_on_backend_prs_into_dev_and_main(workflow):
    trigger = workflow["on"]
    assert set(trigger) == {"pull_request"}
    pr = trigger["pull_request"]
    assert set(pr["branches"]) == {"dev", "main"}
    for path in ("services/api/**", "services/shared/**", "services/workers/**"):
        assert path in pr["paths"]
    for pattern in pr["paths"]:
        root = pattern.split("*", 1)[0].rstrip("/")
        assert (REPO / root).exists(), f"watched path {pattern} does not exist"


def test_reads_only_and_skips_forks(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["request"]
    assert "permissions" not in job
    assert job["if"] == "github.event.pull_request.head.repo.full_name == github.repository"
    assert job["timeout-minutes"] <= 10


def _run_gate(gate: dict, tmp_path: Path, secrets: dict[str, str]) -> tuple[dict, str]:
    """Runs the gate step's script as a GitHub runner would (bash -e) and
    returns its step outputs and its summary."""
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    output.write_text("")
    summary.write_text("")
    env = {name: secrets.get(name, "") for name in gate["env"]}
    env.update(PATH=os.environ["PATH"], GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary))
    subprocess.run(["bash", "-e", "-c", gate["run"]], env=env, check=True, capture_output=True)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines() if line)
    return outputs, summary.read_text()


@pytest.mark.parametrize(
    "secrets",
    [{}, {"EXTENDED_REPO": "owner/release"}, {"APP_ID": "123"}],
    ids=["none", "no-app-id", "no-repo"],
)
def test_nothing_is_dispatched_without_secrets(steps, tmp_path, secrets):
    gate = _step(steps, "Check the dispatch secrets")
    assert gate["id"] == "gate"
    outputs, summary = _run_gate(gate, tmp_path, secrets)
    assert outputs == {"configured": "false"}
    assert "No overlay smoke tests requested" in summary
    for step in steps[1:]:
        assert step.get("if") == "steps.gate.outputs.configured == 'true'", step["name"]


def test_dispatch_goes_ahead_with_the_secrets(steps, tmp_path):
    gate = _step(steps, "Check the dispatch secrets")
    outputs, summary = _run_gate(gate, tmp_path, {"EXTENDED_REPO": "owner/release", "APP_ID": "123"})
    assert outputs == {"configured": "true"}
    assert summary == ""


def test_dispatch_requests_the_smoke_check_never_a_release(steps):
    token = _step(steps, "Generate token")
    assert token["uses"].startswith("actions/create-github-app-token@")
    assert token["with"]["repositories"] == "${{ secrets.EXTENDED_REPO_NAME }}"
    dispatch = _step(steps, "Dispatch the overlay smoke tests")
    assert dispatch["uses"].startswith("peter-evans/repository-dispatch@")
    assert dispatch["with"]["event-type"] == "platform-pr-check"
    assert dispatch["with"]["repository"] == "${{ secrets.EXTENDED_REPO }}"
    assert dispatch["with"]["token"] == "${{ steps.app-token.outputs.token }}"


def test_payload_names_the_pr_head_and_base(steps):
    raw = _step(steps, "Dispatch the overlay smoke tests")["with"]["client-payload"]
    values = {
        "${{ github.repository }}": "owner/platform",
        "${{ github.event.pull_request.head.sha }}": "a" * 40,
        "${{ github.event.pull_request.number }}": "17",
        "${{ github.base_ref }}": "dev",
    }
    rendered = raw
    for expression, value in values.items():
        rendered = rendered.replace(expression, value)
    assert "${{" not in rendered, f"unexpected expression in the payload: {raw}"
    payload = json.loads(rendered)
    assert payload == {
        "platform_repository": "owner/platform",
        "platform_sha": "a" * 40,
        "pr_number": 17,
        "base_ref": "dev",
        "status_context": "Overlay Smoke",
    }


def test_run_steps_treat_their_inputs_as_data(steps, tmp_path):
    # Every value reaches a script through its env mapping. A hostile value
    # must not run, and a script that still holds an unexpanded expression
    # fails in bash.
    marker = tmp_path / "ran"
    hostile = f'"; touch {marker}; echo "$(touch {marker})`touch {marker}`'
    scripts = [s for s in steps if "run" in s]
    assert scripts
    for step in scripts:
        output = tmp_path / "output"
        summary = tmp_path / "summary"
        env = {name: hostile for name in step.get("env", {})}
        env.update(
            PATH=os.environ["PATH"], GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary)
        )
        result = subprocess.run(
            ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, f"{step['name']}: {result.stderr}"
        assert not marker.exists(), f"step {step['name']!r} ran part of an input as code"
