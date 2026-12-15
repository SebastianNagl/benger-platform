"""
Centralized Celery client for API task dispatch.

All routers should import from this module rather than creating their own
Celery() instances. This ensures:
1. Consistent Redis URL from Settings
2. A single connection pool
3. Automatic reconnection if the Redis backend dies
4. A publish that fails within a bounded time when Redis stops answering
"""

import logging
import threading

from celery import Celery
from celery.app import backends
from celery.backends.redis import RedisBackend

logger = logging.getLogger(__name__)

_celery_app: Celery | None = None
_lock = threading.Lock()

# The API publishes on the request path (async handlers call send_task on the
# event loop), where an error the caller can retry beats a long wait. Against
# a Redis that stopped answering, every attempt costs a socket timeout (15 s,
# shared/celery_redis.py), so a publish gets one reconnect (kombu's default is
# three), which is what a replaced Redis needs.
PUBLISH_RETRY_POLICY = {
    "max_retries": 1,
    "interval_start": 0,
    "interval_step": 0.2,
    "interval_max": 0.2,
}


class PublishOnlyRedisBackend(RedisBackend):
    """The Redis result backend without a subscription per published task.

    Celery's ``send_task`` subscribes the sending process to the result
    channel of every task it sends, for an ``AsyncResult.get()`` the API
    never calls: it reads results by key (``ready()``, ``state``,
    ``result``), and ``get()`` subscribes on its own. Nothing reads those
    subscriptions, so they pile up, and against a silent Redis the subscribe
    of a publish falls into the backend's reconnect loop (20 retries,
    minutes) and fails as a ``RuntimeError`` instead of the broker's
    ``OperationalError``.
    """

    def on_task_call(self, producer, task_id):
        pass


class _ApiCelery(Celery):
    def _get_backend(self):
        # Chosen here rather than through the backend URL, which the
        # CELERY_RESULT_BACKEND environment variable overrides.
        backend_cls, url = backends.by_url(
            self.backend_cls or self.conf.result_backend, self.loader
        )
        if backend_cls is RedisBackend:
            backend_cls = PublishOnlyRedisBackend
        return backend_cls(app=self, url=url)


def _create_celery_app() -> Celery:
    from app.core.config import get_settings

    # /shared. Imported here rather than at module scope so this module stays
    # importable regardless of when main.py inserts shared_dir into sys.path.
    import celery_queues

    settings = get_settings()
    broker_url = settings.celery_broker
    backend_url = settings.celery_backend

    app = _ApiCelery("tasks", broker=broker_url, backend=backend_url)
    app.conf.broker_connection_retry_on_startup = True
    # Bounded Redis sockets, as on the workers: a publish to a Redis that
    # stopped answering (its address gone without closing the connections, as
    # on production 2026-12-14) fails after a bounded time instead of blocking
    # the request for good. /shared, imported here for the same reason as
    # celery_queues.
    from celery_redis import apply_redis_socket_bounds

    apply_redis_socket_bounds(app)
    app.conf.task_publish_retry_policy = dict(PUBLISH_RETRY_POLICY)

    # Same routing table the workers use, so the API cannot publish to a queue
    # no pool consumes. send_task() routes through app.amqp.router, which
    # resolves on the task NAME -- so this correctly routes extension tasks the
    # API never registers (their packages route them through get_task_queues()
    # when the registry loads; one previously fell through to the default
    # `celery` queue because its call site passes no queue= at all).
    app.conf.task_routes = (celery_queues.route_task,)
    app.conf.task_queues = celery_queues.celery_queue_defs()
    # Every published task carries the extension activation context
    # (header ``benger_ext_ctx``: the request's user and the task's
    # project_id kwarg), so the worker evaluates master flags for the same
    # caller (core 2.42).
    import extension_activation

    extension_activation.install_publish_signal()
    return app


def get_celery_app() -> Celery:
    """Get the shared Celery app instance, creating it if needed."""
    global _celery_app
    if _celery_app is None:
        with _lock:
            if _celery_app is None:
                _celery_app = _create_celery_app()
    return _celery_app


def _timed_out(exc: BaseException | None) -> bool:
    """Whether ``exc`` (or an exception it wraps) is a socket timeout."""
    import redis

    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, (TimeoutError, redis.exceptions.TimeoutError)):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def send_task_safe(task_name: str, **kwargs):
    """Send a Celery task with automatic reconnection on failure.

    If send_task fails (e.g. dead Redis connection), recreates the Celery
    app and retries once. A timeout is raised at once instead: Redis did
    not answer within the bound, its reconnect included, so a fresh app
    would only wait out the same bound again. The ``benger_ext_ctx`` header
    (user of the current request, ``project_id`` from the task kwargs) is
    added by the publish signal installed in :func:`_create_celery_app`, so
    it also reaches tasks sent through ``get_celery_app().send_task``
    directly.
    """
    global _celery_app
    app = get_celery_app()
    try:
        return app.send_task(task_name, **kwargs)
    except Exception as first_error:
        if _timed_out(first_error):
            raise
        logger.warning(
            f"Celery send_task failed ({task_name}): {first_error}. Recreating connection."
        )
        with _lock:
            _celery_app = _create_celery_app()
        app = _celery_app
        return app.send_task(task_name, **kwargs)
