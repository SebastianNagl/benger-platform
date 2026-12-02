"""The provider-call deadline every worker task gets before its soft limit.

A provider call or retry that cannot finish before the task's soft time
limit only delays the failure until the hard limit kills the process, and
the job then has no record of what happened. ``worker_celery`` sets a
deadline for every task (``ai_services.call_deadline``) that the provider
clients read.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from ai_services import call_deadline  # noqa: E402


@pytest.mark.parametrize(
    "soft,budget",
    [(1800, 1770), (60, 30), (40, 20), (None, None), (0, None), (True, None), ("1800", None)],
)
def test_the_call_budget_leaves_the_job_time_to_record_its_outcome(soft, budget):
    assert call_deadline.seconds_before_soft_limit(soft) == budget


def test_no_deadline_outside_a_job():
    assert call_deadline.remaining_seconds() is None


def test_a_deadline_scope_counts_down_and_resets():
    with call_deadline.call_deadline(100):
        remaining = call_deadline.remaining_seconds()
        assert 99 < remaining <= 100
    assert call_deadline.remaining_seconds() is None


def _task(timelimit=None, soft=None):
    return SimpleNamespace(
        request=SimpleNamespace(timelimit=timelimit), soft_time_limit=soft
    )


def test_prerun_sets_the_deadline_from_the_tasks_soft_limit():
    from worker_celery import _reset_call_deadline, _set_call_deadline

    _set_call_deadline(task_id="d-1", task=_task(soft=1800))
    try:
        assert 1769 < call_deadline.remaining_seconds() <= 1770
    finally:
        _reset_call_deadline(task_id="d-1")
    assert call_deadline.remaining_seconds() is None


def test_prerun_prefers_the_limit_sent_with_the_call():
    from worker_celery import _reset_call_deadline, _set_call_deadline

    _set_call_deadline(task_id="d-2", task=_task(timelimit=(400, 300), soft=1800))
    try:
        assert 269 < call_deadline.remaining_seconds() <= 270
    finally:
        _reset_call_deadline(task_id="d-2")


def test_a_task_without_a_limit_gets_no_deadline():
    from worker_celery import _reset_call_deadline, _set_call_deadline, app

    # Celery's Settings routes attribute writes into its mapping, so
    # monkeypatch.setattr cannot undo them (pytest 9.2 restores the
    # instance __dict__ and calls delattr); save and restore by hand.
    saved = app.conf.task_soft_time_limit
    app.conf.task_soft_time_limit = None
    try:
        _set_call_deadline(task_id="d-3", task=_task())
        try:
            assert call_deadline.remaining_seconds() is None
        finally:
            _reset_call_deadline(task_id="d-3")
    finally:
        app.conf.task_soft_time_limit = saved


def test_the_retry_decorator_survives_a_reset_from_another_context():
    # Prod 2026-12-02: when the worker's time limit tore the event loop down
    # under a call, resetting the retry history raised "Token was created in
    # a different Context", which then stood in for the call's real outcome.
    import contextvars

    from ai_services.deepinfra_service import async_retry_with_exponential_backoff

    class _Yield:
        def __await__(self):
            yield

    @async_retry_with_exponential_backoff(max_retries=0)
    async def call():
        await _Yield()
        return "answer"

    coro = call()
    contextvars.copy_context().run(coro.send, None)  # history set here
    with pytest.raises(StopIteration) as done:
        contextvars.copy_context().run(coro.send, None)  # reset there
    assert done.value.value == "answer"
