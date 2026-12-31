"""The ``tasks.purge_project`` Celery wrapper around the shared purge runner.

The runner itself (batched deletes, job lifecycle) is tested against Postgres
in services/api/tests/integration/test_project_purge.py.
"""

import pytest

import celery_queues
import project_purge
import tasks


class _Session:
    closed = False
    rolled_back = False

    def close(self):
        self.closed = True

    def rollback(self):
        self.rolled_back = True


@pytest.fixture
def sent(monkeypatch):
    """The task names the wrapper queues (no broker in these tests)."""
    names = []
    monkeypatch.setattr(tasks.app, "send_task", lambda name, *a, **kw: names.append(name))
    return names


def test_runs_the_job_on_a_fresh_session_and_closes_it(monkeypatch, sent):
    session = _Session()
    calls = []
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        project_purge,
        "run_project_purge_job",
        lambda db, job_id: calls.append((db, job_id)) or {"status": "completed"},
    )
    assert tasks.purge_project.run("job-1") == {"status": "completed"}
    assert calls == [(session, "job-1")] and session.closed
    # The texts only the purged rows referenced are swept right after.
    assert sent == ["tasks.sweep_orphan_content_blobs"]


def test_a_sweep_the_broker_refuses_does_not_fail_the_purge(monkeypatch):
    def _refuse(name, *a, **kw):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.app, "send_task", _refuse)
    monkeypatch.setattr(tasks, "SessionLocal", _Session)
    monkeypatch.setattr(project_purge, "run_project_purge_job", lambda db, job_id: {"status": "completed"})
    assert tasks.purge_project.run("job-1") == {"status": "completed"}


def test_the_sweep_task_runs_on_a_fresh_session_and_closes_it(monkeypatch):
    import content_blobs

    session = _Session()
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(content_blobs, "sweep_orphans", lambda db: 3 if db is session else -1)
    assert tasks.sweep_orphan_content_blobs.run() == {"deleted": 3}
    assert session.closed and not session.rolled_back
    assert celery_queues.queue_for("tasks.sweep_orphan_content_blobs") == celery_queues.MAINTENANCE


def test_a_failed_sweep_rolls_back_and_raises(monkeypatch):
    import content_blobs

    session = _Session()
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)

    def _boom(db):
        raise RuntimeError("db gone")

    monkeypatch.setattr(content_blobs, "sweep_orphans", _boom)
    with pytest.raises(RuntimeError):
        tasks.sweep_orphan_content_blobs.run()
    assert session.rolled_back and session.closed


def test_the_sweep_runs_daily_from_beat():
    from worker_celery import app

    entry = app.conf.beat_schedule["sweep-orphan-content-blobs"]
    assert entry["task"] == "tasks.sweep_orphan_content_blobs"
    assert entry["schedule"].hour == {4} and entry["schedule"].minute == {5}


def test_closes_the_session_when_the_runner_raises(monkeypatch, sent):
    session = _Session()
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)

    def _boom(db, job_id):
        raise RuntimeError("db gone")

    monkeypatch.setattr(project_purge, "run_project_purge_job", _boom)
    with pytest.raises(RuntimeError):
        tasks.purge_project.run("job-1")
    assert session.closed


def test_purge_runs_on_the_bulk_queue_and_ends_before_its_redelivery():
    """acks_late redelivers a message once the broker's visibility timeout
    (7200 s) has passed, so a purge still running by then would get a second
    copy started beside it."""
    from worker_celery import app

    assert celery_queues.queue_for("tasks.purge_project") == celery_queues.BULK
    visibility_timeout = app.conf.broker_transport_options["visibility_timeout"]
    assert visibility_timeout == 7200
    task = app.tasks["tasks.purge_project"]
    assert task.soft_time_limit is not None and task.time_limit is not None
    assert task.soft_time_limit < task.time_limit < visibility_timeout


def test_the_move_task_moves_inline_texts_on_a_fresh_session_within_its_budget(monkeypatch):
    import content_blobs

    session = _Session()
    calls = []
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        content_blobs,
        "move_inline_texts",
        lambda db, budget_seconds: calls.append((db, budget_seconds))
        or {"task_evaluations": 4, "generations": 1},
    )
    assert tasks.move_inline_content_texts.run() == {
        "moved": {"task_evaluations": 4, "generations": 1}
    }
    assert calls == [(session, tasks.MOVE_INLINE_TEXTS_BUDGET_SECONDS)] and session.closed
    soft, _hard = celery_queues.time_limits_for("tasks.move_inline_content_texts")
    assert celery_queues.queue_for("tasks.move_inline_content_texts") == celery_queues.MAINTENANCE
    assert tasks.MOVE_INLINE_TEXTS_BUDGET_SECONDS < soft


def test_a_failed_move_rolls_back_and_raises(monkeypatch):
    import content_blobs

    session = _Session()
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)

    def _boom(db, budget_seconds):
        raise RuntimeError("db gone")

    monkeypatch.setattr(content_blobs, "move_inline_texts", _boom)
    with pytest.raises(RuntimeError):
        tasks.move_inline_content_texts.run()
    assert session.rolled_back and session.closed


def test_the_move_runs_every_ten_minutes_from_beat():
    from worker_celery import app

    entry = app.conf.beat_schedule["move-inline-content-texts"]
    assert entry["task"] == "tasks.move_inline_content_texts"
    assert entry["schedule"].minute == set(range(0, 60, 10))
