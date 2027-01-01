"""
Pytest configuration and shared fixtures for BenGER API tests.

Fixtures are organized in tests/fixtures/:
  - database.py:   test_db, client, async_client, async_session, db, clean_database, populated_database
  - users.py:      test_users, test_user, auth_headers
  - evaluation.py: test_evaluation_types, test_org, test_org_with_members, sample_evaluation_data,
                   security_test_data, performance_config
  - mocks.py:      mock_celery, mock_redis (autouse)
"""

import os
import sys
from typing import Generator

import pytest

# Add parent directory to Python path to import from services/api
api_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if api_path not in sys.path:
    sys.path.insert(0, api_path)
# Also ensure /app is in path for Docker environment
if '/app' not in sys.path:
    sys.path.insert(0, '/app')
# Add shared directory to Python path for shared services
shared_path = os.path.join(api_path, '..', 'shared')
if os.path.exists(shared_path) and shared_path not in sys.path:
    sys.path.insert(0, shared_path)
# Also expose `services/` so `from bg_statistics import ...` works in tests
# (production runs do `from shared.X` via the Docker /shared mount; tests need
# the same prefix path on disk to resolve).
services_path = os.path.dirname(api_path)
if os.path.exists(services_path) and services_path not in sys.path:
    sys.path.insert(0, services_path)

# Set test environment variables before importing modules
# Use test PostgreSQL: Docker sets DATABASE_URI, local dev uses localhost:5433
_pg_test_url = os.environ.get("DATABASE_URI") or os.environ.get("DATABASE_URL")
if not _pg_test_url or "sqlite" in _pg_test_url:
    _pg_test_url = "postgresql://postgres:postgres_test@localhost:5433/test_benger"

# pytest-xdist (`pytest -n auto`): every worker gets its own EMPTY database
# (the session-scoped `_create_tables` fixture builds the schema per worker)
# and its own Redis logical DB, so workers never see each other's rows,
# SAVEPOINT state or rate-limiter counters. Single-process runs are untouched.
_xdist_worker = os.environ.get("PYTEST_XDIST_WORKER")
if _xdist_worker:
    from urllib.parse import urlsplit, urlunsplit

    import psycopg2

    _parts = urlsplit(_pg_test_url)
    _worker_db = f"{_parts.path.lstrip('/')}_{_xdist_worker}"
    _admin = psycopg2.connect(urlunsplit(_parts._replace(path="/postgres")))
    _admin.autocommit = True
    with _admin.cursor() as _cur:
        _cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (_worker_db,))
        if not _cur.fetchone():
            _cur.execute(f'CREATE DATABASE "{_worker_db}"')
    _admin.close()
    _pg_test_url = urlunsplit(_parts._replace(path=f"/{_worker_db}"))
    _redis_db = 1 + int(_xdist_worker[2:]) if _xdist_worker.startswith("gw") else 1
else:
    _redis_db = 1

os.environ["DATABASE_URL"] = _pg_test_url
os.environ["ASYNC_DATABASE_URL"] = _pg_test_url.replace("postgresql://", "postgresql+asyncpg://", 1)
os.environ["REDIS_URL"] = f"redis://localhost:6379/{_redis_db}"
os.environ["JWT_SECRET_KEY"] = "test-secret-key-for-testing-only"
os.environ["SECRET_KEY"] = "test-secret-key-for-testing-only"
# Celery: default to in-process transports so HOST runs (no broker) neither
# hang on send_task connection retries (unit suite used to stall in
# test_invitations.py) nor storm the redis RESULT backend with blocking
# 20×1s reconnects that kill the async DB fixtures (both must be set
# together — a memory broker with a redis backend reproduces the storm).
# setdefault: the Docker test env explicitly sets both to test-redis and
# keeps real transports there.
os.environ.setdefault("CELERY_BROKER_URL", "memory://")
os.environ.setdefault("CELERY_RESULT_BACKEND", "cache+memory://")
# database.py reads TESTING at IMPORT time to pick NullPool for the global
# async engine (no cross-event-loop asyncpg connection reuse — the pooled
# config intermittently 500s TestClient requests with greenlet/pool teardown
# errors when earlier async tests' loops are gone). The Docker test env sets
# this in the container; host runs relied on the async_test_client fixture
# setting it far too late, after the engine was already built.
os.environ.setdefault("TESTING", "true")

# A content text (content_blobs) read from a row loaded without it is a lazy
# load: one query per row on a sync session, an error on an async one. Read
# by product code, it fails the test, so a path that reads texts must load
# them (content_blobs.undefer_texts); test code may read them lazily.
import content_blobs  # noqa: E402

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep


def _raise_on_lazy_text_load(message, site):
    if not os.path.abspath(site[0]).startswith(_TESTS_DIR):
        raise content_blobs.LazyTextLoad(f"{message} (at {site[0]}:{site[1]})")


content_blobs.lazy_text_load_handler = _raise_on_lazy_text_load

# Register fixture modules — pytest discovers all fixtures from these modules
pytest_plugins = [
    "tests.fixtures.database",
    "tests.fixtures.users",
    "tests.fixtures.evaluation",
    "tests.fixtures.mocks",
]


@pytest.fixture(autouse=True)
def _public_api_gate_open(request, monkeypatch):
    """The access-key feature (key management, /api/v1) is behind the
    ``public_api_enabled`` gate, off by default. Tests of the feature itself
    run with the gate open; tests of the gate opt out with
    ``@pytest.mark.public_api_gate`` and set the answer themselves."""
    # Only patch a loader that is already imported (every test that builds
    # the app has imported it via main): importing it here would change the
    # import state tests with a fake ``extensions`` module rely on.
    extensions = sys.modules.get("extensions")
    if request.node.get_closest_marker("public_api_gate") or not hasattr(
        extensions, "public_api_enabled"
    ):
        yield
        return

    async def _open(db, user, *, organization_id=None):
        return True

    monkeypatch.setattr(extensions, "public_api_enabled", _open)
    yield


@pytest.fixture(autouse=True)
def _ample_storage_free_space(monkeypatch):
    """``/health`` reports ``degraded`` when object storage has less free
    space than the import upload cap (5 GiB). With local storage that is the
    free space of the machine running the tests, so every test of a healthy
    ``/health`` failed on a host with a nearly full disk. The storage reports
    1 TiB free here; tests of the free-space check patch their own value."""
    # Only patch a module that is already imported, like the gate above.
    storage = sys.modules.get("object_storage")
    if hasattr(storage, "object_storage"):
        monkeypatch.setattr(storage.object_storage, "free_bytes", lambda: 1024 ** 4)
    yield


@pytest.fixture(autouse=True)
def _platform_flags_on(request, monkeypatch):
    """Platform feature flags (core 2.75) are off by default, as in a fresh
    deployment, so the suite checks the platform as it behaves with them
    off. Tests of a flagged feature opt in with
    ``@pytest.mark.flags_on("variant_experiments", ...)`` (or a module-level
    ``pytestmark``): the named flags then evaluate as ``everyone`` on every
    path (API dependencies, ``extension_activation.flag_active``, the
    worker check). Tests of the gate itself use the real rows instead."""
    names = set()
    for marker in request.node.iter_markers("flags_on"):
        names.update(marker.args)
    # ``flags_off`` (e.g. on one test of a flags_on module) wins.
    for marker in request.node.iter_markers("flags_off"):
        names.difference_update(marker.args)
    if not names:
        yield
        return
    from feature_flags import service as flag_service

    real_entry_of = flag_service.entry_of

    def entry_of(snapshot, name):
        if name in names:
            return {"state": "everyone", "users": [], "orgs": []}
        return real_entry_of(snapshot, name)

    monkeypatch.setattr(flag_service, "entry_of", entry_of)
    yield
