#!/usr/bin/env python3
"""One contract for every health check and probe in the repository.

The same services are probed from several places: the compose files (dev,
test), the Dockerfiles' HEALTHCHECK, and the Helm chart's startup, liveness and
readiness probes. They used to be copied by hand, and they drifted: the compose
workers stopped running `celery inspect ping` (about 5 CPU-seconds per probe,
because it imports all of tasks.py in a fresh process) weeks before the chart
did, and the frontend's chart probes rendered the landing page while compose
asked /api/health. Long-lived local containers kept running whatever
healthcheck they were created with.

`python scripts/check_healthchecks.py` (CI, Python Lint job) fails when

- a probe or healthcheck anywhere starts an interpreter or the app's CLI
  (python, celery, uv, pip, alembic), runs redis-cli with anything but
  `ping`, or greps `ps` output (which matches its own command line and always
  passes);
- an app component (api, frontend, workers, beat) is probed on another target
  than CONTRACT names for that surface and role, or a Helm Deployment lacks a
  probe REQUIRED_PROBES names;
- a probe script the chart or compose runs is missing from the workers image;
- a compose healthcheck changed without a new HEALTHCHECK_REV, or a service
  with a healthcheck lacks the matching revision label.

`python scripts/check_healthchecks.py stale` (make status, make dev) lists
running containers of any local BenGER stack whose healthcheck is expensive
or older than HEALTHCHECK_REV; Docker never updates the healthcheck of an
existing container, only `docker compose up` recreating it does.

Needs PyYAML and helm for the contract; `stale` needs only docker.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent

# Revision of the compose healthchecks, stamped on every service that has one
# as the label below. Bump it (here and on every label) whenever a compose
# healthcheck changes, then update COMPOSE_HEALTHCHECK_FINGERPRINT to what
# `python scripts/check_healthchecks.py fingerprint` prints.
HEALTHCHECK_REV = 1
REV_LABEL = "com.benger.healthcheck.rev"
COMPOSE_HEALTHCHECK_FINGERPRINT = (
    "61bdb5527342754bcec3e5b9fb6dd03efa46ce28200396d18e8f14779e5a9780"
)

# The compose files of the local stacks (make dev, make test-*): their
# healthchecks are what HEALTHCHECK_REV stands for.
STACK_COMPOSE_FILES = (
    "infra/docker-compose.yml",
    "infra/docker-compose.dev.yml",
    "infra/docker-compose.test.yml",
)
# A running container belongs to a BenGER stack when one of its compose
# config files ends like this.
STACK_CONFIG_SUFFIXES = ("/infra/docker-compose.yml", "/infra/docker-compose.test.yml")

# Probe targets per component: ("http", path) or ("exec", script path).
# Helm startup and liveness probes use the liveness target; the Helm readiness
# probe, the compose healthchecks and the Dockerfile HEALTHCHECK use the
# readiness target (the one healthcheck compose and Docker have gates traffic
# and depends_on). The only component whose targets differ is the API: its
# liveness asks /healthz, which needs no database, so a database outage takes
# API pods out of rotation through /health without restarting them.
WORKER_SCRIPT = ("exec", "/app/scripts/worker_healthcheck.sh")
BEAT_SCRIPT = ("exec", "/app/scripts/beat_healthcheck.sh")
CONTRACT = {
    "api": {"liveness": ("http", "/healthz"), "readiness": ("http", "/health")},
    "frontend": {
        "liveness": ("http", "/api/health"),
        "readiness": ("http", "/api/health"),
    },
    "workers": {"liveness": WORKER_SCRIPT, "readiness": WORKER_SCRIPT},
    "beat": {"liveness": BEAT_SCRIPT, "readiness": BEAT_SCRIPT},
}
REQUIRED_PROBES = {
    "api": ("startupProbe", "livenessProbe", "readinessProbe"),
    "frontend": ("startupProbe", "livenessProbe", "readinessProbe"),
    "workers": ("startupProbe", "livenessProbe", "readinessProbe"),
    # Beat serves no traffic: nothing to be ready for.
    "beat": ("startupProbe", "livenessProbe"),
}
PROBE_ROLE = {
    "startupProbe": "liveness",
    "livenessProbe": "liveness",
    "readinessProbe": "readiness",
}
# The Dockerfile whose HEALTHCHECK is each component's default.
DOCKERFILES = {
    "api": "services/api/Dockerfile",
    "frontend": "services/frontend/Dockerfile",
    "workers": "services/workers/Dockerfile",
}
# Probe scripts run inside the workers image, which ships services/workers as /app.
WORKERS_APP_DIR = "services/workers"

BANNED = (
    (
        re.compile(
            r"(?:^|[\s/;&|(])(?:python[0-9.]*|celery|uv|pip[0-9.]*|alembic)(?=\s|$)"
        ),
        "starts an interpreter or the app's CLI, which imports the application on every probe",
    ),
    (
        re.compile(r"\bps\b[^|]*\|\s*grep\b"),
        "greps ps output, which matches its own command line and always passes",
    ),
)


# redis-cli options that take a value; any other word after redis-cli is
# part of the Redis command, which must be a plain `ping`.
REDIS_CLI_VALUE_OPTIONS = {"-h", "-p", "-s", "-a", "-u", "-n", "--user", "--pass"}
SHELL_SEPARATOR = re.compile(r"^[|;&()]+$")


def redis_cli_commands(command: str) -> list[list[str]]:
    """The Redis command words of every redis-cli invocation in ``command``."""
    words = [
        w.strip("'\"") for w in re.findall(r"[|;&()]+|[^\s|;&()]+", command)
    ]
    found = []
    for i, word in enumerate(words):
        if word.rsplit("/", 1)[-1] != "redis-cli":
            continue
        args, skip = [], False
        for arg in words[i + 1 :]:
            if SHELL_SEPARATOR.match(arg):
                break
            if skip:
                skip = False
            elif arg in REDIS_CLI_VALUE_OPTIONS:
                skip = True
            elif not arg.startswith("-"):
                args.append(arg)
        found.append(args)
    return found


def banned_reasons(command: str) -> list[str]:
    """Why ``command`` must not run as a probe (empty when it may)."""
    reasons = [reason for pattern, reason in BANNED if pattern.search(command)]
    if any(
        [a.lower() for a in args] != ["ping"] for args in redis_cli_commands(command)
    ):
        reasons.append("runs redis-cli with another command than a read-only `ping`")
    return reasons


def _words(command) -> list[str]:
    if isinstance(command, str):
        try:
            return shlex.split(command)
        except ValueError:
            return command.split()
    return [str(w) for w in command]


def target_of_command(command) -> tuple[str, str] | None:
    """The probe target a healthcheck command asks: an URL path or a script."""
    words = _words(command)
    for word in words:
        if word.startswith(("http://", "https://")):
            return ("http", urlparse(word).path or "/")
    for word in words:
        if word.endswith(".sh"):
            return ("exec", word)
    return None


def target_of_probe(probe: dict) -> tuple[str, str] | None:
    if "httpGet" in probe:
        return ("http", probe["httpGet"].get("path") or "/")
    if "exec" in probe:
        return target_of_command(probe["exec"].get("command") or [])
    return None


def compose_test_command(test) -> str | None:
    """The shell-ish command of a compose ``healthcheck.test`` (None if disabled)."""
    if test is None:
        return None
    if isinstance(test, str):
        return test
    if not test or test[0] == "NONE":
        return None
    if test[0] in ("CMD", "CMD-SHELL"):
        return " ".join(str(w) for w in test[1:])
    return " ".join(str(w) for w in test)


def compose_component(name: str, service: dict) -> str | None:
    """The app component a compose service runs, from its build context."""
    build = service.get("build")
    context = build.get("context", "") if isinstance(build, dict) else (build or "")
    image = Path(str(context)).name
    command = " ".join(_words(service.get("command") or ""))
    if image == "api":
        return None if "pytest" in command else "api"
    if image == "frontend":
        return "frontend"
    if image == "workers":
        if re.search(r"\bbeat\b", command):
            return "beat"
        if re.search(r"\bworker\b", command):
            return "workers"
    return None


def _labels(service: dict) -> dict:
    labels = service.get("labels") or {}
    if isinstance(labels, dict):
        return {str(k): str(v) for k, v in labels.items()}
    out = {}
    for item in labels:
        key, _, value = str(item).partition("=")
        out[key] = value
    return out


def _load_yaml_all(path: Path):
    import yaml

    with open(path) as fh:
        return [doc for doc in yaml.safe_load_all(fh) if doc]


def compose_files() -> list[Path]:
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "*docker-compose*.yml", "*compose.*.yml"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [ROOT / f for f in listed if (ROOT / f).exists()]


def stack_healthchecks() -> dict:
    """{file: {service: healthcheck}} of the local stack compose files."""
    out = {}
    for rel in STACK_COMPOSE_FILES:
        [doc] = _load_yaml_all(ROOT / rel)
        out[rel] = {
            name: svc["healthcheck"]
            for name, svc in sorted((doc.get("services") or {}).items())
            if svc and "healthcheck" in svc
        }
    return out


def compose_fingerprint(healthchecks: dict) -> str:
    blob = json.dumps(healthchecks, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def check_compose(files: list[Path]) -> list[str]:
    errors = []
    for path in files:
        rel = path.relative_to(ROOT)
        for doc in _load_yaml_all(path):
            for name, svc in (doc.get("services") or {}).items():
                svc = svc or {}
                hc = svc.get("healthcheck")
                command = compose_test_command((hc or {}).get("test")) if hc else None
                where = f"{rel}: service {name}"
                if command:
                    for reason in banned_reasons(command):
                        errors.append(f"{where}: healthcheck `{command}` {reason}")
                component = compose_component(name, svc)
                if component is None:
                    continue
                if hc is None:
                    errors.append(
                        f"{where} runs the {component} but has no healthcheck"
                    )
                    continue
                if (hc or {}).get("disable"):
                    errors.append(
                        f"{where} runs the {component} with its healthcheck disabled"
                    )
                    continue
                target = target_of_command(command or "")
                want = CONTRACT[component]["readiness"]
                if target != want:
                    errors.append(
                        f"{where}: healthcheck targets {target}, contract says {want}"
                    )
                errors.extend(check_script_exists(target, where))
    return errors


def check_stack_revision(healthchecks: dict, files: dict) -> list[str]:
    errors = []
    fingerprint = compose_fingerprint(healthchecks)
    if fingerprint != COMPOSE_HEALTHCHECK_FINGERPRINT:
        errors.append(
            "the compose healthchecks changed: raise HEALTHCHECK_REV in "
            f"scripts/check_healthchecks.py and the {REV_LABEL} label of every service, "
            "so `make status` flags the containers still running "
            f'the old ones; then set COMPOSE_HEALTHCHECK_FINGERPRINT = "{fingerprint}"'
        )
    # Every service the files define (not the overlay entries that only add
    # to a service of another file): a container created before its service
    # gained a healthcheck has none, so only the label tells it is old.
    for rel, services in files.items():
        for name, svc in services.items():
            if not svc or not ("image" in svc or "build" in svc):
                continue
            got = _labels(svc).get(REV_LABEL)
            if got != str(HEALTHCHECK_REV):
                errors.append(
                    f"{rel}: service {name} has {REV_LABEL}={got}, "
                    f"expected {HEALTHCHECK_REV}"
                )
    return errors


def check_script_exists(target, where: str) -> list[str]:
    if target and target[0] == "exec" and target[1].startswith("/app/"):
        local = ROOT / WORKERS_APP_DIR / target[1][len("/app/") :]
        if not local.is_file():
            return [f"{where}: probe script {target[1]} is not in {WORKERS_APP_DIR}"]
    return []


def _pod_spec(doc: dict) -> dict:
    if doc.get("kind") == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return (doc.get("spec") or {}).get("template", {}).get("spec") or {}


def _containers(doc: dict) -> list[dict]:
    spec = _pod_spec(doc)
    return list(spec.get("containers") or []) + list(spec.get("initContainers") or [])


def _init_container_names(doc: dict) -> set[str]:
    return {c["name"] for c in _pod_spec(doc).get("initContainers") or []}


def check_helm_docs(docs: list[dict]) -> list[str]:
    errors = []
    seen = set()
    for doc in docs:
        if doc.get("kind") not in (
            "Deployment",
            "StatefulSet",
            "DaemonSet",
            "Job",
            "CronJob",
        ):
            continue
        name = doc["metadata"]["name"]
        component = (doc["metadata"].get("labels") or {}).get(
            "app.kubernetes.io/component"
        )
        init_names = _init_container_names(doc)
        for container in _containers(doc):
            where = f"helm {doc['kind']} {name}, container {container['name']}"
            for probe_name in PROBE_ROLE:
                probe = container.get(probe_name)
                if not probe:
                    continue
                command = (probe.get("exec") or {}).get("command")
                if command:
                    for reason in banned_reasons(" ".join(command)):
                        errors.append(
                            f"{where}: {probe_name} `{' '.join(command)}` {reason}"
                        )
                if component not in CONTRACT:
                    continue
                target = target_of_probe(probe)
                want = CONTRACT[component][PROBE_ROLE[probe_name]]
                if target != want:
                    errors.append(
                        f"{where}: {probe_name} targets {target}, contract says {want}"
                    )
                errors.extend(check_script_exists(target, where))
            # An init container runs to completion before the pod starts; it
            # takes no probes, so only the serving containers need them.
            if (
                component in CONTRACT
                and doc["kind"] == "Deployment"
                and container["name"] not in init_names
            ):
                seen.add(component)
                for probe_name in REQUIRED_PROBES[component]:
                    if not container.get(probe_name):
                        errors.append(f"{where}: no {probe_name}")
    for component in sorted(set(CONTRACT) - seen):
        errors.append(
            f"helm: no Deployment with app.kubernetes.io/component={component}"
        )
    return errors


def render_helm() -> list[dict]:
    import yaml

    chart = ROOT / "infra/helm/benger"
    shown = subprocess.run(
        ["helm", "show", "values", str(chart)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pools = (yaml.safe_load(shown) or {}).get("workerPools") or {}
    args = ["helm", "template", "benger", str(chart), "--set", "beat.enabled=true"]
    for pool in pools:
        args += ["--set", f"workerPools.{pool}.enabled=true"]
    rendered = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def dockerfile_healthchecks(text: str) -> list[str]:
    """The HEALTHCHECK instructions of a Dockerfile, continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    return [
        line.strip()
        for line in joined.splitlines()
        if line.strip().upper().startswith("HEALTHCHECK")
    ]


def check_dockerfiles() -> list[str]:
    errors = []
    for component, rel in DOCKERFILES.items():
        checks = dockerfile_healthchecks((ROOT / rel).read_text())
        active = [
            c for c in checks if not re.match(r"HEALTHCHECK\s+NONE\b", c, re.IGNORECASE)
        ]
        if len(active) != 1:
            errors.append(
                f"{rel}: expected one HEALTHCHECK for the {component}, found {len(active)}"
            )
            continue
        command = re.split(r"\bCMD\b", active[0], maxsplit=1)[-1].strip()
        try:
            words = json.loads(command)
        except ValueError:
            words = command
        for reason in banned_reasons(" ".join(_words(words))):
            errors.append(f"{rel}: HEALTHCHECK `{command}` {reason}")
        target = target_of_command(words)
        want = CONTRACT[component]["readiness"]
        if target != want:
            errors.append(f"{rel}: HEALTHCHECK targets {target}, contract says {want}")
        errors.extend(check_script_exists(target, rel))
    return errors


def contract(helm: bool = True) -> list[str]:
    files = {
        rel: (_load_yaml_all(ROOT / rel)[0].get("services") or {})
        for rel in STACK_COMPOSE_FILES
    }
    errors = check_compose(compose_files())
    errors += check_stack_revision(stack_healthchecks(), files)
    errors += check_dockerfiles()
    if helm:
        errors += check_helm_docs(render_helm())
    return errors


# --- stale running containers (make status, make dev) -----------------------


def stale_containers(containers: list[dict]) -> dict:
    """{(project, config files): [(service, reason)]} for containers to recreate."""
    found: dict = {}
    for c in containers:
        labels = (c.get("Config") or {}).get("Labels") or {}
        config_files = labels.get("com.docker.compose.project.config_files", "")
        if not any(f.endswith(STACK_CONFIG_SUFFIXES) for f in config_files.split(",")):
            continue
        # `docker compose run` containers (the test runners) are one-offs that
        # end with their command; `up --force-recreate` would start a new
        # long-running service instead of updating them.
        if labels.get("com.docker.compose.oneoff") == "True":
            continue
        test = ((c.get("Config") or {}).get("Healthcheck") or {}).get("Test") or []
        command = compose_test_command(test)
        reasons = [f"runs `{command}`"] if command and banned_reasons(command) else []
        rev = labels.get(REV_LABEL)
        try:
            current = rev is not None and int(rev) >= HEALTHCHECK_REV
        except ValueError:
            current = False
        if not current:
            reasons.append(
                f"healthcheck revision {rev or 'none'}, current {HEALTHCHECK_REV}"
            )
        if reasons:
            key = (labels.get("com.docker.compose.project", "?"), config_files)
            service = labels.get(
                "com.docker.compose.service", c.get("Name", "?").lstrip("/")
            )
            found.setdefault(key, []).append((service, "; ".join(reasons)))
    return found


def stale_report(found: dict) -> str:
    if not found:
        return ""
    lines = [
        "Running containers with an outdated or expensive healthcheck. Docker keeps the",
        "healthcheck a container was created with; recreate them from an up-to-date",
        "checkout (or stop stacks you no longer use):",
    ]
    for (project, config_files), services in sorted(found.items()):
        lines.append(f"  {project}:")
        for service, reason in sorted(services):
            lines.append(f"    {service}: {reason}")
        files = " ".join(f"-f {f}" for f in config_files.split(",") if f)
        names = " ".join(sorted({s for s, _ in services}))
        lines.append(
            f"    docker compose -p {project} {files} up -d --force-recreate {names}"
        )
    return "\n".join(lines)


def running_containers() -> list[dict]:
    try:
        ids = subprocess.run(
            ["docker", "ps", "-q"],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        ).stdout.split()
        if not ids:
            return []
        out = subprocess.run(
            ["docker", "inspect", *ids],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).stdout
        return json.loads(out or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "contract"
    if mode == "stale":
        report = stale_report(stale_containers(running_containers()))
        if report:
            yellow, reset = (
                ("\033[1;33m", "\033[0m") if sys.stdout.isatty() else ("", "")
            )
            print(f"{yellow}{report}{reset}")
        return 0
    if mode == "fingerprint":
        print(compose_fingerprint(stack_healthchecks()))
        return 0
    if mode != "contract":
        print(f"usage: {sys.argv[0]} [contract|stale|fingerprint]", file=sys.stderr)
        return 2
    errors = contract()
    for error in errors:
        print(f"::error::{error}")
    if not errors:
        print("ok: every health check and probe follows the contract")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
