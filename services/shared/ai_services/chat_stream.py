"""A streamed chat completion, collected into the shape of a non-streamed one.

Both chat-completions clients stream their answers: the custom
OpenAI-compatible endpoints (server-sent events read by hand, see
``openai_compatible_service``) and the OpenAI API (chunks from the SDK, see
``openai_service``). A long answer that is not streamed sends no byte until
it is done, and a gateway on the way (api.openai.com's, or a proxy in front
of a self-hosted model) cuts such a silent request off with HTTP 504.

:class:`ChatCompletionStream` takes the decoded chunks, one dict each, and
returns ``choices[0].message`` with the joined ``content``,
``reasoning_content`` and ``refusal`` (and the ``tool_calls`` put together
from their deltas, when the model called tools), the ``finish_reason``, the ``usage``
of the final chunk (sent when the request asks for
``stream_options.include_usage``) and the ``model``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from .base_service import RetryableUpstreamError
from .tool_calls import ChatToolCallDeltas

logger = logging.getLogger(__name__)


def stream_error(error: Any) -> Exception:
    """The exception for an ``error`` event inside a stream: retryable when
    its code is 429 or 5xx, like the same status on the response head."""
    if not isinstance(error, dict):
        return Exception(f"Stream error: {str(error)[:500]}")
    message = str(error.get("message") or error.get("type") or "unknown")[:500]
    code = error.get("code")
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if isinstance(code, int) and not isinstance(code, bool):
        text = f"HTTP {code}: stream error: {message}"
        if code == 429 or code >= 500:
            return RetryableUpstreamError(text, status=code)
        return Exception(text)
    return Exception(f"Stream error: {message}")


class ChatCompletionStream:
    """The chunks of one streamed chat completion seen so far.

    ``label`` names the client in the error raised for an answer that ended
    early ("Custom model", "OpenAI").
    """

    def __init__(self, label: str) -> None:
        self.label = label
        self._content: List[str] = []
        self._reasoning: List[str] = []
        self._refusal: List[str] = []
        self.finish_reason: Optional[str] = None
        self.usage: Optional[Dict[str, Any]] = None
        self.model: Optional[str] = None
        #: Chunks that carried answer or reasoning text, or a tool call.
        self.text_chunks = 0
        self._tool_calls = ChatToolCallDeltas()

    def add(self, event: Any) -> None:
        """Take one decoded chunk. An ``error`` event raises."""
        if not isinstance(event, dict):
            return
        if event.get("error") is not None:
            raise stream_error(event["error"])
        if event.get("usage"):
            self.usage = event["usage"]
        if event.get("model"):
            self.model = event["model"]
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict) or (choice.get("index") or 0) != 0:
                continue
            delta = choice.get("delta") or {}
            text = delta.get("content")
            # The reasoning field has two names; a server that sends both
            # sends the same text, so the first non-empty one counts.
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            refusal = delta.get("refusal")
            has_text = isinstance(text, str) and bool(text)
            has_thought = isinstance(thought, str) and bool(thought)
            if has_text:
                self._content.append(text)
            if has_thought:
                self._reasoning.append(thought)
            if isinstance(refusal, str) and refusal:
                self._refusal.append(refusal)
            calls = delta.get("tool_calls")
            if calls:
                self._tool_calls.add(calls)
            if has_text or has_thought or calls:
                self.text_chunks += 1
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]

    def result(self, done: bool = False) -> Dict[str, Any]:
        """The answer in the shape of a non-streamed chat completion.

        ``done``: the stream ended with ``[DONE]``. A stream that closed
        before a ``finish_reason`` or ``[DONE]`` raises a retryable error,
        since its answer is incomplete.
        """
        if not done and self.finish_reason is None:
            raise RetryableUpstreamError(
                f"{self.label} stream ended before the answer was complete"
            )
        message: Dict[str, Any] = {
            "content": "".join(self._content),
            "reasoning_content": "".join(self._reasoning) or None,
            "refusal": "".join(self._refusal) or None,
        }
        calls = self._tool_calls.message_calls()
        if calls:
            message["tool_calls"] = calls
        return {
            "choices": [
                {
                    "message": message,
                    "finish_reason": self.finish_reason,
                }
            ],
            "usage": self.usage,
            "model": self.model,
        }

    def usage_or_chunk_count(self) -> Tuple[Dict[str, Any], Optional[str]]:
        """(usage, usage_source). Without a usage chunk, each streamed text
        chunk counts as about one completion token (true of vLLM, SGLang and
        llama.cpp; the prompt is not counted) and the source is
        ``"stream_chunks"``; else the source is None."""
        if self.usage:
            return dict(self.usage), None
        return {"prompt_tokens": 0, "completion_tokens": self.text_chunks}, "stream_chunks"
