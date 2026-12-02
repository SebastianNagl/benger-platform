"""A superadmin may use a project organization's keys like a member of it.

Superadmins are few and hand-picked operators of the platform. On a project
attached to an organization they are not a member of, they may spend that
organization's keys exactly as an active member could: the shared
credential of a custom (BYOM) model shared with the org, and its provider
keys. The key itself is only used, never returned. Anyone else who is not an
active member still cannot use the org's keys.

The lanes covered:

- the worker factory ``get_ai_service_for_model_row`` that generation, the
  grading-sheet (rubric) generation and the LLM judge all build their client
  with, given the org ``org_resolution`` picks for the dispatch;
- the API resolution ``custom_model_key_resolution`` behind the connection
  test and the key-status annotations;
- ``GET /api/users/api-keys/available-models`` for the project, which feeds
  the evaluation wizard and editors (custom models whose key is missing are
  shown disabled with "Kein API-Schluessel hinterlegt").
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from custom_model_key_resolution import resolve_custom_model_credential_async
from custom_model_org_credential_service import set_org_credential_async
from models import (
    LLMModel,
    ModelOrganization,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    User,
)
from project_models import Project, ProjectOrganization

pytestmark = [pytest.mark.integration]

ORG_KEY = "sk-giessen-org-" + "k" * 24


@pytest.fixture(scope="module", autouse=True)
def _ensure_byom_schema():
    from tests.fixtures.database import _get_engine
    from tests.utils.byom_schema import ensure_byom_llm_schema

    engine, _ = _get_engine()
    ensure_byom_llm_schema(engine)
    yield


@contextmanager
def _as_user(db_user):
    from auth_module.dependencies import get_current_user, require_user
    from auth_module.models import User as AuthUser
    from main import app

    auth_user = AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=db_user.is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=db_user.created_at or datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    app.dependency_overrides[get_current_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)
        app.dependency_overrides.pop(get_current_user, None)


def _user(*, superadmin=False) -> User:
    suffix = uuid.uuid4().hex[:8]
    return User(
        id=str(uuid.uuid4()),
        username=f"sak-{suffix}",
        email=f"sak-{suffix}@example.com",
        name="Person",
        hashed_password="!",
        is_superadmin=superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )


async def _world(db, *, org_pays=True):
    """An org (org pays by default) with a member, a custom model shared with
    it plus an org credential for that model, and a project attached to it.
    The superadmin and the outsider are members of no org at all."""
    member = _user()
    superadmin = _user(superadmin=True)
    outsider = _user()
    org = Organization(
        id=str(uuid.uuid4()),
        name="Uni Test",
        display_name="Uni Test",
        slug=f"uni-test-{uuid.uuid4().hex[:8]}",
        settings={"require_private_keys": not org_pays},
        is_active=True,
    )
    model = LLMModel(
        id=f"custom-{uuid.uuid4()}",
        name="Org vLLM",
        provider="Custom",
        model_type="chat",
        capabilities=["text_generation"],
        is_active=True,
        is_official=False,
        created_by=member.id,
        is_private=True,
        is_public=False,
        base_url="http://10.10.3.7:8000/v1",
        endpoint_model_name="qwen",
        requires_api_key=True,
    )
    db.add_all([member, superadmin, outsider, org])
    await db.flush()
    db.add(model)
    await db.flush()
    project = Project(
        id=str(uuid.uuid4()),
        title="Org exam",
        created_by=member.id,
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    db.add(project)
    await db.flush()
    db.add_all(
        [
            OrganizationMembership(
                id=str(uuid.uuid4()),
                user_id=member.id,
                organization_id=org.id,
                role=OrganizationRole.CONTRIBUTOR,
                is_active=True,
            ),
            ModelOrganization(
                id=str(uuid.uuid4()), model_id=model.id, organization_id=org.id
            ),
            ProjectOrganization(
                id=str(uuid.uuid4()),
                project_id=project.id,
                organization_id=org.id,
                assigned_by=member.id,
            ),
        ]
    )
    await db.commit()
    assert await set_org_credential_async(db, org.id, model.id, ORG_KEY) is True
    return {
        "member": member,
        "superadmin": superadmin,
        "outsider": outsider,
        "org": org,
        "model": model,
        "project": project,
    }


async def _worker_service(db, user, w):
    """The client every worker lane builds for a run on the project: the
    dispatch org from ``org_resolution`` (as the API stores it on the job),
    then ``get_ai_service_for_model_row`` with it and the project."""
    from ai_services.user_aware_ai_service import user_aware_ai_service
    from org_resolution import resolve_dispatch_org_for_project

    def build(s):
        project = s.get(Project, w["project"].id)
        model = s.get(LLMModel, w["model"].id)
        org_id = resolve_dispatch_org_for_project(s, user.id, project)
        return org_id, user_aware_ai_service.get_ai_service_for_model_row(
            s, user.id, model, organization_id=org_id, project_id=project.id
        )

    return await db.run_sync(build)


@pytest.mark.asyncio
async def test_superadmin_runs_the_org_custom_model_with_the_org_key(async_test_db):
    w = await _world(async_test_db)

    org_id, service = await _worker_service(async_test_db, w["superadmin"], w)

    assert org_id == w["org"].id
    assert service is not None, "superadmin got no_api_key on the org's model"
    assert service.api_key == ORG_KEY
    assert service._key_resolution_route == "custom_model_org_credential"
    assert service._invocation_organization_id == w["org"].id


@pytest.mark.asyncio
async def test_member_runs_the_org_custom_model_with_the_org_key(async_test_db):
    w = await _world(async_test_db)

    _, service = await _worker_service(async_test_db, w["member"], w)

    assert service is not None and service.api_key == ORG_KEY


@pytest.mark.asyncio
async def test_non_member_cannot_spend_the_org_key_even_with_its_org_id(
    async_test_db,
):
    """Regression: a non-superadmin who is not a member reaches a dispatch
    with the org's id (e.g. a stale or forged organization_id) and still gets
    no client, because the org key is not theirs to spend."""
    from ai_services.user_aware_ai_service import user_aware_ai_service

    w = await _world(async_test_db)

    def build(s):
        return user_aware_ai_service.get_ai_service_for_model_row(
            s,
            w["outsider"].id,
            s.get(LLMModel, w["model"].id),
            organization_id=w["org"].id,
            project_id=w["project"].id,
        )

    assert await async_test_db.run_sync(build) is None


@pytest.mark.asyncio
async def test_superadmin_in_a_members_pay_org_gets_no_org_key(async_test_db):
    """The superadmin is treated as a member, not more: where the org's
    members bring their own keys, the org key is not used for anyone."""
    w = await _world(async_test_db, org_pays=False)

    _, service = await _worker_service(async_test_db, w["superadmin"], w)

    assert service is None


@pytest.mark.asyncio
async def test_api_resolution_gives_the_superadmin_the_org_route(async_test_db):
    w = await _world(async_test_db)
    db = async_test_db

    scoped = await resolve_custom_model_credential_async(
        db, w["superadmin"].id, w["model"], organization_id=w["org"].id
    )
    assert scoped.source == "org"
    assert scoped.organization_id == w["org"].id
    assert scoped.can_invoke is True

    # Context-free lanes (connection test, key-status annotations).
    probe = await resolve_custom_model_credential_async(
        db, w["superadmin"].id, w["model"], search_user_orgs=True, include_key=True
    )
    assert probe.source == "org"
    assert probe.api_key == ORG_KEY

    for kwargs in ({"organization_id": w["org"].id}, {"search_user_orgs": True}):
        outsider = await resolve_custom_model_credential_async(
            db, w["outsider"].id, w["model"], include_key=True, **kwargs
        )
        assert outsider.source is None
        assert outsider.can_invoke is False
        assert outsider.api_key is None


@pytest.mark.asyncio
async def test_project_model_list_offers_the_org_model_to_the_superadmin(
    async_test_client, async_test_db
):
    w = await _world(async_test_db)

    with _as_user(w["superadmin"]):
        r = await async_test_client.get(
            "/api/users/api-keys/available-models",
            params={"project_id": w["project"].id},
        )
    assert r.status_code == 200, r.text
    entry = {m["id"]: m for m in r.json()}[w["model"].id]
    assert entry["has_credential"] is True
    assert entry["credential_source"] == "org"
    # Only the use of the key is granted: it is never part of the response.
    assert ORG_KEY not in r.text


@pytest.mark.asyncio
async def test_custom_model_list_and_detail_show_the_superadmin_a_usable_key(
    async_test_client, async_test_db
):
    w = await _world(async_test_db)

    with _as_user(w["superadmin"]):
        listing = await async_test_client.get("/api/custom-models/")
        detail = await async_test_client.get(f"/api/custom-models/{w['model'].id}")
    assert listing.status_code == 200, listing.text
    assert detail.status_code == 200, detail.text
    entry = {m["id"]: m for m in listing.json()}[w["model"].id]
    assert entry["has_credential"] is True
    assert detail.json()["has_credential"] is True
    assert ORG_KEY not in listing.text and ORG_KEY not in detail.text


@pytest.mark.asyncio
async def test_org_key_access_rule(async_test_db):
    """The one rule every lane asks (org_key_access): active member or
    superadmin; an inactive member and an outsider may not."""
    from org_key_access import (
        spendable_org_ids_async,
        user_may_spend_org_keys,
        user_may_spend_org_keys_async,
    )

    db = async_test_db
    w = await _world(db)
    former = _user()
    db.add(former)
    await db.flush()
    db.add(
        OrganizationMembership(
            id=str(uuid.uuid4()),
            user_id=former.id,
            organization_id=w["org"].id,
            role=OrganizationRole.CONTRIBUTOR,
            is_active=False,
        )
    )
    await db.commit()
    org_id = w["org"].id
    expected = {
        w["member"].id: True,
        w["superadmin"].id: True,
        w["outsider"].id: False,
        former.id: False,
    }
    for user_id, allowed in expected.items():
        assert (
            await db.run_sync(lambda s: user_may_spend_org_keys(s, user_id, org_id))
            is allowed
        )
        assert await user_may_spend_org_keys_async(db, user_id, org_id) is allowed
        assert (await spendable_org_ids_async(db, user_id, [org_id])) == (
            {org_id} if allowed else set()
        )
    assert (
        await db.run_sync(lambda s: user_may_spend_org_keys(s, None, org_id)) is False
    )
    assert await spendable_org_ids_async(db, w["superadmin"].id, []) == set()


@pytest.mark.asyncio
async def test_org_context_wins_over_the_lowest_id_fallback(async_test_db):
    """A model shared with two org-pays orgs, each with its own key. Given an
    org context, the superadmin uses that org's key even when it is not the
    lowest id; without context the lowest org id is picked."""
    db = async_test_db
    superadmin = _user(superadmin=True)
    owner = _user()
    orgs = [
        Organization(
            id=str(uuid.uuid4()),
            name=f"Uni {i}",
            display_name=f"Uni {i}",
            slug=f"uni-two-{uuid.uuid4().hex[:8]}",
            settings={"require_private_keys": False},
            is_active=True,
        )
        for i in range(2)
    ]
    model = LLMModel(
        id=f"custom-{uuid.uuid4()}",
        name="Shared vLLM",
        provider="Custom",
        model_type="chat",
        capabilities=["text_generation"],
        is_active=True,
        is_official=False,
        created_by=owner.id,
        is_private=True,
        is_public=False,
        base_url="http://10.10.3.8:8000/v1",
        endpoint_model_name="qwen",
        requires_api_key=True,
    )
    db.add_all([superadmin, owner, *orgs])
    await db.flush()
    db.add(model)
    await db.flush()
    db.add_all(
        ModelOrganization(
            id=str(uuid.uuid4()), model_id=model.id, organization_id=org.id
        )
        for org in orgs
    )
    await db.commit()
    keys = {org.id: f"sk-org-{org.id}" for org in orgs}
    for org_id, key in keys.items():
        assert await set_org_credential_async(db, org_id, model.id, key) is True
    lower_id, higher_id = sorted(keys)

    scoped = await resolve_custom_model_credential_async(
        db, superadmin.id, model, organization_id=higher_id, include_key=True
    )
    assert scoped.source == "org"
    assert scoped.organization_id == higher_id
    assert scoped.api_key == keys[higher_id]

    fallback = await resolve_custom_model_credential_async(
        db, superadmin.id, model, search_user_orgs=True, include_key=True
    )
    assert fallback.source == "org"
    assert fallback.organization_id == lower_id
    assert fallback.api_key == keys[lower_id]
