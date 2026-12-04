"""The platform flag ``leaderboards`` (core 2.111) in state
``everyone_except``: members of a listed organization get 404
``feature_disabled`` from every leaderboard route, everybody else (anonymous
callers included) keeps the leaderboards. Without a row the flag is on for
everybody, as after the deploy.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from auth_module import require_user
from auth_module.dependencies import get_current_user
from auth_module.models import User as AuthUser
from feature_flags import service
from feature_flags.registry import LEADERBOARDS
from main import app
from models import FeatureFlag, FeatureFlagTarget
from tests.fixtures.access_keys import seed_world
from tests.fixtures.v1 import make_project

LEADERBOARD_ROUTES = (
    "/api/leaderboards/statistics",
    "/api/leaderboards/llm-models",
    "/api/leaderboards/llm-models/gpt-4o",
)
#: One model's scores by project: the model list on /models shows them too,
#: so the flag leaves the route open.
MODEL_PROJECT_SCORES = "/api/leaderboards/llm-models/gpt-4o/projects"


@pytest.fixture
async def world(async_test_db):
    db = async_test_db
    w = await seed_world(db, group=False)
    w["project"] = await make_project(db, w["admin"].id, org_id=w["org"].id, title="lb flag")
    await db.commit()
    service.reset_registry_sync_state()
    await service.sync_registry(db)
    service.invalidate_cache()
    yield w
    service.invalidate_cache()


@contextmanager
def _as(db_user):
    """The seeded user as the caller of every dependency the routes use;
    None is an anonymous caller."""
    auth_user = None
    if db_user is not None:
        auth_user = AuthUser(
            id=db_user.id,
            username=db_user.username,
            email=db_user.email,
            name=db_user.name,
            is_superadmin=False,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )
    app.dependency_overrides[get_current_user] = lambda: auth_user
    if auth_user is not None:
        app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(require_user, None)


async def _leave_out(db, organization_id):
    """``leaderboards`` to ``everyone_except`` with one organization listed."""
    flag = (
        await db.execute(FeatureFlag.__table__.select().where(FeatureFlag.name == LEADERBOARDS))
    ).first()
    assert flag is not None
    assert flag.state == "everyone"
    await db.execute(
        FeatureFlag.__table__.update()
        .where(FeatureFlag.name == LEADERBOARDS)
        .values(state="everyone_except")
    )
    db.add(
        FeatureFlagTarget(id=str(uuid.uuid4()), flag_id=flag.id, organization_id=organization_id)
    )
    await db.commit()
    service.invalidate_cache()


def _disabled(response):
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == {"code": "feature_disabled", "flag": LEADERBOARDS}


async def test_the_synced_row_is_on_for_everyone(async_test_db, world):
    assert await service.is_enabled_for(async_test_db, world["member"].id, LEADERBOARDS)
    assert await service.is_enabled_for(async_test_db, None, LEADERBOARDS)


async def test_members_of_a_left_out_organization_lose_every_leaderboard_route(
    async_test_client, async_test_db, world
):
    await _leave_out(async_test_db, world["org"].id)
    project_id = world["project"].id
    with _as(world["member"]):
        for path in LEADERBOARD_ROUTES:
            _disabled(await async_test_client.get(path))
        _disabled(await async_test_client.get(f"/api/projects/{project_id}/cohort-leaderboard"))
        r = await async_test_client.get(MODEL_PROJECT_SCORES)
        assert r.status_code == 200, r.text
    with _as(world["admin"]):
        _disabled(await async_test_client.get("/api/leaderboards/statistics"))


async def test_everybody_else_keeps_the_leaderboards(async_test_client, async_test_db, world):
    await _leave_out(async_test_db, world["org"].id)
    with _as(world["outsider"]):
        r = await async_test_client.get("/api/leaderboards/statistics")
        assert r.status_code == 200, r.text
        # The cohort route answers as before (no access to this project).
        r = await async_test_client.get(
            f"/api/projects/{world['project'].id}/cohort-leaderboard"
        )
        assert r.status_code == 403, r.text
    with _as(None):
        r = await async_test_client.get("/api/leaderboards/statistics")
        assert r.status_code == 200, r.text


async def test_the_flag_answers_follow_the_caller(async_test_db, world):
    await _leave_out(async_test_db, world["org"].id)
    member = await service.evaluate_all_for(async_test_db, world["member"].id)
    outsider = await service.evaluate_all_for(async_test_db, world["outsider"].id)
    anonymous = await service.evaluate_all_for(async_test_db, None)
    assert member[LEADERBOARDS] is False
    assert outsider[LEADERBOARDS] is True
    assert anonymous[LEADERBOARDS] is True
    # An organization access key of the listed organization is left out too.
    assert (
        await service.is_enabled_for_caller(
            async_test_db, None, LEADERBOARDS, organization_id=world["org"].id
        )
        is False
    )
    assert await service.is_on_for_anybody(async_test_db, LEADERBOARDS) is True


async def test_switching_back_to_everyone_restores_the_routes(
    async_test_client, async_test_db, world
):
    await _leave_out(async_test_db, world["org"].id)
    with _as(world["member"]):
        _disabled(await async_test_client.get("/api/leaderboards/statistics"))
    await async_test_db.execute(
        FeatureFlag.__table__.update()
        .where(FeatureFlag.name == LEADERBOARDS)
        .values(state="everyone")
    )
    await async_test_db.commit()
    service.invalidate_cache()
    with _as(world["member"]):
        r = await async_test_client.get("/api/leaderboards/statistics")
        assert r.status_code == 200, r.text
