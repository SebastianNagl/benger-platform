"""Prompt caching: the invariant start of a prompt as a cache breakpoint.

* ``ai_services.prompt_cache``: finding the start every call shares and
  turning it into Anthropic ``cache_control`` blocks that keep the text.
* The Anthropic service sends a long system prompt and ``cache_prefix`` as
  cached blocks whose text, joined, is exactly the prompt.
* The judges pass the start of the prompt that is the same for every answer
  (never the answer or its fields), the generation the instruction text
  before the first task field.
* The default judge templates put the answer after the case, the reference,
  the criterion and the rubric.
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
import tasks  # noqa: E402,F401  (loads generation.llm_generation_service in its import order)

from ai_services import prompt_cache as pc  # noqa: E402
from ai_services.anthropic_service import AnthropicService  # noqa: E402
from sdk_stream_fakes import anthropic_stream  # noqa: E402

LONG_CASE = "Sachverhalt: " + "A verkauft B ein Fahrrad. " * 300  # ~7,800 chars


def _text(content):
    """The text a Messages content (string or blocks) carries."""
    if isinstance(content, str):
        return content
    return "".join(block["text"] for block in content)


class TestInvariantPrefix:
    def test_prefix_ends_at_the_line_break_before_the_first_varying_value(self):
        rendered = "Fall: X\nLösung: Y\nAntwort: abc\nRegeln"
        varying = f"Fall: X\nLösung: Y\nAntwort: {pc.VARYING_SENTINEL}\nRegeln"
        assert pc.invariant_prefix(rendered, varying) == "Fall: X\nLösung: Y\n"

    def test_no_line_break_before_the_answer_means_no_prefix(self):
        assert pc.invariant_prefix("abc", pc.VARYING_SENTINEL) is None
        assert pc.invariant_prefix("", "x") is None

    def test_sentinel_values_replace_every_copy_of_a_varying_value(self):
        values = {"prediction": "Antwort", "copy": "Antwort", "fall": "X", "empty": ""}
        out = pc.sentinel_values(values, ["Antwort", "", None])
        assert out == {
            "prediction": pc.VARYING_SENTINEL,
            "copy": pc.VARYING_SENTINEL,
            "fall": "X",
            "empty": "",
        }


class TestAnthropicBlocks:
    def test_short_system_prompt_stays_a_string(self):
        assert pc.anthropic_system("kurz") == "kurz"

    def test_long_system_prompt_is_one_cached_block(self):
        system = "x" * pc.MIN_CACHE_PREFIX_CHARS
        assert pc.anthropic_system(system) == [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]

    def test_prefix_splits_the_prompt_without_changing_its_text(self):
        prompt = LONG_CASE + "\nAntwort: abc"
        content = pc.anthropic_user_content(prompt, LONG_CASE + "\n")
        assert content[0]["cache_control"] == {"type": "ephemeral"}
        assert "cache_control" not in content[1]
        assert _text(content) == prompt

    @pytest.mark.parametrize(
        "prompt,prefix",
        [
            (LONG_CASE + "\nAntwort", None),
            (LONG_CASE + "\nAntwort", "kurz\n"),  # too short
            (LONG_CASE + "\nAntwort", "anderer Anfang\n" * 400),  # not the start
            (LONG_CASE, LONG_CASE),  # nothing after it
        ],
    )
    def test_plain_prompt_otherwise(self, prompt, prefix):
        assert pc.anthropic_user_content(prompt, prefix) == prompt

    def test_the_system_prompt_counts_toward_the_minimum(self):
        prefix = "y" * 100 + "\n"
        prompt = prefix + "Antwort"
        assert pc.anthropic_user_content(prompt, prefix) == prompt
        system = "s" * pc.MIN_CACHE_PREFIX_CHARS
        assert isinstance(pc.anthropic_user_content(prompt, prefix, system), list)

    def test_cache_prefix_kwargs_only_for_a_cacheable_prefix(self):
        assert pc.cache_prefix_kwargs("sys", "kurz\n") == {}
        assert pc.cache_prefix_kwargs("sys", None) == {}
        assert pc.cache_prefix_kwargs("sys", LONG_CASE) == {"cache_prefix": LONG_CASE}


def _anthropic():
    svc = AnthropicService(api_key="sk-ant-test-key")
    svc.client = MagicMock()
    message = types.SimpleNamespace(
        content=[types.SimpleNamespace(type="text", text='{"ok": 1}')],
        stop_reason="end_turn",
        usage=types.SimpleNamespace(input_tokens=1, output_tokens=1),
    )
    svc.client.messages.stream.return_value = anthropic_stream(message)
    return svc


class TestAnthropicRequests:
    def test_generate_sends_breakpoints_with_the_same_text(self):
        svc = _anthropic()
        system = "Du bist Korrektor. " * 300
        prompt = LONG_CASE + "\nAntwort: abc"
        svc.generate(
            prompt=prompt, system_prompt=system, model_name="claude-opus-5-5",
            cache_prefix=LONG_CASE + "\n",
        )
        params = svc.client.messages.stream.call_args.kwargs
        assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert _text(params["system"]) == system
        content = params["messages"][0]["content"]
        assert [("cache_control" in block) for block in content] == [True, False]
        assert _text(content) == prompt

    def test_generate_without_prefix_sends_the_plain_request(self):
        svc = _anthropic()
        svc.generate(prompt="frage", system_prompt="kurz", model_name="claude-opus-5-5")
        params = svc.client.messages.stream.call_args.kwargs
        assert params["system"] == "kurz"
        assert params["messages"][0]["content"] == "frage"
        assert "cache_prefix" not in params

    def test_structured_call_caches_the_schema_system_prompt_and_prefix(self):
        svc = _anthropic()
        prompt = LONG_CASE + "\nAntwort: abc"
        schema = {"type": "object", "properties": {f"k{i}": {"type": "string"} for i in range(200)}}
        svc.generate_structured(
            prompt=prompt, system_prompt="Bewerte.", json_schema=schema,
            model_name="claude-opus-5-5", cache_prefix=LONG_CASE + "\n",
        )
        params = svc.client.messages.stream.call_args.kwargs
        assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert _text(params["system"]).startswith("Bewerte.")
        assert _text(params["messages"][0]["content"]) == prompt


def _judge(**kwargs):
    from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator

    defaults = {"ai_service": MagicMock(), "judge_model": "claude-opus-5-5"}
    defaults.update(kwargs)
    return LLMJudgeEvaluator(**defaults)


class TestJudgePrefix:
    def test_single_criterion_prefix_stops_before_the_answer(self):
        judge = _judge(max_retries=1)
        judge.ai_service.generate.return_value = {
            "success": True, "content": '{"score": 4, "justification": "gut"}',
            "usage": {}, "metadata": {},
        }
        judge._evaluate_single_criterion(
            context=LONG_CASE, ground_truth="Musterlösung", prediction="Die Antwort",
            criterion="correctness",
        )
        call = judge.ai_service.generate.call_args.kwargs
        prefix = call["cache_prefix"]
        assert call["prompt"].startswith(prefix)
        assert "Die Antwort" not in prefix
        assert LONG_CASE in prefix and "Musterlösung" in prefix and "Scoring Rubric" in prefix

    def test_single_criterion_short_prompt_sends_no_prefix(self):
        judge = _judge(max_retries=1)
        judge.ai_service.generate.return_value = {
            "success": True, "content": '{"score": 4, "justification": "gut"}',
            "usage": {}, "metadata": {},
        }
        judge._evaluate_single_criterion(
            context="kurz", ground_truth="gt", prediction="p", criterion="correctness"
        )
        assert "cache_prefix" not in judge.ai_service.generate.call_args.kwargs

    def test_multidim_prefix_leaves_out_the_answer_and_its_fields(self):
        judge = _judge(
            max_retries=1,
            custom_criteria={"subsumtion": {"max_score": 2.0}},
            custom_prompt_template=(
                "Fall:\n{{fall}}\nKurzantwort:\n{{kurzantwort}}\nBearbeitung:\n{prediction}\n"
            ),
        )
        judge.ai_service.generate_structured.return_value = {
            "success": True,
            "content": '{"scores": {"subsumtion": {"score": 1.0, "reason": "ok"}}, '
            '"total_score": 1.0, "overall_assessment": ""}',
            "usage": {}, "metadata": {},
        }
        judge._evaluate_multidim_single_call(
            "ctx", "gt", "Volltext der Antwort",
            task_data={"fall": LONG_CASE}, field_outputs={"kurzantwort": "Ja"},
        )
        call = judge.ai_service.generate_structured.call_args.kwargs
        assert call["cache_prefix"] == f"Fall:\n{LONG_CASE}\nKurzantwort:\n"
        assert call["prompt"].startswith(call["cache_prefix"])

    def test_rubric_mode_prefix_ends_before_the_bearbeitung(self):
        judge = _judge(
            max_retries=1,
            custom_criteria={"a": {"max_score": 1.0}},
            custom_prompt_template="{context}\n{ground_truth}\n{prediction}\n",
        )
        judge.rubric_mode = True
        judge.ai_service.generate_structured.return_value = {
            "success": True, "content": "{}", "usage": {}, "metadata": {},
        }
        judge._evaluate_multidim_single_call(LONG_CASE, "Musterlösung", "Antwort des Prüflings")
        call = judge.ai_service.generate_structured.call_args.kwargs
        prefix = call["cache_prefix"]
        assert "Antwort des Prüflings" not in prefix
        assert "<musterloesung>" in prefix and prefix.endswith("\n")
        assert call["prompt"].startswith(prefix)


class TestDefaultJudgeTemplates:
    """The default templates, rendered by the judge, put the answer after
    the case, the reference, the criterion and the rubric, so the cache
    prefix the judge sends holds all of them and no answer text."""

    REFERENCE = "Musterlösung: " + "Der Anspruch besteht aus § 433 BGB. " * 60
    ANSWER = "Die Bearbeitung des Prüflings XYZ-4711"

    @pytest.mark.parametrize("answer_type", ["text", "choices", "span_selection", "numeric"])
    def test_answer_type_templates_cache_everything_before_the_answer(self, answer_type):
        from ml_evaluation.llm_judge_prompts import get_criteria_for_type

        judge = _judge(max_retries=1, answer_type=answer_type)
        judge.ai_service.generate.return_value = {
            "success": True, "content": '{"score": 4, "justification": "gut"}',
            "usage": {}, "metadata": {},
        }
        criterion = get_criteria_for_type(answer_type)[0]
        judge._evaluate_single_criterion(
            context=LONG_CASE, ground_truth=self.REFERENCE, prediction=self.ANSWER,
            criterion=criterion,
        )
        call = judge.ai_service.generate.call_args.kwargs
        prefix = call["cache_prefix"]
        config = judge.all_criteria[criterion]
        assert call["prompt"].startswith(prefix)
        assert self.ANSWER not in prefix and self.ANSWER in call["prompt"]
        assert LONG_CASE in prefix and self.REFERENCE in prefix
        assert config["rubric"] in prefix

    def test_pairwise_caches_everything_before_both_answers(self):
        judge = _judge(max_retries=1)
        judge.ai_service.generate.return_value = {
            "success": True, "content": '{"preference": "A", "justification": "x"}',
            "usage": {}, "metadata": {},
        }
        judge.evaluate_pairwise(
            context=LONG_CASE, ground_truth=self.REFERENCE,
            response_a="Antwort A 0815", response_b="Antwort B 4711", criterion="correctness",
        )
        call = judge.ai_service.generate.call_args.kwargs
        prefix = call["cache_prefix"]
        assert call["prompt"].startswith(prefix)
        assert LONG_CASE in prefix and self.REFERENCE in prefix
        assert judge.all_criteria["correctness"]["description"] in prefix
        assert "Antwort A 0815" not in prefix and "Antwort B 4711" not in prefix


class TestGenerationPrefix:
    def test_instruction_text_before_the_first_task_field(self):
        from generation.llm_generation_service import _instruction_cache_prefix
        from generation_structure_parser import GenerationStructureParser

        instruction = "Lies den Fall und beantworte die Frage.\n" * 120
        structure = {
            "system_prompt": "Du bist Jurist.",
            "instruction_prompt": {
                "template": instruction + "Fall:\n{{fall}}\nFrage: {{frage}}",
                "fields": {"fall": "$fall", "frage": "$frage"},
            },
        }
        parser = GenerationStructureParser()
        task = {"fall": "A verkauft B ein Rad.", "frage": "Anspruch?"}
        prompts, _ = parser.process_generation_structure(task, structure)
        prefix = _instruction_cache_prefix(parser, structure, task, prompts["instruction_prompt"])
        assert prefix == instruction + "Fall:\n"

    def test_unrenderable_structure_gives_no_prefix(self):
        from generation.llm_generation_service import _instruction_cache_prefix

        parser = MagicMock()
        parser.process_generation_structure.side_effect = ValueError("boom")
        assert _instruction_cache_prefix(parser, {}, {"a": 1}, "prompt") is None
