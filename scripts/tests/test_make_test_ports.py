"""Host ports of the test stack: fixed for benger-test, a block per custom project.

PostgreSQL and Redis of a custom test project (COMPOSE_PROJECT_NAME set) get
a free port from Docker. The API, Traefik (the frontend), the Traefik
dashboard and MinIO cannot: the API signs presigned URLs for the MinIO host
port and builds links from the frontend port, so they must be known before
the containers start and be the same on every make call for the stack. The
Makefile derives four consecutive ports from the project name
(TEST_PORT_BASE), so two worktrees or agent lanes can run the full stack,
E2E included, side by side; benger-test keeps 8002, 8090, 8091 and 9100.

The make targets run against a fake `docker` first on PATH that records the
port variables each call sees, and fake `curl`, `npx` and `sleep` that record
the URLs the health checks and Playwright are pointed at; the compose file itself is rendered with the
real `docker compose config`, which needs no daemon.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO / "infra/docker-compose.test.yml"
PORT_VARS = ("TEST_API_PORT", "TEST_TRAEFIK_PORT", "TEST_TRAEFIK_DASHBOARD_PORT", "TEST_MINIO_PORT")
DEFAULTS = {
    "TEST_API_PORT": "8002",
    "TEST_TRAEFIK_PORT": "8090",
    "TEST_TRAEFIK_DASHBOARD_PORT": "8091",
    "TEST_MINIO_PORT": "9100",
}

FAKE_DOCKER = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"argv": sys.argv[1:],
        "ports": {{k: os.environ.get(k) for k in {list(PORT_VARS)!r}}}}}) + "\\n")
if sys.argv[1:2] == ["ps"]:
    print("\\n".join(f"svc{{i}}" for i in range(7)))
"""

# curl and npx record their arguments and PLAYWRIGHT_BASE_URL and succeed;
# sleep returns at once. Nothing reaches the network.
FAKE_TOOL = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["TOOL_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"tool": os.path.basename(sys.argv[0]), "argv": sys.argv[1:],
        "base_url": os.environ.get("PLAYWRIGHT_BASE_URL")}}) + "\\n")
"""


def _make(tmp_path: Path, *args: str, project: str | None = None, **env_extra: str):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    for name in ("curl", "npx"):
        tool = bin_dir / name
        tool.write_text(FAKE_TOOL, encoding="utf-8")
        tool.chmod(0o755)
    sleep = bin_dir / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    log.unlink(missing_ok=True)
    tool_log = tmp_path / "tools.jsonl"
    tool_log.unlink(missing_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"MAKEFLAGS", "MAKELEVEL", "MFLAGS", "COMPOSE_PROJECT_NAME", *PORT_VARS}
    }
    env["PATH"] = f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"
    env["FAKE_LOG"] = str(log)
    env["TOOL_LOG"] = str(tool_log)
    env["LTVM2_HEAVY_RUN"] = "1"  # never re-run inside a host's heavy-job wrapper
    if project is not None:
        env["COMPOSE_PROJECT_NAME"] = project
    env.update(env_extra)
    result = subprocess.run(
        ["make", "-C", str(REPO), "--no-print-directory", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if log.exists()
        else []
    )
    compose = [c for c in calls if c["argv"][:1] == ["compose"] and c["argv"][1:2] != ["version"]]
    tools = (
        [json.loads(line) for line in tool_log.read_text(encoding="utf-8").splitlines()]
        if tool_log.exists()
        else []
    )
    return compose, tools


def _ports(tmp_path: Path, **kwargs) -> dict[str, str]:
    compose, _ = _make(tmp_path, "test-status", **kwargs)
    assert compose, "no docker compose call recorded"
    seen = {json.dumps(c["ports"], sort_keys=True) for c in compose}
    assert len(seen) == 1, f"compose calls of one make run saw different ports: {seen}"
    return compose[0]["ports"]


def test_benger_test_keeps_the_documented_ports(tmp_path):
    assert _ports(tmp_path) == DEFAULTS


def test_custom_project_gets_a_block_of_four_from_its_name(tmp_path):
    ports = _ports(tmp_path, project="nm-run1")
    values = [int(ports[v]) for v in PORT_VARS]
    base = values[0]
    assert values == [base, base + 1, base + 2, base + 3]
    assert 20000 <= base and base + 3 <= 29999
    assert base % 4 == 0
    assert not set(map(str, values)) & set(DEFAULTS.values())


def test_custom_project_ports_are_stable_and_differ_between_projects(tmp_path):
    first = _ports(tmp_path, project="nm-run1")
    assert _ports(tmp_path, project="nm-run1") == first
    assert _ports(tmp_path, project="nm-run2") != first


def test_an_explicit_port_wins(tmp_path):
    ports = _ports(tmp_path, project="nm-run1", TEST_MINIO_PORT="24999")
    assert ports["TEST_MINIO_PORT"] == "24999"
    assert ports["TEST_API_PORT"] != DEFAULTS["TEST_API_PORT"]


@pytest.mark.parametrize("project", [None, "lane-a"], ids=["benger-test", "custom"])
def test_test_start_probes_the_stacks_own_ports(tmp_path, project):
    compose, tools = _make(tmp_path, "test-start", project=project)
    ports = compose[0]["ports"]
    if project is None:
        assert ports == DEFAULTS
    urls = [a for t in tools if t["tool"] == "curl" for a in t["argv"] if a.startswith("http")]
    assert f"http://localhost:{ports['TEST_API_PORT']}/health" in urls
    assert f"http://benger-test.localhost:{ports['TEST_TRAEFIK_PORT']}/api/auth/login" in urls
    assert len(urls) == 2, urls


@pytest.mark.parametrize("project", [None, "lane-a"], ids=["benger-test", "custom"])
def test_test_e2e_runs_playwright_against_the_stacks_frontend(tmp_path, project):
    traefik = _ports(tmp_path, project=project)["TEST_TRAEFIK_PORT"]
    if project is None:
        assert traefik == DEFAULTS["TEST_TRAEFIK_PORT"]
    _, tools = _make(tmp_path, "test-e2e", project=project)
    runs = [t for t in tools if t["tool"] == "npx" and t["argv"][:2] == ["playwright", "test"]]
    assert len(runs) == 1, tools
    assert runs[0]["base_url"] == f"http://benger-test.localhost:{traefik}"


@pytest.fixture(scope="module")
def compose_config():
    if shutil.which("docker") is None:
        pytest.fail("docker is required to render infra/docker-compose.test.yml")

    def render(env_extra: dict[str, str]) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in PORT_VARS}
        env.update(env_extra)
        out = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        return json.loads(out)

    return render


def _published(config: dict, service: str) -> set[tuple[str, int]]:
    return {
        (str(p["published"]), int(p["target"]))
        for p in config["services"][service].get("ports", [])
    }


@pytest.mark.parametrize(
    "env_extra,expected",
    [
        ({}, DEFAULTS),
        (
            {
                "TEST_API_PORT": "24000",
                "TEST_TRAEFIK_PORT": "24001",
                "TEST_TRAEFIK_DASHBOARD_PORT": "24002",
                "TEST_MINIO_PORT": "24003",
            },
            None,
        ),
    ],
    ids=["defaults", "custom"],
)
def test_compose_publishes_the_ports_and_the_api_urls_follow(compose_config, env_extra, expected):
    expected = expected or env_extra
    config = compose_config(env_extra)
    assert _published(config, "test-api") == {(expected["TEST_API_PORT"], 8000)}
    assert _published(config, "test-traefik") == {
        (expected["TEST_TRAEFIK_PORT"], 80),
        (expected["TEST_TRAEFIK_DASHBOARD_PORT"], 8080),
    }
    assert _published(config, "test-minio") == {(expected["TEST_MINIO_PORT"], 9000)}
    storage = f"http://benger-test.localhost:{expected['TEST_MINIO_PORT']}"
    api_env = config["services"]["test-api"]["environment"]
    assert api_env["STORAGE_BASE_URL"] == storage
    assert (
        api_env["FRONTEND_URL"] == f"http://benger-test.localhost:{expected['TEST_TRAEFIK_PORT']}"
    )
    signers = [
        name
        for name, service in config["services"].items()
        if "STORAGE_BASE_URL" in (service.get("environment") or {})
    ]
    assert len(signers) >= 2, signers
    for name in signers:
        assert config["services"][name]["environment"]["STORAGE_BASE_URL"] == storage, name
