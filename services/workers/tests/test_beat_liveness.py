"""The heartbeat file behind the beat healthchecks.

The compose scheduler services and the chart's beat Deployment run
``scripts/beat_healthcheck.sh``, which only reads the age of the file
``beat_liveness.HeartbeatScheduler`` touches on every tick. These tests pin
both halves: the app runs beat with that scheduler and a bounded sleep, the
scheduler keeps the file fresh while beat's loop turns and removes it when
beat stops, and the script applies its age limit to beat's file.
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import beat_liveness

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "beat_healthcheck.sh"


@pytest.fixture
def beat_file(tmp_path, monkeypatch):
    path = tmp_path / "beat-heartbeat"
    monkeypatch.setattr(beat_liveness, "BEAT_HEARTBEAT_FILE", str(path))
    return path


def _memory_app():
    from celery import Celery

    return Celery("beat-liveness-test", broker="memory://", backend="cache+memory://")


@pytest.mark.unit
def test_the_worker_app_runs_beat_with_the_heartbeat_scheduler():
    from worker_celery import app

    assert app.conf.beat_scheduler == "beat_liveness:HeartbeatScheduler"
    assert (
        app.conf.beat_max_loop_interval == beat_liveness.BEAT_MAX_LOOP_INTERVAL_SECONDS
    )


@pytest.mark.unit
def test_scheduler_removes_a_stale_file_ticks_and_removes_it_on_close(
    beat_file, tmp_path
):
    beat_file.write_text("")
    old = time.time() - 600
    os.utime(beat_file, (old, old))

    scheduler = beat_liveness.HeartbeatScheduler(
        app=_memory_app(), schedule_filename=str(tmp_path / "schedule")
    )
    assert not beat_file.exists()

    scheduler.tick()
    assert beat_file.stat().st_mtime > time.time() - 5

    scheduler.close()
    assert not beat_file.exists()


@pytest.mark.unit
def test_real_beat_loop_keeps_the_file_fresh_and_removes_it_on_stop(
    beat_file, tmp_path
):
    """Run beat's own service loop (embedded, in a thread) with a short sleep."""
    from celery.beat import Service

    service = Service(
        _memory_app(),
        max_interval=0.2,
        schedule_filename=str(tmp_path / "schedule"),
        scheduler_cls=beat_liveness.HeartbeatScheduler,
    )
    thread = threading.Thread(target=service.start, kwargs={"embedded_process": True})
    thread.start()
    try:
        deadline = time.time() + 10
        while not beat_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert beat_file.exists()
        first = beat_file.stat().st_mtime_ns
        deadline = time.time() + 10
        while beat_file.stat().st_mtime_ns == first and time.time() < deadline:
            time.sleep(0.05)
        assert beat_file.stat().st_mtime_ns > first
    finally:
        service.stop()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert not beat_file.exists()


def _run_check(path, *args):
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        env={**os.environ, "CELERY_BEAT_HEARTBEAT_FILE": str(path)},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_healthcheck_script_accepts_a_fresh_file_and_rejects_a_stale_or_missing_one(
    tmp_path,
):
    path = tmp_path / "hb"
    path.write_text("")
    assert _run_check(path).returncode == 0
    # Written now and left to age rather than backdated, as in
    # test_worker_liveness.py: a backdated file can predate PID 1 in CI.
    time.sleep(2.1)
    stale = _run_check(path, "1")
    assert stale.returncode == 1
    assert "old" in stale.stderr

    missing = _run_check(tmp_path / "absent")
    assert missing.returncode == 1
    assert "no heartbeat file" in missing.stderr


@pytest.mark.unit
def test_script_without_an_override_reads_the_file_the_module_writes():
    """Unset CELERY_BEAT_HEARTBEAT_FILE: the script must check the same default
    path the scheduler writes, or beat is always reported unhealthy."""
    env = {k: v for k, v in os.environ.items() if k != "CELERY_BEAT_HEARTBEAT_FILE"}
    module_default = subprocess.run(
        [
            sys.executable,
            "-c",
            "import beat_liveness; print(beat_liveness.BEAT_HEARTBEAT_FILE)",
        ],
        cwd=Path(beat_liveness.__file__).resolve().parent,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    result = subprocess.run(
        ["sh", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    if os.path.exists(module_default):
        assert "no heartbeat file" not in result.stderr
    else:
        assert result.returncode == 1
        assert result.stderr.strip() == f"no heartbeat file at {module_default}"
