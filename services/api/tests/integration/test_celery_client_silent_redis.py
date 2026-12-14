"""A task publish from the API to a silent Redis fails within a bounded time.

Production 2026-12-14: Redis was replaced during a deploy and the old pod's
address went away without closing or resetting the connections to it (no FIN,
no RST). kombu and redis-py open their sockets with no timeout, so a publish
over such a connection waits for a reply that never comes, and the request
that published it hangs with it. The workers got bounded sockets for that
outage (shared/celery_redis.py, services/workers/tests/
test_worker_broker_reconnect.py); these tests rebuild the outage for the API's
Celery app (celery_client.py) against the real test Redis.

The API reaches Redis through ``SilencingProxy``. ``silence()`` drops every
byte on the connections open at that moment and on every later one, and
leaves them all open, like an address that no longer answers. The control
test shows a publish with the default socket settings still blocked after
the time the bounded one needs; the next one shows the API's own app failing
within the bound (timings scaled down), and the last one that an endpoint
answers that failure with its 503.
"""

import os
import select
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from celery import Celery
from kombu.exceptions import OperationalError
from sqlalchemy import select as sql_select

import celery_client
import celery_redis
from models import ExportJob, JobStatus
from tests.integration.test_export_jobs_api import _as_user, _seed_world

pytestmark = [pytest.mark.integration, pytest.mark.redis]

BROKER_URL = os.environ.get("CELERY_BROKER_URL", "")
if not BROKER_URL.startswith("redis://"):
    # The Docker test environment points Celery at the test Redis; a host run
    # without a Redis broker cannot rebuild the outage.
    pytestmark.append(
        pytest.mark.skip(
            reason="needs CELERY_BROKER_URL on a real Redis (Docker test env)"
        )
    )

# Scaled-down stand-ins for the platform's 15 s / 10 s / 10 s, so the tests run
# in seconds; test_api_celery_app_bounds_its_redis_sockets pins the real values.
SCALED_SOCKET_TIMEOUT = 1
SCALED_CONNECT_TIMEOUT = 1
SCALED_HEALTH_CHECK = 1
# What a publish to a silent Redis may take with the scaled bounds. It waits
# out three socket timeouts (redis-py's health-check PING, its retry on a new
# connection, kombu's one reconnect): 3 s here, 45 s with the platform's 15 s.
SCALED_PUBLISH_BOUND = 8


class _Pair:
    def __init__(self, client, server):
        self.client = client
        self.server = server
        self.closed = False

    def pump(self, proxy):
        peers = {self.client: self.server, self.server: self.client}
        while not self.closed:
            try:
                readable, _, _ = select.select(list(peers), [], [], 0.2)
            except (OSError, ValueError):
                break
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    self.close()
                    return
                if not proxy.silent:
                    try:
                        peers[sock].sendall(data)
                    except OSError:
                        self.close()
                        return

    def close(self):
        self.closed = True
        for sock in (self.client, self.server):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()


class SilencingProxy:
    """TCP proxy to Redis that can stop answering, as an address that went away."""

    def __init__(self, upstream):
        self.upstream = upstream
        self.silent = False
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.pairs = []
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            try:
                server = socket.create_connection(self.upstream, timeout=5)
            except OSError:
                client.close()
                continue
            server.settimeout(None)
            pair = _Pair(client, server)
            with self._lock:
                self.pairs.append(pair)
            threading.Thread(target=pair.pump, args=(self,), daemon=True).start()

    def silence(self):
        self.silent = True

    def close(self):
        self.listener.close()
        with self._lock:
            for pair in self.pairs:
                pair.close()


@pytest.fixture
def proxy(monkeypatch):
    # Celery prefers these over the URLs an app is given; the apps under test
    # must reach Redis through the proxy.
    monkeypatch.delenv("CELERY_BROKER_URL")
    monkeypatch.delenv("CELERY_RESULT_BACKEND", raising=False)
    parts = urlsplit(BROKER_URL)
    proxy = SilencingProxy((parts.hostname, parts.port or 6379))
    proxy.url = f"redis://127.0.0.1:{proxy.port}{parts.path or '/0'}"
    yield proxy
    proxy.close()


@pytest.fixture
def api_app_through(proxy, monkeypatch):
    """The API's own Celery app (celery_client), on the proxy, with scaled bounds."""
    from app.core import config

    monkeypatch.setattr(
        config,
        "get_settings",
        lambda: SimpleNamespace(celery_broker=proxy.url, celery_backend=proxy.url),
    )
    monkeypatch.setattr(
        celery_redis, "REDIS_SOCKET_TIMEOUT_SECONDS", SCALED_SOCKET_TIMEOUT
    )
    monkeypatch.setattr(
        celery_redis, "REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS", SCALED_CONNECT_TIMEOUT
    )
    monkeypatch.setattr(
        celery_redis, "BROKER_HEALTH_CHECK_INTERVAL_SECONDS", SCALED_HEALTH_CHECK
    )
    monkeypatch.setattr(celery_client, "_celery_app", None)
    app = celery_client.get_celery_app()
    yield app
    app.close()


def _publish_in_thread(publish):
    """Run ``publish`` in a thread; return its outcome holder and the thread."""
    outcome = {}

    def run():
        start = time.monotonic()
        try:
            outcome["result"] = publish()
        except Exception as exc:  # noqa: BLE001 - the outcome is what is tested
            outcome["error"] = exc
        outcome["seconds"] = time.monotonic() - start

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return outcome, thread


def test_api_celery_app_bounds_its_redis_sockets(monkeypatch):
    """The API's app carries the platform's broker and result backend bounds."""
    monkeypatch.setattr(celery_client, "_celery_app", None)
    app = celery_client.get_celery_app()
    options = app.conf.broker_transport_options
    assert options["socket_timeout"] == celery_redis.REDIS_SOCKET_TIMEOUT_SECONDS
    assert (
        options["socket_connect_timeout"]
        == celery_redis.REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS
    )
    assert (
        options["health_check_interval"]
        == celery_redis.BROKER_HEALTH_CHECK_INTERVAL_SECONDS
    )
    assert app.conf.redis_socket_timeout == celery_redis.REDIS_SOCKET_TIMEOUT_SECONDS
    assert (
        app.conf.redis_socket_connect_timeout
        == celery_redis.REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS
    )
    # One reconnect per publish, and no result subscription per publish.
    assert app.conf.task_publish_retry_policy["max_retries"] == 1
    assert isinstance(app.backend, celery_client.PublishOnlyRedisBackend)


def test_default_socket_settings_block_a_publish_to_a_silent_redis(proxy):
    """Control: without socket bounds the publish waits for Redis indefinitely."""
    app = Celery("silent-redis-control", broker=proxy.url, backend=proxy.url)
    app.conf.broker_connection_retry_on_startup = True
    # A first publish opens the connections, as on a long-running API process.
    app.send_task("silent_redis_test.noop", queue="silent-redis-test")

    proxy.silence()
    outcome, thread = _publish_in_thread(
        lambda: app.send_task("silent_redis_test.noop", queue="silent-redis-test")
    )
    thread.join(SCALED_PUBLISH_BOUND + 5)
    assert thread.is_alive(), outcome


def test_api_publish_to_a_silent_redis_fails_within_the_bound(proxy, api_app_through):
    """The API's app gives up on a silent Redis instead of blocking the caller."""
    celery_client.send_task_safe("silent_redis_test.noop", queue="silent-redis-test")

    proxy.silence()
    outcome, thread = _publish_in_thread(
        lambda: celery_client.send_task_safe(
            "silent_redis_test.noop", queue="silent-redis-test"
        )
    )
    thread.join(SCALED_PUBLISH_BOUND + 30)
    assert not thread.is_alive(), "publish still blocked on the silent Redis"
    assert isinstance(outcome.get("error"), OperationalError), outcome
    print(f"publish failed after {outcome['seconds']:.1f}s: {outcome['error']!r}")
    assert outcome["seconds"] < SCALED_PUBLISH_BOUND, outcome


@pytest.mark.asyncio
async def test_export_endpoint_answers_a_silent_redis_with_503(
    proxy, api_app_through, async_test_client, async_test_db
):
    """A request that publishes to a silent Redis gets its 503 within the bound."""
    admin, _contrib, _annot, _org, project = await _seed_world(async_test_db)
    celery_client.send_task_safe("silent_redis_test.noop", queue="silent-redis-test")

    proxy.silence()
    start = time.monotonic()
    with (
        _as_user(admin),
        patch("routers.projects.import_export.object_storage.storage_backend", "minio"),
    ):
        resp = await async_test_client.post(
            f"/api/projects/{project.id}/exports?format=json"
        )
    seconds = time.monotonic() - start
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == "Export queue unavailable, please retry"
    assert seconds < SCALED_PUBLISH_BOUND
    job = (
        await async_test_db.execute(
            sql_select(ExportJob).where(ExportJob.project_id == project.id)
        )
    ).scalar_one()
    assert job.status == JobStatus.FAILED.value
