"""Project CRUD operations."""

import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.attributes import flag_modified

import extensions
from auth_module import require_user
from auth_module.dependencies import get_current_user
from auth_module.models import User as AuthUser
from celery_client import send_task_safe
from database import SessionLocal, get_async_db, run_sync_on_session
from feature_flags.deps import flag_on
from feature_flags.registry import VARIANT_EXPERIMENTS
from grade_scale_history import apply_grade_scale_write
from live_grading_mode import apply_live_grading_mode_write
from services.analysis_plans import (
    ANALYSIS_PLANS_KEY,
    apply_analysis_plans_write,
    without_analysis_plans,
)
from services.label_config.validator import LabelConfigValidator
from services.label_config.version_service import LabelConfigVersionService
from services.member_privacy import (
    lms_account_ids,
    project_name_mask,
    project_name_masks,
)
from user_display import prefers_pseudonym
from models import (
    LtiPlatformRegistration,
    LtiResourceLink,
    Organization,
    OrganizationGroup,
    OrganizationMembership,
    ProjectPurgeJob,
    User,
)
from notification_service import notify_project_created, notify_project_deleted
from org_groups import (
    attachment_role,
    collapse_linking_groups,
    get_lti_attachment_map_async,
    get_user_group_context_async,
    non_lti_attachment,
    role_at_least,
)
from project_models import Project, ProjectOrganization, Task, project_listable
from project_window import project_task_started_sql
from wizard_drafts import wizard_draft_refusal
from project_purge import (
    PURGE_QUEUE_UNAVAILABLE,
    PurgeQueueUnavailable,
    active_purge_job_async,
    enqueue_purge_job_async,
    supersede_if_stale_async,
)
from project_schemas import PaginatedResponse, ProjectCreate, ProjectResponse, ProjectUpdate
from rubric_structure import with_sheet_default_marker
from routers.projects.deps import ProjectAccess, require_project_access
from routers.projects.helpers import (
    apply_generation_stats,
    apply_mixed_progress,
    calculate_generation_stats_async,
    calculate_generation_stats_batch,
    calculate_project_stats_async,
    calculate_project_stats_batch,
    count_analysis_runs_by_project_async,
    require_org_key_own_organization,
)
from services.project_access import (
    check_user_can_administer_project_async,
    check_user_can_edit_project_async,
    check_user_can_manage_shares_async,
    enforce_project_opened_async,
    get_accessible_project_ids_async,
    get_attempted_project_ids_async,
    get_effective_project_role_async,
    get_first_openings_async,
    get_participant_project_ids_async,
    get_project_access_tier_async,
    get_started_project_ids_async,
    get_upcoming_org_project_ids_async,
    PARTICIPANT_EFFECTIVE_ROLE,
    TIER_ATTEMPTED,
    TIER_FULL,
    TIER_PARTICIPANT,
    resolve_project_roles_batch_async,
)
from services.peer_review import decide_review_role
from task_rubric_service import (
    remirror_project_rubrics,
    rubric_mirrors_changed,
    sheet_default_grade_scale,
)
# Module-level so `from routers.projects.crud import deep_merge_dicts` keeps
# working for existing importers (tests) after the local copy was removed.
from utils.json_merge import deep_merge_dicts

logger = logging.getLogger(__name__)


def _notify_project_created_sync(**kwargs) -> None:
    """Run the sync ``notify_project_created`` on a fresh short-lived sync
    session, for ``run_in_threadpool``. The notification path does Redis and
    Celery broker I/O besides its queries and commit, so it must run in a
    worker thread, not on the event loop through ``AsyncSession.run_sync``;
    its own session also keeps its commit and rollback away from the
    request's pending changes."""
    sync_db = SessionLocal()
    try:
        notify_project_created(db=sync_db, **kwargs)
    finally:
        sync_db.close()


_CREATOR_ROLE_DETAIL = (
    "User with role {role} is not authorized to create projects. "
    "Only organization admins can create projects in an organization."
)


async def _require_attachment_creator_role(
    db: AsyncSession, current_user, org_id: str, group_id: Optional[str] = None
) -> None:
    """403 unless the caller may attach a project to ``(org_id, group_id)``.

    The rule of project creation, the create-new import and newly added
    visibility attachments: an ACTIVE membership in the org, and the
    attachment role (``org_groups.attachment_role``: the org role without a
    group, the group role with one, ORG_ADMIN for org admins) ORG_ADMIN.
    Contributors contribute to projects their admins create; a group Admin
    whose org role is CONTRIBUTOR or ANNOTATOR may create in their group but
    not org-wide. Superadmins pass.
    """
    if current_user.is_superadmin:
        return
    membership = (
        await db.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.user_id == str(current_user.id),
                OrganizationMembership.organization_id == str(org_id),
                OrganizationMembership.is_active.is_(True),
            )
        )
    ).scalars().first()
    if membership is None:
        raise HTTPException(
            status_code=403,
            detail="You are not a member of the target organization",
        )
    user_groups = (
        await get_user_group_context_async(db, str(current_user.id)) if group_id else None
    )
    role = attachment_role(group_id or None, membership.role, user_groups)
    if role is None:
        raise HTTPException(
            status_code=403,
            detail="You can only scope a project to a group you belong to",
        )
    if not role_at_least(role, "ORG_ADMIN"):
        raise HTTPException(
            status_code=403,
            detail=_CREATOR_ROLE_DETAIL.format(role=role),
        )


async def _require_attachment_member(db: AsyncSession, current_user, org_id: str) -> None:
    """403 unless the caller holds an ACTIVE membership in ``org_id``
    (superadmins pass)."""
    if current_user.is_superadmin:
        return
    found = (
        await db.execute(
            select(OrganizationMembership.id).where(
                OrganizationMembership.user_id == str(current_user.id),
                OrganizationMembership.organization_id == str(org_id),
                OrganizationMembership.is_active.is_(True),
            )
        )
    ).first()
    if found is None:
        raise HTTPException(
            status_code=403,
            detail="You are not a member of the target organization",
        )


async def _validate_group_attachment(
    db: AsyncSession, current_user, org_id: str, group_id: str
) -> None:
    """Validate scoping a project attachment to an organization group.

    The group must be an ACTIVE group of the target org, and the caller must
    administer it (:func:`_require_attachment_creator_role`: superadmin,
    ORG_ADMIN of the org, or the group's Admin; a group CONTRIBUTOR or
    ANNOTATOR may not scope a project to the group).
    """
    group = (
        await db.execute(
            select(OrganizationGroup).where(OrganizationGroup.id == str(group_id))
        )
    ).scalar_one_or_none()
    if not group or str(group.organization_id) != str(org_id):
        raise HTTPException(
            status_code=400,
            detail="Group does not belong to the target organization",
        )
    if not group.is_active:
        raise HTTPException(status_code=400, detail="Group is not active")
    await _require_attachment_creator_role(db, current_user, org_id, group_id)


def _notify_project_deleted_sync(**kwargs) -> None:
    """Run the sync ``notify_project_deleted`` on a fresh short-lived sync
    session in a worker thread (see :func:`_notify_project_created_sync`)."""
    sync_db = SessionLocal()
    try:
        notify_project_deleted(db=sync_db, **kwargs)
    finally:
        sync_db.close()


def _create_initial_report_draft_sync(sync_db, project_id: str, user_id: str) -> None:
    """The sync ``create_initial_report_draft`` (the report service is
    sync-only and lives in /shared), for ``run_sync_on_session``."""
    from report_service import create_initial_report_draft

    create_initial_report_draft(sync_db, project_id, user_id)


def _calculate_project_stats_batch_sync(sync_db, project_ids):
    """The sync batch stats helper, for ``run_sync_on_session``.

    ``calculate_project_stats_batch`` reads from ``project_summaries`` (with a
    live fallback) and has no async twin — it stays sync and runs on the
    request's asyncpg connection via ``AsyncSession.run_sync``.
    """
    return calculate_project_stats_batch(sync_db, project_ids)


def _calculate_generation_stats_batch_sync(sync_db, projects):
    """The sync batch generation-stats helper, for ``run_sync_on_session``.

    The helper only reads each project's ``id`` (already loaded on the
    async-fetched objects) to scope its own ``project_summaries`` query.
    """
    return calculate_generation_stats_batch(sync_db, projects)


# XSS Prevention (Issue #798):
# - label_config is validated at input (label_config_validator.py)
# - Field metadata is sanitized at output (label_config_parser.py + label_config_sanitizer.py)
# - See tests: test_label_config_sanitizer.py, test_label_config_parser_sanitization.py

router = APIRouter()


@router.get("/", response_model=PaginatedResponse[ProjectResponse])
async def list_projects(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),  # Default 100 like Label Studio
    search: Optional[str] = None,
    is_archived: Optional[bool] = None,
    kind: Optional[str] = Query(
        None,
        description=(
            'Filter by project kind, e.g. "exam" or "flashcard_collection" (extended '
            "student experience). Omit to include every kind."
        ),
    ),
    origin: Optional[str] = Query(
        None,
        description=(
            'Filter by project origin, e.g. "student". Omit to include every '
            "origin (the expert view stays able to surface student datasets)."
        ),
    ),
    only_deleted: bool = Query(
        False,
        description=(
            "Superadmin only: list ONLY soft-deleted projects (the deleted-"
            "projects view). Ignored for everyone else."
        ),
    ),
    include_all_private: bool = Query(
        False,
        description=(
            "Superadmin-only: include other users' private projects in the "
            "response. Defaults to False so a superadmin's projects browser "
            "behaves like a regular user's (own private + public + org-scoped). "
            "Ignored for non-superadmins."
        ),
    ),
    include_locked: bool = Query(
        False,
        description=(
            "Also list, as locked rows, the org exams and decks the caller "
            "will reach once their access window opens (title, type and "
            "opening time only). Rows the caller already lists are marked "
            "locked whatever this flag says."
        ),
    ),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    List every project the caller may open, through any of their orgs.

    The selected organization is not a read boundary: the list is the
    union of the caller's own private projects, the projects each active
    org membership lists, the LMS-linked exams they open as staff, the
    public projects, and the rows reached only through the participant or
    attempted tier. Every row carries the
    caller's ``access_tier``, ``effective_role`` and ``can_edit``.

    Superadmins see every org's projects plus their own private ones by
    default; pass include_all_private=true to surface every project in the
    system.

    A row nothing of which opens to the caller yet is ``locked``: it
    carries only the id, title, type and ``opens_at`` (see
    :func:`_locked_project_response`). With include_locked=true the list
    also holds the org exams and decks that open later
    (``get_upcoming_org_project_ids_async``), which it leaves out otherwise.
    """

    try:
        # Projects reached only through the participant tier (share link,
        # entitlement, org exam) and only through an own submission
        # (attempted tier) are listed next to the full-tier set.
        participant_map: Dict[str, str] = {}
        # Likewise the projects the user reaches only through an own
        # submission (attempted tier): listed read-only whatever the window /
        # archive / membership state, so a student keeps finding their exam.
        attempted_ids: set = set()
        # Org exams and decks the caller reaches only once they open, listed
        # as locked rows on request (the projects list and the dashboard).
        upcoming_ids: set = set()
        if not current_user.is_superadmin:
            participant_map = await get_participant_project_ids_async(db, current_user.id)
            attempted_ids = await get_attempted_project_ids_async(db, current_user.id)
            if include_locked and not only_deleted:
                upcoming_ids = (
                    await get_upcoming_org_project_ids_async(db, current_user.id)
                    - set(participant_map)
                    - attempted_ids
                )

        # Use shared helper for consistent org-context filtering
        try:
            accessible_ids = await get_accessible_project_ids_async(
                db,
                current_user,
                # The deleted view must not be pre-filtered by the alive-only
                # id helper; superadmin + include_all_private returns None
                # (no id filter) and the only_deleted base filter takes over.
                include_all_private=include_all_private
                or (only_deleted and current_user.is_superadmin),
            )
        except HTTPException:
            if not participant_map and not attempted_ids and not upcoming_ids:
                raise
            accessible_ids = []
        if accessible_ids is not None:
            upcoming_ids -= set(accessible_ids)

        # Eager-load every relationship the response reads (creator + the two
        # organization paths) so the async engine never lazy-loads during
        # from_orm serialization (MissingGreenlet). The two collection loads
        # require .unique() before .scalars().all().
        accessible_set = set(accessible_ids) if accessible_ids is not None else None
        base_filters = []
        # Soft delete (093): hidden from every list by default; the
        # superadmin deleted-projects view flips the filter. Creation-wizard
        # drafts (141) are never listed here (the wizard lists them itself);
        # a discarded draft whose purge has not finished shows in the
        # deleted view, flagged by ``is_wizard_draft``.
        if only_deleted and current_user.is_superadmin:
            base_filters.append(Project.deleted_at.isnot(None))
        else:
            base_filters.append(project_listable())
        if accessible_ids is not None:
            id_filter = Project.id.in_(accessible_ids)
            if participant_map:
                id_filter = or_(id_filter, Project.id.in_(list(participant_map.keys())))
            if attempted_ids:
                id_filter = or_(id_filter, Project.id.in_(list(attempted_ids)))
            if upcoming_ids:
                id_filter = or_(id_filter, Project.id.in_(sorted(upcoming_ids)))
            base_filters.append(id_filter)
        if search:
            description_match = Project.description.ilike(f"%{search}%")
            if not current_user.is_superadmin:
                # A locked row shows its title only: matching its description
                # would tell whether a word occurs in it.
                hidden = await _locked_description_matches(
                    db, current_user, base_filters, description_match, attempted_ids
                )
                if hidden:
                    description_match = description_match & Project.id.notin_(
                        sorted(hidden)
                    )
            base_filters.append(Project.title.ilike(f"%{search}%") | description_match)

        # Archive filter runs in SQL (the column exists and is indexed) so it
        # is applied before LIMIT/OFFSET — pagination counts stay correct and no
        # archived row ever reaches the response (the old post-pagination Python
        # filter both broke the totals and let archived rows leak on page
        # boundaries / when the param was dropped by a caller).
        if is_archived is not None:
            base_filters.append(Project.is_archived.is_(is_archived))

        # Student-experience tag filters (extended). Plain equality on the
        # indexed columns; both default to None so existing callers are
        # unaffected and the expert/benchmark view can still list everything.
        if kind is not None:
            base_filters.append(Project.kind == kind)
        if origin is not None:
            base_filters.append(Project.origin == origin)

        # The archive carve-out for org ANNOTATORs is part of the id set
        # (project_access._pick_member_org_projects), so archived rows an annotator
        # may not open never reach the response.

        # Pagination
        count_stmt = select(func.count()).select_from(Project)
        for f in base_filters:
            count_stmt = count_stmt.where(f)
        total_count = (await db.execute(count_stmt)).scalar() or 0

        list_stmt = (
            select(Project)
            .options(
                joinedload(Project.creator),
                selectinload(Project.organizations),  # Load organizations directly
                selectinload(Project.project_organizations).joinedload(
                    ProjectOrganization.organization
                ),
            )
            # Newest first, with the id as tie-breaker, so pages are stable
            # (no row on two pages or on none) and page 1 holds the newest
            # projects, which the dashboard's recent list relies on.
            .order_by(Project.created_at.desc(), Project.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        for f in base_filters:
            list_stmt = list_stmt.where(f)
        projects = (await db.execute(list_stmt)).scalars().unique().all()

        # Build enriched responses

        # Batch fetch statistics for all projects (avoids N+1 query problem)
        project_ids = [project.id for project in projects]
        stats_map = await run_sync_on_session(
            db, _calculate_project_stats_batch_sync, project_ids
        )
        # Completed analysis runs, one grouped count on this session (the
        # same statement as the detail's count).
        # Analysis runs belong to variant_experiments (core 2.75).
        analysis_counts = (
            await count_analysis_runs_by_project_async(db, project_ids)
            if await flag_on(db, current_user, VARIANT_EXPERIMENTS)
            else {}
        )
        gen_stats_map = await run_sync_on_session(
            db, _calculate_generation_stats_batch_sync, projects
        )

        # Creators that are LMS accounts are shown by pseudonym unless the
        # viewer may see their real name on that project (D8).
        # One hook call for the whole page (no per-row lookups).
        lms_creator_ids = await lms_account_ids(
            db, {p.created_by for p in projects if p.creator is not None}
        )
        creator_masks = await _creator_masks(
            db, projects, current_user, lms_creator_ids
        )
        # The caller's role and edit right per row, from one page-wide load
        # (no per-row queries), so the UI gates on the project and never on
        # the selected organization.
        roles = await resolve_project_roles_batch_async(db, current_user, projects)

        # Locked rows: nothing of the project opens to the caller yet. Editors
        # (superadmins included) and callers with an own submission are
        # exempt, as the read window guards exempt them.
        locked_ids: set = set()
        if not current_user.is_superadmin:
            candidates = [
                p
                for p in projects
                if not roles.get(str(p.id), (None, False))[1]
                and str(p.id) not in attempted_ids
            ]
            started = await get_started_project_ids_async(db, [p.id for p in candidates])
            locked_ids = {str(p.id) for p in candidates} - started
        openings = await get_first_openings_async(
            db, [p for p in projects if str(p.id) in locked_ids]
        )

        enriched_projects = []
        for project in projects:
            if str(project.id) in locked_ids:
                enriched_projects.append(
                    _locked_project_response(project, openings.get(str(project.id)))
                )
                continue
            response = ProjectResponse.from_orm(project)
            response.created_by_name = _masked_creator_name(project, creator_masks)
            via = participant_map.get(str(project.id))
            outside_full = accessible_set is not None and project.id not in accessible_set
            effective_role, can_edit, can_administer = roles.get(
                str(project.id), (None, False, False)
            )
            if via is not None and outside_full:
                response.access_tier = TIER_PARTICIPANT
                response.participant_via = via
                _strip_participant_fields(response)
                # Participants behave like org annotators everywhere
                # (get_effective_project_role's fallback).
                effective_role = effective_role or PARTICIPANT_EFFECTIVE_ROLE
                can_edit = False
                can_administer = False
            elif outside_full and str(project.id) in attempted_ids:
                # Precedence full > participant > attempted, like the
                # per-project resolver.
                response.access_tier = TIER_ATTEMPTED
                _strip_participant_fields(response)
                can_edit = False
                can_administer = False
            else:
                response.access_tier = TIER_FULL
            response.effective_role = effective_role
            response.can_edit = can_edit
            response.can_administer = can_administer

            # Apply pre-fetched statistics
            stats = stats_map.get(
                project.id,
                {
                    'task_count': 0,
                    'completed_tasks_count': 0,
                    'annotation_count': 0,
                    'evaluation_count': 0,
                    'evaluations_completed_count': 0,
                },
            )
            response.task_count = stats['task_count']
            response.completed_tasks_count = stats['completed_tasks_count']
            response.annotation_count = stats['annotation_count']
            response.evaluation_count = stats['evaluation_count']
            response.evaluations_completed_count = stats['evaluations_completed_count']
            response.analysis_count = analysis_counts.get(project.id, 0)
            # Mirror to legacy aliases (see calculate_project_stats note).
            response.num_tasks = response.task_count
            response.num_annotations = response.annotation_count

            # Apply pre-fetched generation statistics (no DB query per project)
            gen_stats = gen_stats_map.get(
                project.id, {"generation_count": 0, "completed_generations": 0}
            )
            apply_generation_stats(project, response, gen_stats)

            # Progress: weighted mix across enabled stages. Uses the
            # already-fetched generation completion count to stay query-free.
            apply_mixed_progress(project, response, gen_stats.get("completed_generations", 0))

            # Note: organizations are already handled in from_orm method
            # Don't need to set them again here

            # Note: organization and organization_id fields removed from schema
            # These were legacy fields that no longer exist in ProjectResponse

            enriched_projects.append(response)

        # is_archived is applied in SQL above and the annotator carve-out is
        # part of the id set, so total_count already reflects the filtered
        # set: no post-pagination filtering needed.
        total_pages = math.ceil(total_count / page_size) if total_count > 0 else 0

        return PaginatedResponse(
            items=enriched_projects,
            total=total_count,
            page=page,
            page_size=page_size,
            pages=total_pages,
        )

    except HTTPException:
        raise
    except Exception as e:
        import traceback

        logger.error(f"Error fetching projects for user {current_user.id}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch projects. Please contact support if the issue persists.",
        )


@router.post("/", response_model=ProjectResponse)
async def create_project(
    project: ProjectCreate,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a new project.

    The body decides where the project lives: ``organization_id`` creates an
    org-assigned project (the caller needs an active ORG_ADMIN membership
    there, or the Admin role of the named group; a superadmin may target any
    existing org), ``is_public=True`` a public project (visible to all authenticated
    users; public_role defaults to ANNOTATOR), otherwise a private one.
    A request made with an organization access key must name the key's
    organization (400 ``organization_required`` otherwise), so the project
    never belongs to the key's service account alone.
    """

    # Generate unique ID
    project_id = str(uuid.uuid4())

    target_org_id = project.organization_id or None
    require_org_key_own_organization(request, target_org_id)
    is_public = bool(project.is_public)
    if is_public and (project.is_private or target_org_id):
        raise HTTPException(
            status_code=400,
            detail="A public project cannot also be private or belong to an organization",
        )
    if target_org_id and project.is_private:
        raise HTTPException(
            status_code=400,
            detail="A project cannot be private and belong to an organization",
        )
    public_role = project.public_role if is_public else None
    if is_public and public_role not in ("ANNOTATOR", "CONTRIBUTOR"):
        public_role = "ANNOTATOR"

    is_private = not is_public and not target_org_id

    if target_org_id:
        # Organization mode: the caller names the org (and optionally a
        # group); membership and role are checked there, never in a
        # selected context. With a group the group role decides
        # (_validate_group_attachment below, after the group itself is
        # validated); org-wide needs org role ORG_ADMIN.
        if project.organization_group_id:
            await _require_attachment_member(db, current_user, target_org_id)
        else:
            await _require_attachment_creator_role(db, current_user, target_org_id)

    # Validate label_config if provided (including empty strings)
    if project.label_config != None:  # noqa: E711
        is_valid, errors = LabelConfigValidator.validate(project.label_config)
        if not is_valid:
            raise HTTPException(
                status_code=422, detail={"message": "Invalid label configuration", "errors": errors}
            )

    db_project = Project(
        id=project_id,
        title=project.title,
        description=project.description,
        created_by=current_user.id,
        label_config=project.label_config,
        expert_instruction=project.expert_instruction,
        show_instruction=project.show_instruction,
        show_skip_button=project.show_skip_button,
        enable_empty_annotation=project.enable_empty_annotation,
        is_private=is_private,
        is_public=is_public,
        public_role=public_role,
        # Write-once student-experience tags (extended). Plain string passthrough
        # — there is no ProjectUpdate counterpart, so these can only ever be set
        # here at creation.
        kind=project.kind,
        origin=project.origin,
        icon=project.icon,
        # Timed access window (optional at creation; also editable via ProjectUpdate).
        window_start_at=project.window_start_at,
        window_end_at=project.window_end_at,
        # Grading steps stay visible after submit even when the reference
        # solution is hidden; NULL ("follow the reference") is legacy only.
        annotator_step_detail_after_submit=True,
        grading_release_mode=project.grading_release_mode,
        human_grade_release_mode=project.human_grade_release_mode,
        # A project created from 2.109 on gets the 40 % key with its first
        # grading-sheet method (rubric_structure.with_sheet_default_grade_scale).
        evaluation_config=with_sheet_default_marker(None),
    )

    db.add(db_project)

    # Create organization assignment only for org-scoped projects
    if target_org_id:
        # The org must exist, or the ProjectOrganization insert dies on the
        # FK with a 500 (a superadmin may name any org id).
        target_org = (
            await db.execute(
                select(Organization.id).where(Organization.id == target_org_id)
            )
        ).first()
        if target_org is None:
            raise HTTPException(
                status_code=404, detail="Target organization not found"
            )
        group_id = project.organization_group_id or None
        if group_id:
            await _validate_group_attachment(
                db, current_user, target_org_id, group_id
            )
        project_org = ProjectOrganization(
            id=str(uuid.uuid4()),
            project_id=project_id,
            organization_id=target_org_id,
            group_id=group_id,
            assigned_by=current_user.id,
        )
        db.add(project_org)

    await db.commit()
    await db.refresh(db_project)

    # Auto-create report draft for progressive building (Issue #770). The
    # report service is sync-only (lives in /shared); it runs on the request
    # session's connection via run_sync, never on the AsyncSession itself.
    try:
        await run_sync_on_session(
            db, _create_initial_report_draft_sync, project_id, current_user.id
        )
    except Exception as e:
        logger.error(f"Failed to create initial report draft: {e}")

    # Load relationships for enriched response. from_orm reads project.creator
    # and project.organizations, so eager-load both (plus project_organizations
    # → organization, preserving the original sync options).
    result = await db.execute(
        select(Project)
        .options(
            joinedload(Project.creator),
            selectinload(Project.organizations),
            selectinload(Project.project_organizations).joinedload(
                ProjectOrganization.organization
            ),
        )
        .where(Project.id == project_id)
    )
    db_project = result.scalars().unique().one_or_none()

    # Send notification about project creation (only for org projects). The
    # notification path is sync-only (queries, commit, Redis and broker
    # I/O); it runs on a short-lived sync session in a worker thread.
    # Failures are swallowed by design.
    if target_org_id:
        try:
            await run_in_threadpool(
                _notify_project_created_sync,
                project_id=str(db_project.id),
                project_title=str(db_project.title),
                creator_name=str(current_user.name),
                organization_id=str(target_org_id),
                creator_id=str(current_user.id),
            )
        except Exception as e:
            import traceback

            logger.error(f"Failed to send project creation notification: {e}")
            logger.error(f"Traceback: {traceback.format_exc()}")

    # Build response with enriched fields
    response = ProjectResponse.from_orm(db_project)
    response.created_by_name = current_user.name

    if target_org_id:
        org_row = (
            await db.execute(
                select(Organization.name).where(Organization.id == target_org_id)
            )
        ).scalar_one_or_none()
        org_name = org_row or "Unknown"
        response.organizations = [{"id": target_org_id, "name": org_name}]
    else:
        response.organizations = []

    tier = await get_project_access_tier_async(db, current_user, project_id, project=db_project)
    await _apply_caller_fields(db, current_user, db_project, response, tier)

    return response


async def _locked_description_matches(
    db, user, filters, description_match, attempted_ids
) -> set:
    """Ids of the listed projects whose description matches the search but
    whose row is locked for ``user`` (no task readable now, no own
    submission, no edit right: the list's locked rule)."""
    stmt = (
        select(Project)
        .options(
            selectinload(Project.project_organizations).joinedload(
                ProjectOrganization.organization
            )
        )
        .where(description_match, ~project_task_started_sql(Project), *filters)
    )
    if attempted_ids:
        stmt = stmt.where(Project.id.notin_(sorted(attempted_ids)))
    candidates = (await db.execute(stmt)).scalars().unique().all()
    roles = await resolve_project_roles_batch_async(db, user, candidates)
    return {
        str(p.id) for p in candidates if not roles.get(str(p.id), (None, False))[1]
    }


def _locked_project_response(project, opens_at) -> ProjectResponse:
    """The list row of a project that has not opened to the caller yet.

    Only what a locked entry shows: the id, title, type (kind and icon),
    whether it is archived (the list's archive filter),
    when it opens and its creation time (the list's order). No description,
    counts, organizations, creator or settings, so the row tells nothing the
    caller could not see once it opens beyond that it will open.
    """
    return ProjectResponse(
        id=str(project.id),
        title=project.title,
        created_by="",
        created_at=project.created_at,
        kind=getattr(project, "kind", None),
        icon=getattr(project, "icon", None),
        is_archived=bool(project.is_archived),
        locked=True,
        opens_at=opens_at,
    )


def _strip_participant_fields(response: ProjectResponse) -> None:
    """Remove editor material from a participant-tier project response.

    Stripped: ``evaluation_config`` (judge prompts / rubrics / model choices),
    ``generation_config`` (prompt structures), ``llm_model_ids`` and
    ``korrektur_config`` (grader part definitions and point budgets).
    Deliberately KEPT because the solver surface needs them: ``label_config``
    (renders the annotation UI; task-data blinding is separate)
    and ``conditional_instructions`` (annotator-facing instruction
    variants).
    """
    response.evaluation_config = None
    response.generation_config = None
    response.llm_model_ids = None
    if hasattr(response, "korrektur_config"):
        response.korrektur_config = None


def _creator_shown_as_is(creator, viewer) -> bool:
    """The creator's name needs no masking check for ``viewer``: the viewer
    is the creator or a superadmin, or the creator turned the pseudonym off.
    Mirrors the candidate rule of ``member_privacy``."""
    if getattr(viewer, "is_superadmin", False) is True:
        return True
    if str(creator.id) == str(getattr(viewer, "id", "") or ""):
        return True
    return not prefers_pseudonym(creator)


async def _creator_label(db, project, viewer, lms_creator_ids=None):
    """``created_by_name`` for ``viewer``: the creator's name, or their
    pseudonym when the creator is an LMS account whose real name the viewer
    may not see on this project (D8), or when the viewer sees the project
    as a visitor (public without edit rights, or reached only at the
    participant or attempted tier;
    ``member_privacy.public_visitor_project_ids``). ``lms_creator_ids`` is the batch
    answer of ``lms_account_ids`` when the caller already has it."""
    creator = project.creator
    if creator is None:
        return None
    if lms_creator_ids is not None and str(creator.id) not in lms_creator_ids:
        return creator.name
    if _creator_shown_as_is(creator, viewer):
        return creator.name
    mask = await project_name_mask(
        db,
        [creator],
        viewer=viewer,
        project_id=str(project.id),
        lms_ids=lms_creator_ids,
    )
    return mask.label(creator)


async def _creator_masks(db, projects, viewer, lms_creator_ids) -> dict:
    """Name masks of the creators of ``projects`` that may need one, keyed
    by project id, from a single hook call: LMS creators, and on the
    projects the viewer sees as a visitor (public without edit rights, or
    reached only at the participant or attempted tier) every creator who
    prefers their pseudonym, as the detail's :func:`_creator_label` does."""
    targets = {
        str(p.id): [p.creator]
        for p in projects
        if p.creator is not None and not _creator_shown_as_is(p.creator, viewer)
    }
    if not targets:
        return {}
    return await project_name_masks(
        db, targets, viewer=viewer, lms_ids=lms_creator_ids
    )


def _masked_creator_name(project, creator_masks: dict):
    creator = project.creator
    if creator is None:
        return None
    mask = creator_masks.get(str(project.id))
    return mask.label(creator) if mask is not None else creator.name


async def _apply_caller_fields(db, current_user, project, response, tier) -> None:
    """Set the caller's per-project fields on a single-project response.

    The frontend replaces its project with every single-project response
    and gates the whole page on these fields, so GET and PATCH must both
    return them (a PATCH without them showed editors the participant view).
    """
    response.access_tier = tier
    response.effective_role = await get_effective_project_role_async(db, current_user, project)
    response.can_edit = await check_user_can_edit_project_async(db, current_user, str(project.id))
    response.can_administer = await check_user_can_administer_project_async(
        db, current_user, str(project.id)
    )
    response.can_manage_shares = await check_user_can_manage_shares_async(
        db, current_user, project
    )
    response.viewer_review_role = decide_review_role(
        effective_role=response.effective_role,
        access_tier=tier,
        project=project,
        is_service_account=bool(getattr(current_user, "is_service_account", False)),
    )
    if tier == TIER_PARTICIPANT:
        participant_map = await get_participant_project_ids_async(db, current_user.id)
        response.participant_via = participant_map.get(str(project.id))
    if tier in (TIER_PARTICIPANT, TIER_ATTEMPTED):
        _strip_participant_fields(response)


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get project details

    Returns enriched project data including:
    - created_by_name: The name of the user who created the project
    - organization: Object with organization id and name
    """

    result = await db.execute(
        select(Project)
        .options(
            joinedload(Project.creator),
            selectinload(Project.organizations),  # Load organizations directly
            selectinload(Project.project_organizations).joinedload(
                ProjectOrganization.organization
            ),
        )
        .where(Project.id == project_id)
    )
    project = result.scalars().unique().one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Check access using shared helper. Pass the already-loaded project so the
    # async helper doesn't re-query it.
    # Soft-deleted (093): does not exist for non-superadmins.
    if project.deleted_at is not None and not current_user.is_superadmin:
        raise HTTPException(status_code=404, detail="Project not found")

    tier = await get_project_access_tier_async(
        db, current_user, project_id, project=project
    )
    if tier is None and str(project.id) not in await get_upcoming_org_project_ids_async(
        db, current_user.id
    ):
        raise HTTPException(status_code=403, detail="Access denied")
    # A project listed as a locked row does not open by URL either.
    await enforce_project_opened_async(db, current_user, project)

    # Build response with enriched fields
    response = ProjectResponse.from_orm(project)
    response.created_by_name = await _creator_label(db, project, current_user)
    await _apply_caller_fields(db, current_user, project, response, tier)

    # Per-task windows: the labeling page then counts the tasks the caller
    # can reach, not every task of the project.
    from services.project_access import project_has_task_windows_async

    response.has_task_windows = await project_has_task_windows_async(db, project)

    # Calculate statistics
    await calculate_project_stats_async(db, project.id, response, project=project)
    await calculate_generation_stats_async(db, project, response)

    # Note: organizations are already handled in from_orm method
    # Don't need to set them again here

    # Note: organization and organization_id fields removed from schema
    # These were legacy fields that no longer exist in ProjectResponse

    return response


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str,
    update: ProjectUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update project configuration"""

    # FOR UPDATE: the JSONB config columns are deep-merged read-merge-write
    # below; the row lock serializes concurrent writers so neither can
    # resurrect the other's stale keys (issue #291)
    result = await db.execute(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.deleted_at is not None and not current_user.is_superadmin:
        # Soft-deleted (093): not editable, not even by its creator.
        raise HTTPException(status_code=404, detail="Project not found")

    # Changing a project administers it: superadmins, its effective
    # ORG_ADMINs, and the creator only where no organization shares it by
    # hand. Contributors (organization creators included) only contribute.
    if not await check_user_can_administer_project_async(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Permission denied")

    # Update fields
    update_data = update.dict(exclude_unset=True)

    # evaluation_config is written by the eval-config PUT too. Both writers
    # merge the same way (the Notenschlüssel is replaced as one unit) and run
    # the same checks on the merged document, before anything is written.
    # An explicit null leaves the stored document as it is.
    eval_config_before = None
    eval_config_after = None
    if "evaluation_config" in update_data:
        eval_config_body = update_data.pop("evaluation_config")
        # Analysis plans belong to variant_experiments (core 2.75): off for
        # the caller, the body's plans are ignored and the stored ones stay.
        if (
            isinstance(eval_config_body, dict)
            and ANALYSIS_PLANS_KEY in eval_config_body
            and not await flag_on(db, current_user, VARIANT_EXPERIMENTS)
        ):
            eval_config_body = without_analysis_plans(eval_config_body)
        if eval_config_body is not None:
            from routers.evaluations.config import (
                merge_evaluation_config,
                validate_evaluation_config_write,
            )

            eval_config_before = project.evaluation_config or {}
            eval_config_after = merge_evaluation_config(eval_config_before, eval_config_body)
            validate_evaluation_config_write(eval_config_body, eval_config_after)
            # A marked project's first grading-sheet method brings the 40 %
            # key, as on the eval-config PUT
            # (rubric_structure.with_sheet_default_grade_scale).
            # A Falllösung method that has not graded anything yet does
            # not hold the key back (task_rubric_service).
            eval_config_after = await sheet_default_grade_scale(
                db, project.id, eval_config_before, eval_config_after, eval_config_body
            )
            # Same audit as the eval-config PUT: the key's trail is
            # server-owned and every change of the key is appended.
            eval_config_after = apply_grade_scale_write(
                eval_config_before, eval_config_after, actor_id=str(current_user.id)
            )
            # ... and the live grading mode's trail.
            eval_config_after = apply_live_grading_mode_write(
                eval_config_before, eval_config_after, actor_id=str(current_user.id)
            )
            # Analysis plans: spec hash and save stamp are server-owned.
            eval_config_after = apply_analysis_plans_write(
                eval_config_before,
                eval_config_after,
                eval_config_body,
                actor_id=str(current_user.id),
            )

    # Peer review lets participants grade each other's work, so switching it
    # is the project owner's call: the creator, an org or group admin through
    # an attachment, or a superadmin (effective role ORG_ADMIN), not every
    # editor. Echoing the stored value back is no change, and an explicit
    # null leaves it (NOT NULL column).
    if "peer_review_enabled" in update_data and update_data["peer_review_enabled"] is None:
        update_data.pop("peer_review_enabled")
    if (
        "peer_review_enabled" in update_data
        and update_data["peer_review_enabled"] != bool(project.peer_review_enabled)
        and await get_effective_project_role_async(db, current_user, project) != "ORG_ADMIN"
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "peer_review_admin_only",
                "message": "Only a project admin can turn peer review on or off",
            },
        )

    # Kind is editable on expert projects (the extended student surfaces key
    # discovery off it), but a student-origin project can never be un-flagged
    # back into the public/expert lanes. Only kind CHANGES are rejected, so a
    # client echoing the current value back keeps working.
    if (
        "kind" in update_data
        and update_data["kind"] != project.kind
        and getattr(project, "origin", None) == "student"
    ):
        raise HTTPException(
            status_code=403,
            detail="The kind of a student-created project cannot be changed",
        )

    # Handle field mappings
    if "instructions" in update_data:
        # Map frontend 'instructions' to database 'expert_instruction'
        update_data["expert_instruction"] = update_data.pop("instructions")

    # Handle backward compatibility for llm_model_ids
    # If llm_model_ids is provided, also update generation_config for consistency
    if "llm_model_ids" in update_data:
        import logging

        logging.warning(
            f"Project {project_id}: llm_model_ids is deprecated. "
            "Automatically migrating to generation_config.selected_configuration.models"
        )

        # Get or create generation_config structure
        generation_config = project.generation_config or {}
        if "selected_configuration" not in generation_config:
            generation_config["selected_configuration"] = {}

        # Update models in generation_config
        generation_config["selected_configuration"]["models"] = update_data["llm_model_ids"]
        update_data["generation_config"] = generation_config

    # Check if min_annotations_per_task is being updated
    "min_annotations_per_task" in update_data

    # Handle label_config versioning
    if "label_config" in update_data:
        new_schema = update_data["label_config"]

        # Validate new schema before updating
        if new_schema:
            is_valid, errors = LabelConfigValidator.validate(new_schema)
            if not is_valid:
                raise HTTPException(
                    status_code=422,
                    detail={"message": "Invalid label configuration", "errors": errors},
                )

        # Check if schema actually changed
        if LabelConfigVersionService.has_schema_changed(project, new_schema):
            import logging

            old_version = project.label_config_version or "v1"

            # Update version and store history
            new_version = LabelConfigVersionService.update_version_history(
                project=project,
                new_label_config=new_schema,
                description=update_data.get("version_description", "Schema updated via API"),
                user_id=current_user.id,
            )

            logging.info(
                f"Project {project_id}: Label config schema updated from {old_version} to {new_version}"
            )

            # Remove label_config from update_data since it was already set by update_version_history
            update_data.pop("label_config")
            # Remove version_description if present (not a model field)
            update_data.pop("version_description", None)

    grade_scale_moved = False
    if eval_config_after is not None:
        grade_scale_moved = rubric_mirrors_changed(eval_config_before, eval_config_after)
        project.evaluation_config = eval_config_after
        flag_modified(project, "evaluation_config")
        logger.info(f"Project {project_id}: Deep merged evaluation_config update")
        # Same hook as the eval-config PUT: extended derives its Korrektur
        # fields from the saved evaluation_configs. Runs before the other
        # fields of the body are applied, so an explicit korrektur_enabled /
        # korrektur_config in the same PATCH still wins. The hook is sync and
        # takes a sync session, hence run_sync.
        saved_eval_config = eval_config_after
        await db.run_sync(
            lambda session: extensions.run_after_eval_config_save(
                session, project, saved_eval_config
            )
        )

    for field, value in update_data.items():
        if hasattr(project, field):
            # Special handling for generation_config to preserve nested fields (Issue #818)
            # Deep merge prevents loss of data when updating models vs. prompt structures independently
            if field == "generation_config":
                current_config = project.generation_config or {}
                merged_config = deep_merge_dicts(current_config, value)
                setattr(project, field, merged_config)

                # Ensure SQLAlchemy tracks the JSONB field change
                flag_modified(project, "generation_config")
                logger.info(f"Project {project_id}: Deep merged generation_config update")
            else:
                setattr(project, field, value)

    # The grading sheets' task-data mirrors end in the key that grades the
    # exam (or carry none when no method grades on it); a change of either
    # re-renders them in the same transaction.
    if grade_scale_moved:
        await remirror_project_rubrics(db, project.id, project.evaluation_config)

    await db.commit()

    # Note: Progress is recalculated automatically when fetching the project
    # via the schema's from_orm method

    await db.refresh(project)

    # Reload with relationships for enriched response. from_orm reads
    # project.creator and project.organizations, so eager-load both (plus the
    # project_organizations → organization chain from the original options).
    result = await db.execute(
        select(Project)
        .options(
            joinedload(Project.creator),
            selectinload(Project.organizations),
            selectinload(Project.project_organizations).joinedload(
                ProjectOrganization.organization
            ),
        )
        .where(Project.id == project_id)
    )
    project = result.scalars().unique().one_or_none()

    # Build response with enriched fields
    response = ProjectResponse.from_orm(project)
    response.created_by_name = await _creator_label(db, project, current_user)
    tier = await get_project_access_tier_async(db, current_user, project_id, project=project)
    await _apply_caller_fields(db, current_user, project, response, tier)

    # Calculate statistics including generation_models_count
    await calculate_project_stats_async(db, project.id, response, project=project)
    await calculate_generation_stats_async(db, project, response)

    # Note: organizations are already handled in from_orm method
    # Don't need to set them again here

    # Note: organization and organization_id fields removed from schema
    # These were legacy fields that no longer exist in ProjectResponse

    return response


async def _can_soft_delete(db: AsyncSession, current_user, project: Project) -> bool:
    """Who may (soft-)delete ``project``. The rule lives in
    :func:`services.project_access.get_soft_deletable_project_ids_async`
    (superadmin; the creator of a private project or of one without manual
    org rows; an active ORG_ADMIN of an org a non-private project is shared
    with by hand, never through an LMS link), so the delete controls of the
    student exam views can ask the same question in bulk."""
    from services.project_access import get_soft_deletable_project_ids_async

    return project.id in await get_soft_deletable_project_ids_async(
        db, current_user, [project]
    )


async def _notify_deleted(db, project_id, project_title, current_user):
    first_org_id = (
        await db.execute(
            select(ProjectOrganization.organization_id)
            .where(ProjectOrganization.project_id == project_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    try:
        await run_in_threadpool(
            _notify_project_deleted_sync,
            project_id=project_id,
            project_title=project_title,
            deleted_by_user_id=current_user.id,
            deleted_by_username=current_user.name,
            organization_id=first_org_id,
        )
    except Exception as e:
        # Don't fail the deletion if notification fails
        print(f"Failed to send project deletion notification: {e}")


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """SOFT-delete a project (migration 093): stamp ``deleted_at`` so it
    disappears from every surface for every non-superadmin — creator and org
    included — while ALL data (tasks, annotations/grades, SRS history,
    comments, rubrics, reports…) survives. Superadmins restore or truly purge
    from the deleted-projects view (``/projects/deleted``,
    ``DELETE /projects/{id}/purge``)."""

    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    # A soft-deleted project does not exist for non-superadmins.
    if not project or (
        project.deleted_at is not None and not current_user.is_superadmin
    ):
        raise HTTPException(status_code=404, detail="Project not found")

    if not await _can_soft_delete(db, current_user, project):
        raise HTTPException(
            status_code=403,
            detail="Only superadmins, creators of private projects or org admins can delete projects",
        )

    if project.is_wizard_draft:
        # A creation-wizard draft is discarded: soft delete plus its purge,
        # and no deletion notification (nobody else ever saw it).
        from routers.projects.wizard_drafts import discard_wizard_draft

        return await discard_wizard_draft(db, current_user, project)

    project_title = project.title
    if project.deleted_at is None:
        project.deleted_at = datetime.now(timezone.utc)
        project.deleted_by = str(current_user.id)
        await db.commit()
        await _notify_deleted(db, project_id, project_title, current_user)

    return {"message": "Project deleted successfully"}


@router.post("/{project_id}/restore")
async def restore_project(
    project_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Restore a soft-deleted project (superadmin only) — everything comes
    back exactly as it was, since the data never left."""
    if not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Only superadmins can restore projects")
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if await purge_started(db, project_id):
        raise HTTPException(status_code=409, detail=PURGE_STARTED)
    project.deleted_at = None
    project.deleted_by = None
    await db.commit()
    return {"message": "Project restored", "id": project_id}


PURGE_STARTED = {
    "code": "purge_started",
    "message": (
        "The permanent deletion of this project was started and cannot be undone. "
        'Use "Delete permanently" again to finish it.'
    ),
}


async def purge_started(db: AsyncSession, project_id: str) -> bool:
    """Whether a purge was ever requested for the project. The batched purge
    commits batch by batch, so any such job (failed ones included) may have
    removed part of the project already, and a restore would bring back a
    partial project."""
    return (
        await db.execute(
            select(ProjectPurgeJob.id).where(ProjectPurgeJob.project_id == project_id).limit(1)
        )
    ).first() is not None


def serialize_purge_job(job: ProjectPurgeJob) -> dict:
    return {
        "job_id": job.id,
        "project_id": job.project_id,
        "project_title": job.project_title,
        "status": job.status,
        "progress": job.progress,
        "error_message": job.error_message,
        "result": job.result,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def _send_purge(job_id: str):
    """Publish ``tasks.purge_project`` for ``job_id`` (looked up at call time,
    so tests can patch ``send_task_safe`` here)."""
    return send_task_safe("tasks.purge_project", args=[job_id])


async def _supersede_if_stale(db: AsyncSession, job: ProjectPurgeJob) -> bool:
    """See ``project_purge.supersede_if_stale_async``."""
    return await supersede_if_stale_async(db, job)


async def active_purge_job(db: AsyncSession, project_id: str) -> Optional[ProjectPurgeJob]:
    """See ``project_purge.active_purge_job_async``."""
    return await active_purge_job_async(db, project_id)


async def enqueue_purge_job(
    db: AsyncSession, current_user: Optional[AuthUser], project: Project
) -> ProjectPurgeJob:
    """Queue the purge of the soft-deleted ``project`` (or return the live
    one) through ``project_purge.enqueue_purge_job_async``; 503 when the queue
    is unavailable."""
    try:
        return await enqueue_purge_job_async(
            db,
            project,
            str(current_user.id) if current_user is not None else None,
            _send_purge,
        )
    except PurgeQueueUnavailable:
        raise HTTPException(status_code=503, detail=PURGE_QUEUE_UNAVAILABLE)


@router.delete("/{project_id}/purge", status_code=202)
async def purge_project(
    project_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Irreversibly destroy a project and all its data (superadmin only).
    This is the ONLY real delete on the platform; the generic DELETE
    soft-deletes. The destruction runs as a worker job in short batches
    (``project_purge``), because a large project needs minutes: 202 with the
    job, which the client polls at ``GET .../purge-jobs/{job_id}``. A second
    request while the job runs returns the same job; once a purge was requested
    the project can no longer be restored, and a failed purge is finished by
    requesting it again. The project's export and import files expire through
    the MinIO lifecycle rule of their prefix; other stored files of the project
    are not cleaned up by the purge."""
    if not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Only superadmins can purge projects")

    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.deleted_at is None:
        # Destruction is two-step by construction: soft-delete first, purge
        # from the deleted view. Protects against a typo'd id nuking a live
        # project via the API.
        raise HTTPException(
            status_code=409,
            detail={"code": "not_deleted", "message": "Purge requires a soft-deleted project"},
        )

    job = await enqueue_purge_job(db, current_user, project)
    # No second PROJECT_DELETED notification: the soft delete already told
    # the org; the purge is superadmin housekeeping.
    return serialize_purge_job(job)


@router.get("/{project_id}/purge-jobs/{job_id}")
async def get_purge_job(
    project_id: str,
    job_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Status of a purge job (superadmin only; poll target of the client).
    Readable after the project is gone. A stale running job is reported
    failed (its worker is dead), so the poll ends; a pending job stays
    pending while it waits in the queue."""
    if not current_user.is_superadmin:
        raise HTTPException(status_code=403, detail="Only superadmins can purge projects")
    job = (
        await db.execute(select(ProjectPurgeJob).where(ProjectPurgeJob.id == job_id))
    ).scalar_one_or_none()
    if job is None or job.project_id != project_id:
        raise HTTPException(status_code=404, detail="Purge job not found")
    await _supersede_if_stale(db, job)
    return serialize_purge_job(job)


async def _lms_linked_org_groups(db: AsyncSession, project_id: str) -> dict:
    """``{org_id: group_id | None}`` of the orgs with an LMS connection that
    has an activity pointing at the project.

    The group is the one a linking attachment of that org carries
    (``org_groups.collapse_linking_groups``, the same rule
    ``sync_lti_attachments`` applies when a connection moves): None when any
    of the org's linking connections is org-wide, else the first of their
    groups.
    """
    rows = await db.execute(
        select(LtiPlatformRegistration.organization_id, LtiPlatformRegistration.group_id)
        .join(
            LtiResourceLink,
            LtiResourceLink.registration_id == LtiPlatformRegistration.id,
        )
        .where(LtiResourceLink.project_id == project_id)
        .distinct()
    )
    return collapse_linking_groups(rows.all())


async def _release_manual_attachments(
    db: AsyncSession, project_id: str, *, replacing=frozenset()
) -> None:
    """Drop the project's manual org attachments before a visibility change.

    Attachments LMS linking created (``attached_via='lti'``) stay while a
    connection of their org still links the project: they carry the linked
    exam's staff access and billing for the connection's org. A manual row
    of such an org becomes a linking row instead of being dropped (with the
    connection's group scope), unless the request writes that org's manual
    row again (``replacing``). A linking row whose org no longer links the
    project is dropped like a manual one.
    """
    linked = await _lms_linked_org_groups(db, project_id)
    for org_id in sorted(set(linked) - set(replacing)):
        await db.execute(
            ProjectOrganization.__table__.update()
            .where(
                ProjectOrganization.project_id == project_id,
                ProjectOrganization.organization_id == org_id,
                non_lti_attachment(ProjectOrganization),
            )
            .values(attached_via="lti", group_id=linked[org_id])
        )
    doomed = [ProjectOrganization.project_id == project_id]
    if linked:
        doomed.append(
            or_(
                non_lti_attachment(ProjectOrganization),
                ProjectOrganization.organization_id.notin_(sorted(linked)),
            )
        )
    await db.execute(ProjectOrganization.__table__.delete().where(*doomed))


@router.patch("/{project_id}/visibility")
async def update_project_visibility(
    project_id: str,
    visibility: Dict[str, Any],
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Change project visibility (creator, the attached orgs' admins, superadmin).

    Request body shapes:
    - Make private: {"is_private": true, "owner_user_id": "user-uuid"}
    - Make org-assigned: {"is_private": false, "organization_ids": ["org1", "org2"]}
    - Make public: {"is_public": true, "public_role": "ANNOTATOR" | "CONTRIBUTOR"}
    - Flip public_role on already-public project: {"public_role": "CONTRIBUTOR"}

    Org attachments that linking the exam to an LMS activity created
    (``attached_via='lti'``) survive every shape: they are never deleted or
    replaced here, and naming their org again changes nothing. Naming it
    with a different group is refused (409 ``lti_attachment_conflict``),
    because the group follows the LMS connection.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.deleted_at is not None and not current_user.is_superadmin:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.is_wizard_draft:
        # The finish route of the wizard sets a draft's visibility, as its
        # last write; an earlier change would show an unfinished project.
        raise HTTPException(status_code=409, detail=wizard_draft_refusal("visibility"))

    # ORG_ADMIN here means superadmin, creator or an admin of an org the project
    # is attached to (group admin on a grouped attachment), per the access rules.
    if await get_effective_project_role_async(db, current_user, project) != "ORG_ADMIN":
        raise HTTPException(
            status_code=403,
            detail=(
                "Only the project creator, an organization admin or a superadmin "
                "can change project visibility"
            ),
        )
    # Handing the project over stays with its creator and superadmins.
    if (
        visibility.get("owner_user_id")
        and not current_user.is_superadmin
        and str(project.created_by) != str(current_user.id)
    ):
        raise HTTPException(
            status_code=403,
            detail="Only the project creator or a superadmin can change the owner",
        )

    make_private = visibility.get("is_private", False)
    make_public = visibility.get("is_public", False)

    if make_private and make_public:
        raise HTTPException(
            status_code=400, detail="A project cannot be both private and public"
        )

    # Standalone public_role flip on an already-public project
    if (
        not make_private
        and not make_public
        and "public_role" in visibility
        and "is_private" not in visibility
        and "is_public" not in visibility
        and "organization_ids" not in visibility
    ):
        if not project.is_public:
            raise HTTPException(
                status_code=400,
                detail="public_role can only be set on a public project",
            )
        new_role = visibility.get("public_role")
        if new_role not in ("ANNOTATOR", "CONTRIBUTOR"):
            raise HTTPException(
                status_code=400,
                detail="public_role must be 'ANNOTATOR' or 'CONTRIBUTOR'",
            )
        project.public_role = new_role

    elif make_public:
        public_role = visibility.get("public_role", "ANNOTATOR")
        if public_role not in ("ANNOTATOR", "CONTRIBUTOR"):
            raise HTTPException(
                status_code=400,
                detail="public_role must be 'ANNOTATOR' or 'CONTRIBUTOR'",
            )
        # Remove the manual org assignments (LMS-linking ones stay)
        await _release_manual_attachments(db, project_id)
        project.is_private = False
        project.is_public = True
        project.public_role = public_role

    elif make_private:
        # Make project private
        owner_user_id = visibility.get("owner_user_id")
        if owner_user_id:
            # Verify user exists
            owner = (
                await db.execute(select(User).where(User.id == owner_user_id))
            ).scalar_one_or_none()
            if not owner:
                raise HTTPException(status_code=404, detail="Owner user not found")
            project.created_by = owner_user_id

        # Remove the manual org assignments (LMS-linking ones stay and keep
        # the linked orgs' staff on the now private exam)
        await _release_manual_attachments(db, project_id)

        project.is_private = True
        project.is_public = False
        project.public_role = None

    else:
        # Make project org-assigned. Two accepted shapes:
        # - organization_ids: ["org1", ...]            (legacy, all org-wide)
        # - organization_attachments: [{"organization_id": ..., "group_id": ...|null}, ...]
        #   (group-aware; group_id null/absent = org-wide)
        attachments = visibility.get("organization_attachments")
        if attachments is None:
            attachments = [
                {"organization_id": org_id, "group_id": None}
                for org_id in visibility.get("organization_ids", [])
            ]
        if not attachments:
            raise HTTPException(
                status_code=400,
                detail="At least one organization_id is required for non-private projects",
            )

        # Only the group-aware shape states a group; the legacy id list
        # carries none, so it never conflicts with an LMS attachment's group.
        group_aware = "organization_attachments" in visibility
        lti_attachments = await get_lti_attachment_map_async(db, project_id)
        # Attachments the project already has are not re-checked; every
        # newly added (org, group) needs the creator role there.
        existing_attachments = {
            (str(org), str(gid) if gid else None)
            for org, gid in (
                await db.execute(
                    select(
                        ProjectOrganization.organization_id,
                        ProjectOrganization.group_id,
                    ).where(ProjectOrganization.project_id == project_id)
                )
            ).all()
        }
        seen_orgs = set()
        for att in attachments:
            org_id = (att or {}).get("organization_id")
            if not org_id:
                raise HTTPException(
                    status_code=400, detail="organization_id is required per attachment"
                )
            if org_id in seen_orgs:
                raise HTTPException(
                    status_code=400,
                    detail=f"Organization {org_id} listed more than once",
                )
            seen_orgs.add(org_id)
            org = (
                await db.execute(select(Organization).where(Organization.id == org_id))
            ).scalar_one_or_none()
            if not org:
                raise HTTPException(status_code=404, detail=f"Organization {org_id} not found")
            if org_id in lti_attachments:
                # The LMS attachment stands as it is; the group follows the
                # connection, so the request cannot re-scope it.
                if group_aware and (att.get("group_id") or None) != lti_attachments[org_id]:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "lti_attachment_conflict",
                            "message": (
                                f"{org.display_name or org.name} is attached through "
                                "a learning platform connection. Its group follows "
                                "that connection and cannot be changed here."
                            ),
                        },
                    )
                continue
            group_id = att.get("group_id") or None
            if (str(org_id), str(group_id) if group_id else None) in existing_attachments:
                continue
            if group_id:
                await _validate_group_attachment(db, current_user, org_id, group_id)
            else:
                await _require_attachment_creator_role(db, current_user, org_id)

        new_attachments = [
            att for att in attachments if att["organization_id"] not in lti_attachments
        ]

        # Remove the manual org assignments (LMS-linking ones stay)
        await _release_manual_attachments(
            db,
            project_id,
            replacing={att["organization_id"] for att in new_attachments},
        )

        # Create new org assignments
        for att in new_attachments:
            project_org = ProjectOrganization(
                id=str(uuid.uuid4()),
                project_id=project_id,
                organization_id=att["organization_id"],
                group_id=att.get("group_id") or None,
                assigned_by=current_user.id,
            )
            db.add(project_org)

        project.is_private = False
        project.is_public = False
        project.public_role = None

    await db.commit()
    await db.refresh(project)

    # Load relationships for response. from_orm reads project.creator and
    # project.organizations, so eager-load both (plus project_organizations →
    # organization from the original options).
    result = await db.execute(
        select(Project)
        .options(
            joinedload(Project.creator),
            selectinload(Project.organizations),
            selectinload(Project.project_organizations).joinedload(
                ProjectOrganization.organization
            ),
        )
        .where(Project.id == project_id)
    )
    project = result.scalars().unique().one_or_none()

    response = ProjectResponse.from_orm(project)
    response.created_by_name = await _creator_label(db, project, current_user)
    await calculate_project_stats_async(db, project.id, response, project=project)
    await calculate_generation_stats_async(db, project, response)

    return response


@router.post("/{project_id}/recalculate-stats")
async def recalculate_project_statistics(
    project_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: Optional[User] = Depends(get_current_user),
):
    """
    Recalculate project statistics to fix annotation counts.
    This excludes cancelled/skipped annotations from the total count.

    Admin only endpoint.
    """
    # get_current_user is optional auth: an anonymous caller must get a clean
    # 401 rather than an AttributeError on ``None.is_superadmin``.
    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    # Check if user is admin
    if not current_user.is_superadmin:
        raise HTTPException(
            status_code=403,
            detail="Only administrators can recalculate project statistics",
        )

    # Check if project exists. from_orm reads project.organizations, so
    # eager-load it to avoid a lazy load under the async engine.
    result = await db.execute(
        select(Project)
        .options(selectinload(Project.organizations))
        .where(Project.id == project_id)
    )
    project = result.scalars().unique().one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Create a temporary response object to hold the stats
    from project_schemas import ProjectResponse

    temp_response = ProjectResponse.from_orm(project)

    # Calculate statistics using our helper function
    await calculate_project_stats_async(db, project_id, temp_response, project=project)

    return {
        "message": "Project statistics recalculated successfully",
        "project_id": project_id,
        "task_count": temp_response.task_count,
        "annotation_count": temp_response.annotation_count,
        "completed_tasks_count": temp_response.completed_tasks_count,
        "progress_percentage": temp_response.progress_percentage,
    }


@router.get("/{project_id}/completion-stats")
async def get_project_completion_stats(
    project_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    _access: ProjectAccess = Depends(require_project_access()),
):
    """
    Get task completion statistics for a project.

    Returns:
        - completed: Number of labeled/completed tasks
        - total: Total number of tasks
        - completion_rate: Percentage of tasks completed (0-100)
    """
    # Project existence + read access are enforced by require_project_access
    # (404 "Project not found" / 403 "Access denied"), identical to the inline
    # preamble this replaced. The loaded project is unused below.

    # Get task counts
    total_tasks = (
        await db.execute(
            select(func.count()).select_from(Task).where(Task.project_id == project_id)
        )
    ).scalar() or 0
    completed_tasks = (
        await db.execute(
            select(func.count())
            .select_from(Task)
            .where(Task.project_id == project_id, Task.is_labeled == True)  # noqa: E712
        )
    ).scalar() or 0

    # Calculate completion rate
    completion_rate = 0.0
    if total_tasks > 0:
        completion_rate = min(100.0, (completed_tasks / total_tasks) * 100)

    return {
        "completed": completed_tasks,
        "total": total_tasks,
        "completion_rate": completion_rate,
    }
