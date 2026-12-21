"""``judge_resolution.resolve_judge_ai_service`` (core 2.133): a custom model
row resolves through its own credential, every other model through its
provider, with the same organization scope passed on."""

from types import SimpleNamespace

import pytest
from ai_services import provider_capabilities, user_aware_ai_service

from judge_resolution import resolve_judge_ai_service


class _DB:
    def __init__(self, row=None, error=None):
        self.row, self.error = row, error

    def query(self, _model):
        if self.error:
            raise self.error
        return self

    def filter(self, *_args):
        return self

    def first(self):
        return self.row


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def by_row(db, user_id, row, **kw):
        seen.append(("row", user_id, row.id, kw))
        return "row-service"

    def by_provider(db, user_id, provider, **kw):
        seen.append(("provider", user_id, provider, kw))
        return "provider-service"

    monkeypatch.setattr(user_aware_ai_service, "get_ai_service_for_model_row", by_row)
    monkeypatch.setattr(user_aware_ai_service, "get_ai_service_for_user", by_provider)
    monkeypatch.setattr(provider_capabilities, "get_provider_from_model", lambda m: f"provider-of-{m}")
    return seen


SCOPE = {"organization_id": "o1", "org_billing_authorized": True, "project_id": "p1", "group_id": "g1"}


def test_a_custom_row_uses_its_own_credential(calls):
    row = SimpleNamespace(id="custom-1", is_official=False)
    assert resolve_judge_ai_service(_DB(row), "u1", "custom-1", **SCOPE) == "row-service"
    assert calls == [("row", "u1", "custom-1", SCOPE)]


def test_an_official_model_uses_its_provider(calls):
    row = SimpleNamespace(id="gpt-5.4-mini", is_official=True)
    assert resolve_judge_ai_service(_DB(row), "u1", "gpt-5.4-mini", **SCOPE) == "provider-service"
    assert calls == [("provider", "u1", "provider-of-gpt-5.4-mini", SCOPE)]


def test_a_model_without_a_row_uses_its_provider(calls):
    assert resolve_judge_ai_service(_DB(None), "u1", "claude-x") == "provider-service"
    assert calls[0][2] == "provider-of-claude-x"
    assert calls[0][3] == {
        "organization_id": None,
        "org_billing_authorized": False,
        "project_id": None,
        "group_id": None,
    }


def test_a_failing_row_lookup_falls_back_to_the_provider(calls):
    assert resolve_judge_ai_service(_DB(error=RuntimeError("db down")), "u1", "gpt-5.4-mini") == (
        "provider-service"
    )
