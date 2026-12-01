"""The session cookie helpers every login path shares.

``auth_module.auth_cookies`` writes the token cookies for the password login,
the token refresh, the logouts and the overlays that open or end a session
(the LMS launch). One Secure rule covers all of them: always in production,
and on any https request.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app.core.config import get_settings
from auth_module.auth_cookies import (
    clear_session_cookies,
    cookie_secure,
    request_is_https,
    set_session_cookies,
)
from auth_module.config import ACCESS_TOKEN_EXPIRE_MINUTES, REFRESH_TOKEN_EXPIRE_DAYS
from auth_module.session_origin import (
    SESSION_ORIGIN_COOKIE,
    clear_session_origin,
    set_session_origin,
)


@pytest.fixture(autouse=True)
def development(monkeypatch):
    monkeypatch.setattr(get_settings(), "environment", "development")
    monkeypatch.setattr(get_settings(), "legacy_cookie_domain", None)


def _request(proto=None, scheme="http"):
    headers = {"x-forwarded-proto": proto} if proto else {}
    return SimpleNamespace(headers=headers, url=SimpleNamespace(scheme=scheme))


def _cookies(response):
    return response.headers.getlist("set-cookie")


def _named(response, name):
    [header] = [c for c in _cookies(response) if c.startswith(f"{name}=")]
    return header


# --- the Secure rule -----------------------------------------------------------


def test_plain_http_development_is_not_secure():
    assert cookie_secure(None) is False
    assert cookie_secure(_request()) is False


def test_production_is_always_secure(monkeypatch):
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert cookie_secure(None) is True
    assert cookie_secure(_request()) is True


@pytest.mark.parametrize(
    "request_",
    [
        _request(proto="https"),
        _request(proto="HTTPS, http"),
        _request(scheme="https"),
    ],
)
def test_an_https_request_is_secure(request_):
    assert request_is_https(request_) is True
    assert cookie_secure(request_) is True


def test_the_proxy_header_wins_over_the_url_scheme():
    # TLS ends at the reverse proxy; the api itself is reached over http.
    assert request_is_https(_request(proto="http", scheme="https")) is False


def test_a_mock_request_without_proto_is_not_https():
    request = Mock()
    request.headers = {}
    assert request_is_https(request) is False


# --- set and clear -------------------------------------------------------------


def test_set_session_cookies_writes_both_token_cookies():
    response = Response()
    set_session_cookies(response, SimpleNamespace(access_token="a", refresh_token="r"))
    access = _named(response, "access_token")
    refresh = _named(response, "refresh_token")
    assert f"Max-Age={ACCESS_TOKEN_EXPIRE_MINUTES * 60}" in access
    assert f"Max-Age={REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60}" in refresh
    for header in (access, refresh):
        assert "HttpOnly" in header
        assert "Path=/" in header
        assert "SameSite=lax" in header
        assert "Secure" not in header
        assert "Domain=" not in header


def test_set_session_cookies_takes_the_refresh_lifetime_and_the_rule():
    response = Response()
    set_session_cookies(
        response,
        SimpleNamespace(access_token="a", refresh_token="r"),
        _request(proto="https"),
        refresh_max_age=120,
    )
    assert "Max-Age=120" in _named(response, "refresh_token")
    assert all("Secure" in c for c in _cookies(response))


def test_set_session_cookies_without_a_refresh_token():
    response = Response()
    set_session_cookies(response, SimpleNamespace(access_token="a", refresh_token=None))
    assert [c.split("=", 1)[0] for c in _cookies(response)] == ["access_token"]


def test_clear_session_cookies_drops_tokens_and_marker():
    response = Response()
    clear_session_cookies(response, _request(proto="https"))
    cookies = _cookies(response)
    assert {c.split("=", 1)[0] for c in cookies} == {
        "access_token",
        "refresh_token",
        SESSION_ORIGIN_COOKIE,
    }
    assert all("Max-Age=0" in c and "Secure" in c for c in cookies)
    assert "HttpOnly" in _named(response, "access_token")
    assert "HttpOnly" not in _named(response, SESSION_ORIGIN_COOKIE)


def test_session_origin_marker_round_trip():
    response = Response()
    set_session_origin(response, "lti", _request(scheme="https"))
    marker = _named(response, SESSION_ORIGIN_COOKIE)
    assert marker.startswith(f"{SESSION_ORIGIN_COOKIE}=lti;")
    assert "HttpOnly" not in marker
    assert "Secure" in marker
    assert f"Max-Age={REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60}" in marker

    response = Response()
    clear_session_origin(response, _request(scheme="https"))
    marker = _named(response, SESSION_ORIGIN_COOKIE)
    assert "Max-Age=0" in marker and "Secure" in marker


# --- the login uses the rule -----------------------------------------------------


def test_login_behind_tls_sets_secure_cookies():
    from main import app
    from models import User

    user = User(
        id="test-user",
        username="test",
        email="test@example.com",
        name="Test",
        hashed_password="x",
        is_superadmin=False,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    tokens = Mock(access_token="a", refresh_token="r", token_type="bearer", expires_in=1800, user=user)
    with patch("routers.auth.session.authenticate_user", return_value=user), patch(
        "routers.auth.session.create_tokens_with_refresh", return_value=tokens
    ), patch("extensions.after_user_login"):
        client = TestClient(app)
        plain = client.post("/api/auth/login", json={"username": "test", "password": "pw"})
        tls = client.post(
            "/api/auth/login",
            json={"username": "test", "password": "pw"},
            headers={"X-Forwarded-Proto": "https"},
        )
    assert plain.status_code == tls.status_code == 200
    assert not any("Secure" in c for c in plain.headers.get_list("set-cookie"))
    tls_cookies = tls.headers.get_list("set-cookie")
    assert tls_cookies and all("Secure" in c for c in tls_cookies)
