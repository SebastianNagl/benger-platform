"""Storing an annotation submission from the API.

:func:`persist_annotation_submission` is the API's submit, shared by the
``POST /tasks/{task_id}/annotations`` endpoint and overlays that submit on
someone's behalf (the extended solution upload). The persistence core it
runs lives in ``shared/annotation_submission.py`` so server-side writers
(workers) share it too; this module adds the API's follow-ups.
"""

import logging
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from project_models import Annotation, Project, Task
from project_schemas import AnnotationCreate
from utils.assignment_helpers import (
    mark_assignment_completed as _mark_assignment_completed,
)

logger = logging.getLogger(__name__)


def queue_report_refresh(project_id: str) -> None:
    """Refresh the report's annotation section off the request thread.

    Dispatched to Celery so a save never pays for a COUNT + GROUP BY across
    every annotation of the project; the report view expects eventual
    consistency. A failed dispatch is logged and never fails the write.
    """
    try:
        from celery_client import get_celery_app

        get_celery_app().send_task(
            "tasks.update_report_annotations_async", args=[project_id]
        )
    except Exception as e:
        logger.warning(f"Failed to enqueue report annotations update: {e}")


def persist_annotation_submission(
    db: Session,
    *,
    task: Task,
    project: Optional[Project],
    user_id: str,
    annotation: AnnotationCreate,
) -> Annotation:
    """Store ``annotation`` as ``user_id``'s submission for ``task``.

    The persistence half of :func:`create_annotation`, shared with callers
    that submit on someone's behalf (the extended solution upload): the
    one-active-annotation guard, the maximum-annotations limit, the task
    counters, draft cleanup, the ``on_annotation_created`` hook (timer
    completion, immediate evaluation), assignment completion and the report
    refresh. Access, window and SEB checks are the caller's job; this
    function assumes the submission is allowed. Returns the stored row, a
    fresh one or the existing active one updated in place.
    """
    task_id = task.id
    # Derive ai_assisted from instruction variant's ai_allowed flag (Issue #1272)
    ai_assisted = False
    if annotation.instruction_variant and project.conditional_instructions:
        for variant in project.conditional_instructions:
            if variant.get("id") == annotation.instruction_variant:
                ai_assisted = variant.get("ai_allowed", False)
                break

    # The persistence core (one active annotation per task+user under an
    # advisory lock, update-in-place, maximum-annotations limit, counters,
    # draft cleanup, IntegrityError race fallback) is shared with the
    # server-side writers: shared/annotation_submission.py.
    from annotation_submission import MaximumAnnotationsReached, persist_submission

    try:
        db_annotation = persist_submission(
            db,
            task=task,
            project=project,
            user_id=user_id,
            fields={
                "result": annotation.result,
                "draft": annotation.draft,
                "lead_time": annotation.lead_time,
                "active_duration_ms": annotation.active_duration_ms,
                "focused_duration_ms": annotation.focused_duration_ms,
                "tab_switches": annotation.tab_switches,
                "instruction_variant": annotation.instruction_variant,
                "ai_assisted": ai_assisted,
                "auto_submitted": annotation.auto_submitted,
            },
            was_cancelled=bool(annotation.was_cancelled),
        )
    except MaximumAnnotationsReached as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Notify extended features (e.g. timer session completion). The
    # project's organizations decide which packages are active for it.
    from extension_activation import use_context
    from extensions import on_annotation_created

    with use_context(project_id=task.project_id):
        on_annotation_created(db, task_id, user_id, db_annotation.id, task.project_id)

    # Mark task assignment as completed in manual/auto mode. Delegates to the
    # shared helper so the same status-flip semantics apply across annotation
    # and korrektur surfaces.
    if (
        project
        and project.assignment_mode in ["manual", "auto"]
        and not db_annotation.was_cancelled
        and db_annotation.result
    ):
        # Module-level import done once at startup — issue #30 PR 1 noted that
        # function-local imports of `utils.*` fail at request time because the
        # uvicorn worker's cwd doesn't keep /app on sys.path.
        _mark_assignment_completed(
            db, task_id=task_id, user_id=user_id,
        )

    # Report annotation section refresh (Issue #770), off the request thread.
    queue_report_refresh(task.project_id)

    return db_annotation
