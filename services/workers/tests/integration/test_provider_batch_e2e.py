"""An evaluation run in execution_mode "batch" grades through a provider's
Batch API (real Celery pipeline under eager mode, real test Postgres; the
OpenAI Batch API is a fake).

The judge is OpenAI's own service with a test key: inside the run's cells it
never calls the API. Its call waits as a ``pending`` request
(``provider_batches``), the run stays running, the sweep submits the call as
a batch job, reads the job once it has ended, and sends the cell again; the
cell reads the answer like a live one and the run completes.
"""

import importlib
import json
import types
import uuid

import pytest

import provider_batches
import tasks
from database import SessionLocal
from models import EvaluationRun, ProviderBatch, ProviderBatchRequest, TaskEvaluation

user_aware_module = importlib.import_module("ai_services.user_aware_ai_service")

pytestmark = [pytest.mark.integration, pytest.mark.database]

JUDGE = "gpt-4o"
API_KEY = "sk-test-batch-key"
CONFIG_ID = "batch-judge"
FIELD_KEY = f"{CONFIG_ID}|__all_model__|task.expected"


class FakeOpenAIBatches:
    """The parts of the OpenAI client the sweep uses: a JSONL upload, a batch
    job that is ``in_progress`` until :meth:`finish` and then ``completed``
    with one output line per request (``answer(body)`` gives the completion
    or ``None`` for an errored request)."""

    def __init__(self, answer):
        self.answer = answer
        self.uploads = {}
        self.jobs = {}
        self.keys = []
        self.files = types.SimpleNamespace(create=self._upload, content=self._content)
        self.batches = types.SimpleNamespace(create=self._create, retrieve=self._retrieve)

    def client(self, provider, api_key):
        assert provider == "openai"
        self.keys.append(api_key)
        return self

    def _upload(self, file, purpose, timeout=None):
        assert purpose == "batch"
        name, data = file
        file_id = f"file-{uuid.uuid4().hex[:8]}"
        self.uploads[file_id] = [json.loads(line) for line in data.read().decode().splitlines()]
        return types.SimpleNamespace(id=file_id)

    def _create(self, input_file_id, endpoint, completion_window, metadata=None, timeout=None):
        assert completion_window == "24h"
        job_id = f"batch_{uuid.uuid4().hex[:8]}"
        self.jobs[job_id] = {
            "input": input_file_id, "endpoint": endpoint, "done": False, "metadata": metadata,
        }
        return types.SimpleNamespace(id=job_id)

    def finish(self):
        for job in self.jobs.values():
            job["done"] = True

    def _retrieve(self, job_id):
        job = self.jobs[job_id]
        if not job["done"]:
            return types.SimpleNamespace(status="in_progress")
        return types.SimpleNamespace(
            status="completed", output_file_id=f"out-{job_id}", error_file_id=None
        )

    def _content(self, file_id):
        job = self.jobs[file_id[len("out-"):]]
        lines = []
        for line in self.uploads[job["input"]]:
            body = self.answer(line["body"])
            if body is None:
                lines.append({"custom_id": line["custom_id"], "response": {
                    "status_code": 400, "body": {"error": {"message": "context too long"}}}})
            else:
                lines.append({"custom_id": line["custom_id"],
                              "response": {"status_code": 200, "body": body}})
        return types.SimpleNamespace(text="\n".join(json.dumps(x) for x in lines))


def _completion(content):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": JUDGE,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
    }


@pytest.fixture()
def openai_judge(monkeypatch):
    """Every judge call gets OpenAI's own service with the test key."""
    from ai_services.user_aware_ai_service import UserSpecificOpenAIService

    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    monkeypatch.setattr(
        user_aware_module.user_aware_ai_service,
        "get_ai_service_for_user",
        lambda *a, **k: UserSpecificOpenAIService(API_KEY),
    )


@pytest.fixture()
def fake_batches(monkeypatch):
    fake = FakeOpenAIBatches(lambda body: _completion('{"score": 4, "justification": "Gut."}'))
    monkeypatch.setattr(provider_batches, "_client", fake.client)
    return fake


@pytest.fixture()
def scenario(db_conn, make_user, make_llm_model, make_project, make_task,
             make_generation, make_evaluation_run):
    user = make_user()
    model = make_llm_model(JUDGE, provider="OpenAI")
    project = make_project(created_by=user.id)
    task = make_task(project.id, {"expected": "Die Klage ist zulässig."}, created_by=user.id)
    make_generation(project.id, task.id, model.id, user.id,
                    response_content="Die Klage ist zulässig und begründet.")
    run = make_evaluation_run(project.id, user.id, status="pending")
    yield project, run
    db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == run.id).delete()
    db_conn.query(ProviderBatch).filter(
        ~ProviderBatch.id.in_(db_conn.query(ProviderBatchRequest.batch_id).filter(
            ProviderBatchRequest.batch_id.isnot(None)))
    ).delete(synchronize_session=False)
    db_conn.commit()


def _config():
    return {
        "id": CONFIG_ID,
        "metric": "llm_judge_correctness",
        "enabled": True,
        "prediction_fields": ["__all_model__"],
        "reference_fields": ["task.expected"],
        "metric_parameters": {
            "judges": [{"judge_model_id": JUDGE, "runs": 1}],
            "temperature": 0,
        },
    }


def _start(project, run):
    tasks.run_evaluation(
        evaluation_id=run.id, project_id=project.id, evaluation_configs=[_config()],
        evaluate_missing_only=True, execution_mode="batch",
    )


def _sweep():
    db = SessionLocal()
    try:
        return provider_batches.sweep(db, tasks._send_batch_replays)
    finally:
        db.close()


def _requests(db_conn, run_id):
    db_conn.expire_all()
    return db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == run_id).all()


def test_a_batch_run_grades_through_the_batch_api(db_conn, scenario, openai_judge, fake_batches):
    project, run = scenario
    _start(project, run)

    # The judge call waits; the run stays running without a row.
    [request] = _requests(db_conn, run.id)
    assert request.status == "pending"
    assert request.provider == "openai" and request.endpoint == "/v1/chat/completions"
    assert request.body["model"] == JUDGE and "stream" not in request.body
    assert request.credential and API_KEY not in request.credential
    assert request.label.endswith(f"|{FIELD_KEY}")
    assert db_conn.get(EvaluationRun, run.id).status == "running"
    assert db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run.id).count() == 0

    # Tick 1 submits the job with the run's key.
    assert _sweep()["submitted"] == 1
    [request] = _requests(db_conn, run.id)
    assert request.status == "submitted" and request.credential is None
    assert fake_batches.keys == [API_KEY]

    # Tick 2: the job is still running.
    assert _sweep() == {"ended": 0, "redispatched": 0, "submitted": 0, "purged": 0}

    # Tick 3: the job ended; the cell is sent again and the run completes.
    fake_batches.finish()
    result = _sweep()
    assert result["ended"] == 1 and result["redispatched"] == 1

    db_conn.expire_all()
    finished = db_conn.get(EvaluationRun, run.id)
    assert finished.status == "completed"
    [row] = db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run.id).all()
    assert row.error_message is None
    assert row.metrics["llm_judge_correctness"] == pytest.approx(0.75)  # score 4 of 1-5
    call = row.metrics["llm_judge_correctness_response"]["_call_metadata"]
    assert call["execution_mode"] == "batch"
    # gpt-4o: 1,000 x $2.50 + 100 x $10, at the Batch API's half price.
    assert call["cost_usd"] == pytest.approx((2500 + 1000) / 1e6 / 2)
    [request] = _requests(db_conn, run.id)
    assert request.status == "succeeded" and request.settled_at is not None


def test_a_request_the_job_could_not_answer_fails_like_a_live_call(
    db_conn, scenario, openai_judge, monkeypatch
):
    fake = FakeOpenAIBatches(lambda body: None)
    monkeypatch.setattr(provider_batches, "_client", fake.client)
    project, run = scenario
    _start(project, run)
    _sweep()
    fake.finish()
    _sweep()

    db_conn.expire_all()
    assert db_conn.get(EvaluationRun, run.id).status in ("completed", "failed")
    [row] = db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run.id).all()
    assert "context too long" in (row.error_message or json.dumps(row.metrics))
    [request] = _requests(db_conn, run.id)
    assert request.status == "errored" and request.consumed_at is not None


def test_a_cancelled_run_submits_nothing(db_conn, scenario, openai_judge, fake_batches):
    project, run = scenario
    _start(project, run)
    db_conn.expire_all()
    db_conn.get(EvaluationRun, run.id).status = "cancelled"
    db_conn.commit()

    assert _sweep()["submitted"] == 0
    [request] = _requests(db_conn, run.id)
    assert request.status == "canceled" and request.credential is None
    assert fake_batches.jobs == {}


def test_a_paused_run_keeps_its_answers_for_the_resume(
    db_conn, scenario, openai_judge, fake_batches
):
    """A run paused while its job runs is not sent again by the sweep; the
    resumed cell reads the answer the job returned meanwhile."""
    project, run = scenario
    _start(project, run)
    _sweep()
    db_conn.expire_all()
    db_conn.get(EvaluationRun, run.id).status = "paused"
    db_conn.commit()
    fake_batches.finish()
    assert _sweep()["redispatched"] == 0

    db_conn.get(EvaluationRun, run.id).status = "running"
    db_conn.commit()
    _start(project, run)  # the resume: missing-only
    db_conn.expire_all()
    assert db_conn.get(EvaluationRun, run.id).status == "completed"
    [request] = _requests(db_conn, run.id)
    assert request.read_at is not None and request.redispatched_at is None
    assert _sweep()["redispatched"] == 0


GEN_CONFIG = {
    "prompt_structures": {
        "s0": {
            "name": "Test",
            "system_prompt": "Du bist Jurist.",
            "instruction_prompt": "$text",
        }
    }
}


@pytest.fixture()
def generation_scenario(db_conn, make_user, make_llm_model, make_project, make_task, monkeypatch):
    from ai_services.user_aware_ai_service import UserSpecificOpenAIService
    from models import ResponseGeneration

    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    monkeypatch.setattr(
        tasks.user_aware_ai_service,
        "get_ai_service_for_user",
        lambda *a, **k: UserSpecificOpenAIService(API_KEY),
    )
    user = make_user()
    model = make_llm_model(JUDGE, provider="OpenAI")
    project = make_project(created_by=user.id, label_config=None, generation_config=GEN_CONFIG)
    task = make_task(project.id, {"text": "Ist der Vertrag gültig?"}, created_by=user.id)
    parent = ResponseGeneration(
        id=str(uuid.uuid4()), project_id=project.id, task_id=task.id, model_id=model.id,
        status="pending", runs_requested=1, structure_key="s0", created_by=user.id,
        generation_metadata={"execution_mode": "batch"},
    )
    db_conn.add(parent)
    db_conn.commit()
    yield project, task, model, parent
    db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == parent.id).delete()
    db_conn.commit()


def _trial_args(project, task, model, parent):
    return [parent.id, project.id, task.id, model.id, "s0", False, None, 0]


def _run_trials_inline(run_kind, run_id, items, group):
    """The sweep's sender for a generation, running the trials in-process
    (eager Celery does not run ``send_task``)."""
    assert run_kind == "generation"
    for item in items:
        assert item["task"] == "tasks.generate_response"
        tasks.generate_response.apply(args=item["args"], kwargs=item["kwargs"]).get()


def test_a_batch_generation_trial_answers_through_the_batch_api(
    db_conn, generation_scenario, monkeypatch
):
    from models import Generation, ResponseGeneration

    fake = FakeOpenAIBatches(lambda body: _completion("Der Vertrag ist gültig."))
    monkeypatch.setattr(provider_batches, "_client", fake.client)
    project, task, model, parent = generation_scenario

    first = tasks.generate_response.apply(
        args=_trial_args(project, task, model, parent), kwargs={"execution_mode": "batch"}
    ).get()
    assert first["status"] == "batch_pending"
    [request] = _requests(db_conn, parent.id)
    assert (request.run_kind, request.scope_key) == ("generation", "trial:0")
    assert request.redispatch["kwargs"] == {"execution_mode": "batch"}
    assert db_conn.query(Generation).filter(Generation.generation_id == parent.id).count() == 0

    db = SessionLocal()
    try:
        provider_batches.sweep(db, _run_trials_inline)
        fake.finish()
        result = provider_batches.sweep(db, _run_trials_inline)
    finally:
        db.close()
    assert result["redispatched"] == 1

    db_conn.expire_all()
    [child] = db_conn.query(Generation).filter(Generation.generation_id == parent.id).all()
    assert child.response_content == "Der Vertrag ist gültig."
    meta = child.response_metadata
    meta = json.loads(meta) if isinstance(meta, str) else meta
    assert meta["execution_mode"] == "batch"
    assert meta["cost_usd"] == pytest.approx((2500 + 1000) / 1e6 / 2)
    finished = db_conn.get(ResponseGeneration, parent.id)
    assert finished.status == "completed"
    # The job stays a batch job for its resume or retry.
    assert provider_batches.execution_mode_of(finished.generation_metadata) == "batch"
