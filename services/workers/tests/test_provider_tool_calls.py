"""Every provider service makes multi-turn tool calls through ``generate``.

Each test runs one provider through a whole tool conversation: the first
turn offers a tool and the model calls it, the second sends the call and its
result back and the model answers. The HTTP clients (DeepInfra, xAI, custom
OpenAI-compatible endpoints) and the OpenAI SDK client talk to a local mock
server, so the test sees the JSON on the wire; the other SDK clients
(Anthropic, Gemini, Mistral, Cohere) get a stand-in for the SDK call that
keeps its keyword arguments and returns SDK objects in the provider's shape.

A plain call (no ``tools``) sends no tool fields and answers without
``tool_calls``, as before.
"""

from __future__ import annotations

import json
import os
import types

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

import pytest  # noqa: E402

from mock_chat_server import mock_chat_server  # noqa: E402
from sdk_stream_fakes import anthropic_stream, google_stream  # noqa: E402

SYSTEM = "You answer questions about statutes."
PROMPT = "What does section 1 say?"
TOOL = {
    "name": "lookup_statute",
    "description": "Return the text of a statute section.",
    "parameters": {
        "type": "object",
        "properties": {"section": {"type": "string"}},
        "required": ["section"],
    },
}
ARGUMENTS = {"section": "1"}
RESULT = "Section 1: Everyone has the right to free development."
ANSWER = "Section 1 protects free development."


@pytest.fixture(autouse=True)
def _real_mode(monkeypatch):
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)


def _second_turn(first: dict) -> list:
    """The continuation of the second turn: the model's first turn and the
    tool's result."""
    [call] = first["tool_calls"]
    return [
        first["assistant_turn"],
        {"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": RESULT},
    ]


def _assert_first_turn(first: dict, call_id: str) -> None:
    assert first["success"], first.get("error")
    assert first["tool_calls"] == [
        {"id": call_id, "name": "lookup_statute", "arguments": ARGUMENTS}
    ]
    assert first["assistant_turn"]["role"] == "assistant"
    assert first["assistant_turn"]["tool_calls"] == first["tool_calls"]
    assert first["metadata"]["tools_offered"] == ["lookup_statute"]


def _assert_answer(second: dict) -> None:
    assert second["success"], second.get("error")
    assert second["content"] == ANSWER
    assert second["tool_calls"] == []
    assert second["assistant_turn"] == {"role": "assistant", "content": ANSWER, "tool_calls": []}


# ------------------------------------------------- chat-completions family


def _tool_call_reply(call_id: str, *, content=None, prompt_tokens=20, completion_tokens=8) -> dict:
    return {
        "id": "chatcmpl-tool",
        "object": "chat.completion",
        "created": 0,
        "model": "mock",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": "lookup_statute",
                                "arguments": json.dumps(ARGUMENTS),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _deepinfra(base_url):
    from ai_services.deepinfra_service import DeepInfraService

    service = DeepInfraService(api_key="test-key")
    service.base_url = base_url
    return service


def _grok(base_url):
    from ai_services.grok_service import GrokService

    service = GrokService(api_key="test-key")
    service.base_url = base_url
    return service


def _custom(base_url):
    from ai_services.openai_compatible_service import OpenAICompatibleService

    return OpenAICompatibleService(
        base_url=base_url, api_key=None, endpoint_model_name="local/model"
    )


def _openai(base_url):
    from openai import OpenAI

    from ai_services.openai_service import OpenAIService

    service = OpenAIService(api_key="test-key")
    service.client = OpenAI(api_key="test-key", base_url=base_url, max_retries=0)
    return service


CHAT_CASES = [
    ("deepinfra", _deepinfra, "acme/model"),
    ("grok", _grok, "grok-4.3"),
    ("custom", _custom, "local/model"),
    ("openai", _openai, "gpt-4o"),
]


@pytest.fixture
def _loopback_guard(monkeypatch):
    import url_guard

    # The mock server is on loopback, which the SSRF guard refuses.
    monkeypatch.setattr(url_guard, "resolve_and_validate", lambda url: (url, ["127.0.0.1"]))


@pytest.mark.parametrize("name, make, model", CHAT_CASES, ids=[c[0] for c in CHAT_CASES])
def test_chat_completions_clients_run_a_tool_conversation(name, make, model, _loopback_guard):
    with mock_chat_server() as server:
        server.replies.append(_tool_call_reply("call_abc"))
        server.reply(ANSWER)
        service = make(server.base_url)
        first = service.generate(
            prompt=PROMPT, system_prompt=SYSTEM, model_name=model, tools=[TOOL],
        )
        second = service.generate(
            prompt=PROMPT,
            system_prompt=SYSTEM,
            model_name=model,
            tools=[TOOL],
            continuation=_second_turn(first),
        )
    _assert_first_turn(first, "call_abc")
    _assert_answer(second)
    assert first["usage"]["prompt_tokens"] == 20

    wire_first, wire_second = server.json_bodies()
    assert wire_first["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup_statute",
                "description": TOOL["description"],
                "parameters": TOOL["parameters"],
            },
        }
    ]
    assert wire_first["tool_choice"] == "auto"
    assert wire_first["messages"] == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": PROMPT},
    ]
    assert wire_second["messages"][2:] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_abc",
                    "type": "function",
                    "function": {"name": "lookup_statute", "arguments": json.dumps(ARGUMENTS)},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_abc", "content": RESULT},
    ]


@pytest.mark.parametrize("name, make, model", CHAT_CASES, ids=[c[0] for c in CHAT_CASES])
def test_a_plain_call_sends_no_tool_fields(name, make, model, _loopback_guard):
    with mock_chat_server() as server:
        server.reply(ANSWER)
        result = make(server.base_url).generate(
            prompt=PROMPT, system_prompt=SYSTEM, model_name=model
        )
    assert result["success"], result.get("error")
    assert "tool_calls" not in result and "assistant_turn" not in result
    assert "tools_offered" not in result["metadata"]
    [wire] = server.json_bodies()
    assert "tools" not in wire and "tool_choice" not in wire


@pytest.mark.parametrize(
    "choice, wire_choice",
    [
        ("required", "required"),
        ("none", "none"),
        ({"name": "lookup_statute"}, {"type": "function", "function": {"name": "lookup_statute"}}),
    ],
)
def test_chat_completions_tool_choice_on_the_wire(choice, wire_choice):
    with mock_chat_server() as server:
        server.reply(ANSWER)
        result = _deepinfra(server.base_url).generate(
            prompt=PROMPT, model_name="acme/model", tools=[TOOL], tool_choice=choice
        )
    assert result["metadata"]["tool_choice"] == choice
    [wire] = server.json_bodies()
    assert wire["tool_choice"] == wire_choice


def test_streamed_tool_call_deltas_are_put_together():
    """OpenAI and custom endpoints stream a call's arguments in pieces."""
    from ai_services.chat_stream import ChatCompletionStream

    stream = ChatCompletionStream("test")
    first = {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": "lookup_statute", "arguments": '{"sec'}}
    second = {"index": 1, "id": "call_2", "type": "function",
              "function": {"name": "lookup_statute", "arguments": ""}}
    for delta in (
        {"tool_calls": [first]},
        {"tool_calls": [{"index": 0, "function": {"arguments": 'tion": "1"}'}}]},
        {"tool_calls": [second]},
        {"tool_calls": [{"index": 1, "function": {"arguments": '{"section": "2"}'}}]},
    ):
        stream.add({"choices": [{"index": 0, "delta": delta}]})
    stream.add({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    message = stream.result()["choices"][0]["message"]
    assert [c["function"]["arguments"] for c in message["tool_calls"]] == [
        '{"section": "1"}', '{"section": "2"}'
    ]
    assert [c["id"] for c in message["tool_calls"]] == ["call_1", "call_2"]
    # Without tool calls the message keeps its old shape.
    plain = ChatCompletionStream("test")
    plain.add({"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]})
    assert "tool_calls" not in plain.result()["choices"][0]["message"]


def test_a_custom_endpoint_without_tool_support_ends_the_loop_with_its_error(_loopback_guard):
    """An endpoint without a tool-call parser (vLLM without
    --enable-auto-tool-choice) rejects the request itself."""
    from ai_services.tool_calls import Tool, run_tool_loop

    with mock_chat_server() as server:
        server.fail(400, '"auto" tool choice requires --enable-auto-tool-choice')
        result = run_tool_loop(
            _custom(server.base_url), PROMPT,
            [Tool("lookup_statute", TOOL["description"], TOOL["parameters"], lambda a: RESULT)],
            model_name="local/model", system_prompt=SYSTEM,
        )
    assert result.stop_reason == "error"
    [failed] = result.responses
    assert failed["success"] is False
    assert failed["metadata"]["retryable"] is False
    assert "enable-auto-tool-choice" in failed["error"]
    [wire] = server.json_bodies()
    assert wire["tools"][0]["function"]["name"] == "lookup_statute"


def test_invalid_argument_json_is_kept_for_the_model():
    reply = _tool_call_reply("call_bad")
    reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"section": '
    with mock_chat_server() as server:
        server.replies.append(reply)
        result = _deepinfra(server.base_url).generate(
            prompt=PROMPT, model_name="acme/model", tools=[TOOL]
        )
    [call] = result["tool_calls"]
    assert call["arguments"] == {} and call["arguments_error"] == '{"section": '


def test_openai_responses_api_runs_a_tool_conversation(monkeypatch):
    """The ``*-pro`` models answer only on the Responses API: function calls
    are output items, results go back as ``function_call_output`` items."""
    from ai_services.openai_service import OpenAIService
    from openai_stream_fakes import response_events

    sent = []
    call_item = {
        "type": "function_call", "id": "fc_1", "call_id": "call_r1",
        "name": "lookup_statute", "arguments": json.dumps(ARGUMENTS), "status": "completed",
    }
    reasoning_item = {"type": "reasoning", "id": "rs_1", "summary": []}
    answers = [
        [reasoning_item, call_item],
        [{
            "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": ANSWER, "annotations": []}],
        }],
    ]

    def create(**kwargs):
        sent.append(kwargs)
        return response_events({
            "id": "resp_1", "object": "response", "created_at": 0, "model": "gpt-5-pro",
            "status": "completed", "output": answers[len(sent) - 1],
            "usage": {"input_tokens": 30, "output_tokens": 9, "total_tokens": 39,
                      "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 4}},
            "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
        })

    service = OpenAIService(api_key="test-key")
    service.client = types.SimpleNamespace(responses=types.SimpleNamespace(create=create))
    first = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="gpt-5-pro", tools=[TOOL],
        tool_choice={"name": "lookup_statute"},
    )
    _assert_first_turn(first, "call_r1")
    assert sent[0]["tools"][0]["name"] == "lookup_statute"
    assert sent[0]["tool_choice"] == {"type": "function", "name": "lookup_statute"}
    assert sent[0]["input"] == [{"role": "user", "content": PROMPT}]

    second = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="gpt-5-pro", tools=[TOOL],
        continuation=_second_turn(first),
    )
    _assert_answer(second)
    replayed = sent[1]["input"][1:]
    # The output items go back as they came, the reasoning item included.
    assert [item["type"] for item in replayed] == ["reasoning", "function_call", "function_call_output"]
    assert replayed[1]["call_id"] == "call_r1"
    assert replayed[2] == {"type": "function_call_output", "call_id": "call_r1", "output": RESULT}


# --------------------------------------------------------------- Anthropic


def _anthropic_message(content, stop_reason):
    from anthropic.types import Message

    return Message.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5",
        "stop_reason": stop_reason, "stop_sequence": None, "content": content,
        "usage": {"input_tokens": 40, "output_tokens": 12},
    })


def test_anthropic_runs_a_tool_conversation_with_its_thinking_blocks():
    from ai_services.anthropic_service import AnthropicService

    thinking = {"type": "thinking", "thinking": "I should read section 1.", "signature": "c2ln"}
    replies = [
        _anthropic_message(
            [thinking, {"type": "text", "text": "Let me look."},
             {"type": "tool_use", "id": "toolu_1", "name": "lookup_statute", "input": ARGUMENTS}],
            "tool_use",
        ),
        _anthropic_message([{"type": "text", "text": ANSWER}], "end_turn"),
    ]
    sent = []

    def stream(**kwargs):
        sent.append(kwargs)
        return anthropic_stream(replies[len(sent) - 1])

    service = AnthropicService(api_key="test-key")
    service.client = types.SimpleNamespace(messages=types.SimpleNamespace(stream=stream))
    first = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="claude-sonnet-4-5",
        tools=[TOOL], tool_choice="required", thinking_budget=2048,
    )
    _assert_first_turn(first, "toolu_1")
    assert first["content"] == "Let me look."
    assert first["metadata"]["finish_reason"] == "tool_use"
    assert first["reasoning"] == "I should read section 1."
    assert sent[0]["tools"] == [{
        "name": "lookup_statute", "description": TOOL["description"],
        "input_schema": TOOL["parameters"],
    }]
    assert sent[0]["tool_choice"] == {"type": "any"}

    second = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="claude-sonnet-4-5",
        tools=[TOOL], continuation=_second_turn(first), thinking_budget=2048,
    )
    _assert_answer(second)
    assert sent[1]["messages"][1:] == [
        {"role": "assistant", "content": [
            thinking,
            {"type": "text", "text": "Let me look."},
            {"type": "tool_use", "id": "toolu_1", "name": "lookup_statute", "input": ARGUMENTS},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": RESULT},
        ]},
    ]
    assert sent[1]["tool_choice"] == {"type": "auto"}


def test_anthropic_groups_parallel_results_and_marks_errors():
    from ai_services.tool_calls import anthropic_turns

    turns = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "name": "t", "arguments": {}}, {"id": "b", "name": "t", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "a", "name": "t", "content": "1", "is_error": False},
        {"role": "tool", "tool_call_id": "b", "name": "t", "content": "boom", "is_error": True},
        {"role": "user", "content": "Go on."},
    ]
    assert anthropic_turns(turns)[1] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "a", "content": "1"},
        {"type": "tool_result", "tool_use_id": "b", "content": "boom", "is_error": True},
        {"type": "text", "text": "Go on."},
    ]}


# ------------------------------------------------------------------ Gemini


def _google_response(parts, finish="STOP"):
    from google.genai import types as gtypes

    return gtypes.GenerateContentResponse(
        candidates=[gtypes.Candidate(
            content=gtypes.Content(role="model", parts=parts),
            finish_reason=getattr(gtypes.FinishReason, finish), index=0,
        )],
        usage_metadata=gtypes.GenerateContentResponseUsageMetadata(
            prompt_token_count=30, candidates_token_count=7, total_token_count=37
        ),
    )


def test_google_runs_a_tool_conversation_with_its_thought_signatures():
    from google.genai import types as gtypes

    from ai_services.google_service import GoogleService

    call_part = gtypes.Part(
        function_call=gtypes.FunctionCall(name="lookup_statute", args=ARGUMENTS),
        thought_signature=b"\x01sig",
    )
    replies = [_google_response([call_part]), _google_response([gtypes.Part(text=ANSWER)])]
    sent = []

    def generate_content_stream(**kwargs):
        sent.append(kwargs)
        return google_stream(replies[len(sent) - 1])

    service = GoogleService(api_key="test-key")
    service.client = types.SimpleNamespace(
        models=types.SimpleNamespace(generate_content_stream=generate_content_stream)
    )
    first = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="gemini-3-flash-preview",
        tools=[TOOL], tool_choice={"name": "lookup_statute"},
    )
    # Gemini named no id: the call gets one, and so does its replayed part.
    _assert_first_turn(first, "call_1")
    config = sent[0]["config"]
    [declaration] = config.tools[0].function_declarations
    assert declaration.name == "lookup_statute"
    assert declaration.parameters_json_schema == TOOL["parameters"]
    assert config.tool_config.function_calling_config.mode.value == "ANY"
    assert config.tool_config.function_calling_config.allowed_function_names == ["lookup_statute"]

    second = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="gemini-3-flash-preview",
        tools=[TOOL], continuation=_second_turn(first),
    )
    _assert_answer(second)
    model_turn, result_turn = sent[1]["contents"][1:]
    assert model_turn["role"] == "model"
    [part] = model_turn["parts"]
    # The thought signature goes back with the call (base64 in JSON).
    assert gtypes.Part.model_validate(part).thought_signature == b"\x01sig"
    assert part["function_call"] == {"id": "call_1", "name": "lookup_statute", "args": ARGUMENTS}
    assert result_turn == {"role": "user", "parts": [{"function_response": {
        "id": "call_1", "name": "lookup_statute", "response": {"result": RESULT}}}]}


def test_google_answer_that_only_calls_a_function_is_no_empty_answer():
    """A Gemini answer without text used to be an empty-answer failure."""
    from google.genai import types as gtypes

    from ai_services.google_service import GoogleService

    part = gtypes.Part(function_call=gtypes.FunctionCall(id="fc_9", name="lookup_statute", args={}))
    service = GoogleService(api_key="test-key")
    service.client = types.SimpleNamespace(models=types.SimpleNamespace(
        generate_content_stream=lambda **kw: google_stream(_google_response([part]))
    ))
    result = service.generate(prompt=PROMPT, model_name="gemini-2.5-flash", tools=[TOOL])
    assert result["success"], result.get("error")
    assert [c["id"] for c in result["tool_calls"]] == ["fc_9"]


# ----------------------------------------------------------------- Mistral


def _mistral_events(*, tool_calls=None, content="", finish_reason):
    delta = types.SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = types.SimpleNamespace(index=0, delta=delta, finish_reason=finish_reason)
    usage = types.SimpleNamespace(prompt_tokens=25, completion_tokens=6, total_tokens=31)
    return [types.SimpleNamespace(data=types.SimpleNamespace(choices=[choice], usage=usage))]


def test_mistral_runs_a_tool_conversation():
    from ai_services.mistral_service import MistralService

    call = types.SimpleNamespace(
        id="Ab3dE5gH9", index=0, type="function",
        function=types.SimpleNamespace(name="lookup_statute", arguments=ARGUMENTS),
    )
    replies = [
        _mistral_events(tool_calls=[call], finish_reason="tool_calls"),
        _mistral_events(content=ANSWER, finish_reason="stop"),
    ]
    sent = []

    def stream(**kwargs):
        kwargs.pop("timeout_ms", None)
        sent.append(kwargs)
        return replies[len(sent) - 1]

    service = MistralService(api_key="test-key")
    service.client = types.SimpleNamespace(chat=types.SimpleNamespace(stream=stream))
    first = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="mistral-small-latest",
        tools=[TOOL], tool_choice="required",
    )
    _assert_first_turn(first, "Ab3dE5gH9")
    assert sent[0]["tool_choice"] == "required"
    assert sent[0]["tools"][0]["function"]["name"] == "lookup_statute"

    second = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="mistral-small-latest",
        tools=[TOOL], continuation=_second_turn(first),
    )
    _assert_answer(second)
    assert sent[1]["messages"][2]["tool_calls"][0]["id"] == "Ab3dE5gH9"
    assert sent[1]["messages"][3] == {
        "role": "tool", "tool_call_id": "Ab3dE5gH9", "content": RESULT,
    }


def test_mistral_parallel_calls_under_one_index_stay_apart():
    """Mistral sends each call whole with JSON string arguments, and its SDK
    gives every call index 0."""
    from ai_services.mistral_service import MistralService

    calls = [
        types.SimpleNamespace(
            id=call_id, index=0, type="function",
            function=types.SimpleNamespace(
                name="lookup_statute", arguments=json.dumps({"section": section})
            ),
        )
        for call_id, section in (("Ab3dE5gH9", "1"), ("Xy7zQ2wR4", "2"))
    ]
    service = MistralService(api_key="test-key")
    service.client = types.SimpleNamespace(chat=types.SimpleNamespace(
        stream=lambda **kw: _mistral_events(tool_calls=calls, finish_reason="tool_calls")
    ))
    result = service.generate(prompt=PROMPT, model_name="mistral-small-latest", tools=[TOOL])
    assert result["success"], result.get("error")
    assert [(c["id"], c["arguments"]) for c in result["tool_calls"]] == [
        ("Ab3dE5gH9", {"section": "1"}), ("Xy7zQ2wR4", {"section": "2"}),
    ]
    assert all("arguments_error" not in c for c in result["tool_calls"])


# ------------------------------------------------------------------ Cohere


def test_cohere_runs_a_tool_conversation_with_its_tool_plan():
    from cohere import V2ChatResponse

    from ai_services.cohere_service import CohereService

    replies = [
        V2ChatResponse.model_validate({
            "id": "c1", "finish_reason": "TOOL_CALL",
            "message": {"role": "assistant", "tool_plan": "I will look it up.", "tool_calls": [
                {"id": "call_c1", "type": "function",
                 "function": {"name": "lookup_statute", "arguments": json.dumps(ARGUMENTS)}}]},
            "usage": {"tokens": {"input_tokens": 22, "output_tokens": 7}},
        }),
        V2ChatResponse.model_validate({
            "id": "c2", "finish_reason": "COMPLETE",
            "message": {"role": "assistant", "content": [{"type": "text", "text": ANSWER}]},
            "usage": {"tokens": {"input_tokens": 40, "output_tokens": 9}},
        }),
    ]
    sent = []

    def chat(**kwargs):
        sent.append(kwargs)
        return replies[len(sent) - 1]

    service = CohereService(api_key="test-key")
    service.client = types.SimpleNamespace(chat=chat)
    first = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="command-a-03-2025", tools=[TOOL],
    )
    _assert_first_turn(first, "call_c1")
    assert first["assistant_turn"]["content"] == "I will look it up."
    # Cohere has no "auto" value: none is sent.
    assert "tool_choice" not in sent[0]

    second = service.generate(
        prompt=PROMPT, system_prompt=SYSTEM, model_name="command-a-03-2025", tools=[TOOL],
        continuation=_second_turn(first), tool_choice="none",
    )
    _assert_answer(second)
    assert sent[1]["tool_choice"] == "NONE"
    assistant, result = sent[1]["messages"][2:]
    assert assistant["tool_plan"] == "I will look it up." and "content" not in assistant
    assert result == {"role": "tool", "tool_call_id": "call_c1", "content": RESULT}


def test_cohere_forces_a_named_tool_by_offering_only_it():
    from ai_services.tool_calls import cohere_tool_fields, tool_request

    other = {**TOOL, "name": "other_tool"}
    fields = cohere_tool_fields(tool_request({"tools": [TOOL, other], "tool_choice": {"name": "other_tool"}}))
    assert fields["tool_choice"] == "REQUIRED"
    assert [t["function"]["name"] for t in fields["tools"]] == ["other_tool"]
