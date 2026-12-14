"""A streamed answer parses to exactly what the same answer did unstreamed.

The Anthropic, Google and Mistral services stream every call and collect the
stream back into the response the non-streamed call returns, then parse it
as before. These tests stream recorded non-streamed answers (the provider
fixtures, with reasoning) in small fragments, as the APIs do, and compare
the service result with the result of the whole response handed over in one
piece: answer, reasoning, usage, cost, finish reason and the flags derived
from them must match exactly, on the text and the structured path.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.pop("E2E_TEST_MODE", None)

import copy  # noqa: E402
import json  # noqa: E402
import pathlib  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

from ai_services.anthropic_service import AnthropicService  # noqa: E402
from ai_services.google_service import GoogleService  # noqa: E402
from ai_services.mistral_service import MistralService  # noqa: E402
from sdk_stream_fakes import anthropic_stream, google_stream, mistral_stream  # noqa: E402

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "provider_reasoning"
#: Size of the text fragments the answers are streamed in.
FRAGMENT = 4
#: Result fields that differ between two calls of the same answer.
_PER_CALL = {"timestamp", "created_at", "response_time_ms"}


def _fixture(name: str) -> dict:
    body = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body.pop("_source", None)
    return body


def _pieces(text: str):
    return [text[i:i + FRAGMENT] for i in range(0, len(text), FRAGMENT)] or [""]


def _comparable(result: dict) -> dict:
    result = copy.deepcopy(result)
    for key in _PER_CALL:
        result["metadata"].pop(key, None)
    return result


def _call(svc, structured: bool, model: str) -> dict:
    if structured:
        return svc.generate_structured(
            prompt="p", system_prompt="s", json_schema={"type": "object"}, model_name=model
        )
    return svc.generate(prompt="p", system_prompt="s", model_name=model, thinking_budget=1024)


# --------------------------------------------------------------------------
# Anthropic: the real SDK accumulates the server-sent events.
# --------------------------------------------------------------------------


def _anthropic_events(message: dict):
    """The server-sent events of ``message`` streamed: every text, thinking
    and signature in fragments, the stop reason and output tokens in
    ``message_delta``."""
    start = {**message, "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": {**message["usage"], "output_tokens": 1}}
    events = [("message_start", {"type": "message_start", "message": start})]
    for index, block in enumerate(message["content"]):
        kind = block["type"]
        empty = {"thinking": {"type": "thinking", "thinking": "", "signature": ""},
                 "text": {"type": "text", "text": ""}}.get(kind, block)
        events.append(("content_block_start", {"type": "content_block_start", "index": index, "content_block": empty}))
        deltas = []
        if kind == "thinking":
            deltas = [{"type": "thinking_delta", "thinking": p} for p in _pieces(block["thinking"])]
            deltas.append({"type": "signature_delta", "signature": block["signature"]})
        elif kind == "text":
            deltas = [{"type": "text_delta", "text": p} for p in _pieces(block["text"])]
        for delta in deltas:
            events.append(("content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}))
        events.append(("content_block_stop", {"type": "content_block_stop", "index": index}))
    events.append(("message_delta", {"type": "message_delta",
                                     "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                                     "usage": {"output_tokens": message["usage"]["output_tokens"]}}))
    events.append(("message_stop", {"type": "message_stop"}))
    return events


def _anthropic_sse_client(events):
    import anthropic
    import httpx2

    payload = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)

    def handler(request):
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=payload.encode()
        )

    return anthropic.Anthropic(
        api_key="sk-ant-test", max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


@pytest.mark.parametrize("structured", [False, True], ids=["text", "structured"])
@pytest.mark.parametrize("fixture", ["anthropic_thinking", "anthropic_plain"])
def test_anthropic_streamed_equals_whole(fixture, structured):
    from anthropic.types import Message

    body = _fixture(fixture)
    whole = AnthropicService(api_key="sk-ant-test")
    whole.client = MagicMock()
    whole.client.messages.stream.return_value = anthropic_stream(Message.model_validate(body))
    streamed = AnthropicService(api_key="sk-ant-test")
    streamed.client = _anthropic_sse_client(_anthropic_events(body))

    expected = _call(whole, structured, "claude-sonnet-4-5")
    result = _call(streamed, structured, "claude-sonnet-4-5")

    assert result["success"] is True, result.get("error")
    assert _comparable(result) == _comparable(expected)
    assert result["usage"] == {
        "prompt_tokens": body["usage"]["input_tokens"],
        "completion_tokens": body["usage"]["output_tokens"],
        "total_tokens": body["usage"]["input_tokens"] + body["usage"]["output_tokens"],
    }


# --------------------------------------------------------------------------
# Google: chunks of the genai SDK's own response type.
# --------------------------------------------------------------------------


def _google_chunks(body: dict):
    """``body`` as the chunks of ``streamGenerateContent``: each part's text
    in fragments, one per chunk, the running usage in every chunk and the
    finish reason in the last one."""
    from google.genai import types as gtypes

    candidate = body["candidates"][0]
    chunks = []
    for part in candidate["content"]["parts"]:
        for piece in _pieces(part["text"]):
            fragment = {**part, "text": piece}
            chunks.append({"candidates": [{"content": {"role": "model", "parts": [fragment]}, "index": 0}],
                           "usageMetadata": body["usageMetadata"], "modelVersion": body["modelVersion"],
                           "responseId": body["responseId"]})
    chunks[-1]["candidates"][0]["finishReason"] = candidate["finishReason"]
    return [gtypes.GenerateContentResponse.model_validate(c) for c in chunks]


@pytest.mark.parametrize("structured", [False, True], ids=["text", "structured"])
def test_google_streamed_equals_whole(structured):
    from google.genai import types as gtypes

    body = _fixture("google_thought_parts")
    if structured:
        answer = body["candidates"][0]["content"]["parts"][1]
        answer["text"] = '{"anspruch": "besteht", "norm": "§ 280 Abs. 1 BGB"}'
    whole = GoogleService(api_key="google-test")
    whole.client = MagicMock()
    whole.client.models.generate_content_stream.return_value = google_stream(
        gtypes.GenerateContentResponse.model_validate(body)
    )
    streamed = GoogleService(api_key="google-test")
    streamed.client = MagicMock()
    chunks = _google_chunks(body)
    assert len(chunks) > 5
    streamed.client.models.generate_content_stream.return_value = google_stream(*chunks)

    expected = _call(whole, structured, "gemini-2.5-flash")
    result = _call(streamed, structured, "gemini-2.5-flash")

    assert result["success"] is True, result.get("error")
    assert _comparable(result) == _comparable(expected)
    assert result["reasoning"] == body["candidates"][0]["content"]["parts"][0]["text"]
    assert result["usage"] == {
        "prompt_tokens": 150,
        "completion_tokens": 12,
        "total_tokens": 420,
        # The thinking tokens Gemini reports beside the answer.
        "reasoning_tokens": 258,
    }


def test_google_prompt_block_in_a_stream_is_still_a_content_filter_error():
    from google.genai import types as gtypes

    svc = GoogleService(api_key="google-test")
    svc.client = MagicMock()
    svc.client.models.generate_content_stream.return_value = google_stream(
        gtypes.GenerateContentResponse.model_validate(
            {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"},
             "usageMetadata": {"promptTokenCount": 9, "totalTokenCount": 9}}
        )
    )
    result = svc.generate(prompt="p", model_name="gemini-2.5-flash")

    assert result["success"] is False
    assert result["metadata"]["error_type"] == "content_filter"
    assert result["metadata"]["retryable"] is False


# --------------------------------------------------------------------------
# Mistral: CompletionEvents of the mistralai SDK.
# --------------------------------------------------------------------------


def _mistral_events(body: dict):
    """``body`` as the events of ``chat.stream``: string content in
    fragments, or list content (Magistral) as one thinking or text chunk
    per fragment; the finish reason and usage in the last event."""
    from mistralai.client import models as mmodels

    choice = body["choices"][0]
    content = choice["message"]["content"]
    deltas = []
    if isinstance(content, str):
        deltas = [{"content": p} for p in _pieces(content)]
    else:
        for item in content:
            if item["type"] == "thinking":
                text = "".join(inner["text"] for inner in item["thinking"])
                deltas += [{"content": [{"type": "thinking", "thinking": [{"type": "text", "text": p}]}]}
                           for p in _pieces(text)]
            else:
                deltas += [{"content": [{"type": "text", "text": p}]} for p in _pieces(item["text"])]
    base = {"id": body["id"], "object": "chat.completion.chunk", "created": 0, "model": body["model"]}
    events = [{"data": {**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]}} for d in deltas]
    events.append({"data": {**base, "choices": [{"index": 0, "delta": {"content": ""},
                                                 "finish_reason": choice["finish_reason"]}],
                            "usage": body["usage"]}})
    return [mmodels.CompletionEvent.model_validate(e) for e in events]


@pytest.mark.parametrize("structured", [False, True], ids=["text", "structured"])
@pytest.mark.parametrize("shape", ["magistral_list", "plain_string"])
def test_mistral_streamed_equals_whole(shape, structured):
    from mistralai.client import models as mmodels

    body = _fixture("mistral_magistral_thinking")
    answer = '{"vertrag": "zustande gekommen"}' if structured else "  Ein Kaufvertrag ist zustande gekommen.  "
    if shape == "plain_string":
        body["choices"][0]["message"]["content"] = answer
    else:
        body["choices"][0]["message"]["content"][1]["text"] = answer
    whole = MistralService(api_key="mistral-test")
    whole.client = MagicMock()
    whole.client.chat.stream.return_value = mistral_stream(
        mmodels.ChatCompletionResponse.model_validate(body)
    )
    streamed = MistralService(api_key="mistral-test")
    streamed.client = MagicMock()
    events = _mistral_events(body)
    assert len(events) > 5
    streamed.client.chat.stream.return_value = events

    expected = _call(whole, structured, "magistral-medium-latest")
    result = _call(streamed, structured, "magistral-medium-latest")

    assert result["success"] is True, result.get("error")
    assert _comparable(result) == _comparable(expected)
    assert result["usage"] == {"prompt_tokens": 70, "completion_tokens": 90, "total_tokens": 160}
    if shape == "magistral_list":
        assert result["reasoning"] == "Zunächst ist zu klären, ob ein Vertrag zustande kam."
    else:
        assert result["reasoning"] is None
