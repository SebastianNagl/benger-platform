"""Live gradings under the registered load, on the real test Postgres.

The campaign registers 50 concurrent submissions with the 95th percentile of
submit-to-stored-grading under 45 s (``evaluation.grading_load``). This test
drives that load through the platform's own path: the dispatcher of grading
on submit, the worker task that grades, the inline-judge lane with three
aggregated runs, and judge calls over HTTP (``ml_evaluation.judge_calls``)
to a local OpenAI-compatible stub that answers every call after a fixed
delay. The stub judge makes two calls per run, as the two-pass judge on a
solution graph does.

The gradings run on a pool of worker slots the size of the production quick
lane (``infra/helm/benger/values.yaml``, pool ``fast``: 2 replicas of 2
forks), all submitted at once, so queueing is part of every latency.
``LOAD_SLOTS`` and ``LOAD_CALL_LATENCY_S`` change the pool and the delay;
with the stub's defaults the test checks that the platform adds no
serialisation of its own (the measured p95 stays within what the queue
alone explains) and that every answer gets one row from three usable runs.
Whether the real judge fits the budget is the rehearsal's question
(``scripts/load_test_live_grading.py``).
"""

import json
import math
import os
import time
import uuid

import pytest
from mock_chat_server import mock_chat_server
from models import EvaluationRun, LLMModel, TaskEvaluation

import immediate_eval_dispatch as ied
import tasks
from evaluation.grading_load import (
    DEFAULT_SUBMISSIONS,
    run_with_slots,
    submission_latencies,
    summarize,
)
from ml_evaluation.judge_calls import CallLedger, judge_for, structured_call

pytestmark = [pytest.mark.integration, pytest.mark.database]

METRIC = "llm_judge_loadstub"
CONFIG_ID = "load-cfg"
#: Production quick lane: pool ``fast``, 2 replicas x concurrency 2.
PRODUCTION_QUICK_SLOTS = 4
SLOTS = int(os.environ.get("LOAD_SLOTS", PRODUCTION_QUICK_SLOTS))
CALL_LATENCY_S = float(os.environ.get("LOAD_CALL_LATENCY_S", "0.4"))
RUNS = 3
CALLS_PER_RUN = 2
SCHEMA = {"type": "object", "properties": {"score": {"type": "number"}}, "required": ["score"]}


class _TwoPassStub:
    """An inline judge that aggregates runs: two structured calls per run
    through the platform's judge calls, the median of the usable runs."""

    @staticmethod
    def compute(*, ai_service, judge_model, temperature, max_tokens, thinking_budget,
                reasoning_effort, task_data, prediction, metric_params, run_index=0,
                seed=None, max_output_tokens=None):
        judge = judge_for(ai_service=ai_service, judge_model=judge_model, temperature=temperature,
                          max_tokens=max_tokens, seed=(seed or 42) + run_index,
                          max_output_tokens=max_output_tokens)
        ledger = CallLedger()
        answers = [
            structured_call(judge, system=f"pass{n}", user=prediction, schema=SCHEMA,
                            role=f"pass{n}", ledger=ledger)
            for n in (1, 2)
        ]
        if any(a is None for a in answers):
            return {"error": True, "error_message": "judge call failed",
                    "_call_metadata": ledger.call_metadata()}
        return {"score": float(answers[1]["score"]), "_call_metadata": ledger.call_metadata()}

    @staticmethod
    def aggregate(results, *, requested):
        usable = sorted(r["score"] for r in results if not r.get("error"))
        calls = sum((r.get("_call_metadata") or {}).get("call_count", 0) for r in results)
        meta = {"call_count": calls}
        if len(usable) < 2:
            return {"error": True, "error_message": "fewer than two usable runs", "_call_metadata": meta}
        return {"score": usable[len(usable) // 2], "runs": {"requested": requested, "usable": len(usable)},
                "_call_metadata": meta}

    @staticmethod
    def build_row(*, result, error_message):
        if error_message or not result or result.get("error"):
            return {"metrics": {METRIC: {"value": None, "method": METRIC, "details": {},
                                         "error": error_message or "failed"}}, "passed": False}
        details = {k: v for k, v in result.items() if not k.startswith("_")}
        details["call_count"] = result["_call_metadata"]["call_count"]
        return {"metrics": {METRIC: {"value": result["score"], "method": METRIC,
                                     "details": details, "error": None}},
                "passed": result["score"] >= 0.5}


def _graded(result):
    """A grading on submit that completed with every config graded."""
    return (
        isinstance(result, dict)
        and result.get("status") == "completed"
        and bool(result.get("results"))
        and all(r.get("status") == "completed" for r in result["results"])
    )


@pytest.fixture()
def stub_endpoint():
    with mock_chat_server() as server:
        server.always(json.dumps({"score": 0.75}))
        server.on_request = lambda _body: time.sleep(CALL_LATENCY_S)
        yield server


@pytest.fixture()
def load_project(db_conn, cleanup, monkeypatch, make_user, make_project, make_task,
                 make_annotation, stub_endpoint):
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    monkeypatch.setattr("evaluation.orchestration.resolve_inline_judge",
                        lambda metric: _TwoPassStub if metric == METRIC else None)
    owner = make_user()
    model = LLMModel(
        id=f"custom-{uuid.uuid4()}", name="Stub judge", provider="Custom", model_type="chat",
        capabilities=["text_generation"], is_official=False, is_private=True, created_by=owner.id,
        base_url=stub_endpoint.base_url, endpoint_model_name="stub/judge", requires_api_key=False,
    )
    db_conn.add(model)
    db_conn.commit()
    cleanup.model_ids.append(model.id)
    project = make_project(created_by=owner.id)
    project.immediate_evaluation_enabled = True
    project.evaluation_config = {"evaluation_configs": [{
        "id": CONFIG_ID, "metric": METRIC, "enabled": True, "prediction_fields": ["loesung"],
        "reference_fields": [], "metric_parameters": {"judge_model": model.id, "aggregated_runs": RUNS},
    }]}
    db_conn.commit()
    submissions = []
    for i in range(DEFAULT_SUBMISSIONS):
        # Every answer by the project owner: the judge key of a custom model
        # without an API key resolves for them.
        task = make_task(project.id, {"sachverhalt": f"Fall {i}"}, created_by=owner.id)
        annotation = make_annotation(
            project.id, task.id, completed_by=owner.id,
            result=[{"from_name": "loesung", "type": "textarea",
                     "value": {"text": [f"Die Klage {i} ist zulässig."]}}],
        )
        submissions.append((task, annotation))
    return project, submissions


def test_fifty_submissions_at_once_meet_the_budget(db_conn, cleanup, monkeypatch, load_project, stub_endpoint):
    project, submissions = load_project
    sent = []

    def _capture(name, kwargs, queue, countdown=0):
        sent.append(kwargs)
        cleanup.evaluation_run_ids.append(kwargs["evaluation_record_id"])

    monkeypatch.setattr(ied, "_dispatch_task", _capture)
    for task, annotation in submissions:
        outcome = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
        assert outcome.status == ied.OUTCOME_DISPATCHED
    assert len(sent) == DEFAULT_SUBMISSIONS

    outcomes = run_with_slots(
        [lambda kwargs=kwargs: tasks.run_single_sample_evaluation.run(**kwargs) for kwargs in sent],
        slots=SLOTS,
        keys=[kwargs["annotation_id"] for kwargs in sent],
        ok=_graded,
    )
    report = summarize(outcomes)
    summary = {k: v for k, v in report.as_dict().items() if k != "failures"}
    print("live grading load:", json.dumps({**summary, "slots": SLOTS, "call_latency_s": CALL_LATENCY_S}))

    assert report.completed == DEFAULT_SUBMISSIONS, report.failures
    assert report.within_budget, report.as_dict()

    # Every answer: one stored row from three usable runs, six judge calls.
    db_conn.expire_all()
    rows = db_conn.query(TaskEvaluation).filter(
        TaskEvaluation.evaluation_id.in_([k["evaluation_record_id"] for k in sent])
    ).all()
    assert len(rows) == DEFAULT_SUBMISSIONS
    for row in rows:
        details = row.metrics[METRIC]["details"]
        assert details["runs"] == {"requested": RUNS, "usable": RUNS}
        assert details["call_count"] == RUNS * CALLS_PER_RUN
    assert len(stub_endpoint.bodies) == DEFAULT_SUBMISSIONS * RUNS * CALLS_PER_RUN
    runs = db_conn.query(EvaluationRun).filter(
        EvaluationRun.id.in_([k["evaluation_record_id"] for k in sent])
    ).all()
    assert {run.status for run in runs} == {"completed"}

    # The rehearsal reads the same burst from the database: submit to
    # stored grading per answer, longer than the pool's latency since the
    # answers were submitted before the dispatch began.
    since = min(a.created_at for _t, a in submissions)
    read = submission_latencies(db_conn, project.id, since)
    assert len(read) == DEFAULT_SUBMISSIONS and all(o.ok for o in read)
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "load_cli", os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "load_test_live_grading.py")
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.main(["--project-id", project.id, "--since", since.isoformat(), "--json",
                     "--budget", "600"]) == 0
    assert cli.main(["--project-id", project.id, "--since", since.isoformat(),
                     "--expect", str(DEFAULT_SUBMISSIONS + 1), "--budget", "600"]) == 1

    # The queue explains the latency: a job is two sequential calls (the
    # runs of one answer go in parallel), so the slowest wave cannot finish
    # before ceil(n / slots) jobs have run on one slot, and the platform
    # adds no serialisation beyond that (a generous factor for CI noise).
    job_s = CALLS_PER_RUN * CALL_LATENCY_S
    waves = math.ceil(DEFAULT_SUBMISSIONS / SLOTS)
    assert report.max_s >= (waves - 1) * job_s
    assert report.p95_s <= 3 * waves * job_s + 5



def test_completion_times_are_utc_whatever_the_workers_zone(
    db_conn, cleanup, monkeypatch, load_project, stub_endpoint
):
    """A worker whose clock is not on UTC still stores the true completion
    time: the latency of a rehearsal read from the database was off by the
    zone's offset while the workers wrote naive local times (datetime.now())
    into timestamptz columns."""
    from datetime import datetime, timezone

    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    try:
        project, submissions = load_project
        sent = []
        monkeypatch.setattr(ied, "_dispatch_task", lambda name, kwargs, queue, countdown=0: sent.append(kwargs))
        task, annotation = submissions[0]
        ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
        cleanup.evaluation_run_ids.append(sent[0]["evaluation_record_id"])
        assert _graded(tasks.run_single_sample_evaluation.run(**sent[0]))
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    db_conn.expire_all()
    run = db_conn.query(EvaluationRun).filter(EvaluationRun.id == sent[0]["evaluation_record_id"]).one()
    assert abs((datetime.now(timezone.utc) - run.completed_at).total_seconds()) < 120
    [outcome] = [o for o in submission_latencies(db_conn, project.id, annotation.created_at)
                 if o.key == str(annotation.id)]
    assert outcome.ok and 0 <= outcome.latency_s < 120
