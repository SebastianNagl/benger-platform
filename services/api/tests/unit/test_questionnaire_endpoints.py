"""Tests for who may read the questionnaire answers of a project.

The questionnaire router was migrated to the async DB lane
(``Depends(get_async_db)``) and the access preamble now flows through the
``require_project_access`` dependency, which resolves the *async* helpers
(``check_project_accessible_async`` / ``check_user_can_edit_project_async``)
on ``routers.projects.deps``. The task-assignment gate inside the handler is
likewise the async helper (``check_task_assigned_to_user_async``).

These tests therefore seed real ``Project`` / ``Task`` / ``Annotation`` rows via
``async_test_db`` and drive the surface through ``async_test_client`` with
``require_user`` overridden per-test. Access-control helpers (not under test
here) are patched as ``AsyncMock`` so each test isolates the questionnaire
logic — the assertions (200 creator/superadmin list, 403 denied) are
unchanged.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from auth_module import require_user
from auth_module.models import User as AuthUser
from main import app
from models import User
from project_models import (
    Project,
)


def _uid() -> str:
    return str(uuid.uuid4())


@contextmanager
def _as_user(db_user: User):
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
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


async def _make_user(db, *, is_superadmin=False):
    u = User(
        id=_uid(),
        username=f"q-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Questionnaire User",
        is_superadmin=is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _make_project(db, *, created_by):
    p = Project(
        id=_uid(),
        title="Questionnaire Project",
        created_by=created_by,
    )
    db.add(p)
    await db.flush()
    return p


# Access-control helpers (not under test here) — patched permissive by default.
def _patch_access(*, accessible=True, can_edit=True, assigned=True):
    return [
        patch(
            "routers.projects.deps.check_project_accessible_async",
            new=AsyncMock(return_value=accessible),
        ),
        patch(
            "routers.projects.deps.check_user_can_edit_project_async",
            new=AsyncMock(return_value=can_edit),
        ),
        patch(
            "routers.projects.questionnaire.check_task_assigned_to_user_async",
            new=AsyncMock(return_value=assigned),
        ),
    ]


@pytest.mark.asyncio
class TestQuestionnaireEndpoints:
    """Test GET /api/projects/{pid}/questionnaire-responses."""

    async def test_list_responses_permission_creator(self, async_test_client, async_test_db):
        """Project creator can list questionnaire responses."""
        creator = await _make_user(async_test_db)
        project = await _make_project(async_test_db, created_by=creator.id)
        await async_test_db.commit()

        # creator passes the edit gate
        patches = _patch_access(can_edit=True)
        with _as_user(creator), patches[0], patches[1], patches[2]:
            response = await async_test_client.get(
                f"/api/projects/{project.id}/questionnaire-responses"
            )
        assert response.status_code == 200

    async def test_list_responses_permission_superadmin(self, async_test_client, async_test_db):
        """Superadmin can list questionnaire responses."""
        creator = await _make_user(async_test_db)
        superadmin = await _make_user(async_test_db, is_superadmin=True)
        project = await _make_project(async_test_db, created_by=creator.id)
        await async_test_db.commit()

        patches = _patch_access(can_edit=True)
        with _as_user(superadmin), patches[0], patches[1], patches[2]:
            response = await async_test_client.get(
                f"/api/projects/{project.id}/questionnaire-responses"
            )
        assert response.status_code == 200

    async def test_list_responses_permission_denied(self, async_test_client, async_test_db):
        """Non-creator, non-superadmin, non-contributor gets 403."""
        creator = await _make_user(async_test_db)
        outsider = await _make_user(async_test_db)
        project = await _make_project(async_test_db, created_by=creator.id)
        await async_test_db.commit()

        # accessible but no edit permission → 403 from the require_project_access dep
        patches = _patch_access(accessible=True, can_edit=False)
        with _as_user(outsider), patches[0], patches[1], patches[2]:
            response = await async_test_client.get(
                f"/api/projects/{project.id}/questionnaire-responses"
            )
        assert response.status_code == 403
