""".github/workflows/overlay-check.yml: the platform PR check for the overlays.

The workflow hands a platform PR's head commit to the private release
repository, whose handler runs the overlays' smoke tests and reports the
commit status "Overlay Smoke", and sets that status itself for every PR the
handler does not test, so every PR into dev and main carries it. The rules
checked here keep it safe in a public repository and the status complete:

- it runs on every PR into dev and main; only a PR that changes the backend
  or the extension contract (paths that exist) is sent, every other one is
  reported success here;
- it never sends a fork's PR, which gets no status until a maintainer
  opens it from a branch of this repository;
- it has no pull_request_target trigger: GitHub blocks that event in public
  repositories without an Actions policy allowing it, and every such run
  ended in startup_failure, a red check on every PR;
- without secrets it dispatches nothing: a Dependabot PR is reported
  success with the reason, any other PR an error;
- the status is pending before the request goes out, and an error when it
  fails;
- the event type is platform-pr-check, never core-updated (which starts a
  release build), and the payload names the PR's head commit and base;
- the token comes from the dispatch App, scoped to the release repository,
  and the workflow's own token can only read, besides commit statuses;
- no `${{ }}` expression is pasted into a shell script, where a crafted
  value could run as code.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml  # installed in CI's Python Lint job (pip install ruff pyyaml)

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/overlay-check.yml"
CONFIGURED = "steps.gate.outputs.configured == 'true'"

# A stub gh: answers the PR's changed_files count and file list from
# $STUB_COUNT and $STUB_FILES, and records a status POST in $STUB_POSTED.
STUB_GH = """#!/usr/bin/env bash
set -euo pipefail
case "$*" in
  *"--method POST"*) printf '%s\\n' "$@" > "$STUB_POSTED" ;;
  *"/files?"*) printf '%b' "${STUB_FILES:-}" ;;
  *"--jq .changed_files"*) echo "${STUB_COUNT:-0}" ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 1 ;;
esac
"""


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


def _run(step: dict, tmp_path: Path, env: dict[str, str]) -> tuple[dict, str, list[str]]:
    """Runs a step's script as a GitHub runner would (bash -e), with the stub
    gh first on PATH; returns its outputs, its summary and the status call
    it posted (empty when none)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(STUB_GH)
    gh.chmod(0o755)
    output, summary, posted = tmp_path / "output", tmp_path / "summary", tmp_path / "posted"
    output.write_text("")
    summary.write_text("")
    posted.unlink(missing_ok=True)
    full = dict(env)
    full.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        GITHUB_OUTPUT=str(output),
        GITHUB_STEP_SUMMARY=str(summary),
        STUB_POSTED=str(posted),
    )
    subprocess.run(["bash", "-e", "-c", step["run"]], env=full, check=True, capture_output=True)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines() if line)
    call = posted.read_text().splitlines() if posted.exists() else []
    return outputs, summary.read_text(), call


def _field(call: list[str], name: str) -> str:
    return next(arg.split("=", 1)[1] for arg in call if arg.startswith(f"{name}="))


def test_runs_on_every_pr_into_dev_and_main(workflow):
    trigger = workflow["on"]
    assert set(trigger) == {"pull_request"}
    event = trigger["pull_request"]
    assert set(event["branches"]) == {"dev", "main"}
    # No path filter: a PR it does not send still needs its status.
    assert "paths" not in event
    assert "github.event.pull_request.number" in workflow["concurrency"]["group"]


def test_no_pull_request_target_anywhere(workflow):
    # GitHub refuses to start a pull_request_target run in a public
    # repository without an Actions policy allowing it (startup_failure, no
    # job, a red check on every PR), and the event would run with a token
    # that can write for a fork's PR.
    assert "pull_request_target" not in workflow["on"]
    assert "pull_request_target" not in WORKFLOW.read_text(encoding="utf-8").split("\njobs:", 1)[1]
    assert set(workflow["jobs"]) == {"request"}


def test_no_workflow_triggers_on_pull_request_target():
    # The same block ended every Dependabot Batch run in startup_failure
    # until it moved to pull_request; no workflow here may bring it back.
    for path in sorted((REPO / ".github/workflows").glob("*.y*ml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        trigger = data.get(True, data.get("on"))
        events = [trigger] if isinstance(trigger, str) else list(trigger or [])
        assert "pull_request_target" not in events, path.name


def _scope_pattern(steps) -> re.Pattern:
    script = _step(steps, "Which files the PR changes")["run"]
    return re.compile(re.search(r"SCOPE='([^']+)'", script).group(1))


def test_scope_is_the_backend_and_the_contract(steps):
    scope = _scope_pattern(steps)
    for path in (
        "services/api/main.py",
        "services/shared/models.py",
        "services/workers/tasks.py",
        "infra/docker-compose.test.yml",
        ".github/workflows/overlay-check.yml",
    ):
        assert scope.search(path), path
    for path in ("services/frontend/src/app.tsx", "docs/index.md", "README.md", "infra/helm/values.yaml"):
        assert not scope.search(path), path
    for root in ("services/api", "services/shared", "services/workers", "infra/docker-compose.test.yml"):
        assert (REPO / root).exists(), f"scoped path {root} does not exist"


@pytest.mark.parametrize(
    ("count", "files", "in_scope"),
    [
        ("2", "services/frontend/a.tsx\\ndocs/b.md\\n", "false"),
        ("2", "docs/b.md\\nservices/shared/models.py\\n", "true"),
        ("1", "services/api/moved.py\\n", "true"),
        ("3000", "", "true"),
        ("null", "", "true"),
    ],
    ids=["frontend-and-docs", "shared", "renamed-out-of-api", "too-many-files", "unreadable-count"],
)
def test_scope_step(steps, tmp_path, count, files, in_scope):
    step = _step(steps, "Which files the PR changes")
    assert step["id"] == "scope"
    env = {"REPOSITORY": "owner/platform", "PR": "17", "STUB_COUNT": count, "STUB_FILES": files}
    outputs, _, call = _run(step, tmp_path, env)
    assert outputs == {"in_scope": in_scope}
    assert call == []


def test_a_pr_out_of_scope_is_reported_success(steps, tmp_path):
    step = _step(steps, "Report a PR out of scope")
    assert step["if"] == "steps.scope.outputs.in_scope == 'false'"
    env = {"REPOSITORY": "owner/platform", "HEAD_SHA": "a" * 40, "RUN_URL": "https://example/run"}
    _, _, call = _run(step, tmp_path, env)
    assert f"repos/owner/platform/statuses/{'a' * 40}" in call
    assert _field(call, "state") == "success"
    assert _field(call, "context") == "Overlay Smoke"
    assert len(_field(call, "description")) <= 140


def test_request_job_never_runs_for_a_fork(workflow):
    job = workflow["jobs"]["request"]
    assert " ".join(job["if"].split()) == "github.event.pull_request.head.repo.full_name == github.repository"
    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "statuses": "write"}
    assert job["timeout-minutes"] <= 10


@pytest.mark.parametrize(
    "secrets",
    [{}, {"EXTENDED_REPO": "owner/release"}, {"APP_ID": "123"}],
    ids=["none", "no-app-id", "no-repo"],
)
def test_nothing_is_dispatched_without_secrets(steps, tmp_path, secrets):
    gate = _step(steps, "Check the dispatch secrets")
    assert gate["id"] == "gate"
    assert gate["if"] == "steps.scope.outputs.in_scope == 'true'"
    env = {name: secrets.get(name, "") for name in gate["env"]}
    outputs, summary, _ = _run(gate, tmp_path, env)
    assert outputs == {"configured": "false"}
    assert "No overlay smoke tests requested" in summary
    for name in ("Report the request", "Generate token", "Dispatch the overlay smoke tests", "Summary"):
        assert _step(steps, name)["if"] == CONFIGURED, name


def test_dispatch_goes_ahead_with_the_secrets(steps, tmp_path):
    gate = _step(steps, "Check the dispatch secrets")
    outputs, summary, _ = _run(gate, tmp_path, {"EXTENDED_REPO": "owner/release", "APP_ID": "123"})
    assert outputs == {"configured": "true"}
    assert summary == ""


@pytest.mark.parametrize(
    ("author", "state"), [("dependabot[bot]", "success"), ("someone", "error")], ids=["dependabot", "other"]
)
def test_a_pr_without_secrets_is_reported(steps, tmp_path, author, state):
    step = _step(steps, "Report a PR without the secrets")
    assert step["if"] == "steps.gate.outputs.configured == 'false'"
    env = {"REPOSITORY": "owner/platform", "HEAD_SHA": "c" * 40, "RUN_URL": "u", "PR_AUTHOR": author}
    _, _, call = _run(step, tmp_path, env)
    assert _field(call, "state") == state
    assert _field(call, "context") == "Overlay Smoke"
    assert len(_field(call, "description")) <= 140


def test_pending_before_the_request_and_error_when_it_fails(steps, tmp_path):
    names = [s["name"] for s in steps]
    assert names.index("Report the request") < names.index("Dispatch the overlay smoke tests")
    env = {"REPOSITORY": "owner/platform", "HEAD_SHA": "d" * 40, "RUN_URL": "u"}
    _, _, call = _run(_step(steps, "Report the request"), tmp_path, env)
    assert _field(call, "state") == "pending"
    failed = _step(steps, "Report a failed request")
    assert failed["if"] == f"failure() && {CONFIGURED}"
    _, _, call = _run(failed, tmp_path, env)
    assert _field(call, "state") == "error"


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


def test_run_steps_treat_their_inputs_as_data(workflow, tmp_path):
    # Every value reaches a script through its env mapping. A hostile value
    # must not run, and a script that still holds an unexpanded expression
    # fails in bash.
    marker = tmp_path / "ran"
    hostile = f'"; touch {marker}; echo "$(touch {marker})`touch {marker}`'
    scripts = [(job, s) for job in workflow["jobs"].values() for s in job["steps"] if "run" in s]
    assert scripts
    for job, step in scripts:
        env = {name: hostile for name in {**job.get("env", {}), **step.get("env", {})}}
        _run(step, tmp_path, env)
        assert not marker.exists(), f"step {step['name']!r} ran part of an input as code"
