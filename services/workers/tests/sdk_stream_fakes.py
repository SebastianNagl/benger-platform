"""Streamed SDK returns for tests that stub the Anthropic, Google or Mistral
client.

These services stream their calls (``messages.stream``,
``models.generate_content_stream``, ``chat.stream``), so a stubbed client
method returns what the SDK would stream, not one response object. These
helpers turn the non-streamed response a test builds into that stream; the
service collects it back into the same response, so the parsing under test
is unchanged.
"""

from __future__ import annotations

import types
from typing import Any, List


class AnthropicStream:
    """What ``client.messages.stream(...)`` returns: a context manager over
    the stream events whose ``get_final_message()`` is the accumulated
    message, here the non-streamed ``message`` a test built."""

    def __init__(self, message: Any) -> None:
        self._message = message

    def __enter__(self) -> "AnthropicStream":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def __iter__(self):
        return iter([types.SimpleNamespace(type="message_stop")])

    def get_final_message(self) -> Any:
        return self._message


def anthropic_stream(message: Any) -> AnthropicStream:
    return AnthropicStream(message)


def google_stream(*responses: Any) -> List[Any]:
    """What ``client.models.generate_content_stream(...)`` yields: the
    chunks, here each a response a test built (one non-streamed response is
    a stream of one chunk)."""
    return list(responses)


def mistral_stream(response: Any) -> List[Any]:
    """What ``client.chat.stream(...)`` yields for the non-streamed
    ``chat.complete`` ``response`` a test built: one ``CompletionEvent``
    whose chunk carries the whole message as its delta, the finish reason
    and the usage."""
    choices = [
        types.SimpleNamespace(
            index=0,
            delta=types.SimpleNamespace(content=choice.message.content),
            finish_reason=choice.finish_reason,
        )
        for choice in (getattr(response, "choices", None) or [])[:1]
    ]
    chunk = types.SimpleNamespace(choices=choices, usage=getattr(response, "usage", None))
    return [types.SimpleNamespace(data=chunk)]
