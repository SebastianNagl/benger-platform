"""Behavioral tests for OpenAICompatibleService (the BYOM generic client).

WHY THIS FILE EXISTS
--------------------
This client talks to USER-CONTROLLED endpoints, so its contract carries
security weight beyond the usual provider services:

- the remote server must receive ``endpoint_model_name``, never the
  ``custom-<uuid>`` PK;
- the Authorization header exists exactly when a credential exists
  (keyless local endpoints are a supported first-class case);
- cost comes from the row's per-million rates — the YAML cost cache never
  sees custom rows, so any regression here silently prices runs at 0;
- the base_url is re-resolved+validated (url_guard) at CALL time, the aiohttp
  connection is PINNED to the validated IPs (DNS-rebinding immunity), and
  redirects are refused — all load-bearing halves of the SSRF story;
- ``response_metadata`` must never contain the base_url (project exports
  embed it verbatim; shared results must not leak endpoint details);
- transient upstream failures (429/5xx/timeouts/connection drops) are
  retried with exponential backoff (decorated ``_generate_async_attempts``;
  the undecorated ``_generate_async`` outer converts terminal raises into
  the standard error dict), everything else fails fast in ONE attempt, and
  the attempt trail lands in ``metadata["retry_attempts"]``;
- on FAILURE the endpoint identity is scrubbed too: ``_sanitize_error_text``
  replaces base_url/host with ``<custom-endpoint>`` and IP literals with
  ``<redacted-ip>`` in ``response["error"]`` AND in every retry-history
  entry, capped at 500 chars keeping the head.

All HTTP is faked at the module's ``aiohttp`` seam — no network. Backoff
sleeps go through the ``ai_services.deepinfra_service._sleep`` seam — never
real waiting (see ``recorded_sleeps`` and the workers-conftest autouse
no-op).
"""

from __future__ import annotations

import os

# --- MUST run before importing the module under test ---
os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")

import asyncio  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

import ai_services.openai_compatible_service  # noqa: E402,F401

ocs_mod = sys.modules["ai_services.openai_compatible_service"]
from ai_services.openai_compatible_service import OpenAICompatibleService  # noqa: E402

BASE_URL = "https://models.example.org/v1"
REMOTE_MODEL = "meta-llama/Llama-3.3-70B-Instruct"
PK = "custom-3f2b6a9e-0000-4111-8222-333344445555"
KEY = "ck-credential-000-DEADBEEF"
PINNED_IP = "203.0.113.7"


class _FakePinnedConnector:
    """Stand-in for url_guard.pinned_connector's return value; records the
    validated IPs it was handed so tests can assert the session was pinned."""

    last_ips = None

    def __init__(self, ips):
        self.ips = ips
        _FakePinnedConnector.last_ips = ips


def _fake_pinned_connector(ips):
    return _FakePinnedConnector(ips)


def _openai_response(content="Hallo!", prompt_tokens=100, completion_tokens=50,
                     finish_reason="stop"):
    return {
        "choices": [
            {"message": {"content": content}, "finish_reason": finish_reason}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class _FakeStream:
    """Stand-in for ``aiohttp.ClientResponse.content`` (a StreamReader).

    The client reads bodies via ``content.iter_chunked`` through the
    size-capped reader (bounded_http). ``bytes_read`` records how much was
    actually pulled, so tests can prove an oversized body was abandoned
    early instead of buffered in full.
    """

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.bytes_read = 0

    async def iter_chunked(self, n):
        for chunk in self._chunks:
            self.bytes_read += len(chunk)
            yield chunk


class _FakeResponse:
    def __init__(self, status=200, json_data=None, text_data="", chunks=None):
        self.status = status
        self.content_length = None
        if chunks is None:
            if json_data is not None or not text_data:
                body = json.dumps(json_data if json_data is not None else {})
            else:
                body = text_data
            chunks = [body.encode("utf-8")]
        self._raw = b"".join(chunks)
        self.content = _FakeStream(chunks)

    async def json(self):
        return json.loads(self._raw)

    async def text(self):
        return self._raw.decode("utf-8")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    """Records post() kwargs (and the connector) on the class; serves the
    prepared response(s).

    Two forms:

    - single response (legacy): set ``response`` — every post() returns it;
    - queue: set ``responses`` to a list consumed one entry per post(); the
      LAST entry repeats once the queue is down to it (constant-failure and
      trailing-success tails need no padding).

    In either form, an entry that is an exception INSTANCE is raised from
    post() instead of returned — that is how timeout / connection-layer
    failures are simulated.
    """

    last_call = None
    last_connector = None
    response = None
    responses = None
    calls = 0

    def __init__(self, *args, **kwargs):
        _FakeSession.last_connector = kwargs.get("connector")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, headers=None, json=None, timeout=None, allow_redirects=True):
        _FakeSession.last_call = {
            "url": url,
            "headers": headers or {},
            "json": json,
            "allow_redirects": allow_redirects,
            "timeout": timeout,
        }
        _FakeSession.calls += 1
        if _FakeSession.responses:
            entry = (
                _FakeSession.responses.pop(0)
                if len(_FakeSession.responses) > 1
                else _FakeSession.responses[0]
            )
        else:
            entry = _FakeSession.response
        if isinstance(entry, BaseException):
            raise entry
        return entry


@pytest.fixture()
def fake_http(monkeypatch):
    fake_aiohttp = MagicMock()
    fake_aiohttp.ClientSession = _FakeSession
    fake_aiohttp.ClientTimeout = lambda total=None, **limits: {"total": total, **limits}
    monkeypatch.setattr(ocs_mod, "aiohttp", fake_aiohttp)

    # Call-time SSRF resolve+validate: no-op by default returning one pinned IP;
    # pinned_connector is faked so the session's connector is inspectable and no
    # real aiohttp connector is built. Individual tests override.
    import url_guard

    monkeypatch.setattr(
        url_guard, "resolve_and_validate", lambda u, **k: (u, [PINNED_IP])
    )
    monkeypatch.setattr(url_guard, "pinned_connector", _fake_pinned_connector)

    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    _FakeSession.last_call = None
    _FakeSession.last_connector = None
    _FakePinnedConnector.last_ips = None
    _FakeSession.response = _FakeResponse(200, _openai_response())
    _FakeSession.responses = None
    _FakeSession.calls = 0
    return _FakeSession


@pytest.fixture()
def recorded_sleeps(monkeypatch, _instant_ai_backoff_sleep):
    """Route the retry decorator's backoff through an instant recorder.

    ``async_retry_with_exponential_backoff`` awaits the module seam
    ``ai_services.deepinfra_service._sleep`` (shared by this BYOM client);
    recording the requested delays proves backoff was scheduled without
    ever waiting it out. Depends on the workers-conftest autouse no-op
    (``_instant_ai_backoff_sleep``) so this re-patch is guaranteed to be
    applied after it and win.
    """
    from ai_services import deepinfra_service as di_mod

    delays: list = []

    async def _record(delay):
        delays.append(delay)

    monkeypatch.setattr(di_mod, "_sleep", _record)
    return delays


def _service(**overrides):
    kwargs = dict(
        base_url=BASE_URL,
        api_key=KEY,
        endpoint_model_name=REMOTE_MODEL,
        input_cost_per_million=5.0,
        output_cost_per_million=15.0,
        supports_seed=False,
    )
    kwargs.update(overrides)
    return OpenAICompatibleService(**kwargs)


def _walk_strings(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _walk_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _walk_strings(v)
    elif obj is not None:
        yield str(obj)


class TestRequestShape:
    def test_remote_model_is_endpoint_name_never_pk(self, fake_http):
        svc = _service()
        result = svc.generate("frage", "system", model_name=PK, max_tokens=64)
        assert result["success"] is True
        assert fake_http.last_call["json"]["model"] == REMOTE_MODEL
        assert PK not in json.dumps(fake_http.last_call["json"])
        assert fake_http.last_call["url"] == f"{BASE_URL}/chat/completions"

    def test_bearer_header_present_with_key(self, fake_http):
        _service().generate("q", "s", model_name=PK)
        assert fake_http.last_call["headers"]["Authorization"] == f"Bearer {KEY}"

    def test_no_auth_header_without_key(self, fake_http):
        _service(api_key=None).generate("q", "s", model_name=PK)
        assert "Authorization" not in fake_http.last_call["headers"]

    def test_keyless_service_is_available(self):
        assert _service(api_key=None).is_available() is True

    def test_seed_sent_only_when_supported(self, fake_http):
        _service(supports_seed=True).generate("q", "s", model_name=PK, seed=1234)
        assert fake_http.last_call["json"]["seed"] == 1234

        _service(supports_seed=False).generate("q", "s", model_name=PK, seed=1234)
        assert "seed" not in fake_http.last_call["json"]

    def test_seed_is_sent_by_default_and_recorded(self, fake_http):
        # Kolibri-1 K3: the constructor default sends the seed, and the
        # metadata records exactly the value sent.
        kwargs = dict(base_url=BASE_URL, api_key=KEY, endpoint_model_name=REMOTE_MODEL)
        result = OpenAICompatibleService(**kwargs).generate(
            "q", "s", model_name=PK, seed=42
        )
        assert fake_http.last_call["json"]["seed"] == 42
        assert result["metadata"]["seed"] == 42

    def test_unsent_seed_is_recorded_as_none(self, fake_http):
        result = _service(supports_seed=False).generate("q", "s", model_name=PK, seed=42)
        assert result["metadata"]["seed"] is None

    def test_request_timeout_bounds_silence_not_the_whole_answer(self, fake_http):
        # The row's timeout bounds every wait for data (the response head and
        # each streamed chunk); the whole streamed answer gets
        # MAX_STREAM_SECONDS, so a slow model that keeps streaming finishes.
        _service().generate("q", "s", model_name=PK)
        # The fake ClientTimeout returns its arguments.
        assert fake_http.last_call["timeout"] == {
            "total": ocs_mod.MAX_STREAM_SECONDS,
            "sock_connect": 300,
            "sock_read": 300,
        }
        _service(timeout_s=1200).generate("q", "s", model_name=PK)
        assert fake_http.last_call["timeout"]["sock_read"] == 1200
        assert fake_http.last_call["timeout"]["total"] == ocs_mod.MAX_STREAM_SECONDS

    def test_the_job_deadline_caps_the_whole_answer(self, fake_http):
        from ai_services.call_deadline import call_deadline

        with call_deadline(120):
            _service().generate("q", "s", model_name=PK)
        timeout = fake_http.last_call["timeout"]
        assert 115 < timeout["total"] <= 120
        assert timeout["sock_read"] == timeout["total"]

    def test_no_call_starts_when_the_job_has_no_time_left(self, fake_http, recorded_sleeps):
        from ai_services.call_deadline import call_deadline

        with call_deadline(2):
            result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "no time left" in result["error"]
        assert result["metadata"]["error_type"] == "timeout"
        assert fake_http.calls == 0

    def test_the_answer_is_requested_as_a_stream_with_usage(self, fake_http):
        _service().generate("q", "s", model_name=PK)
        payload = fake_http.last_call["json"]
        assert payload["stream"] is True
        assert payload["stream_options"] == {"include_usage": True}

    def test_redirects_disabled(self, fake_http):
        _service().generate("q", "s", model_name=PK)
        assert fake_http.last_call["allow_redirects"] is False


class TestReasoningParamPassthrough:
    """The row-declared reasoning knob (default_config.reasoning_config)
    is forwarded verbatim — and ONLY when declared AND supplied."""

    def test_declared_and_supplied_is_sent_and_recorded(self, fake_http):
        result = _service(reasoning_param="reasoning_effort").generate(
            "q", "s", model_name=PK, reasoning_effort="high"
        )
        assert fake_http.last_call["json"]["reasoning_effort"] == "high"
        assert result["metadata"]["reasoning_effort"] == "high"

    def test_undeclared_row_never_sends_reasoning_kwargs(self, fake_http):
        result = _service().generate(
            "q",
            "s",
            model_name=PK,
            reasoning_effort="high",
            thinking_budget=8000,
        )
        payload = fake_http.last_call["json"]
        assert "reasoning_effort" not in payload
        assert "thinking_budget" not in payload
        assert "reasoning_effort" not in result["metadata"]

    def test_declared_but_not_supplied_sends_nothing(self, fake_http):
        _service(reasoning_param="reasoning_effort").generate(
            "q", "s", model_name=PK
        )
        assert "reasoning_effort" not in fake_http.last_call["json"]

    def test_budget_style_param_forwarded_verbatim(self, fake_http):
        _service(reasoning_param="thinking_budget").generate(
            "q", "s", model_name=PK, thinking_budget=4096
        )
        assert fake_http.last_call["json"]["thinking_budget"] == 4096

    @pytest.mark.parametrize("default,sent", [("off", False), ("on", True), (False, False)])
    def test_thinking_switch_sends_the_declared_default(self, fake_http, default, sent):
        # A judge or sheet generation passes no reasoning value: the row's
        # declared default decides, sent the vLLM / Qwen way.
        result = _service(
            reasoning_param="enable_thinking", reasoning_default=default
        ).generate("q", "s", model_name=PK)
        payload = fake_http.last_call["json"]
        assert payload["chat_template_kwargs"] == {"enable_thinking": sent}
        assert "enable_thinking" not in payload
        assert result["metadata"]["enable_thinking"] == ("on" if sent else "off")

    def test_thinking_switch_takes_the_runs_value_over_the_default(self, fake_http):
        _service(reasoning_param="enable_thinking", reasoning_default="off").generate(
            "q", "s", model_name=PK, enable_thinking="on"
        )
        assert fake_http.last_call["json"]["chat_template_kwargs"] == {"enable_thinking": True}

    def test_thinking_switch_without_a_value_sends_nothing(self, fake_http):
        result = _service(reasoning_param="enable_thinking").generate("q", "s", model_name=PK)
        assert "chat_template_kwargs" not in fake_http.last_call["json"]
        assert "enable_thinking" not in result["metadata"]

    def test_other_knobs_ignore_the_declared_default(self, fake_http):
        # No default change for rows that declared a knob before: only the
        # thinking switch falls back to its default.
        _service(reasoning_param="reasoning_effort", reasoning_default="medium").generate(
            "q", "s", model_name=PK
        )
        assert "reasoning_effort" not in fake_http.last_call["json"]

    def test_undeclared_row_never_sends_the_thinking_switch(self, fake_http):
        _service().generate("q", "s", model_name=PK, enable_thinking="off")
        assert "chat_template_kwargs" not in fake_http.last_call["json"]

    def test_unknown_declared_param_is_ignored(self, fake_http):
        # An owner-supplied declaration outside the allowlist must not open
        # an arbitrary-payload-key channel — it degrades to "no knob".
        svc = _service(reasoning_param="tools")
        assert svc.reasoning_param is None
        svc.generate("q", "s", model_name=PK)
        assert "tools" not in fake_http.last_call["json"]

    def test_structured_path_forwards_via_nested_generate(self, fake_http):
        _service(reasoning_param="reasoning_effort").generate_structured(
            "q",
            "s",
            json_schema={"type": "object", "properties": {}},
            model_name=PK,
            reasoning_effort="low",
        )
        assert fake_http.last_call["json"]["reasoning_effort"] == "low"


class TestCostAndMetadata:
    def test_cost_from_row_rates(self, fake_http):
        fake_http.response = _FakeResponse(
            200, _openai_response(prompt_tokens=1_000_000, completion_tokens=1_000_000)
        )
        result = _service().generate("q", "s", model_name=PK)
        assert result["metadata"]["cost_usd"] == pytest.approx(20.0)

    def test_cost_zero_without_rates(self, fake_http):
        result = _service(
            input_cost_per_million=None, output_cost_per_million=None
        ).generate("q", "s", model_name=PK)
        assert result["metadata"]["cost_usd"] == 0.0

    def test_metadata_never_leaks_base_url(self, fake_http):
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        for s in _walk_strings(result["metadata"]):
            assert BASE_URL not in s
            assert "base_url" != s

    def test_provider_and_route_stamped(self, fake_http):
        svc = _service()
        svc._key_resolution_route = "custom_model_user_credential"
        svc._provider_name = "custom"
        result = svc.generate("q", "s", model_name=PK)
        assert result["metadata"]["provider"] == "Custom"
        assert result["metadata"]["provider_route"] == "custom_model_user_credential"


class TestFailureModes:
    def test_redirect_response_refused(self, fake_http):
        fake_http.response = _FakeResponse(302)
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "redirect" in result["error"].lower()

    def test_http_error_surfaced(self, fake_http, recorded_sleeps):
        fake_http.response = _FakeResponse(500, text_data="kaputt")
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "HTTP 500" in result["error"]
        # 5xx is retryable: 1 initial + 5 retries recorded, every backoff
        # routed through the instant recorder — no real sleeping.
        assert result["metadata"]["retry_count"] == 6
        assert len(recorded_sleeps) == 5

    def test_retry_warning_names_the_exception_and_http_status(
        self, fake_http, recorded_sleeps, caplog
    ):
        # Prod logged only "Transient upstream error, retry n/5": the cause
        # of a retry storm was invisible in the worker log.
        fake_http.response = _FakeResponse(503, text_data="upstream busy")
        with caplog.at_level("WARNING", logger="ai_services.deepinfra_service"):
            _service().generate("q", "s", model_name=PK)
        warnings = [
            r.getMessage() for r in caplog.records if "Transient upstream error" in r.getMessage()
        ]
        assert len(warnings) == 5
        assert "HTTP 503" in warnings[0]
        assert "upstream busy" in warnings[0]
        # The exception class leads the parenthesis.
        assert warnings[0].startswith("⏳ Transient upstream error (")
        assert warnings[0].split("(", 1)[1].split(",", 1)[0].isidentifier()
        assert "retry 1/5" in warnings[0]

    def test_url_guard_rejection_blocks_call(self, fake_http, recorded_sleeps, monkeypatch):
        import url_guard

        def _reject(url, **kwargs):
            raise ValueError(
                "URL host 'models.example.org' resolves to a private address"
            )

        monkeypatch.setattr(url_guard, "resolve_and_validate", _reject)
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "private address" in result["error"]
        assert fake_http.last_call is None  # no HTTP attempt was made
        # Guard rejections fail FAST: exactly one attempt, zero backoffs...
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []
        # ...and the persisted reason is scrubbed of the endpoint host.
        assert "models.example.org" not in result["error"]


class TestBodySizeCap:
    """Response bodies come from a user-controlled server and are read with
    a hard cap on decompressed bytes (bounded_http), never buffered whole."""

    def test_oversized_success_body_fails_fast_without_retry(
        self, fake_http, recorded_sleeps
    ):
        import bounded_http

        chunk = b"x" * (1024 * 1024)
        n_chunks = bounded_http.COMPLETION_MAX_BODY_BYTES // len(chunk) + 50
        resp = _FakeResponse(200, chunks=[chunk] * n_chunks)
        fake_http.responses = [resp]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "too large" in result["error"].lower()
        # Non-retryable: one attempt, no backoff.
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []
        assert fake_http.calls == 1
        # Reading stopped right after the cap was crossed.
        assert resp.content.bytes_read <= (
            bounded_http.COMPLETION_MAX_BODY_BYTES + len(chunk)
        )

    def test_body_under_cap_parses_normally(self, fake_http):
        payload = json.dumps(_openai_response(content="Hallo!")).encode()
        # Split across chunks to exercise reassembly.
        fake_http.response = _FakeResponse(
            200, chunks=[payload[:10], payload[10:40], payload[40:]]
        )
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["content"] == "Hallo!"

    def test_declared_oversized_content_length_rejected(self, fake_http):
        import bounded_http

        resp = _FakeResponse(200, _openai_response())
        resp.content_length = bounded_http.COMPLETION_MAX_BODY_BYTES + 1
        fake_http.response = resp
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "too large" in result["error"].lower()
        assert resp.content.bytes_read == 0

    @staticmethod
    def _event_stream(n_tokens, token="x", chunk_size=64 * 1024):
        """A vLLM-style SSE answer: one chunk event per token, then a
        finish event and [DONE], split into fixed-size network chunks."""
        event = (
            'data: {"id": "chatcmpl-0123456789abcdef", "object": '
            '"chat.completion.chunk", "created": 1764633600, "model": '
            '"qwen3-reasoning", "choices": [{"index": 0, "delta": '
            '{"content": "%s"}, "logprobs": null, "finish_reason": null}]}\n\n'
        ) % token
        body = (
            event * n_tokens
            + 'data: {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}\n\n'
            + "data: [DONE]\n\n"
        ).encode()
        resp = _FakeResponse(
            200, chunks=[body[i:i + chunk_size] for i in range(0, len(body), chunk_size)]
        )
        resp.content_type = "text/event-stream"
        return resp, len(body)

    def test_streamed_answer_larger_than_one_json_body_is_read_in_full(self, fake_http):
        # About 12 MiB on the wire: a long reasoning answer at vLLM's
        # ~250 bytes per token event, beyond the 8 MiB one-body cap.
        resp, size = self._event_stream(50_000)
        assert size > 8 * 1024 * 1024
        fake_http.response = resp
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True, result.get("error")
        assert result["content"] == "x" * 50_000
        assert resp.content.bytes_read == size

    def test_streamed_answer_over_the_stream_cap_fails_fast(
        self, fake_http, recorded_sleeps
    ):
        token = "y" * (256 * 1024)
        resp, size = self._event_stream(300, token=token, chunk_size=1024 * 1024)
        assert size > 64 * 1024 * 1024
        fake_http.responses = [resp]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "too large" in result["error"].lower()
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []
        assert fake_http.calls == 1
        assert resp.content.bytes_read <= 64 * 1024 * 1024 + 1024 * 1024

    def test_huge_5xx_error_body_is_truncated_and_still_retried(
        self, fake_http, recorded_sleeps
    ):
        import bounded_http

        chunk = b"e" * (1024 * 1024)
        big = _FakeResponse(503, chunks=[chunk] * 64)
        fake_http.responses = [big, _FakeResponse(200, _openai_response())]
        result = _service().generate("q", "s", model_name=PK)
        # The status (503) still decides: retried, then succeeded.
        assert result["success"] is True
        assert result["metadata"]["retry_count"] == 1
        assert len(recorded_sleeps) == 1
        assert big.content.bytes_read <= bounded_http.ERROR_BODY_MAX_BYTES + len(chunk)


class TestRetryBehavior:
    """The retry split: decorated ``_generate_async_attempts`` raises per
    attempt, the undecorated ``_generate_async`` outer converts the terminal
    raise into the standard error dict. Transient failures (429/5xx/timeout)
    back off and re-attempt (max_retries=5 → up to 6 attempts); everything
    else fails fast in exactly one attempt."""

    def test_500_retries_then_succeeds(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            _FakeResponse(500, text_data="wobble"),
            _FakeResponse(500, text_data="wobble"),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["retry_count"] == 2
        assert result["metadata"]["retry_attempts"][0]["is_rate_limit"] is False
        assert len(recorded_sleeps) == 2
        assert fake_http.calls == 3

    def test_429_retries_then_succeeds(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            _FakeResponse(429, text_data="slow down"),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["retry_count"] == 1
        assert result["metadata"]["retry_attempts"][0]["is_rate_limit"] is True
        assert len(recorded_sleeps) == 1

    def test_404_fails_fast_single_attempt(self, fake_http, recorded_sleeps):
        fake_http.responses = [_FakeResponse(404, text_data="no such route")]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "HTTP 404" in result["error"]
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []
        assert fake_http.calls == 1

    def test_401_fails_fast_error_type_auth(self, fake_http, recorded_sleeps):
        fake_http.responses = [_FakeResponse(401, text_data="bad credential")]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert result["metadata"]["error_type"] == "auth"
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []

    def test_timeout_error_is_retried(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            asyncio.TimeoutError(),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["retry_count"] == 1
        assert len(recorded_sleeps) == 1

    def test_a_timeout_is_retried_once_only(self, fake_http, recorded_sleeps):
        fake_http.responses = [asyncio.TimeoutError()]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert fake_http.calls == 2
        assert len(recorded_sleeps) == 1
        assert result["error"].startswith("Custom model call timed out: the endpoint sent nothing")
        assert result["metadata"]["error_type"] == "timeout"
        # The retry a caller's own loop would make is spent: callers such
        # as the sheet generator stop instead of waiting it out again.
        assert result["metadata"]["retryable"] is False
        assert result["metadata"]["retry_stop_reason"] == "timeout_retried"
        assert [a["retried"] for a in result["metadata"]["retry_attempts"]] == [True, False]

    def test_a_timeout_after_a_5xx_still_gets_its_one_retry(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            _FakeResponse(503, text_data="busy"),
            asyncio.TimeoutError(),
            asyncio.TimeoutError(),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert fake_http.calls == 3

    def test_no_retry_when_the_job_deadline_cannot_hold_another_attempt(
        self, fake_http, recorded_sleeps, monkeypatch
    ):
        from ai_services import call_deadline as deadline_mod
        from ai_services import deepinfra_service as di_mod

        # 10 s left, but the failed attempt took 60 s: another one would not
        # fit, so the job learns about the failure now.
        clock = iter([1000.0, 1060.0])
        monkeypatch.setattr(di_mod.time, "time", lambda: next(clock))
        monkeypatch.setattr(deadline_mod, "remaining_seconds", lambda: 10.0)
        fake_http.responses = [_FakeResponse(503, text_data="busy")]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert fake_http.calls == 1
        assert recorded_sleeps == []
        assert result["metadata"]["retry_attempts"][0]["retried"] is False
        assert result["metadata"]["retryable"] is False
        assert result["metadata"]["retry_stop_reason"] == "job_deadline"

    def test_an_exhausted_5xx_stays_retryable(self, fake_http, recorded_sleeps):
        fake_http.responses = [_FakeResponse(503, text_data="busy")]
        result = _service().generate("q", "s", model_name=PK)
        assert result["metadata"]["retryable"] is True
        assert "retry_stop_reason" not in result["metadata"]

    def test_the_worker_time_limit_reaches_the_job(self, fake_http, recorded_sleeps):
        # Celery's soft time limit is no provider failure: turned into an
        # error dict, the job went on with its next attempt and died at the
        # hard limit without a record.
        from celery.exceptions import SoftTimeLimitExceeded

        fake_http.responses = [SoftTimeLimitExceeded()]
        with pytest.raises(SoftTimeLimitExceeded):
            _service().generate("q", "s", model_name=PK)
        assert fake_http.calls == 1
        assert recorded_sleeps == []

    def test_the_worker_time_limit_reaches_the_job_from_the_structured_path(
        self, fake_http, recorded_sleeps
    ):
        from celery.exceptions import SoftTimeLimitExceeded

        fake_http.responses = [SoftTimeLimitExceeded()]
        with pytest.raises(SoftTimeLimitExceeded):
            _service().generate_structured("q", "s", {"type": "object"}, model_name=PK)

    def test_exhausted_retries_return_error_dict_with_full_history(
        self, fake_http, recorded_sleeps
    ):
        fake_http.responses = [
            _FakeResponse(503, text_data=f"upstream at {BASE_URL} unavailable")
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert result["error"].startswith("HTTP 503:")
        attempts = result["metadata"]["retry_attempts"]
        assert len(attempts) == 6
        assert [a["attempt"] for a in attempts] == [1, 2, 3, 4, 5, 6]
        assert [a["retried"] for a in attempts] == [True] * 5 + [False]
        for a in attempts:
            assert BASE_URL not in a["error"]
            assert "models.example.org" not in a["error"]
        assert result["metadata"]["retry_count"] == 6
        assert len(recorded_sleeps) == 5

    def test_e2e_mode_short_circuits_before_retry_machinery(
        self, fake_http, recorded_sleeps, monkeypatch
    ):
        monkeypatch.setenv("E2E_TEST_MODE", "true")
        # Poisoned queue: ANY HTTP attempt would raise.
        fake_http.responses = [RuntimeError("HTTP must not be reached in E2E mode")]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["e2e_test_mode"] is True
        assert fake_http.last_call is None
        assert fake_http.calls == 0
        assert recorded_sleeps == []


class TestDnsFailureFailsFast:
    """A host that does not resolve is a configuration error, not a transient
    upstream fault: retrying it 5 times with backoff only delayed the
    failure by minutes (a custom model pointing at a dead host made the
    rubric generation step spin for 2.5-4 minutes before reporting
    ``provider_unavailable``). DNS failures must fail in ONE attempt, while
    other connection-layer drops keep their retries."""

    @staticmethod
    def _connector_error(os_error):
        import aiohttp
        from aiohttp.client_reqrep import ConnectionKey

        key = ConnectionKey(
            "models.example.org", 443, True, True, None, None, None
        )
        if isinstance(os_error, __import__("socket").gaierror):
            return aiohttp.ClientConnectorDNSError(key, os_error)
        return aiohttp.ClientConnectorError(key, os_error)

    def test_dns_error_fails_fast_single_attempt(self, fake_http, recorded_sleeps):
        import socket

        fake_http.responses = [
            self._connector_error(
                socket.gaierror(socket.EAI_NONAME, "Name or service not known")
            )
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert fake_http.calls == 1
        assert result["metadata"]["retry_count"] == 1
        assert result["metadata"]["retry_attempts"][0]["retryable"] is False
        assert recorded_sleeps == []

    def test_temporary_dns_failure_also_fails_fast(self, fake_http, recorded_sleeps):
        # EAI_AGAIN is what a resolver without upstream answers for a dead
        # name too; the outer generation loop owns any whole-job retry.
        import socket

        fake_http.responses = [
            self._connector_error(
                socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
            )
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert fake_http.calls == 1
        assert recorded_sleeps == []

    def test_connection_refused_is_still_retried(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            self._connector_error(ConnectionRefusedError(111, "Connection refused")),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert fake_http.calls == 2
        assert len(recorded_sleeps) == 1

    def test_server_disconnect_is_still_retried(self, fake_http, recorded_sleeps):
        import aiohttp

        fake_http.responses = [
            aiohttp.ServerDisconnectedError(),
            _FakeResponse(200, _openai_response()),
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert len(recorded_sleeps) == 1

    def test_unreachable_invalid_host_fails_at_once_over_real_aiohttp(
        self, recorded_sleeps, monkeypatch
    ):
        """End to end through the real aiohttp client and the real resolver,
        the way the worker runs a self-hosted custom model
        (CUSTOM_MODEL_ALLOW_PRIVATE_URLS skips url_guard's own DNS lookup,
        so aiohttp resolves the host). ``.invalid`` never resolves
        (RFC 6761), with or without network access."""
        monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
        monkeypatch.delenv("E2E_TEST_MODE", raising=False)
        service = _service(base_url="https://e2e-rubric-unreachable.invalid/v1")
        result = service.generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []
        assert "e2e-rubric-unreachable.invalid" not in result["error"]


class TestErrorScrubbing:
    """``_sanitize_error_text`` must keep the endpoint's identity out of
    everything persisted on failure: ``response["error"]`` (lands in
    generations.error_message, exportable) AND every retry-history entry
    (lands in response_metadata, embedded verbatim in project exports)."""

    HOST = "models.example.org"

    def test_error_response_never_leaks_base_url_or_host(self, fake_http):
        fake_http.responses = [
            _FakeResponse(
                401,
                text_data=f"unauthorized for {BASE_URL} (upstream host {self.HOST})",
            )
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert result["error"].startswith("HTTP 401:")
        assert "<custom-endpoint>" in result["error"]
        # The WHOLE result dict — error included — must be clean.
        for s in _walk_strings(result):
            assert BASE_URL not in s
            assert self.HOST not in s

    def test_retry_history_error_entries_scrubbed(self, fake_http, recorded_sleeps):
        fake_http.responses = [
            _FakeResponse(503, text_data=f"connect to {self.HOST} failed")
        ]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        attempts = result["metadata"]["retry_attempts"]
        assert len(attempts) == 6
        for a in attempts:
            assert self.HOST not in a["error"]
            assert "<custom-endpoint>" in a["error"]

    def test_url_guard_message_host_and_ip_scrubbed(self, fake_http, monkeypatch):
        import url_guard

        def _reject(url, **kwargs):
            raise ValueError(
                "Custom model URL host 'models.example.org' resolves to "
                "10.0.0.5, which is a private-network address and not allowed"
            )

        monkeypatch.setattr(url_guard, "resolve_and_validate", _reject)
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert "models.example.org" not in result["error"]
        assert "10.0.0.5" not in result["error"]
        assert "private" in result["error"]

    def test_error_body_capped(self, fake_http):
        fake_http.responses = [_FakeResponse(400, text_data="x" * 5000)]
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is False
        assert result["error"].startswith("HTTP 400:")
        assert len(result["error"]) <= 500


class TestSSRFPinning:
    """The outbound connection is pinned to the IPs resolve_and_validate
    approved — a hostile TTL-0 rebind can't retarget it to an internal host."""

    def test_session_connector_is_pinned_to_validated_ips(self, fake_http):
        _service().generate("q", "s", model_name=PK)
        # The connector handed to ClientSession is the pinned one, built from
        # exactly the IPs resolve_and_validate returned.
        assert isinstance(fake_http.last_connector, _FakePinnedConnector)
        assert _FakePinnedConnector.last_ips == [PINNED_IP]

    def test_url_keeps_hostname_never_the_pinned_ip(self, fake_http):
        # TLS/SNI correctness: the request URL still targets the hostname, so
        # SNI + cert verification use the hostname; only the connector routes
        # the socket to the pinned IP.
        _service().generate("q", "s", model_name=PK)
        assert fake_http.last_call["url"] == f"{BASE_URL}/chat/completions"
        assert PINNED_IP not in fake_http.last_call["url"]

    def test_allow_private_forwards_empty_ips_no_pinning(self, fake_http, monkeypatch):
        # Self-hoster bypass: resolve_and_validate returns [] and the service
        # forwards it (pinned_connector([]) is a default connector upstream).
        import url_guard

        monkeypatch.setattr(url_guard, "resolve_and_validate", lambda u, **k: (u, []))
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert _FakePinnedConnector.last_ips == []

    def test_redirects_still_disabled_with_pinning(self, fake_http):
        _service().generate("q", "s", model_name=PK)
        assert fake_http.last_call["allow_redirects"] is False


class TestStructuredOutput:
    SCHEMA = {
        "type": "object",
        "properties": {"note": {"type": "string"}, "punkte": {"type": "integer"}},
        "required": ["note", "punkte"],
    }

    def test_schema_injected_into_system_prompt(self, fake_http):
        fake_http.response = _FakeResponse(
            200, _openai_response(content='{"note": "gut", "punkte": 11}')
        )
        result = _service().generate_structured("q", "sys", self.SCHEMA, model_name=PK)
        assert result["success"] is True
        sent_system = fake_http.last_call["json"]["messages"][0]["content"]
        # The actual schema (not a literal placeholder) must reach the model.
        assert '"punkte"' in sent_system
        assert result["metadata"]["schema_validated"] is True
        assert json.loads(result["content"]) == {"note": "gut", "punkte": 11}

    def test_invalid_json_flagged_not_crashed(self, fake_http):
        fake_http.response = _FakeResponse(
            200, _openai_response(content="kein json hier")
        )
        result = _service().generate_structured("q", "sys", self.SCHEMA, model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["validation_status"] in ("invalid", "extracted_only")
        assert result["metadata"]["schema_validated"] is False


class TestStructuredFailure:
    """The judge calls ``generate_structured``: a provider's HTTP error body
    must come back as the call's error, as ``generate`` returns it for a
    generation, with the endpoint scrubbed. The judge copies that text to the
    row's ``error_message`` (an HTTP 400 context-length error of a Giessen
    judge used to leave no trace)."""

    SCHEMA = TestStructuredOutput.SCHEMA

    def test_provider_error_body_reaches_the_caller_scrubbed(self, fake_http, recorded_sleeps):
        body = (
            '{"error": {"message": "This model\'s maximum context length is 32768 tokens. '
            f'However, you requested 57412 tokens (via {BASE_URL})", '
            '"code": "context_length_exceeded"}}'
        )
        fake_http.response = _FakeResponse(400, text_data=body)
        result = _service().generate_structured("q", "sys", self.SCHEMA, model_name=PK, max_tokens=32000)
        assert result["success"] is False
        assert result["error"].startswith("HTTP 400: ")
        assert "maximum context length is 32768 tokens" in result["error"]
        assert "context_length_exceeded" in result["error"]
        assert BASE_URL not in result["error"]
        assert "<custom-endpoint>" in result["error"]
        assert result["metadata"]["error_type"] == "context_length"
        # A 4xx is final: one attempt, no backoff.
        assert result["metadata"]["retry_count"] == 1
        assert recorded_sleeps == []

    def test_error_raised_while_validating_is_scrubbed_too(self, fake_http, monkeypatch):
        fake_http.response = _FakeResponse(200, _openai_response(content="{}"))

        def _boom(self, *args, **kwargs):
            raise RuntimeError(f"validator could not reach {BASE_URL}")

        monkeypatch.setattr(ocs_mod.ResponseValidator, "validate_response", _boom)
        result = _service().generate_structured("q", "sys", self.SCHEMA, model_name=PK)
        assert result["success"] is False
        assert BASE_URL not in result["error"]
        assert "<custom-endpoint>" in result["error"]


class TestE2EMode:
    def test_mock_path_skips_http(self, fake_http, monkeypatch):
        monkeypatch.setenv("E2E_TEST_MODE", "true")
        result = _service().generate("q", "s", model_name=PK)
        assert result["success"] is True
        assert result["metadata"]["e2e_test_mode"] is True
        assert fake_http.last_call is None

    def test_mock_reports_the_seed_the_real_request_would_send(self, monkeypatch):
        monkeypatch.setenv("E2E_TEST_MODE", "true")
        sent = _service(supports_seed=True).generate("q", "s", model_name=PK, seed=9)
        assert sent["metadata"]["seed"] == 9
        unsent = _service(supports_seed=False).generate("q", "s", model_name=PK, seed=9)
        assert unsent["metadata"]["seed"] is None
