"""Bounded Redis sockets for every Celery app: the worker pools, beat and the API.

kombu and redis-py open their Redis sockets with no timeout. A broker that
disappears without closing its connections (a Redis pod replaced during a
deploy: nothing answers on the old connections and nothing resets them) then
leaves every read on those sockets blocked for good. On a worker that read is
in the main loop, for example the BRPOP read of kombu's ``Channel.close()``
while the consumer tears a dead connection down (2026-12-14: workers stuck for
10-20 minutes after each Redis restart, with a stale heartbeat file, no task
consumed, and SIGTERM ignored until the 600 s termination grace ran out, since
a blocked recv() is retried after the signal handler). In the API a publish on
a pooled connection blocks the request the same way.

With these timeouts a blocked read raises after 15 s instead (redis-py then
retries on a fresh connection), and the API's ``send_task_safe`` retries a
failed publish. The timeouts do not cover the BRPOP reply the workers wait for
through the event loop; the broker poll watchdog in
services/workers/worker_liveness.py drops that connection once Redis stops
answering it. A healthy Redis answers in milliseconds and kombu's BRPOP returns
after 1 s, so 15 s never cuts a working call short.
services/workers/tests/test_worker_broker_reconnect.py reproduces the outage
against a real Redis.
"""

REDIS_SOCKET_TIMEOUT_SECONDS = 15
REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS = 10
# kombu's default is 25 s. It also makes redis-py move a connection's
# next_health_check on every reply, which the worker's broker poll watchdog
# (services/workers/worker_liveness.py) reads, so it must stay above zero.
BROKER_HEALTH_CHECK_INTERVAL_SECONDS = 10


def apply_redis_socket_bounds(app) -> None:
    """Bound the broker and result backend sockets of a Celery ``app``.

    Merges into the app's existing ``broker_transport_options``, so call it
    after those are set.
    """
    options = dict(app.conf.broker_transport_options or {})
    options.update(
        socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_connect_timeout=REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS,
        health_check_interval=BROKER_HEALTH_CHECK_INTERVAL_SECONDS,
    )
    app.conf.broker_transport_options = options
    app.conf.redis_socket_timeout = REDIS_SOCKET_TIMEOUT_SECONDS
    app.conf.redis_socket_connect_timeout = REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS
