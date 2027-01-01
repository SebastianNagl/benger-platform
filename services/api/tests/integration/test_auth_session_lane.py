"""The auth dependencies read the caller through the session the route uses.

``require_user``, ``get_current_user`` and ``optional_user`` take both request
sessions; the lookup runs on the route's own one (``request_db_lane``): a
route on ``get_async_db``, or on no database at all, is authenticated on the
event loop through its ``AsyncSession``; a route still on ``get_db`` in a
worker thread through its sync session. Either way one request checks out
connections from one pool only. Before, every authenticated async request
took a sync (psycopg2) connection for the lookup and an asyncpg one for the
handler.

The tests count the statements each engine sends while a request runs:
the sync side is the real ``database.engine`` (the async tests never override
``get_db``), the async side the per-test engine behind ``async_test_db``.
"""

from contextlib import contextmanager
from typing import Optional
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import database
from auth_module.dependencies import (
    ASYNC_LANE,
    SYNC_LANE,
    get_current_user,
    optional_user,
    require_superadmin,
    require_user,
)
from auth_module.models import User
from auth_module.service import create_access_token
from database import get_async_db, get_db
from models import Organization, OrganizationMembership, OrganizationRole
from models import User as DBUser

pytestmark = pytest.mark.asyncio


@contextmanager
def _count_statements(engine):
    """How many statements ``engine`` (sync, or the sync side of an async
    one) sent meanwhile."""
    counter = {"n": 0}

    def _on_execute(*_args):
        counter["n"] += 1

    event.listen(engine, "before_cursor_execute", _on_execute)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _on_execute)


def _headers(user_id: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(data={'user_id': user_id})}"}


def _db_user(**overrides) -> DBUser:
    uid = str(uuid4())
    fields = dict(
        id=uid,
        username=f"lane-{uid[:8]}",
        email=f"lane-{uid[:8]}@example.com",
        name="Lane User",
        hashed_password="x",
        is_superadmin=False,
        is_active=True,
        email_verified=True,
    )
    fields.update(overrides)
    return DBUser(**fields)


async def _seed_async(async_test_db: AsyncSession, **overrides) -> DBUser:
    user = _db_user(**overrides)
    async_test_db.add(user)
    await async_test_db.commit()
    return user


def _lane_app() -> FastAPI:
    """Routes on every lane, each answering with the caller it was given."""
    lane_app = FastAPI()

    def _who(user: Optional[User]):
        if user is None:
            return {"user": None}
        orgs = [o["name"] for o in (user.organizations or [])]
        return {"user": user.id, "organizations": orgs}

    @lane_app.get("/async-db")
    async def async_db_route(
        user: User = Depends(require_user), db: AsyncSession = Depends(get_async_db)
    ):
        return _who(user)

    @lane_app.get("/no-db")
    async def no_db_route(user: User = Depends(require_user)):
        return _who(user)

    @lane_app.get("/sync-db")
    def sync_db_route(
        user: User = Depends(require_user), db: Session = Depends(get_db)
    ):
        return _who(user)

    @lane_app.get("/optional-async")
    async def optional_async_route(
        user: Optional[User] = Depends(get_current_user),
        db: AsyncSession = Depends(get_async_db),
    ):
        return _who(user)

    @lane_app.get("/optional-alias")
    async def optional_alias_route(
        user: Optional[User] = Depends(optional_user),
        db: AsyncSession = Depends(get_async_db),
    ):
        return _who(user)

    @lane_app.get("/superadmin-async")
    async def superadmin_route(
        user: User = Depends(require_superadmin),
        db: AsyncSession = Depends(get_async_db),
    ):
        return _who(user)

    return lane_app


@pytest.fixture
def lane_app():
    return _lane_app()


@pytest.fixture
async def async_lane_client(lane_app, async_test_db):
    """The lane app with only ``get_async_db`` overridden: a lookup through
    the sync session would hit the real (empty) database and miss the user."""

    async def _override():
        yield async_test_db

    lane_app.dependency_overrides[get_async_db] = _override
    async with AsyncClient(
        transport=ASGITransport(app=lane_app), base_url="http://testserver"
    ) as client:
        yield client


@pytest.fixture
def async_test_engine(async_test_db):
    return async_test_db.bind.sync_engine


class TestAsyncLane:
    async def test_async_db_route_reads_the_user_through_its_async_session(
        self, async_lane_client, async_test_db, async_test_engine
    ):
        user = await _seed_async(async_test_db)
        with _count_statements(database.engine) as sync_statements:
            response = await async_lane_client.get(
                "/async-db", headers=_headers(user.id)
            )
        assert response.status_code == 200, response.text
        assert response.json()["user"] == user.id
        assert sync_statements["n"] == 0

    async def test_route_without_a_database_uses_the_async_session(
        self, async_lane_client, async_test_db
    ):
        user = await _seed_async(async_test_db)
        with _count_statements(database.engine) as sync_statements:
            response = await async_lane_client.get("/no-db", headers=_headers(user.id))
        assert response.status_code == 200, response.text
        assert sync_statements["n"] == 0

    async def test_memberships_are_loaded_on_the_async_connection(
        self, async_lane_client, async_test_db
    ):
        user = await _seed_async(async_test_db)
        active = Organization(
            id=str(uuid4()),
            name="Active Org",
            display_name="Active",
            slug=f"a-{uuid4()}",
        )
        left = Organization(
            id=str(uuid4()), name="Left Org", display_name="Left", slug=f"l-{uuid4()}"
        )
        async_test_db.add_all([active, left])
        await async_test_db.flush()
        async_test_db.add_all(
            [
                OrganizationMembership(
                    id=str(uuid4()),
                    user_id=user.id,
                    organization_id=active.id,
                    role=OrganizationRole.ANNOTATOR,
                    is_active=True,
                ),
                OrganizationMembership(
                    id=str(uuid4()),
                    user_id=user.id,
                    organization_id=left.id,
                    role=OrganizationRole.ANNOTATOR,
                    is_active=False,
                ),
            ]
        )
        await async_test_db.commit()
        # A fresh identity map, as in a real request.
        async_test_db.expunge_all()

        response = await async_lane_client.get("/async-db", headers=_headers(user.id))
        assert response.status_code == 200, response.text
        assert response.json()["organizations"] == ["Active Org"]

    async def test_auth_read_transaction_is_ended_before_the_handler(
        self, lane_app, async_test_db
    ):
        user = await _seed_async(async_test_db)
        seen = {}

        @lane_app.get("/tx-state")
        async def tx_state(
            u: User = Depends(require_user), db: AsyncSession = Depends(get_async_db)
        ):
            seen["in_transaction"] = db.in_transaction()
            return {}

        async def _override():
            yield async_test_db

        lane_app.dependency_overrides[get_async_db] = _override
        async with AsyncClient(
            transport=ASGITransport(app=lane_app), base_url="http://testserver"
        ) as client:
            response = await client.get("/tx-state", headers=_headers(user.id))
        assert response.status_code == 200, response.text
        assert seen["in_transaction"] is False

    @pytest.mark.parametrize(
        "overrides, detail",
        [
            ({"is_active": False}, "Inactive user"),
            ({"is_service_account": True}, "Inactive user"),
        ],
    )
    async def test_inactive_and_service_accounts_are_refused(
        self, async_lane_client, async_test_db, overrides, detail
    ):
        user = await _seed_async(async_test_db, **overrides)
        response = await async_lane_client.get("/async-db", headers=_headers(user.id))
        assert response.status_code == 401
        assert response.json()["detail"] == detail

    async def test_unknown_user_is_refused(self, async_lane_client):
        response = await async_lane_client.get(
            "/async-db", headers=_headers(str(uuid4()))
        )
        assert response.status_code == 401
        assert response.json()["detail"] == "User not found"

    async def test_missing_token_is_refused(self, async_lane_client):
        response = await async_lane_client.get("/async-db")
        assert response.status_code == 401

    async def test_optional_auth_on_the_async_lane(
        self, async_lane_client, async_test_db
    ):
        user = await _seed_async(async_test_db)
        inactive = await _seed_async(async_test_db, is_active=False)
        for path in ("/optional-async", "/optional-alias"):
            with _count_statements(database.engine) as sync_statements:
                signed_in = await async_lane_client.get(path, headers=_headers(user.id))
                anonymous = await async_lane_client.get(path)
                deactivated = await async_lane_client.get(
                    path, headers=_headers(inactive.id)
                )
            assert signed_in.json()["user"] == user.id
            assert anonymous.json() == {"user": None}
            assert deactivated.json() == {"user": None}
            assert sync_statements["n"] == 0

    async def test_superadmin_dependency_on_the_async_lane(
        self, async_lane_client, async_test_db
    ):
        admin = await _seed_async(async_test_db, is_superadmin=True)
        member = await _seed_async(async_test_db)
        ok = await async_lane_client.get(
            "/superadmin-async", headers=_headers(admin.id)
        )
        refused = await async_lane_client.get(
            "/superadmin-async", headers=_headers(member.id)
        )
        assert ok.status_code == 200, ok.text
        assert refused.status_code == 403

    async def test_unreachable_database_answers_503(self, lane_app, monkeypatch):
        """A lookup that cannot reach the database is a retryable 503, not a
        401 that signs the browser out (same as the sync lane)."""
        from sqlalchemy.exc import OperationalError

        import auth_module.dependencies as deps

        async def _down(db, user_id):
            raise OperationalError("SELECT", {}, Exception("connection refused"))

        monkeypatch.setattr(deps, "get_user_by_id_async", _down)
        monkeypatch.setattr(deps, "is_database_unavailable", lambda exc: True)
        async with AsyncClient(
            transport=ASGITransport(app=lane_app), base_url="http://testserver"
        ) as client:
            required = await client.get("/async-db", headers=_headers(str(uuid4())))
            optional = await client.get(
                "/optional-async", headers=_headers(str(uuid4()))
            )
        assert required.status_code == 503
        assert optional.status_code == 503


class TestSyncLane:
    async def test_sync_route_reads_the_user_through_its_sync_session(
        self, lane_app, test_db, async_test_db, async_test_engine
    ):
        """``get_db`` → the test transaction; ``get_async_db`` → a session
        that must stay unused (its engine sends no statement)."""
        user = _db_user()
        test_db.add(user)
        test_db.commit()

        def _sync_override():
            yield test_db

        async def _async_override():
            yield async_test_db

        lane_app.dependency_overrides[get_db] = _sync_override
        lane_app.dependency_overrides[get_async_db] = _async_override
        async with AsyncClient(
            transport=ASGITransport(app=lane_app), base_url="http://testserver"
        ) as client:
            with _count_statements(async_test_engine) as async_statements:
                response = await client.get("/sync-db", headers=_headers(user.id))
        assert response.status_code == 200, response.text
        assert response.json()["user"] == user.id
        assert async_statements["n"] == 0

    async def test_an_app_that_overrides_only_get_db_is_served_on_the_sync_lane(
        self, lane_app, test_db
    ):
        """Test setups that seed the caller into the ``get_db`` override's
        transaction (the ``client`` fixture) and leave ``get_async_db`` real:
        the real async engine cannot see that user, so the lookup follows the
        override even on an async-db route."""
        user = _db_user()
        test_db.add(user)
        test_db.commit()

        def _sync_override():
            yield test_db

        lane_app.dependency_overrides[get_db] = _sync_override
        async with AsyncClient(
            transport=ASGITransport(app=lane_app), base_url="http://testserver"
        ) as client:
            with _count_statements(
                database.async_engine.sync_engine
            ) as async_statements:
                response = await client.get("/async-db", headers=_headers(user.id))
        assert response.status_code == 200, response.text
        assert response.json()["user"] == user.id
        assert async_statements["n"] == 0


class TestPlatformRoute:
    async def test_async_platform_route_needs_no_auth_override(
        self, async_test_client, async_test_db
    ):
        """A real async-lane route (``GET /api/users/api-keys/status``)
        authenticates the seeded user without overriding ``require_user``,
        and the request takes no sync connection."""
        user = await _seed_async(async_test_db)
        with _count_statements(database.engine) as sync_statements:
            response = await async_test_client.get(
                "/api/users/api-keys/status", headers=_headers(user.id)
            )
        assert response.status_code == 200, response.text
        assert sync_statements["n"] == 0

    async def test_route_lane_is_computed_once_across_requests(
        self, async_test_client, async_test_db
    ):
        """The lane of a route is worked out on its first authenticated
        request and reused by the next ones."""
        from unittest.mock import patch

        import auth_module.dependencies as deps

        user = await _seed_async(async_test_db)
        path = "/api/users/api-keys/status"
        routes = []
        real_lane = deps.request_db_lane

        def _lane(request):
            routes.append(request.scope["route"])
            return real_lane(request)

        with patch.object(deps, "request_db_lane", side_effect=_lane):
            assert (await async_test_client.get(path, headers=_headers(user.id))).status_code == 200
        route = routes[0]
        delattr(route, "_benger_db_lane")
        with patch.object(deps, "dependant_db_lane", wraps=deps.dependant_db_lane) as walk:
            for _ in range(3):
                response = await async_test_client.get(path, headers=_headers(user.id))
                assert response.status_code == 200, response.text
        assert walk.call_count == 1

    def test_platform_route_lanes(self):
        """The lanes of a few real endpoints."""
        from fastapi.dependencies.utils import get_dependant

        from auth_module.dependencies import dependant_db_lane
        from main import get_all_default_configs
        from routers.api_keys import get_user_api_key_status
        from routers.notifications import (
            mark_notifications_read_bulk,
            notification_stream,
        )

        expected = {
            get_user_api_key_status: ASYNC_LANE,  # get_async_db
            get_all_default_configs: ASYNC_LANE,  # no database of its own
            notification_stream: SYNC_LANE,  # get_db, released before streaming
            mark_notifications_read_bulk: SYNC_LANE,  # plain def on get_db
        }
        for endpoint, lane in expected.items():
            dependant = get_dependant(path="/", call=endpoint)
            assert dependant_db_lane(dependant) == lane, endpoint.__name__
