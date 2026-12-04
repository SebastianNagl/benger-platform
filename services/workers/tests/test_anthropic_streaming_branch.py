"""AnthropicService streams every call, whatever its output budget.

Non-streamed Anthropic requests used to be sent for ``max_tokens < 16384``
(and always on the structured path). Such a request sends nothing until the
whole answer is done, so a gateway on the way cuts a long one off, and the
SDK refuses big ``max_tokens`` outright. Every call now streams and the SDK
accumulates the same final message, so the parsing is unchanged. These
tests pin that no call takes the non-streamed path and that the streamed
message is parsed as before.
"""

import types
from unittest.mock import MagicMock

import pytest

from ai_services.anthropic_service import AnthropicService
from sdk_stream_fakes import anthropic_stream


def _final_message(*, text, input_tokens=100, output_tokens=200, stop_reason="end_turn"):
    return types.SimpleNamespace(
        content=[types.SimpleNamespace(text=text)],
        stop_reason=stop_reason,
        usage=types.SimpleNamespace(
            input_tokens=input_tokens, output_tokens=output_tokens
        ),
    )


def _service(final_message):
    svc = AnthropicService(api_key="sk-ant-test-key")
    svc.client = MagicMock()
    svc.client.messages.stream.return_value = anthropic_stream(final_message)
    return svc


@pytest.mark.parametrize("max_tokens", [1000, 8000, 32000])
def test_every_budget_streams(max_tokens):
    svc = _service(_final_message(text="streamed doc"))
    result = svc.generate(
        prompt="p", system_prompt="s", model_name="claude-sonnet-4-6", max_tokens=max_tokens
    )
    assert svc.client.messages.stream.called
    assert not svc.client.messages.create.called
    assert result["success"] is True
    assert result["content"] == "streamed doc"
    assert result["usage"] == {"prompt_tokens": 100, "completion_tokens": 200, "total_tokens": 300}
    assert result["metadata"]["streamed"] is True


def test_structured_path_streams():
    svc = _service(_final_message(text='{"score": 3}'))
    result = svc.generate_structured(
        prompt="p",
        system_prompt="s",
        json_schema={"type": "object"},
        model_name="claude-sonnet-4-6",
        max_tokens=4000,
    )
    assert svc.client.messages.stream.called
    assert not svc.client.messages.create.called
    assert result["content"] == '{"score": 3}'
    assert result["metadata"]["structured_output"] is True
    assert result["metadata"]["streamed"] is True


def test_streamed_truncation_flag_survives_parsing():
    svc = _service(
        _final_message(text="cut off", output_tokens=32000, stop_reason="max_tokens")
    )
    result = svc.generate(
        prompt="p", system_prompt="s", model_name="claude-sonnet-4-6", max_tokens=32000
    )
    assert result["metadata"]["finish_reason"] == "max_tokens"
    assert result["metadata"]["truncated"] is True


def test_the_sdk_read_timeout_is_the_silence_limit():
    """The SDK's read timeout bounds silence (before the first event and
    between two events), not the whole answer."""
    from ai_services import sdk_stream

    svc = _service(_final_message(text="x"))
    svc.generate(prompt="p", model_name="claude-sonnet-4-6")
    timeout = svc.client.messages.stream.call_args.kwargs["timeout"]
    assert timeout.read == sdk_stream.SILENCE_TIMEOUT_SECONDS
    assert timeout.connect == sdk_stream.CONNECT_TIMEOUT_SECONDS
