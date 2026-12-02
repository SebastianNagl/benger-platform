"""Mutation-kill / pinning tests for the PROVIDER ROUTING in
``ai_services/user_aware_ai_service.py``.

WHY THIS FILE EXISTS
--------------------
``UserAwareAIService.get_ai_service_for_user`` (and its thin alias
``get_ai_service_for_model``) is the single point that turns a *provider
string* + the invoking user's stored API key into the concrete
``UserSpecific*`` service object that will actually run a generation.

On a research-grade benchmarking platform the worst silent failure here
is a **mis-route**: a provider string mapped to the WRONG ``UserSpecific*``
class means the wrong vendor's SDK/key/base-url is used for a model, so a
generation is attributed to (and billed against) the wrong provider — and
nothing downstream can tell, because the Generation row only records the
provider *name* we claimed, not which client truly ran. The second-worst
failure is a key-propagation bug: the returned service silently carries a
*global* key instead of THIS user's key, so one user's quota/identity is
used for another's benchmark run.

The routing logic is only exercised incidentally by the orchestration
integration tests (which patch ``get_ai_service_for_user`` wholesale via
``conftest.patch_ai_service``), so the contract below was never pinned
directly. This file pins it.

THE EXACT CONTRACT (hand-read from source, 2026-06-17)
------------------------------------------------------
``get_ai_service_for_user(db, user_id, provider, organization_id=None)``:

1. Resolve a key. With no ``organization_id`` it calls
   ``user_api_key_service.get_user_api_key(db, user_id, provider)`` — THIS
   is the seam we mock (the DB/decryption is behind it). With an
   ``organization_id`` it tries ``org_api_key_service.resolve_api_key(...)``.
2. If the resolved key is falsy → return ``None`` (NOT a keyless service).
3. Map ``provider.lower()`` through ``service_class_map`` to one of the
   seven ``UserSpecific*`` classes. Unknown provider → return ``None``.
   The match is **case-insensitive** (``provider.lower()``) and is an
   **exact dict-key lookup** — NOT a prefix/substring match.
4. Instantiate ``cls(user_api_key)`` — the user's key lands on
   ``service.api_key`` — and stamp four audit attrs:
   ``_key_resolution_route`` / ``_provider_name`` (== ``provider.lower()``)
   / ``_invocation_user_id`` / ``_invocation_organization_id``.

``get_ai_service_for_model(db, user_id, model_provider)`` just delegates to
``get_ai_service_for_user(db, user_id, model_provider)`` — its third arg is
a PROVIDER string, despite the ``model_*`` name. The model-id→provider
mapping happens upstream (worker/catalog), not in this module, so we pin it
on representative provider strings for every provider the platform offers.

ENV NOTE: importing ``user_aware_ai_service`` eagerly imports every
``UserSpecific*`` subclass (pulling provider SDKs) and constructs the
module-level ``EncryptionService`` singleton, which refuses to start
without a key/sentinel. The workers ``conftest.py`` already sets
``BENGER_TEST_MODE=1``, but we belt-and-braces the documented env vars at
the very TOP — BEFORE the import — so the file is runnable in isolation.
"""

from __future__ import annotations

import os

# --- MUST run before importing the module under test (see module docstring) ---
os.environ.setdefault("ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcw==")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("BENGER_TEST_MODE", "1")

from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

# Import the SUBMODULE object (not just the symbols) so we can monkeypatch
# the key-resolution seam exactly where the routing code looks it up. The
# routing module binds ``user_api_key_service`` by name at import time
# (``from user_api_key_service import user_api_key_service``), so the seam to
# replace is ``uaas_mod.user_api_key_service`` — patching the source singleton
# elsewhere would NOT be seen by the routing code.
#
# NB: ``from ai_services import user_aware_ai_service`` does NOT give the
# submodule — ``ai_services/__init__.py`` rebinds that name to the
# ``UserAwareAIService`` *instance* (``from .user_aware_ai_service import
# user_aware_ai_service``), shadowing the submodule. We import the module via
# its dotted path and grab it from ``sys.modules`` to be unambiguous.
import ai_services.user_aware_ai_service  # noqa: E402,F401
import sys  # noqa: E402

uaas_mod = sys.modules["ai_services.user_aware_ai_service"]
from ai_services.user_aware_ai_service import (  # noqa: E402
    UserAwareAIService,
    UserSpecificAnthropicService,
    UserSpecificCohereService,
    UserSpecificDeepInfraService,
    UserSpecificGoogleService,
    UserSpecificGrokService,
    UserSpecificMistralService,
    UserSpecificOpenAIService,
)


# A sentinel key value that is unmistakably "this user's key", so a
# global-vs-user key bug is visible: we assert the returned service carries
# THIS exact string on ``.api_key``.
USER_KEY = "sk-user-specific-DEADBEEF-0123456789"

# (provider-string-as-seen-by-caller, expected UserSpecific* class).
# Provider strings are intentionally varied in case to also pin the
# case-insensitivity contract (provider.lower() lookup). Each row stands in
# for "a model of this vendor was requested": e.g. an OpenAI model (gpt-*),
# an Anthropic model (claude-*), a Google model (gemini-*), a Mistral model,
# a Grok model (xAI), a Cohere model (command-*), a DeepInfra-hosted model
# (DeepSeek/Qwen/Llama/Kimi/GLM/...).
PROVIDER_TO_CLASS = [
    ("openai", UserSpecificOpenAIService),
    ("anthropic", UserSpecificAnthropicService),
    ("google", UserSpecificGoogleService),
    ("mistral", UserSpecificMistralService),
    ("grok", UserSpecificGrokService),
    ("cohere", UserSpecificCohereService),
    ("deepinfra", UserSpecificDeepInfraService),
]


@pytest.fixture()
def patched_key_service(monkeypatch):
    """Mock the key-resolution seam so routing is deterministic + offline.

    Replaces ``get_user_api_key`` on the singleton the routing module
    actually consults (``uaas_mod.user_api_key_service``) with a stub that
    returns ``USER_KEY`` for any (db, user_id, provider). No DB, no
    decryption, no network. Returns a recorder so tests can assert the
    provider string was forwarded verbatim to the key lookup.
    """
    calls = []

    def _fake_get_user_api_key(db, user_id, provider):
        calls.append((user_id, provider))
        return USER_KEY

    monkeypatch.setattr(
        uaas_mod.user_api_key_service,
        "get_user_api_key",
        _fake_get_user_api_key,
    )
    return calls


@pytest.fixture()
def svc():
    return UserAwareAIService()


# ---------------------------------------------------------------------------
# MODEL/PROVIDER → CORRECT PROVIDER CLASS
# ---------------------------------------------------------------------------
class TestProviderRoutesToCorrectClass:
    """Each provider string must map to its OWN ``UserSpecific*`` class.

    A row mapped to a sibling class is the headline mis-route bug: the wrong
    vendor SDK/key/base-url runs the generation. Asserting exact ``__class__``
    identity (not ``isinstance``, which would pass for a shared base) kills
    any mutation that swaps one ``service_class_map`` value for another.
    """

    @pytest.mark.parametrize("provider, expected_cls", PROVIDER_TO_CLASS)
    def test_get_ai_service_for_user_routes_to_right_class(
        self, svc, patched_key_service, provider, expected_cls
    ):
        service = svc.get_ai_service_for_user(MagicMock(), "user-1", provider)

        assert service is not None, f"{provider!r} routed to None with a valid key"
        # Exact class identity — not a base-class isinstance — so a
        # value-swap in service_class_map cannot pass.
        assert type(service) is expected_cls, (
            f"provider {provider!r} mis-routed to {type(service).__name__}, "
            f"expected {expected_cls.__name__}"
        )
        assert service.__class__.__name__ == expected_cls.__name__

    @pytest.mark.parametrize("provider, expected_cls", PROVIDER_TO_CLASS)
    def test_get_ai_service_for_model_delegates_identically(
        self, svc, patched_key_service, provider, expected_cls
    ):
        """``get_ai_service_for_model`` is a pass-through alias; its third
        positional arg is the PROVIDER string. Pin that it routes the same
        as the user variant (kills a mutation that drops/rewrites the
        delegation)."""
        service = svc.get_ai_service_for_model(MagicMock(), "user-1", provider)
        assert type(service) is expected_cls, (
            f"get_ai_service_for_model({provider!r}) mis-routed to "
            f"{type(service).__name__}"
        )

    def test_no_two_providers_share_a_class(self, svc, patched_key_service):
        """Defense-in-depth against a map mutation that points two distinct
        providers at the SAME class (which the per-row tests could miss if
        the duplicated class happened to be the expected one for both)."""
        classes = {}
        for provider, _expected in PROVIDER_TO_CLASS:
            service = svc.get_ai_service_for_user(MagicMock(), "u", provider)
            classes[provider] = type(service)
        # Seven providers → seven distinct classes.
        assert len(set(classes.values())) == len(PROVIDER_TO_CLASS), (
            f"provider→class map collapsed two providers onto one class: {classes}"
        )


# ---------------------------------------------------------------------------
# USER-KEY PROPAGATION (no global-key leak)
# ---------------------------------------------------------------------------
class TestUserKeyPropagation:
    """The returned service must carry THIS user's resolved key, and the
    four Phase-6.5 audit attrs must reflect the real route/provider/user."""

    @pytest.mark.parametrize("provider, expected_cls", PROVIDER_TO_CLASS)
    def test_service_carries_the_users_key(
        self, svc, patched_key_service, provider, expected_cls
    ):
        service = svc.get_ai_service_for_user(MagicMock(), "user-42", provider)
        # Every UserSpecific* __init__ stores the passed key on .api_key
        # (regardless of whether SDK client construction succeeded with a
        # fake key). A global-key bug would show a different value here.
        assert service.api_key == USER_KEY, (
            f"{provider!r} service did not carry the user's key; "
            f"got {service.api_key!r}"
        )

    def test_provider_forwarded_verbatim_to_key_lookup(self, svc, patched_key_service):
        """The provider string the caller passed must be the one handed to
        the key resolver — a model's provider mustn't be silently rewritten
        before the key is fetched (that would fetch the wrong vendor's key)."""
        svc.get_ai_service_for_user(MagicMock(), "user-7", "anthropic")
        assert ("user-7", "anthropic") in patched_key_service

    def test_audit_attributes_stamped(self, svc, patched_key_service):
        service = svc.get_ai_service_for_user(MagicMock(), "user-9", "OpenAI")
        # _provider_name is the lower-cased provider, NOT the raw input.
        assert service._provider_name == "openai"
        assert service._invocation_user_id == "user-9"
        assert service._invocation_organization_id is None
        # No org context → route is the plain user-key route.
        assert service._key_resolution_route == "user_key"


# ---------------------------------------------------------------------------
# CASE-INSENSITIVITY + EXACT (non-prefix) MATCH AT A PROVIDER BOUNDARY
# ---------------------------------------------------------------------------
class TestMatchSemantics:
    """The lookup is ``provider.lower()`` against EXACT dict keys."""

    @pytest.mark.parametrize(
        "raw_provider, expected_cls",
        [
            ("OpenAI", UserSpecificOpenAIService),
            ("OPENAI", UserSpecificOpenAIService),
            ("Anthropic", UserSpecificAnthropicService),
            ("ANTHROPIC", UserSpecificAnthropicService),
            ("Google", UserSpecificGoogleService),
            ("Mistral", UserSpecificMistralService),
            ("Grok", UserSpecificGrokService),
            ("Cohere", UserSpecificCohereService),
            ("DeepInfra", UserSpecificDeepInfraService),
        ],
    )
    def test_case_insensitive_match(
        self, svc, patched_key_service, raw_provider, expected_cls
    ):
        """Mixed/upper case must route the same as lowercase (kills a
        mutation that drops the ``.lower()``)."""
        service = svc.get_ai_service_for_user(MagicMock(), "u", raw_provider)
        assert type(service) is expected_cls, (
            f"{raw_provider!r} did not case-fold to {expected_cls.__name__}"
        )

    def test_prefix_is_not_a_match(self, svc, patched_key_service):
        """A string that is a PREFIX of (or contains) a real provider key,
        but is not an exact key, must NOT route — proving the lookup is an
        exact dict-key match, not ``startswith``/substring. ``'open'`` is a
        prefix of ``'openai'``; a substring matcher would mis-route it to
        OpenAI. Boundary chosen to distinguish two providers: ``'co'`` is a
        prefix of ``'cohere'`` too."""
        assert svc.get_ai_service_for_user(MagicMock(), "u", "open") is None
        assert svc.get_ai_service_for_user(MagicMock(), "u", "openai-chat") is None
        assert svc.get_ai_service_for_user(MagicMock(), "u", "co") is None
        assert svc.get_ai_service_for_user(MagicMock(), "u", "anthropic-claude") is None

    def test_surrounding_whitespace_is_not_trimmed(self, svc, patched_key_service):
        """The code does not ``.strip()`` — a provider with stray whitespace
        is NOT an exact key and routes to None. Pinning this documents the
        real (strict) behavior so a future ``.strip()`` is a deliberate,
        test-visible change rather than silent."""
        assert svc.get_ai_service_for_user(MagicMock(), "u", " openai") is None


# ---------------------------------------------------------------------------
# UNKNOWN PROVIDER + MISSING KEY → DOCUMENTED None (never a wrong service)
# ---------------------------------------------------------------------------
class TestNoSilentMisroute:
    def test_unknown_provider_returns_none(self, svc, patched_key_service):
        """An unrecognized provider must return None — never a default/first
        provider. A key IS available here (key service mocked), so this
        isolates the provider-map miss from the no-key path."""
        for unknown in ("", "zhipu", "openai2", "claude", "gpt", "unknown"):
            assert (
                svc.get_ai_service_for_user(MagicMock(), "u", unknown) is None
            ), f"unknown provider {unknown!r} did not return None"

    @pytest.mark.parametrize("provider, _expected_cls", PROVIDER_TO_CLASS)
    def test_missing_user_key_returns_none(self, svc, monkeypatch, provider, _expected_cls):
        """No stored key for the user → return None (the worker then records
        a key-missing failure). The service is NOT constructed keyless."""
        monkeypatch.setattr(
            uaas_mod.user_api_key_service,
            "get_user_api_key",
            lambda db, user_id, provider: None,
        )
        assert svc.get_ai_service_for_user(MagicMock(), "u", provider) is None

    def test_empty_string_key_returns_none(self, svc, monkeypatch):
        """An empty-string key is falsy → None, same as a missing key. Kills
        a mutation that flips the ``if not user_api_key`` guard."""
        monkeypatch.setattr(
            uaas_mod.user_api_key_service,
            "get_user_api_key",
            lambda db, user_id, provider: "",
        )
        assert svc.get_ai_service_for_user(MagicMock(), "u", "openai") is None

    def test_key_resolver_exception_returns_none(self, svc, monkeypatch):
        """If key resolution raises, the broad try/except yields None — the
        worker must not get a half-built service. Pin the swallow so a
        mutation removing the guard surfaces as a behavior change."""
        def _boom(db, user_id, provider):
            raise RuntimeError("decrypt failed")

        monkeypatch.setattr(
            uaas_mod.user_api_key_service, "get_user_api_key", _boom
        )
        assert svc.get_ai_service_for_user(MagicMock(), "u", "openai") is None


# ---------------------------------------------------------------------------
# ORG-CONTEXT KEY PATH (org resolver consulted, route recorded)
# ---------------------------------------------------------------------------
class TestOrgContextPath:
    """With an ``organization_id`` the org key resolver is consulted and the
    recorded ``_key_resolution_route`` reflects the org decision — while the
    provider→class routing is unchanged."""

    def test_org_resolved_route_and_correct_class(self, svc, monkeypatch):
        org_service = MagicMock()
        org_service.resolve_api_key.return_value = USER_KEY
        # The routing code does ``from shared_org_api_key_service import
        # org_api_key_service`` INSIDE the org branch, so patch the source
        # module attribute it imports.
        import shared_org_api_key_service as org_mod
        monkeypatch.setattr(org_mod, "org_api_key_service", org_service)

        service = svc.get_ai_service_for_user(
            MagicMock(), "user-1", "anthropic", organization_id="org-xyz"
        )
        assert type(service) is UserSpecificAnthropicService
        assert service.api_key == USER_KEY
        assert service._key_resolution_route == "org_resolved"
        assert service._invocation_organization_id == "org-xyz"
        org_service.resolve_api_key.assert_called_once()

    def test_org_resolver_returns_no_key_returns_none(self, svc, monkeypatch):
        """Org resolver yields no key → the ``if not user_api_key`` guard
        still returns None (no keyless service), even though org context was
        honored."""
        org_service = MagicMock()
        org_service.resolve_api_key.return_value = None
        import shared_org_api_key_service as org_mod
        monkeypatch.setattr(org_mod, "org_api_key_service", org_service)

        service = svc.get_ai_service_for_user(
            MagicMock(), "user-1", "openai", organization_id="org-xyz"
        )
        assert service is None


# --------------------------------------------------------------------------
# BYOM (custom models): get_ai_service_for_model_row + the 'custom' guard
# --------------------------------------------------------------------------
#
# Custom rows cannot be resolved by provider string alone — they need the
# llm_models ROW (base_url / endpoint_model_name / per-(user, model)
# credential). The contract pinned here:
#
# 1. ``get_ai_service_for_user(..., "custom")`` refuses (returns None)
#    BEFORE any key lookup — nothing may fall into the SDK map.
# 2. ``get_ai_service_for_model_row`` with an OFFICIAL row delegates to the
#    provider-keyed path (identical routing to the tests above).
# 3. With a CUSTOM row it consults the access check + the per-model
#    credential seam, builds an OpenAICompatibleService carrying exactly
#    the row's endpoint data + THIS user's credential, and stamps the
#    audit route ``custom_model_user_credential`` / ``custom_model_no_auth``.
# 4. Missing credential on a requires_api_key row, failed access check, or
#    an inactive (soft-deleted) row → None. Keyless rows run with
#    api_key=None — is_available() must still be True.

from types import SimpleNamespace  # noqa: E402

import custom_model_credential_service as cmcs_mod  # noqa: E402
import custom_model_org_credential_service as cmocs_mod  # noqa: E402
from ai_services.openai_compatible_service import OpenAICompatibleService  # noqa: E402

CUSTOM_CRED = "ck-user-model-credential-BEEF42"
ORG_CRED = "ck-org-shared-credential-CAFE99"


def _custom_row(**overrides):
    row = SimpleNamespace(
        id="custom-3f2b6a9e-0000-4111-8222-333344445555",
        name="My vLLM",
        provider="Custom",
        is_official=False,
        is_active=True,
        is_public=True,
        is_private=False,
        created_by="owner-1",
        requires_api_key=True,
        base_url="https://models.example.org/v1",
        endpoint_model_name="meta-llama/Llama-3.3-70B-Instruct",
        input_cost_per_million=5.0,
        output_cost_per_million=15.0,
        parameter_constraints={"seed": {"supported": True}},
    )
    for k, v in overrides.items():
        setattr(row, k, v)
    return row


def _official_row(provider="openai", model_id="gpt-4o"):
    return SimpleNamespace(
        id=model_id,
        name=model_id,
        provider=provider,
        is_official=True,
        is_active=True,
        parameter_constraints=None,
    )


@pytest.fixture()
def patched_credential(monkeypatch):
    """Stub the per-model credential seam (module attr read at call time)."""
    calls = []

    def _fake_get_credential(db, user_id, model_id):
        calls.append((user_id, model_id))
        return CUSTOM_CRED

    monkeypatch.setattr(cmcs_mod, "get_credential", _fake_get_credential)
    return calls


@pytest.fixture()
def access_granted(monkeypatch):
    monkeypatch.setattr(uaas_mod, "_user_can_use_custom_model", lambda db, u, m: True)


class TestCustomProviderGuard:
    def test_custom_provider_string_returns_none(self):
        svc = UserAwareAIService()
        # No key seam patched: the guard must fire BEFORE key resolution,
        # so this returns None without touching user_api_key_service.
        assert svc.get_ai_service_for_user(MagicMock(), "user-1", "custom") is None
        assert svc.get_ai_service_for_user(MagicMock(), "user-1", "Custom") is None


class TestModelRowDispatch:
    def test_official_row_delegates_to_provider_path(self, svc, patched_key_service):
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-1", _official_row("openai")
        )
        assert isinstance(service, UserSpecificOpenAIService)
        assert service.api_key == USER_KEY

    def test_row_without_flag_treated_official(self, svc, patched_key_service):
        # Legacy row objects without is_official (pre-080 code paths,
        # stale fixtures) must keep the old behavior.
        row = SimpleNamespace(id="gpt-4o", provider="openai")
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-1", row)
        assert isinstance(service, UserSpecificOpenAIService)

    def test_custom_row_builds_openai_compatible_service(
        self, svc, patched_credential, access_granted
    ):
        row = _custom_row()
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert isinstance(service, OpenAICompatibleService)
        assert service.api_key == CUSTOM_CRED
        assert service.base_url == row.base_url
        assert service.endpoint_model_name == row.endpoint_model_name
        assert service.input_cost_per_million == 5.0
        assert service.output_cost_per_million == 15.0
        assert service.supports_seed is True
        assert service._key_resolution_route == "custom_model_user_credential"
        assert service._provider_name == "custom"
        assert service._invocation_user_id == "user-9"
        # Credential looked up for THIS user + THIS model — never the owner.
        assert patched_credential == [("user-9", row.id)]

    @pytest.mark.parametrize(
        "constraints",
        [None, {}, {"seed": {}}, {"seed": {"supported": True}}, {"seed": True}, ["seed"]],
    )
    def test_custom_row_seed_defaults_on(
        self, svc, patched_credential, access_granted, constraints
    ):
        # Kolibri-1 K3: a row that does not declare seed support sends the
        # seed; so does a malformed declaration.
        row = _custom_row(parameter_constraints=constraints)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert service.supports_seed is True

    def test_custom_row_seed_off_only_when_declared_unsupported(
        self, svc, patched_credential, access_granted
    ):
        row = _custom_row(parameter_constraints={"seed": {"supported": False}})
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert service.supports_seed is False

    @pytest.mark.parametrize(
        "value, expected",
        [(None, 300), (1200, 1200), (30, 30), (1500, 1500), (5, 30), (9999, 1500),
         ("600", 300), (True, 300)],
    )
    def test_custom_row_request_timeout(
        self, svc, patched_credential, access_granted, value, expected
    ):
        # Kolibri-1 K2: the row's request_timeout_seconds is the per-attempt
        # HTTP timeout; unset or junk keeps 300, out of range is clamped.
        row = _custom_row(request_timeout_seconds=value)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert service.timeout_s == expected

    def test_the_rows_timeout_reaches_the_request(
        self, svc, patched_credential, access_granted, monkeypatch
    ):
        # Prod 2026-12-02: a row saved with 900 s still saw an attempt end
        # every 300 s. The resolver both judges and sheet generation use
        # (extended judge_resolution -> get_ai_service_for_model_row) hands
        # the row's value to the request itself: each wait for data may take
        # 900 s. The 300 s cut came from the endpoint's side of a
        # non-streamed request, which streaming removes.
        import types

        import url_guard
        from ai_services import openai_compatible_service as ocs_mod

        sent = {}

        class _Response:
            status = 200
            content_length = None
            content_type = "application/json"

            class content:
                @staticmethod
                async def iter_chunked(n):
                    yield b'{"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}'

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class _Session:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, url, **kwargs):
                sent.update(kwargs)
                return _Response()

        monkeypatch.setattr(
            ocs_mod,
            "aiohttp",
            types.SimpleNamespace(
                ClientSession=_Session, ClientTimeout=lambda **limits: limits
            ),
        )
        monkeypatch.setattr(url_guard, "resolve_and_validate", lambda u, **k: (u, []))
        monkeypatch.setattr(url_guard, "pinned_connector", lambda ips: None)
        monkeypatch.delenv("E2E_TEST_MODE", raising=False)

        row = _custom_row(request_timeout_seconds=900)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        result = service.generate("q", "s", max_tokens=32000)

        assert result["success"] is True
        assert sent["timeout"]["sock_read"] == 900
        assert sent["timeout"]["sock_connect"] == 900
        assert sent["timeout"]["total"] == ocs_mod.MAX_STREAM_SECONDS
        assert sent["json"]["stream"] is True

    def test_custom_row_thinking_switch_default_from_default_config(
        self, svc, patched_credential, access_granted
    ):
        row = _custom_row(
            default_config={
                "reasoning_config": {
                    "parameter": "enable_thinking",
                    "type": "select",
                    "values": ["off", "on"],
                    "default": "off",
                }
            }
        )
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert service.reasoning_param == "enable_thinking"
        assert service.reasoning_default == "off"
        assert service._reasoning_fields({}) == (
            {"chat_template_kwargs": {"enable_thinking": False}},
            {"enable_thinking": "off"},
        )

    def test_custom_row_reasoning_param_from_default_config(
        self, svc, patched_credential, access_granted
    ):
        row = _custom_row(
            default_config={"reasoning_config": {"parameter": "reasoning_effort"}}
        )
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert service.reasoning_param == "reasoning_effort"

    def test_custom_row_reasoning_defaults_off_and_tolerates_junk(
        self, svc, patched_credential, access_granted
    ):
        # No default_config attr at all (legacy row object).
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row()
        )
        assert service.reasoning_param is None
        # Owner-supplied junk shapes degrade to "no knob", never raise.
        for junk in (
            {"reasoning_config": "effort"},
            {"reasoning_config": {"parameter": 42}},
            ["not-a-dict"],
        ):
            service = svc.get_ai_service_for_model_row(
                MagicMock(), "user-9", _custom_row(default_config=junk)
            )
            assert service.reasoning_param is None

    def test_keyless_row_runs_without_credential(self, svc, monkeypatch, access_granted):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        row = _custom_row(requires_api_key=False)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", row)
        assert isinstance(service, OpenAICompatibleService)
        assert service.api_key is None
        assert service.is_available() is True
        assert service._key_resolution_route == "custom_model_no_auth"

    def test_missing_credential_returns_none(self, svc, monkeypatch, access_granted):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", _custom_row())
        assert service is None

    def test_access_denied_returns_none(self, svc, patched_credential, monkeypatch):
        monkeypatch.setattr(uaas_mod, "_user_can_use_custom_model", lambda db, u, m: False)
        service = svc.get_ai_service_for_model_row(MagicMock(), "user-9", _custom_row())
        assert service is None

    def test_inactive_row_returns_none(self, svc, patched_credential, access_granted):
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(is_active=False)
        )
        assert service is None


class TestCustomModelAccessCheck:
    """_user_can_use_custom_model — the pure branches (public/creator) plus
    the org/superadmin branches via an injected fake ``models`` module."""

    def test_public_row_allows_anyone(self):
        row = _custom_row(is_public=True, created_by="someone-else")
        assert uaas_mod._user_can_use_custom_model(MagicMock(), "user-9", row) is True

    def test_creator_always_allowed(self):
        row = _custom_row(is_public=False, created_by="user-9")
        assert uaas_mod._user_can_use_custom_model(MagicMock(), "user-9", row) is True

    def _db_for_org_branch(self, *, superadmin=False, model_org_ids=(), member_org_ids=()):
        db = MagicMock()
        user = SimpleNamespace(is_superadmin=superadmin)
        memberships = [
            SimpleNamespace(organization_id=oid, is_active=True) for oid in member_org_ids
        ]

        query_results = {
            "User": user,
            "ModelOrganization": [(oid,) for oid in model_org_ids],
            "OrganizationMembership": memberships,
        }

        def _query(target):
            name = getattr(target, "__name__", None) or getattr(
                getattr(target, "class_", None), "__name__", ""
            )
            # ModelOrganization.organization_id arrives as a column attr —
            # fall back to matching on its string repr.
            if not name:
                name = "ModelOrganization" if "organization_id" in str(target) else ""
            q = MagicMock()
            if name == "User":
                q.filter.return_value.first.return_value = query_results["User"]
            elif name == "OrganizationMembership":
                q.filter.return_value.all.return_value = query_results["OrganizationMembership"]
            else:
                q.filter.return_value.all.return_value = query_results["ModelOrganization"]
            return q

        db.query.side_effect = _query
        return db

    @pytest.fixture()
    def fake_models_module(self, monkeypatch):
        import types

        fake = types.ModuleType("models")

        # Marker classes for name-based dispatch. Column attributes must
        # exist (as inert mocks) because the code under test builds filter
        # expressions like ``User.id == user_id`` — a missing attribute
        # would raise inside the helper's try and fail closed, masking the
        # branch we want to exercise.
        class User:
            id = MagicMock(name="User.id")

        class OrganizationMembership:
            user_id = MagicMock(name="OrganizationMembership.user_id")
            is_active = MagicMock(name="OrganizationMembership.is_active")

        class ModelOrganization:
            model_id = MagicMock(name="ModelOrganization.model_id")
            organization_id = "ModelOrganization.organization_id"

        fake.User = User
        fake.OrganizationMembership = OrganizationMembership
        fake.ModelOrganization = ModelOrganization
        monkeypatch.setitem(sys.modules, "models", fake)
        return fake

    def test_superadmin_allowed(self, fake_models_module):
        row = _custom_row(is_public=False, created_by="someone-else")
        db = self._db_for_org_branch(superadmin=True)
        assert uaas_mod._user_can_use_custom_model(db, "user-9", row) is True

    def test_org_member_allowed(self, fake_models_module):
        row = _custom_row(is_public=False, created_by="someone-else")
        db = self._db_for_org_branch(model_org_ids=("org-a",), member_org_ids=("org-a", "org-b"))
        assert uaas_mod._user_can_use_custom_model(db, "user-9", row) is True

    def test_non_member_denied(self, fake_models_module):
        row = _custom_row(is_public=False, created_by="someone-else")
        db = self._db_for_org_branch(model_org_ids=("org-a",), member_org_ids=("org-z",))
        assert uaas_mod._user_can_use_custom_model(db, "user-9", row) is False

    def test_unshared_private_row_denied(self, fake_models_module):
        row = _custom_row(is_public=False, created_by="someone-else")
        db = self._db_for_org_branch(model_org_ids=())
        assert uaas_mod._user_can_use_custom_model(db, "user-9", row) is False

    def test_exception_fails_closed(self, monkeypatch):
        row = _custom_row(is_public=False, created_by="someone-else")
        db = MagicMock()
        db.query.side_effect = RuntimeError("boom")
        assert uaas_mod._user_can_use_custom_model(db, "user-9", row) is False


# --------------------------------------------------------------------------
# Org-owned (shared) custom-model credential precedence
# --------------------------------------------------------------------------
#
# With an ``organization_id``, the custom-row path may fall back to the org's
# SHARED credential — but only under the exact precedence mirrored from
# shared_org_api_key_service.resolve_api_key:
#
#   require_private_keys True (default) → invoking user's own key ONLY; the
#     org shared key is NEVER consulted (assert get_org_credential uncalled).
#   require_private_keys False (org-pays) → user's own key if present, else
#     the org shared key.
#   The user's own key ALWAYS wins when present (org key uncalled).
#
# The model owner's key is never used implicitly in any branch. The seams are
# imported inside get_ai_service_for_model_row, so we patch the module attrs.


class TestOrgCredentialPrecedence:
    @pytest.fixture()
    def patched_org_seams(self, monkeypatch):
        state = {"require_private": True, "org_key": None, "org_calls": []}

        def _requires_private(db, org_id, group_id=None):
            return state["require_private"]

        def _get_org_credential(db, org_id, model_id):
            state["org_calls"].append((org_id, model_id))
            return state["org_key"]

        monkeypatch.setattr(cmocs_mod, "org_requires_private_keys", _requires_private)
        monkeypatch.setattr(cmocs_mod, "get_org_credential", _get_org_credential)
        return state

    def test_private_mode_never_consults_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        patched_org_seams["require_private"] = True
        patched_org_seams["org_key"] = ORG_CRED  # present, but must be ignored

        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(), organization_id="org-1"
        )
        # No user key + require_private True → None, and the org key was
        # never even looked up.
        assert service is None
        assert patched_org_seams["org_calls"] == []

    def test_org_pays_uses_org_key_when_user_has_none(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED

        row = _custom_row()
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", row, organization_id="org-1"
        )
        assert isinstance(service, OpenAICompatibleService)
        assert service.api_key == ORG_CRED
        assert service._key_resolution_route == "custom_model_org_credential"
        assert service._provider_name == "custom"
        assert service._invocation_organization_id == "org-1"
        # Looked up for THIS org + THIS model.
        assert patched_org_seams["org_calls"] == [("org-1", row.id)]

    def test_user_key_wins_over_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: CUSTOM_CRED)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED

        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(), organization_id="org-1"
        )
        assert service.api_key == CUSTOM_CRED
        assert service._key_resolution_route == "custom_model_user_credential"
        # User key present → org fallback short-circuited, never consulted.
        assert patched_org_seams["org_calls"] == []

    def test_org_pays_no_keys_returns_none(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = None

        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(), organization_id="org-1"
        )
        assert service is None

    def test_no_org_never_consults_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED

        # organization_id omitted → the org fallback branch is never entered.
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row()
        )
        assert service is None
        assert patched_org_seams["org_calls"] == []

    # ---- sharing gate: the org key is only usable while the model is
    # CURRENTLY shared with that org (a live ModelOrganization link exists).
    # After the link is dropped (model made public/private, or re-shared to
    # other orgs), a leftover org credential must NOT keep being used.

    def test_org_pays_unshared_model_does_not_use_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        # org-pays mode, org HAS a shared key, user has NO key — but the model
        # is NOT currently shared with the org.
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        monkeypatch.setattr(uaas_mod, "_model_shared_with_org", lambda db, mid, oid: False)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED  # present, but not shared → unusable

        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(), organization_id="org-1"
        )
        # requires_api_key row with no usable key → None. The org key was never
        # even consulted (the sharing gate short-circuits before the lookup).
        assert service is None
        assert patched_org_seams["org_calls"] == []

    def test_org_pays_shared_model_uses_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        # Contrast: identical setup but the model IS currently shared → the org
        # key is used and the route is stamped custom_model_org_credential.
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        monkeypatch.setattr(uaas_mod, "_model_shared_with_org", lambda db, mid, oid: True)
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED

        row = _custom_row()
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", row, organization_id="org-1"
        )
        assert isinstance(service, OpenAICompatibleService)
        assert service.api_key == ORG_CRED
        assert service._key_resolution_route == "custom_model_org_credential"
        assert patched_org_seams["org_calls"] == [("org-1", row.id)]

    # ---- membership gate (issue #274 item 3): the org shared key is only
    # usable while the invoking user is an ACTIVE member of the context org
    # or a superadmin (org_key_access).
    # The organization_id persisted on a generation row is not proof of
    # membership at execution time — a user who left the org must not keep
    # billing it.

    def test_org_pays_non_member_does_not_use_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        monkeypatch.setattr(uaas_mod, "_model_shared_with_org", lambda db, mid, oid: True)
        monkeypatch.setattr(
            uaas_mod, "user_may_spend_org_keys", lambda db, uid, oid: False
        )
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED  # present, but user left the org

        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", _custom_row(), organization_id="org-1"
        )
        # No usable key → None, and the org key was never consulted (the
        # membership gate short-circuits before the lookup).
        assert service is None
        assert patched_org_seams["org_calls"] == []

    def test_org_pays_active_member_uses_org_key(
        self, svc, monkeypatch, access_granted, patched_org_seams
    ):
        monkeypatch.setattr(cmcs_mod, "get_credential", lambda db, u, m: None)
        monkeypatch.setattr(uaas_mod, "_model_shared_with_org", lambda db, mid, oid: True)
        monkeypatch.setattr(
            uaas_mod, "user_may_spend_org_keys", lambda db, uid, oid: True
        )
        patched_org_seams["require_private"] = False
        patched_org_seams["org_key"] = ORG_CRED

        row = _custom_row()
        service = svc.get_ai_service_for_model_row(
            MagicMock(), "user-9", row, organization_id="org-1"
        )
        assert isinstance(service, OpenAICompatibleService)
        assert service.api_key == ORG_CRED
        assert service._key_resolution_route == "custom_model_org_credential"

    def test_membership_check_fails_closed(self):
        db = MagicMock()
        db.query.side_effect = RuntimeError("boom")
        assert uaas_mod.user_may_spend_org_keys(db, "user-9", "org-1") is False
