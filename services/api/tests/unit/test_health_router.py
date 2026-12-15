"""
Comprehensive tests for the health router endpoints.
Tests the current router architecture for health check endpoints.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from main import app
from models import User


class TestHealthRouter:
    """Test health router endpoints"""

    @pytest.fixture
    def client(self):
        """Create test client"""
        return TestClient(app)

    @pytest.fixture
    def mock_superadmin_user(self):
        """Create mock superadmin user"""
        return User(
            id="admin-user-123",
            username="admin",
            email="admin@example.com",
            name="Admin User",
            is_superadmin=True,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )

    def test_root_endpoint(self, client):
        """Test root endpoint at /"""
        response = client.get("/")

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert "message" in data
        assert "Willkommen bei der BenGER API" in data["message"]

    def test_healthz_endpoint(self, client):
        """Test Kubernetes health check at /healthz"""
        response = client.get("/healthz")

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["status"] == "healthy"
        assert "timestamp" in data

    @staticmethod
    def _override_db(execute=None):
        """Override get_async_db with a mock session; returns the session."""
        from database import get_async_db
        from main import app

        mock_db = AsyncMock()
        mock_db.execute = execute or AsyncMock(return_value=Mock())

        async def override_async_db():
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db
        return mock_db

    def test_health_endpoint(self, client):
        """/health happy path: Postgres and Redis up -> 200 healthy, and only
        the readiness fields (no worker or storage check)."""
        from main import app

        self._override_db()
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()):
                response = client.get("/health")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "healthy"
            assert data["redis"] == "connected"
            assert data["database"] == "connected"
            assert "timestamp" in data
            assert "celery_workers" not in data
            assert "storage" not in data
        finally:
            app.dependency_overrides.clear()

    def test_health_never_pings_workers_or_storage(self, client):
        """The probe path must not broadcast to the workers (inspect ping
        waits out its full timeout) or read object storage."""
        from main import app

        self._override_db()
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()), patch(
                "celery_client.get_celery_app"
            ) as mock_get_app, patch(
                "routers.health._storage_free_bytes", new=AsyncMock()
            ) as mock_free:
                response = client.get("/health")

            assert response.status_code == status.HTTP_200_OK
            mock_get_app.assert_not_called()
            mock_free.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_health_releases_db_session_after_select(self, client):
        """The session goes back to the pool right after SELECT 1, before the
        Redis check, so no connection sits idle in a transaction."""
        from main import app

        mock_db = self._override_db()
        order = []
        mock_db.execute.side_effect = lambda *a, **k: order.append("select")
        mock_db.close.side_effect = lambda: order.append("close")

        async def _ping():
            order.append("redis")

        try:
            with patch("routers.health._ping_redis", new=_ping):
                response = client.get("/health")
            assert response.status_code == status.HTTP_200_OK
            assert order[:3] == ["select", "close", "redis"]
        finally:
            app.dependency_overrides.clear()

    def test_health_endpoint_503_on_db_failure(self, client):
        """If Postgres is down, /health must return 503 so K8s pulls the pod
        from the load balancer."""
        from main import app

        mock_db = self._override_db(AsyncMock(side_effect=Exception("DB unreachable")))
        try:
            response = client.get("/health")
            assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            data = response.json()
            assert data["status"] == "unhealthy"
            assert data["database"] == "error"
            mock_db.close.assert_awaited()
        finally:
            app.dependency_overrides.clear()

    def test_health_redis_down_is_degraded_not_503(self, client):
        """Redis is soft: a Redis restart must not pull every API replica out
        of the load balancer. 200 + degraded, redis=error."""
        from main import app

        self._override_db()
        try:
            with patch(
                "routers.health._ping_redis",
                new=AsyncMock(side_effect=ConnectionError("refused")),
            ):
                response = client.get("/health")
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "degraded"
            assert data["redis"] == "error"
            assert data["database"] == "connected"
        finally:
            app.dependency_overrides.clear()

    def test_health_redis_ping_is_bounded(self, client):
        """A Redis that accepts the connection but never answers costs the
        check about a second, not the cache client's 5 s socket timeout."""
        import socket
        import threading
        import time

        from main import app

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        accepted = []
        threading.Thread(
            target=lambda: accepted.append(server.accept()), daemon=True
        ).start()

        self._override_db()
        try:
            with patch("services.redis_cache.REDIS_URI", f"redis://127.0.0.1:{port}/0"):
                started = time.monotonic()
                response = client.get("/health")
                elapsed = time.monotonic() - started
            assert response.status_code == status.HTTP_200_OK
            assert response.json()["redis"] == "error"
            assert elapsed < 2.0
        finally:
            app.dependency_overrides.clear()
            server.close()

    @pytest.mark.parametrize("path", ["/health", "/healthz"])
    def test_probe_routes_never_touch_celery_control_and_stay_fast(self, client, path):
        """Guard for the probe routes (readiness, liveness, Compose, Traefik):
        they must never reach the Celery control API, whose inspect ping is a
        broadcast to every worker that waits out its full timeout, and must
        answer well under a second. Any use of the control API raises here, so
        putting a worker ping back on a probe path fails this test; calls are
        also recorded, since a route may swallow the error and still answer."""
        import time

        from celery.app.control import Control

        from main import app

        calls = []

        def _forbidden(*args, **kwargs):
            calls.append(args)
            raise AssertionError("probe route used the Celery control API")

        self._override_db()
        try:
            with patch("celery_client.get_celery_app", side_effect=_forbidden), patch.object(
                Control, "inspect", _forbidden
            ), patch.object(Control, "broadcast", _forbidden), patch(
                # create=True: the guard does not depend on this helper's name.
                "routers.health._ping_redis", new=AsyncMock(), create=True
            ):
                started = time.monotonic()
                response = client.get(path)
                elapsed = time.monotonic() - started

            assert calls == [], f"{path} used the Celery control API"
            assert response.status_code == status.HTTP_200_OK
            assert elapsed < 1.0, f"{path} took {elapsed:.2f}s"
        finally:
            app.dependency_overrides.clear()

    def test_health_deep_requires_superadmin(self, client):
        """The deep check broadcasts to every worker: never anonymous."""
        response = client.get("/health/deep")
        assert response.status_code in [401, 403]

    def test_health_deep_reports_workers(self, client, mock_superadmin_user):
        from main import app
        from routers.health import require_superadmin

        self._override_db()
        app.dependency_overrides[require_superadmin] = lambda: mock_superadmin_user
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()), patch(
                "celery_client.get_celery_app"
            ) as mock_get_app, patch(
                "routers.health._storage_free_bytes", new=AsyncMock(return_value=None)
            ):
                mock_get_app.return_value.control.inspect.return_value.ping.return_value = {
                    "celery@worker1": {"ok": "pong"},
                }
                response = client.get("/health/deep")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "healthy"
            assert data["redis"] == "connected"
            assert data["database"] == "connected"
            assert "reachable" in data["celery_workers"]
        finally:
            app.dependency_overrides.clear()

    def test_health_deep_degraded_on_no_workers(self, client, mock_superadmin_user):
        """Celery being unreachable -> 200 + 'degraded' (not 503)."""
        from main import app
        from routers.health import require_superadmin

        self._override_db()
        app.dependency_overrides[require_superadmin] = lambda: mock_superadmin_user
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()), patch(
                "celery_client.get_celery_app"
            ) as mock_get_app, patch(
                "routers.health._storage_free_bytes", new=AsyncMock(return_value=None)
            ):
                mock_get_app.return_value.control.inspect.return_value.ping.return_value = None
                response = client.get("/health/deep")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "degraded"
            assert data["celery_workers"] == "no_workers_responding"
        finally:
            app.dependency_overrides.clear()

    def test_health_deep_503_on_db_failure(self, client, mock_superadmin_user):
        from main import app
        from routers.health import require_superadmin

        self._override_db(AsyncMock(side_effect=Exception("DB unreachable")))
        app.dependency_overrides[require_superadmin] = lambda: mock_superadmin_user
        try:
            with patch("celery_client.get_celery_app") as mock_get_app:
                response = client.get("/health/deep")
            assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            assert response.json()["database"] == "error"
            mock_get_app.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_cors_auth_test_endpoint(self, client, mock_superadmin_user):
        """Test CORS and auth test endpoint at /health/cors-auth"""
        from main import app
        from routers.health import require_user

        def override_require_user():
            return mock_superadmin_user

        app.dependency_overrides[require_user] = override_require_user

        try:
            headers = {"origin": "http://localhost:3000", "user-agent": "Mozilla/5.0 Test Browser"}

            response = client.get("/health/cors-auth", headers=headers)

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["status"] == "success"
            assert "CORS and authentication working correctly" in data["message"]
            assert data["user_id"] == mock_superadmin_user.id
            assert data["user_username"] == mock_superadmin_user.username
            assert "timestamp" in data
        finally:
            app.dependency_overrides.clear()

    def test_cors_auth_test_requires_authentication(self, client):
        """Test CORS auth test requires authentication"""
        response = client.get("/health/cors-auth")
        # Should require authentication
        assert response.status_code in [401, 403]

    def test_schema_health_check_success(self, client):
        """Test schema health check at /health/schema with healthy database.

        /health/schema was converted to async (Phase 0); the dep is
        get_async_db now, not get_db. The previous override silently
        no-op'd and the test reached for the real async engine via the
        test client, which intermittently trips
        "Event loop is closed" on asyncpg's terminate path and flips
        status to "error". Same fix as the companion
        test_schema_health_check_database_error.
        """
        from database import get_async_db
        from main import app

        async def override_async_db():
            mock_db = AsyncMock()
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
            assert "timestamp" in data
        finally:
            app.dependency_overrides.clear()

    def test_schema_health_check_database_error(self, client):
        """Test schema health check with database error.

        /health/schema was converted to async in the Phase 0 async-DB
        foundation PR (2026-05-19); the dependency is get_async_db now,
        not get_db. The pre-existing test override of get_db silently
        did nothing — the real test DB ran the queries and returned 200.
        """
        from database import get_async_db
        from main import app

        async def override_async_db():
            mock_db = AsyncMock()
            mock_db.execute = AsyncMock(side_effect=Exception("Database connection failed"))
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db

        try:
            response = client.get("/health/schema")

            assert response.status_code == status.HTTP_200_OK  # Should not crash
            data = response.json()
            assert data["status"] == "error"
            assert data["schema"] == "invalid"
            assert "error" in data
            assert "Database connection failed" in data["error"]
        finally:
            app.dependency_overrides.clear()

    def test_email_health_check_success_as_superadmin(self, client, mock_superadmin_user):
        """Test email health check as superadmin at /health/email"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        with patch("email_service.email_service") as mock_email_service:
            # Mock email service configuration
            mock_email_service.mail_enabled = True
            mock_email_service.from_email = "noreply@test.com"
            mock_email_service.from_name = "Test"
            mock_email_service.test_connection = AsyncMock(return_value=True)

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                response = client.get("/health/email")

                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert data["status"] == "healthy"
                assert data["configured"] == True  # noqa: E712
                assert data["service"] == "sendgrid"
                assert data["connection"]["success"] == True  # noqa: E712
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_with_test_email(self, client, mock_superadmin_user):
        """Test email health check with test email sending"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        with patch("email_service.email_service") as mock_email_service:
            # Mock email service with proper attributes
            mock_email_service.mail_enabled = True
            mock_email_service.from_email = "test@example.com"
            mock_email_service.from_name = "Test Sender"
            mock_email_service.test_connection = AsyncMock(return_value=True)
            mock_email_service.send_test_email = AsyncMock(return_value=True)

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                params = {"test_email": "test@example.com"}
                response = client.get("/health/email", params=params)

                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert data["status"] == "healthy"
                assert data["test_send"]["success"] == True  # noqa: E712
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_connection_failure(self, client, mock_superadmin_user):
        """Test email health check with connection failure"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        with patch("email_service.email_service") as mock_email_service:
            # Mock email service configuration
            mock_email_service.mail_enabled = True
            mock_email_service.from_email = "noreply@test.com"
            mock_email_service.from_name = "Test"
            mock_email_service.test_connection = AsyncMock(
                side_effect=Exception("Connection timeout")
            )

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                response = client.get("/health/email")

                # Should return 503 for unhealthy service
                assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
                data = response.json()
                assert data["status"] == "unhealthy"
                assert data["connection"]["success"] == False  # noqa: E712
                assert "Connection timeout" in data["connection"]["error"]
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_not_configured(self, client, mock_superadmin_user):
        """Test email health check when email service is not configured"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        with patch("email_service.email_service") as mock_email_service:
            # Mock email service not configured
            # Mock email service configuration as disabled
            mock_email_service.mail_enabled = False
            mock_email_service.from_email = ""
            mock_email_service.from_name = ""
            mock_email_service.test_connection = AsyncMock(return_value=False)

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                response = client.get("/health/email")

                assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
                data = response.json()
                assert data["status"] == "unhealthy"
                assert data["configured"] == False  # noqa: E712
            finally:
                app.dependency_overrides.clear()

    def test_email_health_check_requires_superadmin(self, client):
        """Test email health check requires superadmin role"""
        response = client.get("/health/email")
        # Should require superadmin authentication
        assert response.status_code in [401, 403]

    def test_email_health_check_service_error(self, client, mock_superadmin_user):
        """Test email health check with service initialization error"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        app.dependency_overrides[require_superadmin] = override_require_superadmin

        try:
            # Mock the specific import of email_service module
            import_orig = __builtins__['__import__']

            def mock_import(name, *args, **kwargs):
                if name == 'email_service':
                    raise ImportError("email_service not available")
                return import_orig(name, *args, **kwargs)

            with patch('builtins.__import__', side_effect=mock_import):
                response = client.get("/health/email")

                assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
                data = response.json()
                assert data["status"] == "error"
        finally:
            app.dependency_overrides.clear()

    def test_performance_stats_success_as_superadmin(self, client, mock_superadmin_user):
        """Test performance stats endpoint as superadmin at /performance/stats"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        # Create a mock module for database_optimization
        mock_db_module = Mock()
        mock_db_module.get_query_performance_stats.return_value = {
            "avg_query_time": 15.2,
            "slow_queries": 3,
            "total_queries": 150,
        }

        with patch.dict('sys.modules', {'database_optimization': mock_db_module}), patch(
            "redis_cache.get_cache_performance_stats"
        ) as mock_cache_stats, patch("services.rate_limiter.rate_limiter") as mock_rate_limiter:
            mock_cache_stats.return_value = {
                "hit_rate": 0.85,
                "memory_usage": "128MB",
                "connected_clients": 5,
            }

            mock_rate_limiter.redis_client = Mock()

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                response = client.get("/performance/stats")

                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert "timestamp" in data
                assert "database" in data
                assert "cache" in data
                assert "rate_limiting" in data
                assert data["database"]["avg_query_time"] == 15.2
                assert data["cache"]["hit_rate"] == 0.85
                assert data["rate_limiting"]["backend"] == "redis"
                assert data["rate_limiting"]["bearer_token_rpm"] == 1200
                assert data["rate_limiting"]["upload_urls_per_day"] == 200
                assert data["rate_limiting"]["max_active_runs_per_user"] == 50
            finally:
                app.dependency_overrides.clear()

    def test_performance_stats_partial_service_failure(self, client, mock_superadmin_user):
        """Test performance stats with some service failures"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        # Create a mock module for database_optimization
        mock_db_module = Mock()
        mock_db_module.get_query_performance_stats.return_value = {"avg_query_time": 10.5}

        with patch.dict('sys.modules', {'database_optimization': mock_db_module}), patch(
            "redis_cache.get_cache_performance_stats"
        ) as mock_cache_stats, patch("services.rate_limiter.rate_limiter") as mock_rate_limiter:
            # Mock cache stats failure
            mock_cache_stats.side_effect = Exception("Redis connection failed")

            # Rate limiter on its memory fallback
            mock_rate_limiter.redis_client = None

            app.dependency_overrides[require_superadmin] = override_require_superadmin

            try:
                response = client.get("/performance/stats")

                assert response.status_code == status.HTTP_200_OK
                data = response.json()
                assert data["database"]["avg_query_time"] == 10.5
                assert "error" in data["cache"]
                assert "Redis connection failed" in data["cache"]["error"]
                assert data["rate_limiting"]["backend"] == "memory"
            finally:
                app.dependency_overrides.clear()

    def test_performance_stats_complete_service_failure(self, client, mock_superadmin_user):
        """Test performance stats with complete service failure"""
        from main import app
        from routers.health import require_superadmin

        def override_require_superadmin():
            return mock_superadmin_user

        app.dependency_overrides[require_superadmin] = override_require_superadmin

        try:
            # Mock import errors for all services
            import_orig = __builtins__['__import__']

            def mock_import(name, *args, **kwargs):
                if name in ['services.rate_limiter', 'database_optimization', 'redis_cache']:
                    raise ImportError("Services not available")
                return import_orig(name, *args, **kwargs)

            with patch("builtins.__import__", side_effect=mock_import):
                response = client.get("/performance/stats")

                assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        finally:
            app.dependency_overrides.clear()

    def test_performance_stats_requires_superadmin(self, client):
        """Test performance stats requires superadmin role"""
        response = client.get("/performance/stats")
        # Should require superadmin authentication
        assert response.status_code in [401, 403]


@pytest.mark.integration
class TestHealthRouterIntegration:
    """Integration tests for health router"""

    @pytest.fixture
    def client(self):
        return TestClient(app)

    def test_basic_health_endpoints_always_available(self, client):
        """Test basic health endpoints are always available without dependencies.

        /health was hoisted out of this loop after it gained an async-DB
        dependency (Phase 0 migration). The connection-pool-vs-event-loop
        interaction in pytest-asyncio means a hot-from-an-earlier-test
        async pool occasionally hits "Event loop is closed" on
        do_terminate, returning 503 to the next test. The dep-free
        endpoints below have no such risk; /health is covered by the
        explicit-override tests above (test_health_endpoint and friends).
        """
        endpoints = ["/", "/healthz"]

        for endpoint in endpoints:
            response = client.get(endpoint)
            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert "status" in data or "message" in data

    # test_health_endpoints_handle_missing_dependencies removed:
    # Accepted every status code including 500/503, testing nothing meaningful.

    def test_health_endpoints_return_proper_content_types(self, client):
        """Test health endpoints return JSON responses"""
        endpoints = ["/", "/healthz", "/health", "/health/schema"]

        for endpoint in endpoints:
            response = client.get(endpoint)
            if response.status_code == 200:
                assert response.headers.get("content-type", "").startswith("application/json")


class TestHealthStorageFreeSpace:
    """Defect 12: MinIO refuses an import upload whose policy maximum (the
    2 GiB cap) exceeds its free space, with 507; /health/deep warns before
    that."""

    @pytest.fixture(autouse=True)
    def _fresh_cache(self):
        import routers.health as health

        health._storage_free_cache[:] = [None, None]
        yield
        health._storage_free_cache[:] = [None, None]

    def _get(self, free):
        from database import get_async_db
        from routers.health import require_superadmin

        async def override_async_db():
            mock_db = AsyncMock()
            mock_db.execute = AsyncMock(return_value=Mock())
            yield mock_db

        app.dependency_overrides[get_async_db] = override_async_db
        app.dependency_overrides[require_superadmin] = lambda: Mock(is_superadmin=True)
        try:
            with patch("routers.health._ping_redis", new=AsyncMock()), patch(
                "celery_client.get_celery_app"
            ) as mock_get_app, patch(
                "object_storage.object_storage.free_bytes", return_value=free
            ):
                mock_get_app.return_value.control.inspect.return_value.ping.return_value = {
                    "celery@worker1": {"ok": "pong"},
                }
                return TestClient(app).get("/health/deep")
        finally:
            app.dependency_overrides.clear()

    def test_free_space_below_the_upload_cap_is_degraded(self):
        response = self._get(1024 ** 3)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["status"] == "degraded"
        assert data["storage"] == "low_free_space"
        assert data["storage_free_bytes"] == 1024 ** 3

    def test_enough_free_space_is_healthy(self):
        from storage.upload_policy import IMPORT_UPLOAD_MAX_BYTES

        data = self._get(IMPORT_UPLOAD_MAX_BYTES + 1024 ** 3).json()
        assert data["status"] == "healthy"
        assert data["storage"] == "ok"

    def test_unknown_free_space_does_not_degrade(self):
        data = self._get(None).json()
        assert data["status"] == "healthy"
        assert data["storage"] == "free_space_unknown"


class TestObjectStorageFreeBytes:
    def test_minio_reads_the_cluster_metric(self, monkeypatch):
        import io as _io

        from storage.object_storage import ObjectStorageService

        svc = ObjectStorageService.__new__(ObjectStorageService)
        svc.storage_backend = "minio"
        svc.endpoint_url = "http://minio:9000"
        svc.access_key = "minioadmin"
        svc.secret_key = "minioadmin-secret-key"
        seen = {}

        class _Resp(_io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def _urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            return _Resp(
                b"# HELP x\nminio_cluster_capacity_usable_free_bytes 3.221225472e+09\n"
            )

        monkeypatch.setattr("urllib.request.urlopen", _urlopen)
        assert svc.free_bytes() == 3221225472
        assert seen["url"] == "http://minio:9000/minio/v2/metrics/cluster"
        assert seen["auth"].startswith("Bearer ")

    def test_s3_and_errors_give_none(self, monkeypatch):
        from storage.object_storage import ObjectStorageService

        svc = ObjectStorageService.__new__(ObjectStorageService)
        svc.storage_backend = "s3"
        svc.endpoint_url = None
        assert svc.free_bytes() is None

        svc.storage_backend = "minio"
        svc.endpoint_url = "http://minio:9000"
        svc.access_key, svc.secret_key = "a", "b-secret-key-long-enough"

        def _boom(*a, **k):
            raise OSError("refused")

        monkeypatch.setattr("urllib.request.urlopen", _boom)
        assert svc.free_bytes() is None
