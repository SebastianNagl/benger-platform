"""The API's Celery app bounds its Redis sockets like the workers do.

A publish on a pooled connection to a Redis pod that vanished without closing
it would otherwise block the request for good (see shared/celery_redis.py).
With the timeouts it raises and ``send_task_safe`` retries on a fresh
connection.
"""

import celery_redis
from celery_client import _create_celery_app


# A publish to a silent Redis has to fail well inside the 60 s a request
# usually gets from the proxy in front of the API, so that send_task_safe can
# still retry on a fresh connection within the same request.
REQUEST_BUDGET_SECONDS = 30


def _is_bounded(seconds):
    # 0 or None would mean no timeout at all (or a socket that cannot work).
    return seconds is not None and 0 < seconds <= REQUEST_BUDGET_SECONDS


def test_api_celery_app_has_bounded_redis_sockets():
    conf = _create_celery_app().conf
    options = conf.broker_transport_options
    assert _is_bounded(options["socket_timeout"])
    assert _is_bounded(options["socket_connect_timeout"])
    assert _is_bounded(conf.redis_socket_timeout)
    assert _is_bounded(conf.redis_socket_connect_timeout)
    assert options["health_check_interval"] > 0


def test_bounds_merge_into_existing_transport_options():
    class _Conf:
        broker_transport_options = {"visibility_timeout": 7200}

    class _App:
        conf = _Conf()

    app = _App()
    celery_redis.apply_redis_socket_bounds(app)
    assert app.conf.broker_transport_options["visibility_timeout"] == 7200
    assert app.conf.broker_transport_options["socket_timeout"] == 15
