"""Single source of truth for Celery task -> queue routing.

Imported by BOTH the worker app (``services/workers/worker_celery.py``) and the
API dispatch client (``services/api/celery_client.py``); ``/shared`` is on
``sys.path`` in both containers, same as ``models`` and ``metric_filters``.

Why this exists
---------------
There used to be one worker Deployment consuming every queue with 4 execution
slots total (2 replicas x concurrency 2). A single bulk evaluation fans out a
chord of up to ~6940 cell sub-tasks and a generation run enqueues
tasks x models x structures x runs_per_task trials, so long work held every slot
for hours and user-blocking work (immediate evaluation, invitation mail, report
refresh) queued behind it.

Celery message priority does NOT fix that, so don't reach for it:

* Celery never preempts a running task, so a high-priority message still waits
  for a slot occupied by a minutes-long LLM call.
* Prefetch reserves messages before priority is consulted
  (``concurrency * worker_prefetch_multiplier``).
* Redis "priority" is emulated by sharding each queue into extra Redis lists
  (``generation``, ``generation\\x06\\x163``, ...), which breaks LLEN monitoring
  and ``celery purge`` and still only orders within an already-starved queue.

The fix is execution-slot isolation: disjoint queues served by separate worker
pools (``infra/helm/benger/values.yaml`` -> ``workers.queues`` +
``workerPools``). This module is the contract between the two halves.

Queue names are a DEPLOYMENT contract: every name in :data:`QUEUES` must appear
in exactly one pool's ``-Q`` list, or its messages strand with no consumer.
Enforced by ``services/workers/tests/test_celery_queues.py``, which parses
values.yaml directly.

Ownership note: this table lists only platform task names. Queue names are an
extension-point contract: an extension package routes its own task names onto
these queues through ``get_task_queues()`` (see :func:`register_task_queue`).
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# --- Queue names ------------------------------------------------------------
# Served by the `fast` pool: user-blocking, seconds, no local ML models.
INTERACTIVE = "interactive"
# Served by the `aux` pool. Kept off `interactive` on purpose: a rate-limited
# task takes the limit_task branch (celery/worker/strategy.py) WITHOUT a
# qos.increment_eventually(), so it holds its prefetch slot while waiting for a
# token. A 200-address bulk invite at 30/m would otherwise pin the interactive
# pool for ~7 minutes.
EMAILS = "emails"
# Served by the `maintenance` pool (split from `aux` on 2026-09-17 so a
# housekeeping OOM cannot take mail down): periodic housekeeping + beat sweeps. Notably
# sweep_missing_immediate_evals, which is the recovery path for immediate
# evaluation -- behind a generation run it would never get to run at all.
MAINTENANCE = "maintenance"
# Served by the `workers` (bulk) pool: minutes-to-hours, memory-hungry.
GENERATION = "generation"
EVALUATION = "evaluation"
# Gradings on submit by a slow model (SLOW_GRADING_TASK), served by the bulk
# pool next to `evaluation` but on a queue of their own, listed before it in
# the pool's -Q: a batch chord of thousands of cells on `evaluation` must not
# hold up a student's grade for hours.
SLOW_GRADING = "slow_grading"
BULK = "bulk"
# Served by the `ocr` pool: handwritten-solution transcription (vision LLM
# calls, up to a few minutes per job, no local ML). Its own pool so a burst of
# uploads at the end of an exam never holds up instant grading on
# `interactive`, and never waits behind bulk generation.
OCR = "ocr"
# Analysis runs of variant experiments (services/shared/analysis): one job
# builds a frame over a project's generations and fits every estimand of a
# spec, minutes and CPU-bound, nobody is blocked on it. Its own queue so a
# dedicated pool can serve it later with a values-only change; today the bulk
# pool consumes it next to generation/evaluation/bulk.
ANALYSIS = "analysis"

QUEUES = (
    INTERACTIVE, EMAILS, MAINTENANCE, GENERATION, SLOW_GRADING, EVALUATION, BULK, OCR, ANALYSIS
)

# Retired queue names kept as consumers only while their Redis lists drain.
# The pool-split names ("celery", "default") were dropped 2026-07-30 after
# `LLEN` reached 0 in both namespaces (issue #286). Repopulate this tuple when
# the next queue retirement needs a drain window — the pool checker and tests
# handle it generically.
LEGACY_QUEUES: tuple[str, ...] = ()

# Where a task with no declared queue lands. Deliberately `maintenance` and NOT
# `interactive`: an unrouted task should be slow-and-visible, never a black hole
# (an unconsumed queue) and never a thief of student-facing slots.
DEFAULT_QUEUE = MAINTENANCE

# Queues whose tasks never call a model. A worker consuming only these skips
# preloading the AI provider SDKs (worker_celery.PreloadAIServices). This is a
# memory and start-up optimisation, not a contract: a task here that does call
# a model still works, its process just loads the SDKs on first use.
MODEL_FREE_QUEUES = frozenset({EMAILS, MAINTENANCE})

# --- The table --------------------------------------------------------------
#: The retired evaluation-lane half of a grading on submit with semantic
#: metrics (until core 2.118). Its task only closes a hand-off still queued
#: from before (``tasks.close_retired_heavy_lane``).
HEAVY_LANE_TASK = "tasks.run_single_sample_heavy_metrics"
#: A grading on submit whose judge may need longer than the quick lane's
#: budget (``tasks.run_single_sample_evaluation``, 420 s soft): a custom
#: model whose request timeout exceeds that budget, or an answer whose last
#: grading timed out. Same task body, on its own queue with the evaluation
#: queue's long limits, so the judge's calls are bounded by the model's own
#: limits (``immediate_eval_dispatch.grading_lane``).
SLOW_GRADING_TASK = "tasks.run_single_sample_evaluation_slow"

TASK_QUEUES: dict[str, str] = {
    # --- interactive: a human is waiting on the result right now ---
    "tasks.run_single_sample_evaluation": INTERACTIVE,
    "tasks.update_report_annotations_async": INTERACTIVE,
    # Answers that waited for their task's Bewertungsbogen, graded right after
    # the sheet is confirmed: a short fan-out of run_single_sample_evaluation
    # dispatches while the students wait for their grade.
    "tasks.dispatch_waiting_gradings": INTERACTIVE,
    # An answer whose grading timed out on the quick lane, graded again on
    # the slow lane: one dispatch, seconds.
    "tasks.regrade_timed_out_grading": INTERACTIVE,
    # --- emails: rate-limited, own pool ---
    "emails.send_invitation": EMAILS,
    "emails.send_bulk_invitations": EMAILS,
    "emails.send_notification_batch": EMAILS,
    "emails.send_account_activation": EMAILS,
    # Platform task (it is registered in services/workers/tasks.py) even
    # though only an extension's LMS flow queues it.
    "emails.send_account_link_confirmation": EMAILS,
    # --- maintenance: periodic housekeeping, nobody is blocked ---
    "tasks.recompute_aggregates": MAINTENANCE,
    "tasks.sweep_missing_immediate_evals": MAINTENANCE,
    "tasks.reap_orphaned_evaluation_runs": MAINTENANCE,
    # Batch execution mode: a few API calls to the providers' Batch APIs and
    # the replay sends, every two minutes.
    "tasks.sweep_provider_batches": MAINTENANCE,
    "tasks.cleanup_project_data": MAINTENANCE,
    "tasks.cleanup_api_key_usage_events": MAINTENANCE,
    "tasks.cleanup_expired_refresh_tokens": MAINTENANCE,
    "tasks.purge_stale_wizard_drafts": MAINTENANCE,
    "tasks.sweep_orphan_content_blobs": MAINTENANCE,
    "tasks.move_inline_content_texts": MAINTENANCE,
    # In-app problem reports: one issue-tracker call per report, and the
    # hourly sweep of reports whose first send was lost. Nobody waits on it.
    "tasks.deliver_bug_report": MAINTENANCE,
    "tasks.sweep_pending_bug_reports": MAINTENANCE,
    "tasks.get_supported_metrics": MAINTENANCE,
    # --- generation: one LLM call per task, minutes each ---
    "tasks.generate_response": GENERATION,
    "tasks.generate_llm_responses": GENERATION,
    "tasks.generate_synthetic_data": GENERATION,
    # --- evaluation: orchestrator + the big chord fan-out ---
    "tasks.run_evaluation": EVALUATION,
    "tasks.run_multi_field_evaluation": EVALUATION,  # back-compat alias of the above
    "tasks.evaluate_generation_cell": EVALUATION,
    "tasks.evaluate_annotation_cell": EVALUATION,
    "tasks.finalize_evaluation_run": EVALUATION,
    # Closes a semantic hand-off of a grading on submit queued before core
    # 2.118, where the old messages wait.
    HEAVY_LANE_TASK: EVALUATION,
    # --- slow_grading: a grading on submit by a slow model, with the long
    # limits of the evaluation queue instead of the quick 420 s ---
    SLOW_GRADING_TASK: SLOW_GRADING,
    # --- bulk: long single jobs. NOT on `aux` -- two concurrent exports would
    # block invitation mail, which is the same starvation just relocated.
    "tasks.export_project": BULK,
    # Default only: the import endpoints route small artifacts to
    # `interactive` per send (see import_queue_for_size below).
    "tasks.import_project": BULK,
    # Project purge: minutes for a large project, nobody is blocked on it.
    "tasks.purge_project": BULK,
    # --- analysis: one analysis run of a variant experiment ---
    "tasks.run_analysis": ANALYSIS,
    "tasks.hash_analysis_frame": ANALYSIS,
    "tasks.run_code_validation": ANALYSIS,
}

# Imports up to this size go to `interactive` instead of `bulk`. That covers
# the everyday case: the creation wizard's data step and "Daten importieren"
# with a handful of tasks (Sachverhalt + Musterloesung from a Word file), where
# a person watches a spinner. On `bulk` those waited for one of the four slots
# a generation run or an evaluation chord holds for minutes per task. Bigger
# artifacts (full project exports with thousands of tasks) stay on `bulk`, and
# so does an import whose size is unknown. The task keeps its bulk time limits
# on either queue, because annotations resolve on the task NAME.
INTERACTIVE_IMPORT_MAX_BYTES = 5 * 1024 * 1024


def import_queue_for_size(size_bytes) -> str:
    """Queue for a ``tasks.import_project`` send, from the artifact's size."""
    if isinstance(size_bytes, int) and 0 <= size_bytes <= INTERACTIVE_IMPORT_MAX_BYTES:
        return INTERACTIVE
    return TASK_QUEUES["tasks.import_project"]

# Extension packages route their own tasks: ``get_task_queues()`` ->
# :func:`register_task_queue` at load time (``extension_registry.load_all``
# feeds it in the API and the worker process). Their names are recorded in
# :data:`EXTENSION_REGISTERED_TASK_NAMES` and never appear in this table's
# source. A package task keeps the time limits it sets itself; one that sets
# none gets its queue's limits once the worker has loaded the registry
# (``worker_celery.apply_task_annotations``).

# --- Time limits, per queue class -------------------------------------------
# There were no time limits at all before this, so a wedged provider call could
# hold an execution slot forever. (soft, hard) seconds.
#
# `interactive` is 180/240 for short interactive tasks. Instant grading
# (`tasks.run_single_sample_evaluation`) gets its own budget below, inside the
# frontend's poll ceiling (services/frontend/src/lib/api/evaluations.ts,
# pollImmediateEvaluation) with ~60s of slack for the 2s poller. Note this only
# improves UX because run_single_sample_evaluation catches SoftTimeLimitExceeded
# and marks the EvaluationRun failed -- without that handler the hard kill would
# leave the row `running` and the UI would spin the full 5 minutes anyway.
QUEUE_TIME_LIMITS: dict[str, tuple[int, int]] = {
    INTERACTIVE: (180, 240),
    EMAILS: (60, 90),
    MAINTENANCE: (600, 660),
    GENERATION: (1800, 2100),
    # 3600 hard: a cell is one target x ALL judge-runs of its config — a
    # 12-call multi-judge repeat cell (3 passes x 4 judges, 30-100s/call
    # plus provider retries) legitimately runs 20-40 min. The old 1200s
    # hard limit SIGKILLed such cells without a trace (no rows, no retry,
    # chord never fires -> run stuck 'running'). Stays below the broker
    # visibility_timeout (7200) so acks_late redelivery semantics hold.
    EVALUATION: (3300, 3600),
    SLOW_GRADING: (3300, 3600),
    BULK: (5100, 5400),
    # A 30-page job is ~8 vision calls, three at a time.
    OCR: (600, 660),
    # A frame of ~150k generations with a few hundred fits takes minutes;
    # the hard limit stays below the broker visibility_timeout (7200).
    ANALYSIS: (3300, 3600),
}

# The orchestrator enumerates up to ~6940 cells before dispatching the chord and
# is not itself a cell, so it gets its own budget rather than the cell number.
TASK_TIME_LIMIT_OVERRIDES: dict[str, tuple[int, int]] = {
    "tasks.run_evaluation": (600, 900),
    "tasks.run_multi_field_evaluation": (600, 900),
    # Instant grading of one answer. A Bewertungsbogen judge on a reasoning
    # model (the free tier's gpt-5-mini) quotes a passage for every step and
    # needs roughly two minutes on a long answer, which the interactive 180 s
    # budget cut off. Kept inside the frontend's 540_000 ms poll ceiling
    # (services/frontend/src/lib/api/evaluations.ts, pollImmediateEvaluation)
    # with 60 s of slack so the poller still observes the terminal state.
    "tasks.run_single_sample_evaluation": (420, 480),
}

# How a provider call cut off by a task's deadline names the limit it ran
# into (``ai_services.call_deadline``); other tasks say "the job's time
# limit".
TASK_TIME_LIMIT_NAMES: dict[str, str] = {
    "tasks.run_single_sample_evaluation": "the on-submit time limit",
    SLOW_GRADING_TASK: "the time limit of a slow on-submit grading",
}


# Task names extension packages routed through :func:`register_task_queue`,
# and which package did it. The platform-side routing test accepts these names
# as table entries without a platform task behind them.
EXTENSION_REGISTERED_TASK_NAMES: set[str] = set()
_TASK_OWNERS: dict[str, str] = {}
# Tasks an extension package registered on the worker without routing them
# through its get_task_queues(), and which package did it.
_UNROUTED_EXTENSION_TASKS: dict[str, str] = {}


def register_task_queue(task_name: str, queue: str, owner: str | None = None) -> None:
    """Claim a queue for a task name at import time.

    Extension hook for out-of-tree packages. The queue must already be one of
    :data:`QUEUES`; a genuinely new queue name needs a worker pool to consume it,
    which is a Helm/values decision and cannot be made from Python.

    ``owner`` is the registering package (the registry passes its name). A
    name one package routed may not be re-routed by another: that raises
    :class:`ValueError`. Re-registering under the same owner (a reload) is
    fine, and so is an ownerless call from platform code or tests.
    """
    if queue not in QUEUES:
        raise ValueError(f"{queue!r} is not a declared queue; expected one of {QUEUES}")
    previous_owner = _TASK_OWNERS.get(task_name)
    if previous_owner is not None and owner is not None and previous_owner != owner:
        raise ValueError(
            f"task {task_name!r} is routed by {previous_owner!r}; "
            f"{owner!r} may not re-route it"
        )
    if owner is not None and previous_owner is None and task_name in TASK_QUEUES:
        logger.warning(
            "celery_queues: %s re-routes the platform task %r to %r (was %r)",
            owner,
            task_name,
            queue,
            TASK_QUEUES[task_name],
        )
    TASK_QUEUES[task_name] = queue
    EXTENSION_REGISTERED_TASK_NAMES.add(task_name)
    if owner is not None:
        _TASK_OWNERS[task_name] = owner


def task_owner(task_name: str) -> str | None:
    """The package that routed ``task_name`` through :func:`register_task_queue`."""
    return _TASK_OWNERS.get(task_name)


def note_unrouted_extension_tasks(owner: str, task_names) -> None:
    """Record tasks ``owner`` registered without routing them (worker bootstrap)."""
    for task_name in task_names:
        _UNROUTED_EXTENSION_TASKS[task_name] = owner


def queue_for(task_name: str) -> str:
    """Return the queue for ``task_name``.

    Total function: never raises, so a missing entry can never 500 a request
    path. An unknown name logs a warning and lands on :data:`DEFAULT_QUEUE`;
    a name an extension package owns logs an error instead, since that package
    failed to route its own task.
    """
    queue = TASK_QUEUES.get(task_name)
    if queue is None:
        package = _UNROUTED_EXTENSION_TASKS.get(task_name)
        if package is not None:
            logger.error(
                "celery_queues: task %r of extension package %s has no queue; "
                "falling back to %r. Route it through the package's get_task_queues().",
                task_name,
                package,
                DEFAULT_QUEUE,
            )
            return DEFAULT_QUEUE
        logger.warning(
            "celery_queues: no queue declared for task %r; falling back to %r. "
            "Add it to TASK_QUEUES in services/shared/celery_queues.py.",
            task_name,
            DEFAULT_QUEUE,
        )
        return DEFAULT_QUEUE
    return queue


def time_limits_for(task_name: str) -> tuple[int, int]:
    """Return ``(soft_time_limit, time_limit)`` seconds for ``task_name``."""
    override = TASK_TIME_LIMIT_OVERRIDES.get(task_name)
    if override is not None:
        return override
    return QUEUE_TIME_LIMITS[queue_for(task_name)]


def route_task(name, args=None, kwargs=None, options=None, task=None, **kw):
    """Celery ``task_routes`` callable.

    Used by both ``Celery.send_task`` (via ``app.amqp.router``) and worker-side
    ``apply_async``. Because it routes on the *name*, it also covers task names
    the sending process has not imported -- which is how the API can correctly
    route extension tasks it never registers.

    An explicit ``queue=`` at a call site still wins: celery/app/routes.py does
    ``lpmerge(expand_destination(route), options)`` and lpmerge writes the
    right-hand mapping (the per-send options) over the left. That is deliberate
    here -- it makes this table's rollout a no-op until call sites drop their
    ``queue=`` kwargs, and it keeps an older extended release working against a
    newer platform during the cross-repo deploy window.
    """
    return {"queue": queue_for(name)}


def task_annotations() -> dict[str, dict]:
    """Per-task ``task_annotations``: time limits, plus the email rate limits.

    Built from the table so limits cannot drift away from queue membership.
    """
    annotations: dict[str, dict] = {}
    for task_name in TASK_QUEUES:
        soft, hard = time_limits_for(task_name)
        annotations[task_name] = {"soft_time_limit": soft, "time_limit": hard}

    # Rate limits are token buckets on the worker's Consumer, one per task name
    # per worker INSTANCE and shared by its prefork children (celery 5.6
    # worker/consumer/consumer.py + worker/strategy.py). Concurrency therefore
    # does not multiply the rate, replicas do, which is why the `aux` pool runs
    # a single replica. With the old 2-replica shared pool the effective
    # invitation rate was double the number below.
    #
    # 120/m pairs with INVITATION_FANOUT_SPACING_SECONDS (0.5 s) in
    # services/workers/tasks.py: a 300-address course launch goes out in
    # ~2.5 min instead of the 10 min the old 2 s spacing forced. SendGrid
    # handles far more than this; the binding limit is the plan's DAILY quota,
    # which this does not change.
    annotations["emails.send_invitation"]["rate_limit"] = "120/m"
    # The fan-out task only queues children, so its own rate stays low: it
    # caps how many bulk invites start per minute, not how fast mail goes out.
    annotations["emails.send_bulk_invitations"]["rate_limit"] = "5/m"
    return annotations


def celery_queue_defs():
    """kombu ``Queue`` objects for ``task_queues``.

    Declaring these makes the contract visible to ``celery inspect`` and to
    monitoring. Legacy names are included so they keep a declared home for the
    duration of the drain window.

    Leave ``task_create_missing_queues`` at its default ``True``: celery's
    ``Queues.__missing__`` then auto-creates an undeclared name instead of
    raising ``QueueNotFound``, so a stray or legacy ``queue=`` can never blow up
    a request path.
    """
    from kombu import Queue

    return tuple(Queue(name) for name in QUEUES + LEGACY_QUEUES)
