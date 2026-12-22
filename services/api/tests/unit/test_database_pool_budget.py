"""Database pool sizes of the api process, and the rollout connection budget.

Every uvicorn process opens a sync and an async pool. With the former
30 + 15 connections per process, three api pods during a rollout (2 replicas
+ maxSurge 1, 2 processes each) could hold 270 connections, more than
Postgres' max_connections (200) before a single worker connected. The sizes
are now set by DB_POOL_SIZE, DB_MAX_OVERFLOW, DB_ASYNC_POOL_SIZE and
DB_ASYNC_MAX_OVERFLOW, with defaults that fit the budget.

``database`` creates its engines at import (no connection is opened), so each
case imports it in a fresh interpreter with a controlled environment.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

API = Path(__file__).resolve().parents[2]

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


def test_defaults_fit_three_api_pods_in_the_connection_budget():
    pools = _pools()
    assert pools == {"sync": [5, 5], "async": [3, 3]}
    per_process = sum(pools["sync"]) + sum(pools["async"])
    # 3 pods during a rollout x 2 uvicorn processes per pod (production).
    api_peak = 3 * 2 * per_process
    # Leaves at least half of max_connections (200, 3 reserved) for the
    # worker forks, the migrations job, beat and the exporter.
    assert api_peak <= 100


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
