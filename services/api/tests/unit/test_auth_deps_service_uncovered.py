"""
Unit tests for uncovered lines in auth_module/dependencies.py and auth_module/service.py.

dependencies.py targets: require_user branches (lines 52-53, 79-84).

service.py targets: db_user_to_user with organizations (lines 26-36),
  authenticate_user without db (lines 55-62),
  refresh_access_token (lines 139-175), revoke_refresh_token (line 186),
  logout_user (lines 189-194).
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi import HTTPException

from auth_module.models import User


_NOW = datetime.now(timezone.utc)


def _make_user(
    user_id="user-1",
    username="testuser",
    email="test@test.com",
    is_superadmin=False,
    is_active=True,
):
    return User(
        id=user_id,
        username=username,
        email=email,
        name="Test User",
        is_superadmin=is_superadmin,
        is_active=is_active,
        email_verified=True,
        organizations=[],
        created_at=_NOW,
    )


# ---------------------------------------------------------------------------
# dependencies.py - require_user branch coverage (lines 52-53, 79-84)
# ---------------------------------------------------------------------------

class TestRequireUserBranches:
    """Test require_user for branches not covered by existing tests."""

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    def test_no_user_id_in_payload_raises_401(self, mock_verify):
        """Line 52-53: payload has no user_id key."""
        from auth_module.dependencies import require_user_sync

        mock_verify.return_value = {"sub": "someone"}  # no user_id
        request = Mock()
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(request, db)
        assert exc_info.value.status_code == 401
        assert "Invalid authentication credentials" in exc_info.value.detail

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_user_not_found_raises_401(self, mock_get_user, mock_verify):
        """Line 60-66: user not in DB."""
        from auth_module.dependencies import require_user_sync

        mock_verify.return_value = {"user_id": "nonexistent"}
        mock_get_user.return_value = None
        request = Mock()
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(request, db)
        assert exc_info.value.status_code == 401
        assert "User not found" in exc_info.value.detail

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_inactive_user_raises_401(self, mock_get_user, mock_verify):
        """Line 68-74: user found but inactive."""
        from auth_module.dependencies import require_user_sync

        mock_verify.return_value = {"user_id": "user-1"}
        mock_db_user = Mock(is_active=False)
        mock_get_user.return_value = mock_db_user
        request = Mock()
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(request, db)
        assert exc_info.value.status_code == 401
        assert "Inactive user" in exc_info.value.detail

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    def test_unexpected_exception_raises_401(self, mock_verify):
        """Lines 79-84: generic Exception during auth."""
        from auth_module.dependencies import require_user_sync

        mock_verify.side_effect = ValueError("Unexpected error")
        request = Mock()
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(request, db)
        assert exc_info.value.status_code == 401
        assert "Could not validate credentials" in exc_info.value.detail


def _database_down() -> Exception:
    """The error SQLAlchemy raises while PostgreSQL restarts."""
    from sqlalchemy.exc import OperationalError

    return OperationalError(
        "SELECT users.id FROM users", {}, Exception("connection refused")
    )


class TestAuthLookupWithoutDatabase:
    """A database that cannot be reached is a retryable 503, never a 401:
    the browser answers a 401 with a refresh and then the login page, which
    signed students out mid-exam during a PostgreSQL restart."""

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_require_user_answers_503(self, mock_get_user, mock_verify):
        from auth_module.dependencies import AUTH_UNAVAILABLE_DETAIL, require_user_sync

        mock_verify.return_value = {"user_id": "user-1"}
        mock_get_user.side_effect = _database_down()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(Mock(), Mock())
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == AUTH_UNAVAILABLE_DETAIL
        assert exc_info.value.headers == {"Retry-After": "2"}

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_require_user_keeps_401_for_a_bad_token(self, mock_get_user, mock_verify):
        from auth_module.dependencies import require_user_sync

        mock_verify.side_effect = HTTPException(
            status_code=401, detail="Could not validate credentials"
        )

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(Mock(), Mock())
        assert exc_info.value.status_code == 401
        mock_get_user.assert_not_called()

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_pool_timeout_answers_503(self, mock_get_user, mock_verify):
        from sqlalchemy.exc import TimeoutError as PoolTimeoutError

        from auth_module.dependencies import require_user_sync

        mock_verify.return_value = {"user_id": "user-1"}
        mock_get_user.side_effect = PoolTimeoutError("QueuePool limit reached")

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(Mock(), Mock())
        assert exc_info.value.status_code == 503

    @patch("auth_module.dependencies.verify_token_cookie_or_header")
    @patch("auth_module.dependencies.get_user_by_id")
    def test_optional_user_answers_503_not_anonymous(self, mock_get_user, mock_verify):
        from auth_module.dependencies import get_current_user_sync

        mock_verify.return_value = {"user_id": "user-1"}
        mock_get_user.side_effect = _database_down()

        with pytest.raises(HTTPException) as exc_info:
            get_current_user_sync(Mock(), Mock())
        assert exc_info.value.status_code == 503

    @patch("auth_module.dependencies.extract_api_key", return_value="bgr_key")
    @patch("auth_module.dependencies._authenticate_api_key")
    def test_access_key_lookup_answers_503(self, mock_key_auth, _mock_extract):
        from auth_module.dependencies import require_user_sync

        mock_key_auth.side_effect = _database_down()

        with pytest.raises(HTTPException) as exc_info:
            require_user_sync(Mock(), Mock())
        assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# service.py - db_user_to_user with organizations (lines 26-36)
# ---------------------------------------------------------------------------

class TestDbUserToUser:
    """Test db_user_to_user conversion including organization memberships."""

    def test_with_organization_memberships(self):
        from auth_module.service import db_user_to_user

        mock_org = Mock()
        mock_org.name = "Test Org"

        mock_membership = Mock()
        mock_membership.organization_id = "org-1"
        mock_membership.organization = mock_org
        mock_membership.role = Mock(value="ORG_ADMIN")

        db_user = Mock()
        db_user.id = "user-1"
        db_user.username = "testuser"
        db_user.email = "test@test.com"
        db_user.name = "Test User"
        db_user.is_superadmin = False
        db_user.is_active = True
        db_user.email_verified = True
        db_user.created_at = _NOW
        db_user.organization_memberships = [mock_membership]

        user = db_user_to_user(db_user)

        assert isinstance(user, User)
        assert user.organizations != None  # noqa: E711
        assert len(user.organizations) == 1
        assert user.organizations[0]["id"] == "org-1"
        assert user.organizations[0]["name"] == "Test Org"
        assert user.organizations[0]["role"] == "ORG_ADMIN"

    def test_without_organization_memberships(self):
        from auth_module.service import db_user_to_user

        db_user = Mock()
        db_user.id = "user-2"
        db_user.username = "testuser2"
        db_user.email = "test2@test.com"
        db_user.name = "Test User 2"
        db_user.is_superadmin = False
        db_user.is_active = True
        db_user.email_verified = True
        db_user.created_at = _NOW
        db_user.organization_memberships = []

        user = db_user_to_user(db_user)
        assert user.organizations == None  # empty list becomes None  # noqa: E711

    def test_without_memberships_attribute(self):
        from auth_module.service import db_user_to_user

        db_user = Mock(spec=["id", "username", "email", "name", "is_superadmin", "is_active", "email_verified", "created_at"])
        db_user.id = "user-3"
        db_user.username = "testuser3"
        db_user.email = "test3@test.com"
        db_user.name = "Test User 3"
        db_user.is_superadmin = False
        db_user.is_active = True
        db_user.email_verified = True
        db_user.created_at = _NOW

        user = db_user_to_user(db_user)
        assert user.organizations == None  # noqa: E711

    def test_membership_with_no_organization(self):
        from auth_module.service import db_user_to_user

        mock_membership = Mock()
        mock_membership.organization_id = "org-2"
        mock_membership.organization = None
        mock_membership.role = Mock(value="ANNOTATOR")

        db_user = Mock()
        db_user.id = "user-4"
        db_user.username = "testuser4"
        db_user.email = "test4@test.com"
        db_user.name = "Test User 4"
        db_user.is_superadmin = False
        db_user.is_active = True
        db_user.email_verified = True
        db_user.created_at = _NOW
        db_user.organization_memberships = [mock_membership]

        user = db_user_to_user(db_user)
        assert user.organizations[0]["name"] is None

    def test_membership_with_no_role(self):
        from auth_module.service import db_user_to_user

        mock_membership = Mock()
        mock_membership.organization_id = "org-3"
        mock_membership.organization = Mock(name="Org3")
        mock_membership.role = None

        db_user = Mock()
        db_user.id = "user-5"
        db_user.username = "testuser5"
        db_user.email = "test5@test.com"
        db_user.name = "Test User 5"
        db_user.is_superadmin = False
        db_user.is_active = True
        db_user.email_verified = True
        db_user.created_at = _NOW
        db_user.organization_memberships = [mock_membership]

        user = db_user_to_user(db_user)
        assert user.organizations[0]["role"] is None


# ---------------------------------------------------------------------------
# service.py - authenticate_user without db (lines 55-62)
# ---------------------------------------------------------------------------

class TestAuthenticateUserNoDb:
    """Test authenticate_user when db is None (backward compat path)."""

    @patch("auth_module.service.db_authenticate_user")
    @patch("database.SessionLocal")
    def test_no_db_creates_session(self, mock_session_class, mock_db_auth):
        from auth_module.service import authenticate_user

        mock_db_user = Mock()
        mock_db_user.id = "user-1"
        mock_db_user.username = "testuser"
        mock_db_user.email = "test@test.com"
        mock_db_user.name = "Test User"
        mock_db_user.is_superadmin = False
        mock_db_user.is_active = True
        mock_db_user.email_verified = True
        mock_db_user.created_at = _NOW
        mock_db_user.organization_memberships = []

        mock_db_auth.return_value = mock_db_user
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session

        # db=None triggers the backward compat path
        result = authenticate_user("testuser", "password", db=None)

        assert result is not None
        assert result.username == "testuser"
        mock_session.close.assert_called_once()

    @patch("auth_module.service.db_authenticate_user")
    @patch("database.SessionLocal")
    def test_no_db_user_not_found(self, mock_session_class, mock_db_auth):
        from auth_module.service import authenticate_user

        mock_db_auth.return_value = None
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session

        result = authenticate_user("testuser", "wrongpw", db=None)

        assert result is None
        mock_session.close.assert_called_once()


# ---------------------------------------------------------------------------
# service.py - refresh_access_token (lines 139-175)
# ---------------------------------------------------------------------------

class TestRefreshAccessToken:
    """Test refresh_access_token function."""

    @patch("auth_module.service.refresh_token_service")
    def test_invalid_refresh_token(self, mock_rts):
        from auth_module.service import refresh_access_token

        mock_rts.validate_refresh_token.return_value = None
        # Not a token replaced moments ago by a concurrent refresh either.
        mock_rts.resolve_rotated_refresh_token.return_value = None
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            refresh_access_token("bad-token", db)
        assert exc_info.value.status_code == 401
        assert "Invalid refresh token" in exc_info.value.detail

    @patch("auth_module.service.refresh_token_service")
    @patch("auth_module.user_service.get_user_by_id")
    def test_user_not_found(self, mock_get_user, mock_rts):
        from auth_module.service import refresh_access_token

        mock_rt = Mock(user_id="user-1")
        mock_rts.validate_refresh_token.return_value = mock_rt
        mock_get_user.return_value = None
        db = Mock()

        with pytest.raises(HTTPException) as exc_info:
            refresh_access_token("valid-token", db)
        assert exc_info.value.status_code == 401
        assert "User not found" in exc_info.value.detail

    @patch("auth_module.service.refresh_token_service")
    @patch("auth_module.user_service.get_user_by_id")
    @patch("auth_module.service.create_tokens_with_refresh")
    def test_success(self, mock_create_tokens, mock_get_user, mock_rts):
        from auth_module.service import refresh_access_token

        mock_rt = Mock(user_id="user-1")
        mock_rts.validate_refresh_token.return_value = mock_rt

        mock_db_user = Mock()
        mock_db_user.id = "user-1"
        mock_db_user.username = "testuser"
        mock_db_user.email = "test@test.com"
        mock_db_user.name = "Test"
        mock_db_user.is_superadmin = False
        mock_db_user.is_active = True
        mock_db_user.email_verified = True
        mock_db_user.created_at = _NOW
        mock_db_user.organization_memberships = []
        mock_get_user.return_value = mock_db_user

        successor_row = Mock(expires_at=_NOW)
        mock_rts.rotate_refresh_token.return_value = ("successor-token", successor_row)
        access_only = Mock()
        mock_create_tokens.return_value = access_only

        db = Mock()
        result = refresh_access_token("valid-token", db, user_agent="agent", ip_address="1.2.3.4")

        # The access token comes with the rotated refresh token.
        assert result == access_only.model_copy.return_value
        access_only.model_copy.assert_called_once_with(
            update={"refresh_token": "successor-token", "refresh_token_expires_at": _NOW}
        )
        mock_rts.rotate_refresh_token.assert_called_once_with(
            db, "valid-token", user_agent="agent", ip_address="1.2.3.4"
        )
        mock_create_tokens.assert_called_once()


    @patch("auth_module.service.refresh_token_service")
    @patch("auth_module.user_service.get_user_by_id")
    @patch("auth_module.service.create_tokens_with_refresh")
    def test_grace_presentation_gets_a_replacement_refresh_token(
        self, mock_create_tokens, mock_get_user, mock_rts
    ):
        """A token rotated moments ago (the browser missed the answer that
        carried the successor) gets a replacement refresh token, not a bare
        access token."""
        from auth_module.service import refresh_access_token

        rotated_row = Mock(user_id="user-1")
        mock_rts.validate_refresh_token.return_value = None
        mock_rts.resolve_rotated_refresh_token.return_value = rotated_row
        mock_get_user.return_value = Mock(is_active=True)
        replacement_row = Mock(expires_at=_NOW)
        mock_rts.issue_grace_replacement.return_value = ("replacement", replacement_row)
        access_only = Mock()
        mock_create_tokens.return_value = access_only

        db = Mock()
        with patch("auth_module.service.forbid_service_account"), patch(
            "auth_module.service.db_user_to_user"
        ):
            refresh_access_token("rotated-token", db, user_agent="agent", ip_address="1.2.3.4")

        mock_rts.rotate_refresh_token.assert_not_called()
        mock_rts.issue_grace_replacement.assert_called_once_with(
            db, rotated_row, user_agent="agent", ip_address="1.2.3.4"
        )
        access_only.model_copy.assert_called_once_with(
            update={"refresh_token": "replacement", "refresh_token_expires_at": _NOW}
        )

    @patch("auth_module.service.refresh_token_service")
    @patch("auth_module.user_service.get_user_by_id")
    @patch("auth_module.service.create_tokens_with_refresh")
    def test_lost_rotation_race_gets_a_replacement(
        self, mock_create_tokens, mock_get_user, mock_rts
    ):
        from auth_module.service import refresh_access_token

        row = Mock(user_id="user-1")
        mock_rts.validate_refresh_token.return_value = row
        mock_rts.rotate_refresh_token.return_value = None
        mock_rts.resolve_rotated_refresh_token.return_value = row
        mock_get_user.return_value = Mock(is_active=True)
        mock_rts.issue_grace_replacement.return_value = ("replacement", Mock(expires_at=_NOW))
        access_only = Mock()
        mock_create_tokens.return_value = access_only

        db = Mock()
        with patch("auth_module.service.forbid_service_account"), patch(
            "auth_module.service.db_user_to_user"
        ):
            refresh_access_token("valid-token", db)

        mock_rts.issue_grace_replacement.assert_called_once_with(
            db, row, user_agent=None, ip_address=None
        )
        assert access_only.model_copy.call_args.kwargs["update"]["refresh_token"] == "replacement"


# ---------------------------------------------------------------------------
# service.py - revoke_refresh_token (line 186)
# ---------------------------------------------------------------------------

class TestRevokeRefreshToken:
    """Test revoke_refresh_token function."""

    @patch("auth_module.service.refresh_token_service")
    def test_revoke_success(self, mock_rts):
        from auth_module.service import revoke_refresh_token

        mock_rts.revoke_refresh_token.return_value = True
        db = Mock()

        result = revoke_refresh_token("some-token", db)
        assert result is True
        mock_rts.revoke_refresh_token.assert_called_once_with(db, "some-token")

    @patch("auth_module.service.refresh_token_service")
    def test_revoke_failure(self, mock_rts):
        from auth_module.service import revoke_refresh_token

        mock_rts.revoke_refresh_token.return_value = False
        db = Mock()

        result = revoke_refresh_token("invalid-token", db)
        assert result is False


# ---------------------------------------------------------------------------
# service.py - logout_user (lines 189-194)
# ---------------------------------------------------------------------------

class TestLogoutUser:
    """Test logout_user function."""

    @patch("auth_module.service.revoke_refresh_token")
    def test_logout_with_refresh_token(self, mock_revoke):
        from auth_module.service import logout_user

        mock_revoke.return_value = True
        request = Mock()
        request.cookies = {"refresh_token": "some-refresh-token"}
        db = Mock()

        result = logout_user(request, db)
        assert result is True
        mock_revoke.assert_called_once_with("some-refresh-token", db)

    def test_logout_without_refresh_token(self):
        from auth_module.service import logout_user

        request = Mock()
        request.cookies = {}
        db = Mock()

        result = logout_user(request, db)
        assert result is True
