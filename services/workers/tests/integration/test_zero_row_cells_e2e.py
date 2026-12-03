"""An evaluation that grades nothing says why (Uni Giessen run, 2026-12-02).

A manual run with a custom judge model finished in about three seconds with
no row, no log line and no reason: the run turned ``failed`` with "all
judge_runs failed" and its judge run with "no rows produced". Cause: the
student's answer had been graded on submit by two immediate evaluations that
failed for want of a key (a terminal error row each, written with the bare
field name ``loesung`` and the config id). The planner rebuilt the skip keys of
those rows as ``cfg|loesung|ref`` while the cell normalizes its skip set to
``cfg|human:loesung|ref``: the plan kept the cell, and the cell skipped every
field pair as already graded.

Pinned here, on the real Celery pipeline against the real test Postgres:

* the manual run after such a row now grades the answer, and a provider's
  HTTP 400 (context length, answered by a local OpenAI-compatible stub of
  the custom model) is written to the row with the provider's message;
* a row that is scored (or fails for good) still counts as graded, under
  the bare name too;
* a cell that writes nothing records why (log, run metadata); a run whose
  judge run has no rows names that reason on the judge run, the run and the
  failure notification;
* a task without the reference field gets an error row that says so and its
  run ends failed with that reason; once the field exists, the next
  missing-only run grades the answer.
"""

import logging
import uuid

import pytest
from mock_chat_server import mock_chat_server
from models import EvaluationJudgeRun, EvaluationRun, LLMModel, TaskEvaluation

import eval_field_classification
import tasks

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIG_ID = "structured-rubric-judge"
FIELD_KEY = f"{CONFIG_ID}|human:loesung|task.musterloesung"
NO_KEY_ERROR = "No AI service available for LLM judge (openai)"
CONTEXT_ERROR = (
    "This model's maximum context length is 32768 tokens. However, you requested "
    "57412 tokens (25412 in the messages, 32000 in the completion)."
)


@pytest.fixture(autouse=True)
def answers_are_human_fields(monkeypatch):
    """The extended package grades a bare field name as the student's answer;
    register the same rule for the metric these tests use."""
    monkeypatch.setitem(
        eval_field_classification._RULES,
        "llm_judge_correctness",
        eval_field_classification.unprefixed_is_human,
    )


@pytest.fixture()
def custom_judge(db_conn, cleanup, monkeypatch):
    """A custom (BYOM) judge model of ``owner`` answering from ``server``."""
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")

    def _make(server, owner, requires_api_key=False):
        model = LLMModel(
            id=f"custom-{uuid.uuid4()}",
            name="Stub judge",
            provider="Custom",
            model_type="chat",
            capabilities=["text_generation"],
            is_official=False,
            is_private=True,
            created_by=owner.id,
            base_url=server.base_url,
            endpoint_model_name="stub/judge",
            requires_api_key=requires_api_key,
        )
        db_conn.add(model)
        db_conn.commit()
        cleanup.model_ids.append(model.id)
        return model

    return _make


def _config(model_id, prediction_field="loesung"):
    return {
        "id": CONFIG_ID,
        "metric": "llm_judge_correctness",
        "enabled": True,
        "prediction_fields": [prediction_field],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {
            "judges": [{"judge_model_id": model_id, "runs": 1}],
            "max_tokens": 32000,
            "temperature": 0,
            "score_scale": "0-1",
            "custom_prompt_template": "{ground_truth}\n{prediction}",
        },
    }


@pytest.fixture()
def answered_task(db_conn, make_user, make_project, make_task, make_annotation):
    user = make_user()
    project = make_project(created_by=user.id)
    task = make_task(project.id, {"musterloesung": "Die Klage ist zulässig."}, created_by=user.id)
    annotation = make_annotation(
        project.id, task.id, completed_by=user.id,
        result=[{"from_name": "loesung", "type": "textarea", "value": {"text": ["Antwort " * 50]}}],
    )
    return user, project, task, annotation


def _earlier_row(db_conn, make_evaluation_run, project, user, task, annotation, metrics, error):
    """A row an earlier run wrote: the bare field name immediate gradings store."""
    run = make_evaluation_run(project.id, user.id, status="completed")
    judge_run = EvaluationJudgeRun(
        id=str(uuid.uuid4()), evaluation_id=run.id, judge_model_id="gpt-5.6-luna", status="completed"
    )
    db_conn.add(judge_run)
    db_conn.commit()
    db_conn.add(TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=run.id,
        judge_run_id=judge_run.id,
        task_id=task.id,
        annotation_id=annotation.id,
        field_name="loesung",
        answer_type="text",
        ground_truth={},
        prediction={},
        metrics=metrics,
        passed=False,
        error_message=error,
        evaluation_config_id=CONFIG_ID,
    ))
    db_conn.commit()
    return run


def _run(db_conn, make_evaluation_run, project, user, config):
    run = make_evaluation_run(project.id, user.id, status="pending")
    db_conn.commit()
    # The API starts a run without force_rerun as a missing-only run.
    tasks.run_evaluation(
        evaluation_id=run.id, project_id=project.id, evaluation_configs=[config],
        evaluate_missing_only=True,
    )
    db_conn.expire_all()
    return db_conn.get(EvaluationRun, run.id)


def _rows(db_conn, run_id):
    return db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()


def _judge_runs(db_conn, run_id):
    return db_conn.query(EvaluationJudgeRun).filter(EvaluationJudgeRun.evaluation_id == run_id).all()


def test_manual_run_after_a_keyless_immediate_grading_reaches_the_judge_and_keeps_its_error(
    db_conn, make_evaluation_run, custom_judge, answered_task
):
    user, project, task, annotation = answered_task
    _earlier_row(
        db_conn, make_evaluation_run, project, user, task, annotation,
        {"llm_judge_correctness": {"value": None, "method": "llm_judge_correctness",
                                   "error": NO_KEY_ERROR, "details": {}}},
        NO_KEY_ERROR,
    )
    with mock_chat_server() as server:
        server.fail(400, CONTEXT_ERROR, code="context_length_exceeded")
        model = custom_judge(server, user)
        run = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    # The cell was not skipped as "already graded": the judge was called, with
    # the run's own max_tokens, and answered the provider's error.
    assert [body["max_tokens"] for body in server.json_bodies()] == [32000]
    [row] = _rows(db_conn, run.id)
    assert row.field_name == FIELD_KEY
    assert row.passed is False
    assert "maximum context length is 32768 tokens" in row.error_message
    assert row.error_message.startswith("HTTP 400:")
    assert server.base_url not in row.error_message
    # Its only row is an error row: the run graded nothing and says why.
    assert run.status == "failed"
    assert "maximum context length is 32768 tokens" in run.error_message
    assert [j.status for j in _judge_runs(db_conn, run.id)] == ["failed"]


@pytest.mark.parametrize(
    "metrics, error",
    [
        pytest.param({"llm_judge_correctness": 0.8}, None, id="scored"),
        pytest.param(
            {"llm_judge_correctness": {"value": None, "error": "judge response missing parseable score",
                                       "details": {}}},
            "judge response missing parseable score",
            id="terminal_error",
        ),
    ],
)
def test_a_scored_or_failed_for_good_earlier_row_still_counts_as_graded(
    db_conn, make_evaluation_run, custom_judge, answered_task, metrics, error
):
    user, project, task, annotation = answered_task
    _earlier_row(db_conn, make_evaluation_run, project, user, task, annotation, metrics, error)
    with mock_chat_server() as server:
        model = custom_judge(server, user)
        run = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    assert server.bodies == []
    assert _rows(db_conn, run.id) == []
    # Nothing was left to grade: not a failure.
    assert run.status == "completed"
    assert run.error_message is None


def test_a_cell_that_grades_nothing_says_why_on_the_judge_run_the_run_and_the_notification(
    db_conn, make_evaluation_run, make_user, make_project, make_task, make_annotation,
    custom_judge, caplog, monkeypatch,
):
    user = make_user()
    project = make_project(created_by=user.id)
    task = make_task(project.id, {"musterloesung": "M"}, created_by=user.id)
    # The answer has no value for the graded field.
    make_annotation(
        project.id, task.id, completed_by=user.id,
        result=[{"from_name": "begruendung", "type": "textarea", "value": {"text": ["x"]}}],
    )
    notes = []
    monkeypatch.setattr(
        tasks.NotificationService, "create_notification", lambda *a, **k: notes.append(k) or []
    )
    with mock_chat_server() as server, caplog.at_level(logging.WARNING):
        model = custom_judge(server, user)
        run = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    reason = "no value for field 'loesung'"
    assert server.bodies == []
    assert _rows(db_conn, run.id) == []
    assert run.status == "failed"
    [judge_run] = _judge_runs(db_conn, run.id)
    assert judge_run.status == "failed"
    assert reason in judge_run.error_message
    assert judge_run.error_message != "no rows produced"
    assert run.error_message.startswith("all judge_runs failed: ")
    assert reason in run.error_message
    assert reason in " ".join(run.eval_metadata["failure_details"])
    # The cell logged it, with the run's id.
    assert any(
        run.id in record.getMessage() and reason in record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    )
    # And the user who started the run is told the same.
    [note] = [n for n in notes if n["notification_type"] == tasks.NotificationType.EVALUATION_FAILED]
    assert note["user_ids"] == [user.id]
    assert reason in note["message"]
    assert reason in note["data"]["error"]


def test_a_task_without_the_reference_field_fails_with_the_reason_and_is_graded_once_it_has_one(
    db_conn, make_evaluation_run, make_user, make_project, make_task, make_annotation, custom_judge,
    monkeypatch,
):
    user = make_user()
    project = make_project(created_by=user.id)
    task = make_task(project.id, {"sachverhalt": "S"}, created_by=user.id)
    annotation = make_annotation(
        project.id, task.id, completed_by=user.id,
        result=[{"from_name": "loesung", "type": "textarea", "value": {"text": ["Antwort"]}}],
    )
    notes = []
    monkeypatch.setattr(
        tasks.NotificationService, "create_notification", lambda *a, **k: notes.append(k) or []
    )
    reason = "reference field 'task.musterloesung' not found"
    with mock_chat_server() as server:
        model = custom_judge(server, user)
        first = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

        # No judge call, but a row that names the missing field, and the run
        # ends failed with that reason instead of "completed".
        assert server.bodies == []
        [row] = _rows(db_conn, first.id)
        assert row.passed is False
        assert reason in row.error_message
        [judge_run] = _judge_runs(db_conn, first.id)
        assert row.judge_run_id == judge_run.id
        assert judge_run.status == "failed"
        assert reason in judge_run.error_message
        assert first.status == "failed"
        assert reason in first.error_message
        [note] = [n for n in notes if n["notification_type"] == tasks.NotificationType.EVALUATION_FAILED]
        assert reason in note["message"]

        # The teacher adds the Musterloesung; the next (missing-only) run must
        # not treat the earlier error row as graded.
        task.data = {**task.data, "musterloesung": "Die Klage ist zulässig."}
        db_conn.commit()
        server.reply('{"score": 0.8, "reasoning": "Richtig."}')
        second = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    assert len(server.bodies) == 1
    [graded] = _rows(db_conn, second.id)
    assert graded.annotation_id == annotation.id
    assert graded.field_name == FIELD_KEY
    assert graded.error_message is None
    assert graded.metrics["llm_judge_correctness"] == pytest.approx(0.8)
    assert second.status == "completed"
    assert [j.status for j in _judge_runs(db_conn, second.id)] == ["completed"]


def test_a_custom_judge_without_a_stored_key_fails_with_that_reason_and_is_graded_once_usable(
    db_conn, make_evaluation_run, answered_task, custom_judge
):
    """The judge needs a per-model key the user never stored: no judge call,
    and the row, the judge run and the run say so instead of a generic
    "LLM judge evaluation failed" on a 'completed' run."""
    user, project, _task, annotation = answered_task
    reason = "no API key stored for it"
    with mock_chat_server() as server:
        model = custom_judge(server, user, requires_api_key=True)
        first = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

        assert server.bodies == []
        [row] = _rows(db_conn, first.id)
        assert row.passed is False
        assert reason in row.error_message
        assert model.id in row.error_message
        [judge_run] = _judge_runs(db_conn, first.id)
        assert row.judge_run_id == judge_run.id
        assert judge_run.status == "failed"
        assert reason in judge_run.error_message
        assert first.status == "failed"
        assert reason in first.error_message

        # Once the judge is usable, the next missing-only run grades the
        # answer instead of treating the error row as graded.
        model.requires_api_key = False
        db_conn.commit()
        server.reply('{"score": 0.8, "reasoning": "Richtig."}')
        second = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    assert len(server.bodies) == 1
    [graded] = _rows(db_conn, second.id)
    assert graded.annotation_id == annotation.id
    assert graded.error_message is None
    assert second.status == "completed"


def test_a_cell_that_raises_leaves_its_message_for_the_run(
    db_conn, make_evaluation_run, answered_task, custom_judge, monkeypatch
):
    user, project, _task, _annotation = answered_task

    def boom(*args, **kwargs):
        raise RuntimeError("judge pool exploded")

    monkeypatch.setattr(tasks, "_build_sample_evaluator_for_cell", boom)
    with mock_chat_server() as server:
        model = custom_judge(server, user)
        run = _run(db_conn, make_evaluation_run, project, user, _config(model.id))

    assert run.status == "failed"
    [judge_run] = _judge_runs(db_conn, run.id)
    assert "RuntimeError: judge pool exploded" in judge_run.error_message
    assert "RuntimeError: judge pool exploded" in run.error_message
    assert run.eval_metadata["failures_by_reason"] == {"other": 1}


def test_failure_details_are_distinct_bounded_and_stop_at_a_terminal_run(
    db_conn, make_user, make_project, make_evaluation_run
):
    user = make_user()
    project = make_project(created_by=user.id)
    run = make_evaluation_run(project.id, user.id, status="running")
    db_conn.commit()

    for text in ["a", "a", "  b\n  c  ", "d", "e", "f", "g"]:
        tasks._record_cell_failure_detail(db_conn, run.id, text)
    db_conn.commit()
    db_conn.expire_all()
    assert db_conn.get(EvaluationRun, run.id).eval_metadata["failure_details"] == [
        "a", "b c", "d", "e", "f",
    ]

    tasks._record_cell_failure_detail(db_conn, run.id, "x" * 1000)
    tasks._record_cell_failure_reason(db_conn, run.id, "timeout", detail="late")
    db_conn.commit()
    db_conn.expire_all()
    meta = db_conn.get(EvaluationRun, run.id).eval_metadata
    assert len(meta["failure_details"]) == 5  # the cap holds
    assert meta["failures_by_reason"] == {"timeout": 1}

    run.status = "completed"
    db_conn.commit()
    tasks._record_cell_failure_detail(db_conn, run.id, "after the end")
    db_conn.commit()
    db_conn.expire_all()
    assert "after the end" not in db_conn.get(EvaluationRun, run.id).eval_metadata["failure_details"]
