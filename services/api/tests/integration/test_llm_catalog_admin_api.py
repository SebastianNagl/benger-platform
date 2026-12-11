"""Catalog models added at runtime through ``/api/admin/llm-models/models``.

A superadmin adds, changes and deactivates catalog models without a release
(routers/llm_models_admin.py). Covered here, through the real app on the
async test session:

* who may call it: a superadmin's session, a superadmin's key with
  ``admin:platform``; everyone else gets 403 (no key scope, or not a
  superadmin), anonymous callers 401;
* the same validation as an llm_models.yaml entry, conflicts with existing
  ids and with the YAML, and that YAML models are changed only in the YAML;
* deactivate and reactivate, the change log (session and key), the list,
  the detail of an id with a slash and the YAML export (which loads back
  through the catalog loader);
* precedence with the seed: a reseed keeps the API-added row, and a YAML
  entry with the same id takes it over;
* an API-added DeepInfra model behaves like any catalog model: the cost
  estimate prices it, the organization's stored DeepInfra key pays for it,
  and a generation (provider HTTP mocked) sends its id, records its price
  and resolves its provider from the catalog.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

import pytest
import yaml
from sqlalchemy import select

from ai_services import provider_capabilities as pc
from models import LLMModel, OrganizationApiKey
from project_models import Project, ProjectOrganization, Task
from seeds.llm_models_loader import entry_errors, entry_from_row, load_catalog
from services import api_key_service as svc
from tests.fixtures.access_keys import seed_world
from tests.fixtures.v1 import bearer, v1_auth

pytestmark = pytest.mark.asyncio

BASE = "/api/admin/llm-models"
# A made-up id: llm_models.yaml must never list it, or the API refuses it
# (model_in_yaml_catalog) and every test here fails with 409.
MODEL_ID = "example-org/Runtime-Model-35B"
ORG_DEEPINFRA_KEY = "di-org-" + "k" * 24


def _entry(**overrides):
    entry = {
        "id": MODEL_ID,
        "name": "Runtime Model 35B",
        "description": "Open-weight MoE, 35B / 3B active, 1M context",
        "provider": "DeepInfra",
        "model_type": "chat",
        "capabilities": ["text-generation", "reasoning"],
        "is_active": True,
        "input_cost_per_million": 0.2,
        "output_cost_per_million": 1.2,
        "default_config": {
            "reasoning_config": {
                "parameter": "enable_thinking",
                "type": "select",
                "values": ["off", "on"],
                "default": "on",
                "label": "Thinking",
            }
        },
        "constraints": {"seed": {"supported": True}, "max_tokens": {"default": 8000}},
        "recommended_parameters": {
            "default": {"max_tokens": 8000},
            "provenance": {"source": "https://deepinfra.com/example-org/Runtime-Model-35B", "retrieved": "2026-12-04"},
        },
    }
    entry.update(overrides)
    return entry


async def _key(db, user, scopes):
    return (await svc.create_personal_key(db, user.id, {"name": "k", "scopes": scopes}))[1]


@pytest.fixture
async def world(async_test_db):
    w = await seed_world(async_test_db, group=False)
    w["key"] = await _key(async_test_db, w["superadmin"], ["admin:platform"])
    await async_test_db.commit()
    return w


@pytest.fixture(autouse=True)
def _fresh_caches():
    pc.reload_capability_caches()
    yield
    pc.reload_capability_caches()


async def _create(client, key, **overrides):
    return await client.post(f"{BASE}/models", json=_entry(**overrides), headers=bearer(key))


async def _row(db, model_id=MODEL_ID):
    return (
        await db.execute(
            select(LLMModel)
            .where(LLMModel.id == model_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def _change_logs(caplog, model_id=MODEL_ID):
    return [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith(f"Catalog model {model_id}: ")
    ]


# --------------------------------------------------------------------------- #
# Who may call it
# --------------------------------------------------------------------------- #


async def test_superadmin_key_with_admin_platform_creates_an_official_catalog_row(
    async_test_client, async_test_db, world, caplog
):
    caplog.set_level(logging.INFO)
    r = await _create(async_test_client, world["key"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id"] == MODEL_ID
    assert body["provider"] == "DeepInfra"
    assert body["source"] == "api"
    assert body["constraints"] == {"seed": {"supported": True}, "max_tokens": {"default": 8000}}

    row = await _row(async_test_db)
    assert row.is_official is True and row.added_via_api is True and row.is_active is True
    assert row.parameter_constraints["seed"] == {"supported": True}
    assert row.is_private is False and row.is_public is False and row.base_url is None

    (message,) = _change_logs(caplog)
    assert message.startswith(
        f"Catalog model {MODEL_ID}: create via the API by user {world['superadmin'].id} (api_key "
    )
    prefix = message.split("(api_key ", 1)[1].split(")", 1)[0]
    assert prefix and world["key"].startswith(prefix) and prefix != world["key"]
    assert "provider" in message.split("fields=", 1)[1].split(",")


async def test_keys_without_admin_platform_and_non_superadmins_get_403(
    async_test_client, async_test_db, world
):
    db = async_test_db
    for user, scopes in (
        (world["superadmin"], ["models:manage"]),
        (world["superadmin"], ["runs:write", "models:read"]),
        (world["admin"], ["org:manage"]),
    ):
        plain = await _key(db, user, scopes)
        await db.commit()
        for method, url, body in (
            ("POST", f"{BASE}/models", _entry()),
            ("GET", f"{BASE}/models", None),
            ("GET", f"{BASE}/export", None),
        ):
            r = await async_test_client.request(method, url, json=body, headers=bearer(plain))
            assert r.status_code == 403, (user.name, scopes, method, url, r.text)
    assert await _row(db) is None


async def test_sessions_need_a_superadmin_and_anonymous_callers_get_401(
    async_test_client, async_test_db, world, caplog
):
    caplog.set_level(logging.INFO)
    with v1_auth(async_test_db, session_user=world["member"]):
        r = await async_test_client.post(f"{BASE}/models", json=_entry())
        assert r.status_code == 403, r.text
    with v1_auth(async_test_db):
        r = await async_test_client.post(f"{BASE}/models", json=_entry())
        assert r.status_code == 401, r.text
    assert await _row(async_test_db) is None

    with v1_auth(async_test_db, session_user=world["superadmin"]):
        r = await async_test_client.post(f"{BASE}/models", json=_entry())
        assert r.status_code == 201, r.text
    (message,) = _change_logs(caplog)
    assert f"by user {world['superadmin'].id} (session) " in message


# --------------------------------------------------------------------------- #
# Validation and conflicts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "overrides,fragment",
    [
        ({"provider": "openrouter"}, "unknown provider"),
        ({"provider": "custom"}, "unknown provider"),
        ({"provider": "deepinfra"}, "unknown provider"),
        ({"provider": "xai"}, "unknown provider"),
        ({"id": "custom-sneaky"}, "custom-"),
        ({"id": "has space"}, "whitespace"),
        ({"name": "  "}, "'name'"),
    ],
)
async def test_invalid_entries_are_refused_like_in_the_yaml(
    async_test_client, async_test_db, world, overrides, fragment
):
    r = await _create(async_test_client, world["key"], **overrides)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "invalid_catalog_entry"
    assert any(fragment in e for e in detail["errors"]), detail
    # The YAML loader refuses the same entry.
    assert entry_errors(_entry(**overrides))


@pytest.mark.parametrize(
    "body",
    [
        {**_entry(), "base_url": "https://example.com"},
        {**_entry(), "input_cost_per_million": -1},
        {k: v for k, v in _entry().items() if k != "capabilities"},
    ],
)
async def test_malformed_bodies_get_422(async_test_client, world, body):
    r = await async_test_client.post(f"{BASE}/models", json=body, headers=bearer(world["key"]))
    assert r.status_code == 422, r.text


async def test_ids_in_use_or_in_the_yaml_are_refused(async_test_client, async_test_db, world):
    yaml_model = load_catalog().models[0]["id"]

    # In the YAML, not seeded into this DB yet.
    if await _row(async_test_db, yaml_model) is None:
        r = await _create(async_test_client, world["key"], id=yaml_model)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "model_in_yaml_catalog"

    async_test_db.add(
        LLMModel(
            id="zz-yaml-row",
            name="YAML row",
            provider="OpenAI",
            model_type="chat",
            capabilities=["text-generation"],
            is_active=True,
            is_official=True,
        )
    )
    await async_test_db.commit()
    r = await _create(async_test_client, world["key"], id="zz-yaml-row")
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "code": "model_exists",
        "message": "A model with this id exists already.",
        "source": "yaml",
    }

    assert (await _create(async_test_client, world["key"])).status_code == 201
    r = await _create(async_test_client, world["key"])
    assert r.status_code == 409 and r.json()["detail"]["source"] == "api"


async def test_yaml_models_are_changed_only_in_the_yaml(async_test_client, async_test_db, world):
    async_test_db.add(
        LLMModel(
            id="zz-yaml-row",
            name="YAML row",
            provider="OpenAI",
            model_type="chat",
            capabilities=["text-generation"],
            is_active=True,
            is_official=True,
        )
    )
    await async_test_db.commit()
    r = await async_test_client.patch(
        f"{BASE}/models/zz-yaml-row", json={"is_active": False}, headers=bearer(world["key"])
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "catalog_model_managed_by_yaml"
    assert (await _row(async_test_db, "zz-yaml-row")).is_active is True

    r = await async_test_client.patch(
        f"{BASE}/models/not-there", json={"is_active": False}, headers=bearer(world["key"])
    )
    assert r.status_code == 404


# --------------------------------------------------------------------------- #
# Update, deactivate, list, export
# --------------------------------------------------------------------------- #


async def test_update_deactivate_and_reactivate_are_logged(
    async_test_client, async_test_db, world, caplog
):
    caplog.set_level(logging.INFO)
    key = world["key"]
    assert (await _create(async_test_client, key)).status_code == 201
    url = f"{BASE}/models/{MODEL_ID}"

    r = await async_test_client.patch(
        url, json={"output_cost_per_million": 1.5, "description": None}, headers=bearer(key)
    )
    assert r.status_code == 200, r.text
    assert r.json()["output_cost_per_million"] == 1.5
    assert r.json()["description"] is None

    # A required field cannot be cleared; nothing changes.
    r = await async_test_client.patch(url, json={"name": None}, headers=bearer(key))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_catalog_entry"

    r = await async_test_client.patch(url, json={"is_active": False}, headers=bearer(key))
    assert r.status_code == 200 and r.json()["is_active"] is False
    row = await _row(async_test_db)
    assert row.is_active is False and row.output_cost_per_million == 1.5

    # The same value again is no change and logs nothing.
    r = await async_test_client.patch(url, json={"is_active": False}, headers=bearer(key))
    assert r.status_code == 200

    r = await async_test_client.patch(url, json={"is_active": True}, headers=bearer(key))
    assert r.json()["is_active"] is True

    messages = _change_logs(caplog)
    actions = [m.split(": ", 1)[1].split(" ", 1)[0] for m in messages]
    assert actions == ["create", "update", "deactivate", "reactivate"]
    fields = [set(m.split("fields=", 1)[1].split(",")) for m in messages[1:]]
    assert fields == [
        {"description", "output_cost_per_million"},
        {"is_active"},
        {"is_active"},
    ]


async def test_list_detail_and_export(async_test_client, async_test_db, world):
    key = world["key"]
    assert (await _create(async_test_client, key)).status_code == 201
    async_test_db.add(
        LLMModel(
            id="zz-yaml-row",
            name="YAML row",
            provider="OpenAI",
            model_type="chat",
            capabilities=["text-generation"],
            is_active=True,
            is_official=True,
        )
    )
    await async_test_db.commit()

    r = await async_test_client.get(f"{BASE}/models", params={"source": "api"}, headers=bearer(key))
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["items"]] == [MODEL_ID]

    r = await async_test_client.get(
        f"{BASE}/models", params={"provider": "OpenAI", "source": "yaml"}, headers=bearer(key)
    )
    ids = [m["id"] for m in r.json()["items"]]
    assert "zz-yaml-row" in ids and MODEL_ID not in ids
    r = await async_test_client.get(f"{BASE}/models", params={"provider": "openai"}, headers=bearer(key))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_catalog_entry"

    r = await async_test_client.get(f"{BASE}/models/{MODEL_ID}", headers=bearer(key))
    assert r.status_code == 200 and r.json()["source"] == "api"

    r = await async_test_client.get(f"{BASE}/export", headers=bearer(key))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/yaml")
    exported = yaml.safe_load(r.text)["models"]
    expected = _entry()
    assert exported == [expected]
    # Inline lists of scalars, as in llm_models.yaml.
    assert "capabilities: [text-generation, reasoning]" in r.text


# --------------------------------------------------------------------------- #
# Precedence with the YAML seed
# --------------------------------------------------------------------------- #


async def test_reseed_keeps_api_added_rows_and_a_yaml_entry_takes_them_over(
    async_test_client, async_test_db, world, monkeypatch
):
    from database import initialize_llm_models
    import seeds.llm_models_loader as loader

    assert (await _create(async_test_client, world["key"])).status_code == 201

    await async_test_db.run_sync(initialize_llm_models)
    row = await _row(async_test_db)
    assert row.is_active is True and row.added_via_api is True
    assert row.output_cost_per_million == 1.2

    # A catalog PR adds the exported entry, with a corrected price.
    real = loader.load_catalog()
    promoted = dict(_entry(), output_cost_per_million=1.1)
    monkeypatch.setattr(
        loader,
        "load_catalog",
        lambda: loader.CatalogLoadResult(
            models=[*real.models, promoted], content_hash="promoted", sources=real.sources
        ),
    )
    await async_test_db.run_sync(initialize_llm_models)
    row = await _row(async_test_db)
    assert row.added_via_api is False and row.is_official is True
    assert row.output_cost_per_million == 1.1
    assert row.display_order == len(real.models)

    r = await async_test_client.patch(
        f"{BASE}/models/{MODEL_ID}", json={"is_active": False}, headers=bearer(world["key"])
    )
    assert r.status_code == 409


# --------------------------------------------------------------------------- #
# It runs like any catalog model
# --------------------------------------------------------------------------- #


async def _org_project(db, world):
    """An organization that pays with its stored DeepInfra key, its member
    and a project attached to it with two tasks and one prompt structure."""
    from encryption_service import encryption_service

    org = world["org"]
    org.settings = {"require_private_keys": False}
    member = world["member"]
    db.add(
        OrganizationApiKey(
            id=str(uuid.uuid4()),
            organization_id=org.id,
            provider="deepinfra",
            encrypted_key=encryption_service.encrypt_api_key(ORG_DEEPINFRA_KEY),
            created_by=world["admin"].id,
        )
    )
    project = Project(
        id=str(uuid.uuid4()),
        title="Benchmark",
        label_config="<View></View>",
        created_by=member.id,
        generation_config={
            "prompt_structures": {
                "s0": {"name": "s0", "system_prompt": "S", "instruction_prompt": "$q"}
            }
        },
    )
    db.add(project)
    await db.flush()
    db.add(
        ProjectOrganization(
            id=str(uuid.uuid4()),
            project_id=project.id,
            organization_id=org.id,
            assigned_by=member.id,
        )
    )
    for i in range(2):
        db.add(
            Task(
                id=str(uuid.uuid4()),
                project_id=project.id,
                inner_id=i + 1,
                data={"q": f"Frage {i + 1}"},
                created_by=member.id,
                updated_by=member.id,
            )
        )
    await db.commit()
    return project


class _FakeResponse:
    status = 200

    def __init__(self, body):
        self._body = body

    async def text(self):
        return json.dumps(self._body)

    async def json(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    calls: list = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, headers=None, json=None, timeout=None):
        type(self).calls.append({"url": url, "headers": headers, "json": json})
        return _FakeResponse(
            {
                "model": json["model"],
                "choices": [{"message": {"content": "Ja."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000},
            }
        )


async def test_api_added_deepinfra_model_is_priced_and_runs_on_the_org_key(
    async_test_client, async_test_db, world, monkeypatch
):
    from ai_services import deepinfra_service as di_mod
    from ai_services.user_aware_ai_service import user_aware_ai_service
    from org_resolution import resolve_dispatch_org_for_project

    db = async_test_db
    assert (await _create(async_test_client, world["key"])).status_code == 201
    project = await _org_project(db, world)

    # Other processes read API-added rows on their own connection, which
    # cannot see this test's transaction: hand them the committed row.
    entry = entry_from_row(await _row(db))
    monkeypatch.setattr(pc, "_load_runtime_entries_from_db", lambda: {MODEL_ID: entry})
    pc.reload_capability_caches()

    # The cost estimate prices it from the catalog row.
    with v1_auth(db, session_user=world["member"]):
        r = await async_test_client.post(
            "/api/llm-models/cost-estimate",
            json={
                "project_id": project.id,
                "mode": "generation",
                "model_ids": [MODEL_ID],
                "structure_keys": ["s0"],
                "generation_mode": "all",
            },
        )
    assert r.status_code == 200, r.text
    (per_model,) = r.json()["per_model"]
    assert per_model["model_id"] == MODEL_ID
    assert per_model["per_call_usd"] > 0
    assert r.json()["total_usd"] > 0

    # The worker builds its client with the organization's DeepInfra key.
    def build(s):
        model = s.get(LLMModel, MODEL_ID)
        proj = s.get(Project, project.id)
        org_id = resolve_dispatch_org_for_project(s, world["member"].id, proj)
        return org_id, user_aware_ai_service.get_ai_service_for_model_row(
            s, world["member"].id, model, organization_id=org_id, project_id=proj.id
        )

    org_id, service = await db.run_sync(build)
    assert org_id == world["org"].id
    assert service is not None
    assert isinstance(service, di_mod.DeepInfraService)
    assert service.api_key == ORG_DEEPINFRA_KEY
    assert service._key_resolution_route == "org_resolved"

    # A generation call (provider HTTP mocked) sends the id, the declared
    # reasoning knob and the seed, and records the catalog price.
    _FakeSession.calls = []
    monkeypatch.setattr(di_mod.aiohttp, "ClientSession", _FakeSession)
    out = await service._generate_async(
        prompt="Frage 1", system_prompt="S", model_name=MODEL_ID, max_tokens=100, seed=7
    )
    (call,) = _FakeSession.calls
    assert call["headers"]["Authorization"] == f"Bearer {ORG_DEEPINFRA_KEY}"
    assert call["json"]["model"] == MODEL_ID
    assert call["json"]["seed"] == 7
    assert call["json"]["chat_template_kwargs"] == {"enable_thinking": True}
    assert out["metadata"]["cost_usd"] == pytest.approx(0.2 + 0.6)

    # Judges and worker lookups resolve its provider from the catalog.
    assert pc.get_provider_from_model(MODEL_ID) == "deepinfra"
    assert pc.model_supports_seed("deepinfra", MODEL_ID) is True


async def test_runtime_entries_come_from_the_database(test_db, monkeypatch):
    """The overlay's loader reads exactly the API-added official rows."""
    import database

    test_db.add_all(
        [
            LLMModel(
                id="zz-api-row",
                name="API row",
                provider="DeepInfra",
                model_type="chat",
                capabilities=["text-generation"],
                is_active=False,
                is_official=True,
                added_via_api=True,
                input_cost_per_million=1.0,
                output_cost_per_million=2.0,
            ),
            LLMModel(
                id="zz-yaml-row",
                name="YAML row",
                provider="OpenAI",
                model_type="chat",
                capabilities=["text-generation"],
                is_active=True,
                is_official=True,
                created_at=datetime.now(timezone.utc),
            ),
        ]
    )
    test_db.commit()

    class _Session:
        def query(self, *a):
            return test_db.query(*a)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", lambda: _Session())
    entries = pc._load_runtime_entries_from_db()
    assert set(entries) == {"zz-api-row"}
    assert entries["zz-api-row"]["is_active"] is False

    pc.reload_capability_caches()
    cost = pc.get_model_cost("deepinfra", "zz-api-row")
    assert (cost.input, cost.output) == (1.0, 2.0)
    assert pc.calculate_cost("deepinfra", "zz-api-row", 1_000_000, 0) == 1.0
    assert pc.get_model_cost("openai", "zz-api-row") is None
    assert pc.get_provider_from_model("zz-api-row") == "deepinfra"
