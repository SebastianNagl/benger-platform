"""Task assignment endpoints for projects."""

import random
import uuid
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import extensions
from extension_activation import use_context as use_extension_context
from auth_module import require_user
from auth_module.models import User as AuthUser
from database import get_async_db, get_db
from models import NotificationType, OrganizationMembership, User
from notification_service import NotificationService
from org_groups import group_member_fan_in_clause
from project_window import task_schedule_payload
from project_models import (
    Annotation,
    Project,
    ProjectOrganization,
    Task,
    TaskAssignment,
)
from services.member_privacy import project_name_mask
from services.project_access import (
    check_project_accessible_async,
    seb_request_allowed,
    check_user_can_administer_project,
    get_project_access_tier,
)

router = APIRouter()


@router.post("/{project_id}/tasks/assign")
def assign_tasks(
    project_id: str,
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Assign tasks to users

    Request body:
    {
        "task_ids": [1, 2, 3],
        "user_ids": ["user1", "user2"],
        "distribution": "manual" | "round_robin" | "random" | "load_balanced",
        "priority": 0,
        "due_date": "2024-12-31T23:59:59Z",
        "notes": "Optional notes"
    }
    """
    # Verify project exists and user has permission
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if getattr(project, "deleted_at", None) is not None and not current_user.is_superadmin:
        # Soft-deleted (093): no new assignments (or assignment notifications)
        # on a hidden project.
        raise HTTPException(status_code=404, detail="Project not found")

    # Assigning work to people administers the project
    # (check_user_can_administer_project: superadmin, an effective ORG_ADMIN
    # - org admin or the Admin of an attachment's group - or the creator of
    # a project no organization shares by hand). Contributors and a public
    # project's public_role=CONTRIBUTOR visitors may not assign.
    if not check_user_can_administer_project(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Only project admins can assign tasks")

    task_ids = data.get("task_ids", [])
    user_ids = data.get("user_ids", [])
    distribution = data.get("distribution", "manual")
    priority = data.get("priority", 0)
    due_date = data.get("due_date")
    notes = data.get("notes")


    if not task_ids or not user_ids:
        raise HTTPException(status_code=400, detail="task_ids and user_ids are required")

    # Verify tasks exist
    tasks = db.query(Task).filter(Task.id.in_(task_ids), Task.project_id == project_id).all()

    if len(tasks) != len(task_ids):
        raise HTTPException(
            status_code=400,
            detail=f"Some tasks not found in project. Requested: {task_ids}, Found: {[t.id for t in tasks]}",
        )

    # Every assignee must reach the project through an attached org. Grouped
    # attachments narrow eligibility to the group's members + the org's
    # ORG_ADMINs (same fan-in as the roster).
    org_members = (
        db.query(OrganizationMembership)
        .join(
            ProjectOrganization,
            ProjectOrganization.organization_id
            == OrganizationMembership.organization_id,
        )
        .filter(
            ProjectOrganization.project_id == project_id,
            OrganizationMembership.user_id.in_(user_ids),
            OrganizationMembership.is_active == True,  # noqa: E712
            group_member_fan_in_clause(ProjectOrganization, OrganizationMembership),
        )
        .all()
    )
    org_member_ids = {m.user_id for m in org_members}
    invalid_user_ids = [uid for uid in user_ids if uid not in org_member_ids]

    if invalid_user_ids:
        raise HTTPException(
            status_code=400, detail=f"Users {invalid_user_ids} are not project members"
        )

    assignments_created = []
    assignments_skipped = []
    assignments_updated = []

    # Distribute tasks based on method
    if distribution == "manual":
        # Assign all tasks to all users
        for task_id in task_ids:
            for user_id in user_ids:
                # Check if assignment already exists
                existing = (
                    db.query(TaskAssignment)
                    .filter(
                        TaskAssignment.task_id == task_id,
                        TaskAssignment.user_id == user_id,
                    )
                    .first()
                )

                if not existing:
                    assignment = TaskAssignment(
                        id=str(uuid.uuid4()),
                        task_id=task_id,
                        user_id=user_id,
                        assigned_by=current_user.id,
                        priority=priority,
                        due_date=due_date,
                        notes=notes,
                        status="assigned",
                    )
                    db.add(assignment)
                    assignments_created.append(assignment)
                else:
                    # Update existing assignment if needed
                    updated = False
                    if priority and existing.priority != priority:
                        existing.priority = priority
                        updated = True
                    if due_date and existing.due_date != due_date:
                        existing.due_date = due_date
                        updated = True
                    if notes and existing.notes != notes:
                        existing.notes = notes
                        updated = True

                    if updated:
                        assignments_updated.append(existing)
                    else:
                        assignments_skipped.append(existing)

    elif distribution == "round_robin":
        # Distribute tasks evenly in round-robin fashion
        user_index = 0
        for task_id in task_ids:
            user_id = user_ids[user_index % len(user_ids)]

            existing = (
                db.query(TaskAssignment)
                .filter(TaskAssignment.task_id == task_id, TaskAssignment.user_id == user_id)
                .first()
            )

            if not existing:
                assignment = TaskAssignment(
                    id=str(uuid.uuid4()),
                    task_id=task_id,
                    user_id=user_id,
                    assigned_by=current_user.id,
                    priority=priority,
                    due_date=due_date,
                    notes=notes,
                    status="assigned",
                )
                db.add(assignment)
                assignments_created.append(assignment)

            user_index += 1

    elif distribution == "random":
        # Randomly assign tasks to users
        for task_id in task_ids:
            user_id = random.choice(user_ids)

            existing = (
                db.query(TaskAssignment)
                .filter(TaskAssignment.task_id == task_id, TaskAssignment.user_id == user_id)
                .first()
            )

            if not existing:
                assignment = TaskAssignment(
                    id=str(uuid.uuid4()),
                    task_id=task_id,
                    user_id=user_id,
                    assigned_by=current_user.id,
                    priority=priority,
                    due_date=due_date,
                    notes=notes,
                    status="assigned",
                )
                db.add(assignment)
                assignments_created.append(assignment)

    elif distribution == "load_balanced":
        # Assign based on current workload (least tasks assigned)
        # Count current assignments for each user
        workload = {}
        for user_id in user_ids:
            count = (
                db.query(TaskAssignment)
                .filter(
                    TaskAssignment.user_id == user_id,
                    TaskAssignment.status.in_(["assigned", "in_progress"]),
                )
                .count()
            )
            workload[user_id] = count

        for task_id in task_ids:
            # Assign to user with least workload
            user_id = min(workload, key=workload.get)

            existing = (
                db.query(TaskAssignment)
                .filter(TaskAssignment.task_id == task_id, TaskAssignment.user_id == user_id)
                .first()
            )

            if not existing:
                assignment = TaskAssignment(
                    id=str(uuid.uuid4()),
                    task_id=task_id,
                    user_id=user_id,
                    assigned_by=current_user.id,
                    priority=priority,
                    due_date=due_date,
                    notes=notes,
                    status="assigned",
                )
                db.add(assignment)
                assignments_created.append(assignment)
                workload[user_id] += 1

    db.commit()

    # Send notifications to assigned users
    if assignments_created:
        # Group assignments by user
        user_assignments = {}
        for assignment in assignments_created:
            if assignment.user_id not in user_assignments:
                user_assignments[assignment.user_id] = []
            user_assignments[assignment.user_id].append(assignment)

        # The `user = db.query(User)...` lookup was unused in the notification
        # body and the project's org lookup was being queried twice per
        # iteration — fetch both up front so the fan-out is bounded.
        project_org_row = (
            db.query(ProjectOrganization.organization_id)
            .filter(ProjectOrganization.project_id == project_id)
            .first()
        )
        organization_id_for_notif = project_org_row[0] if project_org_row else None

        # Send notification to each user
        for user_id, user_tasks in user_assignments.items():
            task_count = len(user_tasks)

            title = "New Task Assignment"
            if task_count == 1:
                message = f"You have been assigned 1 new task in {project.title}"
            else:
                message = f"You have been assigned {task_count} new tasks in {project.title}"

            # Add priority and due date info if set
            if priority > 0:
                message += f" (Priority: {priority})"
            if due_date:
                message += f" - Due: {due_date.strftime('%Y-%m-%d')}"
            if notes:
                message += f"\nNotes: {notes}"

            NotificationService.create_notification(
                db=db,
                user_ids=[user_id],
                notification_type=NotificationType.TASK_ASSIGNED,
                title=title,
                message=message,
                data={
                    "project_id": project_id,
                    "project_title": project.title,
                    "task_ids": [a.task_id for a in user_tasks],
                    "task_count": task_count,
                    "assigned_by": current_user.name or current_user.email,
                    "assigned_by_user_id": current_user.id,
                    "priority": priority,
                    "due_date": due_date.isoformat() if due_date else None,
                    # For the localized text (notification_texts).
                    "due_on": due_date.strftime("%Y-%m-%d") if due_date else None,
                    "notes": notes or None,
                },
                organization_id=organization_id_for_notif,
            )

    return {
        "assignments_created": len(assignments_created),
        "assignments_updated": len(assignments_updated) if 'assignments_updated' in locals() else 0,
        "assignments_skipped": len(assignments_skipped) if 'assignments_skipped' in locals() else 0,
        "distribution": distribution,
        "task_ids": task_ids,
        "user_ids": user_ids,
        "message": f"Created {len(assignments_created)} new assignments"
        + (
            f", updated {len(assignments_updated)} existing"
            if 'assignments_updated' in locals() and assignments_updated
            else ""
        )
        + (
            f", skipped {len(assignments_skipped)} duplicates"
            if 'assignments_skipped' in locals() and assignments_skipped
            else ""
        ),
    }


@router.get("/{project_id}/tasks/{task_id}/assignments")
async def list_task_assignments(
    project_id: str,
    task_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all assignments for a specific task"""

    # Verify task exists in project
    task = (
        await db.execute(
            select(Task).where(Task.id == task_id, Task.project_id == project_id)
        )
    ).scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="Task not found in project")

    if not await check_project_accessible_async(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")

    assignments = (
        await db.execute(
            select(TaskAssignment).where(TaskAssignment.task_id == task_id)
        )
    ).scalars().all()

    # Bulk-fetch assignees in one query instead of per-row.
    user_ids = {a.user_id for a in assignments if a.user_id}
    users_by_id: Dict[str, User] = {}
    if user_ids:
        for row in (
            await db.execute(select(User).where(User.id.in_(user_ids)))
        ).scalars().all():
            users_by_id[row.id] = row

    # LMS accounts appear by pseudonym, without email, unless the caller may
    # see that person's real name on this project (D8).
    name_mask = await project_name_mask(
        db, users_by_id.values(), viewer=current_user, project_id=project_id
    )

    result = []
    for assignment in assignments:
        user = users_by_id.get(assignment.user_id)
        result.append(
            {
                "id": assignment.id,
                "user_id": assignment.user_id,
                "user_name": name_mask.label(user),
                "user_email": name_mask.email(user),
                "status": assignment.status,
                "priority": assignment.priority,
                "due_date": assignment.due_date,
                "assigned_at": assignment.assigned_at,
                "started_at": assignment.started_at,
                "completed_at": assignment.completed_at,
                "notes": assignment.notes,
            }
        )

    return result


@router.delete("/{project_id}/tasks/{task_id}/assignments/{assignment_id}")
def remove_task_assignment(
    project_id: str,
    task_id: str,  # Changed from int to str to match UUID task IDs
    assignment_id: str,
    current_user: AuthUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Remove a task assignment"""

    # Verify assignment exists
    assignment = (
        db.query(TaskAssignment)
        .filter(TaskAssignment.id == assignment_id, TaskAssignment.task_id == task_id)
        .first()
    )

    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")

    # Check permission
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # The role check below runs on the path project, so the task (and with it
    # the assignment) must belong to that project: otherwise a contributor of
    # any project could delete assignments everywhere.
    task_in_project = (
        db.query(Task.id).filter(Task.id == task_id, Task.project_id == project_id).first()
    )
    if task_in_project is None:
        raise HTTPException(status_code=404, detail="Assignment not found")

    # Same gate as assigning: project admins (see assign_tasks).
    if not check_user_can_administer_project(db, current_user, project_id):
        raise HTTPException(
            status_code=403,
            detail="Only project admins can remove assignments",
        )

    # Store info for notification before deletion
    assigned_user_id = assignment.user_id

    db.delete(assignment)
    db.commit()

    # Send notification to the user whose assignment was removed
    NotificationService.create_notification(
        db=db,
        user_ids=[assigned_user_id],
        notification_type=NotificationType.TASK_ASSIGNMENT_REMOVED,
        title="Task Assignment Removed",
        message=f"Your assignment to a task in {project.title} has been removed",
        data={
            "project_id": project_id,
            "project_title": project.title,
            "task_id": task_id,
            "removed_by": current_user.name or current_user.email,
            "removed_by_user_id": current_user.id,
        },
        organization_id=(
            db.query(ProjectOrganization.organization_id)
            .filter(ProjectOrganization.project_id == project.id)
            .first()[0]
            if db.query(ProjectOrganization)
            .filter(ProjectOrganization.project_id == project.id)
            .first()
            else None
        ),
    )

    return {"status": "success", "message": "Assignment removed"}


@router.get("/{project_id}/my-tasks")
def get_my_tasks(
    project_id: str,
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    status: Optional[str] = Query(None, pattern="^(assigned|in_progress|completed|skipped)$"),
    search: Optional[str] = Query(
        None, description="ILIKE match against the task's JSON data or task id."
    ),
    current_user: AuthUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Get tasks assigned to current user"""

    # Verify project exists
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    tier = get_project_access_tier(db, current_user, project_id, project=project)
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")
    # Safe Exam Browser: outside SEB a non-editor sees only submitted tasks
    # (their assigned-but-open tasks would make `search` a content oracle).
    seb_ok = seb_request_allowed(db, current_user, project, request, tier=tier)

    from sqlalchemy import exists as sa_exists, or_ as sa_or

    # A task belongs in "Meine Aufgaben" if the user is assigned to it OR has
    # annotated it themselves. The second arm is what surfaces open-mode work:
    # open-mode annotation never writes a TaskAssignment, so the only user->task
    # link is the annotation's `completed_by`. LEFT-join the assignment (scoped
    # to this user, task-level only) so annotation-only rows survive but still
    # carry assignment ordering/metadata when present.
    annotation_exists = sa_exists().where(
        (Annotation.task_id == Task.id)
        & (Annotation.completed_by == current_user.id)
        & (Annotation.was_cancelled == False)  # noqa: E712 — SQLAlchemy
    )
    query = (
        db.query(Task)
        .outerjoin(
            TaskAssignment,
            (TaskAssignment.task_id == Task.id)
            & (TaskAssignment.user_id == current_user.id)
            & (TaskAssignment.target_type == "task"),
        )
        .filter(Task.project_id == project_id)
        .filter(
            sa_or(TaskAssignment.id.isnot(None), annotation_exists)
            if seb_ok
            else annotation_exists
        )
    )

    # The status filter is on the assignment; selecting one naturally drops
    # annotation-only (un-assigned) tasks, which have no assignment status.
    if status:
        query = query.filter(TaskAssignment.status == status)

    if search:
        from sqlalchemy import String as SAString, func as sa_func, or_ as sa_or

        from routers.projects.tasks.blinding import (
            annotator_bound_fields_or_none,
            visible_top_level_keys,
        )

        escaped = search.replace('%', r'\%').replace('_', r'\_')
        like = f"%{escaped}%"
        # Only tasks whose content the caller may read now match: the hit
        # count would otherwise tell whether a word occurs in an exam whose
        # window (the project's or the task's own) has not opened.
        from services.project_access import task_content_clause

        readable = task_content_clause(db, current_user, project)
        if readable is not None:
            query = query.filter(readable)
        # Blinded callers (annotator role / participant tier) search only the
        # visible keys — the raw-JSON search would be an oracle over the
        # blinded Musterlösung (see tasks listing for the same guard).
        bound = annotator_bound_fields_or_none(db, current_user, project)
        if bound is None:
            query = query.filter(
                sa_or(
                    sa_func.cast(Task.data, SAString).ilike(like),
                    sa_func.cast(Task.id, SAString).ilike(like),
                )
            )
        else:
            clauses = [sa_func.cast(Task.id, SAString).ilike(like)]
            clauses += [
                # ->> via .op(): tasks.data is plain json, and the JSON
                # comparator has no .astext.
                Task.data.op('->>')(key).ilike(like)
                for key in sorted(visible_top_level_keys(bound))
            ]
            query = query.filter(sa_or(*clauses))

    # Assigned tasks rank first by priority/due-date; annotation-only tasks
    # (null assignment) fall after, ordered by inner_id for stable paging.
    # No DISTINCT needed: the assignment join is scoped to target_type='task',
    # whose partial unique (task_id, user_id) index yields at most one row per
    # task, and annotation membership is an EXISTS subquery that never fans out.
    query = query.order_by(
        TaskAssignment.priority.desc().nullslast(),
        TaskAssignment.due_date.asc().nullsfirst(),
        Task.inner_id.asc(),
    )

    # Pagination
    total = query.count()
    tasks = query.offset((page - 1) * page_size).limit(page_size).all()

    # Bulk-resolve which tasks have feedback (Korrektur/etc.) on this user's
    # annotations. Empty set when extended is not loaded — community edition
    # has no human-feedback workflow.
    task_ids = [t.id for t in tasks]
    # The project's organizations decide which packages are active here.
    with use_extension_context(project_id=project_id):
        feedback_task_ids = extensions.tasks_with_feedback_for_user(
            db, project_id, current_user.id, task_ids
        )
        # Bulk-resolve which tasks have any evaluation (immediate-eval,
        # LLM-judge, deterministic, …) on this user's annotations — drives a
        # separate badge and lets the row open the submission+scores modal.
        # Empty set without extended.
        evaluation_task_ids = extensions.tasks_with_evaluation_for_user(
            db, project_id, current_user.id, task_ids
        )
        # Per-row result of the user's own submission (grade, pass, waiting
        # for the grading, human Korrektur). Computed per page by the
        # extended edition from the same source as its full review; empty in
        # the community edition, where the row shows no result.
        grade_summaries = extensions.task_grade_summaries_for_user(
            db, project_id, current_user.id, task_ids
        )

    # Bulk-fetch this user's TaskAssignments for the page. Replaces the
    # per-task SELECT that previously fired N+1 times.
    assignments_by_task: Dict[str, TaskAssignment] = {}
    if task_ids:
        for assn in (
            db.query(TaskAssignment)
            .filter(
                TaskAssignment.task_id.in_(task_ids),
                TaskAssignment.user_id == current_user.id,
            )
            .all()
        ):
            assignments_by_task[assn.task_id] = assn

    # Locked rows: a task that has not opened to the caller yet (its own or
    # the project's window), shown greyed out with its opening time. Editors
    # and the caller's own submissions are exempt, as in the read guard
    # (enforce_task_read_window).
    from project_window import task_reads_allowed
    from services.project_access import _is_window_editor

    unopened = [t for t in tasks if not task_reads_allowed(project, t)]
    locked_ids = set()
    if unopened and not _is_window_editor(db, current_user, project):
        own = {
            tid
            for (tid,) in db.query(Annotation.task_id)
            .filter(
                Annotation.task_id.in_([t.id for t in unopened]),
                Annotation.completed_by == current_user.id,
                Annotation.was_cancelled == False,  # noqa: E712
            )
            .distinct()
        }
        locked_ids = {t.id for t in unopened if t.id not in own}

    # Enrich with assignment info
    result = []
    for task in tasks:
        assignment = assignments_by_task.get(task.id)
        schedule = task_schedule_payload(project, task)

        task_data = {
            "id": task.id,
            "inner_id": task.inner_id,
            "title": task.title,
            # The task's own schedule and the effective window / time limit,
            # so the list can show when each task opens and closes.
            **schedule,
            "is_labeled": task.is_labeled,
            "has_feedback": task.id in feedback_task_ids,
            "has_evaluation": task.id in evaluation_task_ids,
            "grade_summary": grade_summaries.get(str(task.id)),
            # Not open to the caller yet: the row shows when it opens and
            # does not lead to the task.
            "locked": task.id in locked_ids,
            "opens_at": (
                schedule["effective_window_start_at"] if task.id in locked_ids else None
            ),
            "assignment": (
                {
                    "id": assignment.id,
                    "status": assignment.status,
                    "priority": assignment.priority,
                    "due_date": assignment.due_date,
                    "assigned_at": assignment.assigned_at,
                    "notes": assignment.notes,
                }
                if assignment
                else None
            ),
        }
        result.append(task_data)

    return {
        "tasks": result,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
    }
