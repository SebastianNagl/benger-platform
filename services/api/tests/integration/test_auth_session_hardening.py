"""Session hardening: refresh token rotation, reuse detection and tokens
kept out of browser-visible response bodies (real PostgreSQL).

* ``POST /api/auth/refresh`` rotates the refresh token on every call. The
  rotated token is dead once a short grace period has passed (it covers two
  tabs refreshing at the same moment); presenting it after that counts as
  reuse of a stolen token and revokes the whole token family, so the
  successor dies too. Refresh also refuses deactivated users.
* ``POST /api/auth/login`` and ``/refresh`` carry the tokens only in HttpOnly
  cookies. Scripts that need a bearer token use ``POST /api/auth/token``,
  which returns an access token in the body and sets no cookie.
* JWTs without a ``typ`` claim are no longer accepted.
"""

from datetime import datetime, timedelta, timezone

import pytest
from jose import jwt

from auth_module.config import ALGORITHM, SECRET_KEY
from models import RefreshToken, User
from services import refresh_token_service
from services.refresh_token_service import hash_token

ADMIN_LOGIN = {"username": "admin@test.com", "password": "admin123"}
CONTRIBUTOR_LOGIN = {"username": "contributor@test.com", "password": "contrib123"}


def _login(client, credentials=ADMIN_LOGIN):
    resp = client.post("/api/auth/login", json=credentials)
    assert resp.status_code == 200, resp.text
    refresh = resp.cookies.get("refresh_token")
    assert refresh
    return resp, refresh


def _refresh_with(client, refresh_token):
    client.cookies.clear()
    client.cookies.set("refresh_token", refresh_token)
    return client.post("/api/auth/refresh")


def _row(test_db, plain):
    test_db.expire_all()
    return (
        test_db.query(RefreshToken)
        .filter(RefreshToken.token_hash == hash_token(plain))
        .one()
    )


class _AsyncOverSyncSession:
    """Runs the async handlers' ``execute``/``commit`` on the sync test
    session, so an endpoint on ``get_async_db`` (logout) works inside the
    test transaction. The ``client`` fixture overrides only ``get_db``;
    without this the handler opens its own connection and cannot see rows
    the test has not committed for real."""

    def __init__(self, session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def run_sync(self, fn, *args, **kwargs):
        # ``require_user`` converts the user row through ``run_sync``.
        return fn(self._session, *args, **kwargs)


@pytest.fixture
def async_db_on_test_db(test_db):
    from database import get_async_db
    from main import app

    async def override():
        yield _AsyncOverSyncSession(test_db)

    app.dependency_overrides[get_async_db] = override
    yield
    app.dependency_overrides.pop(get_async_db, None)


def _age_rotation(test_db, plain, seconds):
    row = _row(test_db, plain)
    row.rotated_at = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    test_db.commit()


@pytest.mark.integration
class TestRefreshRotation:
    def test_refresh_issues_a_new_refresh_cookie(self, client, test_db, test_users):
        _, first = _login(client)

        resp = _refresh_with(client, first)

        assert resp.status_code == 200, resp.text
        second = resp.cookies.get("refresh_token")
        assert second and second != first
        old, new = _row(test_db, first), _row(test_db, second)
        assert old.is_active is False and old.rotated_at is not None
        assert new.is_active is True
        assert new.family_id == (old.family_id or old.id)

    def test_refresh_records_the_client_address_like_login(
        self, client, test_db, test_users, monkeypatch
    ):
        """The rotated token records the address the proxies forwarded (the
        rightmost X-Forwarded-For hop), not the socket peer, which is the
        frontend's own proxy."""
        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        _, first = _login(client)
        client.cookies.clear()
        client.cookies.set("refresh_token", first)
        resp = client.post(
            "/api/auth/refresh",
            headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.9", "User-Agent": "Browser/2"},
        )
        assert resp.status_code == 200, resp.text
        row = _row(test_db, resp.cookies.get("refresh_token"))
        assert row.ip_address == "203.0.113.9"
        assert row.user_agent == "Browser/2"

    def test_successor_keeps_rotating(self, client, test_db, test_users):
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")

        resp = _refresh_with(client, second)

        assert resp.status_code == 200
        third = resp.cookies.get("refresh_token")
        assert third and third not in (first, second)

    def test_reuse_after_grace_revokes_the_family(self, client, test_db, test_users):
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")
        _age_rotation(test_db, first, refresh_token_service.REFRESH_TOKEN_REUSE_GRACE_SECONDS + 5)

        reuse = _refresh_with(client, first)

        assert reuse.status_code == 401
        assert _row(test_db, second).is_active is False
        assert _refresh_with(client, second).status_code == 401

    def test_refused_refresh_deletes_the_refresh_cookie(self, client, test_db, test_users):
        """A refused refresh tells the browser to drop the dead cookie;
        otherwise an open tab presents it again on every reconnect."""
        _, first = _login(client)
        _refresh_with(client, first)
        _age_rotation(test_db, first, refresh_token_service.REFRESH_TOKEN_REUSE_GRACE_SECONDS + 5)

        resp = _refresh_with(client, first)

        assert resp.status_code == 401
        assert resp.json() == {"detail": "Invalid refresh token"}
        assert resp.headers.get("www-authenticate") == "Bearer"
        deletions = [
            c for c in resp.headers.get_list("set-cookie") if c.startswith("refresh_token=")
        ]
        assert len(deletions) == 1
        assert 'refresh_token=""' in deletions[0]
        assert "Max-Age=0" in deletions[0]
        assert "Path=/" in deletions[0]

    def test_reuse_does_not_touch_other_sessions(self, client, test_db, test_users):
        _, first = _login(client)
        _, other_device = _login(client)
        _refresh_with(client, first)
        _age_rotation(test_db, first, refresh_token_service.REFRESH_TOKEN_REUSE_GRACE_SECONDS + 5)

        assert _refresh_with(client, first).status_code == 401

        assert _row(test_db, other_device).is_active is True
        assert _refresh_with(client, other_device).status_code == 200

    def test_concurrent_refresh_within_grace_keeps_the_session(
        self, client, test_db, test_users
    ):
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")

        # A second tab still holding the old cookie refreshes a moment later.
        late = _refresh_with(client, first)

        assert late.status_code == 200
        assert late.cookies.get("access_token")
        # Its own replacement in the same family; the first call's successor
        # stays live too, since either answer may be the last to arrive.
        replacement = late.cookies.get("refresh_token")
        assert replacement and replacement not in (first, second)
        assert _row(test_db, replacement).family_id == _row(test_db, second).family_id
        assert _row(test_db, second).is_active is True
        assert _refresh_with(client, second).status_code == 200

    def test_lost_refresh_answer_converges_on_a_live_token(
        self, client, test_db, test_users
    ):
        """A refresh whose answer the browser never got (the pod went away
        mid-response) leaves it holding the replaced token. Re-presented in
        the grace period, that token gets a new refresh cookie, and the
        session survives the next refresh well after the grace period.
        Before, the grace answer set no cookie, so the browser kept the
        replaced token and lost the session to reuse detection then."""
        _, first = _login(client)
        # The successor cookie of this rotation never reaches the browser.
        assert _refresh_with(client, first).status_code == 200

        grace = _refresh_with(client, first)

        assert grace.status_code == 200
        held = grace.cookies.get("refresh_token")
        assert held and held != first
        header = next(
            h for h in grace.headers.get_list("set-cookie") if h.startswith("refresh_token=")
        )
        assert "HttpOnly" in header and "Max-Age=0" not in header
        # Minutes later, long past the grace period of the first rotation.
        _age_rotation(test_db, first, refresh_token_service.REFRESH_TOKEN_REUSE_GRACE_SECONDS + 600)

        later = _refresh_with(client, held)

        assert later.status_code == 200, later.text
        assert later.cookies.get("refresh_token")

    def test_next_rotation_retires_the_unused_live_tokens(
        self, client, test_db, test_users
    ):
        """After a grace replacement the family has two live tokens; the
        browser holds one. Once the grace period is over, rotating the one it
        holds retires the other, so the family settles on a single live token
        and the unused one counts as reused when presented later."""
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")
        replacement = _refresh_with(client, first).cookies.get("refresh_token")
        row = _row(test_db, second)
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        test_db.commit()

        third = _refresh_with(client, replacement).cookies.get("refresh_token")

        retired = _row(test_db, second)
        assert retired.is_active is False and retired.rotated_at is not None
        family = _row(test_db, third).family_id
        live = (
            test_db.query(RefreshToken)
            .filter(RefreshToken.family_id == family, RefreshToken.is_active.is_(True))
            .all()
        )
        assert [r.token_hash for r in live] == [hash_token(third)]
        _age_rotation(test_db, second, refresh_token_service.REFRESH_TOKEN_REUSE_GRACE_SECONDS + 5)
        assert _refresh_with(client, second).status_code == 401
        assert _row(test_db, third).is_active is False

    def test_young_live_tokens_survive_a_rotation(self, client, test_db, test_users):
        """A replacement issued moments ago may still be on its way to the
        browser in a concurrent answer, so a rotation leaves it live."""
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")
        replacement = _refresh_with(client, first).cookies.get("refresh_token")

        assert _refresh_with(client, second).status_code == 200

        assert _row(test_db, replacement).is_active is True
        assert _refresh_with(client, replacement).status_code == 200

    def test_logout_after_a_grace_replacement_ends_the_family(
        self, client, test_db, test_users, async_db_on_test_db
    ):
        """A grace replacement leaves the family with two live tokens. Logging
        out with the one the browser holds must end both, and the replaced
        token re-presented within the grace period must not revive it."""
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")
        late = _refresh_with(client, first)
        replacement = late.cookies.get("refresh_token")
        assert _row(test_db, second).is_active is True

        client.cookies.clear()
        client.cookies.set("refresh_token", replacement)
        client.cookies.set("access_token", late.cookies.get("access_token"))
        assert client.post("/api/auth/logout").status_code == 200

        family = _row(test_db, replacement).family_id
        test_db.expire_all()
        live = (
            test_db.query(RefreshToken)
            .filter(RefreshToken.family_id == family, RefreshToken.is_active.is_(True))
            .count()
        )
        assert live == 0
        assert _refresh_with(client, first).status_code == 401
        assert _refresh_with(client, second).status_code == 401

    def test_grace_ends_with_the_family(self, client, test_db, test_users):
        _, first = _login(client)
        second = _refresh_with(client, first).cookies.get("refresh_token")
        # Logout revokes the live token; the rotated one must not revive it.
        row = _row(test_db, second)
        row.is_active = False
        test_db.commit()

        assert _refresh_with(client, first).status_code == 401

    def test_refresh_refuses_a_deactivated_user(self, client, test_db, test_users):
        _, first = _login(client)
        user = test_db.query(User).filter(User.id == "admin-test-id").one()
        user.is_active = False
        test_db.commit()

        resp = _refresh_with(client, first)

        assert resp.status_code == 401
        assert resp.cookies.get("access_token") is None
        assert any(
            c.startswith('refresh_token=""') and "Max-Age=0" in c
            for c in resp.headers.get_list("set-cookie")
        )
        # The token was not rotated for the refused call.
        assert _row(test_db, first).rotated_at is None

    def test_unknown_token_401(self, client, test_db, test_users):
        assert _refresh_with(client, "not-a-real-token").status_code == 401


@pytest.mark.integration
class TestRefreshWithoutDatabase:
    """While PostgreSQL restarts the refresh answers 503 and keeps the
    cookie; it answered 500, and the browser then sent the user to /login."""

    def test_database_error_is_503_and_keeps_the_cookie(
        self, client, test_db, test_users, monkeypatch
    ):
        from sqlalchemy.exc import OperationalError

        _, first = _login(client)

        def database_down(*args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

        monkeypatch.setattr(refresh_token_service, "validate_refresh_token", database_down)

        resp = _refresh_with(client, first)

        assert resp.status_code == 503, resp.text
        assert resp.headers.get("retry-after") == "2"
        assert not any(
            c.startswith("refresh_token=") for c in resp.headers.get_list("set-cookie")
        )
        assert _row(test_db, first).is_active is True
        monkeypatch.undo()
        assert _refresh_with(client, first).status_code == 200

    def test_bad_token_stays_401(self, client, test_db, test_users):
        assert _refresh_with(client, "not-a-real-token").status_code == 401


def _refresh_cookie_max_age(resp):
    header = next(
        h for h in resp.headers.get_list("set-cookie") if h.startswith("refresh_token=")
    )
    attrs = dict(
        part.strip().split("=", 1) for part in header.split(";")[1:] if "=" in part
    )
    return int(attrs["Max-Age"])


@pytest.mark.integration
class TestSessionLifetimeIsAbsolute:
    """Rotation keeps the 7-day limit from the password sign-in; it does not slide."""

    def test_refreshes_do_not_extend_the_session(self, client, test_db, test_users):
        _, first = _login(client)
        login_expiry = _row(test_db, first).expires_at
        assert abs(
            login_expiry - (datetime.now(timezone.utc) + timedelta(days=7))
        ) < timedelta(minutes=1)
        # Six days and 23 hours later: one hour of the session is left.
        row = _row(test_db, first)
        row.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        test_db.commit()
        session_end = row.expires_at

        current = first
        for _ in range(3):
            resp = _refresh_with(client, current)
            assert resp.status_code == 200, resp.text
            current = resp.cookies.get("refresh_token")
            assert _row(test_db, current).expires_at == session_end
            assert 0 < _refresh_cookie_max_age(resp) <= 3600

        # The hour is over: the session ends although it was refreshed.
        for plain in (first, current):
            row = _row(test_db, plain)
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        test_db.commit()

        assert _refresh_with(client, current).status_code == 401


@pytest.mark.integration
class TestTokensStayInCookies:
    def test_login_body_carries_no_tokens(self, client, test_db, test_users):
        resp, _ = _login(client)

        body = resp.json()
        assert "access_token" not in body
        assert "refresh_token" not in body
        assert body["user"]["id"] == "admin-test-id"
        assert body["token_type"] == "bearer"
        assert body["expires_in"] > 0
        assert resp.cookies.get("access_token")

    def test_refresh_body_carries_no_tokens(self, client, test_db, test_users):
        _, first = _login(client)

        body = _refresh_with(client, first).json()

        assert "access_token" not in body
        assert "refresh_token" not in body
        assert body["user"]["id"] == "admin-test-id"

    def test_token_endpoint_returns_bearer_token_without_cookies(
        self, client, test_db, test_users
    ):
        client.cookies.clear()
        resp = client.post("/api/auth/token", json=CONTRIBUTOR_LOGIN)

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["token_type"] == "bearer"
        assert "refresh_token" not in body
        assert body["user"]["id"] == "contributor-test-id"
        assert not resp.cookies
        assert "set-cookie" not in resp.headers

        client.cookies.clear()
        me = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
        )
        assert me.status_code == 200
        assert me.json()["id"] == "contributor-test-id"

    def test_token_endpoint_wrong_password_401(self, client, test_db, test_users):
        resp = client.post(
            "/api/auth/token",
            json={"username": "contributor@test.com", "password": "wrong"},
        )
        assert resp.status_code == 401

    def test_token_endpoint_unverified_email_403(self, client, test_db, test_users):
        user = test_db.query(User).filter(User.id == "contributor-test-id").one()
        user.email_verified = False
        test_db.commit()

        resp = client.post("/api/auth/token", json=CONTRIBUTOR_LOGIN)

        assert resp.status_code == 403


@pytest.mark.integration
class TestTypClaimRequired:
    def _token(self, **claims):
        payload = {
            "sub": "admin@test.com",
            "user_id": "admin-test-id",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            **claims,
        }
        return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

    def test_token_without_typ_is_rejected(self, client, test_db, test_users):
        client.cookies.clear()
        resp = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {self._token()}"}
        )
        assert resp.status_code == 401

    def test_token_with_access_typ_is_accepted(self, client, test_db, test_users):
        client.cookies.clear()
        resp = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {self._token(typ='access')}"},
        )
        assert resp.status_code == 200
