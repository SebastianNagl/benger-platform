"""Issue #291: Project JSONB config writers must lock the row before merging.

Every config writer does a read-merge-write in Python (deep_merge_dicts), so
without a row lock two concurrent writers can resurrect each other's stale
keys. These tests capture the SQL actually emitted against the test Postgres
and assert the project load runs FOR UPDATE on the write paths.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi import status
from sqlalchemy import event

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import User
from project_models import Project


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


@contextmanager
def _capture_statements(engine):
    """Record every SQL statement the engine executes while active."""
    captured = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured.append(statement)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", _capture)


def _project_loads_locked(statements) -> bool:
    return any(
        "projects" in stmt and "FOR UPDATE" in stmt.upper()
        for stmt in statements
        if stmt.strip().upper().startswith("SELECT")
    )


async def _seed(db):
    user = User(
        id=_uid(),
        username=f"lock-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Lock Tester",
        is_superadmin=True,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    project = Project(
        id=_uid(),
        title=f"Lock Project {uuid.uuid4().hex[:6]}",
        created_by=user.id,
        label_config='<View><Text name="text" value="$text"/></View>',
        generation_config={"existing": {"keep": True}},
    )
    db.add(project)
    await db.commit()
    return user, project


class TestConfigWriterLocking:
    @pytest.mark.asyncio
    async def test_patch_project_locks_row(self, async_test_client, async_test_db):
        user, project = await _seed(async_test_db)
        engine = async_test_db.sync_session.get_bind().engine

        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.patch(
                f"/api/projects/{project.id}",
                json={"generation_config": {"new_key": {"a": 1}}},
            )
        assert response.status_code == status.HTTP_200_OK
        assert _project_loads_locked(statements), (
            "PATCH /projects/{id} must load the project FOR UPDATE before "
            "deep-merging the JSONB config columns (issue #291)"
        )

    @pytest.mark.asyncio
    async def test_patch_merge_preserves_sibling_keys(
        self, async_test_client, async_test_db
    ):
        user, project = await _seed(async_test_db)

        with _as_user(user):
            response = await async_test_client.patch(
                f"/api/projects/{project.id}",
                json={"generation_config": {"new_key": {"a": 1}}},
            )
        assert response.status_code == status.HTTP_200_OK

        refreshed = await async_test_db.get(Project, project.id)
        await async_test_db.refresh(refreshed)
        assert refreshed.generation_config["existing"] == {"keep": True}
        assert refreshed.generation_config["new_key"] == {"a": 1}

    @pytest.mark.asyncio
    async def test_prompt_structure_put_locks_row(
        self, async_test_client, async_test_db
    ):
        user, project = await _seed(async_test_db)
        engine = async_test_db.sync_session.get_bind().engine

        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.put(
                f"/api/projects/{project.id}/generation-config/structures/s1",
                json={
                    "name": "S1",
                    "system_prompt": "sys",
                    "instruction_prompt": "inst",
                },
            )
        assert response.status_code == status.HTTP_200_OK
        assert _project_loads_locked(statements), (
            "prompt-structure writes must load the project FOR UPDATE "
            "(issue #291)"
        )

    @pytest.mark.asyncio
    async def test_eval_config_get_migration_write_locks_row(
        self, async_test_client, async_test_db
    ):
        """The GET lazy-migration path derives+writes evaluation_configs and
        must re-acquire the row under a lock before doing so."""
        user, project = await _seed(async_test_db)
        project.evaluation_config = {
            "label_config_version": "v1",
            "selected_methods": {
                "text": {
                    "automated": ["exact_match"],
                    "field_mapping": {
                        "prediction_field": "text",
                        "reference_field": "text",
                    },
                }
            },
        }
        project.label_config_version = "v1"
        await async_test_db.commit()

        engine = async_test_db.sync_session.get_bind().engine
        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.get(
                f"/api/evaluations/projects/{project.id}/evaluation-config"
            )
        assert response.status_code == status.HTTP_200_OK
        assert response.json().get("evaluation_configs"), (
            "lazy migration should have derived evaluation_configs"
        )
        assert _project_loads_locked(statements)

    @pytest.mark.asyncio
    async def test_eval_config_get_plain_read_takes_no_lock(
        self, async_test_client, async_test_db
    ):
        """A GET that needs no derivation write must stay lock-free — it is
        the hot read path on every project page load."""
        user, project = await _seed(async_test_db)
        project.evaluation_config = {
            "label_config_version": "v1",
            "selected_methods": {},
            "evaluation_configs": [{"metric": "exact_match", "fields": ["text"]}],
            "detected_answer_types": [],
            "available_methods": {},
        }
        project.label_config_version = "v1"
        await async_test_db.commit()

        engine = async_test_db.sync_session.get_bind().engine
        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.get(
                f"/api/evaluations/projects/{project.id}/evaluation-config"
            )
        assert response.status_code == status.HTTP_200_OK
        assert not _project_loads_locked(statements)

    @pytest.mark.asyncio
    async def test_generation_config_put_locks_row(
        self, async_test_client, async_test_db
    ):
        user, project = await _seed(async_test_db)
        engine = async_test_db.sync_session.get_bind().engine

        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.put(
                f"/api/projects/{project.id}/generation-config",
                json={"selected_configuration": {"models": ["m1"]}},
            )
        assert response.status_code == status.HTTP_200_OK
        assert _project_loads_locked(statements), (
            "PUT /projects/{id}/generation-config must load the project FOR "
            "UPDATE before deep-merging generation_config (issue #291)"
        )

    @pytest.mark.asyncio
    async def test_generation_config_delete_locks_row(
        self, async_test_client, async_test_db
    ):
        user, project = await _seed(async_test_db)
        engine = async_test_db.sync_session.get_bind().engine

        with _as_user(user), _capture_statements(engine) as statements:
            response = await async_test_client.delete(
                f"/api/projects/{project.id}/generation-config"
            )
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert _project_loads_locked(statements)


# The tests above see the statements; this one sees the race itself. It needs
# two real connections on committed rows, so it does not use the rolled-back
# async_test_db transaction: it seeds and removes its own rows.
_PUT_APP_NAME = "benger-generation-config-race-test"


async def _wait_for_lock_wait(conn, request, timeout: float = 10.0) -> None:
    """Return once a backend of the PUT ``request`` waits on a lock."""
    import asyncio

    from sqlalchemy import text

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        waiting = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE application_name = :app AND wait_event_type = 'Lock'"
                ),
                {"app": _PUT_APP_NAME},
            )
        ).scalar()
        # pg_stat_activity is a snapshot per transaction: end it, or every
        # later poll sees the first answer.
        await conn.rollback()
        if waiting:
            return
        if request.done():
            response = request.result()
            raise AssertionError(
                f"the PUT finished without waiting: {response.status_code} {response.text[:300]}"
            )
        await asyncio.sleep(0.05)
    raise AssertionError("the PUT request never waited on the project row lock")


@pytest.mark.asyncio
async def test_generation_config_put_does_not_lose_a_concurrent_write():
    """A writer holding the project row (``PATCH /projects/{id}`` holds it
    FOR UPDATE) commits while the PUT is in flight. The PUT must merge into
    the committed document, not into the one it would have read before:
    without the row lock it read the old generation_config, waited only at
    its UPDATE, and then overwrote the other writer's key."""
    import asyncio
    import os

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from database import get_async_db

    url = os.environ["ASYNC_DATABASE_URL"]
    put_engine = create_async_engine(
        url, connect_args={"server_settings": {"application_name": _PUT_APP_NAME}}
    )
    side_engine = create_async_engine(url)
    user = project = None
    try:
        async with AsyncSession(side_engine, expire_on_commit=False) as seed_db:
            user, project = await _seed(seed_db)

        async def put_session():
            async with AsyncSession(put_engine, expire_on_commit=False) as session:
                yield session

        app.dependency_overrides[get_async_db] = put_session
        async with side_engine.connect() as writer, side_engine.connect() as observer:
            # The concurrent writer: takes the row lock and changes the
            # document, committing only once the PUT is in flight.
            await writer.begin()
            await writer.execute(
                text("SELECT id FROM projects WHERE id = :id FOR UPDATE"),
                {"id": project.id},
            )
            await writer.execute(
                text(
                    "UPDATE projects SET generation_config = CAST(CAST(generation_config "
                    "AS jsonb) || '{\"from_patch\": {\"b\": 2}}'::jsonb AS json) "
                    "WHERE id = :id"
                ),
                {"id": project.id},
            )
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                with _as_user(user):
                    put = asyncio.create_task(
                        client.put(
                            f"/api/projects/{project.id}/generation-config",
                            json={"from_put": {"a": 1}},
                        )
                    )
                    await _wait_for_lock_wait(observer, put)
                    await writer.commit()
                    response = await asyncio.wait_for(put, timeout=15)

        assert response.status_code == status.HTTP_200_OK
        async with side_engine.connect() as conn:
            stored = (
                await conn.execute(
                    text("SELECT generation_config FROM projects WHERE id = :id"),
                    {"id": project.id},
                )
            ).scalar()
        if isinstance(stored, str):
            import json

            stored = json.loads(stored)
        assert stored == {
            "existing": {"keep": True},
            "from_patch": {"b": 2},
            "from_put": {"a": 1},
        }
    finally:
        app.dependency_overrides.pop(get_async_db, None)
        if project is not None:
            async with side_engine.begin() as conn:
                await conn.execute(text("DELETE FROM projects WHERE id = :id"), {"id": project.id})
                await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
        await put_engine.dispose()
        await side_engine.dispose()
