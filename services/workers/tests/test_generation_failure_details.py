"""What a generation call that produced no answer leaves behind.

In the Qwen/Qwen4-35B-A3B benchmark of 2026-12-12, 267 cells failed because
the model reasoned until ``max_tokens`` and returned no answer text. A failed
trial writes no ``generations`` row, so neither the usage, the finish reason
nor the reasoning of those calls was stored anywhere, and 58 cells that hit
DeepInfra's 900 s request timeout were recorded as "Unknown AI service
error". These tests cover:

* the failure record (``GenerationCallFailed``) the worker builds from the
  provider's answer, and its way through a trial onto the job
  (``response_generations.failure_details`` and ``failure_reasoning``, the
  latest failure, and ``failed_attempts``, every failed call);
* the reasoning token counts each provider reports, kept in the usage;
* DeepInfra's per-call limit, bound by the job's deadline, and a timeout
  message that says which limit the call ran into.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os

os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")
os.environ.pop("E2E_TEST_MODE", None)

from unittest.mock import MagicMock, patch

import pytest
import tasks  # noqa: F401  (loads generation.llm_generation_service in its import order)
from ai_services import call_deadline
from ai_services import deepinfra_service as di_mod
from ai_services.base_service import BaseAIService
from ai_services.deepinfra_service import DeepInfraService
from ai_services.reasoning import reasoning_token_count, with_reasoning_tokens
from generation.llm_generation_service import (
    GenerationCallFailed,
    _add_usage,
    _extract_response,
    _failure_record,
)
from provider_fakes import recorded_response

LIMIT = 64000
REASONING = "Zunächst ist zu prüfen, ob ein Anspruch besteht. " * 400


def _reasoning_only_body(completion_tokens: int = LIMIT, finish_reason: str = "length") -> dict:
    """A DeepInfra answer with reasoning and no answer text, as
    Qwen/Qwen4-35B-A3B returned it on 174 ZJS Fälle cells."""
    body = recorded_response("deepinfra_deepseek_r1")
    body["model"] = "Qwen/Qwen4-35B-A3B"
    message = body["choices"][0]["message"]
    message["content"] = ""
    message["reasoning_content"] = REASONING
    body["choices"][0]["finish_reason"] = finish_reason
    body["usage"] = {
        "prompt_tokens": 2279,
        "completion_tokens": completion_tokens,
        "total_tokens": 2279 + completion_tokens,
        "completion_tokens_details": {"reasoning_tokens": completion_tokens},
    }
    return body


def _model():
    model = MagicMock()
    model.provider = "DeepInfra"
    return model


# ---------------------------------------------------------------------------
# Reasoning token counts
# ---------------------------------------------------------------------------
class TestReasoningTokenCount:
    @pytest.mark.parametrize(
        "usage, expected",
        [
            ({"completion_tokens_details": {"reasoning_tokens": 812}}, 812),
            ({"output_tokens_details": {"reasoning_tokens": 64}}, 64),
            ({"thoughts_token_count": 1500}, 1500),
            ({"completion_tokens_details": {"reasoning_tokens": 0}}, 0),
            ({"completion_tokens": 10}, None),
            ({"completion_tokens_details": None}, None),
            ({"completion_tokens_details": {"reasoning_tokens": True}}, None),
            (None, None),
        ],
    )
    def test_shapes(self, usage, expected):
        assert reasoning_token_count(usage) == expected

    def test_sdk_object(self):
        details = MagicMock(spec=["reasoning_tokens"])
        details.reasoning_tokens = 33
        usage = MagicMock(spec=["completion_tokens_details"])
        usage.completion_tokens_details = details
        assert reasoning_token_count(usage) == 33

    def test_with_reasoning_tokens_adds_only_reported_counts(self):
        counts = {"prompt_tokens": 1}
        assert with_reasoning_tokens(dict(counts), {}) == counts
        assert with_reasoning_tokens(dict(counts), {"thoughts_token_count": 7}) == {
            "prompt_tokens": 1,
            "reasoning_tokens": 7,
        }

    def test_deepinfra_usage_keeps_reasoning_tokens(self, fake_http):
        body = recorded_response("deepinfra_deepseek_r1")
        body["usage"]["completion_tokens_details"] = {"reasoning_tokens": 41}
        fake_http(body)
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="deepseek-ai/DeepSeek-R1-0528", max_tokens=LIMIT
        )
        assert out["usage"]["reasoning_tokens"] == 41

    def test_openai_chat_usage_keeps_reasoning_tokens(self):
        from ai_services.openai_service import OpenAIService

        usage = OpenAIService._chat_usage(
            {
                "prompt_tokens": 5,
                "completion_tokens": 900,
                "total_tokens": 905,
                "completion_tokens_details": {"reasoning_tokens": 640},
            }
        )
        assert usage == {
            "prompt_tokens": 5,
            "completion_tokens": 900,
            "total_tokens": 905,
            "reasoning_tokens": 640,
        }

    def test_google_usage_keeps_thinking_tokens(self):
        from ai_services.google_service import GoogleService
        from google.genai import types as gtypes
        from sdk_stream_fakes import google_stream

        body = recorded_response("google_thought_parts")
        body["usageMetadata"] = {
            "promptTokenCount": 2500,
            "candidatesTokenCount": 318,
            "thoughtsTokenCount": 1200,
            "totalTokenCount": 2500 + 318 + 1200,
        }
        svc = GoogleService(api_key="test-google-key")
        svc.client = MagicMock()
        svc.client.models.generate_content_stream.return_value = google_stream(
            gtypes.GenerateContentResponse.model_validate(body)
        )
        out = svc.generate(prompt="p", model_name="gemini-3.1-pro-preview", max_tokens=LIMIT)
        assert out["usage"]["reasoning_tokens"] == 1200

    def test_format_retry_sums_reasoning_tokens(self):
        total = _add_usage(
            {"prompt_tokens": 1, "completion_tokens": 10, "reasoning_tokens": 8},
            {"prompt_tokens": 2, "completion_tokens": 5, "reasoning_tokens": 3},
        )
        assert total["reasoning_tokens"] == 11
        assert total["completion_tokens"] == 15


# ---------------------------------------------------------------------------
# The failure record
# ---------------------------------------------------------------------------
class TestFailureRecord:
    def test_reasoning_only_answer_through_deepinfra(self, fake_http):
        fake_http(_reasoning_only_body())
        response = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="Qwen/Qwen4-35B-A3B", max_tokens=LIMIT
        )
        with pytest.raises(GenerationCallFailed) as raised:
            _extract_response(
                response,
                model=_model(),
                model_id="Qwen/Qwen4-35B-A3B",
                ai_service=MagicMock(),
                base_metadata={},
                max_tokens=LIMIT,
            )
        failure = raised.value
        assert "returned only reasoning" in str(failure)
        assert failure.reasoning == REASONING.strip()
        details = failure.details
        assert details["finish_reason"] == "length"
        assert details["truncated"] is True
        assert details["max_tokens"] == LIMIT
        assert details["reasoning_chars"] == len(REASONING.strip())
        assert details["usage"]["prompt_tokens"] == 2279
        assert details["usage"]["completion_tokens"] == LIMIT
        assert details["usage"]["reasoning_tokens"] == LIMIT
        assert details["usage"]["cost_usd"] > 0

    def test_limit_reached_under_a_normal_stop_is_truncated(self, fake_http):
        fake_http(_reasoning_only_body(finish_reason="stop"))
        response = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="Qwen/Qwen4-35B-A3B", max_tokens=LIMIT
        )
        details, _ = _failure_record(response, LIMIT)
        assert details["finish_reason"] == "stop"
        assert details["truncated"] is True

    def test_turn_ended_without_answer_below_the_limit(self, fake_http):
        # Task 762b7db3 in round 1: 22,340 characters of reasoning, then
        # the model ended its turn without an answer.
        fake_http(_reasoning_only_body(completion_tokens=6200, finish_reason="stop"))
        response = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="Qwen/Qwen4-35B-A3B", max_tokens=16000
        )
        details, _ = _failure_record(response, 16000)
        assert details["truncated"] is False
        assert details["usage"]["completion_tokens"] == 6200

    def test_error_response_records_no_usage(self):
        response = BaseAIService.__new__(DeepInfraService)._create_error_response(
            RuntimeError("HTTP 400: bad request"), "m", "DeepInfra"
        )
        details, reasoning = _failure_record(response, 4000)
        assert details["usage"] is None
        assert details["error_type"] == response["metadata"]["error_type"]
        assert details["truncated"] is False
        assert reasoning is None

    def test_provider_error_raises_with_record(self):
        response = {
            "success": False,
            "error": "boom",
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "metadata": {"error_type": "api_error"},
        }
        with pytest.raises(GenerationCallFailed) as raised:
            _extract_response(
                response,
                model=_model(),
                model_id="m",
                ai_service=MagicMock(),
                base_metadata={},
                max_tokens=4000,
            )
        assert str(raised.value) == "boom"
        assert raised.value.details["usage"] is None
        assert raised.value.details["error_type"] == "api_error"

    def test_flat_usage_shape(self):
        details, _ = _failure_record(
            {"response_text": "", "prompt_tokens": 3, "completion_tokens": 9, "total_tokens": 12},
            100,
        )
        assert details["usage"] == {"prompt_tokens": 3, "completion_tokens": 9, "total_tokens": 12}


# ---------------------------------------------------------------------------
# Through a trial onto the job
# ---------------------------------------------------------------------------
EARLIER = {"finish_reason": "length", "usage": {"completion_tokens": 64000, "cost_usd": 0.0232},
           "run_index": 0, "failed_at": "2026-12-12T10:00:00+00:00"}


def _run_failing_trial(ai_service, *, prepare=None, run_index=0):
    """One trial of ``generate_llm_responses`` whose call fails; returns the
    job (``response_generations`` row) the worker updated. ``prepare(gen,
    db)`` sets up the job as earlier trials or a retry left it."""
    import tasks as tasks_module
    from tasks import generate_llm_responses
    from test_tasks_key_resolution_audit import (
        _build_db_query_side_effect,
        _build_fixtures,
    )

    db = MagicMock()
    # The job's runs are counted from its generations rows: a failed trial
    # wrote none (a bare Mock would count as one completed run).
    db.execute.return_value.scalar.return_value = 0
    db.execute.return_value.fetchall.return_value = []
    gen, project, task, model = _build_fixtures()
    db.query.side_effect = _build_db_query_side_effect(gen, project, task, model)
    gen.failed_attempts = None
    if prepare is not None:
        prepare(gen, db)
    mock_user_aware = MagicMock()
    mock_user_aware.get_ai_service_for_user.return_value = ai_service
    mock_user_aware.get_ai_service_for_model_row.return_value = ai_service
    with patch.object(tasks_module, "HAS_DATABASE", True), \
         patch.object(tasks_module, "HAS_AI_SERVICES", True), \
         patch.object(tasks_module, "HAS_GENERATION_PARSER", True), \
         patch.object(tasks_module, "SessionLocal", MagicMock(return_value=db)), \
         patch.object(tasks_module, "user_aware_ai_service", mock_user_aware), \
         patch.object(tasks_module, "notify_task_completed", MagicMock()):
        generate_llm_responses(
            generation_id="gen-1",
            config_data={"project_id": "p1"},
            model_id="gpt-4",
            user_id="u1",
            structure_key="default",
            organization_id=None,
            run_index=run_index,
        )
    return gen


class TestStoredOnTheJob:
    def test_reasoning_only_failure_is_kept_on_the_job(self, fake_http):
        fake_http(_reasoning_only_body(completion_tokens=10**6))
        gen = _run_failing_trial(DeepInfraService(api_key="di-test"))
        assert gen.status == "failed"
        assert "returned only reasoning" in gen.error_message
        details = gen.failure_details
        assert details["finish_reason"] == "length"
        assert details["truncated"] is True
        assert details["usage"]["completion_tokens"] == 10**6
        assert details["usage"]["reasoning_tokens"] == 10**6
        assert details["reasoning_chars"] == len(REASONING.strip())
        assert details["run_index"] == 0
        assert gen.failure_reasoning == REASONING.strip()
        (attempt,) = gen.failed_attempts
        assert attempt["usage"]["completion_tokens"] == 10**6
        assert attempt["finish_reason"] == "length"
        assert attempt["truncated"] is True
        assert attempt["run_index"] == 0
        assert attempt["failed_at"]

    def test_retry_appends_to_the_earlier_failed_attempts(self, fake_http):
        """A retry clears failure_details but not failed_attempts: the
        failed first call keeps its usage beside the retried one."""
        fake_http(_reasoning_only_body(completion_tokens=50000))

        def _retried(gen, db):
            gen.failed_attempts = [EARLIER]

        gen = _run_failing_trial(DeepInfraService(api_key="di-test"), prepare=_retried)
        assert gen.failure_details["usage"]["completion_tokens"] == 50000
        earlier, latest = gen.failed_attempts
        assert earlier == EARLIER
        assert latest["usage"]["completion_tokens"] == 50000

    def test_sibling_trial_failing_after_the_latch_appends(self, fake_http):
        """Trial 1 of a multi-run job fails while trial 0 turns the job
        failed: its call's usage is appended to trial 0's, and the
        latest-failure view stays trial 0's.

        The session models PostgreSQL's row lock: trial 0 commits while
        trial 1 finishes, so only a read that locks the row (and so waits
        for trial 0's commit) sees trial 0's record; an unlocked read sees
        the row as it was and the append would overwrite trial 0's."""
        fake_http(_reasoning_only_body(completion_tokens=50000))

        def _latched_by_trial_0(gen, db):
            gen.runs_requested = 2

            def _refresh(obj, with_for_update=None, **_kwargs):
                if not with_for_update:
                    return
                obj.status = "failed"
                obj.failure_details = EARLIER
                obj.failed_attempts = [EARLIER]

            db.refresh.side_effect = _refresh

        gen = _run_failing_trial(
            DeepInfraService(api_key="di-test"), prepare=_latched_by_trial_0, run_index=1
        )
        assert gen.status == "failed"
        assert gen.failure_details == EARLIER
        earlier, sibling = gen.failed_attempts
        assert earlier == EARLIER
        assert sibling["run_index"] == 1
        assert sibling["usage"]["completion_tokens"] == 50000

    def test_failure_without_provider_answer_records_none(self):
        ai_service = MagicMock()
        ai_service.is_available.return_value = True
        ai_service._key_resolution_route = "user"
        ai_service._provider_name = "openai"
        ai_service._invocation_user_id = "u1"
        ai_service._invocation_organization_id = None
        ai_service._invocation_project_id = None

        def _generate(**kwargs):
            raise RuntimeError("database went away")

        ai_service.generate = _generate
        gen = _run_failing_trial(ai_service)
        assert gen.status == "failed"
        assert gen.failure_details is None
        assert gen.failure_reasoning is None
        assert gen.failed_attempts is None


# ---------------------------------------------------------------------------
# DeepInfra's per-call limit and timeout message
# ---------------------------------------------------------------------------
def _session_that(on_post):
    class _Session:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, *args, **kwargs):
            return on_post(kwargs)

    return _Session


class TestDeepInfraTimeout:
    def test_default_limit_outlasts_the_former_900_s_within_the_job(self, monkeypatch):
        """The benchmark's 58 timeouts hit the former 900 s limit and all
        worked on retry; the limit must stay inside the generation queue's
        soft time limit, which ends the job."""
        import celery_queues

        monkeypatch.delenv("DEEPINFRA_REQUEST_TIMEOUT_S", raising=False)
        # A fresh copy of the module, read without the variable; the loaded
        # module (and the classes other modules hold) stays untouched.
        spec = importlib.util.spec_from_file_location(
            "ai_services._deepinfra_default", di_mod.__file__
        )
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        default = fresh.DEEPINFRA_REQUEST_TIMEOUT_S
        soft_limit, _ = celery_queues.time_limits_for("tasks.generate_response")
        assert 900 < default <= soft_limit

    def test_limit_without_deadline(self):
        assert di_mod._request_timeout_s() == float(di_mod.DEEPINFRA_REQUEST_TIMEOUT_S)

    def test_job_deadline_lowers_the_limit(self):
        token = call_deadline.set_deadline(300)
        try:
            assert 295 < di_mod._request_timeout_s() <= 300
        finally:
            call_deadline.reset_deadline(token)

    def test_no_time_left_does_not_start_the_call(self):
        token = call_deadline.set_deadline(1, "the generation time limit")
        try:
            with pytest.raises(call_deadline.CallTimeoutError, match="no time left"):
                di_mod._request_timeout_s()
        finally:
            call_deadline.reset_deadline(token)

    def test_request_gets_the_limit(self, monkeypatch, fake_http):
        sent = {}

        def _post(kwargs):
            sent.update(kwargs)
            from provider_fakes import FakeResponse

            return FakeResponse(recorded_response("deepinfra_deepseek_r1"))

        monkeypatch.setattr(di_mod.aiohttp, "ClientSession", _session_that(_post))
        token = call_deadline.set_deadline(600)
        try:
            DeepInfraService(api_key="di-test").generate(
                prompt="p", model_name="deepseek-ai/DeepSeek-R1-0528", max_tokens=100
            )
        finally:
            call_deadline.reset_deadline(token)
        # What was left of the 600 s deadline when the call started.
        assert sent["timeout"].total <= 600
        assert sent["timeout"].total < di_mod.DEEPINFRA_REQUEST_TIMEOUT_S

    def test_timeout_message_names_the_limit(self, monkeypatch, fake_http):
        def _post(kwargs):
            raise asyncio.TimeoutError()

        monkeypatch.setattr(di_mod.aiohttp, "ClientSession", _session_that(_post))
        monkeypatch.setattr(di_mod, "_sleep", lambda *_: asyncio.sleep(0))
        out = DeepInfraService(api_key="di-test").generate(
            prompt="p", model_name="deepseek-ai/DeepSeek-R1-0528", max_tokens=100
        )
        assert out["success"] is False
        assert out["error"] == (
            "DeepInfra call timed out: the answer did not finish within "
            f"{di_mod.DEEPINFRA_REQUEST_TIMEOUT_S} s"
        )
        assert out["metadata"]["error_type"] == "timeout"

    def test_timeout_under_a_job_deadline_names_it(self, monkeypatch, fake_http):
        def _post(kwargs):
            raise asyncio.TimeoutError()

        monkeypatch.setattr(di_mod.aiohttp, "ClientSession", _session_that(_post))
        monkeypatch.setattr(di_mod, "_sleep", lambda *_: asyncio.sleep(0))
        token = call_deadline.set_deadline(120, "the generation time limit")
        try:
            out = DeepInfraService(api_key="di-test").generate(
                prompt="p", model_name="deepseek-ai/DeepSeek-R1-0528", max_tokens=100
            )
        finally:
            call_deadline.reset_deadline(token)
        assert out["error"].startswith(
            "DeepInfra call timed out: the call ran into the generation time limit ("
        )


class TestMessagelessErrors:
    def test_timeout_without_message_is_named(self):
        svc = BaseAIService.__new__(DeepInfraService)
        out = svc._create_error_response(asyncio.TimeoutError(), "m", "DeepInfra")
        assert out["error"] == "DeepInfra call timed out"

    def test_other_error_without_message_names_its_type(self):
        svc = BaseAIService.__new__(DeepInfraService)
        out = svc._create_error_response(ConnectionResetError(), "m", "DeepInfra")
        assert out["error"] == "DeepInfra call failed (ConnectionResetError)"
