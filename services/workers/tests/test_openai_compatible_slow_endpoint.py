"""A slow but working custom model, end to end over real HTTP.

A self-hosted reasoning model (Qwen3.8-27B behind vLLM) answers its first
token within a second but needs 5 to 10 minutes for a whole grading sheet.
The client used to wait for the full, non-streamed body under one fixed
HTTP timeout and retried a timed-out call five times, so the sheet never
arrived and a generation job burned its whole time limit.

These tests run the real client (real aiohttp, real sockets) against a fake
OpenAI-compatible server on 127.0.0.1 that behaves like vLLM: with
``stream: true`` it sends server-sent events as it decodes, otherwise it
answers only once the whole completion is done. Times are scaled down: the
client's request timeout is 1 s and the answer takes about 3 s.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")

import time  # noqa: E402

import pytest  # noqa: E402
from fake_vllm import ANSWER, REASONING, USAGE, FakeVllm  # noqa: E402

from ai_services.openai_compatible_service import OpenAICompatibleService  # noqa: E402

#: The client's per-attempt timeout in these tests (the row's
#: request_timeout_seconds, scaled down from 300 s).
TIMEOUT_S = 1


@pytest.fixture()
def fake_vllm(monkeypatch):
    # A self-hosted endpoint on a private address: the deployment switch
    # that lets custom models reach one (url_guard then pins nothing).
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    server = FakeVllm().start()
    yield server
    server.stop()


@pytest.fixture()
def recorded_sleeps(monkeypatch, _instant_ai_backoff_sleep):
    from ai_services import deepinfra_service as di_mod

    delays: list = []

    async def _record(delay):
        delays.append(delay)

    monkeypatch.setattr(di_mod, "_sleep", _record)
    return delays


def _service(server, **overrides):
    kwargs = dict(
        base_url=server.base_url,
        api_key="ck-test",
        endpoint_model_name="qwen3-reasoning",
        supports_seed=False,
        timeout_s=TIMEOUT_S,
    )
    kwargs.update(overrides)
    return OpenAICompatibleService(**kwargs)


def test_an_answer_slower_than_the_timeout_arrives_when_it_streams(fake_vllm, recorded_sleeps):
    started = time.monotonic()
    result = _service(fake_vllm).generate("Erzeuge den Bogen", "system", max_tokens=32000)
    elapsed = time.monotonic() - started

    assert result["success"] is True, result.get("error")
    assert elapsed > 2 * TIMEOUT_S  # the answer took longer than the timeout
    assert result["content"] == "".join(ANSWER)
    assert result["reasoning"] == "".join(REASONING).strip()
    assert result["usage"] == USAGE
    assert result["metadata"]["finish_reason"] == "stop"
    assert len(fake_vllm.requests) == 1
    assert fake_vllm.requests[0]["stream"] is True
    assert fake_vllm.requests[0]["stream_options"] == {"include_usage": True}
    assert recorded_sleeps == []


def test_a_timed_out_call_is_retried_once_not_five_times(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "silent"
    started = time.monotonic()
    result = _service(fake_vllm).generate("q", "s")
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert len(fake_vllm.requests) == 2
    assert len(recorded_sleeps) == 1
    assert elapsed < 4 * TIMEOUT_S
    assert "timed out" in result["error"]
    assert result["metadata"]["error_type"] == "timeout"
    assert result["metadata"]["retry_count"] == 2
    # Callers with a retry loop of their own (sheet generation, judges)
    # stop here instead of waiting out the timeout again.
    assert result["metadata"]["retryable"] is False


def test_usage_falls_back_to_the_streamed_chunks(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "slow_no_usage"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["usage"]["completion_tokens"] == len(REASONING) + len(ANSWER)
    assert result["metadata"]["usage_source"] == "stream_chunks"


def test_an_endpoint_without_stream_options_is_asked_again_without_it(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "no_stream_options"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert [("stream_options" in body) for body in fake_vllm.requests] == [True, False]
    assert recorded_sleeps == []


def test_a_stream_that_goes_silent_times_out_on_the_silence(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "stall"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is False
    assert result["error"] == (
        "Custom model call timed out: the endpoint sent nothing for 1 s mid-answer"
    )
    assert len(fake_vllm.requests) == 2


def test_the_job_deadline_ends_a_stream_that_never_finishes(fake_vllm, recorded_sleeps, monkeypatch):
    from ai_services import call_deadline as deadline_mod
    from ai_services.call_deadline import call_deadline

    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    fake_vllm.mode = "endless"
    started = time.monotonic()
    with call_deadline(2.5):
        result = _service(fake_vllm).generate("q", "s")
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert result["error"].startswith(
        "Custom model call timed out: the call ran into the job's time limit"
    )
    # The first attempt used the time up to the deadline; no second one
    # was started, it could not have finished.
    assert len(fake_vllm.requests) == 1
    assert elapsed < 4


def test_an_error_event_in_the_stream_is_a_retryable_upstream_error(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "error_event"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is False
    assert result["error"] == "HTTP 503: stream error: engine overloaded"
    assert result["metadata"]["retryable"] is True
    assert len(fake_vllm.requests) == 6


def test_an_endpoint_that_ignores_stream_is_read_as_one_body(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "json_only"
    result = _service(fake_vllm, timeout_s=10).generate("q", "s")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["usage"] == USAGE
    assert result["metadata"]["streamed"] is False


# A stream the endpoint cuts mid-transfer (prod: "Response payload is not
# completed: <TransferEncodingError: 400, message='Not enough data to satisfy
# transfer length header.'>" after 122 s). It was not retried, so one cut
# answer failed the grading although the next attempt would have arrived.


def test_a_stream_cut_mid_transfer_is_retried_and_the_answer_arrives(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "cut_once"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert len(fake_vllm.requests) == 2
    assert len(recorded_sleeps) == 1
    [cut] = result["metadata"]["retry_attempts"]
    assert cut["retryable"] is True and cut["retried"] is True
    assert "Response payload is not completed" in cut["error"]


def test_a_stream_cut_every_time_is_retried_like_a_stream_error(fake_vllm, recorded_sleeps):
    fake_vllm.mode = "cut"
    result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is False
    assert result["error"].startswith("Response payload is not completed")
    # The same five retries as an error event inside the stream.
    assert len(fake_vllm.requests) == 6
    assert len(recorded_sleeps) == 5
    assert result["metadata"]["error_type"] == "api_error"


def test_the_job_deadline_still_skips_a_retry_of_a_cut_stream(fake_vllm, recorded_sleeps, monkeypatch):
    from ai_services import call_deadline as deadline_mod
    from ai_services.call_deadline import call_deadline

    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    fake_vllm.mode = "cut"
    # The cut attempt takes about 0.5 s; the backoff (at least 1 s) plus
    # another attempt like it does not fit in what is left.
    with call_deadline(1.5):
        result = _service(fake_vllm).generate("q", "s")

    assert result["success"] is False
    assert len(fake_vllm.requests) == 1
    assert recorded_sleeps == []
    [cut] = result["metadata"]["retry_attempts"]
    assert cut["retryable"] is True and cut["retried"] is False
    assert result["metadata"]["retry_stop_reason"] == "job_deadline"


# A judge on submit whose answer does not finish before the task's deadline
# (prod: Qwen3.8-27B needs 500 to 750 s per grading, grading on submit gives
# it about 390 s). The judge's own loop called again although the client said
# no time was left, so the row read "the job has no time left for another
# call" instead of why the first call failed.


def test_a_judge_cut_off_by_the_on_submit_deadline_says_so_and_does_not_call_again(
    fake_vllm, recorded_sleeps, monkeypatch
):
    from ai_services import call_deadline as deadline_mod
    from ai_services.call_deadline import call_deadline
    from ml_evaluation import llm_judge_evaluator as judge_mod
    from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator

    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    judge_sleeps: list = []
    monkeypatch.setattr(judge_mod, "_sleep", judge_sleeps.append)
    fake_vllm.mode = "endless"
    judge = LLMJudgeEvaluator(
        ai_service=_service(fake_vllm),
        judge_model="qwen3-reasoning",
        custom_criteria={"loesung": {"name": "Lösung", "description": "", "rubric": "", "max_score": 10}},
        custom_prompt_template="Antwort: {{answer}}",
    )
    with call_deadline(2.5, "the on-submit time limit"):
        result = judge._evaluate_multidim_single_call(
            context="", ground_truth="", prediction="", task_data={"answer": "Ja."}
        )

    assert result["error"] is True
    assert result["error_message"] == (
        "Custom model call timed out: the call ran into the on-submit time limit "
        "(2 s) before the answer finished"
    )
    assert result["_call_metadata"]["error_type"] == "timeout"
    assert len(fake_vllm.requests) == 1
    assert result["_call_metadata"]["judge_retries"] == []
    assert judge_sleeps == []
