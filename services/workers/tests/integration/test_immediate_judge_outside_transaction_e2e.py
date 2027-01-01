"""Gradings on submit whose judge call outlasts the idle-in-transaction timeout.

Prod regression (2027-01-01): every grading on submit of a release stored an
error row instead of the grade. The judge calls took over 60 s, the worker
connections end a transaction idle for 60 s
(``WORKER_IDLE_IN_TX_TIMEOUT_MS``), and the platform judge of the grading on
submit still held the transaction its reads (judge model row, key, task,
case facts) had opened while it waited for the provider. Postgres terminated
the session, the row write after the call failed on the dead connection, and
the error handler stored that failure as the row.

Against the real test Postgres, with the worker sessions' idle timeout cut
to one second and a provider that answers after three:

* the judge call runs with no transaction open: no worker backend sits
  ``idle in transaction`` while the provider works, and the grade is stored;
* the row write is idempotent: a second grading of the same cell (a Celery
  redelivery, or a concurrent duplicate) keeps the grade and stores no error
  row, and a grade replaces the retryable error row an earlier attempt left.

Only the provider is faked (``ai_service.generate`` /
``generate_structured``); key resolution, the judge, the row shape and the
write are the real code.
"""

import json
import sys
import threading
import time
import types
import uuid

import pytest

import tasks
from evaluation import orchestration
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]

PROVIDER_SECONDS = 3.0
JUDGE = "gpt-idle-tx-judge"


class SlowProvider:
    """A provider that answers after ``PROVIDER_SECONDS`` and samples, halfway
    through, how many of the test's worker backends are idle in transaction
    (``probe``: the ``short_idle_timeout`` fixture's counter)."""

    _key_resolution_route = "test_key"
    _provider_name = "OpenAI"
    _invocation_user_id = None
    _invocation_organization_id = None
    _invocation_project_id = None

    def __init__(self, content, probe):
        self._content = content
        self._probe = probe
        self.calls = 0
        self.idle_in_tx_during_call = []

    def is_available(self):
        return True

    def _answer(self):
        self.calls += 1
        time.sleep(PROVIDER_SECONDS / 2)
        self.idle_in_tx_during_call.append(self._probe())
        time.sleep(PROVIDER_SECONDS / 2)
        return {
            "success": True,
            "content": self._content,
            "response_text": self._content,
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            "provider": "OpenAI",
            "metadata": {},
        }

    def generate(self, **kwargs):
        return self._answer()

    def generate_structured(self, **kwargs):
        return self._answer()


@pytest.fixture
def provider(monkeypatch, short_idle_timeout):
    holder = {}

    def _install(content):
        holder["p"] = SlowProvider(content, short_idle_timeout.idle_in_transaction)
        monkeypatch.setattr(
            tasks.user_aware_ai_service,
            "get_ai_service_for_user",
            lambda *a, **k: holder["p"],
        )
        return holder["p"]

    return _install


def _answer():
    return [
        {
            "from_name": "loesung",
            "to_name": "text",
            "type": "textarea",
            "value": {"text": ["Der Anspruch besteht."]},
        }
    ]


def _judge_config(cid="cfg-judge", **params):
    return {
        "id": cid,
        "metric": "llm_judge_custom",
        "display_name": cid,
        "enabled": True,
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.expected"],
        "metric_parameters": {"judge_model": JUDGE, "score_scale": "0-1", **params},
    }


@pytest.fixture
def exam(db_conn, make_user, make_llm_model, make_project, make_task, make_annotation):
    def _make(configs):
        make_llm_model(model_id=JUDGE, provider="OpenAI")
        owner = make_user()
        student = make_user()
        project = make_project(created_by=owner.id)
        project.immediate_evaluation_enabled = True
        project.evaluation_config = {"evaluation_configs": configs}
        task = make_task(project.id, {"expected": "ja", "sachverhalt": "A will B."}, created_by=owner.id)
        annotation = make_annotation(project.id, task.id, completed_by=student.id, result=_answer())
        db_conn.commit()
        return project, task, annotation

    return _make


def _grade(cleanup, project, task, annotation, configs, run_id=None):
    run_id = run_id or str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    out = tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=configs,
        annotation_results={"loesung": "Der Anspruch besteht."},
        task_data=task.data,
        user_id=annotation.completed_by,
    )
    return run_id, out


def _rows(db_conn, run_id):
    db_conn.expire_all()
    return (
        db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()
    )


def test_slow_judge_is_graded_with_no_transaction_open_during_the_call(
    db_conn, cleanup, exam, provider, short_idle_timeout
):
    configs = [_judge_config()]
    project, task, annotation = exam(configs)
    slow = provider(json.dumps({"score": 0.8, "reasoning": "Gut begründet."}))

    run_id, out = _grade(cleanup, project, task, annotation, configs)

    assert slow.calls == 1
    # Before: the judge waited on the provider inside the read transaction.
    assert slow.idle_in_tx_during_call == [0]
    results = out["results"]
    assert [r["status"] for r in results] == ["completed"], results
    rows = _rows(db_conn, run_id)
    assert len(rows) == 1
    row = rows[0]
    # Before: "terminating connection due to idle-in-transaction timeout".
    assert row.error_message is None
    assert row.metrics["llm_judge_custom"] == pytest.approx(0.8)
    assert row.passed is True
    run = db_conn.query(EvaluationRun).filter(EvaluationRun.id == run_id).one()
    assert run.status == "completed"


def test_slow_multidim_judge_is_graded_with_no_transaction_open_during_the_call(
    db_conn, cleanup, exam, provider, short_idle_timeout
):
    configs = [
        _judge_config(
            custom_criteria={
                "aufbau": {"name": "Aufbau", "description": "Aufbau", "max_score": 10},
                "inhalt": {"name": "Inhalt", "description": "Inhalt", "max_score": 10},
            },
            custom_prompt_template="Bewerte {prediction} gegen {ground_truth}.",
        )
    ]
    project, task, annotation = exam(configs)
    slow = provider(
        json.dumps(
            {
                "scores": {
                    "aufbau": {"score": 7, "max": 10, "reason": "klar"},
                    "inhalt": {"score": 8, "max": 10, "reason": "vollständig"},
                },
            }
        )
    )

    run_id, out = _grade(cleanup, project, task, annotation, configs)

    assert slow.calls >= 1
    assert set(slow.idle_in_tx_during_call) == {0}
    assert [r["status"] for r in out["results"]] == ["completed"], out["results"]
    rows = _rows(db_conn, run_id)
    assert len(rows) == 1
    assert rows[0].error_message is None
    details = rows[0].metrics["llm_judge_custom"]["details"]
    assert details["total_score"] == 15
    # The row keeps what the ORM write stored: the prompts (in
    # content_blobs), the answer and the call columns.
    assert "Der Anspruch besteht." in rows[0].judge_prompts_used["evaluation_prompt"]
    assert rows[0].prediction == "Der Anspruch besteht."
    assert rows[0].input_tokens == 3


def _job_for(db_conn, run_id):
    """The config job ``run_single_sample_evaluation`` fanned out for the
    single config of run ``run_id``, rebuilt from its row."""
    row = _rows(db_conn, run_id)[0]
    return {
        "metric_type": "llm_judge_custom",
        "metric_params": {"judge_model": JUDGE, "score_scale": "0-1"},
        "field_name": row.field_name,
        "prediction_value": row.prediction,
        "reference_value": row.ground_truth,
        "judge_run_id": row.judge_run_id,
        "evaluation_config_id": row.evaluation_config_id,
        "record_id": str(uuid.uuid4()),
    }


def _job_kwargs(run_id, project, task, annotation):
    """What ``run_single_sample_evaluation`` passes a config job, read off
    the test's rows up front (threads must not reload them on its session)."""
    return dict(
        dispatch_eval_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        organization_id=None,
        user_id=annotation.completed_by,
        task_data=task.data,
    )


def _run_job(job, run_id, project, task, annotation):
    return orchestration._run_immediate_config_job_impl(
        job=job, **_job_kwargs(run_id, project, task, annotation)
    )


def _reopen(db_conn, run_id):
    run = db_conn.query(EvaluationRun).filter(EvaluationRun.id == run_id).one()
    run.status = "running"
    db_conn.commit()


def test_a_second_grading_of_the_same_cell_keeps_the_grade(
    db_conn, cleanup, exam, provider, short_idle_timeout
):
    """A redelivered or duplicated config job grades a cell that has its
    grade already: the grade stays, no second row and no error row."""
    configs = [_judge_config()]
    project, task, annotation = exam(configs)
    provider(json.dumps({"score": 0.8, "reasoning": "Gut."}))
    run_id, _ = _grade(cleanup, project, task, annotation, configs)
    job = _job_for(db_conn, run_id)
    _reopen(db_conn, run_id)
    provider(json.dumps({"score": 0.2, "reasoning": "Schwach."}))

    result = _run_job(job, run_id, project, task, annotation)

    # Before: the insert hit uq_task_evaluations_cell, and so did the error
    # row written for that failure: the result said "error".
    assert result["status"] == "completed", result
    rows = _rows(db_conn, run_id)
    assert len(rows) == 1
    assert rows[0].error_message is None
    assert rows[0].metrics["llm_judge_custom"] == pytest.approx(0.8)


def test_concurrent_gradings_of_the_same_cell_store_one_grade(
    db_conn, cleanup, exam, provider, short_idle_timeout
):
    configs = [_judge_config()]
    project, task, annotation = exam(configs)
    provider(json.dumps({"score": 0.8, "reasoning": "Gut."}))
    run_id, _ = _grade(cleanup, project, task, annotation, configs)
    job = _job_for(db_conn, run_id)
    db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).delete()
    db_conn.commit()
    _reopen(db_conn, run_id)
    provider(json.dumps({"score": 0.6, "reasoning": "Ordentlich."}))

    results, errors = [None, None], []
    kwargs = _job_kwargs(run_id, project, task, annotation)

    def _worker(i):
        try:
            results[i] = orchestration._run_immediate_config_job_impl(
                job=dict(job, record_id=str(uuid.uuid4())), **kwargs
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert [r["status"] for r in results] == ["completed", "completed"], results
    rows = _rows(db_conn, run_id)
    assert len(rows) == 1
    assert rows[0].error_message is None
    assert rows[0].metrics["llm_judge_custom"] == pytest.approx(0.6)


def test_a_grade_replaces_the_retryable_error_row_of_an_earlier_attempt(
    db_conn, cleanup, exam, provider, short_idle_timeout
):
    configs = [_judge_config()]
    project, task, annotation = exam(configs)
    provider(json.dumps({"score": 0.8, "reasoning": "Gut."}))
    run_id, _ = _grade(cleanup, project, task, annotation, configs)
    job = _job_for(db_conn, run_id)
    row = _rows(db_conn, run_id)[0]
    # What the earlier attempt left when its provider call timed out.
    row.metrics = {"llm_judge_custom": {"value": None, "error": "timeout"}}
    row.error_message = "Request timed out"
    row.passed = False
    _reopen(db_conn, run_id)
    provider(json.dumps({"score": 0.9, "reasoning": "Sehr gut."}))

    result = _run_job(job, run_id, project, task, annotation)

    assert result["status"] == "completed", result
    rows = _rows(db_conn, run_id)
    assert len(rows) == 1
    assert rows[0].error_message is None
    assert rows[0].metrics["llm_judge_custom"] == pytest.approx(0.9)
    judge_run = (
        db_conn.query(EvaluationJudgeRun)
        .filter(EvaluationJudgeRun.id == rows[0].judge_run_id)
        .one()
    )
    assert judge_run.judge_model_id == JUDGE


def _install_extended(monkeypatch, **hooks):
    """An extension package with ``hooks`` (``name=fn``)."""
    pkg = types.ModuleType("benger_extended")
    workers = types.ModuleType("benger_extended.workers")
    for name, fn in hooks.items():
        setattr(workers, name, (lambda f: (lambda: f))(fn))
    pkg.workers = workers
    monkeypatch.setitem(sys.modules, "benger_extended", pkg)
    monkeypatch.setitem(sys.modules, "benger_extended.workers", workers)


class _OverlayJudge:
    """An overlay judge that writes its own row, as the extension's do.
    Records whether the session it gets still holds the platform's reads in
    a transaction, and how many worker backends are idle in one."""

    def __init__(self, probe):
        self._probe = probe
        self.seen = []

    def __call__(self, *, db, record_id, immediate_eval_id, judge_run_id=None, **kwargs):
        self.seen.append((db.in_transaction(), self._probe()))
        db.add(
            TaskEvaluation(
                id=record_id,
                evaluation_id=immediate_eval_id,
                judge_run_id=judge_run_id,
                task_id=kwargs["task_id"],
                annotation_id=kwargs["annotation_id"],
                field_name=kwargs["field_name"],
                evaluation_config_id=kwargs.get("evaluation_config_id"),
                answer_type="text",
                prediction=kwargs["prediction"],
                metrics={kwargs.get("metric") or "llm_judge_falloesung": {"value": 0.7}},
                passed=True,
            )
        )
        db.commit()
        return {"status": "completed", "record_id": record_id, "score": 0.7}

    evaluate_single = __call__


@pytest.mark.parametrize("metric", ["llm_judge_feedback", "llm_judge_falloesung"])
def test_an_overlay_judge_gets_the_session_with_no_transaction_open(
    db_conn, cleanup, exam, short_idle_timeout, monkeypatch, metric
):
    """The platform's reads before the hand-off (case facts, the judge's
    output budget) stayed open in the session the overlay judge received,
    so its provider call ran inside them unless the overlay ended them."""
    judge = _OverlayJudge(short_idle_timeout.idle_in_transaction)
    if metric == "llm_judge_falloesung":
        _install_extended(monkeypatch, get_falloesung_compute_fn=judge)
    else:
        _install_extended(monkeypatch)
        monkeypatch.setattr(orchestration, "resolve_inline_judge", lambda m: judge)
        monkeypatch.setattr(orchestration, "aggregates_runs", lambda j: False)
    configs = [dict(_judge_config(), metric=metric)]
    project, task, annotation = exam(configs)

    run_id, out = _grade(cleanup, project, task, annotation, configs)

    assert judge.seen == [(False, 0)]
    assert [r["status"] for r in out["results"]] == ["completed"], out["results"]
    assert len(_rows(db_conn, run_id)) == 1
