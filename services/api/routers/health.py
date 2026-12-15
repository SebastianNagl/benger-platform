"""
Health check and system monitoring endpoints.
"""

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import User, require_superadmin, require_user
from database import aclose_session_safely, get_async_db
from extensions import emit_ops_event

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

# Object storage free space, read at most once a minute: (monotonic time, bytes).
_STORAGE_FREE_TTL_SECONDS = 60.0
_storage_free_cache: list = [None, None]

# Socket timeouts of the Redis ping in the health checks.
_REDIS_PING_TIMEOUT_SECONDS = 0.5


async def _storage_free_bytes():
    import time

    from object_storage import object_storage

    now = time.monotonic()
    if _storage_free_cache[0] is None or now - _storage_free_cache[0] > _STORAGE_FREE_TTL_SECONDS:
        _storage_free_cache[1] = await asyncio.wait_for(
            asyncio.to_thread(object_storage.free_bytes), timeout=3.0
        )
        _storage_free_cache[0] = now
    return _storage_free_cache[1]


@router.get("/")
async def root():
    """Root-Endpunkt"""
    return {"message": "Willkommen bei der BenGER API"}


@router.get("/healthz")
async def health_check():
    """Health check endpoint for Kubernetes probes"""
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc)}


async def _ping_redis() -> None:
    """Ping Redis within a short bound; raises when it does not answer.

    An asyncio client of its own with short socket timeouts, so the ping
    never blocks the event loop and a hung Redis costs the check about a
    second instead of the shared cache client's 5 s (twice, with its retry on
    timeout). A new connection per check: one connect and PING every few
    seconds is cheap, and an asyncio connection cannot outlive its loop.
    """
    import redis.asyncio as redis_async

    from services import redis_cache

    options = {
        "socket_connect_timeout": _REDIS_PING_TIMEOUT_SECONDS,
        "socket_timeout": _REDIS_PING_TIMEOUT_SECONDS,
    }
    if redis_cache.REDIS_URI:
        client = redis_async.from_url(redis_cache.REDIS_URI, **options)
    else:
        client = redis_async.Redis(
            host=redis_cache.REDIS_HOST,
            port=redis_cache.REDIS_PORT,
            db=redis_cache.REDIS_DB,
            password=redis_cache.REDIS_PASSWORD,
            **options,
        )
    async with client:
        await asyncio.wait_for(client.ping(), timeout=2 * _REDIS_PING_TIMEOUT_SECONDS)


async def _check_redis(health_status: dict) -> None:
    """Fill ``redis``; a failure only degrades the status (soft dependency)."""
    try:
        await _ping_redis()
        health_status["redis"] = "connected"
    except Exception as e:
        logger.warning(f"Health check: Redis ping failed: {e!r}")
        health_status["redis"] = "error"
        health_status["status"] = "degraded"
        emit_ops_event("health_check_failed", dependency="redis")
        return
    from services.redis_cache import cache

    if not cache.is_available:
        # First-boot race: Redis came up after the api's import-time connect,
        # which left the shared cache client unavailable. Redis answers now,
        # so reconnect it (off the event loop; the connect is synchronous).
        await asyncio.to_thread(cache.reconnect)


async def _check_database(health_status: dict, db: AsyncSession) -> bool:
    """Fill ``database``; False when Postgres is unreachable (hard dependency).

    The session goes back to the pool right after ``SELECT 1``, so the probe
    never leaves a connection idle in a transaction while the rest of the
    check runs.
    """
    try:
        await db.execute(text("SELECT 1"))
        health_status["database"] = "connected"
        return True
    except Exception as e:
        logger.warning(f"Health check: DB ping failed: {e}")
        health_status["database"] = "error"
        health_status["status"] = "unhealthy"
        emit_ops_event("health_check_failed", dependency="database")
        return False
    finally:
        await aclose_session_safely(db)


@router.get("/health")
async def health(db: AsyncSession = Depends(get_async_db)):
    """Readiness check of this API process (Kubernetes readinessProbe, the
    Compose healthchecks, the Traefik load balancer check, deploy checks).

    Probes call it every few seconds, so it only does what readiness needs,
    in a few milliseconds: ``SELECT 1`` on Postgres and a Redis ``PING``.

    - Postgres is the only hard dependency: unreachable answers 503, so the
      pod leaves the load balancer. The API can serve nothing without it.
    - Redis is soft: unreachable answers 200 with ``status: degraded`` and
      ``redis: error``. Requests that need Redis fail on their own, while
      the rest of the API keeps serving; pulling every replica out of the
      load balancer would turn a Redis restart into a full API outage. A
      lasting Redis outage still alerts (the API's Redis-backed ops
      counters go down).

    Worker reachability and object storage free space are not checked here:
    the Celery ping is a broadcast that wakes every worker and waits out its
    full timeout. They are in ``GET /health/deep``, for operators.
    """
    health_status = {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "redis": "unknown",
        "database": "unknown",
    }
    if not await _check_database(health_status, db):
        return JSONResponse(status_code=503, content=health_status)
    await _check_redis(health_status)
    return health_status


@router.get("/health/deep")
async def health_deep(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(require_superadmin),
):
    """Full diagnostic check for operators (superadmin), never for probes.

    The readiness checks of ``/health`` plus the two expensive ones:

    - Celery workers (soft): ``inspect().ping()`` broadcasts to every worker
      and waits its full 2 s timeout for replies.
    - Object storage free space (soft, ``storage_free_bytes``, read at most
      once a minute): below the import upload cap MinIO refuses every import
      upload larger than about 128 KB with 507 (it checks the policy's
      maximum against its free space), so ``storage`` turns
      ``low_free_space``.

    503 only when Postgres is unreachable, like ``/health``; anything else
    unhealthy reports ``status: degraded``.
    """
    health_status = {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "redis": "unknown",
        "database": "unknown",
        "celery_workers": "unknown",
        "storage": "unknown",
        "storage_free_bytes": None,
    }
    if not await _check_database(health_status, db):
        return JSONResponse(status_code=503, content=health_status)
    await _check_redis(health_status)

    # Celery workers (soft). Run the sync inspect in a thread so it cannot
    # block the event loop, with a 3 s ceiling.
    try:
        from celery_client import get_celery_app

        def _ping_workers():
            return get_celery_app().control.inspect(timeout=2.0).ping()

        pong = await asyncio.wait_for(asyncio.to_thread(_ping_workers), timeout=3.0)
        if pong:
            health_status["celery_workers"] = f"reachable ({len(pong)} node(s))"
        else:
            health_status["celery_workers"] = "no_workers_responding"
    except asyncio.TimeoutError:
        health_status["celery_workers"] = "timeout"
    except Exception as e:
        logger.warning(f"Health check: Celery inspect failed: {e}")
        health_status["celery_workers"] = "error"
    if not health_status["celery_workers"].startswith("reachable"):
        health_status["status"] = "degraded"
        emit_ops_event("health_check_failed", dependency="celery")

    # Object storage free space (soft).
    try:
        from storage.upload_policy import IMPORT_UPLOAD_MAX_BYTES

        free = await _storage_free_bytes()
        health_status["storage_free_bytes"] = free
        if free is None:
            health_status["storage"] = "free_space_unknown"
        elif free < IMPORT_UPLOAD_MAX_BYTES:
            health_status["storage"] = "low_free_space"
            health_status["status"] = "degraded"
            logger.warning(
                "Health check: object storage has %d bytes free, below the %d "
                "byte import upload cap; import uploads will fail with 507",
                free,
                IMPORT_UPLOAD_MAX_BYTES,
            )
            emit_ops_event("health_check_failed", dependency="object_storage")
        else:
            health_status["storage"] = "ok"
    except Exception as e:
        logger.warning(f"Health check: storage free space check failed: {e}")
        health_status["storage"] = "error"
    return health_status


@router.get("/health/cors-auth")
async def cors_auth_test(request: Request, current_user: User = Depends(require_user)):
    """Test CORS and authentication flow for development debugging"""
    return {
        "status": "success",
        "message": "CORS and authentication working correctly",
        "user_id": current_user.id,
        "user_username": current_user.username,
        "origin": request.headers.get("origin"),
        "user_agent": request.headers.get("user-agent"),
        "timestamp": datetime.now(timezone.utc),
    }


@router.get("/health/schema")
async def health_check_schema(db: AsyncSession = Depends(get_async_db)):
    """Validate database schema health.

    This is the Phase 0 worked example for the asyncpg + AsyncSession
    migration (see benger-platform/CLAUDE.md "Database — sync vs async"
    and the prod-stability cleanup plan). The endpoint runs two leaf
    queries with no service-layer plumbing, so it's the minimal end-to-end
    proof that the async engine + dependency wiring works.

    Additionally verifies that the Postgres-side `statement_timeout` set
    via asyncpg's `server_settings` actually propagates — if it doesn't,
    we'd lose the runaway-query guard for all future async handlers.
    """
    try:
        # Smoke the schema. The pre-async version queried `tasks.name` which
        # doesn't exist (`tasks` has `id, project_id, data, ...` — no `name`
        # column), so the endpoint silently returned status:error before the
        # async conversion too. Use real columns so the smoke check is
        # actually useful.
        await db.execute(
            text("SELECT id, username, encrypted_openai_api_key FROM users LIMIT 1")
        )
        await db.execute(text("SELECT id, project_id FROM tasks LIMIT 1"))

        # Confirm server_settings made it across the asyncpg connection.
        st_row = await db.execute(text("SELECT current_setting('statement_timeout')"))
        statement_timeout = st_row.scalar()
        app_row = await db.execute(text("SELECT current_setting('application_name')"))
        application_name = app_row.scalar()

        return {
            "status": "healthy",
            "schema": "validated",
            "engine": "async",
            "statement_timeout": statement_timeout,
            "application_name": application_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        logger.error(f"Schema health check failed: {str(e)}")
        return {
            "status": "error",
            "schema": "invalid",
            "error": str(e),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


@router.get("/health/email")
async def email_health_check(
    test_email: str = None, current_user: User = Depends(require_superadmin)
):
    """
    Email service health check endpoint

    Checks:
    - Mail service configuration status
    - Connection test to mail server
    - Optional test email sending to verify delivery

    Args:
        test_email: Optional email address to send test email to
    """
    try:
        from email_service import email_service
        from mailer.mail_client import mail_provider_name

        # Basic configuration check
        health_status = {
            "configured": email_service.mail_enabled,
            "service": mail_provider_name(),
            "from_email": email_service.from_email,
            "from_name": email_service.from_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # Connection test
        try:
            connection_ok = await email_service.test_connection()
            health_status["connection"] = {"success": connection_ok}
        except Exception as e:
            health_status["connection"] = {"success": False, "error": str(e)}

        # Optional test email sending
        if test_email:
            try:
                test_result = await email_service.send_test_email(test_email, "Test User")
                health_status["test_send"] = {
                    "success": test_result,
                    "test_email": test_email,
                }
            except Exception as e:
                health_status["test_send"] = {
                    "success": False,
                    "test_email": test_email,
                    "error": str(e),
                }
        else:
            health_status["test_send"] = {"info": "No test email provided"}

        # Overall health determination
        overall_healthy = health_status["configured"] and health_status["connection"]["success"]

        if test_email:
            overall_healthy = overall_healthy and health_status["test_send"].get("success", False)

        health_status["status"] = "healthy" if overall_healthy else "unhealthy"

        # Return appropriate HTTP status
        if overall_healthy:
            return health_status
        else:
            return JSONResponse(status_code=503, content=health_status)

    except Exception as e:
        logger.error(f"Email health check failed: {e}")
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "error": str(e),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


@router.get("/performance/stats")
async def get_performance_stats(current_user: User = Depends(require_superadmin)):
    """
    Get system performance statistics for production monitoring

    Returns database and cache performance metrics
    """
    try:
        from app.core.config import settings as _settings
        from services.rate_limiter import rate_limiter

        stats = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "database": {},
            "cache": {},
            "rate_limiting": {},
        }

        # Database performance stats
        try:
            from database_optimization import get_query_performance_stats

            stats["database"] = get_query_performance_stats()
        except Exception as e:
            stats["database"] = {"error": str(e)}

        # Cache performance stats
        try:
            from redis_cache import get_cache_performance_stats

            stats["cache"] = get_cache_performance_stats()
        except Exception as e:
            stats["cache"] = {"error": str(e), "available": False}

        # Rate limiting stats
        try:
            stats["rate_limiting"] = {
                "backend": "redis" if rate_limiter.redis_client is not None else "memory",
                "bearer_token_rpm": _settings.bearer_token_rpm,
                "upload_urls_per_day": _settings.upload_urls_per_day,
                "max_active_runs_per_user": _settings.max_active_runs_per_user,
            }
        except Exception as e:
            stats["rate_limiting"] = {"error": str(e)}

        return stats

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error retrieving performance stats: {str(e)}",
        )
