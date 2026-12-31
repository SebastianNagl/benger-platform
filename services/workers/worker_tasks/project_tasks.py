"""Project-level Celery tasks: supported metrics, project data cleanup, report annotations, export, import and purge.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import os
from typing import Any, Dict, Optional

import tasks
from worker_celery import app


@app.task(name="tasks.get_supported_metrics")
def get_supported_metrics(task_type: str = None) -> Dict[str, Any]:
    """
    Get supported metrics for a task type or all task types.

    Args:
        task_type: Specific task type (optional)

    Returns:
        Dictionary with supported metrics
    """
    try:
        if task_type:
            metrics = tasks.evaluator_registry.get_supported_metrics(task_type)
            return {"status": "success", "task_type": task_type, "metrics": metrics}
        else:
            # Get metrics for all supported task types
            all_metrics = {}
            for task_type in tasks.evaluator_registry.get_supported_task_types():
                all_metrics[task_type] = tasks.evaluator_registry.get_supported_metrics(task_type)

            return {
                "status": "success",
                "supported_task_types": tasks.evaluator_registry.get_supported_task_types(),
                "metrics_by_task_type": all_metrics,
            }

    except Exception as e:
        tasks.logger.error(f"Error getting supported metrics: {str(e)}")
        return {"status": "error", "message": str(e)}


@app.task(name="tasks.cleanup_project_data")
def cleanup_project_data(project_id: str) -> Dict[str, Any]:
    """Clean up project data from Redis (updated for project-based system)."""
    try:
        # Use test Redis database (db=1) when testing
        if os.getenv("TESTING") == "true":
            redis_url = "redis://localhost:6379/1"
        else:
            redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        r = tasks.redis.from_url(redis_url)

        # Clean up project data (updated for new project-based system)
        keys_to_delete = [
            f"project:{project_id}",  # New project-based key format
            f"task:{project_id}",  # Legacy key format for backward compatibility
        ]

        deleted_keys = 0
        for key in keys_to_delete:
            result = r.delete(key)
            deleted_keys += result

        tasks.logger.info(f"Cleaned up project data for {project_id}")
        return {"status": "success", "project_id": project_id, "deleted_keys": deleted_keys}
    except Exception as e:
        tasks.logger.error(f"Error cleaning up project data: {str(e)}")
        return {"status": "error", "project_id": project_id, "message": str(e)}


@app.task(name="tasks.update_report_annotations_async", bind=True)
def update_report_annotations_async(self, project_id: str):
    """Refresh a project's report annotation section off the request thread.

    The API dispatches this on every POST /annotations. Without coalescing,
    a 20-annotator burst yields 20 identical-shape COUNT + GROUP BY recomputes
    — wasteful and queue-saturating. We use the leader/follower pattern:

    * Leader: SETNX a per-project Redis lock; if we get it, run the compute.
    * Follower: if we can't get the lock, set a `pending` flag and return.
    * Tail check: the leader inspects the `pending` flag on its way out;
      if set, re-enqueue itself once so the most recent submit is reflected.

    Result: at most one in-flight recompute per project, with a guaranteed
    final run that observes the latest submitted state. Bounded queue
    pressure regardless of submit rate.
    """
    from report_service import update_report_annotations_section

    lock_key = f"lock:report_annotations:{project_id}"
    pending_key = f"pending:report_annotations:{project_id}"
    lock_ttl_seconds = 60  # generous ceiling on a single-project recompute

    try:
        rc = tasks.redis.from_url(tasks.app.conf.broker_url)
    except Exception as exc:
        tasks.logger.warning(
            "update_report_annotations_async: redis unavailable (%s); "
            "proceeding without coalescing",
            exc,
        )
        rc = None

    have_lock = False
    if rc is not None:
        have_lock = bool(rc.set(lock_key, "1", nx=True, ex=lock_ttl_seconds))
        if not have_lock:
            # Another task holds the lock for this project. Record that a
            # newer event arrived so the holder re-runs on its way out.
            try:
                rc.set(pending_key, "1", ex=lock_ttl_seconds * 2)
            except Exception:
                pass
            return {"status": "skipped", "project_id": project_id}

    db = tasks.SessionLocal()
    try:
        update_report_annotations_section(db, project_id)
        result: dict = {"status": "ok", "project_id": project_id}
    except Exception as exc:
        tasks.logger.error("update_report_annotations_async failed: %s", exc)
        result = {"status": "error", "project_id": project_id, "error": str(exc)}
    finally:
        db.close()

    if rc is not None and have_lock:
        try:
            # Tail check: did a follower mark this project dirty while we ran?
            # If so, fire one more pass so the latest submit is reflected.
            had_pending = bool(rc.delete(pending_key))
        except Exception:
            had_pending = False
        try:
            rc.delete(lock_key)
        except Exception:
            pass
        if had_pending:
            try:
                tasks.app.send_task(
                    "tasks.update_report_annotations_async",
                    args=[project_id],
                )
            except Exception as exc:
                tasks.logger.warning(
                    "update_report_annotations_async: re-enqueue failed: %s", exc
                )

    return result


# ─────────────────────────────────────────────────────────────────────────────
# Async project export → object storage (issue #158)
#
# The synchronous GET /export streamed the whole project through the API
# request thread; on the Benchathon project (~400MB of JSON) that OOMKilled
# the benger-api pod (exit 137, both replicas). This task moves the bulk data
# plane off the request path: it streams the same export generator
# chunk-by-chunk into object storage as a multipart upload, so worker peak RAM
# is bounded by one ~8MB part plus one generator batch regardless of project
# size. The client later downloads via a presigned URL (see the
# /exports/{job_id}/download endpoint), bypassing the API and the browser-RAM
# Blob entirely.
# ─────────────────────────────────────────────────────────────────────────────

@app.task(
    name="tasks.export_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def export_project(self, job_id: str, method_answer: Any = None) -> Dict[str, Any]:
    try:
        return tasks.export_project_impl(self, job_id, method_answer=method_answer)
    except Exception as exc:
        # The body handles its own failures; this catches what raises before
        # its try (a lazy import, the session), which would leave the job
        # pending for good and its poller spinning (rubric e2e D01).
        return tasks._fail_escaped_job_impl("export", job_id, exc)


@app.task(
    name="tasks.import_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def import_project(
    self,
    job_id: str,
    model_id_map: Optional[Dict[str, str]] = None,
    mode: Optional[str] = None,
    dry_run: bool = False,
    reimport: bool = False,
) -> Dict[str, Any]:
    try:
        return tasks.import_project_impl(
            self,
            job_id,
            model_id_map=model_id_map,
            mode=mode,
            dry_run=dry_run,
            reimport=reimport,
        )
    except Exception as exc:
        # See export_project: a failure before the body's own try (such as an
        # ImportError of a stale worker) still marks the job failed.
        return tasks._fail_escaped_job_impl("import", job_id, exc)


def _fail_import_job(db, job_id: str, message: str) -> Optional[bool]:
    return tasks._fail_import_job_impl(db, job_id, message)


# Irreversible purge of a soft-deleted project (superadmin action). A large
# project needs minutes (the task_evaluations TOAST dominates), which the API's
# 15 s statement timeout never allowed, so the API queues this job and the
# shared runner deletes in short batches, recording progress on the job row.
@app.task(
    name="tasks.purge_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def purge_project(self, job_id: str) -> Dict[str, Any]:
    from project_purge import run_project_purge_job

    db = tasks.SessionLocal()
    try:
        result = run_project_purge_job(db, job_id)
    finally:
        db.close()
    # The texts only the purged rows referenced go with them.
    try:
        tasks.app.send_task("tasks.sweep_orphan_content_blobs")
    except Exception:
        tasks.logger.warning("purge_project %s: could not queue the content blob sweep", job_id)
    return result
