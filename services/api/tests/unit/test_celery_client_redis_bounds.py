"""The API's Celery app bounds its Redis sockets like the workers do.

A publish on a pooled connection to a Redis pod that vanished without closing
it would otherwise block the request for good (see shared/celery_redis.py).
With the timeouts it raises and ``send_task_safe`` retries on a fresh
connection.
"""

import celery_redis
from celery_client import _create_celery_app


def test_api_celery_app_has_bounded_redis_sockets():
    conf = _create_celery_app().conf
    options = conf.broker_transport_options
    assert options["socket_timeout"] == celery_redis.REDIS_SOCKET_TIMEOUT_SECONDS
    assert (
        options["socket_connect_timeout"]
        == celery_redis.REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS
    )
    assert (
        options["health_check_interval"]
        == celery_redis.BROKER_HEALTH_CHECK_INTERVAL_SECONDS
    )
    assert conf.redis_socket_timeout == celery_redis.REDIS_SOCKET_TIMEOUT_SECONDS
    assert (
        conf.redis_socket_connect_timeout
        == celery_redis.REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS
    )


def test_bounds_merge_into_existing_transport_options():
    class _Conf:
        broker_transport_options = {"visibility_timeout": 7200}

    class _App:
        conf = _Conf()

    app = _App()
    celery_redis.apply_redis_socket_bounds(app)
    assert app.conf.broker_transport_options["visibility_timeout"] == 7200
    assert app.conf.broker_transport_options["socket_timeout"] == 15
