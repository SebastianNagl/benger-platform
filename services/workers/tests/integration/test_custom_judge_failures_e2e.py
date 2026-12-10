"""How failures of a self-hosted judge end up in the data, on the real test
Postgres (an exam graded by a customer's own judge models, 2026-12-10).

* A run the user cancels while a judge answers writes no rows for it, in a
  batch cell and in a grading on submit, and a grading on submit stays
  cancelled. On prod a cancelled run wrote rows 8 and 17 minutes after the
  cancel, and one of them became the student's grade.
* A grading on submit whose judge fails writes an error row with the
  judge's ``error_type`` and call metadata, as a batch row has them. The
  rows of a judge that ran into the on-submit time limit and of a judge
  without a key had ``error_type`` NULL, so views that key on it missed
  them. The timeout row says that the call ran into the on-submit time
  limit, instead of "the job has no time left for another call" of a
  second call the judge should not have made.
"""

import json
import re
import uuid

import pytest
from fake_vllm import FakeVllm
from mock_chat_server import mock_chat_server
from models import EvaluationJudgeRun, EvaluationRun, LLMModel, TaskEvaluation
from sqlalchemy import text

import eval_field_classification
import tasks
from ai_services import call_deadline as deadline_mod

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIG_ID = "judge-cfg"
NO_KEY_ERROR = "No AI service available for LLM judge (openai)"


@pytest.fixture(autouse=True)
def answers_are_human_fields(monkeypatch):
    """A bare field name is the student's answer (as the extended package
    registers it) for the metrics these tests use."""
    for metric in ("llm_judge_correctness", "llm_judge_custom"):
        monkeypatch.setitem(
            eval_field_classification._RULES,
            metric,
            eval_field_classification.unprefixed_is_human,
        )


@pytest.fixture()
def custom_judge(db_conn, cleanup, monkeypatch):
    """A custom (self-hosted) judge model of ``owner`` at ``base_url``."""
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)

    def _make(base_url, owner):
        model = LLMModel(
            id=f"custom-{uuid.uuid4()}",
            name="Self-hosted judge",
            provider="Custom",
            model_type="chat",
            capabilities=["text_generation"],
            is_official=False,
            is_private=True,
            created_by=owner.id,
            base_url=base_url,
            endpoint_model_name="uni/judge",
            requires_api_key=False,
        )
        db_conn.add(model)
        db_conn.commit()
        cleanup.model_ids.append(model.id)
        return model

    return _make


@pytest.fixture()
def submission(make_user, make_project, make_task, make_annotation):
    student = make_user()
    project = make_project(created_by=student.id)
    task = make_task(project.id, {"musterloesung": "Die Klage ist zulässig."}, created_by=student.id)
    annotation = make_annotation(
        project.id, task.id, completed_by=student.id,
        result=[{"from_name": "loesung", "type": "textarea", "value": {"text": ["Sie ist zulässig."]}}],
    )
    return student, project, task, annotation


def _rows(db_conn, run_id):
    db_conn.expire_all()
    return db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()


# --------------------------------------------------------------------------
# A cancelled batch run


def _batch_config(model_id):
    return {
        "id": CONFIG_ID,
        "metric": "llm_judge_correctness",
        "enabled": True,
        "prediction_fields": ["loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {
            "judges": [{"judge_model_id": model_id, "runs": 1}],
            "temperature": 0,
            "score_scale": "0-1",
        },
    }


CANCEL_REASON = "Parent EvaluationRun cancelled"


def _cancel(run_id):
    """What the cancel endpoint does (routers/evaluations/multi_field/
    cancel.py), from its own connection: the run is cancelled and its
    running judge runs fail with the cancel's reason."""
    with tasks.SessionLocal() as session:
        session.execute(
            text(
                "UPDATE evaluation_runs SET status = 'cancelled', completed_at = NOW() "
                "WHERE id = :id AND status IN ('pending', 'running')"
            ),
            {"id": run_id},
        )
        session.execute(
            text(
                "UPDATE evaluation_judge_runs SET status = 'failed', completed_at = NOW(), "
                "error_message = COALESCE(error_message, :reason) "
                "WHERE evaluation_id = :id AND status = 'running'"
            ),
            {"id": run_id, "reason": CANCEL_REASON},
        )
        session.commit()


def _judge_runs(db_conn, run_id):
    db_conn.expire_all()
    return [
        (jr.status, jr.error_message)
        for jr in db_conn.query(EvaluationJudgeRun).filter(
            EvaluationJudgeRun.evaluation_id == run_id
        )
    ]


@pytest.mark.parametrize("cancelled", [False, True], ids=["running", "cancelled"])
def test_a_run_cancelled_while_its_judge_answers_writes_no_rows(
    db_conn, make_evaluation_run, custom_judge, submission, cancelled
):
    student, project, _task, _annotation = submission
    run = make_evaluation_run(project.id, student.id, status="pending")
    with mock_chat_server() as server:
        server.reply(json.dumps({"score": 0.8, "reasoning": "Richtig."}))
        if cancelled:
            # The user cancels while the cell waits for the judge's answer.
            server.on_request = lambda _body: _cancel(run.id)
        model = custom_judge(server.base_url, student)
        tasks.run_evaluation(
            evaluation_id=run.id, project_id=project.id,
            evaluation_configs=[_batch_config(model.id)], evaluate_missing_only=True,
        )

    assert len(server.bodies) == 1
    rows = _rows(db_conn, run.id)
    db_conn.refresh(run)
    if cancelled:
        assert rows == []
        assert run.status == "cancelled"
    else:
        [row] = rows
        assert row.error_message is None
        assert run.status == "completed"


# --------------------------------------------------------------------------
# Error rows of a grading on submit


def _submit(cleanup, project, task, annotation, config, run_id=None):
    run_id = run_id or str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    result = tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=[config],
        annotation_results={"loesung": "Sie ist zulässig."},
        task_data=task.data,
        user_id=annotation.completed_by,
    )
    return run_id, result


def _grade_on_submit(db_conn, cleanup, project, task, annotation, config):
    run_id, _result = _submit(cleanup, project, task, annotation, config)
    [row] = _rows(db_conn, run_id)
    return db_conn.get(EvaluationRun, run_id), row


@pytest.mark.parametrize("cancelled", [False, True], ids=["running", "cancelled"])
def test_a_grading_on_submit_cancelled_while_its_judge_answers_writes_no_grade(
    db_conn, cleanup, custom_judge, submission, cancelled
):
    student, project, task, annotation = submission
    run_id = str(uuid.uuid4())
    with mock_chat_server() as server:
        server.reply(json.dumps({"score": 0.8, "reasoning": "Richtig."}))
        if cancelled:
            # A teacher cancels the project's runs while the judge answers.
            server.on_request = lambda _body: _cancel(run_id)
        model = custom_judge(server.base_url, student)
        config = {
            "id": CONFIG_ID,
            "metric": "llm_judge_correctness",
            "enabled": True,
            "prediction_fields": ["loesung"],
            "reference_fields": ["task.musterloesung"],
            "metric_parameters": {"judge_model": model.id, "score_scale": "0-1"},
        }
        _run_id, result = _submit(cleanup, project, task, annotation, config, run_id)

    assert len(server.bodies) == 1
    rows = _rows(db_conn, run_id)
    run = db_conn.get(EvaluationRun, run_id)
    db_conn.refresh(run)
    if cancelled:
        assert rows == []
        assert run.status == "cancelled"
        assert result["status"] == "cancelled"
        assert [r["status"] for r in result["results"]] == ["cancelled"]
        judge_runs = _judge_runs(db_conn, run_id)
        assert judge_runs
        assert set(judge_runs) == {("failed", CANCEL_REASON)}
    else:
        [row] = rows
        assert row.error_message is None
        assert run.status == "completed"


def test_a_grading_on_submit_cancelled_after_its_judge_wrote_keeps_the_cancel(
    db_conn, cleanup, custom_judge, submission, monkeypatch
):
    """The cancel lands after the judge's row was written, before the run is
    completed: the row stays (written before the cancel), and the run and
    its judge runs keep what the cancel set."""
    student, project, task, annotation = submission
    run_id = str(uuid.uuid4())
    run_jobs = tasks._run_immediate_jobs_in_threads

    def _jobs_then_cancel(jobs, **kwargs):
        results = run_jobs(jobs, **kwargs)
        _cancel(run_id)
        return results

    monkeypatch.setattr(tasks, "_run_immediate_jobs_in_threads", _jobs_then_cancel)
    with mock_chat_server() as server:
        server.reply(json.dumps({"score": 0.8, "reasoning": "Richtig."}))
        model = custom_judge(server.base_url, student)
        config = {
            "id": CONFIG_ID,
            "metric": "llm_judge_correctness",
            "enabled": True,
            "prediction_fields": ["loesung"],
            "reference_fields": ["task.musterloesung"],
            "metric_parameters": {"judge_model": model.id, "score_scale": "0-1"},
        }
        _run_id, result = _submit(cleanup, project, task, annotation, config, run_id)

    [row] = _rows(db_conn, run_id)
    assert row.error_message is None
    run = db_conn.get(EvaluationRun, run_id)
    db_conn.refresh(run)
    assert run.status == "cancelled"
    assert result["status"] == "cancelled"
    assert set(_judge_runs(db_conn, run_id)) == {("failed", CANCEL_REASON)}


def test_a_judge_without_a_key_writes_an_auth_error_row(db_conn, cleanup, submission, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    _student, project, task, annotation = submission
    config = {
        "id": CONFIG_ID,
        "metric": "llm_judge_correctness",
        "enabled": True,
        "prediction_fields": ["loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {"judge_model": "gpt-4o", "score_scale": "0-1"},
    }

    run, row = _grade_on_submit(db_conn, cleanup, project, task, annotation, config)

    assert row.error_message == NO_KEY_ERROR
    assert row.error_type == "auth"
    blob = row.metrics["llm_judge_correctness"]
    assert blob["value"] is None
    assert blob["error"] == NO_KEY_ERROR
    assert blob["details"]["call_metadata"]["error_type"] == "auth"
    assert run.status == "failed"


def test_a_judge_cut_off_by_the_on_submit_limit_writes_a_timeout_row_that_says_so(
    db_conn, cleanup, custom_judge, submission, monkeypatch
):
    from ai_services import deepinfra_service

    async def _no_wait(_delay):
        return None

    monkeypatch.setattr(deepinfra_service, "_sleep", _no_wait)
    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    student, project, task, annotation = submission
    server = FakeVllm().start()
    server.mode = "endless"  # a judge far slower than the time limit
    try:
        model = custom_judge(server.base_url, student)
        config = {
            "id": CONFIG_ID,
            "metric": "llm_judge_custom",
            "enabled": True,
            "prediction_fields": ["loesung"],
            "reference_fields": ["task.musterloesung"],
            "metric_parameters": {
                "judge_model": model.id,
                "custom_criteria": {
                    "loesung": {"name": "Lösung", "description": "", "rubric": "", "max_score": 10}
                },
                "custom_prompt_template": "Antwort: {prediction}",
            },
        }
        # The deadline the worker sets for a grading on submit, scaled down;
        # the seconds the message names are what was left when the call
        # started, after the task's own setup.
        with deadline_mod.call_deadline(5, "the on-submit time limit"):
            run, row = _grade_on_submit(db_conn, cleanup, project, task, annotation, config)
    finally:
        server.stop()

    message = re.compile(
        r"Custom model call timed out: the call ran into the on-submit time limit "
        r"\([1-5] s\) before the answer finished"
    )
    # One call: the judge did not call again once the client said the
    # deadline left no time for it.
    assert len(server.requests) == 1
    assert message.fullmatch(row.error_message)
    assert row.error_type == "timeout"
    blob = row.metrics["llm_judge_custom"]
    assert blob["error"] == row.error_message
    assert blob["details"]["call_metadata"]["error_type"] == "timeout"
    assert blob["details"]["call_metadata"]["judge_retries"] == []
    assert run.status == "failed"
