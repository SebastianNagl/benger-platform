"""A generation whose output used up ``max_tokens`` is flagged truncated,
whatever finish reason the provider reports.

The reasoning-completion analysis of 2026-12-13 found two gaps in the
``truncated`` flag (``ai_services/base_service.py``):

* The OpenAI Responses API reports a cut-off answer as ``status="incomplete"``
  with ``incomplete_details.reason="max_output_tokens"``; that reason was
  not in ``TRUNCATED_FINISH_REASONS``.
* DeepInfra's ``Qwen/Qwen3.5-122B-A10B`` returned its unclosed reasoning as
  the answer with ``finish_reason="stop"`` at exactly ``max_tokens``
  (``completion_tokens == max_tokens``), so 141 cut-off cells were stored and
  scored as complete answers.

The output is counted the way the analysis counted it: ``completion_tokens``
for most providers, ``total_tokens - prompt_tokens`` for Gemini, whose
``completion_tokens`` leaves out the thinking tokens that count against
``max_output_tokens``. Each provider shape is checked twice: on the helper,
and through the provider's real parser with a recorded response whose usage
hits the limit while the finish reason says the model stopped on its own.
"""

from __future__ import annotations

import json
import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")
os.environ.pop("E2E_TEST_MODE", None)

from unittest.mock import MagicMock

import pytest
from ai_services.anthropic_service import AnthropicService
from ai_services.base_service import (
    TRUNCATED_FINISH_REASONS,
    derive_truncated,
    effective_output_tokens,
    reached_token_limit,
)
from ai_services.cohere_service import CohereService
from ai_services.deepinfra_service import DeepInfraService
from ai_services.google_service import GoogleService
from ai_services.grok_service import GrokService
from ai_services.mistral_service import MistralService
from ai_services.openai_service import OpenAIService
from openai_stream_fakes import chat_completion
from provider_fakes import custom_service, recorded_response
from sdk_stream_fakes import (
    anthropic_stream,
    google_stream,
    mistral_stream,
)

LIMIT = 8000


# ---------------------------------------------------------------------------
# The helpers, on each provider's usage shape
# ---------------------------------------------------------------------------
class TestFinishReasons:
    def test_responses_api_max_output_tokens_is_truncated(self):
        assert "max_output_tokens" in TRUNCATED_FINISH_REASONS
        assert derive_truncated("max_output_tokens") is True

    @pytest.mark.parametrize("reason", ["length", "max_tokens", "MAX_TOKENS"])
    def test_existing_reasons_still_truncated(self, reason):
        assert derive_truncated(reason) is True

    @pytest.mark.parametrize("reason", [None, "", "stop", "end_turn", "STOP", "COMPLETE"])
    def test_normal_stops_without_usage_are_not_truncated(self, reason):
        assert derive_truncated(reason) is False

    def test_finish_reason_wins_below_the_limit(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        assert derive_truncated("length", usage, LIMIT) is True


class TestEffectiveOutputTokens:
    def test_completion_tokens_when_total_is_prompt_plus_completion(self):
        # OpenAI chat / DeepInfra / custom vLLM / Anthropic / Mistral / Cohere.
        usage = {"prompt_tokens": 1200, "completion_tokens": 7000, "total_tokens": 8200}
        assert effective_output_tokens(usage) == 7000

    def test_gemini_counts_thinking_tokens_from_the_total(self):
        # Gemini 3.1 Pro on ZJS: 318 visible tokens, 7,678 thinking tokens.
        usage = {"prompt_tokens": 2500, "completion_tokens": 318, "total_tokens": 10496}
        assert effective_output_tokens(usage) == 7996

    def test_completion_only_usage(self):
        # Custom endpoint without usage: chunks counted, no total.
        assert effective_output_tokens({"prompt_tokens": 0, "completion_tokens": 812}) == 812

    @pytest.mark.parametrize("usage", [None, {}, "8000", {"completion_tokens": None}])
    def test_no_counts_is_none(self, usage):
        assert effective_output_tokens(usage) is None

    def test_booleans_are_not_counts(self):
        assert effective_output_tokens({"completion_tokens": True}) is None


class TestReachedTokenLimit:
    @pytest.mark.parametrize(
        "shape, usage",
        [
            ("deepinfra_qwen_stop", {"prompt_tokens": 1900, "completion_tokens": 8000, "total_tokens": 9900}),
            ("openai_chat", {"prompt_tokens": 900, "completion_tokens": 8000, "total_tokens": 8900}),
            ("openai_responses", {"prompt_tokens": 80, "completion_tokens": 8000, "total_tokens": 8080}),
            ("anthropic", {"prompt_tokens": 2000, "completion_tokens": 8000, "total_tokens": 10000}),
            ("gemini_thinking", {"prompt_tokens": 2500, "completion_tokens": 318, "total_tokens": 10500}),
            ("custom_chunks", {"prompt_tokens": 0, "completion_tokens": 8000}),
            ("over_the_limit", {"prompt_tokens": 10, "completion_tokens": 8161, "total_tokens": 8171}),
        ],
    )
    def test_output_at_the_limit_is_truncated(self, shape, usage):
        assert reached_token_limit(usage, LIMIT) is True
        assert derive_truncated("stop", usage, LIMIT) is True

    @pytest.mark.parametrize(
        "usage",
        [
            {"prompt_tokens": 1900, "completion_tokens": 7999, "total_tokens": 9899},
            {"prompt_tokens": 2500, "completion_tokens": 318, "total_tokens": 10496},
            {"prompt_tokens": 0, "completion_tokens": 7999},
        ],
    )
    def test_output_below_the_limit_is_not_truncated(self, usage):
        assert reached_token_limit(usage, LIMIT) is False
        assert derive_truncated("stop", usage, LIMIT) is False

    @pytest.mark.parametrize("max_tokens", [None, 0, -1, True, "8000"])
    def test_no_usable_limit_is_not_truncated(self, max_tokens):
        usage = {"prompt_tokens": 10, "completion_tokens": 8000, "total_tokens": 8010}
        assert reached_token_limit(usage, max_tokens) is False

    def test_float_limit_from_stored_json(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 8000, "total_tokens": 8010}
        assert reached_token_limit(usage, 8000.0) is True


# ---------------------------------------------------------------------------
# Through each provider's parser
# ---------------------------------------------------------------------------
class TestDeepInfra:
    def _body(self, completion_tokens):
        # The B2 shape: unclosed reasoning returned as the answer, "stop".
        body = recorded_response("deepinfra_deepseek_r1")
        body["model"] = "Qwen/Qwen3.5-122B-A10B"
        body["choices"][0]["message"]["content"] = (
            "Thinking Process:\n\n1. **Analyze the Request:** ...\n**Final Plan:**\n * kurz"
        )
        body["choices"][0]["message"].pop("reasoning_content", None)
        body["choices"][0]["finish_reason"] = "stop"
        body["usage"] = {
            "prompt_tokens": 1900,
            "completion_tokens": completion_tokens,
            "total_tokens": 1900 + completion_tokens,
        }
        return body

    def test_stop_at_max_tokens_is_truncated(self, fake_http):
        fake_http(self._body(LIMIT))
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="Qwen/Qwen3.5-122B-A10B", max_tokens=LIMIT
        )
        assert out["metadata"]["finish_reason"] == "stop"
        assert out["metadata"]["truncated"] is True

    def test_stop_below_max_tokens_is_not_truncated(self, fake_http):
        fake_http(self._body(LIMIT - 1))
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="Qwen/Qwen3.5-122B-A10B", max_tokens=LIMIT
        )
        assert out["metadata"]["truncated"] is False

    def test_structured_stop_at_max_tokens_is_truncated(self, fake_http):
        body = self._body(LIMIT)
        body["choices"][0]["message"]["content"] = '{"answer": "ja"}'
        fake_http(body)
        out = DeepInfraService(api_key="di-test").generate_structured(
            prompt="p",
            system_prompt="s",
            json_schema={"type": "object", "properties": {"answer": {"type": "string"}}},
            model_name="Qwen/Qwen3.5-122B-A10B",
            max_tokens=LIMIT,
        )
        assert out["metadata"]["truncated"] is True


class TestCustomEndpoint:
    def test_stop_at_max_tokens_is_truncated(self, fake_http):
        body = recorded_response("vllm_reasoning_content")
        body["usage"] = {"prompt_tokens": 120, "completion_tokens": LIMIT, "total_tokens": 120 + LIMIT}
        fake_http(body)
        out = custom_service().generate(prompt="p", model_name="custom-x", max_tokens=LIMIT)
        assert out["metadata"]["finish_reason"] == "stop"
        assert out["metadata"]["truncated"] is True

    def test_stop_below_max_tokens_is_not_truncated(self, fake_http):
        fake_http(recorded_response("vllm_reasoning_content"))
        out = custom_service().generate(prompt="p", model_name="custom-x", max_tokens=LIMIT)
        assert out["metadata"]["truncated"] is False


class TestGrok:
    def test_reasoning_outside_completion_tokens_counts(self, fake_http):
        # Reasoning tokens reported beside completion_tokens but inside
        # total_tokens (the Gemini shape) count against the limit too.
        body = recorded_response("xai_grok_3_mini")
        body["usage"] = {
            "prompt_tokens": 90,
            "completion_tokens": 400,
            "total_tokens": 90 + LIMIT,
            "completion_tokens_details": {"reasoning_tokens": LIMIT - 400},
        }
        fake_http(body)
        out = GrokService(api_key="xai-test").generate(
            prompt="p", model_name="grok-3-mini", max_tokens=LIMIT
        )
        assert out["metadata"]["finish_reason"] == "stop"
        assert out["metadata"]["truncated"] is True


class TestOpenAI:
    def _svc(self):
        svc = OpenAIService(api_key="sk-openai-test-key")
        svc.client = MagicMock()
        return svc

    def test_chat_stop_at_max_tokens_is_truncated(self):
        svc = self._svc()
        svc.client.chat.completions.create.return_value = chat_completion(
            "Die Klage ist", finish_reason="stop",
            prompt_tokens=900, completion_tokens=LIMIT, total_tokens=900 + LIMIT,
        )
        out = svc.generate(prompt="p", model_name="gpt-4.1", max_tokens=LIMIT)
        assert out["metadata"]["finish_reason"] == "stop"
        assert out["metadata"]["truncated"] is True

    def test_chat_stop_below_max_tokens_is_not_truncated(self):
        svc = self._svc()
        svc.client.chat.completions.create.return_value = chat_completion(
            "Die Klage ist zulässig.", finish_reason="stop",
            prompt_tokens=900, completion_tokens=LIMIT - 1, total_tokens=900 + LIMIT - 1,
        )
        out = svc.generate(prompt="p", model_name="gpt-4.1", max_tokens=LIMIT)
        assert out["metadata"]["truncated"] is False

    def test_responses_api_incomplete_max_output_tokens_is_truncated(self):
        """gpt-5.5-pro on 2026-05-08: the whole budget went to reasoning,
        the response ended incomplete with reason max_output_tokens."""
        from openai.types.responses import ResponseIncompleteEvent

        body = recorded_response("openai_responses_reasoning_summary")
        body["status"] = "incomplete"
        body["incomplete_details"] = {"reason": "max_output_tokens"}
        body["output"][1]["status"] = "incomplete"
        body["output"][1]["content"][0]["text"] = "Die Frist"
        body["usage"]["output_tokens"] = 300
        body["usage"]["total_tokens"] = 380
        svc = self._svc()
        svc.client.responses.create.return_value = [
            ResponseIncompleteEvent.model_validate(
                {"type": "response.incomplete", "sequence_number": 0, "response": body}
            )
        ]
        # The limit is above the reported output, so only the finish
        # reason can flag the answer.
        out = svc.generate(prompt="p", model_name="gpt-5.5-pro", max_tokens=LIMIT)
        assert out["metadata"]["api_endpoint"] == "responses"
        assert out["metadata"]["finish_reason"] == "max_output_tokens"
        assert out["metadata"]["truncated"] is True


class TestAnthropic:
    def _out(self, output_tokens):
        from anthropic.types import Message

        body = recorded_response("anthropic_plain")
        body["usage"] = {"input_tokens": 2000, "output_tokens": output_tokens}
        svc = AnthropicService(api_key="sk-ant-test-key")
        svc.client = MagicMock()
        svc.client.messages.stream.return_value = anthropic_stream(Message.model_validate(body))
        return svc.generate(prompt="p", model_name="claude-sonnet-4-6", max_tokens=LIMIT)

    def test_end_turn_at_max_tokens_is_truncated(self):
        out = self._out(LIMIT)
        assert out["metadata"]["finish_reason"] == "end_turn"
        assert out["metadata"]["truncated"] is True

    def test_end_turn_below_max_tokens_is_not_truncated(self):
        assert self._out(LIMIT - 1)["metadata"]["truncated"] is False


class TestGoogle:
    def _out(self, thoughts):
        from google.genai import types as gtypes

        body = recorded_response("google_thought_parts")
        body["usageMetadata"] = {
            "promptTokenCount": 2500,
            "candidatesTokenCount": 318,
            "thoughtsTokenCount": thoughts,
            "totalTokenCount": 2500 + 318 + thoughts,
        }
        svc = GoogleService(api_key="test-google-key")
        svc.client = MagicMock()
        svc.client.models.generate_content_stream.return_value = google_stream(
            gtypes.GenerateContentResponse.model_validate(body)
        )
        return svc.generate(prompt="p", model_name="gemini-3.1-pro-preview", max_tokens=LIMIT)

    def test_thinking_that_fills_max_tokens_is_truncated(self):
        out = self._out(LIMIT - 318)
        assert out["usage"]["completion_tokens"] == 318
        assert out["metadata"]["finish_reason"] == "STOP"
        assert out["metadata"]["truncated"] is True

    def test_thinking_below_max_tokens_is_not_truncated(self):
        out = self._out(LIMIT - 318 - 4)
        assert out["metadata"]["truncated"] is False


class TestMistral:
    def test_stop_at_max_tokens_is_truncated(self):
        from mistralai.client import models as mmodels

        body = recorded_response("mistral_magistral_thinking")
        body["usage"] = {"prompt_tokens": 70, "completion_tokens": LIMIT, "total_tokens": 70 + LIMIT}
        svc = MistralService(api_key="dummy-key")
        svc.client = MagicMock()
        svc.client.chat.stream.return_value = mistral_stream(
            mmodels.ChatCompletionResponse.model_validate(body)
        )
        out = svc.generate(prompt="p", model_name="magistral-medium-latest", max_tokens=LIMIT)
        assert out["metadata"]["truncated"] is True


class TestCohere:
    def test_complete_at_max_tokens_is_truncated(self):
        from cohere.v2.types import V2ChatResponse

        body = recorded_response("cohere_command_a_reasoning")
        body["usage"]["tokens"] = {"input_tokens": 60, "output_tokens": LIMIT}
        svc = CohereService(api_key="dummy-key")
        svc.client = MagicMock()
        svc.client.chat.return_value = V2ChatResponse.model_validate(body)
        out = svc.generate(prompt="p", model_name="command-a-reasoning-08-2025", max_tokens=LIMIT)
        assert out["metadata"]["finish_reason"] == "COMPLETE"
        assert out["metadata"]["truncated"] is True


# ---------------------------------------------------------------------------
# Through the generation worker to the stored row
# ---------------------------------------------------------------------------
class TestStoredGeneration:
    """The B2 cells as production stored them: the worker writes the
    provider's verdict to ``generations.truncated``."""

    def _stored(self, fake_http, completion_tokens):
        from test_tasks_key_resolution_audit import _run as run_generation_trial

        fake_http(TestDeepInfra()._body(completion_tokens))
        result, _, rows = run_generation_trial(
            DeepInfraService(api_key="di-test"), organization_id=None
        )
        assert result["status"] == "success", result
        assert len(rows) == 1
        return rows[0], json.loads(rows[0].response_metadata)

    def test_stop_at_the_limit_is_stored_truncated(self, fake_http):
        # Far above any default budget the worker resolves.
        row, metadata = self._stored(fake_http, 10**6)
        assert row.finish_reason == "stop"
        assert row.output_tokens >= metadata["max_tokens"]
        assert row.truncated is True
        assert metadata["truncated"] is True

    def test_stop_below_the_limit_is_stored_complete(self, fake_http):
        row, metadata = self._stored(fake_http, 1)
        assert row.truncated is False
        assert metadata["truncated"] is False
