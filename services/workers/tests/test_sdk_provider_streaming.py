"""The Anthropic, Google and Mistral calls stream, end to end over real HTTP.

Long OpenAI sheet generations failed because a gateway on the way cut off a
call that was not streamed: such a call sends no byte until the whole answer
is done, and the gateway answered the silent request with HTTP 504 after
about a minute. The OpenAI and custom-model calls stream since; these tests
pin the same for the other SDK providers.

Each test runs the real SDK client (anthropic, google-genai, mistralai)
against a fake API on 127.0.0.1 that behaves like such a gateway: a request
that is not streamed gets HTTP 504 once it has been silent for
GATEWAY_IDLE_S, while a streamed one gets its answer chunk by chunk, each
chunk well inside that limit but the whole answer far longer. Times are
scaled down.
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

from ai_services import base_service as base_mod  # noqa: E402
from ai_services.anthropic_service import AnthropicService  # noqa: E402
from ai_services.call_deadline import call_deadline  # noqa: E402
from ai_services.google_service import GoogleService  # noqa: E402
from ai_services.mistral_service import MistralService  # noqa: E402

#: The gateway cuts off a request that stays silent this long.
GATEWAY_IDLE_S = 0.5
#: Delay between two streamed chunks: the whole answer takes far longer
#: than GATEWAY_IDLE_S, no gap between chunks does.
CHUNK_GAP_S = 0.2
ANSWER = ['{"sheet": ', '"step 1, ', 'step 2, ', 'step 3, ', 'done"}']
THOUGHTS = ["First I read ", "the case, ", "then the rubric."]
PROMPT_TOKENS = 2700
COMPLETION_TOKENS = 5
USAGE = {
    "prompt_tokens": PROMPT_TOKENS,
    "completion_tokens": COMPLETION_TOKENS,
    "total_tokens": PROMPT_TOKENS + COMPLETION_TOKENS,
}
SCHEMA = {"type": "object", "properties": {"sheet": {"type": "string"}}, "required": ["sheet"]}


class _FakeAPI:
    """The Anthropic, Gemini and Mistral APIs behind a gateway, on 127.0.0.1
    in their own thread; the request path says which API is asked.

    ``mode`` picks the behavior:

    * ``gateway``: streams when asked to; a request that is not streamed
      gets HTTP 504 after GATEWAY_IDLE_S;
    * ``always_504``: every request gets that 504;
    * ``stall``: streams one chunk, then goes silent;
    * ``endless``: streams chunks forever, never finishing;
    * ``midstream_error``: streams one chunk, then the API's error event
      for an overloaded server (for the first ``failures`` requests; later
      ones stream normally);
    * ``cut``: streams one chunk, then closes the connection without
      finishing the answer.

    ``thinking`` adds reasoning before the answer (Anthropic thinking
    blocks, Gemini thought parts).
    """

    def __init__(self):
        self.mode = "gateway"
        self.failures = 0
        self.thinking = False
        self.requests: list = []
        self.paths: list = []
        self.closing = threading.Event()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):  # noqa: N802 (http.server API)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                fake.paths.append(self.path)
                if self.path.startswith("/v1/messages"):
                    streamed, write = bool(body.get("stream")), fake._anthropic
                elif ":streamGenerateContent" in self.path or ":generateContent" in self.path:
                    streamed, write = ":streamGenerateContent" in self.path, fake._google
                else:
                    streamed, write = bool(body.get("stream")), fake._mistral
                if fake.mode == "always_504" or not streamed:
                    fake.closing.wait(GATEWAY_IDLE_S)
                    payload = b'{"error": {"code": 504, "message": "Gateway Timeout"}}'
                    self.send_response(504)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    write(self, body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):  # quiet
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self._server.server_port}"

    def start(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.closing.set()
        self._server.shutdown()
        self._server.server_close()

    @staticmethod
    def _send(handler, data, event=None):
        text = data if isinstance(data, str) else json.dumps(data)
        head = f"event: {event}\n" if event else ""
        handler.wfile.write(f"{head}data: {text}\n\n".encode())
        handler.wfile.flush()

    def _pieces(self, handler, send_piece, send_error) -> bool:
        """Send the answer piece by piece in the current mode. False when
        the mode ended the stream early."""
        if self.mode == "endless":
            while not self.closing.wait(CHUNK_GAP_S):
                send_piece("x")
            return False
        for i, text in enumerate(ANSWER):
            self.closing.wait(CHUNK_GAP_S)
            send_piece(text)
            if i == 0 and self.mode == "midstream_error" and len(self.requests) <= self.failures:
                send_error()
                return False
            if i == 0 and self.mode == "stall":
                self.closing.wait(30)
                return False
            if i == 0 and self.mode == "cut":
                return False
        return True

    # ------------------------------------------------------------ Anthropic

    def _anthropic(self, handler, body):
        send = lambda event, data: self._send(handler, {"type": event, **data}, event)  # noqa: E731
        send("message_start", {"message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": PROMPT_TOKENS, "output_tokens": 1},
        }})
        index = 0
        if self.thinking:
            send("content_block_start", {"index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
            for thought in THOUGHTS:
                send("content_block_delta", {"index": 0, "delta": {"type": "thinking_delta", "thinking": thought}})
            send("content_block_delta", {"index": 0, "delta": {"type": "signature_delta", "signature": "sig"}})
            send("content_block_stop", {"index": 0})
            index = 1
        send("content_block_start", {"index": index, "content_block": {"type": "text", "text": ""}})
        finished = self._pieces(
            handler,
            lambda text: send("content_block_delta", {"index": index, "delta": {"type": "text_delta", "text": text}}),
            lambda: send("error", {"error": {"type": "overloaded_error", "message": "Overloaded"}}),
        )
        if not finished:
            return
        send("content_block_stop", {"index": index})
        send("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": COMPLETION_TOKENS}})
        send("message_stop", {})

    # --------------------------------------------------------------- Google

    def _google(self, handler, body):
        usage = {"promptTokenCount": PROMPT_TOKENS, "candidatesTokenCount": COMPLETION_TOKENS,
                 "totalTokenCount": PROMPT_TOKENS + COMPLETION_TOKENS}

        def chunk(parts, finish=None):
            candidate = {"content": {"role": "model", "parts": parts}, "index": 0}
            if finish:
                candidate["finishReason"] = finish
            return {"candidates": [candidate], "usageMetadata": usage, "modelVersion": "gemini"}

        if self.thinking:
            for thought in THOUGHTS:
                self._send(handler, chunk([{"text": thought, "thought": True}]))
        finished = self._pieces(
            handler,
            lambda text: self._send(handler, chunk([{"text": text}])),
            lambda: self._send(handler, {"error": {"code": 503, "message": "The model is overloaded.",
                                                   "status": "UNAVAILABLE"}}),
        )
        if finished:
            self._send(handler, chunk([{"text": ""}], finish="STOP"))

    # -------------------------------------------------------------- Mistral

    def _mistral(self, handler, body):
        base = {"id": "cmpl-1", "object": "chat.completion.chunk", "created": 0, "model": body["model"]}

        def chunk(delta, finish=None, usage=None):
            event = {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if usage:
                event["usage"] = usage
            return event

        finished = self._pieces(
            handler,
            lambda text: self._send(handler, chunk({"role": "assistant", "content": text})),
            lambda: self._send(handler, {"object": "error", "message": "Service unavailable",
                                         "type": "service_unavailable", "code": 503}),
        )
        if finished:
            self._send(handler, chunk({"content": ""}, finish="stop", usage=USAGE))
            self._send(handler, "[DONE]")


@pytest.fixture()
def fake_api(monkeypatch):
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    server = _FakeAPI().start()
    yield server
    server.stop()


@pytest.fixture()
def recorded_sleeps(monkeypatch):
    delays: list = []
    monkeypatch.setattr(base_mod, "_sleep", delays.append)
    return delays


def _anthropic(server):
    service = AnthropicService(api_key="sk-ant-test")
    service.client = service.client.with_options(base_url=server.base_url)
    return service


def _google(server):
    from google import genai
    from google.genai import types

    service = GoogleService(api_key="google-test")
    service.client = genai.Client(
        api_key="google-test", http_options=types.HttpOptions(base_url=server.base_url)
    )
    return service


def _mistral(server):
    try:
        from mistralai import Mistral
    except ImportError:  # pragma: no cover
        from mistralai.client import Mistral

    service = MistralService(api_key="mistral-test")
    service.client = Mistral(api_key="mistral-test", server_url=server.base_url)
    return service


PROVIDERS = [
    pytest.param(_anthropic, "claude-sonnet-4-6", id="anthropic"),
    pytest.param(_google, "gemini-2.5-flash", id="google"),
    pytest.param(_mistral, "mistral-large-latest", id="mistral"),
]

#: The label each provider's timeout message starts with.
LABELS = {_anthropic: "Anthropic", _google: "Google", _mistral: "Mistral"}


def _was_streamed(request, path):
    if path.startswith("/v1/messages") or "chat/completions" in path:
        return request.get("stream") is True
    return ":streamGenerateContent" in path


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_an_answer_slower_than_the_gateway_arrives_when_it_streams(make, model, fake_api, recorded_sleeps):
    started = time.monotonic()
    result = make(fake_api).generate("Erzeuge den Bogen", "system", model_name=model, max_tokens=8000)
    elapsed = time.monotonic() - started

    assert result["success"] is True, result.get("error")
    assert elapsed > 2 * GATEWAY_IDLE_S  # longer than a silent request survives
    assert result["content"] == "".join(ANSWER)
    assert result["usage"] == USAGE
    assert result["metadata"]["streamed"] is True
    assert result["metadata"]["retry_count"] == 0
    [request], [path] = fake_api.requests, fake_api.paths
    assert _was_streamed(request, path)
    assert recorded_sleeps == []


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_the_structured_judge_call_streams_too(make, model, fake_api, recorded_sleeps):
    result = make(fake_api).generate_structured(
        "Bewerte", "system", SCHEMA, model_name=model, max_tokens=4000
    )

    assert result["success"] is True, result.get("error")
    assert json.loads(result["content"]) == json.loads("".join(ANSWER))
    assert result["usage"] == USAGE
    assert result["metadata"]["structured_output"] is True
    assert result["metadata"]["streamed"] is True
    [request], [path] = fake_api.requests, fake_api.paths
    assert _was_streamed(request, path)


@pytest.mark.parametrize(
    "make, model",
    [p for p in PROVIDERS if p.id in ("anthropic", "google")],
)
def test_streamed_reasoning_is_stored_beside_the_answer(make, model, fake_api, recorded_sleeps):
    fake_api.thinking = True
    result = make(fake_api).generate(
        "q", "s", model_name=model, max_tokens=8000, thinking_budget=2048
    )

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    # The thought arrived in fragments; it is stored as the one block it is.
    assert result["reasoning"] == "".join(THOUGHTS)


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_a_gateway_timeout_is_retried_once(make, model, fake_api, recorded_sleeps):
    fake_api.mode = "always_504"
    result = make(fake_api).generate("q", "s", model_name=model)

    assert result["success"] is False
    assert len(fake_api.requests) == 2
    assert len(recorded_sleeps) == 1
    assert result["metadata"]["error_type"] == "timeout"
    assert result["metadata"]["retry_count"] == 2
    # Callers with a retry loop of their own (sheet generation, judges)
    # stop here instead of waiting out the gateway again.
    assert result["metadata"]["retryable"] is False
    assert result["metadata"]["retry_stop_reason"] == "timeout_retried"


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_a_stream_that_goes_silent_times_out_on_the_silence(make, model, fake_api, recorded_sleeps, monkeypatch):
    from ai_services import sdk_stream

    monkeypatch.setattr(sdk_stream, "SILENCE_TIMEOUT_SECONDS", 1)
    fake_api.mode = "stall"
    result = make(fake_api).generate("q", "s", model_name=model)

    assert result["success"] is False
    assert result["error"] == f"{LABELS[make]} call timed out: the endpoint sent nothing for 1 s mid-answer"
    assert result["metadata"]["retryable"] is False
    assert len(fake_api.requests) == 2


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_the_job_deadline_ends_a_stream_that_never_finishes(make, model, fake_api, recorded_sleeps, monkeypatch):
    from ai_services import call_deadline as deadline_mod

    monkeypatch.setattr(deadline_mod, "MIN_CALL_SECONDS", 0.5)
    fake_api.mode = "endless"
    started = time.monotonic()
    with call_deadline(2.0):
        result = make(fake_api).generate("q", "s", model_name=model)
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert result["error"].startswith(
        f"{LABELS[make]} call timed out: the call ran into the job's time limit"
    )
    # The first attempt used the time up to the deadline; no second one was
    # started, it could not have finished.
    assert len(fake_api.requests) == 1
    assert elapsed < 4


@pytest.mark.parametrize("make, model", [p for p in PROVIDERS if p.id in ("anthropic", "google")])
def test_a_server_error_inside_the_stream_is_retried_once(make, model, fake_api, recorded_sleeps):
    fake_api.mode = "midstream_error"
    fake_api.failures = 1
    result = make(fake_api).generate("q", "s", model_name=model)

    assert result["success"] is True, result.get("error")
    assert result["content"] == "".join(ANSWER)
    assert len(fake_api.requests) == 2
    assert result["metadata"]["retry_count"] == 1


@pytest.mark.parametrize("make, model", PROVIDERS)
def test_a_stream_cut_before_the_answer_is_complete_is_retried(make, model, fake_api, recorded_sleeps):
    fake_api.mode = "cut"
    result = make(fake_api).generate("q", "s", model_name=model)

    assert result["success"] is False
    assert "stream ended before the answer was complete" in result["error"]
    # A transient error other than a rate limit gets one retry.
    assert len(fake_api.requests) == 2
    assert result["metadata"]["retryable"] is False
    assert result["metadata"]["retry_stop_reason"] == "transient_retried"


def test_the_sdk_clients_do_not_retry_on_their_own():
    from ai_services.user_aware_ai_service import UserSpecificAnthropicService

    assert AnthropicService(api_key="sk-ant-test").client.max_retries == 0
    assert UserSpecificAnthropicService("sk-ant-test").client.max_retries == 0
