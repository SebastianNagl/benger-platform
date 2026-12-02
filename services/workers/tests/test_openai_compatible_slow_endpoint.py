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

import asyncio  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402
from aiohttp import web  # noqa: E402

from ai_services.openai_compatible_service import OpenAICompatibleService  # noqa: E402

#: The client's per-attempt timeout in these tests (the row's
#: request_timeout_seconds, scaled down from 300 s).
TIMEOUT_S = 1
#: Delay between two streamed chunks; the whole answer takes far longer
#: than TIMEOUT_S, but no gap between chunks does.
CHUNK_GAP_S = 0.25
REASONING = ["Let me ", "think ", "about ", "the ", "sheet. "]
ANSWER = ['{"sheet": ', '"step 1", ', '"step 2", ', '"step 3", ', '"step 4", ', '"done"}']
USAGE = {"prompt_tokens": 2700, "completion_tokens": 11, "total_tokens": 2711}


class _FakeVllm:
    """An OpenAI-compatible server on 127.0.0.1, run in its own thread.

    ``mode`` picks the behavior:

    * ``slow``: like vLLM, streams when asked to, else answers once the
      whole completion is decoded (len(chunks) * CHUNK_GAP_S seconds);
    * ``slow_no_usage``: streams, but never sends a usage chunk;
    * ``silent``: accepts the request and never answers;
    * ``stall``: streams one chunk, then goes silent;
    * ``endless``: streams chunks forever, never finishing;
    * ``no_stream_options``: like ``slow``, but refuses a request carrying
      ``stream_options`` with HTTP 400 (an older server);
    * ``error_event``: streams one chunk, then an ``error`` event (HTTP 503
      inside the stream);
    * ``json_only``: ignores ``stream`` and answers with one JSON body.
    """

    def __init__(self):
        self.mode = "slow"
        self.requests: list = []
        self._loop = asyncio.new_event_loop()
        self._runner = None
        self.port = None
        self._started = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._closing = None

    def _serve(self):
        asyncio.set_event_loop(self._loop)
        self._closing = asyncio.Event()
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._chat)
        self._runner = web.AppRunner(app)
        self._loop.run_until_complete(self._runner.setup())
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        self._loop.run_until_complete(site.start())
        self.port = site._server.sockets[0].getsockname()[1]
        self._started.set()
        self._loop.run_forever()

    def start(self):
        self._thread.start()
        self._started.wait(5)
        return self

    def stop(self):
        async def _cleanup():
            # Wake the handlers that hold a request open, so the runner
            # closes without cancelling them mid-write.
            self._closing.set()
            await asyncio.sleep(0.05)
            await self._runner.cleanup()

        fut = asyncio.run_coroutine_threadsafe(_cleanup(), self._loop)
        try:
            fut.result(5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def _chunks(self, with_usage=True):
        chunks = [
            {"choices": [{"index": 0, "delta": {"reasoning_content": text}}]}
            for text in REASONING
        ]
        chunks += [
            {"choices": [{"index": 0, "delta": {"content": text}}]} for text in ANSWER
        ]
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        if with_usage:
            chunks.append({"choices": [], "usage": USAGE})
        return chunks

    async def _hold(self):
        """Keep the request open until the server stops."""
        try:
            await asyncio.wait_for(self._closing.wait(), 60)
        except asyncio.TimeoutError:
            pass

    async def _chat(self, request):
        body = await request.json()
        self.requests.append(body)
        mode = self.mode
        if mode == "silent":
            await self._hold()
            return web.Response(status=504)
        if mode == "no_stream_options" and "stream_options" in body:
            return web.json_response(
                {"error": {"message": "Unrecognized request argument: stream_options"}},
                status=400,
            )
        if not body.get("stream") or mode == "json_only":
            chunks = self._chunks()
            await asyncio.sleep(len(chunks) * CHUNK_GAP_S)
            return web.json_response(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "".join(ANSWER),
                                "reasoning_content": "".join(REASONING),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": USAGE,
                }
            )
        response = web.StreamResponse(
            status=200, headers={"Content-Type": "text/event-stream"}
        )
        await response.prepare(request)
        if mode == "endless":
            while not self._closing.is_set():
                await asyncio.sleep(CHUNK_GAP_S)
                await response.write(
                    b'data: {"choices": [{"index": 0, "delta": {"content": "x"}}]}\n\n'
                )
        chunks = self._chunks(with_usage=mode != "slow_no_usage")
        for i, chunk in enumerate(chunks):
            await asyncio.sleep(CHUNK_GAP_S)
            await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if mode == "error_event" and i == 0:
                await response.write(
                    b'data: {"error": {"message": "engine overloaded", "code": 503}}\n\n'
                )
                await response.write_eof()
                return response
            if mode == "stall" and i == 0:
                await self._hold()
                return response
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response


@pytest.fixture()
def fake_vllm(monkeypatch):
    # A self-hosted endpoint on a private address: the deployment switch
    # that lets custom models reach one (url_guard then pins nothing).
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    server = _FakeVllm().start()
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
    from ai_services import openai_compatible_service as ocs_mod
    from ai_services.call_deadline import call_deadline

    monkeypatch.setattr(ocs_mod, "MIN_CALL_SECONDS", 0.5)
    fake_vllm.mode = "endless"
    started = time.monotonic()
    with call_deadline(2.5):
        result = _service(fake_vllm).generate("q", "s")
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert result["error"].startswith(
        "Custom model call timed out: the answer did not finish within"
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
