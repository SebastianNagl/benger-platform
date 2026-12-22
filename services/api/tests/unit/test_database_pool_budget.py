"""Database pool sizes of the api process, and the rollout connection budget.

Every uvicorn process opens a sync and an async pool. With the former
30 + 15 connections per process, three api pods during a rollout (2 replicas
+ maxSurge 1, 2 processes each) could hold 270 connections, more than
Postgres' max_connections (200) before a single worker connected. The sizes
are now set by DB_POOL_SIZE, DB_MAX_OVERFLOW, DB_ASYNC_POOL_SIZE and
DB_ASYNC_MAX_OVERFLOW, with defaults that fit the budget.

``database`` creates its engines at import (no connection is opened), so each
case imports it in a fresh interpreter with a controlled environment. The
budget is checked against the Helm chart's values (infra/helm/benger/
values.yaml): the Docker test runner mounts them at /infra/helm/benger.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

API = Path(__file__).resolve().parents[2]
CHART_VALUES = Path("infra") / "helm" / "benger" / "values.yaml"

# Postgres keeps superuser_reserved_connections (default 3) out of reach of
# the application roles.
SUPERUSER_RESERVED = 3
# Pool of every Celery fork (WORKER_DB_POOL_SIZE and WORKER_DB_MAX_OVERFLOW
# in services/workers/database.py, asserted by
# services/workers/tests/test_worker_engine_settings.py): 2 kept open, up to
# 6 more while the fast pool runs the immediate grading.
WORKER_IDLE = 2
WORKER_GRADING_OVERFLOW = 6
# deployment-worker-pools.yaml: a pool runs 1 replica with --concurrency 2
# and surges by one pod unless its values say otherwise;
# deployment-workers.yaml: the bulk pool's --concurrency defaults to 4.
POOL_DEFAULT_REPLICAS = 1
POOL_DEFAULT_CONCURRENCY = 2
POOL_DEFAULT_SURGE = 1
BULK_DEFAULT_CONCURRENCY = 4

PROBE = """
import json, database
print(json.dumps({
    "sync": [database.engine.pool.size(), database.engine.pool._max_overflow],
    "async": [database.async_engine.pool.size(), database.async_engine.pool._max_overflow],
}))
"""

POOL_VARS = ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_ASYNC_POOL_SIZE", "DB_ASYNC_MAX_OVERFLOW")


def _pools(**env):
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in POOL_VARS and k not in ("ENVIRONMENT", "TESTING", "DATABASE_URI")
    }
    base["DATABASE_URL"] = "postgresql://user:secret@db.invalid:5432/benger"
    base.update(env)
    out = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=API,
        env=base,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def _chart_values() -> dict:
    """The chart values, from the repository (or the runner's mount at /)."""
    for root in API.parents:
        candidate = root / CHART_VALUES
        if candidate.is_file():
            return yaml.safe_load(candidate.read_text())
    raise AssertionError(
        f"{CHART_VALUES} not found above {API}: mount it into the test runner "
        "(infra/docker-compose.test.yml, test-api-runner volumes)"
    )


def _surge(deployment: dict, default: int) -> int:
    strategy = deployment.get("deploymentStrategy") or {}
    surge = (strategy.get("rollingUpdate") or {}).get("maxSurge", default)
    assert isinstance(surge, int), f"maxSurge {surge!r}: budget it as a pod count"
    return surge


def _max_connections(values: dict) -> int:
    config = values["postgresql"]["primary"]["extendedConfiguration"]
    for line in config.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "max_connections":
            return int(value.strip())
    raise AssertionError("postgresql.primary.extendedConfiguration sets no max_connections")


def _rollout_forks(values: dict) -> tuple[int, int]:
    """(every Celery fork, the fast pool's forks) while all pods surge."""
    bulk = values["workers"]
    forks = (bulk["replicaCount"] + _surge(bulk, 0)) * bulk.get(
        "concurrency", BULK_DEFAULT_CONCURRENCY
    )
    fast = 0
    for name, pool in (values.get("workerPools") or {}).items():
        if not pool.get("enabled", True):
            continue
        replicas = pool.get("replicaCount", POOL_DEFAULT_REPLICAS)
        concurrency = pool.get("concurrency", POOL_DEFAULT_CONCURRENCY)
        pool_forks = (replicas + _surge(pool, POOL_DEFAULT_SURGE)) * concurrency
        forks += pool_forks
        if name == "fast":
            fast = pool_forks
    return forks, fast


def test_defaults_fit_a_rollout_of_the_chart_under_max_connections():
    pools = _pools()
    assert pools == {"sync": [5, 5], "async": [3, 3]}
    per_process = sum(pools["sync"]) + sum(pools["async"])

    values = _chart_values()
    api = values["api"]
    api_pods = api["replicaCount"] + _surge(api, 0)
    api_peak = api_pods * api["workers"] * per_process

    forks, fast_forks = _rollout_forks(values)
    workers_peak = forks * WORKER_IDLE + fast_forks * WORKER_GRADING_OVERFLOW

    usable = _max_connections(values) - SUPERUSER_RESERVED
    assert api_peak + workers_peak < usable, (
        f"{api_pods} api pods x {api['workers']} processes x {per_process} = {api_peak}, "
        f"plus {forks} worker forks ({fast_forks} fast) = {workers_peak}, "
        f"exceed the {usable} usable Postgres connections"
    )


def test_env_sets_each_pool():
    pools = _pools(
        DB_POOL_SIZE="8",
        DB_MAX_OVERFLOW="2",
        DB_ASYNC_POOL_SIZE="4",
        DB_ASYNC_MAX_OVERFLOW="0",
    )
    assert pools == {"sync": [8, 2], "async": [4, 0]}


def test_invalid_values_fall_back_to_the_defaults():
    pools = _pools(DB_POOL_SIZE="many", DB_ASYNC_MAX_OVERFLOW="-3")
    assert pools["sync"][0] == 5
    # Negative numbers are clamped to 0 rather than rejected.
    assert pools["async"][1] == 0
