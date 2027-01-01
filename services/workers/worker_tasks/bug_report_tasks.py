"""Bug report delivery Celery tasks.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict

import tasks
from worker_celery import app


# In-app problem reports (services/shared/bug_reports.py): one attempt to
# create the report's issue. Transient errors (network, 5xx, rate limits)
# retry with back-off up to MAX_DELIVERY_RETRIES times; the report records
# the issue URL or the last error. Without a configured target the report is
# only kept (status ``stored``).
@app.task(
    name="tasks.deliver_bug_report",
    bind=True,
    acks_late=True,
    max_retries=None,
)
def deliver_bug_report(self, report_id: str) -> Dict[str, Any]:
    import bug_reports

    retries = self.request.retries or 0
    db = tasks.SessionLocal()
    try:
        outcome = bug_reports.deliver_report(
            db, report_id, final=retries >= bug_reports.MAX_DELIVERY_RETRIES
        )
    except Exception:
        db.rollback()
        tasks.logger.exception("deliver_bug_report %s failed", report_id)
        raise
    finally:
        db.close()
    if outcome.retry:
        raise self.retry(countdown=bug_reports.retry_countdown(retries))
    return {"report_id": report_id, "status": outcome.state, "error": outcome.error}


# Pending problem reports untouched for an hour (their first send was lost)
# are queued again. Hourly, via beat.
@app.task(name="tasks.sweep_pending_bug_reports", bind=True)
def sweep_pending_bug_reports(self) -> Dict[str, Any]:
    import bug_reports

    db = tasks.SessionLocal()
    try:
        queued = bug_reports.requeue_stale(
            db, lambda report_id: tasks.app.send_task("tasks.deliver_bug_report", args=[report_id])
        )
    finally:
        db.close()
    if queued:
        tasks.logger.info("sweep_pending_bug_reports: %d delivery(ies) queued again", len(queued))
    return {"queued": queued}
