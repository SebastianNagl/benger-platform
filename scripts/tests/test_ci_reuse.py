"""Tests for scripts/ci_reuse.py: when a push to main may reuse the release PR's green run."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "ci_reuse.py"
_spec = importlib.util.spec_from_file_location("ci_reuse", SCRIPT)
ci_reuse = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_reuse)

REPO = "owner/platform"
MAIN_SHA = "a" * 40
HEAD_SHA = "b" * 40
TREE = "c" * 40
RUNS = f"/repos/{REPO}/actions/workflows/ci.yml/runs?event=pull_request&head_sha={HEAD_SHA}&per_page=30"
LINT_JOB_ID = 12


def fake_get(responses):
    """A ``get`` that answers from ``responses`` (path -> body) and fails otherwise."""

    def get(path):
        if path not in responses:
            raise OSError(f"unexpected request {path}")
        return responses[path]

    return get


def annotation(message, title=ci_reuse.RECORD_TITLE, level="notice"):
    return {"title": title, "annotation_level": level, "message": message}


def test_a_record_round_trips():
    command = ci_reuse.format_record({"tree": TREE})
    assert command == f"::notice title=CI inputs::tree={TREE}"
    assert ci_reuse.parse_record(command.split("::")[-1]) == {"tree": TREE}


def test_only_a_notice_with_the_record_title_counts():
    get = fake_get(
        {
            f"/repos/{REPO}/check-runs/7/annotations?per_page=100": [
                annotation(f"tree={'d' * 40}", title="Something else"),
                annotation(f"tree={'e' * 40}", level="warning"),
            ]
        }
    )
    assert ci_reuse.read_record(get, REPO, 7) is None


@pytest.fixture
def release():
    """A merged release PR whose last CI run passed and recorded TREE."""
    jobs = [
        {"id": 10 + index, "name": name, "conclusion": "success"}
        for index, name in enumerate(ci_reuse.REQUIRED_JOBS)
    ]
    lint = next(job for job in jobs if job["name"] == ci_reuse.TREE_RECORDING_JOB)
    jobs.append({"id": 99, "name": "Trigger downstream rebuild", "conclusion": "skipped"})
    return {
        f"/repos/{REPO}/commits/{MAIN_SHA}/pulls": [
            {
                "number": 752,
                "merged_at": "2026-12-02T15:43:00Z",
                "merge_commit_sha": MAIN_SHA,
                "base": {"ref": "main"},
                "head": {"ref": "dev", "sha": HEAD_SHA},
            }
        ],
        RUNS: {
            "workflow_runs": [
                {
                    "id": 1,
                    "head_branch": "dev",
                    "created_at": "2026-12-02T15:39:00Z",
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": "https://example.invalid/run/1",
                },
            ]
        },
        f"/repos/{REPO}/actions/runs/1/jobs?per_page=100": {"jobs": jobs},
        f"/repos/{REPO}/check-runs/{lint['id']}/annotations?per_page=100": [annotation(f"tree={TREE}")],
    }


def lint_annotations(release):
    jobs = release[f"/repos/{REPO}/actions/runs/1/jobs?per_page=100"]["jobs"]
    lint = next(job for job in jobs if job["name"] == ci_reuse.TREE_RECORDING_JOB)
    return f"/repos/{REPO}/check-runs/{lint['id']}/annotations?per_page=100"


def check(responses, tree=TREE):
    return ci_reuse.main_push(fake_get(responses), REPO, MAIN_SHA, tree)


def test_the_same_tree_reuses_the_release_run(release):
    reuse, reason = check(release)
    assert reuse, reason
    assert "PR #752" in reason


def test_another_tree_runs_the_gate(release):
    reuse, reason = check(release, tree="f" * 40)
    assert not reuse
    assert "differs" in reason


def test_a_push_that_is_no_pr_merge_runs_the_gate(release):
    release[f"/repos/{REPO}/commits/{MAIN_SHA}/pulls"] = []
    assert check(release) == (False, f"{MAIN_SHA} is not the merge commit of exactly one PR into main")


def test_a_pr_into_dev_does_not_count(release):
    release[f"/repos/{REPO}/commits/{MAIN_SHA}/pulls"][0]["base"]["ref"] = "dev"
    assert not check(release)[0]


def test_a_merge_commit_of_another_sha_does_not_count(release):
    release[f"/repos/{REPO}/commits/{MAIN_SHA}/pulls"][0]["merge_commit_sha"] = "e" * 40
    assert not check(release)[0]


def test_the_newest_run_decides(release):
    runs = release[RUNS]["workflow_runs"]
    runs.append(dict(runs[0], id=2, created_at="2026-12-02T15:50:00Z", conclusion="failure"))
    reuse, reason = check(release)
    assert not reuse
    assert "did not pass" in reason


def test_a_run_of_another_branch_with_the_same_head_does_not_count(release):
    release[RUNS]["workflow_runs"][0]["head_branch"] = "feature"
    assert not check(release)[0]


@pytest.mark.parametrize("name", ci_reuse.REQUIRED_JOBS)
@pytest.mark.parametrize("conclusion", ["skipped", "failure"])
def test_every_required_job_must_have_passed(release, name, conclusion):
    jobs = release[f"/repos/{REPO}/actions/runs/1/jobs?per_page=100"]["jobs"]
    next(job for job in jobs if job["name"] == name)["conclusion"] = conclusion
    reuse, reason = check(release)
    assert not reuse
    assert name in reason


def test_a_missing_required_job_runs_the_gate(release):
    jobs = release[f"/repos/{REPO}/actions/runs/1/jobs?per_page=100"]["jobs"]
    jobs[:] = [job for job in jobs if job["name"] != "workers-smoke tests"]
    reuse, reason = check(release)
    assert not reuse
    assert "workers-smoke tests" in reason


def test_a_run_without_a_record_runs_the_gate(release):
    release[lint_annotations(release)] = []
    reuse, reason = check(release)
    assert not reuse
    assert "no tested tree" in reason


def test_an_unfinished_run_runs_the_gate(release):
    release[RUNS]["workflow_runs"][0].update(status="in_progress", conclusion=None)
    assert not check(release)[0]


def run_main(monkeypatch, tmp_path, responses):
    output = tmp_path / "output"
    monkeypatch.setattr(ci_reuse, "api_get", lambda token: fake_get(responses))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert ci_reuse.main(["main-push", MAIN_SHA, TREE]) == 0
    return output.read_text()


def test_a_reuse_is_written_as_an_output(release, monkeypatch, capsys, tmp_path):
    assert run_main(monkeypatch, tmp_path, release) == "reuse=true\n"
    assert "Skipping the gate" in capsys.readouterr().out


def test_any_api_error_runs_the_gate(monkeypatch, capsys, tmp_path):
    assert run_main(monkeypatch, tmp_path, {}) == "reuse=false\n"
    assert "Running the gate" in capsys.readouterr().out


def test_the_record_command_prints_the_notice(capsys):
    assert ci_reuse.main(["record", f"tree={TREE}"]) == 0
    assert capsys.readouterr().out == f"::notice title=CI inputs::tree={TREE}\n"


# ---------------------------------------------------------------- nightly --

NIGHTLY = "nightly-tests.yml"
NIGHTLY_RUNS = f"/repos/{REPO}/actions/workflows/{NIGHTLY}/runs?branch=main&status=completed&per_page=30"
CURRENT_RUN_ID = 900


def nightly_run(run_id, created_at, sha=MAIN_SHA, conclusion="success", event="schedule", branch="main"):
    return {
        "id": run_id,
        "created_at": created_at,
        "head_sha": sha,
        "head_branch": branch,
        "event": event,
        "conclusion": conclusion,
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
    }


def nightly_env(event="schedule"):
    return {
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_RUN_ID": str(CURRENT_RUN_ID),
        "GITHUB_SHA": MAIN_SHA,
    }


def runs_tests(*runs, event="schedule"):
    get = fake_get({NIGHTLY_RUNS: {"workflow_runs": list(runs)}})
    return ci_reuse.nightly(get, nightly_env(event), NIGHTLY)


def test_a_night_on_the_commit_of_the_last_green_run_is_skipped(capsys):
    assert not runs_tests(nightly_run(1, "2026-12-26T17:00:00Z"))
    assert "::notice::Skipping the tests" in capsys.readouterr().out


def test_a_night_after_main_moved_runs():
    assert runs_tests(nightly_run(1, "2026-12-26T17:00:00Z", sha=HEAD_SHA))


def test_a_night_after_a_red_run_runs_again():
    assert runs_tests(nightly_run(1, "2026-12-26T17:00:00Z", conclusion="failure"))


def test_the_newest_result_decides():
    green_before = nightly_run(1, "2026-12-25T17:00:00Z")
    red_after = nightly_run(2, "2026-12-26T17:00:00Z", conclusion="failure")
    assert runs_tests(red_after, green_before)


def test_cancelled_runs_and_the_current_run_say_nothing():
    green = nightly_run(1, "2026-12-25T17:00:00Z")
    cancelled = nightly_run(2, "2026-12-26T17:00:00Z", conclusion="cancelled", sha=HEAD_SHA)
    current = nightly_run(CURRENT_RUN_ID, "2026-12-27T17:00:00Z", conclusion="failure")
    assert not runs_tests(current, cancelled, green)


def test_a_run_of_another_branch_or_event_says_nothing():
    other_branch = nightly_run(1, "2026-12-26T17:00:00Z", branch="dev")
    push = nightly_run(2, "2026-12-26T18:00:00Z", event="push")
    assert runs_tests(other_branch, push)


def test_a_green_manual_run_on_main_counts():
    assert not runs_tests(nightly_run(1, "2026-12-26T17:00:00Z", event="workflow_dispatch"))


def test_a_manual_run_always_runs():
    assert runs_tests(nightly_run(1, "2026-12-26T17:00:00Z"), event="workflow_dispatch")


def test_the_first_night_runs():
    assert runs_tests()


def test_any_api_error_runs_the_night(capsys):
    assert ci_reuse.nightly(fake_get({}), nightly_env(), NIGHTLY)
    assert "could not compare" in capsys.readouterr().out


def test_the_nightly_command_writes_its_answer(monkeypatch, tmp_path):
    output = tmp_path / "output"
    responses = {NIGHTLY_RUNS: {"workflow_runs": [nightly_run(1, "2026-12-26T17:00:00Z")]}}
    monkeypatch.setattr(ci_reuse, "api_get", lambda token: fake_get(responses))
    for name, value in nightly_env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert ci_reuse.main(["nightly", NIGHTLY]) == 0
    assert output.read_text() == "run=false\n"
