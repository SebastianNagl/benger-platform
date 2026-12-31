"""Maintenance Celery tasks (beat and sweeps): aggregates, retention cleanups, reaping, provider batches, wizard drafts and content blobs.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import os
from typing import Any, Dict, List, Optional

import tasks
from worker_celery import app


@app.task(name="tasks.recompute_aggregates", bind=True)
def recompute_aggregates(self):
    """Refresh the precomputed leaderboard + project-summary tables.

    Runs hourly via beat (see `app.conf.beat_schedule`) and can be triggered
    ad-hoc. Coalesces concurrent runs with a Redis lock so a burst of triggers
    collapses to a single execution.

    The heavy SQL lives in `services/shared/aggregate_summaries.py`; this is
    the Celery entry point. The leaderboard part aggregates in Postgres and
    only pulls per-(model, metric) summary rows, so worker memory does not
    grow with the task_evaluations table. Before 2026-09-17 it pulled every
    metric value into Python: at 390k task_evaluations a run took ~460 s and
    got the 1 GiB aux worker OOM-killed.
    """
    # aggregate_summaries lives in /shared (moved 2026-05-20 — see module
    # docstring). Worker has /shared on sys.path via the early bootstrap
    # block in this file; before the move this import resolved to a
    # nonexistent `services/` package and the task silently ModuleNotFound'd
    # on every beat, leaving project_summaries empty in every environment.
    from datetime import datetime as _dt

    from aggregate_summaries import (
        recompute_llm_leaderboard_scores,
        recompute_project_summaries,
    )

    lock_key = "lock:recompute_aggregates"
    lock_ttl_seconds = 600  # 10 min — generous ceiling on a normal run

    try:
        rc = tasks.redis.from_url(tasks.app.conf.broker_url)
    except Exception as exc:
        tasks.logger.warning(
            "recompute_aggregates: redis unavailable for coalescing lock (%s); "
            "proceeding without dedup",
            exc,
        )
        rc = None

    have_lock = False
    if rc is not None:
        # SET NX EX -- only this caller proceeds if no other run is in flight.
        have_lock = bool(rc.set(lock_key, "1", nx=True, ex=lock_ttl_seconds))
        if not have_lock:
            tasks.logger.info("recompute_aggregates: another run holds the lock; skipping")
            return {"status": "skipped", "reason": "another_run_in_progress"}

    db = tasks.SessionLocal()
    try:
        started = _dt.now()
        ps_upserts = recompute_project_summaries(db)
        lls_upserts = recompute_llm_leaderboard_scores(db)
        elapsed = (_dt.now() - started).total_seconds()
        tasks.logger.info(
            "recompute_aggregates: project_summaries=%d llm_leaderboard_scores=%d elapsed=%.1fs",
            ps_upserts,
            lls_upserts,
            elapsed,
        )
        return {
            "status": "success",
            "project_summaries_upserted": ps_upserts,
            "llm_leaderboard_scores_upserted": lls_upserts,
            "elapsed_seconds": elapsed,
        }
    except Exception as exc:
        tasks.logger.error("recompute_aggregates failed: %s", exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()
        if rc is not None and have_lock:
            try:
                rc.delete(lock_key)
            except Exception:
                pass


#: Rows per DELETE statement of the usage retention task.
API_USAGE_CLEANUP_BATCH = 10000


def _api_usage_retention_days() -> int:
    try:
        days = int(os.getenv("API_USAGE_RETENTION_DAYS", "400"))
    except ValueError:
        days = 400
    return max(days, 1)


def build_delete_api_usage_batch(cutoff, batch_size: int):
    """One bounded DELETE of usage events older than ``cutoff`` (oldest
    ids first, so a long backlog is worked off in short transactions)."""
    from sqlalchemy import delete, select

    from models import ApiKeyUsageEvent

    victims = (
        select(ApiKeyUsageEvent.id)
        .where(ApiKeyUsageEvent.created_at < cutoff)
        .order_by(ApiKeyUsageEvent.id)
        .limit(batch_size)
        .scalar_subquery()
    )
    return delete(ApiKeyUsageEvent).where(ApiKeyUsageEvent.id.in_(victims))


@app.task(name="tasks.cleanup_api_key_usage_events", bind=True)
def cleanup_api_key_usage_events(self, retention_days: Optional[int] = None):
    """Daily retention for ``api_key_usage_events`` (access-key request log).

    Deletes rows older than ``API_USAGE_RETENTION_DAYS`` (default 400) in
    batches of ``API_USAGE_CLEANUP_BATCH``, committing after each batch.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    days = retention_days or _api_usage_retention_days()
    cutoff = _dt.now(timezone.utc) - timedelta(days=days)
    db = tasks.SessionLocal()
    deleted = 0
    try:
        while True:
            result = db.execute(build_delete_api_usage_batch(cutoff, tasks.API_USAGE_CLEANUP_BATCH))
            db.commit()
            count = result.rowcount or 0
            deleted += count
            if count < tasks.API_USAGE_CLEANUP_BATCH:
                break
        tasks.logger.info(
            "cleanup_api_key_usage_events: deleted %d row(s) older than %s", deleted, cutoff
        )
        return {"deleted": deleted, "cutoff": cutoff.isoformat(), "retention_days": days}
    except Exception as e:
        db.rollback()
        tasks.logger.error(f"cleanup_api_key_usage_events failed: {e}")
        raise
    finally:
        db.close()


#: Rows per DELETE statement of the session token retention task.
REFRESH_TOKEN_CLEANUP_BATCH = 10000
#: An expired refresh token is kept this long, then deleted with the browser
#: and client address it recorded. A rotated token is only needed to spot its
#: reuse while it could still be presented, i.e. until it expires.
REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS = 1


def build_delete_refresh_token_batch(cutoff, batch_size: int):
    """One bounded DELETE of refresh tokens that expired before ``cutoff``."""
    from sqlalchemy import delete, select

    from models import RefreshToken

    victims = (
        select(RefreshToken.id)
        .where(RefreshToken.expires_at < cutoff)
        .order_by(RefreshToken.expires_at)
        .limit(batch_size)
        .scalar_subquery()
    )
    return delete(RefreshToken).where(RefreshToken.id.in_(victims))


@app.task(name="tasks.cleanup_expired_refresh_tokens", bind=True)
def cleanup_expired_refresh_tokens(self):
    """Daily retention for ``refresh_tokens`` (sign-in sessions).

    Each row records the browser and the client address of a session. An
    expired one can no longer sign anybody in, so it is deleted a day after
    its expiry (``REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS``), in batches of
    ``REFRESH_TOKEN_CLEANUP_BATCH``, committing after each batch. Before this
    task existed nothing deleted them.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    cutoff = _dt.now(timezone.utc) - timedelta(days=REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS)
    db = tasks.SessionLocal()
    deleted = 0
    try:
        while True:
            result = db.execute(
                build_delete_refresh_token_batch(cutoff, tasks.REFRESH_TOKEN_CLEANUP_BATCH)
            )
            db.commit()
            count = result.rowcount or 0
            deleted += count
            if count < tasks.REFRESH_TOKEN_CLEANUP_BATCH:
                break
        tasks.logger.info(
            "cleanup_expired_refresh_tokens: deleted %d token(s) expired before %s",
            deleted,
            cutoff,
        )
        return {"deleted": deleted, "cutoff": cutoff.isoformat()}
    except Exception as e:
        db.rollback()
        tasks.logger.error(f"cleanup_expired_refresh_tokens failed: {e}")
        raise
    finally:
        db.close()


@app.task(name="tasks.reap_orphaned_evaluation_runs", bind=True)
def reap_orphaned_evaluation_runs(self) -> Dict[str, Any]:
    """Fail batch runs whose orchestrator was killed before it dispatched.

    A killed ``run_evaluation`` (OOM kill, hard time limit) runs no handler
    and is not redelivered, so its run stayed ``running`` forever
    (shared/orphaned_evaluation_runs.py). Each run this fails is settled
    like a run whose finalize crashed: its judge runs from their rows, its
    batch rows, and a failure notification.
    """
    from orphaned_evaluation_runs import reap

    db = tasks.SessionLocal()
    try:
        runs = reap(db)
        for run in runs:
            try:
                tasks._finalize_judge_runs_by_rows(db, run.id)
            except Exception:
                db.rollback()
                tasks.logger.exception(f"judge runs of orphaned run {run.id} not settled")
            tasks._settle_batch_rows_of_ended_run(db, run.id)
            tasks._notify_evaluation_failed(db, run)
        return {"failed": [run.id for run in runs]}
    finally:
        db.close()


def _send_batch_replays(run_kind: str, run_id: str, items: List[Dict[str, Any]], group: str) -> None:
    """Send the cells or trials whose provider batch calls have all ended
    again (``provider_batches.redispatch_ended``): an evaluation run's cells
    as one chord into ``finalize_evaluation_run`` (which settles
    ``group``), a generation's trials one by one."""
    if run_kind == "evaluation":
        from celery import chord

        header = [tasks.app.signature(item["task"], kwargs=item.get("kwargs") or {}) for item in items]
        chord(header)(
            tasks.finalize_evaluation_run.signature(
                kwargs={"evaluation_id": run_id, "batch_replay_group": group}
            )
        )
        return
    for item in items:
        tasks.app.send_task(item["task"], args=item.get("args") or [], kwargs=item.get("kwargs") or {})


@app.task(name="tasks.sweep_provider_batches", bind=True)
def sweep_provider_batches(self) -> Dict[str, Any]:
    """Beat sweep of the batch execution mode (``provider_batches.sweep``):
    read the provider batch jobs that ended, send their cells and trials
    again, submit the calls that wait, drop old rows."""
    import provider_batches

    db = tasks.SessionLocal()
    try:
        return provider_batches.sweep(db, _send_batch_replays)
    finally:
        db.close()


@app.task(name="tasks.sweep_missing_immediate_evals", bind=True)
def sweep_missing_immediate_evals(self, min_age_minutes: int = 15):
    """Hourly server-side backstop for the client-fired KI-Votum.

    Immediate evaluation is normally produced on submit (the on_annotation_created
    hook, the strict-timer auto-submit worker, or the client POST). This sweep is
    the last safety net: it scans every immediate-eval project and re-dispatches a
    grade for any annotation that still has none (lost client POST, worker crash,
    etc.). Idempotent — ``ensure_immediate_evaluation`` skips annotations that
    already carry a grade or an in-flight run. ``min_age_minutes`` skips very
    recent submits (via the scan cutoff) so an in-flight client eval isn't raced.

    A grading the billing policy refuses keeps its one blocked run (the check
    only refreshes it) and is dispatched on the first sweep after the block
    is lifted; ``blocked`` counts those annotations.

    ``scan_ungraded`` leaves out annotations with nothing to grade (empty
    answer, no graded field), so they are never dispatched. An annotation
    whose earlier sweep runs all ended without a grade (a judge outage) is
    retried up to ``SWEEP_MAX_ATTEMPTS`` times; ``capped`` counts the ones
    past that. A manual retrigger is not affected by the cap.

    An annotation whose newest grading failed only because no API key
    resolved for its judges is not retried (``key_missing`` counts them):
    retrying cannot succeed until someone adds a key, and the project owner
    was notified when the grading failed.

    An annotation whose last grading timed out is retried on the slow lane
    (``immediate_eval_dispatch.grading_lane``), with the judge's own time
    limits, a partly graded one only for the configs still without a grade;
    once ``SLOW_LANE_MAX_TIMEOUTS`` gradings on the slow lane timed out, it
    is left alone (``timed_out`` counts those).

    First it fails the gradings whose worker was lost
    (``immediate_eval_dispatch.reap_lost_immediate_runs``, ``lost`` counts
    them), so their answers are graded again in the same pass.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    from immediate_eval_dispatch import (
        OUTCOME_BLOCKED,
        OUTCOME_DISPATCHED,
        SLOW_LANE_MAX_TIMEOUTS,
        SWEEP_MAX_ATTEMPTS,
        SWEEP_TRIGGER,
        ensure_immediate_evaluation_outcome,
        judge_key_missing_annotations,
        reap_lost_immediate_runs,
        scan_ungraded,
        slow_lane_timeout_counts,
        sweep_attempt_counts,
    )
    from project_models import Project

    db = tasks.SessionLocal()
    cutoff = _dt.now(timezone.utc) - timedelta(minutes=min_age_minutes)
    scanned_projects = dispatched = blocked = capped = key_missing = timed_out = 0
    try:
        lost_runs = reap_lost_immediate_runs(db)
        for run_id in lost_runs:
            try:
                tasks._finalize_judge_runs_by_rows(db, run_id)
            except Exception:
                db.rollback()
                tasks.logger.exception(f"judge runs of lost immediate run {run_id} not settled")
            tasks._run_grading_finalize_hook(run_id, False)
        projects = (
            db.query(Project)
            .filter(
                Project.immediate_evaluation_enabled == True,  # noqa: E712
                Project.deleted_at.is_(None),
            )
            .all()
        )
        for project in projects:
            candidates, _partials = scan_ungraded(db, project, cutoff=cutoff)
            if not candidates:
                continue
            scanned_projects += 1
            attempts = sweep_attempt_counts(db, project.id)
            candidate_ids = [a.id for a, _t in candidates]
            no_key = judge_key_missing_annotations(db, project.id, candidate_ids)
            slow_timeouts = slow_lane_timeout_counts(
                db, project.id, [a for a, _t in candidates]
            )
            for annotation, task in candidates:
                if str(annotation.id) in no_key:
                    key_missing += 1
                    continue
                if slow_timeouts.get(str(annotation.id), 0) >= SLOW_LANE_MAX_TIMEOUTS:
                    timed_out += 1
                    continue
                if attempts.get(str(annotation.id), 0) >= SWEEP_MAX_ATTEMPTS:
                    capped += 1
                    continue
                try:
                    # cutoff already applied in scan_ungraded → no min-age here.
                    outcome = ensure_immediate_evaluation_outcome(
                        db, project, task, annotation,
                        trigger=SWEEP_TRIGGER,
                    )
                    if outcome.status == OUTCOME_DISPATCHED:
                        dispatched += 1
                    elif outcome.status == OUTCOME_BLOCKED:
                        blocked += 1
                except Exception as exc:  # noqa: BLE001
                    tasks.logger.warning(
                        "sweep_missing_immediate_evals: annotation %s failed: %s",
                        annotation.id, exc,
                    )
                    db.rollback()
        tasks.logger.info(
            "sweep_missing_immediate_evals: projects_with_gaps=%d dispatched=%d "
            "blocked=%d capped=%d key_missing=%d timed_out=%d lost=%d",
            scanned_projects, dispatched, blocked, capped, key_missing, timed_out,
            len(lost_runs),
        )
        return {
            "status": "success",
            "projects_with_gaps": scanned_projects,
            "dispatched": dispatched,
            "blocked": blocked,
            "capped": capped,
            "key_missing": key_missing,
            "timed_out": timed_out,
            "lost": len(lost_runs),
        }
    except Exception as exc:
        tasks.logger.error("sweep_missing_immediate_evals failed: %s", exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


@app.task(name="tasks.dispatch_waiting_gradings", bind=True)
def dispatch_waiting_gradings(self, task_id: str):
    """Grade the answers of a task that waited for its Bewertungsbogen.

    Queued by ``immediate_eval_dispatch.queue_waiting_gradings`` once a sheet
    of the task became usable (the extended edition does it when a sheet is
    confirmed). The hourly sweep stays the backstop if this never runs.
    """
    from immediate_eval_dispatch import dispatch_waiting_gradings as _dispatch_waiting

    db = tasks.SessionLocal()
    try:
        return {"status": "success", **_dispatch_waiting(db, task_id)}
    except Exception as exc:
        tasks.logger.error("dispatch_waiting_gradings(%s) failed: %s", task_id, exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


# Creation-wizard drafts nobody changed for 30 days (wizard_drafts.
# WIZARD_DRAFT_RETENTION) are discarded like the wizard's "Discard draft":
# deleted_at is stamped and the batched purge below is queued. Discarded
# drafts whose purge never finished get it queued again. Daily, via beat.
@app.task(name="tasks.purge_stale_wizard_drafts", bind=True)
def purge_stale_wizard_drafts(self) -> Dict[str, Any]:
    from wizard_drafts import purge_stale_wizard_drafts as sweep

    db = tasks.SessionLocal()
    try:
        result = sweep(
            db, lambda job_id: tasks.app.send_task("tasks.purge_project", args=[job_id])
        )
        tasks.logger.info(
            "purge_stale_wizard_drafts: %d discarded, %d purge(s) queued",
            len(result["stamped"]),
            len(result["purge_queued"]),
        )
        return result
    except Exception:
        db.rollback()
        tasks.logger.exception("purge_stale_wizard_drafts failed")
        raise
    finally:
        db.close()


# The texts rows written before migration 210 still hold inline move into
# content_blobs (content_blobs.move_inline_texts): every ten minutes via beat,
# a no-op once the partial indexes of those rows are empty. A run stops after
# its budget and the next one goes on; two runs at once only split the rows
# (each batch skips the rows another holds).
MOVE_INLINE_TEXTS_BUDGET_SECONDS = 300


@app.task(name="tasks.move_inline_content_texts", bind=True)
def move_inline_content_texts(self) -> Dict[str, Any]:
    import content_blobs

    db = tasks.SessionLocal()
    try:
        moved = content_blobs.move_inline_texts(db, budget_seconds=MOVE_INLINE_TEXTS_BUDGET_SECONDS)
    except Exception:
        db.rollback()
        tasks.logger.exception("move_inline_content_texts failed")
        raise
    finally:
        db.close()
    if any(moved.values()):
        tasks.logger.info("move_inline_content_texts: moved %s", moved)
    return {"moved": moved}


# Stored texts no row references any more (content_blobs.sweep_orphans):
# daily via beat, and after every project purge.
@app.task(name="tasks.sweep_orphan_content_blobs", bind=True)
def sweep_orphan_content_blobs(self) -> Dict[str, Any]:
    import content_blobs

    db = tasks.SessionLocal()
    try:
        deleted = content_blobs.sweep_orphans(db)
    except Exception:
        db.rollback()
        tasks.logger.exception("sweep_orphan_content_blobs failed")
        raise
    finally:
        db.close()
    if deleted:
        tasks.logger.info("sweep_orphan_content_blobs: deleted %d unreferenced text(s)", deleted)
    return {"deleted": deleted}
