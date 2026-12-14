"""Reasoning that leaked into the answer ahead of a stray ``</think>`` moves
to the reasoning at generation time.

In the Bienenelfe benchmark (2026-12-13) vLLM's reasoning parser passed the
tail of the reasoning into ``content`` of 17 ZJS Fälle answers (3
Bienenelfe-Mini, 14 Bienenelfe-1.1), followed by a stray ``</think>`` and
then the real answer. The leaked part was a median of about 7,000
characters, about 60% of the stored text, and it was stored and scored as
answer. The shared response builder (``BaseAIService._create_response_dict``,
used by every provider) now moves everything up to and including that tag
into the reasoning and records the move in the metadata.

The cases: a stray closing tag (moved, appended to the reasoning the server
returned, or the whole reasoning when it returned none), a balanced
``<think>...</think>`` pair and an answer without tags (unchanged), and an
unclosed ``<think>`` cut off at ``max_tokens`` (unchanged and still flagged
truncated, as since PR 854). They run on the helper, through the custom
endpoint client streaming from a fake vLLM over real sockets, through the
DeepInfra parser, and through the generation worker to the stored row.
"""

from __future__ import annotations

import json
import os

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
# The shared response builder
# ---------------------------------------------------------------------------
class TestResponseBuilder:
    def test_leaked_tail_moves_behind_the_returned_reasoning(self):
        out = _response(CONTENT, reasoning=REASONING_HEAD)
        assert out["content"] == ANSWER
        assert out["reasoning"] == REASONING_HEAD + "\n\n" + LEAKED.strip()
        assert out["metadata"]["leaked_reasoning_moved"] is True
        assert out["metadata"]["leaked_reasoning_chars"] == len(LEAKED)
        assert out["metadata"]["truncated"] is False

    def test_leak_without_returned_reasoning_becomes_the_reasoning(self):
        # A server without a reasoning parser, the template opening <think>.
        out = _response(REASONING_HEAD + " " + CONTENT)
        assert out["content"] == ANSWER
        assert out["reasoning"] == (REASONING_HEAD + " " + LEAKED).strip()
        assert out["metadata"]["leaked_reasoning_moved"] is True

    @pytest.mark.parametrize(
        "content",
        [ANSWER, "<think>" + REASONING_TAIL + "</think>\n\n" + ANSWER],
        ids=["no_tag", "balanced_pair"],
    )
    def test_other_answers_stay_as_returned(self, content):
        out = _response(content, reasoning=REASONING_HEAD)
        assert out["content"] == content
        assert out["reasoning"] == REASONING_HEAD
        assert "leaked_reasoning_moved" not in out["metadata"]
        assert "leaked_reasoning_chars" not in out["metadata"]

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
        assert "leaked_reasoning_moved" not in out["metadata"]

    def test_error_response_is_untouched(self):
        out = _Service()._create_error_response(RuntimeError("boom"), "bienenelfe-1.1")
        assert out["content"] == ""
        assert "leaked_reasoning_moved" not in out["metadata"]


# ---------------------------------------------------------------------------
# The custom endpoint client, streaming from a fake vLLM over real sockets
# ---------------------------------------------------------------------------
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


class TestCustomEndpoint:
    def test_streamed_leak_is_moved(self, fake_vllm):
        out = _vllm_service(fake_vllm).generate("Löse den Fall.", "system", max_tokens=64000)
        assert out["success"] is True, out.get("error")
        assert out["metadata"]["streamed"] is True
        assert out["content"] == ANSWER
        assert out["reasoning"] == REASONING_HEAD + "\n\n" + LEAKED.strip()
        assert out["metadata"]["leaked_reasoning_moved"] is True
        assert out["metadata"]["leaked_reasoning_chars"] == len(LEAKED)

    def test_structured_answer_is_validated_without_the_leak(self, fake_http):
        body = recorded_response("vllm_reasoning_content")
        body["choices"][0]["message"]["content"] = (
            REASONING_TAIL + '</think>\n{"kurzantwort": "Ja", "begruendung": "§ 823 BGB"}'
        )
        fake_http(body)
        schema = {
            "type": "object",
            "properties": {"kurzantwort": {"type": "string"}, "begruendung": {"type": "string"}},
        }
        out = custom_service().generate_structured(
            prompt="p", system_prompt="s", json_schema=schema, model_name="custom-x"
        )
        assert json.loads(out["content"]) == {"kurzantwort": "Ja", "begruendung": "§ 823 BGB"}
        assert out["metadata"]["validation_status"] == "valid"
        assert out["reasoning"].endswith(LEAKED.strip())
        assert out["metadata"]["leaked_reasoning_moved"] is True


class TestDeepInfra:
    def test_leak_is_moved(self, fake_http):
        body = recorded_response("deepinfra_deepseek_r1")
        body["choices"][0]["message"]["content"] = CONTENT
        body["choices"][0]["message"]["reasoning_content"] = REASONING_HEAD
        fake_http(body)
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="deepseek-ai/DeepSeek-R1", max_tokens=64000
        )
        assert out["content"] == ANSWER
        assert out["reasoning"] == REASONING_HEAD + "\n\n" + LEAKED.strip()
        assert out["metadata"]["leaked_reasoning_moved"] is True


# ---------------------------------------------------------------------------
# Through the generation worker to the stored row
# ---------------------------------------------------------------------------
class TestStoredGeneration:
    def _stored(self, fake_http, content):
        from test_tasks_key_resolution_audit import _run as run_generation_trial

        body = recorded_response("vllm_reasoning_content")
        body["choices"][0]["message"]["content"] = content
        body["choices"][0]["message"]["reasoning_content"] = REASONING_HEAD
        fake_http(body)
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
        # The parser saw the answer only.
        assert "</think>" not in json.dumps(row.parsed_annotation, ensure_ascii=False)
        assert REASONING_TAIL.strip() not in json.dumps(row.parsed_annotation, ensure_ascii=False)

    def test_clean_answer_is_stored_unchanged(self, fake_http):
        row, metadata = self._stored(fake_http, ANSWER)
        assert row.response_content == ANSWER
        assert row.reasoning == REASONING_HEAD
        assert "leaked_reasoning_moved" not in metadata
