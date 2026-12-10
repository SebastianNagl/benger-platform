"""The OpenAI provider's calls stream, end to end over real HTTP.

A grading-sheet generation with a reasoning model through the OpenAI
provider took 12.5 minutes instead of about 100 s: the call was not
streamed, so it stayed silent until the whole answer was done, and
api.openai.com's gateway answered it with HTTP 504 after about a minute.
The SDK then waited out the gateway's ``Retry-After: 120`` on its own and
tried again, twice per call, on top of the service's own retries.

These tests run the real OpenAI SDK client against a fake API on 127.0.0.1
that behaves like that gateway: a request that is not streamed gets a 504
with ``Retry-After: 120`` once it has been silent for GATEWAY_IDLE_S, while
a streamed one gets its answer chunk by chunk. Times are scaled down.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

import http.server  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from ai_services import openai_service as openai_mod  # noqa: E402
from ai_services.call_deadline import call_deadline  # noqa: E402

#: The gateway cuts off a request that stays silent this long (about 60 s
#: on api.openai.com).
GATEWAY_IDLE_S = 0.5
#: Delay between two streamed chunks: the whole answer takes far longer
#: than GATEWAY_IDLE_S, no gap between chunks does.
CHUNK_GAP_S = 0.2
ANSWER = ['{"sheet": ', '"step 1", ', '"step 2", ', '"step 3", ', '"done"}']
USAGE = {"prompt_tokens": 2700, "completion_tokens": 5, "total_tokens": 2705}


class _FakeOpenAI:
    """The OpenAI API behind its gateway, on 127.0.0.1 in its own thread.

    ``mode`` picks the behavior of chat completions:

    * ``gateway``: streams when asked to; a request that is not streamed
      gets HTTP 504 with ``Retry-After: 120`` after GATEWAY_IDLE_S;
    * ``always_504``: every request gets that 504;
    * ``stall``: streams one chunk, then goes silent;
    * ``endless``: streams chunks forever, never finishing;
    * ``midstream_error``: streams one chunk, then an ``error`` chunk of
      type ``server_error`` (for the first ``failures`` requests; later
      ones stream normally);
    * ``unverified``: refuses ``stream: true`` with HTTP 400 naming the
      ``stream`` parameter, as OpenAI answers an organization that is not
      verified to stream the model, and answers a request that is not
      streamed at once (``/v1/responses`` too).

    ``/v1/responses`` streams a Responses API answer.
    """

    def __init__(self):
        self.mode = "gateway"
        self.failures = 0
        self.requests: list = []
        self.closing = threading.Event()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):  # noqa: N802 (http.server API)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                if fake.mode == "unverified":
                    return fake._unverified(self, body)
                if self.path.endswith("/responses"):
                    return fake._responses(self, body)
                if fake.mode == "always_504" or not body.get("stream"):
                    fake.closing.wait(GATEWAY_IDLE_S)
                    payload = b'{"error": {"message": "Gateway Timeout"}}'
                    self.send_response(504)
                    self.send_header("Retry-After", "120")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                fake._stream_chat(self, body)

            def log_message(self, *args):  # quiet
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self._server.server_port}/v1"

    def start(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.closing.set()
        self._server.shutdown()
        self._server.server_close()

    @staticmethod
    def _open_stream(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()

    @staticmethod
    def _send(handler, event):
        data = event if isinstance(event, str) else json.dumps(event)
        handler.wfile.write(f"data: {data}\n\n".encode())
        handler.wfile.flush()

    def _stream_chat(self, handler, body):
        base = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0, "model": body["model"]}
        self._open_stream(handler)
        try:
            if self.mode == "endless":
                while not self.closing.wait(CHUNK_GAP_S):
                    self._send(handler, {**base, "choices": [{"index": 0, "delta": {"content": "x"}}]})
                return
            for i, text in enumerate(ANSWER):
                self.closing.wait(CHUNK_GAP_S)
                self._send(handler, {**base, "choices": [{"index": 0, "delta": {"content": text}}]})
                if self.mode == "midstream_error" and len(self.requests) <= self.failures:
                    self._send(handler, {"error": {
                        "type": "server_error",
                        "code": None,
                        "message": "The server had an error while processing your request.",
                    }})
                    return
                if self.mode == "stall" and i == 0:
                    self.closing.wait(30)
                    return
            self._send(handler, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            if (body.get("stream_options") or {}).get("include_usage"):
                self._send(handler, {**base, "choices": [], "usage": USAGE})
            self._send(handler, "[DONE]")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _unverified(self, handler, body):
        if body.get("stream"):
            status, payload = 400, {
                "error": {
                    "message": "Your organization must be verified to stream this model.",
                    "type": "invalid_request_error",
                    "param": "stream",
                    "code": "unsupported_value",
                }
            }
        elif "input" in body:
            status, payload = 200, _response_body(body["model"])
        else:
            status, payload = 200, {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "".join(ANSWER)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": USAGE,
            }
        data = json.dumps(payload).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def _responses(self, handler, body):
        if not body.get("stream"):
            self.closing.wait(GATEWAY_IDLE_S)
            handler.send_response(504)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        response = _response_body(body["model"])
        self._open_stream(handler)
        self.closing.wait(GATEWAY_IDLE_S * 2)  # longer than a silent request may take
        self._send(handler, {"type": "response.completed", "sequence_number": 1, "response": response})


def _response_body(model):
    """A completed Responses API answer."""
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": model,
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "".join(ANSWER), "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 2700,
            "output_tokens": 5,
            "total_tokens": 2705,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }


@pytest.fixture()
def fake_openai(monkeypatch):
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    server = _FakeOpenAI().start()
    yield server
    server.stop()


@pytest.fixture()
def recorded_sleeps(monkeypatch):
    delays: list = []
    monkeypatch.setattr(openai_mod, "_sleep", delays.append)
    return delays


def _service(server):
    service = openai_mod.OpenAIService(api_key="sk-test")
    service.client = openai_mod.openai_client("sk-test").with_options(base_url=server.base_url)
    return service


def test_an_answer_slower_than_the_gateway_arrives_when_it_streams(fake_openai, recorded_sleeps):
    started = time.monotonic()
    result = _service(fake_openai).generate("Erzeuge den Bogen", "system", model_name="gpt-5.6-luna", max_tokens=32000)
    elapsed = time.monotonic() - started

    assert result["success"] is True, result.get("error")
    assert elapsed > 2 * GATEWAY_IDLE_S  # longer than a silent request survives
    assert result["content"] == "".join(ANSWER)
    assert result["usage"] == USAGE
    assert result["metadata"]["finish_reason"] == "stop"
    assert result["metadata"]["streamed"] is True
    assert result["metadata"]["retry_count"] == 0
    [request] = fake_openai.requests
    assert request["stream"] is True
    assert request["stream_options"] == {"include_usage": True}
    assert request["max_completion_tokens"] == 32000
    assert recorded_sleeps == []


def test_the_structured_judge_call_streams_too(fake_openai, recorded_sleeps):
    schema = {"type": "object", "properties": {"sheet": {"type": "string"}}, "required": ["sheet"]}
    result = _service(fake_openai).generate_structured(
        "Bewerte", "system", schema, model_name="gpt-5.6-luna", max_tokens=4000
    )

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["usage"] == USAGE
    assert result["metadata"]["structured_output"] is True
    assert result["metadata"]["streamed"] is True
    [request] = fake_openai.requests
    assert request["stream"] is True
    assert request["response_format"]["json_schema"]["schema"] == schema


def test_a_gateway_timeout_is_retried_once_without_the_sdk_waiting_retry_after(
    fake_openai, recorded_sleeps
):
    fake_openai.mode = "always_504"
    started = time.monotonic()
    result = _service(fake_openai).generate("q", "s", model_name="gpt-5.6-luna")
    elapsed = time.monotonic() - started

    assert result["success"] is False
    # One retry by the service under the one-retry rule for timeouts; the
    # SDK retries nothing on its own and never waits the 120 s Retry-After.
    assert len(fake_openai.requests) == 2
    assert len(recorded_sleeps) == 1 and recorded_sleeps[0] < 60
    assert elapsed < 5 * GATEWAY_IDLE_S
    assert result["metadata"]["error_type"] == "timeout"
    assert result["metadata"]["retry_count"] == 2
    # Callers with a retry loop of their own (sheet generation, judges)
    # stop here instead of waiting out the gateway again.
    assert result["metadata"]["retryable"] is False
    assert result["metadata"]["retry_stop_reason"] == "timeout_retried"


def test_a_stream_that_goes_silent_times_out_on_the_silence(fake_openai, recorded_sleeps, monkeypatch):
    monkeypatch.setattr(openai_mod, "SILENCE_TIMEOUT_SECONDS", 1)
    fake_openai.mode = "stall"
    result = _service(fake_openai).generate("q", "s", model_name="gpt-5.6-luna")

    assert result["success"] is False
    assert result["error"] == "OpenAI call timed out: the endpoint sent nothing for 1 s mid-answer"
    assert result["metadata"]["retryable"] is False
    assert len(fake_openai.requests) == 2


def test_the_job_deadline_ends_a_stream_that_never_finishes(fake_openai, recorded_sleeps, monkeypatch):
    from ai_services import call_deadline as deadline_mod

    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    fake_openai.mode = "endless"
    started = time.monotonic()
    with call_deadline(2.0):
        result = _service(fake_openai).generate("q", "s", model_name="gpt-5.6-luna")
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert result["error"].startswith(
        "OpenAI call timed out: the call ran into the job's time limit"
    )
    # The first attempt used the time up to the deadline; no second one was
    # started, it could not have finished.
    assert len(fake_openai.requests) == 1
    assert elapsed < 4


def test_a_pro_model_streams_its_responses_api_call(fake_openai, recorded_sleeps):
    result = _service(fake_openai).generate("q", "s", model_name="gpt-5.5-pro", max_tokens=4000)

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["metadata"]["api_endpoint"] == "responses"
    assert result["usage"]["prompt_tokens"] == 2700
    [request] = fake_openai.requests
    assert request["stream"] is True


def test_the_sdk_clients_do_not_retry_on_their_own():
    from ai_services.user_aware_ai_service import UserSpecificOpenAIService

    assert openai_mod.OpenAIService(api_key="sk-test").client.max_retries == 0
    assert UserSpecificOpenAIService("sk-test").client.max_retries == 0


@pytest.mark.parametrize("structured", [False, True], ids=["generate", "structured"])
def test_a_model_the_api_refuses_to_stream_is_asked_again_without_streaming(
    fake_openai, recorded_sleeps, structured, caplog
):
    # Before streaming, such a call worked: streaming must not break it.
    fake_openai.mode = "unverified"
    service = _service(fake_openai)
    with caplog.at_level("INFO", logger=openai_mod.logger.name):
        if structured:
            schema = {"type": "object", "properties": {"sheet": {"type": "string"}}}
            result = service.generate_structured("q", "s", schema, model_name="o3")
        else:
            result = service.generate("q", "s", model_name="o3")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["usage"] == USAGE
    assert result["metadata"]["finish_reason"] == "stop"
    assert result["metadata"]["streamed"] is False
    assert "usage_source" not in result["metadata"]
    assert result["metadata"]["retry_count"] == 0
    streamed, unstreamed = fake_openai.requests
    assert streamed["stream"] is True
    assert "stream" not in unstreamed and "stream_options" not in unstreamed
    assert {k: v for k, v in streamed.items() if k not in ("stream", "stream_options")} == unstreamed
    assert recorded_sleeps == []
    assert sum("without streaming" in r.getMessage() for r in caplog.records) == 1


def test_a_pro_model_the_api_refuses_to_stream_is_asked_again_without_streaming(
    fake_openai, recorded_sleeps
):
    fake_openai.mode = "unverified"
    result = _service(fake_openai).generate("q", "s", model_name="o3-pro", max_tokens=4000)

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["usage"]["prompt_tokens"] == 2700
    assert result["metadata"]["api_endpoint"] == "responses"
    assert result["metadata"]["streamed"] is False
    streamed, unstreamed = fake_openai.requests
    assert streamed["stream"] is True
    assert "stream" not in unstreamed


def test_a_server_error_inside_the_stream_is_retried_once(fake_openai, recorded_sleeps):
    fake_openai.mode = "midstream_error"
    fake_openai.failures = 1
    result = _service(fake_openai).generate("q", "s", model_name="gpt-5.6-luna")

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert result["metadata"]["retry_count"] == 1
    assert len(fake_openai.requests) == 2
    assert len(recorded_sleeps) == 1


def test_a_server_error_inside_every_stream_stops_after_one_retry(fake_openai, recorded_sleeps):
    fake_openai.mode = "midstream_error"
    fake_openai.failures = 99
    result = _service(fake_openai).generate("q", "s", model_name="gpt-5.6-luna")

    assert result["success"] is False
    assert "server_error" in result["error"]
    assert len(fake_openai.requests) == 2
    assert len(recorded_sleeps) == 1
    # The retry is spent, so a caller's own retry loop stops too.
    assert result["metadata"]["retryable"] is False
    assert result["metadata"]["retry_stop_reason"] == "transient_retried"
