"""A grading on submit whose judge hangs ends, instead of staying ``running``.

``run_single_sample_evaluation`` runs its config jobs on threads
(``tasks._run_immediate_jobs_in_threads``). In production, Bewertungsbogen
gradings on a custom judge endpoint stayed ``running`` for hours until someone
cancelled them: the jobs' threads did not see the task's provider-call
deadline, so a call ran past the 420 s soft limit, and the soft limit's
``SoftTimeLimitExceeded`` was then logged as a job crash while the task waited
for the hanging thread until the hard kill ended the process with nothing
recorded.

The soft limit is delivered here the way billiard delivers it: a signal whose
handler raises ``SoftTimeLimitExceeded`` in the thread that waits for the jobs.
The harness (fake session, fake extended package) is the one of
test_tasks_grading_policy_hooks.py.
"""

import importlib.util
import os
import signal
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded

workers_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if workers_root not in sys.path:
    sys.path.insert(0, workers_root)

import tasks as tasks_module  # noqa: E402
from ai_services import call_deadline  # noqa: E402


def _harness():
    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "test_tasks_grading_policy_hooks.py"
    )
    spec = importlib.util.spec_from_file_location("_immediate_threads_harness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_task(harness, db, job):
    with patch.dict(sys.modules, harness._fake_extended()), patch.object(
        tasks_module, "SessionLocal", MagicMock(return_value=db)
    ), patch.object(tasks_module, "_run_immediate_config_job", side_effect=job):
        return tasks_module.run_single_sample_evaluation.run(
            evaluation_record_id="eval-hang-1",
            project_id="p1",
            task_id="t1",
            annotation_id="a1",
            evaluation_configs=harness._configs(),
            annotation_results={"loesung": "meine lösung"},
            task_data={"musterloesung": "referenz"},
            organization_id=None,
            user_id="u1",
        )


@pytest.fixture
def soft_limit_after():
    """Deliver the soft time limit to this thread after ``seconds``, as
    billiard's ``soft_timeout_sighandler`` does (SIGUSR1)."""

    def _raise(signum, frame):
        raise SoftTimeLimitExceeded()

    previous = signal.signal(signal.SIGUSR1, _raise)
    timers = []

    def arm(seconds):
        timer = threading.Timer(seconds, os.kill, args=(os.getpid(), signal.SIGUSR1))
        timer.start()
        timers.append(timer)

    yield arm
    for timer in timers:
        timer.cancel()
    signal.signal(signal.SIGUSR1, previous)


class TestHangingJudge:
    def test_soft_limit_fails_the_run_without_waiting_for_the_hanging_job(
        self, soft_limit_after
    ):
        harness = _harness()
        db = harness._fresh_db()
        failed = []
        release = threading.Event()

        def hanging_job(**kwargs):
            # The limit fires while the task waits for this job.
            soft_limit_after(0.3)
            release.wait(30)
            return {"status": "completed"}

        started = time.monotonic()
        try:
            with patch.object(
                tasks_module,
                "_mark_immediate_run_failed",
                side_effect=lambda db, run_id, message: failed.append((run_id, message)),
            ):
                result = _run_task(harness, db, hanging_job)
            elapsed = time.monotonic() - started
        finally:
            release.set()

        # Before the fix the soft limit was logged as a job crash and the task
        # sat in the pool's shutdown until the job returned (here 30 s; in
        # production the hard kill came first).
        assert elapsed < 10
        assert result == {"status": "error", "message": "Evaluation timed out"}
        assert failed == [("eval-hang-1", "Evaluation timed out")]

    def test_jobs_see_the_task_deadline(self):
        harness = _harness()
        db = harness._fresh_db()
        seen = []

        def job(**kwargs):
            seen.append(call_deadline.remaining_seconds())
            return {"status": "completed", "metric": kwargs["job"]["metric_type"], "score": 1.0}

        # worker_celery's task_prerun sets this deadline for every task.
        with call_deadline.call_deadline(390):
            result = _run_task(harness, db, job)

        assert result["status"] == "completed"
        assert len(seen) == 1
        assert seen[0] is not None and 0 < seen[0] <= 390


class TestRunImmediateJobsInThreads:
    def test_results_keep_job_order_and_a_crash_becomes_an_error_result(self):
        def job(*, job, **kwargs):
            if job["n"] == 1:
                raise RuntimeError("judge exploded")
            time.sleep(0.05 * (3 - job["n"]))
            return {"status": "completed", "n": job["n"]}

        with patch.object(tasks_module, "_run_immediate_config_job", side_effect=job):
            results = tasks_module._run_immediate_jobs_in_threads(
                [{"n": 0}, {"n": 1}, {"n": 2}], dispatch_eval_id="e1"
            )

        assert results == [
            {"status": "completed", "n": 0},
            {"status": "error", "error": "judge exploded"},
            {"status": "completed", "n": 2},
        ]
