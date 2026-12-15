"""Task data mutation endpoints: update data, bulk delete, bulk archive, skip."""
from fastapi.concurrency import run_in_threadpool
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from feature_flags import TASK_SCHEDULES
from feature_flags.deps import feature_disabled_error, flag_on
from project_window import task_schedule_payload

#: Longest time limit a task may set: seven days.
MAX_TASK_TIME_LIMIT_SECONDS = 7 * 24 * 3600

from database import SessionLocal

from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)
from routers.projects.deps import ProjectAccess, require_project_access


def _refresh_project_summary_sync(project_id: str) -> None:
    """Refresh the project's `project_summaries` rows on a fresh sync session.

    Task deletion cascades away task_evaluations rows, but the stats read
    (`calculate_project_stats*`) serves evaluation_count from the precomputed
    summary — without this refresh the counter stays stale until the hourly
    `recompute_aggregates` beat. Best-effort: failures are logged by the
    caller, not raised."""
    from aggregate_summaries import refresh_project_summary

    sync_db = SessionLocal()
    try:
        refresh_project_summary(sync_db, project_id)
    finally:
        sync_db.close()


def _update_report_data_section_sync(project_id: str) -> None:
    """Run the sync ``update_report_data_section`` on a fresh short-lived sync
    session. The report service is sync-only (lives in /shared) and has no
    async twin, so the async handler must never hand it its ``AsyncSession``.
    Best-effort: failures are logged by the caller, not raised."""
    import logging

    from report_service import update_report_data_section

    logger = logging.getLogger(__name__)
    sync_db = SessionLocal()
    try:
        update_report_data_section(sync_db, project_id)
        logger.info(f"Updated report data section for project {project_id}")
    finally:
        sync_db.close()


@router.put("/{project_id}/tasks/{task_id}")
async def update_task_data(
    project_id: str,
    task_id: str,
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    access: ProjectAccess = Depends(require_project_access()),
):
    """
    Update task data - superadmins and organization admins

    Request body:
    {
        "data": {
            "field_name": "new_value",
            ...
        }
    }

    Editing is allowed for superadmins, the project creator, and ORG_ADMIN
    members of the project's organization. It maintains an audit log of all
    changes.
    """
    from datetime import datetime

    # Project existence + read access enforced by require_project_access
    # (404 "Project not found" / 403 "Access denied").
    project = access.project

    # Only superadmins, the project creator, and org admins of the project's
    # organization may edit task data.
    if not await check_user_can_edit_task_data_async(db, current_user, project):
        raise HTTPException(
            status_code=403,
            detail="Only superadmins or organization admins can edit task data",
        )

    # Verify task exists and belongs to the project
    task = (
        await db.execute(
            select(Task).where(Task.id == task_id, Task.project_id == project_id)
        )
    ).scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="Task not found in this project")

    # Get the new data from request
    new_data = data.get("data", {})
    if not new_data:
        raise HTTPException(status_code=400, detail="No data provided for update")

    # Store original data for audit log
    original_data = task.data.copy() if task.data else {}

    # Update task data
    if task.data:
        # Merge new data with existing data
        task.data.update(new_data)
    else:
        # Set new data if task had no data
        task.data = new_data

    # Update the task's updated_at timestamp
    task.updated_at = datetime.utcnow()

    # Create audit log entry (using task's meta field for now)
    if not task.meta:
        task.meta = {}

    if "audit_log" not in task.meta:
        task.meta["audit_log"] = []

    audit_entry = {
        "timestamp": datetime.utcnow().isoformat(),
        "user_id": current_user.id,
        "user_email": current_user.email,
        "action": "data_update",
        "changes": {
            "before": {k: original_data.get(k) for k in new_data.keys()},
            "after": new_data,
        },
    }

    task.meta["audit_log"].append(audit_entry)

    # Flag the task.meta as modified to ensure SQLAlchemy picks up the change
    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(task, "data")
    flag_modified(task, "meta")

    try:
        await db.commit()
        await db.refresh(task)

        # Calculate generation count from Generation table
        total_generations = (
            await db.execute(
                select(func.count(Generation.id)).where(Generation.task_id == task_id)
            )
        ).scalar() or 0

        # Return the updated task as a dictionary
        return {
            "id": task.id,
            "project": task.project_id,
            "data": task.data,
            "meta": task.meta,
            "created_at": task.created_at.isoformat() if task.created_at else None,
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
            "is_labeled": task.is_labeled,
            "total_annotations": task.total_annotations,
            "cancelled_annotations": task.cancelled_annotations,
            "total_generations": total_generations,
            "llm_responses": getattr(task, "llm_responses", None),
            "llm_evaluations": getattr(task, "llm_evaluations", None),
        }

    except Exception as e:
        await db.rollback()
        from variant_design_guard import VariantDesignError, error_from_db

        # A frozen variant design (the trigger) or a changed text that no
        # longer fits the task's spans (the flush guard) is the caller's
        # conflict, not a server fault.
        if isinstance(e, VariantDesignError):
            raise
        mapped = error_from_db(e)
        if mapped is not None:
            raise mapped
        raise HTTPException(status_code=500, detail=f"Failed to update task data: {str(e)}")


class TaskPatch(BaseModel):
    """The task fields an editor sets without touching its content.

    Only the fields sent change; an unknown field is a 422.
    """

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(
        None,
        description=(
            "The task's name (at most 200 characters, one line). Blank or "
            "null removes it, so the task shows as 'Aufgabe {inner_id}' again."
        ),
    )
    # The task's schedule (flag task_schedules). Each switch is written as
    # a group: sending a bound without its mode is a 422, and a mode sent
    # without bounds stores none.
    window_mode: Optional[Literal["own"]] = Field(
        None,
        description=(
            "null inherits the project's access window; 'own' uses "
            "window_start_at / window_end_at instead (both null = no window)."
        ),
    )
    window_start_at: Optional[datetime] = Field(
        None, description="Start of the task's own window (window_mode 'own')."
    )
    window_end_at: Optional[datetime] = Field(
        None, description="End of the task's own window (window_mode 'own')."
    )
    time_limit_mode: Optional[Literal["own"]] = Field(
        None,
        description=(
            "null inherits the project's time limit; 'own' uses "
            "time_limit_seconds instead (null = no limit)."
        ),
    )
    time_limit_seconds: Optional[int] = Field(
        None,
        gt=0,
        le=MAX_TASK_TIME_LIMIT_SECONDS,
        description="The task's own time limit in seconds (time_limit_mode 'own').",
    )


_WINDOW_FIELDS = ("window_mode", "window_start_at", "window_end_at")
_TIME_LIMIT_FIELDS = ("time_limit_mode", "time_limit_seconds")


def _apply_task_schedule(task, body: "TaskPatch") -> bool:
    """Write the schedule groups ``body`` sends onto ``task``; True when
    something changed. Raises ``HTTPException`` 422 for an incomplete or
    inconsistent group."""
    sent = body.model_fields_set
    changed = False
    if sent & set(_WINDOW_FIELDS):
        if "window_mode" not in sent:
            raise HTTPException(
                status_code=422,
                detail="window_start_at and window_end_at need window_mode ('own' or null)",
            )
        if body.window_mode is None:
            if body.window_start_at is not None or body.window_end_at is not None:
                raise HTTPException(
                    status_code=422,
                    detail="An inherited window (window_mode null) takes no bounds",
                )
            start = end = None
        else:
            start, end = body.window_start_at, body.window_end_at
            if start is not None and end is not None and end <= start:
                raise HTTPException(
                    status_code=422, detail="window_end_at must be after window_start_at"
                )
        new = (body.window_mode, start, end)
        if new != (task.window_mode, task.window_start_at, task.window_end_at):
            task.window_mode, task.window_start_at, task.window_end_at = new
            changed = True
    if sent & set(_TIME_LIMIT_FIELDS):
        if "time_limit_mode" not in sent:
            raise HTTPException(
                status_code=422,
                detail="time_limit_seconds needs time_limit_mode ('own' or null)",
            )
        if body.time_limit_mode is None and body.time_limit_seconds is not None:
            raise HTTPException(
                status_code=422,
                detail="An inherited time limit (time_limit_mode null) takes no seconds",
            )
        new = (
            body.time_limit_mode,
            body.time_limit_seconds if body.time_limit_mode is not None else None,
        )
        if new != (task.time_limit_mode, task.time_limit_seconds):
            task.time_limit_mode, task.time_limit_seconds = new
            changed = True
    return changed


@router.patch("/{project_id}/tasks/{task_id}")
async def patch_task(
    project_id: str,
    task_id: str,
    body: TaskPatch,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    _access: ProjectAccess = Depends(
        require_project_access(min_role="edit", edit_denied_detail="Permission denied")
    ),
):
    """Set a task's title and its schedule.

    The title belongs to the project, like task metadata, so the edit gate is
    the project one (creator, superadmin, CONTRIBUTOR or higher of an
    attached org), not the stricter task-data one. It is not task content:
    the change leaves ``data`` and ``meta`` alone, so it also works on a task
    of a frozen variant design.

    The schedule (``window_*``, ``time_limit_*``, flag ``task_schedules``,
    404 ``feature_disabled`` while it is off) follows the same gate: an own
    window replaces the project's window for this task, an own time limit
    the project's limit, and null modes inherit the project's values again.
    """
    from task_labels import TaskTitleError, normalize_task_title

    task = (
        await db.execute(
            select(Task).where(Task.id == task_id, Task.project_id == project_id)
        )
    ).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found in this project")

    sent = body.model_fields_set
    if sent & set(_WINDOW_FIELDS + _TIME_LIMIT_FIELDS) and not await flag_on(
        db, current_user, TASK_SCHEDULES
    ):
        raise feature_disabled_error(TASK_SCHEDULES)

    changed = False
    if "title" in sent:
        try:
            title = normalize_task_title(body.title)
        except TaskTitleError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if title != task.title:
            task.title = title
            changed = True
    if _apply_task_schedule(task, body):
        changed = True
    if changed:
        task.updated_by = current_user.id
        await db.commit()
        await db.refresh(task)

    return {
        "id": task.id,
        "project_id": task.project_id,
        "inner_id": task.inner_id,
        "title": task.title,
        **task_schedule_payload(_access.project, task),
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


@router.post("/{project_id}/tasks/bulk-delete")
async def bulk_delete_tasks(
    project_id: str,
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    _access: ProjectAccess = Depends(
        require_project_access(min_role="edit", edit_denied_detail="Permission denied")
    ),
):
    """Bulk delete tasks in a project"""
    from sqlalchemy import delete as sa_delete

    task_ids = data.get("task_ids", [])

    # Project existence + read access + edit permission are enforced by
    # require_project_access(min_role="edit"): 404 "Project not found",
    # 403 "Access denied" on read, 403 "Permission denied" on edit — the
    # same three checks (in the same order) the inline preamble ran via
    # check_project_accessible_async + check_user_can_edit_project_async.

    # Tasks of a frozen variant design stay: the design's balance and its
    # content hash cover every one of them.
    from variant_design_guard import VariantDesignError
    from project_models import VariantDesign

    if task_ids:
        frozen = (
            await db.execute(
                select(Task.variant_design, func.count(Task.id))
                .join(
                    VariantDesign,
                    (VariantDesign.project_id == Task.project_id)
                    & (VariantDesign.key == Task.variant_design),
                )
                .where(
                    Task.project_id == project_id,
                    Task.id.in_(list(task_ids)),
                    VariantDesign.status == "frozen",
                )
                .group_by(Task.variant_design)
            )
        ).all()
        if frozen:
            raise VariantDesignError(
                409,
                "variant_design_frozen",
                "Tasks of a frozen variant design cannot be deleted ("
                + ", ".join(f"{count} of {key!r}" for key, count in frozen)
                + "); nothing was deleted.",
            )

    from stored_files import delete_stored_files, task_file_keys_async

    # The stored files of the submissions that cascade away with the tasks
    # (object storage keeps them otherwise); removed once the delete committed.
    own_ids = (
        (
            await db.execute(
                select(Task.id).where(Task.project_id == project_id, Task.id.in_(list(task_ids)))
            )
        )
        .scalars()
        .all()
        if task_ids
        else []
    )
    file_keys = await task_file_keys_async(db, own_ids)

    deleted_count = 0

    for task_id in task_ids:
        # Annotations, task evaluations and the submission rows cascade.
        result = await db.execute(
            sa_delete(Task).where(Task.id == task_id, Task.project_id == project_id)
        )

        if result.rowcount > 0:
            deleted_count += 1

    # task_count is a response-time computed field (see calculate_project_stats),
    # not a stored Project column. The previous `project.task_count = …` write
    # here was a dead store on the SQLAlchemy instance — removed.

    await db.commit()

    if file_keys:
        await run_in_threadpool(delete_stored_files, file_keys, what="task delete: stored file")

    # Update report data section (silent failure to not block deletion). The
    # report service is sync-only; run it on a fresh short-lived sync session
    # off the event loop so it never touches the AsyncSession.
    try:
        await run_in_threadpool(_update_report_data_section_sync, project_id)
    except Exception as e:
        import logging

        logger = logging.getLogger(__name__)
        logger.error(f"Failed to update report data section: {e}")

    # Same best-effort treatment for the precomputed stats summary, so the
    # project page's evaluation counter reflects the deletion immediately.
    try:
        await run_in_threadpool(_refresh_project_summary_sync, project_id)
    except Exception as e:
        import logging

        logger = logging.getLogger(__name__)
        logger.error(f"Failed to refresh project summary: {e}")

    return {"deleted": deleted_count}


@router.post("/{project_id}/tasks/bulk-archive")
async def bulk_archive_tasks(
    project_id: str,
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    access: ProjectAccess = Depends(require_project_access()),
):
    """Bulk archive tasks in a project"""

    task_ids = data.get("task_ids", [])

    # Project existence + read access enforced by require_project_access
    # (404 "Project not found" / 403 "Access denied").
    project = access.project

    # Check permission (custom: creator or superadmin only — narrower than the
    # dependency's min_role="edit", so it stays inline).
    if project.created_by != current_user.id and not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Permission denied")

    archived_count = 0

    for task_id in task_ids:
        task = (
            await db.execute(
                select(Task).where(Task.id == task_id, Task.project_id == project_id)
            )
        ).scalar_one_or_none()

        if task:
            # Mark task as archived (add is_archived field if not exists)
            task.meta = task.meta or {}
            task.meta["is_archived"] = True
            from sqlalchemy.orm.attributes import flag_modified

            flag_modified(task, "meta")
            archived_count += 1

    await db.commit()

    return {"archived": archived_count}


@router.post("/{project_id}/tasks/{task_id}/skip", response_model=SkipTaskResponse)
async def skip_task(
    project_id: str,
    task_id: str,
    skip_request: SkipTaskRequest,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Skip a task with optional comment

    If project has require_comment_on_skip=True, comment must be provided
    Creates a skip record in the database to track skipped tasks
    """

    # Verify task exists and belongs to project
    task = (
        await db.execute(
            select(Task).where(Task.id == task_id, Task.project_id == project_id)
        )
    ).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    # Get project to check require_comment_on_skip setting
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    tier = await get_project_access_tier_async(
        db, current_user, project_id, project=project
    )
    # None -> "Access denied"; attempted -> coded read-only 403 (a skip is a write).
    require_write_tier(tier)
    await enforce_seb_async(db, current_user, project, request, tier=tier)
    # In 'ignore_skipped' mode a single SkippedTask row hides the task from
    # EVERY user's queue — a hostile share-joinee could blank the whole
    # cohort. Participants may only skip where skipping is self-scoped.
    if tier == "participant" and getattr(project, "skip_queue", None) == "ignore_skipped":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "participant_skip_disabled",
                "message": "Skipping is disabled for participants on this project",
            },
        )

    # Enforce task assignment in manual/auto mode (Label Studio aligned: task is invisible)
    if not await check_task_assigned_to_user_async(db, current_user, task_id, project):
        raise HTTPException(status_code=404, detail="Task not found")

    # Validate comment requirement
    if project.require_comment_on_skip and not skip_request.comment:
        raise HTTPException(
            status_code=400, detail="Comment is required when skipping tasks in this project"
        )

    # Generate skip record ID
    skip_id = str(uuid.uuid4())

    # Create skip record
    skip_record = SkippedTask(
        id=skip_id,
        task_id=task_id,
        project_id=project_id,
        skipped_by=current_user.id,
        comment=skip_request.comment,
    )

    db.add(skip_record)
    await db.commit()
    await db.refresh(skip_record)

    return skip_record
