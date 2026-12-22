"""Postgres session settings of the worker engine (audit A4).

The worker lane used to connect with a blank application_name and no
timeouts, so idle-in-transaction worker sessions were indistinguishable in
pg_stat_activity and could hold locks indefinitely (2026-10-15 migration
lock incident).
"""

import importlib.util
import os

WORKERS_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_database(monkeypatch, **env):
    """Execute workers/database.py fresh under a private module name.

    Loaded by file path: ``import database`` may resolve to the API's module
    once ``tasks`` has put services/api on sys.path, and ``importlib.reload``
    re-resolves through sys.path as well.
    """
    for key in (
        "WORKER_IDLE_IN_TX_TIMEOUT_MS",
        "WORKER_LOCK_TIMEOUT_MS",
        "WORKER_DB_POOL_SIZE",
        "WORKER_DB_MAX_OVERFLOW",
        "WORKER_DB_CONNECT_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location(
        "_workers_database_under_test", os.path.join(WORKERS_ROOT, "database.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults(monkeypatch):
    database = _load_database(monkeypatch)
    args = database.connect_args
    assert args["application_name"] == "benger-workers"
    assert "-c idle_in_transaction_session_timeout=1800000" in args["options"]
    assert "-c lock_timeout=30000" in args["options"]
    assert "statement_timeout" not in args["options"]
    # The keepalives stay in place.
    assert args["keepalives"] == 1


def test_env_overrides(monkeypatch):
    database = _load_database(
        monkeypatch,
        WORKER_IDLE_IN_TX_TIMEOUT_MS="0",
        WORKER_LOCK_TIMEOUT_MS="not-a-number",
    )
    assert "-c idle_in_transaction_session_timeout=0" in database.connect_args["options"]
    assert "-c lock_timeout=30000" in database.connect_args["options"]


def test_pool_defaults_keep_few_idle_connections_per_fork(monkeypatch):
    """Every Celery fork has its own pool. It keeps 2 connections between
    tasks and can still open 8 at once for the immediate grading's up to 8
    config-job threads (tasks._run_immediate_jobs_in_threads)."""
    database = _load_database(monkeypatch)
    assert database.engine.pool.size() == 2
    assert database.engine.pool.size() + database.engine.pool._max_overflow == 8


def test_pool_env_overrides(monkeypatch):
    database = _load_database(
        monkeypatch, WORKER_DB_POOL_SIZE="4", WORKER_DB_MAX_OVERFLOW="nope"
    )
    assert database.engine.pool.size() == 4
    assert database.engine.pool._max_overflow == 6


def test_connect_timeout_default_and_env(monkeypatch):
    """A connect to an unreachable database fails after 3 s, not 10."""
    assert _load_database(monkeypatch).connect_args["connect_timeout"] == 3
    assert (
        _load_database(monkeypatch, WORKER_DB_CONNECT_TIMEOUT="7").connect_args[
            "connect_timeout"
        ]
        == 7
    )
    # Garbage keeps the default; 0 (libpq: wait forever) becomes 1.
    for value, expected in (("soon", 3), ("0", 1)):
        database = _load_database(monkeypatch, WORKER_DB_CONNECT_TIMEOUT=value)
        assert database.connect_args["connect_timeout"] == expected
