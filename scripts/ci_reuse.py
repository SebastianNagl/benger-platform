#!/usr/bin/env python3
"""Skip the gate on a push to main whose tree a green release PR run tested.

A run stores its inputs as a notice annotation on one of its jobs (``record``);
the push to main reads that annotation back through the API and skips the
tests when the inputs are the same and that run passed. Same scheme as the
release repositories' scripts/ci_reuse.py (benger-extended, benger-compliance).

``main-push <sha> <tree>`` (ci.yml, push to main)
    The merged PR's last CI run tested a merge commit whose git tree is the
    tree of the new main commit, so the gate would run a second time on the
    same files. GitHub's merge commit and the tested merge commit are
    different commits, so the trees are compared, never the SHAs. The
    platform's gate depends on nothing outside this repository, so the tree
    is the only input.

Every doubt (no record, an API error, another ref, a red or missing run)
means "test again". Writes its answers to ``$GITHUB_OUTPUT``; env
``GITHUB_TOKEN``, ``GITHUB_REPOSITORY``. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections.abc import Callable

API = "https://api.github.com"
RECORD_TITLE = "CI inputs"
WORKFLOW = "ci.yml"

#: The jobs of a PR into main (the names in ci.yml, a matrix job's name
#: included); the push to main may only skip the gate when all passed in the
#: run whose tree it reuses. A renamed job only stops the reuse.
REQUIRED_JOBS = (
    "Frontend Lint",
    "Frontend Tests (smoke)",
    "Python Lint",
    "api-smoke tests",
    "workers-smoke tests",
)
#: The ci.yml job that records the tested tree on a PR into main.
TREE_RECORDING_JOB = "Python Lint"

Get = Callable[[str], object]


# ---------------------------------------------------------------- records --


def format_record(inputs: dict[str, str]) -> str:
    """The workflow command that stores ``inputs`` on the current job."""
    pairs = " ".join(f"{key}={value}" for key, value in inputs.items())
    return f"::notice title={RECORD_TITLE}::{pairs}"


def parse_record(message: str) -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in message.split() if "=" in pair)


def read_record(get: Get, repo: str, job_id: int) -> dict[str, str] | None:
    """The inputs a job recorded, or None. A job's id is its check run's id."""
    annotations = get(f"/repos/{repo}/check-runs/{job_id}/annotations?per_page=100")
    records = [
        parse_record(annotation.get("message") or "")
        for annotation in annotations
        if annotation.get("title") == RECORD_TITLE and annotation.get("annotation_level") == "notice"
    ]
    return records[-1] if records else None


def job_by_name(jobs: list[dict], name: str) -> dict | None:
    matches = [job for job in jobs if job.get("name") == name]
    return matches[0] if len(matches) == 1 else None


# -------------------------------------------------------------- main push --


def main_push(get: Get, repo: str, sha: str, tree: str) -> tuple[bool, str]:
    """(reuse, reason): may the push of ``sha`` (tree ``tree``) skip the gate?"""
    pulls = get(f"/repos/{repo}/commits/{sha}/pulls")
    merged = [
        pull
        for pull in pulls
        if pull.get("merged_at") and pull["base"]["ref"] == "main" and pull.get("merge_commit_sha") == sha
    ]
    if len(merged) != 1:
        return False, f"{sha} is not the merge commit of exactly one PR into main"
    pull = merged[0]
    head_sha, head_ref = pull["head"]["sha"], pull["head"]["ref"]

    # A merged PR's runs no longer list it in pull_requests, so match its head.
    runs = get(
        f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs?event=pull_request"
        f"&head_sha={head_sha}&per_page=30"
    )["workflow_runs"]
    runs = [run for run in runs if run.get("head_branch") == head_ref]
    if not runs:
        return False, f"no CI run of PR #{pull['number']} at {head_sha}"
    run = max(runs, key=lambda candidate: candidate["created_at"])
    where = f"PR #{pull['number']}, run {run['html_url']}"
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return False, f"the last CI run did not pass ({run.get('status')}, {run.get('conclusion')}): {where}"

    jobs = get(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    for name in REQUIRED_JOBS:
        job = job_by_name(jobs, name)
        if job is None or job.get("conclusion") != "success":
            return False, f"required job {name!r} did not pass: {where}"

    recording = job_by_name(jobs, TREE_RECORDING_JOB)
    record = read_record(get, repo, recording["id"]) if recording else None
    if record is None or "tree" not in record:
        return False, f"the run recorded no tested tree: {where}"
    if record["tree"] != tree:
        return False, f"tree {tree} differs from the tested tree {record['tree']}: {where}"
    return True, f"tree {tree} passed the required checks in {where}"


# ------------------------------------------------------------------ glue --


def api_get(token: str | None) -> Get:
    def get(path: str) -> object:
        request = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json"})
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    return get


def write_outputs(outputs: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    lines = "".join(f"{key}={value}\n" for key, value in outputs.items())
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)


def main(argv: list[str]) -> int:
    command, args = (argv[0], argv[1:]) if argv else ("", [])
    get = api_get(os.environ.get("GITHUB_TOKEN"))
    if command == "record":
        print(format_record(parse_record(" ".join(args))))
        return 0
    if command == "main-push" and len(args) == 2:
        try:
            reuse, reason = main_push(get, os.environ["GITHUB_REPOSITORY"], *args)
        except Exception as error:  # noqa: BLE001 - any failure: run the gate
            reuse, reason = False, f"could not check the release PR's run: {error}"
        print(("::notice::Skipping the gate: " if reuse else "Running the gate: ") + reason)
        write_outputs({"reuse": str(reuse).lower()})
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
