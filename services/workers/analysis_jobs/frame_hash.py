"""Hash one analysis frame without running the analysis.

``tasks.hash_analysis_frame(check_id)`` calls :func:`hash_frame_impl`: it
claims an ``analysis_frame_hashes`` row, builds the frame of its spec from the
database through the same path an analysis run takes
(:func:`analysis_jobs.service.read_frame`: observations, lookup tables, judge
codes, the coders, the code validations) and records the frame's content hash,
row count and counts. Nothing is fitted or stored, so the answer comes in
about the time a run needs to read its data, and the hash equals the
``frame_hash`` a run of the same spec over the same data would record.
Idempotent for a redelivered message: a finished row is left alone.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _claim(db, check_id: str):
    from models import AnalysisFrameHash

    row = (
        db.query(AnalysisFrameHash).filter(AnalysisFrameHash.id == check_id).with_for_update().first()
    )
    if row is None or row.status not in ("pending", "running"):
        db.rollback()
        return None
    row.status = "running"
    row.error_message = None
    db.commit()
    return row


def _fail(db, check_id: str, message: str) -> None:
    from models import AnalysisFrameHash

    db.rollback()
    row = db.query(AnalysisFrameHash).filter(AnalysisFrameHash.id == check_id).first()
    if row is None or row.status not in ("pending", "running"):
        db.rollback()
        return
    row.status = "failed"
    row.error_message = message
    row.completed_at = _now()
    db.commit()


def hash_frame_impl(check_id: str, *, session_factory=None) -> Dict[str, Any]:
    if session_factory is None:
        from database import SessionLocal as session_factory  # noqa: N813
    db = session_factory()
    try:
        row = _claim(db, check_id)
        if row is None:
            logger.info("hash_analysis_frame: %s is missing or finished; nothing to do", check_id)
            return {"check_id": check_id, "status": "skipped"}
        from feature_flags import FEATURE_DISABLED_MESSAGE, VARIANT_EXPERIMENTS
        from feature_flags.worker import feature_disabled_result, flag_enabled_or_default

        if not flag_enabled_or_default(db, row.created_by, VARIANT_EXPERIMENTS):
            _fail(db, check_id, FEATURE_DISABLED_MESSAGE)
            return {"check_id": check_id, **feature_disabled_result(VARIANT_EXPERIMENTS)}
        try:
            import extension_activation

            with extension_activation.use_context(
                user_id=row.created_by, project_id=row.project_id, kind=extension_activation.KIND_TASK
            ):
                return _hash(db, row)
        except Exception as exc:  # noqa: BLE001 - every failure ends the request
            logger.error("hash_analysis_frame: %s failed: %s", check_id, exc, exc_info=True)
            from analysis_jobs.service import public_error

            _fail(db, check_id, public_error(exc, check_id))
            return {"check_id": check_id, "status": "failed"}
    finally:
        db.close()


def _hash(db, row) -> Dict[str, Any]:
    from analysis.db_source import check_input_projects
    from analysis.frame import frame_models
    from analysis.version import ENGINE_VERSION
    from analysis_jobs.service import read_frame

    read = read_frame(db, row)
    built = read.built
    check_input_projects(db, row)
    counts = dict(built.counts)
    counts.update(read.source_counts)
    row.frame_hash = built.hash
    row.frame_rows = int(len(built.frame))
    row.frame_counts = counts
    row.engine_version = ENGINE_VERSION
    row.resolved_inputs = {
        "projects": [p["project_id"] for p in row.normalized_spec["inputs"].get("projects") or []],
        "lookups": read.resolved_lookups,
        "models": frame_models(built.frame),
    }
    row.codes = read.codes or None
    row.warnings = built.warnings
    row.status = "completed"
    row.completed_at = _now()
    db.commit()
    logger.info("hash_analysis_frame: %s completed: %d rows, frame %s", row.id, row.frame_rows, built.hash[:12])
    return {"check_id": row.id, "status": "completed", "frame_hash": built.hash}


def fail_escaped_hash(check_id: str, exc: BaseException, *, session_factory=None) -> Dict[str, Any]:
    """Mark a request failed when the task body raised before its handler."""
    logger.error("hash_analysis_frame: %s raised outside its handler: %s", check_id, exc, exc_info=True)
    try:
        if session_factory is None:
            from database import SessionLocal as session_factory  # noqa: N813
        db = session_factory()
        try:
            from analysis_jobs.service import public_error

            _fail(db, check_id, public_error(exc, check_id))
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        logger.exception("hash_analysis_frame: could not mark %s failed", check_id)
    return {"check_id": check_id, "status": "failed"}
