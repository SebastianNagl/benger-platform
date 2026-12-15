"""
Extended tests for health router - covering uncovered branches.

Targets: routers/health.py lines 24, 30, 40-62, 68, 82-94, 117-171, 188-226
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from main import app
from models import User


class TestHealthEndpoints:
    """Test health check endpoints covering all branches."""

    @pytest.fixture
    def client(self):
        return TestClient(app)

    @pytest.fixture
    def mock_superadmin(self):
        return User(
            id="health-admin",
            username="healthadmin",
            email="healthadmin@test.com",
            name="Health Admin",
            hashed_password="hashed",
            is_superadmin=True,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )

    @pytest.fixture
    def mock_user(self):
        return User(
            id="health-user",
            username="healthuser",
            email="healthuser@test.com",
            name="Health User",
            hashed_password="hashed",
            is_superadmin=False,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )

    def test_root_endpoint(self, client):
        """Test root endpoint returns welcome message."""
        response = client.get("/")
        assert response.status_code == status.HTTP_200_OK
        assert "BenGER" in response.json()["message"]

    def test_healthz_endpoint(self, client):
        """Test /healthz kubernetes probe endpoint."""
        response = client.get("/healthz")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["status"] == "healthy"

    @staticmethod
    def _override_db():
        from database import get_async_db

        async def override_async_db():
            mock_db = AsyncMock()
            mock_db.execute = AsyncMock(return_value=Mock())
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db

    def test_health_redis_connected(self, client):
        """Test /health with Redis answering the ping (DB mocked OK)."""
        self._override_db()
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()):
                response = client.get("/health")
            assert response.status_code == status.HTTP_200_OK
            assert response.json()["redis"] == "connected"
        finally:
            app.dependency_overrides.clear()

    def test_health_redis_reconnects_after_first_boot_race(self, client):
        """Redis that came up AFTER the api's import-time connect is retried.

        On a fresh environment the cache singleton's one-shot connect can fail
        (Redis pod not ready yet); once Redis answers the /health ping, the
        shared cache client must be reconnected instead of staying unavailable
        for the pod's lifetime.
        """
        self._override_db()
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()), patch(
                "services.redis_cache.cache"
            ) as mock_cache:
                mock_cache.is_available = False
                response = client.get("/health")
                assert response.status_code == status.HTTP_200_OK
                assert response.json()["redis"] == "connected"
                mock_cache.reconnect.assert_called_once()
        finally:
            app.dependency_overrides.clear()

    def test_health_no_reconnect_while_redis_is_down(self, client):
        """While Redis does not answer, /health does not retry the cache
        client's blocking 5 s connect on every probe."""
        self._override_db()
        try:
            with patch(
                "routers.health._ping_redis",
                new=AsyncMock(side_effect=ConnectionError("refused")),
            ), patch("services.redis_cache.cache") as mock_cache:
                mock_cache.is_available = False
                response = client.get("/health")
                assert response.status_code == status.HTTP_200_OK
                assert response.json()["redis"] == "error"
                mock_cache.reconnect.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_health_redis_ping_error(self, client):
        """A Redis ping error marks /health degraded, still 200: Redis is a
        soft dependency, so a Redis restart does not pull every API replica
        out of the load balancer."""
        self._override_db()
        try:
            with patch(
                "routers.health._ping_redis",
                new=AsyncMock(side_effect=Exception("Connection refused")),
            ):
                response = client.get("/health")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "degraded"
            assert data["redis"] == "error"
        finally:
            app.dependency_overrides.clear()

    def test_health_cors_auth(self, client, mock_user):
        """Test /health/cors-auth endpoint."""
        from auth_module.dependencies import require_user

        def override_require_user():
            return mock_user

        app.dependency_overrides[require_user] = override_require_user
        try:
            response = client.get("/health/cors-auth")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "success"
            assert data["user_id"] == mock_user.id
        finally:
            app.dependency_overrides.clear()

    def test_health_schema_check_success(self, client):
        """Test /health/schema with healthy schema. Endpoint is async since
        the Phase 0 migration — must override get_async_db, not get_db.
        The handler unpacks .scalar() on two of the four queries (statement_
        timeout + application_name) and stuffs them into the JSON body, so
        plain Mock returns trigger a jsonify recursion."""
        from database import get_async_db

        async def override_async_db():
            mock_db = AsyncMock()
            # Sequence returns: two SELECTs return plain Mocks (unused),
            # then statement_timeout and application_name with real values.
            row_with_scalar = Mock()
            row_with_scalar.scalar = Mock(return_value="15000")
            row_app_name = Mock()
            row_app_name.scalar = Mock(return_value="benger-api-async")
            mock_db.execute = AsyncMock(
                side_effect=[Mock(), Mock(), row_with_scalar, row_app_name]
            )
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db
        try:
            response = client.get("/health/schema")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "healthy"
            assert data["schema"] == "validated"
        finally:
            app.dependency_overrides.clear()

    def test_health_schema_check_failure(self, client):
        """Test /health/schema with schema error. See success-case test
        for the get_async_db override rationale."""
        from database import get_async_db

        async def override_async_db():
            mock_db = AsyncMock()
            mock_db.execute = AsyncMock(side_effect=Exception("Missing column"))
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db
        try:
            response = client.get("/health/schema")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "error"
            assert data["schema"] == "invalid"
        finally:
            app.dependency_overrides.clear()

    def test_email_health_check_success(self, client, mock_superadmin):
        """Test /health/email with healthy email service."""
        from auth_module.dependencies import require_superadmin

        def override_require_superadmin():
            return mock_superadmin

        mock_email_service = Mock()
        mock_email_service.mail_enabled = True
        mock_email_service.from_email = "noreply@test.com"
        mock_email_service.from_name = "BenGER"
        mock_email_service.test_connection = AsyncMock(return_value=True)

        with patch("email_service.email_service", mock_email_service):
            app.dependency_overrides[require_superadmin] = override_require_superadmin
            try:
                response = client.get("/health/email")
                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert data["configured"] == True  # noqa: E712
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_with_test_email(self, client, mock_superadmin):
        """Test /health/email with test email sending."""
        from auth_module.dependencies import require_superadmin

        def override_require_superadmin():
            return mock_superadmin

        mock_email_service = Mock()
        mock_email_service.mail_enabled = True
        mock_email_service.from_email = "noreply@test.com"
        mock_email_service.from_name = "BenGER"
        mock_email_service.test_connection = AsyncMock(return_value=True)
        mock_email_service.send_test_email = AsyncMock(return_value=True)

        with patch("email_service.email_service", mock_email_service):
            app.dependency_overrides[require_superadmin] = override_require_superadmin
            try:
                response = client.get("/health/email?test_email=admin@test.com")
                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert data["test_send"]["success"] == True  # noqa: E712
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_unhealthy(self, client, mock_superadmin):
        """Test /health/email with unhealthy email service."""
        from auth_module.dependencies import require_superadmin

        def override_require_superadmin():
            return mock_superadmin

        mock_email_service = Mock()
        mock_email_service.mail_enabled = False
        mock_email_service.from_email = None
        mock_email_service.from_name = None
        mock_email_service.test_connection = AsyncMock(return_value=False)

        with patch("email_service.email_service", mock_email_service):
            app.dependency_overrides[require_superadmin] = override_require_superadmin
            try:
                response = client.get("/health/email")
                assert response.status_code == 503
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_exception(self, client, mock_superadmin):
        """Test /health/email with exception."""
        from auth_module.dependencies import require_superadmin

        def override_require_superadmin():
            return mock_superadmin

        with patch("email_service.email_service", side_effect=Exception("Service unavailable")):
            app.dependency_overrides[require_superadmin] = override_require_superadmin
            try:
                response = client.get("/health/email")
                assert response.status_code == 503
            finally:
                app.dependency_overrides.clear()

    def test_performance_stats(self, client, mock_superadmin):
        """Test /performance/stats endpoint."""
        from auth_module.dependencies import require_superadmin

        def override_require_superadmin():
            return mock_superadmin

        app.dependency_overrides[require_superadmin] = override_require_superadmin
        try:
            response = client.get("/performance/stats")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert "timestamp" in data
            assert "database" in data
            assert "cache" in data
            # The real limiter: its backend, never an error entry.
            assert data["rate_limiting"]["backend"] in ("redis", "memory")
        finally:
            app.dependency_overrides.clear()
