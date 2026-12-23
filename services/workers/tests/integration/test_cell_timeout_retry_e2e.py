"""A batch cell whose judge call timed out is retried (real Celery pipeline,
real test Postgres).

Lecturer report after a real exam (2026-12): cells of a batch KI-Korrektur
on a slow self-hosted model ended as error rows and nothing retried them,
although the cell tasks declared ``max_retries=2``; a manual re-run filled
the gaps. Now a cell retries the judge calls that timed out, after a short
backoff (``CELL_TIMEOUT_RETRY_COUNTDOWNS``; eager Celery runs the retry at
once), calls only those judges again, and the run records the retries for
the UI (``eval_metadata.timeout_retries``).

The judge is a local OpenAI-compatible stub whose silence limit is scaled
down to one second.
"""

import importlib
import json
import time
import uuid

import pytest
from mock_chat_server import mock_chat_server
from models import EvaluationRun, LLMModel, TaskEvaluation

import eval_field_classification
import tasks
from ai_services import deepinfra_service

# The package exports the service instance under the module's name.
user_aware_ai_service = importlib.import_module("ai_services.user_aware_ai_service")

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIG_ID = "slow-batch-judge"
SCORE = json.dumps({"score": 0.8, "reasoning": "Richtig."})
SILENCE_S = 1
SLOW_S = 1.6


@pytest.fixture(autouse=True)
def answers_are_human_fields(monkeypatch):
    monkeypatch.setitem(
        eval_field_classification._RULES,
        "llm_judge_correctness",
        eval_field_classification.unprefixed_is_human,
    )


@pytest.fixture()
def stub_judge(db_conn, cleanup, monkeypatch):
    """A custom judge on a stub endpoint, silent past its one-second limit
    while ``slow_requests`` is above zero (one less per request)."""

    async def _no_wait(_delay):
        return None

    monkeypatch.setattr(deepinfra_service, "_sleep", _no_wait)
    monkeypatch.setattr(
        user_aware_ai_service, "custom_model_request_timeout", lambda _model: SILENCE_S
    )
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    with mock_chat_server() as server:
        server.slow = True

        def _on_request(_body):
            if server.slow:
                time.sleep(SLOW_S)

        server.on_request = _on_request
        yield server


@pytest.fixture()
def answered(db_conn, cleanup, make_user, make_project, make_task, make_annotation, stub_judge):
    user = make_user()
    project = make_project(created_by=user.id)
    task = make_task(project.id, {"musterloesung": "Die Klage ist zulässig."}, created_by=user.id)
    make_annotation(
        project.id, task.id, completed_by=user.id,
        result=[{"from_name": "loesung", "type": "textarea", "value": {"text": ["Sie ist zulässig."]}}],
    )
    model = LLMModel(
        id=f"custom-{uuid.uuid4()}",
        name="Self-hosted judge",
        provider="Custom",
        model_type="chat",
        capabilities=["text_generation"],
        is_official=False,
        is_private=True,
        created_by=user.id,
        base_url=stub_judge.base_url,
        endpoint_model_name="uni/judge",
        requires_api_key=False,
    )
    db_conn.add(model)
    db_conn.commit()
    cleanup.model_ids.append(model.id)
    return user, project, model


def _config(model_id):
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


@pytest.fixture(autouse=True)
def retries_run_like_on_a_worker():
    """Eager Celery re-applies a retried task (``Task.apply``) only when
    errors do not propagate; with ``task_eager_propagates`` the ``Retry`` a
    worker handles would end the run. Settings writes are restored by hand
    (monkeypatch cannot undo them, see test_call_deadline)."""
    conf = tasks.app.conf
    saved = conf.task_eager_propagates
    conf.task_eager_propagates = False
    try:
        yield
    finally:
        conf.task_eager_propagates = saved


@pytest.fixture()
def cell_attempts(monkeypatch):
    """The result of every attempt of a cell, in order; ``then`` runs after
    each attempt (e.g. to make the endpoint fast before the retry)."""
    attempts = []
    real = tasks._retry_cell_after_timeout

    def _spy(task, evaluation_id, result):
        attempts.append(result)
        if attempts_hook["then"] is not None:
            attempts_hook["then"](len(attempts))
        return real(task, evaluation_id, result)

    attempts_hook = {"then": None}
    monkeypatch.setattr(tasks, "_retry_cell_after_timeout", _spy)
    return attempts, attempts_hook


def _run(db_conn, make_evaluation_run, project, user, model):
    run = make_evaluation_run(project.id, user.id, status="pending")
    tasks.run_evaluation(
        evaluation_id=run.id, project_id=project.id, evaluation_configs=[_config(model.id)],
        evaluate_missing_only=True,
    )
    db_conn.expire_all()
    return db_conn.get(EvaluationRun, run.id)


def _rows(db_conn, run_id):
    return db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()


def test_a_cell_whose_judge_timed_out_is_retried_and_graded(
    db_conn, make_evaluation_run, answered, stub_judge, cell_attempts
):
    user, project, model = answered
    attempts, hook = cell_attempts

    def _fast_after_first(n):
        if n == 1:
            stub_judge.slow = False
            stub_judge.reply(SCORE)

    hook["then"] = _fast_after_first
    run = _run(db_conn, make_evaluation_run, project, user, model)

    assert len(attempts) == 2
    first, second = attempts
    assert first["status"] == "ok"
    [pair] = first["timed_out_pairs"]
    assert pair[1] == f"{CONFIG_ID}|human:loesung|task.musterloesung"
    assert second["timed_out_pairs"] == []
    # The error row of the timeout was replaced by the grade.
    [row] = _rows(db_conn, run.id)
    assert row.error_message is None
    assert row.passed is True
    assert run.status == "completed"
    assert run.eval_metadata[tasks.TIMEOUT_RETRIES_KEY] == {
        "cells": 1, "pending": 0, "recovered": 1, "failed": 0
    }
    assert run.samples_evaluated == 1
    assert run.eval_metadata["samples_failed"] == 0


def test_a_cell_that_keeps_timing_out_ends_as_an_error_after_its_retries(
    db_conn, make_evaluation_run, answered, stub_judge, cell_attempts
):
    user, project, model = answered
    attempts, _hook = cell_attempts

    run = _run(db_conn, make_evaluation_run, project, user, model)

    assert len(attempts) == 1 + len(tasks.CELL_TIMEOUT_RETRY_COUNTDOWNS)
    assert all(a["timed_out_pairs"] for a in attempts)
    [row] = _rows(db_conn, run.id)
    assert "timed out" in row.error_message
    assert run.status == "failed"
    assert run.eval_metadata[tasks.TIMEOUT_RETRIES_KEY] == {
        "cells": 1, "pending": 0, "recovered": 0, "failed": 1
    }


def test_a_retry_calls_only_the_judge_that_timed_out(
    db_conn, make_evaluation_run, answered, stub_judge, cell_attempts
):
    """Two judges grade the cell; only the second one's call times out, so
    the retry asks only that one again."""
    user, project, model = answered
    attempts, hook = cell_attempts
    calls = {"n": 0}

    def _second_judge_slow_once(_body):
        calls["n"] += 1
        # Call 1: judge A answers; calls 2-3: judge B is silent (the
        # client retries a timeout once); call 4: the cell's retry of B.
        if calls["n"] in (2, 3):
            time.sleep(SLOW_S)

    stub_judge.slow = False
    stub_judge.on_request = _second_judge_slow_once
    for _ in range(4):
        stub_judge.reply(SCORE)
    config = _config(model.id)
    config["metric_parameters"]["judges"] = [{"judge_model_id": model.id, "runs": 2}]
    run_row = make_evaluation_run(project.id, user.id, status="pending")
    tasks.run_evaluation(
        evaluation_id=run_row.id, project_id=project.id, evaluation_configs=[config],
        evaluate_missing_only=True,
    )
    db_conn.expire_all()
    run = db_conn.get(EvaluationRun, run_row.id)

    assert len(attempts) == 2
    assert len(attempts[0]["timed_out_pairs"]) == 1
    assert calls["n"] == 4
    rows = _rows(db_conn, run.id)
    assert len(rows) == 2
    assert all(r.error_message is None for r in rows)
    assert run.eval_metadata[tasks.TIMEOUT_RETRIES_KEY]["recovered"] == 1
