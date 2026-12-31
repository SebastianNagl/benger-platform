"""The batch execution mode's core (``provider_batches``) on the real test
Postgres: how a call is identified across executions, how an answer, a
failure and a pending call are handed back, when a run counts as open, and
the sweep's provider readers, with fake provider clients."""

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
    items = [(f"r{i}", 10) for i in range(5)]
    assert list(pb._jobs(items)) == [["r0", "r1"], ["r2", "r3"], ["r4"]]


def test_jobs_are_cut_at_the_size_limit(monkeypatch):
    monkeypatch.setattr(pb, "MAX_JOB_BYTES", 100)
    items = [("a", 60), ("b", 40), ("c", 1), ("d", 150)]
    assert list(pb._jobs(items)) == [["a", "b"], ["c"], ["d"]]


class _AnthropicFake:
    def __init__(self, ended=True):
        self.ended = ended
        self.created = []
        batches = types.SimpleNamespace(
            create=self._create, retrieve=self._retrieve, results=self._results
        )
        self.messages = types.SimpleNamespace(batches=batches)

    def _create(self, requests):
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
            create=lambda file, purpose: types.SimpleNamespace(id="file-1"),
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


def _http_error(sdk, cls, status):
    import httpx

    request = httpx.Request("POST", "https://api.example/v1/batches")
    if cls == "APIConnectionError":
        return getattr(sdk, cls)(request=request)
    response = httpx.Response(status, request=request, json={"error": {"message": "nope"}})
    return getattr(sdk, cls)("refused by the provider", response=response, body=None)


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
    ("AuthenticationError", 401),
    ("PermissionDeniedError", 403),
    ("BadRequestError", 400),
    ("NotFoundError", 404),
]
TRANSIENT = [
    ("RateLimitError", 429),
    ("InternalServerError", 500),
    ("APIConnectionError", None),
]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cls,status", TERMINAL)
def test_a_submission_the_provider_refuses_fails_its_calls(
    db_conn, running_run, monkeypatch, provider, cls, status
):
    """A revoked key or an invalid request ends the calls: the cell is sent
    again and fails like a failed live call, and the key is dropped."""
    exc = _http_error(_sdk(provider), cls, status)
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
@pytest.mark.parametrize("cls,status", TRANSIENT)
def test_a_submission_that_fails_for_now_waits_for_the_next_sweep(
    db_conn, running_run, monkeypatch, provider, cls, status
):
    exc = _http_error(_sdk(provider), cls, status)
    monkeypatch.setattr(pb, "_client", lambda p, key: _raising_client(p, exc))
    _pending_call(running_run.id, provider)
    db = SessionLocal()
    try:
        assert pb.submit_pending(db) == 0
        assert pb.redispatch_ended(db, lambda *a: None) == 0
    finally:
        db.close()
    [row] = _rows(db_conn, running_run.id)
    assert row.status == "pending" and row.credential is not None and row.body == BODY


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
@pytest.mark.parametrize("cls,status", TERMINAL[:1] + TERMINAL[3:])
def test_a_job_the_provider_refuses_to_show_ends_its_calls(
    db_conn, running_run, monkeypatch, provider, cls, status
):
    _submitted(db_conn, running_run, monkeypatch, provider)
    exc = _http_error(_sdk(provider), cls, status)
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
@pytest.mark.parametrize("cls,status", TRANSIENT)
def test_a_job_that_cannot_be_read_for_now_is_read_later(
    db_conn, running_run, monkeypatch, provider, cls, status
):
    _submitted(db_conn, running_run, monkeypatch, provider)
    exc = _http_error(_sdk(provider), cls, status)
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
