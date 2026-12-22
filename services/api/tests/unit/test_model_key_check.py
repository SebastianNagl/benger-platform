"""``model_key_check`` (core 2.134): which key a model run would spend in a
scope, and whether the provider accepts it, without spending tokens."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import judge_resolution
import model_key_check as mkc

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
STAMP = NOW.isoformat()


class _Redis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        assert ttl == mkc.CHECK_TTL_SECONDS
        self.store[key] = value


@pytest.fixture
def redis(monkeypatch):
    client = _Redis()
    monkeypatch.setattr(mkc, "_client", lambda: client)
    return client


def _validator(answers, seen=None):
    async def validate(api_key, provider):
        if seen is not None:
            seen.append((provider, api_key))
        answer = answers[api_key]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return validate


def _check(provider, key, validate):
    return asyncio.run(mkc.check_key(provider, key, validate=validate, now=NOW))


class TestCheckKey:
    def test_no_key(self, redis):
        assert _check("openai", None, _validator({})) == {
            "key": mkc.KEY_MISSING,
            "error_type": None,
            "checked_at": None,
            "cached": False,
        }

    def test_an_empty_key_does_not_work(self, redis):
        entry = _check("openai", "  ", _validator({}))
        assert entry["key"] == mkc.KEY_NOT_WORKING
        assert entry["error_type"] == "empty"
        assert entry["checked_at"] == STAMP

    def test_working_and_refused_answers_are_cached_without_the_key(self, redis):
        assert _check("openai", "sk-good", _validator({"sk-good": (True, None)}))["key"] == mkc.KEY_WORKING
        refused = _check("openai", "sk-bad", _validator({"sk-bad": (False, "invalid_key")}))
        assert refused["key"] == mkc.KEY_NOT_WORKING
        assert refused["error_type"] == "invalid_key"
        assert len(redis.store) == 2
        dumped = json.dumps(redis.store)
        assert "sk-good" not in dumped and "sk-bad" not in dumped

    def test_a_cached_answer_is_served_without_asking(self, redis):
        seen = []
        _check("openai", "sk-good", _validator({"sk-good": (True, None)}, seen))
        again = _check("openai", "sk-good", _validator({"sk-good": (False, "auth")}, seen))
        assert again == {"key": mkc.KEY_WORKING, "error_type": None, "checked_at": STAMP, "cached": True}
        assert seen == [("openai", "sk-good")]

    def test_an_unreachable_provider_is_unchecked_and_never_cached(self, redis):
        timeout = _check("openai", "sk-x", _validator({"sk-x": (False, "timeout")}))
        assert timeout["key"] == mkc.KEY_UNCHECKED
        crashed = _check("openai", "sk-y", _validator({"sk-y": RuntimeError("boom")}))
        assert crashed["key"] == mkc.KEY_UNCHECKED and crashed["error_type"] == "unknown"
        assert redis.store == {}

    def test_without_redis_every_call_asks(self, monkeypatch):
        monkeypatch.setattr(mkc, "_client", lambda: None)
        seen = []
        for _ in range(2):
            _check("openai", "sk-good", _validator({"sk-good": (True, None)}, seen))
        assert len(seen) == 2

    def test_the_cache_key_is_a_hash_of_provider_and_key(self):
        a = mkc._cache_key("openai", "sk-secret")
        assert a != mkc._cache_key("openai", "sk-other")
        assert a != mkc._cache_key("mistral", "sk-secret")
        assert a.startswith("benger:model_keycheck:openai:")
        assert "sk-secret" not in a and len(a.rsplit(":", 1)[-1]) == 64


class TestCheckModelKeys:
    def test_one_entry_per_model_custom_models_are_never_asked(self, redis):
        resolved = {
            "gpt": {"provider": "openai", "key": "sk-good", "custom": False},
            "custom-1": {"provider": "custom", "key": "", "custom": True},
            "custom-2": {"provider": "custom", "key": None, "custom": True},
        }
        seen = []
        out = asyncio.run(
            mkc.check_model_keys(resolved, validate=_validator({"sk-good": (True, None)}, seen), now=NOW)
        )
        assert out["gpt"]["key"] == mkc.KEY_WORKING and out["gpt"]["model_id"] == "gpt"
        assert out["custom-1"]["key"] == mkc.KEY_UNCHECKED
        assert out["custom-2"]["key"] == mkc.KEY_MISSING
        assert seen == [("openai", "sk-good")]


class _DB:
    def __init__(self, rows):
        self.rows = rows
        self._id = None

    def query(self, _model):
        return self

    def filter(self, clause):
        self._id = clause.right.value
        return self

    def first(self):
        return self.rows.get(self._id)


class TestResolveModelKeys:
    def test_catalog_and_custom_models_with_the_billing_policy(self, monkeypatch):
        from ai_services import provider_capabilities

        calls = []

        def resolve(db, user_id, model_id, **kw):
            calls.append((model_id, kw))
            return {"gpt": SimpleNamespace(api_key="sk-org"), "custom-1": object()}.get(model_id)

        monkeypatch.setattr(judge_resolution, "resolve_judge_ai_service", resolve)
        monkeypatch.setattr(provider_capabilities, "get_provider_from_model", lambda m: "openai")
        policy_calls = []

        def policy(db, user_id, project_id, organization_id, model_id):
            policy_calls.append((user_id, project_id, organization_id, model_id))
            return model_id == "gpt"

        db = _DB({"custom-1": SimpleNamespace(is_official=False), "custom-2": SimpleNamespace(is_official=False)})
        out = mkc.resolve_model_keys(
            "u1", "o1", "p1", ["gpt", "missing", "custom-1", "custom-2"], db=db, group_id="g1",
            org_billing_authorized=policy,
        )
        assert out == {
            "gpt": {"provider": "openai", "key": "sk-org", "custom": False},
            "missing": {"provider": "openai", "key": None, "custom": False},
            "custom-1": {"provider": "custom", "key": "", "custom": True},
            "custom-2": {"provider": "custom", "key": None, "custom": True},
        }
        assert calls[0] == (
            "gpt",
            {"organization_id": "o1", "org_billing_authorized": True, "project_id": "p1", "group_id": "g1"},
        )
        assert calls[1][1]["org_billing_authorized"] is False
        assert policy_calls[0] == ("u1", "p1", "o1", "gpt")

    def test_without_a_policy_the_organization_flag_is_off(self, monkeypatch):
        seen = []
        monkeypatch.setattr(
            judge_resolution,
            "resolve_judge_ai_service",
            lambda db, user_id, model_id, **kw: seen.append(kw) or None,
        )
        assert mkc.scope_service(object(), "u1", "gpt", "o1", "p1") is None
        assert seen[0]["org_billing_authorized"] is False

    def test_a_failing_resolution_or_policy_counts_as_no_key(self, monkeypatch):
        def boom(*_a, **_kw):
            raise RuntimeError("boom")

        monkeypatch.setattr(judge_resolution, "resolve_judge_ai_service", boom)
        assert mkc.scope_service(object(), "u1", "gpt", None, None) is None
        monkeypatch.setattr(judge_resolution, "resolve_judge_ai_service", lambda *a, **k: object())
        assert mkc.scope_service(object(), "u1", "gpt", None, None, org_billing_authorized=boom) is None

    def test_service_api_key_reads_only_text(self):
        assert mkc.service_api_key(SimpleNamespace(api_key="k")) == "k"
        assert mkc.service_api_key(SimpleNamespace(api_key=3)) is None
        assert mkc.service_api_key(None) is None


def test_the_cache_works_without_redis_cache(monkeypatch):
    """The workers have no ``redis_cache``; the key-check cache then uses
    the REDIS_URI client instead of silently doing nothing."""
    from unittest.mock import patch

    import redis_client

    client = _Redis()
    monkeypatch.setitem(__import__("sys").modules, "redis_cache", None)  # ImportError
    monkeypatch.setattr(redis_client, "_url_client", None)
    monkeypatch.setenv("REDIS_URI", "redis://redis:6379/0")
    with patch("redis.from_url", return_value=client) as from_url:
        assert mkc._client() is client
        mkc._cache_set("k", {"ok": True})
        assert mkc._cache_get("k") == {"ok": True}
    assert from_url.call_args.args == ("redis://redis:6379/0",)
