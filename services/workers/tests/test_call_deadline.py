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


def test_prerun_names_the_on_submit_deadline():
    from worker_celery import _reset_call_deadline, _set_call_deadline

    task = _task(soft=420)
    task.name = "tasks.run_single_sample_evaluation"
    _set_call_deadline(task_id="d-4", task=task)
    try:
        assert 389 < call_deadline.remaining_seconds() <= 390
        assert call_deadline.deadline_limit_name() == "the on-submit time limit"
    finally:
        _reset_call_deadline(task_id="d-4")
    assert call_deadline.deadline_limit_name() == "the job's time limit"


def test_other_tasks_name_the_jobs_time_limit():
    from worker_celery import _reset_call_deadline, _set_call_deadline

    task = _task(soft=1800)
    task.name = "tasks.evaluate_annotation_cell"
    _set_call_deadline(task_id="d-5", task=task)
    try:
        assert call_deadline.deadline_limit_name() == "the job's time limit"
    finally:
        _reset_call_deadline(task_id="d-5")


class TestTimeoutMessages:
    """What a timed-out call says, by the limit it hit."""

    def test_an_answer_cut_off_by_the_deadline_names_the_limit(self):
        with call_deadline.call_deadline(390, "the on-submit time limit"):
            _silence, total = call_deadline.stream_time_limits(300, "Custom model")
            message = call_deadline.stream_timeout_message(
                "Custom model", total, 300, total, True
            )
        assert message == (
            "Custom model call timed out: the call ran into the on-submit time limit "
            "(390 s) before the answer finished"
        )

    def test_without_a_deadline_the_answer_limit_is_named_as_before(self):
        _silence, total = call_deadline.stream_time_limits(300, "Custom model")
        assert total == call_deadline.MAX_STREAM_SECONDS
        assert call_deadline.stream_timeout_message("Custom model", total, 300, total, True) == (
            "Custom model call timed out: the answer did not finish within 1500 s"
        )

    def test_a_call_with_no_time_left_names_the_limit(self):
        with call_deadline.call_deadline(2, "the on-submit time limit"):
            with pytest.raises(call_deadline.CallTimeoutError) as raised:
                call_deadline.stream_time_limits(300, "Custom model")
        assert str(raised.value) == (
            "Custom model call timed out: no time left for another call before "
            "the on-submit time limit"
        )

    def test_silence_is_reported_as_silence(self):
        with call_deadline.call_deadline(390, "the on-submit time limit"):
            assert call_deadline.stream_timeout_message("Custom model", 300, 300, 389, True) == (
                "Custom model call timed out: the endpoint sent nothing for 300 s mid-answer"
            )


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


class TestSlowGradingDeadline:
    """A grading on submit by a slow model runs as ``SLOW_GRADING_TASK``:
    its judge calls are bounded by the model's own request timeout and the
    longest streamed answer, not by the quick lane's 390 s."""

    @staticmethod
    def _limits_under(task_name, model_timeout):
        import celery_queues
        from worker_celery import _reset_call_deadline, _set_call_deadline

        task = _task(soft=celery_queues.time_limits_for(task_name)[0])
        task.name = task_name
        _set_call_deadline(task_id=f"slow-{task_name}", task=task)
        try:
            return call_deadline.stream_time_limits(model_timeout, "Custom model")
        finally:
            _reset_call_deadline(task_id=f"slow-{task_name}")

    def test_the_quick_lane_cuts_a_slow_model_at_390_s(self):
        silence, total = self._limits_under("tasks.run_single_sample_evaluation", 900)
        assert 389 < total <= 390
        assert silence == total

    @pytest.mark.parametrize("model_timeout", [400, 900, call_deadline.MAX_REQUEST_TIMEOUT_SECONDS])
    def test_the_slow_lane_follows_the_models_own_timeout(self, model_timeout):
        import celery_queues

        silence, total = self._limits_under(celery_queues.SLOW_GRADING_TASK, model_timeout)
        assert silence == model_timeout
        assert total == call_deadline.MAX_STREAM_SECONDS

    def test_the_slow_lane_names_its_limit(self):
        import celery_queues
        from worker_celery import _reset_call_deadline, _set_call_deadline

        task = _task(soft=3300)
        task.name = celery_queues.SLOW_GRADING_TASK
        _set_call_deadline(task_id="slow-name", task=task)
        try:
            assert call_deadline.deadline_limit_name() == (
                "the time limit of a slow on-submit grading"
            )
        finally:
            _reset_call_deadline(task_id="slow-name")


@pytest.mark.parametrize(
    "error_type,message,expected",
    [
        ("timeout", None, True),
        (None, "Custom model call timed out: the endpoint sent nothing within 300 s", True),
        (None, "Read timeout on endpoint", True),
        ("rate_limit", "429 after a timeout", False),
        (None, "provider error 503", False),
        (None, None, False),
    ],
)
def test_a_recorded_timeout_is_recognised(error_type, message, expected):
    assert call_deadline.is_timeout_error(error_type, message) is expected


@pytest.mark.parametrize(
    "value,expected",
    [(None, 300), (900, 900), (5, 30), (99999, 1500), (True, 300), ("900", 300)],
)
def test_the_request_timeout_of_a_model_row(value, expected):
    """Moved next to the deadline so the dispatch reads it without the
    provider SDKs; the client module still exports it."""
    from ai_services import openai_compatible_service

    row = SimpleNamespace(request_timeout_seconds=value)
    assert call_deadline.custom_model_request_timeout(row) == expected
    assert openai_compatible_service.custom_model_request_timeout is (
        call_deadline.custom_model_request_timeout
    )
