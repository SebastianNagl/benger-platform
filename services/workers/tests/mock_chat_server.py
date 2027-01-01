"""A local OpenAI-compatible chat-completions server for tests.

It records the raw body of every request and answers from a queue of
scripted replies, so a test can compare what a provider client recorded as
sent (``ai_services.request_capture``) with the bytes the server received.
A request with ``stream: true`` gets its reply as server-sent events, as
the OpenAI API sends them.
"""

from __future__ import annotations

import http.server
import json
import threading
from contextlib import contextmanager
from typing import Callable, Iterator, List, Optional


class MockChatServer:
    def __init__(self) -> None:
        self.bodies: List[bytes] = []
        self.paths: List[str] = []
        self.replies: List[dict] = []
        #: Called with each request's body before the reply goes out, to act
        #: while the client waits for the answer.
        self.on_request: Optional[Callable[[dict], None]] = None
        #: The reply to every request once the queue is empty (``always``).
        self.default_reply: Optional[dict] = None
        self._server: Optional[http.server.HTTPServer] = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}"

    def reply(
        self,
        content: str,
        *,
        finish_reason: str = "stop",
        prompt_tokens: int = 10,
        completion_tokens: int = 5,
        reasoning: Optional[str] = None,
    ) -> None:
        message = {"role": "assistant", "content": content}
        if reasoning is not None:
            message["reasoning_content"] = reasoning
        self.replies.append(
            {
                "id": f"chatcmpl-{len(self.replies)}",
                "object": "chat.completion",
                "created": 0,
                "model": "mock",
                "choices": [
                    {"index": 0, "message": message, "finish_reason": finish_reason}
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            }
        )

    def always(self, content: str, *, prompt_tokens: int = 10, completion_tokens: int = 5) -> None:
        """Answer every request without a queued reply with ``content`` (a
        load test sends many requests at once, in no fixed order)."""
        self.reply(content, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
        self.default_reply = self.replies.pop()

    def fail(self, status: int, message: str, *, code: Optional[str] = None) -> None:
        """Answer the next request with an HTTP error and an OpenAI-style body."""
        self.replies.append(
            {
                "__status__": status,
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "param": "messages",
                    "code": code,
                },
            }
        )

    def json_bodies(self) -> List[dict]:
        return [json.loads(body) for body in self.bodies]

    def _handler(self):
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 (http.server API)
                length = int(self.headers.get("Content-Length") or 0)
                server.bodies.append(self.rfile.read(length))
                server.paths.append(self.path)
                if server.on_request is not None:
                    server.on_request(json.loads(server.bodies[-1]))
                reply = (
                    server.replies.pop(0)
                    if server.replies
                    else dict(server.default_reply)
                    if server.default_reply is not None
                    else {
                        "choices": [
                            {"message": {"content": ""}, "finish_reason": "stop"}
                        ],
                        "usage": {},
                    }
                )
                status = reply.pop("__status__", 200)
                try:
                    streamed = bool(json.loads(server.bodies[-1]).get("stream"))
                except ValueError:
                    streamed = False
                if streamed and status == 200:
                    payload = (
                        _response_event_stream(reply)
                        if self.path.endswith("/responses")
                        else _event_stream(reply)
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                payload = json.dumps(reply).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):  # quiet
                pass

        return Handler

    def start(self) -> "MockChatServer":
        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self._handler()
        )
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def _event_stream(reply: dict) -> bytes:
    """``reply`` (a chat completion) as the server-sent events of a
    streamed answer: the message as one delta, the finish reason, the usage
    chunk and ``[DONE]``."""
    base = {
        "id": reply.get("id", "chatcmpl-stream"),
        "object": "chat.completion.chunk",
        "created": 0,
        "model": reply.get("model", "mock"),
    }
    choice = (reply.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    events = [
        {**base, "choices": [{"index": 0, "delta": message, "finish_reason": None}]},
        {
            **base,
            "choices": [
                {"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason", "stop")}
            ],
        },
    ]
    if reply.get("usage"):
        events.append({**base, "choices": [], "usage": reply["usage"]})
    lines = [f"data: {json.dumps(event)}\n\n" for event in events]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def _response_event_stream(reply: dict) -> bytes:
    """``reply`` (a chat completion) as a streamed Responses API answer: the
    ``response.completed`` event carrying the whole response."""
    choice = (reply.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or ""
    usage = reply.get("usage") or {}
    response = {
        "id": "resp_mock",
        "object": "response",
        "created_at": 0,
        "model": reply.get("model", "mock"),
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_mock",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }
    event = {"type": "response.completed", "sequence_number": 0, "response": response}
    return f"data: {json.dumps(event)}\n\n".encode("utf-8")


@contextmanager
def mock_chat_server() -> Iterator[MockChatServer]:
    server = MockChatServer().start()
    try:
        yield server
    finally:
        server.stop()
