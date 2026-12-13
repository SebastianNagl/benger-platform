#!/usr/bin/env python3
"""Assert the queue <-> worker-pool contract holds.

Every queue declared in ``services/shared/celery_queues.py`` must be consumed by
exactly one worker pool in ``infra/helm/benger/values.yaml``. Get this wrong and
the failure is silent: messages pile up on a queue no pod is listening to, tasks
simply never run, and nothing logs an error anywhere.

Lives here rather than in the workers pytest suite because that suite's container
only mounts ``services/workers`` and ``services/shared`` -- ``infra/helm`` is not
reachable from inside it. This runs in the "Python Lint" CI job, which has the
full repo checked out, and via ``make check-queue-pools``.

It also asserts the CPU floor of the probes: every worker pool, in values.yaml
and in every environment values file given as an argument, must be allowed at
least ``MIN_POOL_CPU_MILLIS`` of CPU. Both
probes of a pool run ``celery inspect ping``, a fresh import of ``tasks.py``
inside the pod's cgroup. Below that floor the import does not finish within the
probe timeout, and the pod is restarted by its liveness probe after most
deploys (prod ``aux`` at 500m: 18 restarts in 7 days up to 2026-11-11, one
import took 44 s against a timeout of 25 s; the pools at 1000m had none).

    check_celery_queue_pools.py [<environment values file>...]

A deployment checks its own values files, which merge key-by-key over
``workerPools`` of values.yaml, by passing them as arguments.

The one worker of the test stack (``infra/docker-compose.test.yml``, where the
Playwright E2E specs run) must consume every queue and state its fork count:
without ``--concurrency`` Celery starts one fork per host CPU inside the
container's 4G limit.

The beat container (``templates/deployment-beat.yaml``) holds exactly one
import of the Celery app, beat's own: no probe of it may start a second
interpreter that imports the app, and its memory limit must leave a quarter of
itself above ``BEAT_APP_IMPORT_BUDGET_MIB``, the most a fresh ``import tasks``
may take (``workers/tests/test_tasks_import_lightness.py``). Its startup probe
used to run ``python -c 'from tasks import app'``, which doubled the container's
memory during startup (~355 of 384 MiB) and got beat OOM-killed on staging on
2026-12-13.

Exit 0 = contract holds. Exit 1 = a queue is stranded, double-served, or unknown,
a pool is below the CPU floor, the test-stack worker misses a queue or its
fork count, or the beat container could hold a second app import or has too
little memory for its one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

# Inside the workers test container this file sits at /app/scripts, three
# levels above do not exist there. The suite imports the module for the pure
# functions below; main() runs only where the whole repo is checked out.
_HERE = Path(__file__).resolve()
REPO_ROOT = _HERE.parents[3] if len(_HERE.parents) > 3 else _HERE.parent
CHART = REPO_ROOT / "infra" / "helm" / "benger"
VALUES = CHART / "values.yaml"
SHARED = REPO_ROOT / "services" / "shared"
TEST_COMPOSE = REPO_ROOT / "infra" / "docker-compose.test.yml"
BEAT_TEMPLATE = CHART / "templates" / "deployment-beat.yaml"
# What the exec probes of a worker pool need (see the module docstring).
MIN_POOL_CPU_MILLIS = 1000
# The most a fresh `import tasks` may take in peak RSS (measured 2026-12-13:
# ~200 MiB with both overlays loaded), and the memory beat's limit must at
# least have: the budget plus a third of it for the schedule, the page cache
# of the code it read and the broker connection (see the module docstring).
BEAT_APP_IMPORT_BUDGET_MIB = 288
MIN_BEAT_MEMORY_MIB = BEAT_APP_IMPORT_BUDGET_MIB * 4 // 3
# What in a probe of the beat container starts or imports the app: an
# interpreter, the celery CLI, an import or the app module, as whole words
# (the schedule file `celerybeat-schedule` is none of them).
_APP_IMPORT = re.compile(r"\b(python[0-9.]*|celery|import|tasks)\b")


def _load_queue_contract():
    sys.path.insert(0, str(SHARED))
    import celery_queues

    return celery_queues


def _pool_queues(values: dict) -> dict[str, list[str]]:
    """Map pool name -> its -Q list, across both templates."""
    pools: dict[str, list[str]] = {}

    workers = values.get("workers") or {}
    queues = workers.get("queues")
    if not queues:
        raise SystemExit(
            "values.yaml: workers.queues is missing. deployment-workers.yaml "
            "renders its -Q from it, so an empty value would start the bulk pool "
            "with no queues at all."
        )
    pools[workers.get("name", "workers")] = list(queues)

    for name, pool in (values.get("workerPools") or {}).items():
        if not pool.get("enabled"):
            continue
        pool_queues = pool.get("queues")
        if not pool_queues:
            raise SystemExit(f"values.yaml: workerPools.{name} is enabled but has no queues")
        pools[name] = list(pool_queues)

    return pools


def cpu_millis(value) -> float | None:
    """A Kubernetes CPU quantity in millicores (``"500m"`` -> 500, ``1`` or
    ``"1.5"`` -> 1000 / 1500), or None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) * 1000
    if isinstance(value, str):
        text = value.strip()
        try:
            return float(text[:-1]) if text.endswith("m") else float(text) * 1000
        except ValueError:
            return None
    return None


def pool_cpu_limits(values: dict) -> dict[str, object]:
    """``pool name -> resources.limits.cpu`` for every pool a values document
    sizes (the bulk ``workers`` pool and each ``workerPools`` entry that states
    resources; an overlay names only what it overrides)."""
    limits: dict[str, object] = {}
    workers = values.get("workers") or {}
    if isinstance(workers.get("resources"), dict):
        limits[workers.get("name", "workers")] = (workers["resources"].get("limits") or {}).get("cpu")
    for name, pool in (values.get("workerPools") or {}).items():
        if isinstance(pool, dict) and isinstance(pool.get("resources"), dict):
            limits[name] = (pool["resources"].get("limits") or {}).get("cpu")
    return limits


def cpu_floor_errors(limits_by_file: dict[str, dict[str, object]], floor: int = MIN_POOL_CPU_MILLIS) -> list[str]:
    """One message per pool whose CPU limit is below ``floor`` (or cannot be
    read), across the given values files."""
    errors: list[str] = []
    for file_name, limits in limits_by_file.items():
        for pool, raw in sorted(limits.items()):
            millis = cpu_millis(raw)
            if millis is None:
                errors.append(
                    f"{file_name}: pool {pool!r} states no readable CPU limit ({raw!r}); "
                    f"its probes need at least {floor}m"
                )
            elif millis < floor:
                errors.append(
                    f"{file_name}: pool {pool!r} is limited to {raw} CPU, below the {floor}m its "
                    "probes need: `celery inspect ping` re-imports tasks.py in the pod, and below "
                    "the floor the liveness probe times out and restarts the pod after deploys"
                )
    return errors


_MEMORY_UNITS = {
    "Ki": 1 / 1024, "Mi": 1.0, "Gi": 1024.0,
    "k": 1000 / 1024**2, "M": 1000**2 / 1024**2, "G": 1000**3 / 1024**2,
}


def memory_mib(value) -> float | None:
    """A Kubernetes memory quantity in MiB (``"384Mi"`` -> 384, ``"1Gi"`` ->
    1024, ``"400M"`` -> 381.5, bytes as a number), or None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1024**2
    if not isinstance(value, str):
        return None
    text = value.strip()
    for unit, factor in _MEMORY_UNITS.items():
        if text.endswith(unit):
            text, scale = text[: -len(unit)], factor
            break
    else:
        scale = 1 / 1024**2
    try:
        return float(text) * scale
    except ValueError:
        return None


def beat_memory_errors(limits_by_file: dict[str, object], floor: int = MIN_BEAT_MEMORY_MIB) -> list[str]:
    """One message per values file whose ``beat.resources.limits.memory`` is
    below ``floor`` MiB or cannot be read. Files that do not size beat are left
    out of ``limits_by_file`` by the caller."""
    errors: list[str] = []
    for file_name, raw in limits_by_file.items():
        mib = memory_mib(raw)
        if mib is None:
            errors.append(f"{file_name}: beat states no readable memory limit ({raw!r}); it needs at least {floor}Mi")
        elif mib < floor:
            errors.append(
                f"{file_name}: beat is limited to {raw} memory, below the {floor}Mi it needs: its one "
                f"import of the Celery app may take {BEAT_APP_IMPORT_BUDGET_MIB} MiB "
                "(test_tasks_import_lightness.py) and the rest holds the schedule and page cache"
            )
    return errors


def beat_memory_limit(values: dict) -> tuple[bool, object]:
    """Whether a values document sizes beat's memory limit, and the value."""
    resources = (values.get("beat") or {}).get("resources")
    if not isinstance(resources, dict) or "limits" not in resources:
        return False, None
    return True, (resources.get("limits") or {}).get("memory")


def beat_probe_errors(template: str) -> list[str]:
    """One message per probe in the beat template whose command starts an
    interpreter or names the app: such a probe holds a second import of the
    Celery app beside beat's own in the container's memory limit."""
    errors: list[str] = []
    probe, indent, body = None, 0, []

    def close():
        found = sorted(set(_APP_IMPORT.findall(" ".join(body))))
        if probe and found:
            errors.append(
                f"deployment-beat.yaml: the {probe} starts a second import of the Celery app "
                f"({', '.join(found)}) beside beat's own in its memory limit; check something "
                "beat itself writes instead (its schedule file)"
            )

    for line in template.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        current = len(line) - len(line.lstrip())
        if probe and current <= indent:
            close()
            probe, body = None, []
        name = stripped.split(":", 1)[0]
        if name in ("startupProbe", "livenessProbe", "readinessProbe"):
            probe, indent, body = name, current, []
        elif probe:
            body.append(stripped)
    close()
    return errors


def e2e_worker_errors(compose: dict, queues: set[str]) -> list[str]:
    """What is wrong with the one worker of the test stack
    (``infra/docker-compose.test.yml``), which runs the Playwright E2E specs'
    work: it must consume every queue in ``queues``, and it must set its
    fork count, since without ``--concurrency`` Celery starts one fork per
    host CPU inside the container's memory limit."""
    worker = (compose.get("services") or {}).get("test-worker") or {}
    command = worker.get("command")
    if not isinstance(command, list) or not command:
        return [
            "docker-compose.test.yml: test-worker states no command list, so it runs the "
            "image's CMD, which sets no --concurrency"
        ]
    args = [str(arg) for arg in command]
    errors: list[str] = []
    if not any(arg.startswith("--concurrency=") for arg in args):
        errors.append(
            "docker-compose.test.yml: test-worker has no --concurrency, so Celery starts one "
            "fork per host CPU inside the 4G limit (16 forks on a developer machine, which "
            "were OOM-killed in an all-metrics evaluation)"
        )
    consumed: set[str] = set()
    for flag, value in zip(args, args[1:]):
        if flag == "-Q":
            consumed |= {q.strip() for q in value.split(",") if q.strip()}
    missing = queues - consumed
    if missing:
        errors.append(
            f"docker-compose.test.yml: test-worker does not consume {sorted(missing)}; "
            "tasks routed there never run in the E2E stack"
        )
    return errors


def main(overlays: list[str]) -> int:
    cq = _load_queue_contract()
    values = yaml.safe_load(VALUES.read_text())
    pools = _pool_queues(values)

    served: list[str] = [q for queues in pools.values() for q in queues]
    served_set = set(served)
    errors: list[str] = []

    print("Worker pools and their queues:")
    for name, queues in sorted(pools.items()):
        print(f"  {name:10s} -Q {','.join(queues)}")
    print()

    # 1. Nothing stranded. This is the failure that costs a production incident.
    stranded = set(cq.QUEUES) - served_set
    if stranded:
        errors.append(
            f"queues declared in celery_queues.QUEUES but consumed by NO pool: "
            f"{sorted(stranded)} -- messages routed there would never run"
        )

    # 2. Legacy names must keep a consumer for the whole drain window.
    undrained = set(cq.LEGACY_QUEUES) - served_set
    if undrained:
        errors.append(
            f"retired queues with no consumer: {sorted(undrained)} -- messages "
            "published before the routing deploy would be stranded. Only remove "
            "a legacy name from LEGACY_QUEUES once its Redis list is empty."
        )

    # 3. Disjoint pools. An overlap silently re-creates the starvation this whole
    #    split exists to remove: the bulk pool would compete for interactive work.
    seen: dict[str, str] = {}
    for pool_name, queues in pools.items():
        for queue in queues:
            if queue in seen:
                errors.append(
                    f"queue {queue!r} is served by BOTH {seen[queue]!r} and "
                    f"{pool_name!r}; pools must be disjoint or slot isolation is lost"
                )
            seen[queue] = pool_name

    # 4. No pool listening to a queue that does not exist (typo guard).
    unknown = served_set - set(cq.QUEUES) - set(cq.LEGACY_QUEUES)
    if unknown:
        errors.append(
            f"pools consume queues unknown to celery_queues: {sorted(unknown)} -- "
            "either a typo, or a queue that needs adding to QUEUES"
        )

    # 5. Every pool gets the CPU its probes need, in every environment given.
    limits_by_file = {VALUES.name: pool_cpu_limits(values)}
    for overlay in map(Path, overlays):
        limits_by_file[overlay.name] = pool_cpu_limits(yaml.safe_load(overlay.read_text()) or {})
    errors.extend(cpu_floor_errors(limits_by_file))

    # 6. The test stack's single worker serves every queue with a set fork count.
    errors.extend(
        e2e_worker_errors(
            yaml.safe_load(TEST_COMPOSE.read_text()) or {},
            set(cq.QUEUES) | set(cq.LEGACY_QUEUES),
        )
    )

    # 7. The beat container holds one import of the app, with room for it.
    errors.extend(beat_probe_errors(BEAT_TEMPLATE.read_text()))
    beat_limits = {}
    for path in [VALUES, *map(Path, overlays)]:
        document = values if path == VALUES else (yaml.safe_load(path.read_text()) or {})
        sized, raw = beat_memory_limit(document)
        if sized or path == VALUES:
            beat_limits[path.name] = raw
    errors.extend(beat_memory_errors(beat_limits))

    if errors:
        print("QUEUE/POOL CONTRACT VIOLATED:\n")
        for err in errors:
            print(f"  - {err}")
        print("\nSee services/shared/celery_queues.py and the workerPools block in values.yaml.")
        return 1

    print(
        f"OK: {len(cq.QUEUES)} queues + {len(cq.LEGACY_QUEUES)} draining legacy "
        f"names, all served by exactly one of {len(pools)} disjoint pools."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
