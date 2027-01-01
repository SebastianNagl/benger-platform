"""Cost accounting of provider calls: prompt-cache tokens, cached-input,
cache-write and long-context prices, the Batch API discount, and the
``cost_usd`` every provider service records.

Prices come from llm_models.yaml (``pricing``, read from the providers'
pricing pages on 2026-12-31); the arithmetic tests pin a hand-made
``ModelCost`` so only the formula is under test.
"""

from __future__ import annotations

import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")
os.environ.pop("E2E_TEST_MODE", None)

import types  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

from ai_services import provider_capabilities as pc  # noqa: E402
from ai_services.anthropic_service import AnthropicService  # noqa: E402
from ai_services.openai_service import OpenAIService  # noqa: E402
from ai_services.usage_tokens import (  # noqa: E402
    anthropic_input_tokens,
    cache_token_counts,
    with_cache_tokens,
)
from openai_stream_fakes import chat_chunks  # noqa: E402
from sdk_stream_fakes import anthropic_stream  # noqa: E402


def _cost(**kwargs):
    return pc.ModelCost(input=10.0, output=40.0, **kwargs)


@pytest.fixture
def priced(monkeypatch):
    """Price every model with the ModelCost the test sets on ``priced.cost``."""
    holder = types.SimpleNamespace(cost=_cost())
    monkeypatch.setattr(pc, "get_model_cost", lambda provider, model: holder.cost)
    return holder


class TestCalculateCost:
    def test_plain_call_bills_input_and_output(self, priced):
        # 1,000 x $10 + 500 x $40 = $0.03
        assert pc.calculate_cost("openai", "m", 1000, 500) == pytest.approx(0.03)

    def test_cache_reads_and_writes_bill_at_their_prices(self, priced):
        priced.cost = _cost(cached_input=1.0, cache_write=12.5)
        # 10,000 input: 6,000 read ($1) + 2,000 written ($12.5) + 2,000 plain ($10)
        # = 0.006 + 0.025 + 0.02, plus 100 output x $40 = 0.004
        cost = pc.calculate_cost(
            "anthropic", "m", 10_000, 100,
            cached_input_tokens=6000, cache_write_input_tokens=2000,
        )
        assert cost == pytest.approx(0.055)

    def test_cache_tokens_without_a_cache_price_bill_as_input(self, priced):
        cost = pc.calculate_cost("google", "m", 10_000, 0, cached_input_tokens=6000)
        assert cost == pytest.approx(0.1)

    def test_long_prompt_bills_whole_request_at_the_long_rates(self, priced):
        priced.cost = _cost(
            cached_input=1.0,
            long_context_threshold_tokens=272_000,
            long_context_input_multiplier=2.0,
            long_context_output_multiplier=1.5,
        )
        at_threshold = pc.calculate_cost("openai", "m", 272_000, 1000)
        assert at_threshold == pytest.approx(272_000 * 10 / 1e6 + 1000 * 40 / 1e6)
        # One token more: every input type x2, output x1.5; the cached share
        # counts toward the threshold.
        above = pc.calculate_cost("openai", "m", 272_001, 1000, cached_input_tokens=200_000)
        expected = (72_001 * 20 + 200_000 * 2 + 1000 * 60) / 1e6
        assert above == pytest.approx(expected)

    def test_batch_halves_openai_and_anthropic_only(self, priced):
        full = pc.calculate_cost("openai", "m", 1000, 500)
        assert pc.calculate_cost("openai", "m", 1000, 500, batch=True) == pytest.approx(full / 2)
        assert pc.calculate_cost("anthropic", "m", 1000, 500, batch=True) == pytest.approx(full / 2)
        assert pc.calculate_cost("google", "m", 1000, 500, batch=True) == pytest.approx(full)

    def test_unknown_model_has_no_cost(self, monkeypatch):
        monkeypatch.setattr(pc, "get_model_cost", lambda provider, model: None)
        assert pc.calculate_cost("openai", "nope", 10, 10) is None

    def test_cache_counts_larger_than_the_input_are_not_negative(self, priced):
        # A provider that reports cached tokens beside a smaller input
        # total: the cache counts set the input floor.
        priced.cost = _cost(cached_input=1.0)
        assert pc.calculate_cost("openai", "m", 10, 0, cached_input_tokens=100) == pytest.approx(
            100 * 1.0 / 1e6
        )


class TestUsageCost:
    def test_gemini_thinking_tokens_bill_as_output(self, priced):
        # completion_tokens is the visible answer (100); total - prompt = 600
        # includes the 500 thinking tokens Gemini bills as output.
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1600}
        assert pc.usage_cost("google", "m", usage) == pytest.approx((1000 * 10 + 600 * 40) / 1e6)

    def test_reads_the_cache_counts_of_the_usage(self, priced):
        priced.cost = _cost(cached_input=1.0, cache_write=12.5)
        usage = with_cache_tokens(
            {"prompt_tokens": 3000, "completion_tokens": 10, "total_tokens": 3010},
            {"cache_read_input_tokens": 1000, "cache_creation_input_tokens": 1000},
        )
        assert pc.usage_cost("anthropic", "m", usage) == pytest.approx(
            (1000 * 10 + 1000 * 1.0 + 1000 * 12.5 + 10 * 40) / 1e6
        )

    def test_no_usage_costs_nothing(self, priced):
        assert pc.usage_cost("openai", "m", None) == 0


class TestCatalogPrices:
    """The prices llm_models.yaml carries for the models the platform runs."""

    @pytest.mark.parametrize(
        "provider,model,cached,write",
        [
            ("openai", "gpt-6.2-sol", 0.1, None),
            ("openai", "gpt-4o", 1.25, None),
            ("anthropic", "claude-opus-5-5", 0.2, 5.0),
            ("anthropic", "claude-haiku-4-5-20251001", 0.1, 1.25),
            ("google", "gemini-4-carbon", 0.2, None),
            ("deepinfra", "deepseek-ai/DeepSeek-V3.2", 0.13, None),
        ],
    )
    def test_cache_prices(self, provider, model, cached, write):
        pc.reload_capability_caches()
        cost = pc.get_model_cost(provider, model)
        assert cost.cached_input == cached
        assert cost.cache_write == write

    def test_openai_long_context_tier(self):
        pc.reload_capability_caches()
        cost = pc.get_model_cost("openai", "gpt-6.2-astra")
        assert cost.long_context_threshold_tokens == 272_000
        assert (cost.long_context_input_multiplier, cost.long_context_output_multiplier) == (2.0, 1.5)

    def test_haiku_5_5_long_prompt_rates(self):
        """Haiku 5.5 bills a prompt over 100K tokens at $0.50 / $2.50
        instead of $0.10 / $0.50, cache reads $0.05 instead of $0.01."""
        pc.reload_capability_caches()
        short = pc.calculate_cost("anthropic", "claude-haiku-5-5", 100_000, 1_000_000)
        assert short == pytest.approx(0.01 + 0.5)
        long = pc.calculate_cost(
            "anthropic", "claude-haiku-5-5", 200_000, 1_000_000, cached_input_tokens=100_000
        )
        assert long == pytest.approx(100_000 * 0.5 / 1e6 + 100_000 * 0.05 / 1e6 + 2.5)


class TestCacheTokenCounts:
    def test_openai_chat_completion(self):
        usage = {"prompt_tokens": 5000, "prompt_tokens_details": {"cached_tokens": 4096}}
        assert cache_token_counts(usage) == (4096, 0)

    def test_deepinfra_retention_reports_writes(self):
        usage = {"prompt_tokens_details": {"cached_tokens": 10, "cache_write_tokens": 2048}}
        assert cache_token_counts(usage) == (10, 2048)

    def test_openai_responses_api_object(self):
        usage = types.SimpleNamespace(
            input_tokens=5000, input_tokens_details=types.SimpleNamespace(cached_tokens=1024)
        )
        assert cache_token_counts(usage) == (1024, 0)

    def test_anthropic_usage(self):
        usage = types.SimpleNamespace(
            input_tokens=50, cache_read_input_tokens=3000, cache_creation_input_tokens=1200
        )
        assert cache_token_counts(usage) == (3000, 1200)
        assert anthropic_input_tokens(usage) == 4250

    def test_gemini_usage_metadata(self):
        usage = types.SimpleNamespace(prompt_token_count=9000, cached_content_token_count=8192)
        assert cache_token_counts(usage) == (8192, 0)

    def test_nothing_cached_adds_no_keys(self):
        counts = {"prompt_tokens": 1}
        assert with_cache_tokens(counts, {"prompt_tokens_details": {"cached_tokens": 0}}) == {
            "prompt_tokens": 1
        }
        assert cache_token_counts(None) == (0, 0)


def _anthropic_message(usage, text="ok"):
    return types.SimpleNamespace(
        content=[types.SimpleNamespace(type="text", text=text)],
        stop_reason="end_turn",
        usage=usage,
    )


def _anthropic(message):
    svc = AnthropicService(api_key="sk-ant-test-key")
    svc.client = MagicMock()
    svc.client.messages.stream.return_value = anthropic_stream(message)
    return svc


class TestAnthropicUsage:
    def test_prompt_tokens_include_cache_reads_and_writes(self):
        usage = types.SimpleNamespace(
            input_tokens=40, output_tokens=10,
            cache_read_input_tokens=3000, cache_creation_input_tokens=0,
        )
        out = _anthropic(_anthropic_message(usage)).generate(
            prompt="p", model_name="claude-opus-5-5"
        )
        assert out["usage"] == {
            "prompt_tokens": 3040,
            "completion_tokens": 10,
            "total_tokens": 3050,
            "cached_input_tokens": 3000,
        }
        # 40 x $4 + 3000 x $0.20 + 10 x $20 (claude-opus-5-5)
        assert out["metadata"]["cost_usd"] == pytest.approx((160 + 600 + 200) / 1e6)

    def test_structured_call_is_priced_from_the_catalog(self):
        """It used to bill every model at Claude 3.5 Sonnet's $3 / $15."""
        usage = types.SimpleNamespace(input_tokens=1000, output_tokens=100)
        out = _anthropic(_anthropic_message(usage, text="{}")).generate_structured(
            prompt="p", system_prompt="s", json_schema={"type": "object"},
            model_name="claude-fable-5-2",
        )
        assert out["metadata"]["cost_usd"] == pytest.approx((1000 * 8 + 100 * 40) / 1e6)


class TestRecordedCost:
    def test_openai_answer_records_cost_with_cache_reads(self):
        svc = OpenAIService(api_key="sk-openai-test-key")
        svc.client = MagicMock()
        svc.client.chat.completions.create.return_value = chat_chunks(
            {
                "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 2000,
                    "completion_tokens": 100,
                    "total_tokens": 2100,
                    "prompt_tokens_details": {"cached_tokens": 1024},
                },
            }
        )
        out = svc.generate(prompt="p", model_name="gpt-4o")
        assert out["usage"]["cached_input_tokens"] == 1024
        # 976 x $2.50 + 1024 x $1.25 + 100 x $10 (gpt-4o)
        assert out["metadata"]["cost_usd"] == pytest.approx((2440 + 1280 + 1000) / 1e6)

    def test_service_without_own_pricing_gets_the_catalog_price(self):
        from ai_services.grok_service import GrokService

        svc = GrokService.__new__(GrokService)
        out = svc._create_response_dict(
            content="ok", model="grok-4.7",
            usage={"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
            metadata={"finish_reason": "stop"},
        )
        assert out["metadata"]["cost_usd"] == pytest.approx((1000 * 2 + 100 * 6) / 1e6)

    def test_batch_answer_is_priced_at_the_batch_discount(self):
        svc = OpenAIService.__new__(OpenAIService)
        out = svc._create_response_dict(
            content="ok", model="gpt-4o",
            usage={"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
            metadata={"execution_mode": "batch"},
        )
        assert out["metadata"]["cost_usd"] == pytest.approx((2500 + 1000) / 1e6 / 2)

    def test_failed_call_and_own_price_are_left_alone(self):
        svc = OpenAIService.__new__(OpenAIService)
        failed = svc._create_response_dict(
            content="", model="gpt-4o", usage={}, success=False, metadata={}
        )
        assert "cost_usd" not in failed["metadata"]
        priced = svc._create_response_dict(
            content="ok", model="gpt-4o", usage={"prompt_tokens": 1}, metadata={"cost_usd": 1.5}
        )
        assert priced["metadata"]["cost_usd"] == 1.5


class TestJudgeCallMetadata:
    def test_records_cost_mode_and_cache_counts(self):
        from judge_output import call_metadata

        out = call_metadata(
            {
                "usage": {
                    "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                    "cached_input_tokens": 8,
                },
                "metadata": {"cost_usd": 0.5, "execution_mode": "batch", "noise": 1},
            }
        )
        assert out == {
            "input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
            "cached_input_tokens": 8, "cost_usd": 0.5, "execution_mode": "batch",
        }
