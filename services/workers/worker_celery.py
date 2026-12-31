"""The worker's Celery application object and its configuration.

Extracted from ``tasks.py`` so task modules can import ``app`` without importing
the whole ``tasks`` module — this breaks the import cycle that would otherwise
form once cell-evaluation tasks live in their own module (``cell_evaluator``
needs ``app`` to decorate its tasks; ``tasks`` imports ``cell_evaluator`` to
register them). The worker is still started as ``celery -A tasks`` — ``tasks``
re-exports ``app`` from here, so the ``-A`` target and every registered task
name (``tasks.*``) are unchanged.

Behaviour is byte-identical to the previous inline block: same app name, beat
schedule, timezone, queue routes, email rate limits, and broker/result backend
resolution (prefer ``REDIS_URI``, else build from components).
"""

import logging
import os
import sys

from celery import Celery, bootsteps
from celery.schedules import crontab

# /shared holds the queue routes and the other modules imported below. The
# image's PYTHONPATH is /app only, so put it on the path here as well as in
# tasks.py: `celery -A worker_celery inspect ...` and `celery -A worker_celery
# call ...` then load this module alone (well under a second) instead of all of
# tasks.py. Outside the image (a source checkout) it is the sibling directory.
_shared_dir = (
    "/shared"
    if os.path.exists("/shared")
    else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shared"
    )
)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

import celery_queues  # noqa: E402  /shared -- single source of truth for task -> queue routing

logger = logging.getLogger(__name__)

# Celery-App initialisieren
app = Celery("tasks")

# Beat schedule. `process-daily-digests` was removed with the email-digest
# feature (User-model columns commented out in models.py).
#
# `recompute-aggregates`: refresh the precomputed leaderboard + project
# summary tables. The API endpoints read these tables instead of scanning
# task_evaluations on every request (OOMed prod 2026-05-19). Migration 051
# introduced the tables; see services/shared/aggregate_summaries.py for
# the SQL.
#
# Cadence history:
# - 12h (initial): cheap, occasionally stale tiles after annotation rounds.
# - 1h (2026-05-20): tightened after Phase 6.2 routed the projects list
#   through project_summaries; users complained tiles lagged half a day.
# - 2x/day at 10:00 + 22:00 UTC (2026-06): leaderboards treated as a slow
#   scorecard; the projects-list tile counts (annotations / evaluations) then
#   lagged up to 12h behind reality, which read as "evaluations missing".
# - 1h (top of every hour): back to hourly so the projects list reflects an
#   in-progress exam within the hour. The recompute is cheap relative to the
#   confusion a half-day-stale count causes during live annotation rounds.
#
# `sweep-missing-immediate-evals`: hourly server-side backstop for the
# client-fired KI-Votum. Any annotation on an immediate-eval project that ends
# up without a grade (lost client POST, server auto-submit, worker crash) is
# re-dispatched via the idempotent ensure_immediate_evaluation. `min_age_minutes`
# skips very recent submits so an in-flight client eval isn't raced.
#
# Event-driven recompute on EvaluationRun finalize was removed earlier
# (search for `recompute_aggregates_after_finalize`).
app.conf.beat_schedule = {
    "recompute-aggregates": {
        "task": "tasks.recompute_aggregates",
        "schedule": crontab(minute=0),
        "args": (),
        "kwargs": {},
    },
    "sweep-missing-immediate-evals": {
        "task": "tasks.sweep_missing_immediate_evals",
        "schedule": crontab(minute=30),
        "args": (),
        "kwargs": {},
    },
    # Retention of the access-key request log (API_USAGE_RETENTION_DAYS).
    "cleanup-api-key-usage-events": {
        "task": "tasks.cleanup_api_key_usage_events",
        "schedule": crontab(minute=15, hour=3),
        "args": (),
        "kwargs": {},
    },
    # Sign-in sessions a day after they expired, with the browser and client
    # address they recorded (tasks.cleanup_expired_refresh_tokens).
    "cleanup-expired-refresh-tokens": {
        "task": "tasks.cleanup_expired_refresh_tokens",
        "schedule": crontab(minute=25, hour=3),
        "args": (),
        "kwargs": {},
    },
    # Creation-wizard drafts untouched for 30 days are discarded and purged.
    "purge-stale-wizard-drafts": {
        "task": "tasks.purge_stale_wizard_drafts",
        "schedule": crontab(minute=45, hour=3),
        "args": (),
        "kwargs": {},
    },
    # Batch evaluation runs whose orchestrator was killed (OOM, hard time
    # limit) before it dispatched; without this they stay `running` forever
    # (shared/orphaned_evaluation_runs.py).
    "reap-orphaned-evaluation-runs": {
        "task": "tasks.reap_orphaned_evaluation_runs",
        "schedule": crontab(minute="*/5"),
        "args": (),
        "kwargs": {},
    },
    # Batch execution mode (provider_batches): submit the waiting OpenAI and
    # Anthropic calls of batch runs, read the jobs that ended and send their
    # cells again. Light when nothing waits (three indexed queries).
    "sweep-provider-batches": {
        "task": "tasks.sweep_provider_batches",
        "schedule": crontab(minute="*/2"),
        "args": (),
        "kwargs": {},
    },
    # Rows written before migration 210 still hold their texts inline; they
    # move into content_blobs in the background (a no-op once none is left).
    "move-inline-content-texts": {
        "task": "tasks.move_inline_content_texts",
        "schedule": crontab(minute="*/10"),
        "args": (),
        "kwargs": {},
    },
    # Stored texts (content_blobs) no row references any more, e.g. after an
    # evaluation run or a task was deleted; purges queue the sweep themselves.
    "sweep-orphan-content-blobs": {
        "task": "tasks.sweep_orphan_content_blobs",
        "schedule": crontab(minute=5, hour=4),
        "args": (),
        "kwargs": {},
    },
    # Problem reports whose delivery was never queued (broker down at submit).
    "sweep-pending-bug-reports": {
        "task": "tasks.sweep_pending_bug_reports",
        "schedule": crontab(minute=40),
        "args": (),
        "kwargs": {},
    },
}
# Beat entries deliberately carry no ``options: {"queue": ...}``. Beat options go
# through the same router as any other send and would override task_routes, so
# pinning a queue here would let the schedule drift away from celery_queues.
# ``test_celery_queues.py`` asserts that stays true.

app.conf.timezone = "UTC"

# Task routing. Queues are served by DISJOINT worker pools (see workers.queues +
# workerPools in infra/helm/benger/values.yaml) so that long generation/evaluation
# work can never occupy the execution slots user-blocking tasks need. The old
# 'emails.*'/'tasks.*' globs put everything except mail on one queue, which is
# how immediate evaluation ended up behind hours of bulk work.
app.conf.task_routes = (celery_queues.route_task,)
app.conf.task_queues = celery_queues.celery_queue_defs()


def apply_task_annotations() -> None:
    """Build ``task_annotations`` from the routing table and apply it.

    Platform tasks get the time limits of their queue (or their override) and
    the email rate limits through ``task_annotations``, both derived from the
    routing table so they cannot drift away from queue membership.

    Runs at import, and again from ``tasks.py`` once the extension registry
    has loaded: a package's ``get_task_queues()`` adds its task names to the
    table only then. Those tasks are left out of ``task_annotations``, because
    an annotation overwrites the limits a task sets on its own decorator, and
    the package owns its limits. A package task that sets neither a soft nor a
    hard limit gets its queue's limits instead
    (:func:`_apply_extension_queue_limits`), right away for tasks already bound and
    again when the app finalizes for tasks still pending.

    Celery caches the prepared annotations on the app and applies them when a
    task is bound, so the cache is dropped and bound tasks are annotated again.
    ``app._tasks`` is read instead of ``app.tasks`` because the latter
    finalizes the app.
    """
    extension_names = celery_queues.EXTENSION_REGISTERED_TASK_NAMES
    app.conf.task_annotations = {
        name: entry
        for name, entry in celery_queues.task_annotations().items()
        if name not in extension_names
    }
    app.__dict__.pop("annotations", None)
    for task in list(app._tasks.values()):
        if getattr(task, "__bound__", False):
            type(task).annotate()
            task._exec_options = None
    _apply_extension_queue_limits()


# Package tasks whose limits came from their queue (not from the package), so a
# later rebuild may update them when the queue's limits change.
_QUEUE_LIMITED_EXTENSION_TASKS: set[str] = set()


def _apply_extension_queue_limits(**_kwargs) -> None:
    """Give bound package tasks that set no time limit their queue's limits."""
    for name in list(celery_queues.EXTENSION_REGISTERED_TASK_NAMES):
        task = app._tasks.get(name)
        if task is None or not getattr(task, "__bound__", False):
            continue
        task_cls = type(task)
        declared = (
            task_cls.soft_time_limit is not None or task_cls.time_limit is not None
        )
        if declared and name not in _QUEUE_LIMITED_EXTENSION_TASKS:
            continue
        soft, hard = celery_queues.time_limits_for(name)
        task_cls.soft_time_limit = soft
        task_cls.time_limit = hard
        task._exec_options = None
        _QUEUE_LIMITED_EXTENSION_TASKS.add(name)


app.on_after_finalize.connect(_apply_extension_queue_limits, weak=False)
apply_task_annotations()

# Default prefetch of 1: with acks_late cell tasks, a bigger reservation just
# means more messages to redeliver when a pod is OOM-killed, and it lets one pod
# claim a burst its siblings could have shared. The `aux` pool overrides this to
# 4 on the command line -- rate-limited tasks hold their prefetch slot while
# waiting for a token, so they need headroom to wait in.
app.conf.worker_prefetch_multiplier = 1

# kombu's default visibility_timeout is 3600s, which is below the `bulk` hard
# time limit (5400s). A long acks_late export/import would otherwise outlive its
# visibility window and get delivered a second time while still running.
app.conf.broker_transport_options = {"visibility_timeout": 7200}

# Redis sockets that time out, so a Redis pod replaced without closing its
# connections costs a reconnect instead of a main loop blocked in recv() (all
# pools and beat import this app); see shared/celery_redis.py.
from celery_redis import apply_redis_socket_bounds  # noqa: E402  (/shared)

apply_redis_socket_bounds(app)

# Build Redis URLs - prefer REDIS_URI for production compatibility
redis_uri = os.getenv("REDIS_URI")

if redis_uri:
    # Use REDIS_URI directly if provided (production environment)
    broker_url = redis_uri
    result_backend = redis_uri
else:
    # Fall back to building URL from components (development environment)
    redis_password = os.getenv("REDIS_PASSWORD")
    redis_host = os.getenv("REDIS_HOST", "redis")
    redis_port = os.getenv("REDIS_PORT", "6379")

    if redis_password:
        broker_url = f"redis://:{redis_password}@{redis_host}:{redis_port}/0"
        result_backend = f"redis://:{redis_password}@{redis_host}:{redis_port}/0"
    else:
        broker_url = f"redis://{redis_host}:{redis_port}/0"
        result_backend = f"redis://{redis_host}:{redis_port}/0"

app.conf.broker_url = os.getenv("CELERY_BROKER_URL", broker_url)
app.conf.result_backend = os.getenv("CELERY_RESULT_BACKEND", result_backend)

# Heartbeat file the container healthchecks read (scripts/worker_healthcheck.sh)
# instead of running `celery inspect ping`; see worker_liveness.py.
from worker_liveness import LivenessHeartbeat  # noqa: E402

app.steps["consumer"].add(LivenessHeartbeat)

# Beat's counterpart: the scheduler touches its own heartbeat file on every
# tick (scripts/beat_healthcheck.sh reads it), and the loop wakes at least
# once a minute so the file stays fresh between distant entries; see
# beat_liveness.py.
from beat_liveness import BEAT_MAX_LOOP_INTERVAL_SECONDS  # noqa: E402

app.conf.beat_scheduler = "beat_liveness:HeartbeatScheduler"
app.conf.beat_max_loop_interval = BEAT_MAX_LOOP_INTERVAL_SECONDS


# Extension activation context per task (core 2.42). The API (and any task
# that dispatches further tasks) adds the header ``benger_ext_ctx`` =
# ``{user_id, project_id}`` on publish; prerun turns it, or the task's own
# ``user_id`` / ``project_id`` kwargs, into the ExtContext the master flags
# of the extension packages are evaluated against (system context without
# either), and postrun resets it so the next task on this worker process
# starts clean.
from celery.signals import task_postrun, task_prerun  # noqa: E402

import extension_activation  # noqa: E402  (/shared)

extension_activation.install_publish_signal()

_ext_context_tokens = {}


@task_prerun.connect(weak=False)
def _set_extension_context(task_id=None, task=None, args=None, kwargs=None, **_):
    try:
        ctx = extension_activation.context_from_task(
            getattr(task, "request", None), kwargs
        )
        _ext_context_tokens[task_id] = extension_activation.set_context(ctx)
    except Exception:  # pragma: no cover - never block a task
        pass


@task_postrun.connect(weak=False)
def _reset_extension_context(task_id=None, **_):
    token = _ext_context_tokens.pop(task_id, None)
    if token is None:
        return
    try:
        extension_activation.reset_context(token)
    except ValueError:
        # Reset from another context (eager/thread pools): just clear it.
        extension_activation.set_context(None)


# Provider-call deadline per task: the provider clients cap one call and skip
# a retry by what is left before the task's soft time limit
# (ai_services.call_deadline), so a slow provider fails the job in time for
# it to record why, instead of the hard limit killing it mid-call.
_call_deadline_tokens = {}


def _task_soft_limit(task):
    """The soft time limit the task runs under: the one sent with this call
    (``request.timelimit`` is ``(hard, soft)``), else the task's own, else
    the app default."""
    timelimit = getattr(getattr(task, "request", None), "timelimit", None)
    if isinstance(timelimit, (tuple, list)) and len(timelimit) == 2 and timelimit[1]:
        return timelimit[1]
    return getattr(task, "soft_time_limit", None) or app.conf.task_soft_time_limit


@task_prerun.connect(weak=False)
def _set_call_deadline(task_id=None, task=None, **_):
    try:
        from ai_services.call_deadline import seconds_before_soft_limit, set_deadline

        _call_deadline_tokens[task_id] = set_deadline(
            seconds_before_soft_limit(_task_soft_limit(task)),
            celery_queues.TASK_TIME_LIMIT_NAMES.get(getattr(task, "name", None)),
        )
    except Exception:  # pragma: no cover - never block a task
        pass


@task_postrun.connect(weak=False)
def _reset_call_deadline(task_id=None, **_):
    token = _call_deadline_tokens.pop(task_id, None)
    if token is None:
        return
    from ai_services.call_deadline import reset_deadline

    reset_deadline(token)


# AI provider SDKs load on first use (ai_services), which keeps beat and the CLI
# lean. A worker that serves model-calling queues loads them here instead, in
# the main process before the pool forks: the children then share one copy
# rather than each paying about 3.5 CPU-seconds and 100 MiB again after every
# recycle (--max-tasks-per-child). A bootstep and not the worker_init signal,
# because Celery logs and swallows exceptions from signal handlers, and a
# production worker whose SDKs fail to import must refuse to start.
class PreloadAIServices(bootsteps.Step):
    name = "benger.preload_ai_services"

    def __init__(self, worker, **kwargs):
        super().__init__(worker, **kwargs)
        consumed = set(worker.app.amqp.queues.consume_from)
        if consumed and consumed <= celery_queues.MODEL_FREE_QUEUES:
            logger.info(
                "Not preloading AI services: queues %s never call a model",
                sorted(consumed),
            )
            return
        import ai_services

        try:
            ai_services.preload_providers()
        except ImportError:
            if os.getenv("ENVIRONMENT", "").lower() in (
                "production",
                "staging",
                "demo",
            ):
                logger.critical(
                    "❌ Failed to import AI services in production — refusing to start.",
                    exc_info=True,
                )
                raise
            logger.critical(
                "❌ Failed to import AI services — generation/evaluation tasks "
                "cannot call any model.",
                exc_info=True,
            )


app.steps["worker"].add(PreloadAIServices)
