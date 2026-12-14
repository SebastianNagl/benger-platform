"""A worker whose Redis broker disappears silently reconnects and keeps its heartbeat.

Production 2026-12-14: Redis was replaced during a deploy and some workers
never came back. Their heartbeat file (worker_liveness.py) went stale, they
consumed nothing, and SIGTERM did not stop them, so the kubelet only killed
them after the 600 s termination grace. The old Redis pod's IP was gone: what
the worker had sent got no answer and nothing closed or reset its connections.
With kombu's and redis-py's default of no socket timeout, the worker's main
loop then blocked in recv() for good, first in the PING of kombu's subclient
health check and then in the BRPOP read of kombu's ``Channel.close()`` while
the consumer tore the dead connection down. A blocked recv() is retried after
a signal handler runs, so the warm shutdown never got to run either.

These tests rebuild that outage against the real test Redis, with a real
``celery worker`` process on the prefork pool as in production. The worker
reaches Redis through ``SilencingProxy``; ``silence_existing()`` drops every
byte on the connections open at that moment and leaves them open (no FIN, no
RST), while new connections still reach Redis, like the new pod behind the
Service. The control test shows the wedge with the default socket settings.
A second run keeps the socket timeouts but turns the broker poll watchdog off:
the worker then idles with a fresh heartbeat and consumes nothing, since no
socket timeout ends the wait for a BRPOP reply that never comes. The last run
uses the platform's broker options (shared/celery_redis.py, timings scaled
down) and the watchdog, and requires a fresh heartbeat throughout, a task
consumed after the outage and a prompt exit on SIGTERM. A further test checks
the kombu and redis-py attributes the watchdog reads on a real channel.
"""

import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from queue import Empty
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import redis
from celery import Celery
from kombu import Connection

import worker_liveness

pytestmark = [pytest.mark.integration, pytest.mark.redis]

WORKERS_DIR = Path(worker_liveness.__file__).resolve().parent
TASK_NAME = "broker_reconnect_test.mark"
# Scaled-down stand-ins for the platform's 15 s / 10 s / 10 s, so the test runs
# in seconds; test_platform_bounds_every_redis_socket pins the real values.
SCALED_TIMEOUTS = {
    "socket_timeout": 2,
    "socket_connect_timeout": 2,
    "health_check_interval": 1,
}
# Scaled-down worker_liveness.BROKER_POLL_STALL_SECONDS (30 s).
SCALED_POLL_STALL = 3

# The worker's app module. It reads the broker URL and the transport options
# from the environment and runs the platform's LivenessHeartbeat bootstep with
# a short interval.
WORKER_APP = f"""
import json, os, sys
from pathlib import Path

sys.path.insert(0, {str(WORKERS_DIR)!r})
from celery import Celery
import worker_liveness

worker_liveness.HEARTBEAT_INTERVAL_SECONDS = 0.2
worker_liveness.BROKER_POLL_STALL_SECONDS = float(os.environ["TEST_POLL_STALL"])
app = Celery("broker-reconnect-test", broker=os.environ["TEST_BROKER_URL"])
app.conf.broker_transport_options = json.loads(os.environ["TEST_TRANSPORT_OPTIONS"])
app.conf.task_ignore_result = True
app.conf.broker_connection_retry_on_startup = True
app.steps["consumer"].add(worker_liveness.LivenessHeartbeat)


@app.task(name={TASK_NAME!r})
def mark(path):
    Path(path).touch()
"""


class _Pair:
    def __init__(self, client, server):
        self.client = client
        self.server = server
        self.silent = False
        self.closed = False

    def pump(self):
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
                if not self.silent:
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
    """TCP proxy to Redis whose open connections can go silent, as a vanished pod's."""

    def __init__(self, upstream):
        self.upstream = upstream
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
            threading.Thread(target=pair.pump, daemon=True).start()

    def silence_existing(self):
        with self._lock:
            for pair in self.pairs:
                pair.silent = True

    def close(self):
        self.listener.close()
        with self._lock:
            for pair in self.pairs:
                pair.close()


class HeartbeatWatch:
    """Samples the heartbeat file and keeps the longest time without a touch."""

    def __init__(self, path):
        self.path = path
        self.max_gap = 0.0
        self._last_touch = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            now = time.time()
            try:
                mtime = self.path.stat().st_mtime
                self._last_touch = max(self._last_touch or 0, mtime)
            except FileNotFoundError:
                pass
            if self._last_touch is not None:
                self.max_gap = max(self.max_gap, now - self._last_touch)
            time.sleep(0.05)

    def __enter__(self):
        self._last_touch = time.time()
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()


def _wait_for(predicate, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class _Outage:
    """A real worker behind a SilencingProxy, plus a sender straight to Redis."""

    def __init__(self, tmp_path, direct_url):
        parts = urlsplit(direct_url)
        self.direct_url = direct_url
        self.proxy = SilencingProxy((parts.hostname, parts.port or 6379))
        self.proxied_url = f"redis://127.0.0.1:{self.proxy.port}{parts.path or '/0'}"
        self.queue = f"broker-reconnect-{uuid.uuid4().hex}"
        self.tmp_path = tmp_path
        self.heartbeat = tmp_path / "heartbeat"
        self.log = tmp_path / "worker.log"
        self.sender = Celery("broker-reconnect-sender", broker=direct_url)
        self.worker = None
        (tmp_path / "broker_reconnect_app.py").write_text(WORKER_APP)

    def start_worker(self, transport_options, poll_stall):
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND")
        }
        env.update(
            TEST_BROKER_URL=self.proxied_url,
            TEST_TRANSPORT_OPTIONS=json.dumps(transport_options),
            TEST_POLL_STALL=str(poll_stall),
            CELERY_HEARTBEAT_FILE=str(self.heartbeat),
            PYTHONPATH=str(self.tmp_path),
        )
        self.worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "broker_reconnect_app",
                "worker",
                "--pool=prefork",
                "--concurrency=1",
                "--without-mingle",
                "--without-gossip",
                "--loglevel=info",
                "-Q",
                self.queue,
                "-n",
                f"{self.queue}@%h",
            ],
            cwd=self.tmp_path,
            env=env,
            stdout=self.log.open("w"),
            stderr=subprocess.STDOUT,
        )
        assert _wait_for(self.heartbeat.exists, 60), self.log.read_text()

    def send_mark(self, marker):
        self.sender.send_task(TASK_NAME, args=[str(marker)], queue=self.queue)

    def exits_within(self, seconds):
        try:
            self.worker.wait(timeout=seconds)
            return True
        except subprocess.TimeoutExpired:
            return False

    def close(self):
        if self.worker is not None and self.worker.poll() is None:
            self.worker.kill()
            self.worker.wait()
        self.proxy.close()
        redis.Redis.from_url(self.direct_url).delete(self.queue)


@pytest.fixture
def outage(tmp_path):
    # conftest.py points Celery at the test Redis (db 2).
    scenario = _Outage(tmp_path, os.environ["CELERY_BROKER_URL"])
    yield scenario
    scenario.close()


def test_platform_bounds_every_redis_socket():
    """The broker and result backend sockets time out well inside the healthcheck."""
    from worker_celery import app

    options = app.conf.broker_transport_options
    assert 0 < options["socket_timeout"] <= 20
    assert 0 < options["socket_connect_timeout"] <= 20
    assert 0 < options["health_check_interval"] <= 15
    # The watchdog reads redis-py's health-check marker, which needs an interval.
    assert options["health_check_interval"] > 0
    # Two timed-out reads in a row (a pool command, then the teardown) still
    # leave the heartbeat inside the 60 s worker_healthcheck.sh allows.
    assert 2 * options["socket_timeout"] < 60
    # A dead BRPOP is dropped within the stall limit plus one heartbeat tick.
    detect = (
        worker_liveness.BROKER_POLL_STALL_SECONDS
        + worker_liveness.HEARTBEAT_INTERVAL_SECONDS
    )
    assert detect <= 60
    assert 0 < app.conf.redis_socket_timeout <= 20
    assert 0 < app.conf.redis_socket_connect_timeout <= 20
    assert options["visibility_timeout"] == 7200


def test_default_socket_settings_wedge_the_worker_when_redis_vanishes(outage, tmp_path):
    """Control: without socket timeouts the outage wedges the worker as in production."""
    # The worker as it was: no socket timeouts and no broker poll watchdog.
    outage.start_worker(
        {"visibility_timeout": 7200, "health_check_interval": 1}, poll_stall=1e9
    )
    before = tmp_path / "before-outage"
    after = tmp_path / "after-outage"
    outage.send_mark(before)
    assert _wait_for(before.exists, 30), outage.log.read_text()

    outage.proxy.silence_existing()
    # Past any BRPOP in flight on the silenced connections (1 s server-side
    # timeout), so the reply that would carry the task is not the one dropped.
    time.sleep(1.5)
    outage.send_mark(after)
    with HeartbeatWatch(outage.heartbeat) as watch:
        consumed = _wait_for(after.exists, 12)
    assert not consumed
    assert watch.max_gap > 8
    # SIGTERM does not get through either: this is the 600 s grace in production.
    outage.worker.send_signal(signal.SIGTERM)
    assert not outage.exits_within(5)
    # Closing the silenced sockets (FIN) releases the blocked recv().
    outage.proxy.close()
    assert outage.exits_within(30), outage.log.read_text()


def test_kombu_channel_exposes_the_brpop_marker_the_watchdog_reads():
    """A real kombu channel and redis-py connection carry what the watchdog reads."""
    from worker_celery import app as platform_app

    options = dict(platform_app.conf.broker_transport_options)
    queue = f"broker-reconnect-marker-{uuid.uuid4().hex}"
    with Connection(
        os.environ["CELERY_BROKER_URL"], transport_options=options
    ) as connection:
        channel = connection.channel()
        channel.queue_declare(queue)
        channel.basic_consume(
            queue, no_ack=True, callback=lambda message: None, consumer_tag="marker"
        )
        consumer = SimpleNamespace(connection=connection)
        assert channel in connection.transport.cycle._channels

        # An outstanding BRPOP shows as channel._in_poll, on a connection
        # whose health-check marker moves once the (empty, 1 s) reply is read.
        connection.transport.cycle._register_BRPOP(channel)
        conn = channel._in_poll
        assert isinstance(conn, redis.Connection)
        assert conn.health_check_interval
        marker = conn.next_health_check
        with pytest.raises(Empty):
            channel._brpop_read()
        assert channel._in_poll is None
        assert conn.next_health_check > marker

        # A BRPOP whose reply is not read within the stall limit is dropped:
        # the socket is shut down and the read fails as a lost connection.
        watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=5)
        connection.transport.cycle._register_BRPOP(channel)
        watchdog.check(consumer, now=0)
        watchdog.check(consumer, now=5)
        with pytest.raises(channel.connection_errors):
            channel._brpop_read()
        channel.close()
    redis.Redis.from_url(os.environ["CELERY_BROKER_URL"]).delete(queue)


def test_socket_timeouts_alone_leave_the_worker_unable_to_consume(outage, tmp_path):
    """Without the watchdog the worker looks healthy but waits for a dead BRPOP."""
    from worker_celery import app as platform_app

    options = dict(platform_app.conf.broker_transport_options)
    options.update(SCALED_TIMEOUTS)
    outage.start_worker(options, poll_stall=1e9)
    before = tmp_path / "before-outage"
    after = tmp_path / "after-outage"
    outage.send_mark(before)
    assert _wait_for(before.exists, 30), outage.log.read_text()

    outage.proxy.silence_existing()
    time.sleep(1.5)
    outage.send_mark(after)
    with HeartbeatWatch(outage.heartbeat) as watch:
        consumed = _wait_for(after.exists, 12)
    assert not consumed
    # The heartbeat stays fresh, so only the watchdog can catch this state.
    assert watch.max_gap < 8, outage.log.read_text()

    outage.proxy.close()
    outage.worker.send_signal(signal.SIGTERM)
    assert outage.exits_within(30), outage.log.read_text()


def test_platform_options_keep_the_heartbeat_through_a_silent_redis_outage(
    outage, tmp_path
):
    """With the platform's bounded sockets the worker reconnects on its own."""
    from worker_celery import app as platform_app

    options = dict(platform_app.conf.broker_transport_options)
    options.update(SCALED_TIMEOUTS)
    outage.start_worker(options, poll_stall=SCALED_POLL_STALL)
    before = tmp_path / "before-outage"
    after = tmp_path / "after-outage"
    outage.send_mark(before)
    assert _wait_for(before.exists, 30), outage.log.read_text()

    with HeartbeatWatch(outage.heartbeat) as watch:
        outage.proxy.silence_existing()
        time.sleep(1.5)
        outage.send_mark(after)
        assert _wait_for(after.exists, 30), outage.log.read_text()
        # Keep watching after the reconnect: the heartbeat stays regular.
        time.sleep(3)
    # Health check (1 s) plus two timed-out reads (2 s each) and the
    # reconnect; without the timeouts this gap never ends.
    assert watch.max_gap < 12, outage.log.read_text()
    assert outage.heartbeat.stat().st_mtime > time.time() - 2

    outage.worker.send_signal(signal.SIGTERM)
    assert outage.exits_within(20), outage.log.read_text()
    assert not outage.heartbeat.exists()
