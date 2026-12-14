"""Reasoning that leaked into the answer ahead of a stray ``</think>`` moves
to the reasoning when the generation worker stores the answer.

In the Bienenelfe benchmark (2026-12-13) vLLM's reasoning parser passed the
tail of the reasoning into ``content`` of 17 ZJS Fälle answers (3
Bienenelfe-Mini, 14 Bienenelfe-1.1), followed by a stray ``</think>`` and
then the real answer. The leaked part was a median of about 7,000
characters, about 60% of the stored text, and it was stored and scored as
answer. The generation worker (``llm_generation_service._extract_response``,
for the first answer and a format-retry answer) now moves everything up to
and including that tag into the stored reasoning and records the move in
``response_metadata``. Provider responses stay as the provider sent them, so
an LLM judge whose verdict quotes ``</think>`` reaches the evaluator intact.

The cases: a stray closing tag (moved, appended to the reasoning the server
returned, or the whole reasoning when it returned none), a balanced
``<think>...</think>`` pair and an answer without tags (unchanged), an
answer that is only leaked reasoning (rejected as empty, as an answer with
only reasoning was before), and an unclosed ``<think>`` cut off at
``max_tokens`` (unchanged and still flagged truncated, as since PR 854).
"""

from __future__ import annotations

import json
import logging
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")

import pytest  # noqa: E402
from ai_services.base_service import (  # noqa: E402
    BaseAIService,
    append_reasoning,
    split_leaked_reasoning,
)
from ai_services.deepinfra_service import DeepInfraService  # noqa: E402
from ai_services.openai_compatible_service import OpenAICompatibleService  # noqa: E402
from fake_vllm import FakeVllm  # noqa: E402
from provider_fakes import custom_service, recorded_response  # noqa: E402

import tasks as tasks_module  # noqa: E402

# A shortened Bienenelfe-1.1 ZJS Fälle answer: the server returned the head
# of the reasoning as reasoning, the tail of it as content, then the stray
# closing tag and the Gutachten.
REASONING_HEAD = (
    "Okay, ich soll den Fall im Gutachtenstil lösen. Zuerst prüfe ich die "
    "Anspruchsgrundlage § 823 Abs. 1 BGB. A hat das Fahrrad des B beschädigt, "
    "das ist eine Eigentumsverletzung."
)
REASONING_TAIL = (
    "Die Rechtswidrigkeit ist indiziert, Rechtfertigungsgründe sind nicht "
    "ersichtlich. A handelte fahrlässig, § 276 Abs. 2 BGB. Also besteht der "
    "Anspruch. Jetzt schreibe ich das Gutachten.\n"
)
ANSWER = (
    "# Lösung\n\n"
    "B könnte gegen A einen Anspruch auf Schadensersatz aus § 823 Abs. 1 BGB "
    "haben.\n\n"
    "I. Rechtsgutsverletzung\n\n"
    "Das Fahrrad steht im Eigentum des B. Durch die Beschädigung hat A das "
    "Eigentum des B verletzt.\n\n"
    "Ergebnis: B hat gegen A einen Anspruch aus § 823 Abs. 1 BGB."
)
LEAKED = REASONING_TAIL + "</think>"
CONTENT = LEAKED + "\n\n" + ANSWER


class _Service(BaseAIService):
    """The smallest concrete service, to reach the shared response builder."""

    def _initialize_client(self):
        return None

    def is_available(self):
        return True

    def generate(self, *args, **kwargs):
        raise NotImplementedError

    def generate_structured(self, *args, **kwargs):
        raise NotImplementedError


def _response(content, reasoning=None, **metadata):
    return _Service()._create_response_dict(
        content=content,
        model="bienenelfe-1.1",
        usage={"prompt_tokens": 1700, "completion_tokens": 13000, "total_tokens": 14700},
        metadata={"finish_reason": "stop", "truncated": False, "max_tokens": 64000, **metadata},
        reasoning=reasoning,
    )


# ---------------------------------------------------------------------------
# The helpers
# ---------------------------------------------------------------------------
class TestSplitLeakedReasoning:
    def test_stray_closing_tag_splits_off_the_leaked_part(self):
        assert split_leaked_reasoning(CONTENT) == (ANSWER, LEAKED)

    @pytest.mark.parametrize(
        "content",
        [
            ANSWER,
            "<think>" + REASONING_TAIL + "</think>\n\n" + ANSWER,
            "<think>" + REASONING_HEAD + " " + REASONING_TAIL,
            "",
            None,
        ],
        ids=["no_tag", "balanced_pair", "unclosed_open_tag", "empty", "none"],
    )
    def test_without_a_stray_closing_tag_nothing_changes(self, content):
        assert split_leaked_reasoning(content) == (content, None)

    def test_the_last_stray_closing_tag_ends_the_leak(self):
        content = "erst</think>dann</think>\n" + ANSWER
        assert split_leaked_reasoning(content) == (ANSWER, "erst</think>dann</think>")

    def test_a_pair_after_the_stray_tag_stays_in_the_answer(self):
        rest = ANSWER + " <think>x</think> Ende."
        assert split_leaked_reasoning(LEAKED + rest) == (rest, LEAKED)

    def test_a_tag_alone_leaves_the_answer(self):
        assert split_leaked_reasoning("</think>\n\n" + ANSWER) == (ANSWER, "</think>")

    def test_append_reasoning(self):
        assert append_reasoning("Kopf ", "\nSchwanz\x00</think>") == "Kopf\n\nSchwanz</think>"
        assert append_reasoning(None, LEAKED) == LEAKED.strip()
        assert append_reasoning(None, " \x00 ") is None


# ---------------------------------------------------------------------------
# Provider responses stay as the provider sent them
# ---------------------------------------------------------------------------
class TestProviderResponseUnchanged:
    def test_response_builder_keeps_the_stray_tag(self):
        out = _response(CONTENT, reasoning=REASONING_HEAD)
        assert out["content"] == CONTENT
        assert out["reasoning"] == REASONING_HEAD
        assert "leaked_reasoning_moved" not in out["metadata"]
        assert out["metadata"]["truncated"] is False

    def test_unclosed_reasoning_at_the_limit_stays_and_is_truncated(self):
        # PR 854: the unclosed reasoning returned as the answer at max_tokens.
        content = "<think>" + REASONING_HEAD + " " + REASONING_TAIL
        out = _Service()._create_response_dict(
            content=content,
            model="Qwen/Qwen3.5-122B-A10B",
            usage={"prompt_tokens": 1900, "completion_tokens": 16000, "total_tokens": 17900},
            metadata={"finish_reason": "stop", "truncated": False, "max_tokens": 16000},
        )
        assert out["content"] == content
        assert out["reasoning"] is None
        assert out["metadata"]["truncated"] is True

    def test_streamed_leak_is_returned_as_sent(self, fake_vllm):
        out = _vllm_service(fake_vllm).generate("Löse den Fall.", "system", max_tokens=64000)
        assert out["success"] is True, out.get("error")
        assert out["metadata"]["streamed"] is True
        assert out["content"] == CONTENT
        assert out["reasoning"] == REASONING_HEAD
        assert "leaked_reasoning_moved" not in out["metadata"]

    def test_deepinfra_leak_is_returned_as_sent(self, fake_http):
        body = recorded_response("deepinfra_deepseek_r1")
        body["choices"][0]["message"]["content"] = CONTENT
        body["choices"][0]["message"]["reasoning_content"] = REASONING_HEAD
        fake_http(body)
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="deepseek-ai/DeepSeek-R1", max_tokens=64000
        )
        assert out["content"] == CONTENT
        assert out["reasoning"] == REASONING_HEAD


@pytest.fixture()
def fake_vllm(monkeypatch):
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    server = FakeVllm().start()
    # Bienenelfe's shape: the reasoning parser hands over to the answer too
    # early, so the tail of the reasoning streams as content.
    server.reasoning = [REASONING_HEAD[:60], REASONING_HEAD[60:]]
    server.answer = [REASONING_TAIL[:70], REASONING_TAIL[70:], "</think>", "\n\n", ANSWER]
    yield server
    server.stop()


def _vllm_service(server):
    return OpenAICompatibleService(
        base_url=server.base_url,
        api_key="ck-test",
        endpoint_model_name="bienenelfe-1.1",
        supports_seed=False,
        timeout_s=5,
    )


class TestJudgeVerdict:
    def test_verdict_quoting_the_tag_reaches_the_evaluator_intact(self, fake_http):
        # A judge re-scoring one of the stored answers quotes the stray tag.
        from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator

        verdict = json.dumps(
            {
                "begruendung": "Die Antwort beginnt mit Überlegungen: '... Gutachten.</think> # Lösung ...'.",
                "score": 2,
            },
            ensure_ascii=False,
        )
        body = recorded_response("vllm_reasoning_content")
        body["choices"][0]["message"]["content"] = verdict
        fake_http(body)
        judge = LLMJudgeEvaluator(
            ai_service=custom_service(), judge_model="custom-x", score_scale="1-5", max_retries=1
        )
        result = judge._evaluate_single_criterion(
            context="", ground_truth="ja", prediction=CONTENT, criterion="correctness"
        )
        assert result["_raw_output"] == verdict
        assert result["score"] == 2.0


# ---------------------------------------------------------------------------
# Through the generation worker to the stored row
# ---------------------------------------------------------------------------
def _serve(fake_http, content):
    """Serve a recorded vLLM response with ``content`` as the answer and
    ``REASONING_HEAD`` as the reasoning."""
    body = recorded_response("vllm_reasoning_content")
    body["choices"][0]["message"]["content"] = content
    body["choices"][0]["message"]["reasoning_content"] = REASONING_HEAD
    fake_http(body)


class TestStoredGeneration:
    def _stored(self, fake_http, content):
        from test_tasks_key_resolution_audit import _run as run_generation_trial

        _serve(fake_http, content)
        result, _, rows = run_generation_trial(custom_service(), organization_id=None)
        assert result["status"] == "success", result
        assert len(rows) == 1
        return rows[0], json.loads(rows[0].response_metadata)

    def test_leak_is_stored_as_reasoning(self, fake_http):
        row, metadata = self._stored(fake_http, CONTENT)
        assert row.response_content == ANSWER
        assert row.reasoning == REASONING_HEAD + "\n\n" + LEAKED.strip()
        assert metadata["leaked_reasoning_moved"] is True
        assert metadata["leaked_reasoning_chars"] == len(LEAKED)

    def test_leak_without_returned_reasoning_becomes_the_reasoning(self, fake_http):
        from test_tasks_key_resolution_audit import _run as run_generation_trial

        # A server without a reasoning parser, the template opening <think>.
        body = recorded_response("vllm_reasoning_content")
        body["choices"][0]["message"]["content"] = REASONING_HEAD + " " + CONTENT
        body["choices"][0]["message"].pop("reasoning_content", None)
        fake_http(body)
        result, _, rows = run_generation_trial(custom_service(), organization_id=None)
        assert result["status"] == "success", result
        assert rows[0].response_content == ANSWER
        assert rows[0].reasoning == (REASONING_HEAD + " " + LEAKED).strip()

    @pytest.mark.parametrize(
        "content",
        [ANSWER, "<think>" + REASONING_TAIL + "</think>\n\n" + ANSWER],
        ids=["no_tag", "balanced_pair"],
    )
    def test_other_answers_are_stored_unchanged(self, fake_http, content):
        row, metadata = self._stored(fake_http, content)
        assert row.response_content == content
        assert row.reasoning == REASONING_HEAD
        assert "leaked_reasoning_moved" not in metadata
        assert "leaked_reasoning_chars" not in metadata

    def test_answer_of_only_leaked_reasoning_is_rejected_as_empty(self, fake_http, caplog):
        from test_tasks_key_resolution_audit import _run as run_generation_trial

        _serve(fake_http, REASONING_TAIL + "</think>\n")
        with caplog.at_level(logging.ERROR, logger="tasks"):
            result, _, rows = run_generation_trial(custom_service(), organization_id=None)
        assert result["status"] == "failed"
        assert "empty answer for gpt-4; the model returned only reasoning" in caplog.text
        assert not any(row.status == "completed" for row in rows)


RETRY_TAIL = "Ich gebe die Lösung jetzt als JSON aus.\n"
RETRY_ANSWER = '{"loesung": "B hat gegen A einen Anspruch aus § 823 Abs. 1 BGB."}'


class TestFormatRetry:
    """A first answer the parser cannot read is asked again; both answers
    have their leak moved, the reasoning keeps both, the metadata counts
    both, and the re-ask quotes the first answer without its leak."""

    def test_both_leaks_are_moved(self):
        from test_tasks_key_resolution_audit import (
            _build_ai_service,
            _build_db_query_side_effect,
            _build_fixtures,
        )

        db = MagicMock()
        gen, project, task, model = _build_fixtures()
        gen.structure_key = "default"
        project.label_config = (
            '<View><Text name="text" value="$text"/>'
            '<TextArea name="loesung" toName="text"/></View>'
        )
        project.generation_config["prompt_structures"][0]["structure"].update(
            {"structured_output": "off", "format_retry": {"message": "Bitte nur JSON."}}
        )
        db.query.side_effect = _build_db_query_side_effect(gen, project, task, model)
        stored = []
        db.add.side_effect = stored.append

        def _reply(content):
            return {
                "success": True,
                "content": content,
                "reasoning": REASONING_HEAD,
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                "metadata": {"finish_reason": "stop", "truncated": False},
            }

        ai_service = _build_ai_service("user", "u1", None)
        ai_service.generate = MagicMock(side_effect=[
            _reply(CONTENT),
            _reply(RETRY_TAIL + "</think>\n" + RETRY_ANSWER),
        ])
        user_aware = MagicMock()
        user_aware.get_ai_service_for_user.return_value = ai_service
        user_aware.get_ai_service_for_model_row.return_value = ai_service

        with patch.object(tasks_module, "HAS_DATABASE", True), \
             patch.object(tasks_module, "HAS_AI_SERVICES", True), \
             patch.object(tasks_module, "HAS_GENERATION_PARSER", True), \
             patch.object(tasks_module, "SessionLocal", MagicMock(return_value=db)), \
             patch.object(tasks_module, "user_aware_ai_service", user_aware), \
             patch.object(tasks_module, "notify_task_completed", MagicMock()), \
             patch("feature_flags.worker.flag_enabled_or_default", return_value=True):
            result = tasks_module.generate_llm_responses(
                generation_id="gen-1",
                config_data={"project_id": "p1"},
                model_id="gpt-4",
                user_id="u1",
                structure_key="default",
                organization_id=None,
            )

        assert result["status"] == "success", result
        assert ai_service.generate.call_count == 2
        continuation = ai_service.generate.call_args_list[1].kwargs["continuation"]
        assert continuation[0] == {"role": "assistant", "content": ANSWER}

        [row] = [o for o in stored if hasattr(o, "response_metadata")]
        retry_leak = RETRY_TAIL + "</think>"
        assert row.response_content == RETRY_ANSWER
        assert row.first_response_content == ANSWER
        assert row.reasoning == (
            REASONING_HEAD + "\n\n" + LEAKED.strip()
            + "\n---\n"
            + REASONING_HEAD + "\n\n" + retry_leak.strip()
        )
        metadata = json.loads(row.response_metadata)
        assert metadata["format_retry"] == {"attempts": 1, "error": None}
        assert metadata["leaked_reasoning_moved"] is True
        assert metadata["leaked_reasoning_chars"] == len(LEAKED) + len(retry_leak)
