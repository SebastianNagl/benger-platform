"""Tests for scripts/check_healthchecks.py, the health check contract and the
stale-container warning of make status / make dev."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "check_healthchecks.py"
_spec = importlib.util.spec_from_file_location("check_healthchecks", SCRIPT)
hc = importlib.util.module_from_spec(_spec)
sys.modules["check_healthchecks"] = hc
_spec.loader.exec_module(hc)

REV = str(hc.HEALTHCHECK_REV)


# --- banned probe commands --------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "celery -A tasks inspect ping -d bulk@$HOSTNAME",
        "/bin/sh -c celery -A tasks inspect ping",
        "python -c 'from tasks import app'",
        "/usr/local/bin/python3.13 -m healthcheck",
        "uv run check",
        "alembic current",
        "redis-cli --raw incr ping",
        "redis-cli incrby ping 1",
        "redis-cli setex k 1 v",
        "redis-cli hset k f v",
        "redis-cli -h redis expire k 1",
        "redis-cli flushall",
        "redis-cli ping; redis-cli del k",
        "redis-cli",
        "ps aux | grep -q 'celery.*beat'",
    ],
)
def test_expensive_or_broken_probe_commands_are_banned(command):
    assert hc.banned_reasons(command)


@pytest.mark.parametrize(
    "command",
    [
        "sh /app/scripts/worker_healthcheck.sh",
        "sh /app/scripts/beat_healthcheck.sh",
        "curl -f http://localhost:3000/api/health",
        "pg_isready -U postgres -d benger",
        "redis-cli ping | grep -qx PONG",
        "redis-cli -h redis -p 6379 -a secret --raw PING",
        "/usr/local/bin/redis-cli ping",
        "traefik healthcheck --ping",
        "test -s /tmp/celerybeat-schedule",
        "sh -c /health/ping_liveness_local.sh 5",
    ],
)
def test_cheap_probe_commands_pass(command):
    assert hc.banned_reasons(command) == []


def test_targets_are_read_from_commands_and_probes():
    assert hc.target_of_command(["curl", "-f", "http://localhost:8000/health"]) == (
        "http",
        "/health",
    )
    assert hc.target_of_command("curl -fsS http://127.0.0.1:3000") == ("http", "/")
    assert (
        hc.target_of_command(["sh", "/app/scripts/beat_healthcheck.sh"])
        == hc.BEAT_SCRIPT
    )
    assert hc.target_of_probe({"httpGet": {"path": "/healthz", "port": "http"}}) == (
        "http",
        "/healthz",
    )
    assert (
        hc.target_of_probe(
            {"exec": {"command": ["sh", "/app/scripts/worker_healthcheck.sh"]}}
        )
        == hc.WORKER_SCRIPT
    )


# --- Helm ---------------------------------------------------------------------


def _deployment(component, **probes):
    return {
        "kind": "Deployment",
        "metadata": {
            "name": f"benger-{component}",
            "labels": {"app.kubernetes.io/component": component},
        },
        "spec": {"template": {"spec": {"containers": [{"name": component, **probes}]}}},
    }


def _http(path):
    return {"httpGet": {"path": path, "port": "http"}}


def _exec(*command):
    return {"exec": {"command": list(command)}}


def _good_helm():
    worker = _exec("sh", "/app/scripts/worker_healthcheck.sh")
    beat = _exec("sh", "/app/scripts/beat_healthcheck.sh")
    return [
        _deployment(
            "api",
            startupProbe=_http("/healthz"),
            livenessProbe=_http("/healthz"),
            readinessProbe=_http("/health"),
        ),
        _deployment(
            "frontend",
            startupProbe=_http("/api/health"),
            livenessProbe=_http("/api/health"),
            readinessProbe=_http("/api/health"),
        ),
        _deployment(
            "workers", startupProbe=worker, livenessProbe=worker, readinessProbe=worker
        ),
        _deployment("beat", startupProbe=beat, livenessProbe=beat),
    ]


def test_helm_contract_accepts_the_canonical_probes():
    assert hc.check_helm_docs(_good_helm()) == []


def test_helm_contract_flags_drift_missing_probes_and_banned_commands():
    docs = _good_helm()
    docs[1]["spec"]["template"]["spec"]["containers"][0]["livenessProbe"] = _http("/")
    docs[0]["spec"]["template"]["spec"]["containers"][0]["livenessProbe"] = _http(
        "/health"
    )
    del docs[3]["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]
    docs[2]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"] = _exec(
        "/bin/sh", "-c", "celery -A tasks inspect ping -d bulk@$HOSTNAME"
    )
    docs.append(
        {
            "kind": "StatefulSet",
            "metadata": {"name": "other", "labels": {}},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {"name": "x", "livenessProbe": _exec("python", "-c", "1")}
                        ]
                    }
                }
            },
        }
    )
    errors = "\n".join(hc.check_helm_docs(docs))
    assert (
        "benger-frontend" in errors and "livenessProbe targets ('http', '/')" in errors
    )
    # The API's liveness must not depend on the database (/health).
    assert "benger-api, container api: livenessProbe targets ('http', '/health')" in errors
    assert "benger-beat, container beat: no livenessProbe" in errors
    assert "benger-workers" in errors and "starts an interpreter" in errors
    # A workload outside the contract is still checked for banned commands.
    assert "StatefulSet other" in errors


def test_helm_contract_needs_no_probes_on_init_containers():
    docs = _good_helm()
    frontend = docs[1]["spec"]["template"]["spec"]
    frontend["initContainers"] = [{"name": "retain-static"}]
    assert hc.check_helm_docs(docs) == []


def test_helm_contract_still_bans_expensive_commands_in_init_containers():
    docs = _good_helm()
    docs[1]["spec"]["template"]["spec"]["initContainers"] = [
        {"name": "warmup", "livenessProbe": _exec("python", "-c", "1")}
    ]
    errors = "\n".join(hc.check_helm_docs(docs))
    assert "container warmup: livenessProbe" in errors


def test_helm_contract_requires_every_component():
    errors = hc.check_helm_docs(_good_helm()[:3])
    assert errors == ["helm: no Deployment with app.kubernetes.io/component=beat"]


# --- compose ------------------------------------------------------------------


def _write(tmp_path, monkeypatch, text, name="docker-compose.yml"):
    monkeypatch.setattr(hc, "ROOT", tmp_path)
    (tmp_path / "services/workers/scripts").mkdir(parents=True, exist_ok=True)
    for script in ("worker_healthcheck.sh", "beat_healthcheck.sh"):
        (tmp_path / "services/workers/scripts" / script).write_text("")
    path = tmp_path / name
    path.write_text(text)
    return path


def test_compose_components_follow_the_contract(tmp_path, monkeypatch):
    path = _write(
        tmp_path,
        monkeypatch,
        """
services:
  scheduler:
    build: {context: ../services/workers}
    command: ["sh", "-c", "exec celery -A tasks beat"]
    healthcheck: {test: ["CMD", "sh", "/app/scripts/worker_healthcheck.sh"]}
  worker:
    build: {context: ../services/workers}
    command: [celery, -A, tasks, worker]
  runner:
    build: {context: ../services/workers}
    command: ["pytest tests/"]
  frontend:
    build: {context: ../services/frontend}
    healthcheck: {test: ["CMD", "curl", "-f", "http://localhost:3000/api/health"]}
  frontend-landing:
    build: {context: ../services/frontend}
    healthcheck: {test: ["CMD", "curl", "-f", "http://localhost:3000/"]}
  api:
    build: {context: ../services/api}
    healthcheck: {test: ["CMD", "curl", "-f", "http://localhost:8000/metrics"]}
  api-liveness:
    build: {context: ../services/api}
    healthcheck: {test: ["CMD", "curl", "-f", "http://localhost:8000/healthz"]}
  api-ready:
    build: {context: ../services/api}
    healthcheck: {test: ["CMD", "curl", "-f", "http://localhost:8000/health"]}
""",
    )
    errors = "\n".join(hc.check_compose([path]))
    assert (
        "service scheduler: healthcheck targets ('exec', '/app/scripts/worker_healthcheck.sh')"
        in errors
    )
    assert "service worker runs the workers but has no healthcheck" in errors
    assert "service api: healthcheck targets ('http', '/metrics')" in errors
    # One target per surface: compose uses the readiness target only, not
    # the liveness target of the same component.
    assert "service frontend-landing: healthcheck targets ('http', '/')" in errors
    assert "service api-liveness: healthcheck targets ('http', '/healthz')" in errors
    assert "runner" not in errors
    assert "service frontend:" not in errors
    assert "api-ready" not in errors


def test_compose_flags_a_probe_script_missing_from_the_workers_image(
    tmp_path, monkeypatch
):
    path = _write(
        tmp_path,
        monkeypatch,
        """
services:
  worker:
    build: {context: ../services/workers}
    command: [celery, -A, tasks, worker]
    healthcheck: {test: ["CMD", "sh", "/app/scripts/gone.sh"]}
""",
    )
    errors = "\n".join(hc.check_compose([path]))
    assert "probe script /app/scripts/gone.sh is not in services/workers" in errors


def test_stack_revision_needs_a_new_rev_and_labels_when_a_healthcheck_changes(
    monkeypatch,
):
    services = {
        "redis": {
            "image": "redis",
            "healthcheck": {"test": ["CMD", "redis-cli", "ping"]},
            "labels": [f"{hc.REV_LABEL}={REV}"],
        },
        "db": {
            "image": "postgres",
            "healthcheck": {"test": ["CMD", "pg_isready"]},
            "labels": {hc.REV_LABEL: "0"},
        },
        # No healthcheck yet, still labelled: an old container of a service
        # that gains one later has none to compare.
        "minio": {"image": "minio"},
        # An overlay entry that only adds to another file's service.
        "worker": {"volumes": ["../services/workers:/app:rw"]},
    }
    checks = {
        "f.yml": {
            name: s["healthcheck"] for name, s in services.items() if "healthcheck" in s
        }
    }
    monkeypatch.setattr(
        hc, "COMPOSE_HEALTHCHECK_FINGERPRINT", hc.compose_fingerprint(checks)
    )
    assert hc.check_stack_revision(checks, {"f.yml": services}) == [
        f"f.yml: service db has {hc.REV_LABEL}=0, expected {REV}",
        f"f.yml: service minio has {hc.REV_LABEL}=None, expected {REV}",
    ]

    checks["f.yml"]["redis"] = {"test": ["CMD-SHELL", "redis-cli ping | grep -qx PONG"]}
    errors = hc.check_stack_revision(checks, {"f.yml": services})
    assert any(
        "the compose healthchecks changed: raise HEALTHCHECK_REV" in e for e in errors
    )


def test_dockerfile_healthchecks_are_parsed_across_continuation_lines():
    text = 'FROM x AS app\nHEALTHCHECK --interval=30s \\\n    CMD ["sh", "/app/scripts/worker_healthcheck.sh"]\nFROM app AS test\nHEALTHCHECK NONE\n'
    assert hc.dockerfile_healthchecks(text) == [
        'HEALTHCHECK --interval=30s      CMD ["sh", "/app/scripts/worker_healthcheck.sh"]',
        "HEALTHCHECK NONE",
    ]


def test_the_repository_follows_the_contract_without_helm():
    """Compose files, revision labels and Dockerfiles of this checkout. The
    Helm part runs in CI's `python scripts/check_healthchecks.py` step, where
    helm is installed."""
    assert hc.contract(helm=False) == []


# --- stale running containers -------------------------------------------------


def _container(
    name,
    test,
    rev=None,
    files="/w/infra/docker-compose.yml,/w/infra/docker-compose.dev.yml",
):
    labels = {
        "com.docker.compose.project": "benger-old",
        "com.docker.compose.service": name,
        "com.docker.compose.project.config_files": files,
    }
    if rev is not None:
        labels[hc.REV_LABEL] = rev
    config = {"Labels": labels}
    if test is not None:
        config["Healthcheck"] = {"Test": test}
    return {"Name": f"/benger-old-{name}-1", "Config": config}


def test_stale_scan_flags_old_and_expensive_healthchecks_only():
    # A container without a healthcheck counts too when it predates the
    # current revision: its service may have gained one since (the scheduler).
    found = hc.stale_containers(
        [
            _container(
                "worker",
                ["CMD-SHELL", "celery -A tasks inspect ping -d bulk@$HOSTNAME"],
            ),
            _container("redis", ["CMD", "redis-cli", "ping"], rev="0"),
            _container("db", ["CMD-SHELL", "pg_isready"], rev=REV),
            _container(
                "newer", ["CMD-SHELL", "pg_isready"], rev=str(hc.HEALTHCHECK_REV + 1)
            ),
            _container("scheduler", None),
            _container("minio", None, rev=REV),
            _container("disabled", ["NONE"], rev=REV),
            _container(
                "other-project",
                ["CMD", "python", "-c", "1"],
                files="/x/docker-compose.yml",
            ),
        ]
    )
    [(key, services)] = found.items()
    assert key[0] == "benger-old"
    assert dict(services) == {
        "worker": f"runs `celery -A tasks inspect ping -d bulk@$HOSTNAME`; healthcheck revision none, current {REV}",
        "redis": f"healthcheck revision 0, current {REV}",
        "scheduler": f"healthcheck revision none, current {REV}",
    }
    report = hc.stale_report(found)
    assert "benger-old:" in report
    assert (
        "docker compose -p benger-old -f /w/infra/docker-compose.yml -f /w/infra/docker-compose.dev.yml "
        "up -d --force-recreate redis scheduler worker"
    ) in report


def test_stale_scan_skips_one_off_run_containers():
    # A `docker compose run` test runner from an older checkout has no
    # healthcheck and no revision label, but `up --force-recreate` on it would
    # start the runner as a service, so the scan must not suggest that.
    runner = _container("test-api-runner", None)
    runner["Config"]["Labels"]["com.docker.compose.oneoff"] = "True"
    service = _container("test-db", None)
    service["Config"]["Labels"]["com.docker.compose.oneoff"] = "False"
    found = hc.stale_containers([runner, service])
    [(_, services)] = found.items()
    assert [name for name, _ in services] == ["test-db"]


def test_stale_scan_is_silent_without_findings_or_docker(monkeypatch, capsys):
    assert hc.stale_report({}) == ""
    monkeypatch.setattr(hc, "running_containers", list)
    assert hc.main(["stale"]) == 0
    assert capsys.readouterr().out == ""
