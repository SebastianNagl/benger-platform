"""Bulk operations for projects."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import require_user
from auth_module.models import User as AuthUser
from database import SessionLocal, get_async_db
from notification_service import notify_project_archived, notify_project_deleted
from project_models import Project, ProjectOrganization
from routers.projects.crud import (
    PURGE_STARTED,
    _can_soft_delete,
    enqueue_purge_job,
    purge_started,
    serialize_purge_job,
)
from services.project_access import check_user_can_administer_project_async

router = APIRouter()


def _notify_project_deleted_sync(**kwargs) -> None:
    """Run the sync ``notify_project_deleted`` on a fresh short-lived sync
    session, for ``run_in_threadpool``. The notification path does Redis and
    Celery broker I/O besides its queries and commit, so it must run in a
    worker thread, not on the event loop through ``AsyncSession.run_sync``;
    its own session also keeps its commit and rollback away from the
    request's pending changes."""
    sync_db = SessionLocal()
    try:
        notify_project_deleted(db=sync_db, **kwargs)
    finally:
        sync_db.close()


def _notify_project_archived_sync(**kwargs) -> None:
    """Run the sync ``notify_project_archived`` on a fresh short-lived sync
    session in a worker thread (see :func:`_notify_project_deleted_sync`)."""
    sync_db = SessionLocal()
    try:
        notify_project_archived(db=sync_db, **kwargs)
    finally:
        sync_db.close()


@router.post("/bulk-delete")
async def bulk_delete_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk SOFT-delete (migration 093): stamps ``deleted_at`` — projects
    vanish for every non-superadmin, all data survives. Superadmins restore /
    purge via bulk-restore / bulk-purge."""

    project_ids = data.get("project_ids", [])

    logger = logging.getLogger(__name__)
    logger.info(f"Bulk delete requested for projects: {project_ids} by user: {current_user.id}")

    # Verify user has permission to delete each project
    deleted_count = 0
    failed_projects = []

    for project_id in project_ids:
        try:
            # Each project deletion in its own transaction block
            project = (
                await db.execute(select(Project).where(Project.id == project_id))
            ).scalar_one_or_none()
            if not project:
                logger.warning(f"Project {project_id} not found")
                failed_projects.append({"id": project_id, "reason": "Project not found"})
                continue

            if project.deleted_at is not None and not current_user.is_superadmin:
                failed_projects.append({"id": project_id, "reason": "Project not found"})
                continue
            if not await _can_soft_delete(db, current_user, project):
                logger.warning(
                    f"User {current_user.id} lacks permission to delete project {project_id}"
                )
                failed_projects.append({"id": project_id, "reason": "Permission denied"})
                continue

            logger.info(f"Deleting project {project_id} ({project.title})")

            # Store project info for notification before deletion
            project_title = project.title
            # Get organization_id from ProjectOrganization table
            organization_id = (
                await db.execute(
                    select(ProjectOrganization.organization_id)
                    .where(ProjectOrganization.project_id == project_id)
                    .limit(1)
                )
            ).scalar_one_or_none()

            # Soft delete: stamp only; every cascading table keeps its data.
            # Already-deleted ids (superadmin re-submits) count as no-ops:
            # no second notification, no inflated count.
            freshly_deleted = project.deleted_at is None
            if freshly_deleted:
                project.deleted_at = datetime.now(timezone.utc)
                project.deleted_by = str(current_user.id)
            await db.commit()
            if not freshly_deleted:
                continue
            deleted_count += 1
            logger.info(f"Successfully deleted project {project_id}")

            # Send notification about project deletion (sync-only path with
            # Redis and broker I/O; runs on a short-lived sync session in a
            # worker thread). Failures don't fail the deletion.
            try:
                await run_in_threadpool(
                    _notify_project_deleted_sync,
                    project_id=project_id,
                    project_title=project_title,
                    deleted_by_user_id=current_user.id,
                    deleted_by_username=current_user.name,
                    organization_id=organization_id,
                )
            except Exception as e:
                # Log notification error but don't fail deletion
                logger.error(f"Failed to send project deletion notification: {e}")

        except Exception as project_error:
            logger.error(f"Failed to delete project {project_id}: {project_error}")
            failed_projects.append({"id": project_id, "reason": str(project_error)})
            try:
                await db.rollback()
            except Exception as rollback_error:
                logger.error(
                    f"Failed to rollback transaction for project {project_id}: {rollback_error}"
                )
            continue

    logger.info(
        f"Bulk delete completed. Deleted {deleted_count} projects, failed {len(failed_projects)}"
    )

    return {
        "deleted": deleted_count,
        "failed": len(failed_projects),
        "failed_projects": failed_projects,
    }


@router.post("/bulk-restore")
async def bulk_restore_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Restore soft-deleted projects (superadmin only). A project whose purge
    was started is not restored and is listed in ``failed_projects`` (see the
    single restore)."""
    if not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Only superadmins can restore projects")
    project_ids = data.get("project_ids", [])
    restored = 0
    failed = []
    for project_id in project_ids:
        project = (
            await db.execute(select(Project).where(Project.id == project_id))
        ).scalar_one_or_none()
        if project is None:
            continue
        if await purge_started(db, project_id):
            failed.append({"id": project_id, "reason": PURGE_STARTED["message"]})
            continue
        project.deleted_at = None
        project.deleted_by = None
        restored += 1
    await db.commit()
    return {"restored": restored, "failed": len(failed), "failed_projects": failed}


@router.post("/bulk-purge", status_code=202)
async def bulk_purge_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Queue the irreversible purge of soft-deleted projects (superadmin
    only), the bulk twin of DELETE /projects/{id}/purge: one purge job per
    project, polled at GET /projects/{id}/purge-jobs/{job_id}."""
    if not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Only superadmins can purge projects")
    project_ids = data.get("project_ids", [])
    jobs = []
    failed = []
    for project_id in project_ids:
        project = (
            await db.execute(select(Project).where(Project.id == project_id))
        ).scalar_one_or_none()
        if project is None:
            failed.append({"id": project_id, "reason": "Project not found"})
            continue
        if project.deleted_at is None:
            # Two-step destruction: soft-delete first (see single purge).
            failed.append({"id": project_id, "reason": "Not soft-deleted"})
            continue
        try:
            job = await enqueue_purge_job(db, current_user, project)
        except HTTPException as exc:
            failed.append({"id": project_id, "reason": str(exc.detail)})
            continue
        jobs.append(serialize_purge_job(job))
    return {
        "queued": len(jobs),
        "jobs": jobs,
        "failed": len(failed),
        "failed_projects": failed,
    }


@router.post("/bulk-archive")
async def bulk_archive_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk archive multiple projects"""

    project_ids = data.get("project_ids", [])
    archived_count = 0

    for project_id in project_ids:
        project = (
            await db.execute(select(Project).where(Project.id == project_id))
        ).scalar_one_or_none()
        if not project:
            continue

        # Archiving administers the project (contributors only contribute).
        if not await check_user_can_administer_project_async(db, current_user, project.id):
            continue

        project.is_archived = True
        await db.commit()
        archived_count += 1

        # Resolve the first org assignment for the notification (backward
        # compatibility) before dispatching to the sync notification path.
        first_org_id = (
            await db.execute(
                select(ProjectOrganization.organization_id)
                .where(ProjectOrganization.project_id == project_id)
                .limit(1)
            )
        ).scalar_one_or_none()

        # Send notification about project archival (sync-only path with
        # Redis and broker I/O; runs on a short-lived sync session in a
        # worker thread).
        try:
            await run_in_threadpool(
                _notify_project_archived_sync,
                project_id=project.id,
                project_title=project.title,
                archived_by_user_id=current_user.id,
                archived_by_username=current_user.name,
                organization_id=first_org_id,
            )
        except Exception as e:
            # Log notification error but don't fail archival
            logger = logging.getLogger(__name__)
            logger.error(f"Failed to send project archival notification: {e}")

    await db.commit()

    return {"archived": archived_count}


@router.post("/bulk-unarchive")
async def bulk_unarchive_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk unarchive multiple projects"""

    project_ids = data.get("project_ids", [])
    unarchived_count = 0

    for project_id in project_ids:
        project = (
            await db.execute(select(Project).where(Project.id == project_id))
        ).scalar_one_or_none()
        if not project:
            continue

        # Archiving administers the project (contributors only contribute).
        if not await check_user_can_administer_project_async(db, current_user, project.id):
            continue

        project.is_archived = False
        unarchived_count += 1

    await db.commit()

    return {"unarchived": unarchived_count}
