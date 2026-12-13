"""A batch run whose orchestrator process is killed does not stay running.

Reproduces the Qwen4 ZJS Fälle MoverScore run of 2026-12-12: the worker
process running ``run_evaluation`` was OOM-killed while it built the
MoverScore corpus. SIGKILL runs no exception handler or ``finally`` block, and
the orchestrator message was already acknowledged, so the run stayed
``running`` with nothing left to finish it. Here a forked process runs the
REAL orchestrator against the test database and SIGKILLs itself at that same
point; the beat reaper must then fail the run once the orchestrator's lease
has passed, and only then.
"""

import multiprocessing
import os
import signal
from datetime import datetime, timedelta

import database
import pytest
import tasks
from models import EvaluationJudgeRun, EvaluationRun
from orphaned_evaluation_runs import ERROR_MESSAGE, STARTED_KEY, lease
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.attributes import flag_modified

pytestmark = [pytest.mark.integration, pytest.mark.database]

MOVERSCORE = {
    "id": "mover",
    "metric": "moverscore",
    "prediction_fields": ["__all_model__"],
    "reference_fields": ["task.solution"],
    "metric_parameters": {},
    "enabled": True,
}


def _orchestrate_and_die(run_id, project_id):
    """Child process: the real orchestrator, killed like the OOM killer
    kills it, while it builds the MoverScore corpus."""
    from evaluation import moverscore_corpus

    database.engine.dispose(close=False)

    def oom_kill(*_args, **_kwargs):
        os.kill(os.getpid(), signal.SIGKILL)

    moverscore_corpus.prepare_run_corpora = oom_kill
    tasks.run_evaluation(
        evaluation_id=run_id, project_id=project_id, evaluation_configs=[MOVERSCORE]
    )
    os._exit(0)  # pragma: no cover - only if the kill did not happen


EXACT_MATCH = {
    "id": "exact",
    "metric": "exact_match",
    "prediction_fields": ["__all_model__"],
    "reference_fields": ["task.solution"],
    "metric_parameters": {},
    "enabled": True,
}


def _orchestrate_and_die_at_dispatch(run_id, project_id):
    """Child process: the real orchestrator, killed once it has built the
    cell signatures and before the chord is published."""
    import celery

    database.engine.dispose(close=False)

    def oom_kill(header, *_args, **_kwargs):
        if not list(header):
            os._exit(3)
        os.kill(os.getpid(), signal.SIGKILL)

    celery.chord = oom_kill
    tasks.run_evaluation(
        evaluation_id=run_id, project_id=project_id, evaluation_configs=[EXACT_MATCH]
    )
    os._exit(0)  # pragma: no cover - only if the kill did not happen


def _stored_run(make_user, make_llm_model, make_project, make_task,
                make_generation, make_evaluation_run):
    user = make_user()
    model = make_llm_model(provider="OpenAI")
    project = make_project(created_by=user.id)
    for index in range(2):
        task = make_task(
            project.id, {"solution": f"Der Anspruch besteht {index}."}, created_by=user.id
        )
        make_generation(
            project.id, task.id, model.id, user.id,
            response_content=f"Der Anspruch ist gegeben {index}.",
        )
    return make_evaluation_run(project.id, user.id, model_id="moverscore-run"), project


def _killed_run(db_conn, make_user, make_llm_model, make_project, make_task,
                make_generation, make_evaluation_run, target=_orchestrate_and_die):
    run, project = _stored_run(
        make_user, make_llm_model, make_project, make_task,
        make_generation, make_evaluation_run,
    )
    child = multiprocessing.get_context("fork").Process(
        target=target, args=(run.id, project.id)
    )
    child.start()
    child.join(120)
    assert child.exitcode == -signal.SIGKILL
    db_conn.expire_all()
    return db_conn.get(EvaluationRun, run.id)


def _age(db_conn, run, delta):
    """Move the run's orchestrator start ``delta`` into the past."""
    meta = dict(run.eval_metadata)
    meta[STARTED_KEY] = (datetime.fromisoformat(meta[STARTED_KEY]) - delta).isoformat()
    run.eval_metadata = meta
    flag_modified(run, "eval_metadata")
    db_conn.commit()


def test_killed_orchestrator_run_is_failed_once_its_lease_passes(
    db_conn, make_user, make_llm_model, make_project, make_task,
    make_generation, make_evaluation_run,
):
    run = _killed_run(
        db_conn, make_user, make_llm_model, make_project, make_task,
        make_generation, make_evaluation_run,
    )
    # The bug: the killed orchestrator left the run running, undispatched.
    assert run.status == "running"
    assert STARTED_KEY in run.eval_metadata
    assert "dispatched_at" not in run.eval_metadata

    # Inside the lease the orchestrator might still be alive: left alone.
    assert run.id not in tasks.reap_orphaned_evaluation_runs()["failed"]
    db_conn.expire_all()
    assert run.status == "running"

    _age(db_conn, run, lease() + timedelta(minutes=1))
    assert run.id in tasks.reap_orphaned_evaluation_runs()["failed"]
    db_conn.expire_all()
    assert run.status == "failed"
    assert run.error_message == ERROR_MESSAGE
    assert run.completed_at is not None
    assert all(
        judge_run.status != "running"
        for judge_run in db_conn.query(EvaluationJudgeRun).filter(
            EvaluationJudgeRun.evaluation_id == run.id
        )
    )

    # Idempotent: a reaped run is not touched again.
    assert run.id not in tasks.reap_orphaned_evaluation_runs()["failed"]


def test_dispatched_and_legacy_runs_are_left_alone(
    db_conn, make_user, make_llm_model, make_project, make_task,
    make_generation, make_evaluation_run,
):
    run = _killed_run(
        db_conn, make_user, make_llm_model, make_project, make_task,
        make_generation, make_evaluation_run,
    )
    _age(db_conn, run, lease() + timedelta(minutes=1))
    # Dispatched after its start: the acks_late chord owns the run now.
    meta = dict(run.eval_metadata)
    meta["dispatched_at"] = (
        datetime.fromisoformat(meta[STARTED_KEY]) + timedelta(seconds=5)
    ).isoformat()
    run.eval_metadata = meta
    flag_modified(run, "eval_metadata")
    db_conn.commit()
    assert run.id not in tasks.reap_orphaned_evaluation_runs()["failed"]

    # Set running by a release that did not stamp the start: no lease known.
    meta.pop(STARTED_KEY)
    meta.pop("dispatched_at")
    run.eval_metadata = meta
    flag_modified(run, "eval_metadata")
    db_conn.commit()
    assert run.id not in tasks.reap_orphaned_evaluation_runs()["failed"]
    db_conn.expire_all()
    assert run.status == "running"


def test_run_killed_before_its_chord_is_published_is_failed_once_its_lease_passes(
    db_conn, make_user, make_llm_model, make_project, make_task,
    make_generation, make_evaluation_run,
):
    run = _killed_run(
        db_conn, make_user, make_llm_model, make_project, make_task,
        make_generation, make_evaluation_run, target=_orchestrate_and_die_at_dispatch,
    )
    # The plan was saved, but no chord exists: the run counts as undispatched.
    assert run.status == "running"
    assert run.eval_metadata["cells_dispatched"] == 2
    assert "dispatched_at" not in run.eval_metadata

    assert run.id not in tasks.reap_orphaned_evaluation_runs()["failed"]
    _age(db_conn, run, lease() + timedelta(minutes=1))
    assert run.id in tasks.reap_orphaned_evaluation_runs()["failed"]
    db_conn.expire_all()
    assert run.status == "failed"
    assert run.error_message == ERROR_MESSAGE


@pytest.mark.parametrize("failing_stamps", [1, tasks.DISPATCH_STAMP_ATTEMPTS])
def test_database_error_on_the_dispatch_stamp_does_not_fail_a_dispatched_run(
    failing_stamps, db_conn, monkeypatch, make_user, make_llm_model, make_project,
    make_task, make_generation, make_evaluation_run,
):
    """Once the chord is published its cells are live: a database error while
    the orchestrator stores ``dispatched_at`` must not fail the run."""
    import celery

    run, project = _stored_run(
        make_user, make_llm_model, make_project, make_task,
        make_generation, make_evaluation_run,
    )
    published = []
    notified = []
    failures = {"left": 0, "plain_select": 0}

    class _Result:
        id = "chord-id"

    def fake_chord(header):
        published.append(len(list(header)))
        failures["left"] = failing_stamps
        failures["plain_select"] = 1
        return lambda _callback: _Result()

    def lock_timeout(_conn, _cursor, statement, *_args):
        if "evaluation_runs" not in statement:
            return
        if failures["left"] and "FOR UPDATE" in statement:
            failures["left"] -= 1
            raise OperationalError(statement, {}, Exception("lock timeout"))
        if (
            failures["plain_select"]
            and statement.lstrip().upper().startswith("SELECT")
            and "FOR UPDATE" not in statement
        ):
            failures["plain_select"] -= 1
            raise OperationalError(statement, {}, Exception("connection lost"))

    monkeypatch.setattr(celery, "chord", fake_chord)
    monkeypatch.setattr(
        tasks, "_notify_evaluation_failed", lambda *a, **k: notified.append(a)
    )
    event.listen(database.engine, "before_cursor_execute", lock_timeout)
    try:
        result = tasks.run_evaluation(
            evaluation_id=run.id, project_id=project.id, evaluation_configs=[EXACT_MATCH]
        )
    finally:
        event.remove(database.engine, "before_cursor_execute", lock_timeout)

    assert published == [2]
    assert failures["left"] == 0
    assert result["status"] == "dispatched"
    assert notified == []
    db_conn.expire_all()
    run = db_conn.get(EvaluationRun, run.id)
    assert run.status == "running"
    stored = failing_stamps < tasks.DISPATCH_STAMP_ATTEMPTS
    assert ("dispatched_at" in run.eval_metadata) is stored
