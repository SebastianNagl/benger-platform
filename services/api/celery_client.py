"""
Centralized Celery client for API task dispatch.

All routers should import from this module rather than creating their own
Celery() instances. This ensures:
1. Consistent Redis URL from Settings
2. A single connection pool
3. Automatic reconnection if the Redis backend dies
"""

import logging
import threading

from celery import Celery

logger = logging.getLogger(__name__)

_celery_app: Celery | None = None
_lock = threading.Lock()


def _create_celery_app() -> Celery:
    from app.core.config import get_settings

    # /shared. Imported here rather than at module scope so this module stays
    # importable regardless of when main.py inserts shared_dir into sys.path.
    import celery_queues

    settings = get_settings()
    broker_url = settings.celery_broker
    backend_url = settings.celery_backend

    app = Celery("tasks", broker=broker_url, backend=backend_url)
    app.conf.broker_connection_retry_on_startup = True
    # A publish on a connection to a vanished Redis pod would otherwise block
    # the request for good; with the timeout it raises and send_task_safe
    # retries on a fresh connection.
    from celery_redis import apply_redis_socket_bounds

    apply_redis_socket_bounds(app)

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


def send_task_safe(task_name: str, **kwargs):
    """Send a Celery task with automatic reconnection on failure.

    If send_task fails (e.g. dead Redis connection), recreates the Celery
    app and retries once. The ``benger_ext_ctx`` header (user of the current
    request, ``project_id`` from the task kwargs) is added by the publish
    signal installed in :func:`_create_celery_app`, so it also reaches tasks
    sent through ``get_celery_app().send_task`` directly.
    """
    global _celery_app
    app = get_celery_app()
    try:
        return app.send_task(task_name, **kwargs)
    except Exception as first_error:
        logger.warning(f"Celery send_task failed ({task_name}): {first_error}. Recreating connection.")
        with _lock:
            _celery_app = _create_celery_app()
        app = _celery_app
        return app.send_task(task_name, **kwargs)
