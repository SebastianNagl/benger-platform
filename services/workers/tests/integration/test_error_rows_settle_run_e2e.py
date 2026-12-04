"""A run whose samples all ended in error rows is failed, not completed.

Gießen re-run on prod (evaluation run 49a1118f): the Qwen judge's only
answer was cut off at its output budget, the cell wrote an error row
(error_type ``truncated``, no score) and the run still finished as
``completed`` with ``samples_evaluated`` 1, because the chord callback
counted every row except an ``ungradeable`` one as a grading.

Drives the real ``finalize_evaluation_run`` against the test Postgres.
"""

import uuid

import pytest

import tasks
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]

TRUNCATED = (
    "judge response was truncated before the JSON completed "
    "(finish_reason=length at max_tokens 32000); raise metric_parameters.max_tokens "
    "for this metric"
)


def _judge_run(db_conn, run_id):
    jr = EvaluationJudgeRun(
        id=str(uuid.uuid4()),
        evaluation_id=run_id,
        judge_model_id="judge-model",
        run_index=0,
        status="running",
    )
    db_conn.add(jr)
    db_conn.commit()
    return jr


def _row(db_conn, run_id, jr_id, task_id, *, error=None, passed=False, error_type="truncated"):
    metrics = (
        {"llm_judge_rubric": {"value": None, "error": error}}
        if error
        else {"llm_judge_rubric": {"value": 0.5}}
    )
    db_conn.add(
        TaskEvaluation(
            id=str(uuid.uuid4()),
            evaluation_id=run_id,
            judge_run_id=jr_id,
            task_id=task_id,
            # One cell per task: the cell key has no task id.
            field_name=f"cfg|loesung|musterloesung|{task_id}",
            evaluation_config_id="cfg",
            answer_type="text",
            ground_truth="",
            prediction="",
            metrics=metrics,
            passed=passed,
            error_message=error,
            error_type=error_type if error else None,
            truncated=bool(error) and error_type == "truncated",
        )
    )
    db_conn.commit()


def _scenario(db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=1):
    user = make_user()
    project = make_project(created_by=user.id)
    task_ids = [make_task(project.id, {"x": i}, created_by=user.id).id for i in range(tasks_n)]
    run = make_evaluation_run(project.id, user.id, status="running")
    return run, _judge_run(db_conn, run.id), task_ids


def _finalize(db_conn, run):
    tasks.finalize_evaluation_run.apply(args=[[], run.id]).get()
    db_conn.expire_all()
    return db_conn.query(EvaluationRun).filter(EvaluationRun.id == run.id).one()


def test_run_whose_only_row_is_an_error_row_is_failed_with_its_reason(
    db_conn, make_user, make_project, make_task, make_evaluation_run,
):
    run, jr, (task_id,) = _scenario(db_conn, make_user, make_project, make_task, make_evaluation_run)
    _row(db_conn, run.id, jr.id, task_id, error=TRUNCATED)

    finished = _finalize(db_conn, run)

    assert finished.status == "failed"
    assert TRUNCATED in finished.error_message
    assert finished.eval_metadata["samples_errored"] == 1
    child = db_conn.query(EvaluationJudgeRun).filter(EvaluationJudgeRun.id == jr.id).one()
    assert child.status == "failed"
    assert child.error_message == TRUNCATED
    assert child.samples_evaluated == 1


def test_run_with_one_graded_and_one_error_row_is_completed(
    db_conn, make_user, make_project, make_task, make_evaluation_run,
):
    run, jr, (a, b) = _scenario(
        db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=2
    )
    _row(db_conn, run.id, jr.id, a)
    _row(db_conn, run.id, jr.id, b, error=TRUNCATED)

    finished = _finalize(db_conn, run)

    assert finished.status == "completed"
    assert finished.error_message is None
    assert finished.eval_metadata["samples_errored"] == 1
    child = db_conn.query(EvaluationJudgeRun).filter(EvaluationJudgeRun.id == jr.id).one()
    assert child.status == "completed"
    assert child.samples_evaluated == 2


def test_graded_rows_below_the_pass_threshold_are_not_counted_as_errors(
    db_conn, make_user, make_project, make_task, make_evaluation_run,
):
    run, jr, (a, b) = _scenario(
        db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=2
    )
    _row(db_conn, run.id, jr.id, a)
    _row(db_conn, run.id, jr.id, b)
    run.eval_metadata = {**(run.eval_metadata or {}), "samples_failed": 2}
    db_conn.commit()

    finished = _finalize(db_conn, run)

    assert finished.status == "completed"
    assert finished.eval_metadata["samples_failed"] == 2
    assert finished.eval_metadata["samples_errored"] == 0


def test_error_rows_stay_out_of_the_failed_count_and_the_pass_rate(
    db_conn, make_user, make_project, make_task, make_evaluation_run, monkeypatch,
):
    # The sub-tasks bump samples_failed for every row that did not pass,
    # an error row included: here one passed, one failed, one cut off.
    run, jr, (a, b, c) = _scenario(
        db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=3
    )
    _row(db_conn, run.id, jr.id, a, passed=True)
    _row(db_conn, run.id, jr.id, b)
    _row(db_conn, run.id, jr.id, c, error=TRUNCATED)
    run.samples_evaluated = 3
    run.eval_metadata = {
        **(run.eval_metadata or {}),
        "samples_passed": 1,
        "samples_failed": 2,
    }
    db_conn.commit()
    messages = []

    class _Notifications:
        @staticmethod
        def create_notification(*, message, data, **kwargs):
            messages.append((message, data))
            return []

    monkeypatch.setattr(tasks, "HAS_NOTIFICATION_SERVICE", True)
    monkeypatch.setattr(tasks, "NotificationService", _Notifications)

    finished = _finalize(db_conn, run)

    assert finished.status == "completed"
    meta = finished.eval_metadata
    assert (meta["samples_passed"], meta["samples_failed_graded"], meta["samples_errored"]) == (1, 1, 1)
    # Over the two graded rows, not the three samples.
    assert meta["pass_rate"] == 0.5
    # The completion notice to the run's starter says the same.
    (message, data), = [(m, d) for m, d in messages if m.startswith("Evaluation completed")]
    assert message == (
        "Evaluation completed: 3 samples evaluated, pass rate 50.0%, "
        "1 not graded (error)"
    )
    assert data["pass_rate"] == 0.5
    assert data["samples_errored"] == 1
    # What the stored text in the recipient's language is filled from
    # (shared/notification_texts.py).
    assert data["pass_rate_percent"] == "50"
    assert data["project_title"]


TIMED_OUT = "judge call timed out after 600s"


def test_a_retry_that_regrades_error_rows_counts_each_grade_once(
    db_conn, make_user, make_project, make_task, make_evaluation_run, monkeypatch,
):
    # Both judge calls time out: the sub-tasks counted two failed samples.
    run, jr, (a, b) = _scenario(
        db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=2
    )
    for task_id in (a, b):
        _row(db_conn, run.id, jr.id, task_id, error=TIMED_OUT, error_type="timeout")
    run.samples_evaluated = 2
    run.eval_metadata = {
        **(run.eval_metadata or {}),
        "samples_passed": 0,
        "samples_failed": 2,
    }
    db_conn.commit()
    assert _finalize(db_conn, run).status == "failed"

    # Retry puts the failed run back to pending and regrades both cells into the same run and judge run, through the
    # sub-tasks' own upsert and counter bump: cell a passes, cell b fails.
    regraded = [
        {
            "id": str(uuid.uuid4()),
            "evaluation_id": run.id,
            "judge_run_id": jr.id,
            "task_id": task_id,
            "field_name": f"cfg|loesung|musterloesung|{task_id}",
            "evaluation_config_id": "cfg",
            "answer_type": "text",
            "ground_truth": "",
            "prediction": "",
            "metrics": {"llm_judge_rubric": {"value": score}},
            "passed": passed,
        }
        for task_id, score, passed in ((a, 0.9, True), (b, 0.1, False))
    ]
    run.status, run.error_message, run.completed_at = "pending", None, None
    db_conn.commit()
    added, passed, failed, _ = tasks._bulk_upsert_task_evaluations(db_conn, regraded)
    tasks._bump_evaluation_counters(
        db_conn, evaluation_id=run.id,
        samples_evaluated=added, samples_passed=passed, samples_failed=failed,
    )
    db_conn.commit()
    messages = []

    class _Notifications:
        @staticmethod
        def create_notification(*, message, data, **kwargs):
            messages.append((message, data))
            return []

    monkeypatch.setattr(tasks, "HAS_NOTIFICATION_SERVICE", True)
    monkeypatch.setattr(tasks, "NotificationService", _Notifications)

    finished = _finalize(db_conn, run)

    assert finished.status == "completed"
    meta = finished.eval_metadata
    # One cell passed, one failed, none errored: 50 %.
    assert meta["samples_passed"] == 1
    assert meta["samples_failed_graded"] == 1
    assert meta["samples_errored"] == 0
    assert meta["pass_rate"] == 0.5
    (message, data), = [(m, d) for m, d in messages if m.startswith("Evaluation completed")]
    assert message == "Evaluation completed: 2 samples evaluated, pass rate 50.0%"
    assert data["pass_rate"] == 0.5


def _complete_immediate(db_conn, run, monkeypatch, *, graded=True):
    notified = []

    class _Notifications:
        @staticmethod
        def create_notification(*, user_ids, **kwargs):
            notified.append(list(user_ids))
            return []

    monkeypatch.setattr(tasks, "HAS_NOTIFICATION_SERVICE", True)
    monkeypatch.setattr(tasks, "NotificationService", _Notifications)
    tasks._complete_immediate_run(
        db_conn, run.id, [], graded=graded, skipped_configs=[], annotation_id=None
    )
    db_conn.expire_all()
    return db_conn.query(EvaluationRun).filter(EvaluationRun.id == run.id).one(), notified


def test_grading_on_submit_whose_only_row_is_an_error_row_is_failed(
    db_conn, make_user, make_project, make_task, make_evaluation_run, monkeypatch,
):
    run, jr, (task_id,) = _scenario(db_conn, make_user, make_project, make_task, make_evaluation_run)
    _row(db_conn, run.id, jr.id, task_id, error=TRUNCATED)

    finished, notified = _complete_immediate(db_conn, run, monkeypatch)

    assert finished.status == "failed"
    assert TRUNCATED in finished.error_message
    assert finished.eval_metadata["samples_errored"] == 1
    # A failed grading on submit notifies nobody, like its timeout path.
    assert notified == []
    child = db_conn.query(EvaluationJudgeRun).filter(EvaluationJudgeRun.id == jr.id).one()
    assert child.status == "failed"


def test_grading_on_submit_with_one_graded_and_one_error_row_is_completed(
    db_conn, make_user, make_project, make_task, make_evaluation_run, monkeypatch,
):
    run, jr, (a, b) = _scenario(
        db_conn, make_user, make_project, make_task, make_evaluation_run, tasks_n=2
    )
    _row(db_conn, run.id, jr.id, a)
    _row(db_conn, run.id, jr.id, b, error=TRUNCATED)

    finished, notified = _complete_immediate(db_conn, run, monkeypatch)

    assert finished.status == "completed"
    assert finished.error_message is None
    assert finished.samples_evaluated == 2
    assert finished.eval_metadata["samples_errored"] == 1
    assert notified == []


def test_grading_on_submit_with_nothing_to_grade_stays_completed(
    db_conn, make_user, make_project, make_task, make_evaluation_run, monkeypatch,
):
    run, _jr, _tasks = _scenario(db_conn, make_user, make_project, make_task, make_evaluation_run)

    finished, notified = _complete_immediate(db_conn, run, monkeypatch, graded=False)

    assert finished.status == "completed"
    assert "nothing_to_grade" in finished.eval_metadata
    assert "samples_errored" not in finished.eval_metadata
    assert notified == []
