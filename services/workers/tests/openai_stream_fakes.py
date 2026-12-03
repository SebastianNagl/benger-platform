"""Streamed OpenAI SDK returns for tests that stub the SDK client.

The OpenAI service streams its calls (``stream: true``), so a stubbed
``chat.completions.create`` or ``responses.create`` returns the events the
SDK would yield, not one response object. These helpers turn the body of a
non-streamed answer into those events.
"""

from __future__ import annotations

from typing import Any, Dict, List


def chat_chunks(completion: Dict[str, Any]) -> List[Any]:
    """The ``ChatCompletionChunk`` objects of a streamed answer equal to
    the non-streamed chat completion ``completion`` (a dict): one chunk with
    the message as its delta, one with the finish reason, and the usage
    chunk ``stream_options.include_usage`` adds."""
    from openai.types.chat import ChatCompletionChunk

    base = {
        "id": completion.get("id", "chatcmpl-test"),
        "object": "chat.completion.chunk",
        "created": completion.get("created", 0),
        "model": completion.get("model", "gpt"),
    }
    choice = completion["choices"][0]
    delta = {k: v for k, v in choice["message"].items() if v is not None}
    events = [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]},
    ]
    if completion.get("usage"):
        events.append({**base, "choices": [], "usage": completion["usage"]})
    return [ChatCompletionChunk.model_validate(event) for event in events]


def chat_completion(
    content: Any = "hello world",
    *,
    finish_reason: str = "stop",
    refusal: Any = None,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    total_tokens: int = 15,
) -> List[Any]:
    """:func:`chat_chunks` of a one-message answer."""
    return chat_chunks(
        {
            "choices": [
                {
                    "message": {"role": "assistant", "content": content, "refusal": refusal},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
        }
    )


def response_events(response: Dict[str, Any]) -> List[Any]:
    """The Responses API stream that ends in ``response`` (a dict): the
    ``response.completed`` event that carries it."""
    from openai.types.responses import ResponseCompletedEvent

    return [
        ResponseCompletedEvent.model_validate(
            {"type": "response.completed", "sequence_number": 0, "response": response}
        )
    ]
