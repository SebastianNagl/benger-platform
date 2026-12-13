"""Fail batch evaluation runs whose orchestrator died before it dispatched.

``tasks.run_evaluation`` sets its run to ``running`` when it starts and hands
the work to the cell chord only after its setup (judge runs, the cell plan,
the MoverScore corpus), stamping ``eval_metadata.dispatched_at`` once the
chord is published.
Its message is acknowledged when a worker receives it, so a process killed in
between (by the kernel OOM killer, the hard time limit, or a pod deleted
without a warm shutdown) leaves a ``running`` row that nothing will finish:
no exception handler runs, and no message is redelivered. After dispatch this
cannot happen, because the cells and the finalize callback are ``acks_late``
and come back after a lost worker.

The orchestrator stamps ``orchestrator_started_at`` from the database clock
when it starts. Its hard time limit bounds how long it can run, so a run that
has not dispatched since that stamp once the limit and a grace period have
passed has no orchestrator left, and :func:`reap` marks it failed. Runs set
``running`` by a release without the stamp are left alone: nothing tells when
their orchestrator started.
"""

import logging
from datetime import datetime, timedelta

from celery_queues import time_limits_for

logger = logging.getLogger(__name__)

ORCHESTRATOR_TASK = "tasks.run_evaluation"
STARTED_KEY = "orchestrator_started_at"
DISPATCHED_KEY = "dispatched_at"
# Covers the moment between the task's start (when its time limit starts to
# run) and the stamp, and a beat tick that fires a little early.
GRACE = timedelta(minutes=5)
ERROR_MESSAGE = (
    "The evaluation worker stopped while preparing this run, before it "
    "started grading (most likely it ran out of memory or was restarted). "
    "No cell was graded in this attempt. Start the evaluation again."
)


def lease() -> timedelta:
    """How long after its start an orchestrator can still be alive."""
    return timedelta(seconds=time_limits_for(ORCHESTRATOR_TASK)[1]) + GRACE


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def is_orphaned(eval_metadata, now: datetime) -> bool:
    """True when the run's latest orchestrator started more than
    :func:`lease` ago and has not dispatched since. ``now`` is the database
    clock, like both stamps."""
    meta = eval_metadata if isinstance(eval_metadata, dict) else {}
    started = _timestamp(meta.get(STARTED_KEY))
    if started is None:
        return False
    dispatched = _timestamp(meta.get(DISPATCHED_KEY))
    if dispatched is not None and dispatched >= started:
        return False
    return now - started > lease()


def reap(db) -> list:
    """Mark every orphaned ``running`` batch run failed, one committed row
    at a time, and return the runs it failed. Each row is re-checked under a
    row lock, so a run that dispatched or ended meanwhile is left alone."""
    from models import EvaluationRun
    from sqlalchemy import func

    now = db.query(func.now()).scalar()
    candidates = [
        run_id
        for run_id, meta in db.query(EvaluationRun.id, EvaluationRun.eval_metadata).filter(
            EvaluationRun.status == "running"
        )
        if is_orphaned(meta, now)
    ]
    db.rollback()
    reaped = []
    for run_id in candidates:
        run = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == run_id)
            .with_for_update()
            .first()
        )
        if run is None or run.status != "running" or not is_orphaned(run.eval_metadata, now):
            db.rollback()
            continue
        run.status = "failed"
        run.error_message = ERROR_MESSAGE
        run.completed_at = now
        db.commit()
        logger.error(
            "Evaluation %s failed: its orchestrator started at %s and never "
            "dispatched; the worker process was lost.",
            run_id,
            (run.eval_metadata or {}).get(STARTED_KEY),
        )
        reaped.append(run)
    return reaped
