"""The provider-neutral part of tool calling (``ai_services.tool_calls``):
request validation, the canned replies of the test mode, the conversation
loop, and that every turn is one ``generate`` call, so a wrapper around
``generate`` counts each turn and its tokens."""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

import types  # noqa: E402

import pytest  # noqa: E402

from ai_services import tool_calls  # noqa: E402
from ai_services.tool_calls import (  # noqa: E402
    CANNED_ANSWER,
    Tool,
    ToolCallsUnsupportedError,
    ToolError,
    run_tool_loop,
    tool_request,
)

TOOL = {
    "name": "lookup_statute",
    "description": "Return the text of a statute section.",
    "parameters": {
        "type": "object",
        "properties": {
            "section": {"type": "string"},
            "paragraph": {"type": "integer", "minimum": 2},
            "kind": {"enum": ["law", "decree"]},
            "verbose": {"type": "boolean"},
        },
        "required": ["section", "paragraph", "kind"],
    },
}


# ------------------------------------------------------------- validation


def test_a_call_without_tools_is_no_tool_request():
    assert tool_request({}) is None
    assert tool_request({"tools": [], "continuation": [{"role": "user", "content": "x"}]}) is None


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"tools": "lookup"}, "tools must be a list"),
        ({"tools": [{"name": "has space"}]}, "name must match"),
        ({"tools": [{"name": "9lives"}]}, "name must match"),
        ({"tools": [{"name": "t", "parameters": {"type": "array"}}]}, "type 'object'"),
        ({"tools": [{"name": "t"}, {"name": "t"}]}, "unique"),
        ({"tools": [{"name": "t"}], "tool_choice": "any"}, "tool_choice must be"),
        ({"tools": [{"name": "t"}], "tool_choice": {"name": "u"}}, "unknown tool"),
        ({"tool_choice": "required"}, "tool_choice needs tools"),
        (
            {"tools": [{"name": "t"}], "continuation": [{"role": "system", "content": "x"}]},
            "role must be",
        ),
        (
            {
                "tools": [{"name": "t"}],
                "continuation": [{"role": "tool", "tool_call_id": "c1", "content": "x"}],
            },
            "answers no call",
        ),
        (
            {
                "tools": [{"name": "t"}],
                "continuation": [
                    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "t", "arguments": "{}"}]}
                ],
            },
            "arguments must be a dict",
        ),
    ],
)
def test_a_malformed_request_is_the_callers_bug(kwargs, message):
    with pytest.raises(ValueError, match=message):
        tool_request(kwargs)


def test_turns_are_normalized():
    request = tool_request({
        "tools": [{"name": "t"}],
        "tool_choice": {"name": "t"},
        "continuation": [
            {"role": "assistant", "tool_calls": [{"id": "c1", "name": "t"}], "provider_state": {}},
            {"role": "tool", "tool_call_id": "c1", "content": {"rows": 2}},
            {"role": "user", "content": "Go on."},
        ],
    })
    assert request.tools == [{"name": "t", "description": "", "parameters": {"type": "object", "properties": {}}}]
    assert request.forced_name == "t"
    assert request.turns == [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "t", "arguments": {}}]},
        # The name comes from the call; a result that is no string is JSON.
        {"role": "tool", "tool_call_id": "c1", "name": "t", "content": '{"rows": 2}', "is_error": False},
        {"role": "user", "content": "Go on."},
    ]


# ---------------------------------------------------------------- test mode


def _services():
    from ai_services.anthropic_service import AnthropicService
    from ai_services.cohere_service import CohereService
    from ai_services.deepinfra_service import DeepInfraService
    from ai_services.google_service import GoogleService
    from ai_services.grok_service import GrokService
    from ai_services.mistral_service import MistralService
    from ai_services.openai_compatible_service import OpenAICompatibleService
    from ai_services.openai_service import OpenAIService

    return [
        (OpenAIService(api_key="k"), "gpt-4o"),
        (OpenAIService(api_key="k"), "gpt-5-pro"),
        (AnthropicService(api_key="k"), "claude-sonnet-4-5"),
        (GoogleService(api_key="k"), "gemini-2.5-flash"),
        (DeepInfraService(api_key="k"), "acme/model"),
        (GrokService(api_key="k"), "grok-4.3"),
        (MistralService(api_key="k"), "mistral-small-latest"),
        (CohereService(api_key="k"), "command-a-03-2025"),
        (OpenAICompatibleService(base_url="https://llm.example.org/v1", endpoint_model_name="m"), "m"),
    ]


def test_every_provider_answers_a_tool_loop_with_canned_turns_in_test_mode(monkeypatch):
    monkeypatch.setenv("E2E_TEST_MODE", "true")
    seen = []
    tool = Tool(
        TOOL["name"], TOOL["description"], TOOL["parameters"],
        lambda arguments: seen.append(arguments) or "Section 1 text",
    )
    for service, model in _services():
        # No request may leave the process in test mode.
        service.client = None
        result = run_tool_loop(service, "Question?", [tool], model_name=model)
        name = type(service).__name__
        assert result.stop_reason == "answer", name
        assert result.content == CANNED_ANSWER, name
        assert [turn["role"] for turn in result.turns] == ["assistant", "tool", "assistant"], name
        assert result.responses[0]["metadata"]["e2e_test_mode"] is True, name
        assert result.usage == {"prompt_tokens": 200, "completion_tokens": 100, "total_tokens": 300}
    # The canned call fills the required parameters with valid values.
    assert seen[0] == {"section": "mock", "paragraph": 2, "kind": "law"}
    assert len(seen) == len(_services())


def test_canned_reply_honors_the_tool_choice():
    other = {"name": "other_tool", "parameters": {"type": "object", "properties": {}}}
    forced = tool_calls.canned_reply(tool_request({"tools": [TOOL, other], "tool_choice": {"name": "other_tool"}}))
    assert [c["name"] for c in forced["calls"]] == ["other_tool"]
    none = tool_calls.canned_reply(tool_request({"tools": [TOOL], "tool_choice": "none"}))
    assert none["calls"] == [] and none["content"] == CANNED_ANSWER


def test_a_plain_call_keeps_its_old_mock_in_test_mode(monkeypatch):
    from ai_services.anthropic_service import AnthropicService

    monkeypatch.setenv("E2E_TEST_MODE", "true")
    result = AnthropicService(api_key="k").generate(prompt="x", model_name="claude-sonnet-4-5")
    assert result["content"].startswith("Mock Claude response")
    assert "tool_calls" not in result


# --------------------------------------------------------- unsupported


def test_a_custom_endpoint_declared_without_tools_refuses_a_tool_turn():
    from ai_services.openai_compatible_service import OpenAICompatibleService

    service = OpenAICompatibleService(
        base_url="https://llm.example.org/v1", endpoint_model_name="m", supports_tools=False
    )
    assert not service.supports_tool_calls()
    with pytest.raises(ToolCallsUnsupportedError):
        service.generate(prompt="x", model_name="m", tools=[TOOL])


def test_user_aware_service_reads_the_tools_constraint_of_a_custom_row(monkeypatch):
    import importlib

    import custom_model_credential_service

    # The package attribute of that name is the resolver instance.
    module = importlib.import_module("ai_services.user_aware_ai_service")

    monkeypatch.setattr(module, "_user_can_use_custom_model", lambda db, user, model: True)
    monkeypatch.setattr(custom_model_credential_service, "get_credential", lambda db, u, m: "key")

    def row(constraints):
        return types.SimpleNamespace(
            id="custom-1", is_official=False, is_active=True, requires_api_key=True,
            base_url="https://llm.example.org/v1", endpoint_model_name="m",
            input_cost_per_million=None, output_cost_per_million=None,
            parameter_constraints=constraints, default_config={},
            request_timeout_seconds=None, created_by="u1", is_public=False,
        )

    resolver = module.UserAwareAIService()
    plain = resolver.get_ai_service_for_model_row(None, "u1", row({}))
    refused = resolver.get_ai_service_for_model_row(
        None, "u1", row({"tools": {"supported": False}})
    )
    assert plain.supports_tool_calls() is True
    assert refused.supports_tool_calls() is False


def test_every_resolved_provider_service_makes_tool_calls():
    from ai_services.user_aware_ai_service import (
        UserSpecificAnthropicService,
        UserSpecificCohereService,
        UserSpecificDeepInfraService,
        UserSpecificGoogleService,
        UserSpecificGrokService,
        UserSpecificMistralService,
        UserSpecificOpenAIService,
    )

    for cls in (
        UserSpecificOpenAIService, UserSpecificAnthropicService, UserSpecificGoogleService,
        UserSpecificDeepInfraService, UserSpecificGrokService, UserSpecificMistralService,
        UserSpecificCohereService,
    ):
        assert cls("key").supports_tool_calls(), cls.__name__


# --------------------------------------------------------------------- loop


class _ScriptedService:
    """A service whose ``generate`` answers from a script of turns."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.script.pop(0)
        if not reply.get("success", True):
            return {"success": False, "error": "boom", "usage": {}, "metadata": {"retryable": False}}
        calls = reply.get("calls", [])
        return {
            "success": True,
            "content": reply.get("content", ""),
            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            "metadata": {"cost_usd": 0.5},
            **tool_calls.response_fields(reply.get("content", ""), calls),
        }


class _CountingProxy:
    """What a job wraps around the service it resolves: it counts each
    ``generate`` call and its tokens; everything else is the service's."""

    def __init__(self, service):
        self._service = service
        self.calls = 0
        self.tokens = 0

    def __getattr__(self, name):
        return getattr(self._service, name)

    def generate(self, *args, **kwargs):
        self.calls += 1
        response = self._service.generate(*args, **kwargs)
        self.tokens += response["usage"].get("total_tokens", 0)
        return response


def _call(call_id, name="lookup_statute", **arguments):
    return {"id": call_id, "name": name, "arguments": arguments}


def test_the_loop_runs_tools_until_the_model_answers_and_every_turn_is_counted():
    service = _ScriptedService([
        {"content": "Looking.", "calls": [_call("c1", section="1"), _call("c2", section="2")]},
        {"calls": [_call("c3", section="3")]},
        {"content": "Done."},
    ])
    proxy = _CountingProxy(service)
    seen = []
    tool = Tool("lookup_statute", "", TOOL["parameters"], lambda a: seen.append(a) or {"text": a["section"]})

    result = run_tool_loop(
        proxy, "Question?", [tool], model_name="m", system_prompt="S",
        tool_choice="required", max_tokens=500,
    )

    assert result.stop_reason == "answer" and result.content == "Done."
    assert seen == [{"section": "1"}, {"section": "2"}, {"section": "3"}]
    assert proxy.calls == 3 and proxy.tokens == 39
    assert result.usage == {"prompt_tokens": 30, "completion_tokens": 9, "total_tokens": 39}
    assert result.cost_usd == 1.5
    # The forced choice applies to the first turn only.
    assert [c["tool_choice"] for c in service.calls] == ["required", "auto", "auto"]
    assert service.calls[0]["max_tokens"] == 500 and service.calls[0]["system_prompt"] == "S"
    # Each call gets the conversation so far, ready for the provider.
    assert [t["role"] for t in service.calls[2]["continuation"]] == [
        "assistant", "tool", "tool", "assistant", "tool"
    ]
    assert result.turns[1] == {
        "role": "tool", "tool_call_id": "c1", "name": "lookup_statute",
        "content": '{"text": "1"}', "is_error": False,
    }
    assert tool_request({"tools": [TOOL], "continuation": result.turns}) is not None


def test_tool_failures_go_back_to_the_model_as_errors():
    def handler(arguments):
        if arguments.get("section") == "404":
            raise ToolError("No such section.")
        raise RuntimeError("database down")

    service = _ScriptedService([
        {"calls": [
            _call("c1", section="404"),
            _call("c2", section="1"),
            _call("c3", name="unknown_tool"),
            {"id": "c4", "name": "lookup_statute", "arguments": {}, "arguments_error": '{"sec'},
        ]},
        {"content": "Sorry."},
    ])
    tool = Tool("lookup_statute", "", TOOL["parameters"], handler)
    result = run_tool_loop(service, "Q", [tool], model_name="m")
    results = [t for t in result.turns if t["role"] == "tool"]
    assert [(t["content"], t["is_error"]) for t in results] == [
        ("No such section.", True),
        ("The tool failed: RuntimeError", True),
        ("Unknown tool: unknown_tool", True),
        ('The arguments were not a valid JSON object: {"sec', True),
    ]
    assert result.stop_reason == "answer"


def test_a_time_limit_inside_a_tool_ends_the_loop():
    class SoftTimeLimitExceeded(BaseException):
        pass

    def handler(arguments):
        raise SoftTimeLimitExceeded()

    service = _ScriptedService([{"calls": [_call("c1")]}])
    tool = Tool("lookup_statute", "", TOOL["parameters"], handler)
    with pytest.raises(SoftTimeLimitExceeded):
        run_tool_loop(service, "Q", [tool], model_name="m")


def test_the_loop_stops_on_a_failed_call_and_after_max_turns():
    failed = run_tool_loop(
        _ScriptedService([{"calls": [_call("c1")]}, {"success": False}]),
        "Q", [Tool("lookup_statute", "", TOOL["parameters"], lambda a: "x")], model_name="m",
    )
    assert failed.stop_reason == "error" and failed.responses[-1]["error"] == "boom"

    endless = _ScriptedService([{"calls": [_call(f"c{i}")]} for i in range(3)])
    capped = run_tool_loop(
        endless, "Q", [Tool("lookup_statute", "", TOOL["parameters"], lambda a: "x")],
        model_name="m", max_turns=2,
    )
    assert capped.stop_reason == "max_turns" and len(endless.calls) == 2
    with pytest.raises(ValueError):
        run_tool_loop(endless, "Q", [], model_name="m", max_turns=0)
