"""The heartbeat file behind the worker container healthchecks.

The compose healthchecks (infra/docker-compose.yml, infra/docker-compose.test.yml)
run ``scripts/worker_healthcheck.sh``, which only reads the age of the file the
``LivenessHeartbeat`` consumer bootstep touches. These tests pin both halves:
the step registers on the worker app and keeps the file fresh only while it
runs, and the script accepts a fresh file and rejects a stale or missing one.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import worker_liveness

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "worker_healthcheck.sh"


@pytest.fixture
def heartbeat_file(tmp_path, monkeypatch):
    path = tmp_path / "heartbeat"
    monkeypatch.setattr(worker_liveness, "HEARTBEAT_FILE", str(path))
    return path


class _FakeTimer:
    def __init__(self):
        self.calls = []

    def call_repeatedly(self, secs, fun, args=(), kwargs=None):
        entry = _FakeTref(secs, fun, args)
        self.calls.append(entry)
        return entry


class _FakeTref:
    def __init__(self, secs, fun, args=()):
        self.secs = secs
        self.fun = fun
        self.args = args
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _FakeConsumer:
    def __init__(self):
        self.timer = _FakeTimer()
        self.steps = []


@pytest.mark.unit
def test_step_is_registered_on_the_worker_app():
    from worker_celery import app

    assert worker_liveness.LivenessHeartbeat in app.steps["consumer"]


@pytest.mark.unit
def test_boot_removes_a_stale_file_from_a_previous_process(heartbeat_file):
    heartbeat_file.write_text("")
    worker_liveness.LivenessHeartbeat(_FakeConsumer())
    assert not heartbeat_file.exists()


@pytest.mark.unit
def test_start_touches_at_once_and_schedules_the_heartbeat(heartbeat_file):
    consumer = _FakeConsumer()
    step = worker_liveness.LivenessHeartbeat(consumer)

    step.start(consumer)

    assert heartbeat_file.exists()
    [tref] = consumer.timer.calls
    assert tref.secs == worker_liveness.HEARTBEAT_INTERVAL_SECONDS
    assert tref.fun == step.tick
    assert tref.args == (consumer,)


@pytest.mark.unit
def test_tick_checks_the_broker_and_touches_the_file(heartbeat_file):
    consumer = _FakeConsumer()
    step = worker_liveness.LivenessHeartbeat(consumer)
    step.start(consumer)
    old = time.time() - 600
    os.utime(heartbeat_file, (old, old))
    checked = []
    step.watchdog.check = checked.append

    step.tick(consumer)

    assert checked == [consumer]
    assert heartbeat_file.stat().st_mtime > time.time() - 5


@pytest.mark.unit
def test_timer_callback_refreshes_the_mtime(heartbeat_file):
    heartbeat_file.write_text("")
    old = time.time() - 600
    os.utime(heartbeat_file, (old, old))

    worker_liveness.touch_heartbeat_file()

    assert heartbeat_file.stat().st_mtime > time.time() - 5


@pytest.mark.unit
def test_stop_cancels_the_timer_and_removes_the_file(heartbeat_file):
    consumer = _FakeConsumer()
    step = worker_liveness.LivenessHeartbeat(consumer)
    step.start(consumer)
    [tref] = consumer.timer.calls

    step.stop(consumer)

    assert tref.cancelled
    assert not heartbeat_file.exists()
    # The consumer calls both stop and shutdown on the way out.
    step.shutdown(consumer)


@pytest.mark.unit
def test_touch_never_raises_when_the_file_cannot_be_written(tmp_path, monkeypatch):
    monkeypatch.setattr(
        worker_liveness, "HEARTBEAT_FILE", str(tmp_path / "missing-dir" / "hb")
    )
    worker_liveness.touch_heartbeat_file()


def _run_check(path, *args):
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        env={**os.environ, "CELERY_HEARTBEAT_FILE": str(path)},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_healthcheck_script_accepts_a_fresh_file(tmp_path):
    path = tmp_path / "hb"
    path.write_text("")
    assert _run_check(path).returncode == 0


@pytest.mark.unit
def test_healthcheck_script_rejects_a_stale_file(tmp_path):
    # Written now and left to age rather than backdated: a backdated file can
    # predate PID 1 when the tests run in a freshly started container (as in
    # CI), and the script then rejects it for that reason instead of its age.
    path = tmp_path / "hb"
    path.write_text("")
    time.sleep(2.1)

    result = _run_check(path, "1")

    assert result.returncode == 1
    assert "old" in result.stderr
    # A longer limit passed as the first argument accepts the same file.
    assert _run_check(path, "60").returncode == 0


@pytest.mark.unit
def test_healthcheck_script_rejects_a_missing_file(tmp_path):
    result = _run_check(tmp_path / "absent")
    assert result.returncode == 1
    assert "no heartbeat file" in result.stderr


@pytest.mark.unit
def test_healthcheck_script_rejects_a_file_older_than_the_running_worker(tmp_path):
    """A crash restart keeps /tmp: the dead process's file must not count.

    PID 1 (the worker in a container, init here) started after the system
    booted (/proc/stat btime), so a file dated before that boot predates it.
    A limit wide enough to accept the file's age isolates that check.
    """
    with open("/proc/stat") as stat:
        boot = next(int(line.split()[1]) for line in stat if line.startswith("btime "))
    path = tmp_path / "hb"
    path.write_text("")
    os.utime(path, (boot - 3600, boot - 3600))
    wide_limit = str(int(time.time()) - boot + 7200)

    result = _run_check(path, wide_limit)

    assert result.returncode == 1
    assert "predates" in result.stderr


@pytest.mark.unit
def test_script_default_path_matches_the_module_default():
    env = {k: v for k, v in os.environ.items() if k != "CELERY_HEARTBEAT_FILE"}
    module_default = Path(
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import worker_liveness; print(worker_liveness.HEARTBEAT_FILE)",
            ],
            cwd=Path(worker_liveness.__file__).resolve().parent,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )

    def run_script():
        return subprocess.run(
            ["sh", str(SCRIPT)], env=env, capture_output=True, check=False
        )

    existed = module_default.exists()
    try:
        module_default.touch()
        assert run_script().returncode == 0
        module_default.unlink()
        assert run_script().returncode == 1
    finally:
        if existed:
            module_default.touch()
        else:
            module_default.unlink(missing_ok=True)


@pytest.mark.unit
def test_real_worker_keeps_the_file_fresh_and_removes_it_on_shutdown(
    tmp_path, monkeypatch
):
    """Run the step inside a real Celery worker on the in-memory broker."""
    from celery import Celery
    from celery.contrib.testing.worker import start_worker

    path = tmp_path / "hb"
    monkeypatch.setattr(worker_liveness, "HEARTBEAT_FILE", str(path))
    monkeypatch.setattr(worker_liveness, "HEARTBEAT_INTERVAL_SECONDS", 0.2)
    # Celery reads these over the URLs passed to the app.
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    monkeypatch.delenv("CELERY_RESULT_BACKEND", raising=False)

    app = Celery("liveness-test", broker="memory://", backend="cache+memory://")
    app.steps["consumer"].add(worker_liveness.LivenessHeartbeat)

    # shared=False keeps the task off the platform app's registry, whose
    # namespaces test_celery_queues.py checks.
    @app.task(name="liveness_test.noop", shared=False)
    def noop():
        return None

    with start_worker(app, pool="solo", perform_ping_check=False):
        deadline = time.time() + 10
        while not path.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert path.exists()
        first = path.stat().st_mtime_ns
        deadline = time.time() + 10
        while path.stat().st_mtime_ns == first and time.time() < deadline:
            time.sleep(0.05)
        assert path.stat().st_mtime_ns > first
        assert _run_check(path).returncode == 0

    assert not path.exists()


class _FakeSock:
    def __init__(self):
        self.shut = False

    def shutdown(self, how):
        self.shut = True


class _FakeRedisConn:
    def __init__(self, health_check_interval=10):
        self.health_check_interval = health_check_interval
        self.next_health_check = 100.0
        self._sock = _FakeSock()


class _FakeChannel:
    def __init__(self, conn=None):
        self._in_poll = conn


def _consumer_with(*channels):
    class _Cycle:
        _channels = set(channels)

    class _Transport:
        cycle = _Cycle()

    class _Conn:
        transport = _Transport()

    class _Consumer:
        connection = _Conn()

    return _Consumer()


@pytest.mark.unit
def test_watchdog_drops_a_brpop_the_broker_never_answers():
    conn = _FakeRedisConn()
    consumer = _consumer_with(_FakeChannel(conn))
    watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=30)

    watchdog.check(consumer, now=0)
    watchdog.check(consumer, now=29)
    assert not conn._sock.shut
    watchdog.check(consumer, now=30)
    assert conn._sock.shut


@pytest.mark.unit
def test_watchdog_leaves_a_connection_that_keeps_answering():
    conn = _FakeRedisConn()
    consumer = _consumer_with(_FakeChannel(conn))
    watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=30)

    for now in range(0, 120, 10):
        # Every BRPOP reply moves redis-py's health-check marker forward.
        conn.next_health_check += 10
        watchdog.check(consumer, now=now)
    assert not conn._sock.shut


@pytest.mark.unit
def test_watchdog_ignores_a_busy_pool_that_sends_no_brpop():
    # All prefork children busy (a long OCR task): kombu polls nothing.
    channel = _FakeChannel(None)
    consumer = _consumer_with(channel)
    watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=30)

    for now in range(0, 3600, 10):
        watchdog.check(consumer, now=now)
    # A BRPOP sent once a child is free starts a fresh wait.
    conn = _FakeRedisConn()
    channel._in_poll = conn
    watchdog.check(consumer, now=3600)
    watchdog.check(consumer, now=3620)
    assert not conn._sock.shut


@pytest.mark.unit
def test_watchdog_restarts_the_wait_on_a_new_connection():
    first = _FakeRedisConn()
    channel = _FakeChannel(first)
    consumer = _consumer_with(channel)
    watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=30)

    watchdog.check(consumer, now=0)
    second = _FakeRedisConn()
    channel._in_poll = second
    watchdog.check(consumer, now=20)
    watchdog.check(consumer, now=40)
    assert not second._sock.shut
    watchdog.check(consumer, now=50)
    assert second._sock.shut


@pytest.mark.unit
def test_watchdog_needs_the_health_check_marker():
    # Without health_check_interval redis-py never moves the marker, so the
    # watchdog cannot tell a live connection from a dead one and stays out.
    conn = _FakeRedisConn(health_check_interval=0)
    consumer = _consumer_with(_FakeChannel(conn))
    watchdog = worker_liveness.BrokerPollWatchdog(stall_seconds=30)

    watchdog.check(consumer, now=0)
    watchdog.check(consumer, now=600)
    assert not conn._sock.shut


@pytest.mark.unit
def test_watchdog_tolerates_a_consumer_without_a_connection():
    class _Bare:
        connection = None

    worker_liveness.BrokerPollWatchdog().check(_Bare())
