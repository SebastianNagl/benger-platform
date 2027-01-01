"""The batch execution mode's core (``provider_batches``) on the real test
Postgres: how a call is identified across executions, how an answer, a
failure and a pending call are handed back, when a run counts as open, and
the sweep's provider readers, with fake provider clients."""

import json
import types
import uuid
from datetime import timedelta

import pytest

import provider_batches as pb
from database import SessionLocal
from models import ProviderBatch, ProviderBatchRequest

pytestmark = [pytest.mark.integration, pytest.mark.database]

KEY = "sk-test-core"


@pytest.fixture()
def run_id(db_conn):
    rid = f"run-{uuid.uuid4().hex[:8]}"
    yield rid
    db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == rid).delete()
    db_conn.commit()


def _rows(db_conn, rid):
    db_conn.expire_all()
    return (
        db_conn.query(ProviderBatchRequest)
        .filter(ProviderBatchRequest.run_id == rid)
        .order_by(ProviderBatchRequest.created_at)
        .all()
    )


def _call(rid, body, label="", scope="gen:1"):
    with pb.batch_scope("evaluation", rid, scope, {"task": "t", "kwargs": {}}) as s:
        with pb.call_label(label):
            try:
                return pb.batch_call("openai", pb.OPENAI_CHAT, body, KEY)
            except pb.BatchPending:
                return s.deferred


def _execution(rid, calls):
    """One execution of a cell: ``calls`` = [(label, body)] in order."""
    out = []
    with pb.batch_scope("evaluation", rid, "gen:1", {"task": "t", "kwargs": {}}):
        for label, body in calls:
            with pb.call_label(label):
                try:
                    out.append(pb.batch_call("openai", pb.OPENAI_CHAT, body, KEY))
                except pb.BatchPending:
                    out.append("pending")
                except pb.BatchItemFailed as exc:
                    out.append(f"failed: {exc}")
    return out


BODY = {"model": "gpt-4o", "messages": [{"role": "user", "content": "x"}]}


def test_the_same_request_twice_is_two_calls_and_stays_so(db_conn, run_id):
    """Two repeats of a judge with the same prompt are two calls; a later
    execution maps them onto the same two rows."""
    assert _execution(run_id, [("j", BODY), ("j", BODY)]) == ["pending", "pending"]
    first = _rows(db_conn, run_id)
    assert len(first) == 2 and first[0].call_key != first[1].call_key
    assert _execution(run_id, [("j", BODY), ("j", BODY)]) == ["pending", "pending"]
    assert len(_rows(db_conn, run_id)) == 2


def test_labels_and_scopes_separate_calls(db_conn, run_id):
    _call(run_id, BODY, label="a")
    _call(run_id, BODY, label="b")
    _call(run_id, BODY, label="a", scope="gen:2")
    assert len({r.call_key for r in _rows(db_conn, run_id)}) == 3


def test_an_answer_is_returned_and_marked_read(db_conn, run_id):
    _call(run_id, BODY)
    [row] = _rows(db_conn, run_id)
    row.status, row.result, row.batch_id = "succeeded", {"choices": []}, None
    db_conn.commit()
    with pb.batch_scope("evaluation", run_id, "gen:1", {}):
        assert pb.batch_call("openai", pb.OPENAI_CHAT, BODY, KEY) == {"choices": []}
        assert pb.take_read_metadata()["execution_mode"] == "batch"
        assert pb.take_read_metadata() == {}
    [row] = _rows(db_conn, run_id)
    assert row.read_at is not None


def test_a_failure_is_raised_once_then_asked_again(db_conn, run_id):
    _call(run_id, BODY)
    [row] = _rows(db_conn, run_id)
    row.status, row.error = "errored", "context too long"
    db_conn.commit()
    assert _execution(run_id, [("", BODY)]) == ["failed: openai batch: context too long"]
    # A retry of the run asks the provider again.
    assert _execution(run_id, [("", BODY)]) == ["pending"]
    rows = _rows(db_conn, run_id)
    assert [r.status for r in rows] == ["errored", "pending"]


def test_batch_call_needs_a_scope():
    with pytest.raises(RuntimeError):
        pb.batch_call("openai", pb.OPENAI_CHAT, BODY, KEY)


def test_open_requests_of_a_run(db_conn, run_id):
    db = SessionLocal()
    try:
        assert not pb.has_open_requests(db, "evaluation", run_id)
        _call(run_id, BODY)
        assert pb.has_open_requests(db, "evaluation", run_id)  # pending
        [row] = _rows(db_conn, run_id)
        row.status = "succeeded"
        db_conn.commit()
        db.expire_all()
        assert pb.has_open_requests(db, "evaluation", run_id)  # waits for its replay
        row.redispatched_at, row.replay_group = pb._now(), "g1"
        db_conn.commit()
        db.expire_all()
        assert pb.has_open_requests(db, "evaluation", run_id)  # replay running
        assert pb.settle_replay_group(db, run_id, "g1") == 1
        assert not pb.has_open_requests(db, "evaluation", run_id)
    finally:
        db.close()


def test_a_call_read_by_a_resumed_cell_is_closed(db_conn, run_id):
    _call(run_id, BODY)
    [row] = _rows(db_conn, run_id)
    row.status, row.result = "succeeded", {}
    db_conn.commit()
    _execution(run_id, [("", BODY)])
    db = SessionLocal()
    try:
        assert not pb.has_open_requests(db, "evaluation", run_id)
    finally:
        db.close()


def test_bodies_for_the_batch_apis():
    assert pb.anthropic_body(
        {"model": "m", "max_tokens": 5, "extra_body": {"temperature": 0.0}}
    ) == {"model": "m", "max_tokens": 5, "temperature": 0.0}
    assert pb.openai_body(
        {"model": "m", "stream": True, "stream_options": {"include_usage": True}, "seed": 1}
    ) == {"model": "m", "seed": 1}


@pytest.mark.parametrize(
    "metadata,mode",
    [
        ({"execution_mode": "batch"}, "batch"),
        ('{"execution_mode": "batch", "successful": 1}', "batch"),
        ({"execution_mode": "realtime"}, "realtime"),
        ("not json", "realtime"),
        (None, "realtime"),
    ],
)
def test_execution_mode_of(metadata, mode):
    assert pb.execution_mode_of(metadata) == mode


def test_jobs_are_cut_at_the_request_limit(monkeypatch):
    monkeypatch.setattr(pb, "MAX_REQUESTS_PER_JOB", 2)
    items = [(f"r{i}", 10, 1, pb.MAX_JOB_TOKENS) for i in range(5)]
    assert list(pb._jobs(items)) == [["r0", "r1"], ["r2", "r3"], ["r4"]]


def test_jobs_are_cut_at_the_size_limit(monkeypatch):
    monkeypatch.setattr(pb, "MAX_JOB_BYTES", 100)
    items = [(k, n, 1, pb.MAX_JOB_TOKENS) for k, n in [("a", 60), ("b", 40), ("c", 1), ("d", 150)]]
    assert list(pb._jobs(items)) == [["a", "b"], ["c"], ["d"]]


class _AnthropicFake:
    def __init__(self, ended=True):
        self.ended = ended
        self.created = []
        batches = types.SimpleNamespace(
            create=self._create, retrieve=self._retrieve, results=self._results
        )
        self.messages = types.SimpleNamespace(batches=batches)

    def _create(self, requests, timeout=None):
        self.created.append(requests)
        return types.SimpleNamespace(id="msgbatch_1")

    def _retrieve(self, batch_id):
        return types.SimpleNamespace(processing_status="ended" if self.ended else "in_progress")

    def _results(self, batch_id):
        from anthropic.types import Message

        message = Message.model_validate({
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": '{"score": 5}'}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 3,
                      "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 0},
        })
        custom = [r["custom_id"] for r in self.created[0]]
        yield types.SimpleNamespace(
            custom_id=custom[0], result=types.SimpleNamespace(type="succeeded", message=message))
        yield types.SimpleNamespace(custom_id=custom[1], result=types.SimpleNamespace(
            type="errored", error={"type": "error", "error": {"type": "invalid_request_error",
                                                              "message": "bad"}}))
        yield types.SimpleNamespace(custom_id=custom[2], result=types.SimpleNamespace(type="expired"))


@pytest.fixture()
def running_run(db_conn, make_user, make_project, make_evaluation_run):
    user = make_user()
    project = make_project(created_by=user.id)
    run = make_evaluation_run(project.id, user.id, status="running")
    yield run
    ids = [r.batch_id for r in db_conn.query(ProviderBatchRequest).filter(
        ProviderBatchRequest.run_id == run.id)]
    db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == run.id).delete()
    db_conn.query(ProviderBatch).filter(ProviderBatch.id.in_([i for i in ids if i])).delete(
        synchronize_session=False)
    db_conn.commit()


def test_anthropic_jobs_are_submitted_and_read(db_conn, running_run, monkeypatch):
    fake = _AnthropicFake()
    monkeypatch.setattr(pb, "_client", lambda provider, key: fake)
    body = {"model": "claude-opus-5-5", "max_tokens": 10, "messages": []}
    with pb.batch_scope("evaluation", running_run.id, "gen:1", {"task": "t", "kwargs": {}}):
        for label in ("a", "b", "c"):
            with pb.call_label(label):
                with pytest.raises(pb.BatchPending):
                    pb.batch_call("anthropic", pb.ANTHROPIC_MESSAGES, body, KEY)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 3
        assert [r["params"] for r in fake.created[0]] == [body] * 3
        assert pb.poll_submitted(db) == 3
    finally:
        db.close()
    rows = {r.label: r for r in _rows(db_conn, running_run.id)}
    assert rows["a"].status == "succeeded"
    assert rows["a"].result["usage"]["cache_read_input_tokens"] == 4000
    assert (rows["b"].status, rows["b"].error) == ("errored", "bad")
    assert rows["c"].status == "expired"
    batch = db_conn.get(ProviderBatch, "msgbatch_1")
    assert batch.status == "ended" and batch.credential is None


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_the_sweep_calls_the_provider_with_no_transaction_open(
    db_conn, running_run, monkeypatch, provider
):
    """The sweep read the requests (and the jobs) in a transaction that
    stayed open across the upload, the job's creation and the download of
    its answers: calls of minutes on bodies of up to 100 MB, after which the
    connection was gone and an accepted job never got recorded."""
    db = SessionLocal()
    open_during = []

    def _seen(value=None):
        open_during.append(db.in_transaction())
        return value

    if provider == "anthropic":
        fake = _AnthropicFake()
        create, retrieve, results = fake._create, fake._retrieve, fake._results
        fake.messages.batches.create = lambda requests, timeout=None: _seen(create(requests))
        fake.messages.batches.retrieve = lambda batch_id: _seen(retrieve(batch_id))
        fake.messages.batches.results = lambda batch_id: _seen(list(results(batch_id)))
        endpoint, body = pb.ANTHROPIC_MESSAGES, {"model": "claude-opus-5-5", "messages": []}
        calls = ("a", "b", "c")
    else:

        class _OpenAIFake:
            files = types.SimpleNamespace(
                create=lambda file, purpose, timeout=None: _seen(types.SimpleNamespace(id="file-1")),
                content=lambda file_id: _seen(types.SimpleNamespace(text="")),
            )
            batches = types.SimpleNamespace(
                create=lambda **kw: _seen(types.SimpleNamespace(id=f"batch_{uuid.uuid4().hex}")),
                retrieve=lambda batch_id: _seen(
                    types.SimpleNamespace(
                        status="completed", output_file_id="file-out", error_file_id=None
                    )
                ),
            )

        fake = _OpenAIFake()
        endpoint, body = pb.OPENAI_CHAT, BODY
        calls = ("a",)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    with pb.batch_scope("evaluation", running_run.id, "gen:1", {"task": "t", "kwargs": {}}):
        for label in calls:
            with pb.call_label(label):
                with pytest.raises(pb.BatchPending):
                    pb.batch_call(provider, endpoint, body, KEY)
    try:
        assert pb.submit_pending(db) == len(calls)
        assert pb.poll_submitted(db) == len(calls)
    finally:
        db.close()
    assert len(open_during) >= 3
    assert not any(open_during), open_during


def test_the_anthropic_service_reads_a_batch_answer_like_a_live_one(db_conn, run_id):
    """The stored Message comes back through generate() with the cache
    counts, the batch price and the job id."""
    from ai_services.anthropic_service import AnthropicService

    svc = AnthropicService(api_key=KEY)
    params = {"model": "claude-opus-5-5"}
    with pb.batch_scope("evaluation", run_id, "gen:1", {}):
        with pytest.raises(pb.BatchPending):
            svc.generate(prompt="frage", system_prompt="s", model_name="claude-opus-5-5")
    [row] = _rows(db_conn, run_id)
    assert row.body["model"] == params["model"] and row.body["temperature"] == 0.0
    row.status, row.batch_id = "succeeded", None
    row.result = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "Antwort"}], "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0},
    }
    db_conn.commit()
    with pb.batch_scope("evaluation", run_id, "gen:1", {}):
        out = svc.generate(prompt="frage", system_prompt="s", model_name="claude-opus-5-5")
    assert out["success"] and out["content"] == "Antwort"
    assert out["metadata"]["execution_mode"] == "batch" and out["metadata"]["streamed"] is False
    # claude-opus-5-5: 1,000 x $4 + 100 x $20, halved.
    assert out["metadata"]["cost_usd"] == pytest.approx((4000 + 2000) / 1e6 / 2)


def test_the_openai_responses_api_goes_through_the_batch_api(db_conn, run_id):
    from ai_services.openai_service import OpenAIService

    svc = OpenAIService(api_key=KEY)
    with pb.batch_scope("evaluation", run_id, "gen:1", {}):
        with pytest.raises(pb.BatchPending):
            svc.generate(prompt="frage", system_prompt="s", model_name="gpt-5.5-pro")
    [row] = _rows(db_conn, run_id)
    assert row.endpoint == pb.OPENAI_RESPONSES and "stream" not in row.body


def test_a_failed_openai_job_fails_every_request(db_conn, running_run, monkeypatch):
    class Fake:
        files = types.SimpleNamespace(
            create=lambda file, purpose, timeout=None: types.SimpleNamespace(id="file-1"),
            content=lambda file_id: types.SimpleNamespace(text=""),
        )
        batches = types.SimpleNamespace(
            create=lambda **kw: types.SimpleNamespace(id="batch_failed"),
            retrieve=lambda batch_id: types.SimpleNamespace(
                status="failed", output_file_id=None, error_file_id=None,
                errors=types.SimpleNamespace(data=[types.SimpleNamespace(message="bad model")]),
            ),
        )

    monkeypatch.setattr(pb, "_client", lambda provider, key: Fake())
    _call(running_run.id, BODY)
    db = SessionLocal()
    try:
        pb.submit_pending(db)
        assert pb.poll_submitted(db) == 1
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.error) == ("errored", "bad model")


def test_a_failed_send_is_retried_by_the_next_sweep(db_conn, running_run):
    _call(running_run.id, BODY, label="jr|cfg|a|b")
    [row] = _rows(db_conn, running_run.id)
    row.status, row.result = "succeeded", {}
    db_conn.commit()

    def _broken(*args):
        raise ConnectionError("broker down")

    sent = []
    db = SessionLocal()
    try:
        assert pb.redispatch_ended(db, _broken) == 0
        [row] = _rows(db_conn, running_run.id)
        assert row.redispatched_at is None
        assert pb.redispatch_ended(db, lambda *a: sent.append(a)) == 1
    finally:
        db.close()
    [(kind, rid, items, group)] = sent
    assert (kind, rid) == ("evaluation", running_run.id)
    assert items[0]["kwargs"]["retry_pairs"] == [["jr", "cfg|a|b"]]
    assert items[0]["kwargs"]["batch_round"] == 1


def _http_error(sdk, cls, status, code=None):
    """The error the SDK raises for an HTTP ``status`` with error ``code``
    (OpenAI's SDK hands over the ``error`` object, Anthropic's the whole
    body)."""
    import httpx

    request = httpx.Request("POST", "https://api.example/v1/batches")
    if cls == "APIConnectionError":
        return getattr(sdk, cls)(request=request)
    data = {"error": {"message": "nope", "type": "error", "code": code}}
    response = httpx.Response(status, request=request, json=data)
    body = data["error"] if sdk.__name__ == "openai" else data
    return getattr(sdk, cls)("refused by the provider", response=response, body=body)


def _raising_client(provider, exc):
    def _raise(*args, **kwargs):
        raise exc

    batches = types.SimpleNamespace(create=_raise, retrieve=_raise, results=_raise)
    return types.SimpleNamespace(
        messages=types.SimpleNamespace(batches=batches),
        batches=batches,
        files=types.SimpleNamespace(create=_raise, content=_raise),
    )


def _sdk(provider):
    import anthropic
    import openai

    return anthropic if provider == "anthropic" else openai


def _pending_call(run_id, provider, label=""):
    endpoint = pb.ANTHROPIC_MESSAGES if provider == "anthropic" else pb.OPENAI_CHAT
    with pb.batch_scope("evaluation", run_id, "gen:1", {"task": "t", "kwargs": {}}):
        with pb.call_label(label):
            with pytest.raises(pb.BatchPending):
                pb.batch_call(provider, endpoint, BODY, KEY)


TERMINAL = [
    ("AuthenticationError", 401, None),
    ("PermissionDeniedError", 403, None),
    ("BadRequestError", 400, None),
    ("NotFoundError", 404, None),
    ("RateLimitError", 429, "insufficient_quota"),
]
TRANSIENT = [
    ("RateLimitError", 429, "rate_limit_exceeded"),
    ("InternalServerError", 500, None),
    ("APIConnectionError", None, None),
]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cls,status,code", TERMINAL)
def test_a_submission_the_provider_refuses_fails_its_calls(
    db_conn, running_run, monkeypatch, provider, cls, status, code
):
    """A revoked key or an invalid request ends the calls: the cell is sent
    again and fails like a failed live call, and the key is dropped."""
    exc = _http_error(_sdk(provider), cls, status, code)
    monkeypatch.setattr(pb, "_client", lambda p, key: _raising_client(p, exc))
    _pending_call(running_run.id, provider, label="jr|cfg")
    db = SessionLocal()
    sent = []
    try:
        assert pb.submit_pending(db) == 0
        [row] = _rows(db_conn, running_run.id)
        assert row.status == "errored" and row.credential is None and row.body is None
        assert "refused by the provider" in row.error
        assert pb.redispatch_ended(db, lambda *a: sent.append(a)) == 1
    finally:
        db.close()
    assert len(sent) == 1
    with pb.batch_scope("evaluation", running_run.id, "gen:1", {}):
        with pb.call_label("jr|cfg"):
            endpoint = pb.ANTHROPIC_MESSAGES if provider == "anthropic" else pb.OPENAI_CHAT
            with pytest.raises(pb.BatchItemFailed, match="refused by the provider"):
                pb.batch_call(provider, endpoint, BODY, KEY)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cls,status,code", TRANSIENT)
def test_a_submission_that_fails_for_now_waits_for_the_next_sweep(
    db_conn, running_run, monkeypatch, provider, cls, status, code
):
    exc = _http_error(_sdk(provider), cls, status, code)
    monkeypatch.setattr(pb, "_client", lambda p, key: _raising_client(p, exc))
    _pending_call(running_run.id, provider)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        assert pb.redispatch_ended(db, lambda *a: None) == 0
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    if provider == "anthropic" and status is None:
        # The creation call got no answer: the provider may hold the job, so
        # the claim stays until a later sweep looks it up
        # (pb.reconcile_claimed) instead of submitting the calls again.
        assert (row.status, row.batch_id) == ("submitted", None)
        assert row.submission_key and row.credential is not None and row.body == BODY
    else:
        assert row.status == "pending" and row.credential is not None and row.body == BODY
        assert row.submission_key is None


def test_a_key_that_cannot_be_decrypted_fails_the_calls(db_conn, running_run, monkeypatch):
    monkeypatch.setattr(pb, "_client", lambda p, key: pytest.fail("no call without a key"))
    _pending_call(running_run.id, "openai")
    [row] = _rows(db_conn, running_run.id)
    row.credential = "bm90LWEtZmVybmV0LXRva2Vu"
    db_conn.commit()
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.error, row.credential) == (
        "errored", "the stored API key could not be read", None
    )


def _submitted(db_conn, running_run, monkeypatch, provider):
    """One call of ``running_run`` submitted as job ``job-1``."""
    created = types.SimpleNamespace(id="job-1")
    ok = types.SimpleNamespace(
        messages=types.SimpleNamespace(batches=types.SimpleNamespace(create=lambda **kw: created)),
        batches=types.SimpleNamespace(create=lambda **kw: created),
        files=types.SimpleNamespace(create=lambda **kw: types.SimpleNamespace(id="file-1")),
    )
    monkeypatch.setattr(pb, "_client", lambda p, key: ok)
    _pending_call(running_run.id, provider)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 1
    finally:
        db.close()


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cls,status,code", TERMINAL[:1] + TERMINAL[3:])
def test_a_job_the_provider_refuses_to_show_ends_its_calls(
    db_conn, running_run, monkeypatch, provider, cls, status, code
):
    _submitted(db_conn, running_run, monkeypatch, provider)
    exc = _http_error(_sdk(provider), cls, status, code)
    monkeypatch.setattr(pb, "_client", lambda p, key: _raising_client(p, exc))
    db = SessionLocal()
    try:
        assert pb.poll_submitted(db) == 1
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    assert row.status == "errored" and "refused by the provider" in row.error
    batch = db_conn.get(ProviderBatch, "job-1")
    assert batch.status == "ended" and batch.credential is None


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cls,status,code", TRANSIENT)
def test_a_job_that_cannot_be_read_for_now_is_read_later(
    db_conn, running_run, monkeypatch, provider, cls, status, code
):
    _submitted(db_conn, running_run, monkeypatch, provider)
    exc = _http_error(_sdk(provider), cls, status, code)
    monkeypatch.setattr(pb, "_client", lambda p, key: _raising_client(p, exc))
    db = SessionLocal()
    try:
        assert pb.poll_submitted(db) == 0
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    assert row.status == "submitted"
    batch = db_conn.get(ProviderBatch, "job-1")
    assert batch.status == "submitted" and batch.credential is not None


def _old_answer(db_conn, run_id, label=""):
    _call(run_id, BODY, label=label)
    row = [r for r in _rows(db_conn, run_id) if r.label == label][0]
    old = pb._now() - pb.RETENTION - timedelta(hours=1)
    row.status, row.result, row.created_at, row.completed_at = "succeeded", {}, old, old
    db_conn.commit()


def _purge():
    db = SessionLocal()
    try:
        return pb.purge(db)
    finally:
        db.close()


def test_purge_drops_old_requests_of_an_ended_run(db_conn, run_id):
    _old_answer(db_conn, run_id)
    assert _purge() >= 1
    assert _rows(db_conn, run_id) == []


@pytest.mark.parametrize("status", ["paused", "running"])
def test_purge_keeps_the_answers_of_a_paused_or_running_run(
    db_conn, make_user, make_project, make_evaluation_run, status
):
    """A run paused for more than seven days still reads its answers when
    it is resumed, instead of paying for them a second time."""
    user = make_user()
    run = make_evaluation_run(make_project(created_by=user.id).id, user.id, status=status)
    try:
        _old_answer(db_conn, run.id)
        _purge()
        [row] = _rows(db_conn, run.id)
        assert row.status == "succeeded"
    finally:
        db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id == run.id).delete()
        db_conn.commit()


def test_purge_keeps_requests_that_ended_recently(db_conn, run_id):
    _call(run_id, BODY)
    [row] = _rows(db_conn, run_id)
    row.status, row.completed_at = "succeeded", pb._now()
    row.created_at = pb._now() - pb.RETENTION - timedelta(days=3)
    db_conn.commit()
    _purge()
    assert len(_rows(db_conn, run_id)) == 1


def test_jobs_are_cut_at_the_token_limit(monkeypatch):
    monkeypatch.setattr(pb, "MAX_JOB_TOKENS", 100)
    items = [(k, 3, n, 100) for k, n in [("a", 60), ("b", 40), ("c", 1), ("d", 150)]]
    assert list(pb._jobs(items)) == [["a", "b"], ["c"], ["d"]]


class _CountingFake:
    """An OpenAI and Anthropic client whose jobs get their own ids and fail
    with ``job_errors`` (OpenAI ``errors.data``) once read, if given."""

    def __init__(self, job_errors=None):
        self.prefix = uuid.uuid4().hex[:8]
        self.jobs = []
        self.job_errors = job_errors
        self.messages = types.SimpleNamespace(batches=types.SimpleNamespace(create=self._anthropic))
        self.batches = types.SimpleNamespace(create=self._openai, retrieve=self._retrieve)
        self.files = types.SimpleNamespace(create=self._upload)

    def _new(self, requests):
        job_id = f"job-{self.prefix}-{len(self.jobs)}"
        self.jobs.append((job_id, requests))
        return types.SimpleNamespace(id=job_id)

    def _anthropic(self, requests, timeout=None):
        return self._new(requests)

    def _upload(self, file, purpose, timeout=None):
        self.lines = [json.loads(line) for line in file[1].read().decode().splitlines()]
        return types.SimpleNamespace(id="file-1")

    def _openai(self, input_file_id, endpoint, completion_window, metadata=None, timeout=None):
        return self._new(self.lines)

    def _retrieve(self, batch_id):
        return types.SimpleNamespace(
            status="failed", output_file_id=None, error_file_id=None,
            errors=types.SimpleNamespace(data=self.job_errors),
        )

    def cleanup(self, db_conn):
        ids = [job_id for job_id, _ in self.jobs]
        db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.batch_id.in_(ids)).update(
            {ProviderBatchRequest.batch_id: None}, synchronize_session=False)
        db_conn.query(ProviderBatch).filter(ProviderBatch.id.in_(ids)).delete(
            synchronize_session=False)
        db_conn.commit()


def test_requests_above_the_token_cap_go_to_several_jobs(db_conn, running_run, monkeypatch):
    """Three calls with an output limit of 1,000 tokens each: about 1,030
    estimated tokens apiece, so a cap of 2,500 takes two per job."""
    fake = _CountingFake()
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    monkeypatch.setattr(pb, "MAX_JOB_TOKENS", 2500)
    body = {"model": "claude-opus-5-5", "max_tokens": 1000, "messages": []}
    with pb.batch_scope("evaluation", running_run.id, "gen:1", {"task": "t", "kwargs": {}}):
        for label in ("a", "b", "c"):
            with pb.call_label(label):
                with pytest.raises(pb.BatchPending):
                    pb.batch_call("anthropic", pb.ANTHROPIC_MESSAGES, body, KEY)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 3
    finally:
        db.close()
        fake.cleanup(db_conn)
    assert [len(requests) for _, requests in fake.jobs] == [2, 1]


def test_a_job_failed_for_capacity_is_submitted_again_then_fails(
    db_conn, running_run, monkeypatch
):
    """OpenAI fails a job over the enqueued-token limit: its calls go back to
    pending with their body and key, wait out the backoff and are submitted
    again; once the retries are used up they fail."""
    fake = _CountingFake([types.SimpleNamespace(
        code="token_limit_exceeded", message="Enqueued token limit reached for gpt-4o")])
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    monkeypatch.setattr(pb, "MAX_CAPACITY_RETRIES", 1)
    _pending_call(running_run.id, "openai")
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 1
        assert pb.poll_submitted(db) == 0
        [row] = _rows(db_conn, running_run.id)
        assert (row.status, row.body, row.capacity_retries) == ("pending", BODY, 1)
        assert pb._decrypt(row.credential) == KEY
        assert row.submit_after > pb._now() + pb.CAPACITY_BACKOFF - timedelta(minutes=1)
        assert pb.submit_pending(db) == 0  # waits for the backoff
        row.submit_after = pb._now() - timedelta(seconds=1)
        db_conn.commit()
        assert pb.submit_pending(db) == 1
        assert pb.poll_submitted(db) == 1
    finally:
        db.close()
        fake.cleanup(db_conn)
    assert len(fake.jobs) == 2 and fake.jobs[1][1][0]["body"] == BODY
    [row] = _rows(db_conn, running_run.id)
    assert row.status == "errored" and "Enqueued token limit" in row.error
    assert row.credential is None


def _run_execution(run_kind, rid, calls):
    out = []
    with pb.batch_scope(run_kind, rid, "gen:1", {"task": "t", "kwargs": {}}):
        for label, body in calls:
            with pb.call_label(label):
                try:
                    out.append(pb.batch_call("openai", pb.OPENAI_CHAT, body, KEY))
                except pb.BatchPending:
                    out.append("pending")
                except pb.BatchItemFailed as exc:
                    out.append(f"failed: {exc}")
    return out


@pytest.fixture()
def ended_run_factory(db_conn, make_user, make_project, make_task, make_llm_model,
                      make_evaluation_run):
    """A batch run of either kind and a setter for its status."""
    from models import EvaluationRun, ResponseGeneration

    made = []

    def _make(run_kind):
        user = make_user()
        project = make_project(created_by=user.id)
        if run_kind == "evaluation":
            run = make_evaluation_run(project.id, user.id, status="running")
            model = EvaluationRun
        else:
            llm = make_llm_model("gpt-4o", provider="OpenAI")
            task = make_task(project.id, {"text": "x"}, created_by=user.id)
            run = ResponseGeneration(
                id=str(uuid.uuid4()), project_id=project.id, task_id=task.id, model_id=llm.id,
                status="running", runs_requested=1, created_by=user.id,
                generation_metadata={"execution_mode": "batch"},
            )
            db_conn.add(run)
            db_conn.commit()
            model = ResponseGeneration
        made.append(run.id)

        def _status(value):
            db_conn.query(model).filter(model.id == run.id).update({model.status: value})
            db_conn.commit()

        return run.id, _status

    yield _make
    db_conn.query(ProviderBatchRequest).filter(ProviderBatchRequest.run_id.in_(made)).delete(
        synchronize_session=False)
    db_conn.commit()


@pytest.mark.parametrize("run_kind,ended", [("evaluation", "cancelled"), ("generation", "stopped")])
def test_a_resumed_run_asks_again_for_the_calls_its_end_dropped(
    db_conn, ended_run_factory, run_kind, ended
):
    """The sweep cancels the waiting call of an ended run and drops the
    answer it got; resuming or retrying the run in batch mode records both
    calls again instead of failing with the old error or reading an empty
    answer."""
    rid, set_status = ended_run_factory(run_kind)
    other = {**BODY, "seed": 2}
    assert _run_execution(run_kind, rid, [("a", BODY), ("b", other)]) == ["pending", "pending"]
    answered = [r for r in _rows(db_conn, rid) if r.label == "b"][0]
    answered.status, answered.result = "succeeded", {"choices": [{"message": {"content": "x"}}]}
    answered.completed_at = pb._now()
    db_conn.commit()
    set_status(ended)
    db = SessionLocal()
    try:
        pb.submit_pending(db)
        assert pb.redispatch_ended(db, lambda *a: pytest.fail("an ended run is not replayed")) == 0
        assert not pb.has_open_requests(db, run_kind, rid)
    finally:
        db.close()
    set_status("running")
    assert _run_execution(run_kind, rid, [("a", BODY), ("b", other)]) == ["pending", "pending"]
    statuses = sorted(r.status for r in _rows(db_conn, rid))
    assert statuses == ["canceled", "pending", "pending", "succeeded"]


def test_a_job_takes_the_smallest_token_cap_of_its_requests():
    """A retried request (cap 100) never shares a job larger than its cap,
    whatever the caps of the requests around it."""
    items = [("a", 1, 60, 1000), ("b", 1, 60, 100), ("c", 1, 30, 1000), ("d", 1, 30, 1000)]
    assert list(pb._jobs(items)) == [["a"], ["b", "c"], ["d"]]


def test_the_token_cap_halves_with_every_capacity_failure(monkeypatch):
    monkeypatch.setattr(pb, "MAX_JOB_TOKENS", 4000)
    assert [pb._job_token_cap(n) for n in range(4)] == [4000, 2000, 1000, 500]


class _OrgLimitFake(_CountingFake):
    """OpenAI with an enqueued-token limit: a job whose requests ask for
    more than ``limit`` output tokens in total fails with
    ``token_limit_exceeded``, a smaller one completes with an answer for
    every request."""

    def __init__(self, limit):
        super().__init__()
        self.limit = limit
        self.files.content = self._content

    def _tokens(self, job_id):
        requests = dict(self.jobs)[job_id]
        return sum(line["body"]["max_tokens"] for line in requests)

    def _retrieve(self, batch_id):
        if self._tokens(batch_id) > self.limit:
            return types.SimpleNamespace(
                status="failed", output_file_id=None, error_file_id=None,
                errors=types.SimpleNamespace(data=[types.SimpleNamespace(
                    code="token_limit_exceeded", message="Enqueued token limit reached")]),
            )
        return types.SimpleNamespace(
            status="completed", output_file_id=f"out:{batch_id}", error_file_id=None)

    def _content(self, file_id):
        lines = [
            {"custom_id": line["custom_id"], "response": {"status_code": 200, "body": {
                "choices": [{"message": {"content": "ok"}}]}}}
            for line in dict(self.jobs)[file_id[len("out:"):]]
        ]
        return types.SimpleNamespace(text="\n".join(json.dumps(x) for x in lines))


def test_a_job_over_the_org_token_limit_succeeds_in_smaller_jobs(
    db_conn, running_run, monkeypatch
):
    """Four calls asking for 1,000 output tokens each against an org limit
    of 2,500: the first job (all four) fails, the retry submits jobs of at
    most half the cap and every call gets its answer."""
    fake = _OrgLimitFake(limit=2500)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    monkeypatch.setattr(pb, "MAX_JOB_TOKENS", 5000)
    body = {"model": "gpt-4o", "max_tokens": 1000, "messages": []}
    with pb.batch_scope("evaluation", running_run.id, "gen:1", {"task": "t", "kwargs": {}}):
        for label in "abcd":
            with pb.call_label(label):
                with pytest.raises(pb.BatchPending):
                    pb.batch_call("openai", pb.OPENAI_CHAT, body, KEY)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 4
        assert pb.poll_submitted(db) == 0
        assert {r.status for r in _rows(db_conn, running_run.id)} == {"pending"}
        for row in _rows(db_conn, running_run.id):
            row.submit_after = pb._now() - timedelta(seconds=1)
        db_conn.commit()
        assert pb.submit_pending(db) == 4
        assert pb.poll_submitted(db) == 4
    finally:
        db.close()
        fake.cleanup(db_conn)
    assert [len(requests) for _, requests in fake.jobs] == [4, 2, 2]
    rows = _rows(db_conn, running_run.id)
    assert [r.status for r in rows] == ["succeeded"] * 4
    assert all(r.result["choices"][0]["message"]["content"] == "ok" for r in rows)


# ---------------------------------------------------------------------------
# The sweep under a short idle-in-transaction timeout, and a submission whose
# outcome the sweep did not record (pb.reconcile_claimed).
# ---------------------------------------------------------------------------


class _ListingFake:
    """A provider with a Batch API that lists its jobs newest first, as both
    SDKs do. ``slow`` seconds per call (sampling ``probe`` halfway);
    ``drop_after_create``: the creation call creates the job but its answer
    is lost (the connection drops); ``chunk_delay``: seconds per chunk the
    upload reads, as httpx streams a file; ``on_create``: called when a job
    is created."""

    def __init__(
        self, provider, *, probe=None, slow=0.0, drop_after_create=False, chunk_delay=0.0,
        on_create=None,
    ):
        import datetime as _dt

        self._dt = _dt
        self.provider = provider
        self.probe = probe
        self.slow = slow
        self.drop_after_create = drop_after_create
        self.chunk_delay = chunk_delay
        self.uploaded = []
        self.on_create = on_create
        self.canceled = []
        self.jobs = []  # newest last
        self.creates = 0
        self.idle_in_tx = []
        self._lines = []
        if provider == "anthropic":
            batches = types.SimpleNamespace(
                create=self._anthropic_create, retrieve=self._retrieve,
                results=self._results, list=self._list, cancel=self._cancel,
            )
            self.messages = types.SimpleNamespace(batches=batches)
        else:
            self.files = types.SimpleNamespace(create=self._upload, content=self._content)
            self.batches = types.SimpleNamespace(
                create=self._openai_create, retrieve=self._retrieve, list=self._list,
                cancel=self._cancel,
            )

    def _wait(self):
        if self.slow:
            import time

            time.sleep(self.slow / 2)
            if self.probe is not None:
                self.idle_in_tx.append(self.probe())
            time.sleep(self.slow / 2)

    def _new(self, custom_ids, **extra):
        self.creates += 1
        now = self._dt.datetime.now(self._dt.timezone.utc)
        job = types.SimpleNamespace(
            id=f"job_{uuid.uuid4().hex[:8]}", custom_ids=custom_ids, **extra,
        )
        if self.provider == "anthropic":
            job.created_at = now
            job.request_counts = types.SimpleNamespace(
                processing=len(custom_ids), succeeded=0, errored=0, canceled=0, expired=0
            )
        else:
            job.created_at = int(now.timestamp())
        self.jobs.append(job)
        if self.on_create is not None:
            self.on_create(job)
        if self.drop_after_create:
            import openai

            raise openai.APIConnectionError(request=None)
        return job

    def _cancel(self, batch_id):
        self.canceled.append(batch_id)

    def _upload(self, file, purpose, timeout=None):
        self._wait()
        if self.chunk_delay:
            import time

            data = b""
            while chunk := file[1].read(16):
                data += chunk
                self.uploaded.append(len(chunk))
                time.sleep(self.chunk_delay)
        else:
            data = file[1].read()
        self._lines = [json.loads(line) for line in data.decode().splitlines()]
        return types.SimpleNamespace(id=f"file-{uuid.uuid4().hex[:6]}")

    def _openai_create(
        self, input_file_id, endpoint, completion_window, metadata=None, timeout=None
    ):
        self._wait()
        return self._new(
            [line["custom_id"] for line in self._lines],
            metadata=metadata or {}, input_file_id=input_file_id,
        )

    def _anthropic_create(self, requests, timeout=None):
        self._wait()
        return self._new([r["custom_id"] for r in requests])

    def _job(self, batch_id):
        return next(job for job in self.jobs if job.id == batch_id)

    def _retrieve(self, batch_id):
        self._wait()
        if self.provider == "anthropic":
            return types.SimpleNamespace(processing_status="ended")
        return types.SimpleNamespace(
            status="completed", output_file_id=f"out-{batch_id}", error_file_id=None
        )

    def _content(self, file_id):
        self._wait()
        job = self._job(file_id[len("out-"):])
        lines = [
            {"custom_id": cid, "response": {"status_code": 200, "body": {"choices": []}}}
            for cid in job.custom_ids
        ]
        return types.SimpleNamespace(text="\n".join(json.dumps(line) for line in lines))

    def _results(self, batch_id):
        from anthropic.types import Message

        self._wait()
        message = Message.model_validate({
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
        })
        return [
            types.SimpleNamespace(
                custom_id=cid, result=types.SimpleNamespace(type="succeeded", message=message)
            )
            for cid in self._job(batch_id).custom_ids
        ]

    def _list(self, limit=20):
        return list(reversed(self.jobs))


def _age_claims(db_conn, run_id, fake, by=pb.SUBMISSION_GRACE + timedelta(minutes=1)):
    """Move the claims of ``run_id`` and the provider's jobs ``by`` into the
    past, as if that much time had passed since the submission."""
    rows = _rows(db_conn, run_id)
    for row in rows:
        if row.submitted_at is not None:
            row.submitted_at = row.submitted_at - by
    db_conn.commit()
    for job in fake.jobs:
        if isinstance(job.created_at, int):
            job.created_at -= int(by.total_seconds())
        else:
            job.created_at -= by


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_slow_sweep_submits_and_reads_with_no_transaction_open(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    """Every provider call of the sweep (upload, creation, status, answers)
    outlasts the one-second idle timeout; none runs inside a transaction."""
    import tasks

    fake = _ListingFake(provider, probe=short_idle_timeout.idle_in_transaction, slow=1.5)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    for label in ("a", "b"):
        _pending_call(running_run.id, provider, label)
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 2
        assert pb.poll_submitted(db) == 2
    finally:
        db.close()
    assert fake.creates == 1
    assert len(fake.idle_in_tx) >= 3 and set(fake.idle_in_tx) == {0}
    rows = _rows(db_conn, running_run.id)
    assert [r.status for r in rows] == ["succeeded", "succeeded"]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_job_whose_record_was_lost_is_recorded_not_submitted_again(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    """The provider accepted the job but the sweep could not record it (its
    connection was gone): the claimed calls are not submitted again (a
    second paid job); a later sweep finds the job and records it."""
    import tasks

    fake = _ListingFake(provider)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, provider)
    real_record = pb._record_job
    monkeypatch.setattr(
        pb, "_record_job", lambda db, **kw: (_ for _ in ()).throw(ConnectionError("gone"))
    )
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        [row] = _rows(db_conn, running_run.id)
        assert (row.status, row.batch_id) == ("submitted", None) and row.submission_key
        # Within the grace period nothing happens, and nothing is resubmitted.
        monkeypatch.setattr(pb, "_record_job", real_record)
        assert pb.submit_pending(db) == 0
        assert fake.creates == 1
        _age_claims(db_conn, running_run.id, fake)
        assert pb.submit_pending(db) == 1
        assert pb.poll_submitted(db) == 1
    finally:
        db.close()
    assert fake.creates == 1
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("succeeded", fake.jobs[0].id)
    assert db_conn.query(ProviderBatch).filter(ProviderBatch.id == fake.jobs[0].id).count() == 1


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_creation_call_without_an_answer_is_looked_up_not_repeated(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    import tasks

    fake = _ListingFake(provider, drop_after_create=True)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, provider)
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        fake.drop_after_create = False
        _age_claims(db_conn, running_run.id, fake)
        assert pb.submit_pending(db) == 1
    finally:
        db.close()
    assert fake.creates == 1
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("submitted", fake.jobs[0].id)
    assert row.credential is None


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_claim_the_provider_holds_no_job_of_is_submitted_again(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    import tasks

    fake = _ListingFake(provider, drop_after_create=True)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, provider)
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        # The provider never kept the job.
        fake.jobs.clear()
        fake.drop_after_create = False
        _age_claims(db_conn, running_run.id, fake)
        assert pb.submit_pending(db) == 1
    finally:
        db.close()
    assert fake.creates == 2
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("submitted", fake.jobs[-1].id)


def test_an_anthropic_claim_that_cannot_be_told_apart_waits_then_fails(
    db_conn, running_run, monkeypatch, short_idle_timeout
):
    """Anthropic jobs carry no metadata: two unrecorded jobs of the claim's
    size and time are not told apart. The claim waits (no second job) and
    fails after SUBMISSION_GIVE_UP."""
    import tasks

    fake = _ListingFake("anthropic", drop_after_create=True)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, "anthropic")
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        twin = types.SimpleNamespace(**vars(fake.jobs[0]))
        twin.id = "job_twin"
        fake.jobs.append(twin)
        fake.drop_after_create = False
        _age_claims(db_conn, running_run.id, fake)
        assert pb.submit_pending(db) == 0
        [row] = _rows(db_conn, running_run.id)
        assert (row.status, row.batch_id) == ("submitted", None)
        _age_claims(db_conn, running_run.id, fake, by=pb.SUBMISSION_GIVE_UP)
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    assert fake.creates == 1
    [row] = _rows(db_conn, running_run.id)
    assert row.status == "errored"
    assert "could not tell which batch job" in row.error


def test_an_upload_past_the_submission_deadline_is_stopped_and_the_claim_put_back(
    db_conn, running_run, monkeypatch, short_idle_timeout
):
    """An upload whose every read is quick but which as a whole outlasts
    SUBMISSION_DEADLINE (a slow but steady link, where a per-operation
    timeout never fires) is stopped mid-file: no job is created, and the
    claimed call goes back to pending for the next sweep."""
    import tasks

    monkeypatch.setattr(pb, "SUBMISSION_DEADLINE", timedelta(seconds=0.5))
    fake = _ListingFake("openai", chunk_delay=0.1)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, "openai")
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    assert fake.creates == 0
    assert 0 < len(fake.uploaded) <= 7
    assert fake._lines == []
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.submission_key, row.batch_id) == ("pending", None, None)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_job_accepted_for_a_claim_settled_meanwhile_is_canceled(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    """While the job was being created, another sweep put its claim back to
    pending (as reconcile_claimed does for a claim the provider shows no job
    of): the accepted job answers none of the calls, so it is canceled at
    the provider and not recorded, and the calls wait for the next job."""
    import tasks

    def _settle_claim(job):
        db_conn.query(ProviderBatchRequest).filter(
            ProviderBatchRequest.run_id == running_run.id
        ).update(
            {
                ProviderBatchRequest.status: "pending",
                ProviderBatchRequest.submission_key: None,
                ProviderBatchRequest.submitted_at: None,
            },
            synchronize_session=False,
        )
        db_conn.commit()

    fake = _ListingFake(provider, on_create=_settle_claim)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, provider)
    db = tasks.SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    assert fake.canceled == [fake.jobs[0].id]
    assert db_conn.query(ProviderBatch).filter(ProviderBatch.id == fake.jobs[0].id).count() == 0
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("pending", None)


def _failing_lookup(fake, exc):
    """Make the provider's job listing (the claim lookup) raise ``exc``."""

    def _raise(limit=20):
        raise exc

    batches = fake.messages.batches if fake.provider == "anthropic" else fake.batches
    batches.list = _raise


def _lost_claim(db, db_conn, running_run, monkeypatch, provider):
    """A claim whose creation call got no answer, past SUBMISSION_GRACE."""
    fake = _ListingFake(provider, drop_after_create=True)
    monkeypatch.setattr(pb, "_client", lambda p, key: fake)
    _pending_call(running_run.id, provider)
    assert pb.submit_pending(db) == 0
    fake.drop_after_create = False
    _age_claims(db_conn, running_run.id, fake)
    return fake


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_claim_whose_lookup_is_refused_for_good_fails_its_calls(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    """The key was revoked after the creation call got no answer: the
    provider answers the lookup with 401, which no later sweep changes, so
    the claimed call fails at once instead of waiting for ever."""
    import tasks

    db = tasks.SessionLocal()
    try:
        fake = _lost_claim(db, db_conn, running_run, monkeypatch, provider)
        _failing_lookup(fake, _http_error(_sdk(provider), "AuthenticationError", 401))
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    assert fake.creates == 1
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("errored", None)
    assert "could not be looked up" in row.error
    assert row.credential is None and row.body is None


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_claim_whose_lookup_fails_for_now_waits_then_fails(
    db_conn, running_run, monkeypatch, short_idle_timeout, provider
):
    """A lookup the provider fails for now (a server error) keeps the claim
    for the next sweep, with no second job, until SUBMISSION_GIVE_UP; then
    the claimed call fails."""
    import tasks

    db = tasks.SessionLocal()
    try:
        fake = _lost_claim(db, db_conn, running_run, monkeypatch, provider)
        _failing_lookup(fake, _http_error(_sdk(provider), "InternalServerError", 500))
        assert pb.submit_pending(db) == 0
        [row] = _rows(db_conn, running_run.id)
        assert (row.status, row.batch_id) == ("submitted", None) and row.submission_key
        _age_claims(db_conn, running_run.id, fake, by=pb.SUBMISSION_GIVE_UP)
        assert pb.submit_pending(db) == 0
    finally:
        db.close()
    assert fake.creates == 1
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("errored", None)
    assert "could not be looked up" in row.error


def test_a_job_another_sweep_records_meanwhile_is_recorded_once(
    db_conn, running_run, monkeypatch, short_idle_timeout
):
    """Two sweeps reconcile the same claim at once: the other one records
    the job between this sweep's check and its insert. This sweep neither
    raises nor adds the job a second time, and the call is the job's."""
    import tasks
    from sqlalchemy import event

    db = tasks.SessionLocal()
    try:
        fake = _lost_claim(db, db_conn, running_run, monkeypatch, "openai")
        [job] = fake.jobs
        [row] = _rows(db_conn, running_run.id)
        raced = []

        def _other_sweep_records(conn, cursor, statement, params, context, executemany):
            if statement.startswith("INSERT INTO provider_batches") and not raced:
                raced.append(True)
                db_conn.add(ProviderBatch(
                    id=job.id, provider="openai", endpoint=row.endpoint, model=row.model,
                    status="submitted", credential_fingerprint=row.credential_fingerprint,
                    request_count=1,
                ))
                db_conn.commit()

        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", _other_sweep_records)
        try:
            assert pb.submit_pending(db) == 1
        finally:
            event.remove(engine, "before_cursor_execute", _other_sweep_records)
    finally:
        db.close()
    assert raced
    assert fake.creates == 1
    assert db_conn.query(ProviderBatch).filter(ProviderBatch.id == job.id).count() == 1
    [row] = _rows(db_conn, running_run.id)
    assert (row.status, row.batch_id) == ("submitted", job.id)
