"""Who may see, edit and take part in a project.

The public home of the project access rules: membership loading, the
accessible-project lists, the per-project access checks and effective
roles, the access tiers, share management, the read and write windows,
the exam-open block and the Safe Exam Browser gate. Routers and overlays
import them from here. The FastAPI dependency that wraps them for a
single project is ``require_project_access`` in
``routers/projects/deps.py``.
"""

import logging
from typing import Dict, List, NamedTuple, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, joinedload

from models import (
    LtiPlatformRegistration,
    LtiResourceLink,
    OrganizationMembership,
    OrganizationRole,
    User,
)
from org_groups import (
    attachment_group_clause,
    attachment_role,
    best_role,
    build_select_admin_group_ids,
    build_select_group_admin_on_attachments,
    drop_protected_lti_attachments,
    get_attachment_group_map,
    get_attachment_group_map_async,
    get_lti_attachment_map,
    get_lti_attachment_map_async,
    get_lti_row_org_ids,
    get_lti_row_org_ids_async,
    get_user_group_context,
    get_user_group_context_async,
    grants_full_tier,
    lti_staff_role,
    non_lti_attachment,
    role_at_least,
)
from project_models import (
    Annotation,
    MarketplaceEntitlement,
    Project,
    ProjectOrganization,
    ProjectShareMember,
    Task,
    TaskAssignment,
)
from project_models import project_is_deleted as _is_deleted
from project_models import project_listable as listable
from project_models import project_not_deleted as not_deleted
from project_window import (
    effective_window,
    project_reads_allowed,
    project_task_started_sql,
    project_window_state,
    project_writes_allowed,
    task_effective_start_sql,
    task_readable_sql,
    task_reads_allowed,
    task_window_state,
    task_writable_sql,
    task_writes_allowed,
)
import seb

logger = logging.getLogger(__name__)


def get_user_with_memberships(db: Session, user_id: str) -> User:
    """Get user with organization memberships loaded (sync).

    Sync body intentionally kept on the legacy ``db.query`` API so the
    extensive ``db.query``-mocking unit tests keep passing; the async lane
    has its own ``select``-based twin below.
    """
    return (
        db.query(User)
        .options(joinedload(User.organization_memberships))
        .filter(User.id == user_id)
        .first()
    )


def _build_select_user_with_memberships(user_id: str):
    """Shared SQL builder for the async user + memberships eager load.

    joinedload keeps the memberships eagerly populated so callers can read
    ``user.organization_memberships`` in the async lane without a lazy load
    (which would raise MissingGreenlet under the async engine).
    """
    return (
        select(User)
        .options(joinedload(User.organization_memberships))
        .where(User.id == user_id)
    )


async def get_user_with_memberships_async(db: AsyncSession, user_id: str) -> User:
    """Async equivalent of :func:`get_user_with_memberships`."""
    result = await db.execute(_build_select_user_with_memberships(user_id))
    return result.unique().scalar_one_or_none()


def get_accessible_project_ids(
    db: Session,
    user,
    include_all_private: bool = False,
) -> Optional[List[str]]:
    """Get the project IDs a user may open with the full tier.

    The union over every active org membership (the per-org rules of
    :func:`_pick_member_org_projects`), the user's own private projects, the
    LMS-linked private exams they open as staff
    (:func:`get_lti_staff_project_ids`) and the public projects. The list is
    the same whichever organization the client has selected.

    Args:
        db: Database session
        user: Current authenticated user (auth_module User or DB User)
        include_all_private: Superadmin-only opt-in. When True, the helper
                     returns None (no filter) so the caller sees every project
                     in the system, including other users' private projects.
                     When False (default) a superadmin sees every org's projects
                     + public projects + their own private, but other users'
                     private projects stay hidden.

    Returns:
        List of accessible project IDs, or None for superadmins with
        include_all_private=True (no filter needed).
    """
    if user.is_superadmin:
        if include_all_private:
            return None
        # Default superadmin view: every project across every org, plus public
        # and own private. Other users' private projects stay hidden until the
        # toggle is flipped. Org context is intentionally ignored — a
        # superadmin's projects browser is org-agnostic.
        rows = (
            db.query(Project.id)
            .filter(
                or_(
                    Project.is_private == False,  # noqa: E712
                    Project.created_by == str(user.id),
                ),
                listable(),
            )
            .all()
        )
        seen = set()
        result = []
        for r in rows:
            if r.id not in seen:
                seen.add(r.id)
                result.append(r.id)
        return result

    public_ids = [
        r.id
        for r in db.query(Project.id)
        .filter(Project.is_public == True, listable())  # noqa: E712
        .all()
    ]

    # Every membership counts (the org context is not a read boundary):
    # own private projects and the LMS-linked exams the caller opens as
    # staff, plus the projects each active membership lists.
    own_private = [
        r.id
        for r in db.query(Project.id)
        .filter(
            Project.is_private == True,  # noqa: E712
            Project.created_by == str(user.id),
            listable(),
        )
        .all()
    ]
    user_with_memberships = get_user_with_memberships(db, str(user.id))
    memberships = [m for m in _memberships_of(user_with_memberships) if m.is_active]
    lti_staff_ids = get_lti_staff_project_ids(db, user, memberships=memberships)
    org_arm: List[str] = []
    if memberships:
        active = {str(m.organization_id): m for m in memberships}
        rows = db.execute(_build_select_member_org_list_rows(active)).all()
        if rows:
            user_groups = get_user_group_context(db, str(user.id))
            protected = protected_lti_org_ids(
                db, _protected_candidate_orgs(rows, user.id)
            )
            org_arm = _pick_member_org_projects(
                rows, active, user.id, user_groups, lti_staff_ids, protected
            )
    return _dedup_preserve_order(
        own_private + sorted(lti_staff_ids) + org_arm, public_ids
    )


def _build_select_member_org_list_rows(org_ids):
    """Shared SQL builder: every attachment row of the caller's orgs with the
    project columns :func:`_pick_member_org_projects` needs (alive projects
    only). One query for all memberships; the per-row rules are pure."""
    return (
        select(
            ProjectOrganization.project_id,
            ProjectOrganization.organization_id,
            ProjectOrganization.group_id,
            ProjectOrganization.attached_via,
            Project.is_private,
            Project.created_by,
            Project.kind,
            Project.is_archived,
        )
        .join(Project, Project.id == ProjectOrganization.project_id)
        .where(
            ProjectOrganization.organization_id.in_(sorted(str(o) for o in org_ids)),
            not_deleted(),
        )
    )


def _protected_candidate_orgs(rows, user_id) -> set:
    """Pure: the orgs whose LMS-linking rows on other users' non-private
    exams may be protected (the input of the fail-closed hook)."""
    uid = str(user_id)
    return {
        str(r.organization_id)
        for r in rows
        if r.attached_via == "lti"
        and r.kind == "exam"
        and not r.is_private
        and str(r.created_by) != uid
    }


def _pick_member_org_projects(
    rows, active_memberships, user_id, user_groups, lti_staff_ids, protected_org_ids
) -> List[str]:
    """Pure: the project ids the caller's org memberships list.

    ``rows`` are the rows of :func:`_build_select_member_org_list_rows`,
    ``active_memberships`` maps org id to the caller's active membership.
    Each rule mirrors a per-project decider:

    - the attachment must give a role (:func:`org_groups.attachment_role`:
      the org role on an org-wide attachment, the group role on a grouped
      one, ORG_ADMIN for org admins) unless the caller is the creator;
    - a private project in an org (only LMS linking attaches one) is listed
      for its creator and for the staff the LMS grant opens it to;
    - an ANNOTATOR attachment role does not list exams (students reach org
      exams through the participant tier) nor archived projects (the archive
      carve-out of ``check_project_accessible``), unless the caller created
      the project; a staff role through another attachment may still list
      the same project;
    - on an org whose connections stay superadmin-run, other authors' exams
      attached only by an LMS link are for attachment roles ORG_ADMIN (its
      admins and the attachment group's admins).
    """
    uid = str(user_id)
    protected = {str(o) for o in (protected_org_ids or ()) if o}
    staff_ids = {str(i) for i in (lti_staff_ids or ())}
    picked: List[str] = []
    for r in rows:
        membership = active_memberships.get(str(r.organization_id))
        if membership is None:
            continue
        group_id = str(r.group_id) if r.group_id else None
        is_creator = str(r.created_by) == uid
        role = attachment_role(group_id, membership.role, user_groups)
        if role is None and not is_creator:
            continue
        if r.is_private and not is_creator and str(r.project_id) not in staff_ids:
            continue
        if role == "ANNOTATOR" and not is_creator:
            if r.kind == "exam" or bool(r.is_archived):
                continue
        if (
            r.attached_via == "lti"
            and r.kind == "exam"
            and not r.is_private
            and not is_creator
            and str(r.organization_id) in protected
            and role != "ORG_ADMIN"
        ):
            continue
        picked.append(str(r.project_id))
    return picked


def _dedup_preserve_order(ids, extra=()):
    """Dedup an id list preserving first-seen order, then append `extra` ids
    that weren't already present (also order-preserving). Shared by the
    sync/async accessible-project-id helpers."""
    seen = set()
    result = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            result.append(i)
    for i in extra:
        if i not in seen:
            seen.add(i)
            result.append(i)
    return result


# ── LMS-linked private exams in the project lists (D13) ─────────────────────
# The per-project deciders open another user's private exam to the staff of
# an org it is LMS-linked to (``org_groups.lti_staff_role``). The helpers
# below find those exams in bulk and hand every candidate to that same pure
# predicate, so the lists and the deciders cannot disagree.


def _lti_staff_reach(memberships, user_groups):
    """Where the LMS staff grant can come from (pure; a pre-filter only).

    Returns ``(staff_org_ids, staff_group_ids)``: the orgs with an active
    CONTRIBUTOR or ORG_ADMIN membership, and the groups where the user's
    group role is CONTRIBUTOR or ORG_ADMIN. An attachment outside both never
    passes :func:`org_groups.lti_staff_role`, so skipping it changes nothing.
    """
    staff_org_ids = {
        str(m.organization_id)
        for m in memberships or ()
        if m.is_active and _role_rank(m.role) >= _role_rank("CONTRIBUTOR")
    }
    staff_group_ids = {
        str(gid)
        for gid, role in (user_groups or {}).items()
        if _role_rank(role) >= _role_rank("CONTRIBUTOR")
    }
    return staff_org_ids, staff_group_ids


def _build_select_lti_staff_candidates(user_id: str, staff_org_ids, staff_group_ids):
    """Shared SQL builder: LMS-linking attachments that may open another
    user's private exam to ``user_id``, as (project, org, group) rows.

    Same rows as ``org_groups._lti_attachment_filters`` (``attached_via='lti'``
    and an activity of a connection of that org still points at the exam),
    for many projects at once; change both together. Only rows in the
    ``_lti_staff_reach`` orgs and groups are read.
    """
    still_linked = exists().where(
        LtiResourceLink.project_id == ProjectOrganization.project_id,
        LtiResourceLink.registration_id == LtiPlatformRegistration.id,
        LtiPlatformRegistration.organization_id == ProjectOrganization.organization_id,
    )
    reach = []
    if staff_org_ids:
        reach.append(ProjectOrganization.organization_id.in_(sorted(staff_org_ids)))
    if staff_group_ids:
        reach.append(ProjectOrganization.group_id.in_(sorted(staff_group_ids)))
    return (
        select(
            ProjectOrganization.project_id,
            ProjectOrganization.organization_id,
            ProjectOrganization.group_id,
        )
        .join(Project, Project.id == ProjectOrganization.project_id)
        .where(
            Project.is_private == True,  # noqa: E712
            Project.kind == "exam",
            Project.created_by != str(user_id),
            not_deleted(),
            ProjectOrganization.attached_via == "lti",
            still_linked,
            or_(*reach),
        )
    )


def _pick_lti_staff_projects(rows, memberships, user_groups, protected_org_ids) -> set:
    """Pure: the candidate projects :func:`org_groups.lti_staff_role` grants.

    ``rows`` are the (project, org, group) rows of the builder above. The
    per-project map holds only the caller's reachable orgs; the orgs it
    leaves out never grant anything, so the answer equals the decider's.
    """
    by_project: Dict[str, Dict[str, Optional[str]]] = {}
    for project_id, org_id, group_id in rows:
        by_project.setdefault(str(project_id), {})[str(org_id)] = (
            str(group_id) if group_id else None
        )
    return {
        project_id
        for project_id, lti_attachments in by_project.items()
        if lti_staff_role(
            "exam",
            memberships,
            lti_attachments,
            user_groups,
            protected_org_ids=protected_org_ids,
        )
        is not None
    }


def get_lti_staff_project_ids(db: Session, user, memberships=None) -> set:
    """Other users' private exams the caller opens as LMS-linked org staff.

    The bulk form of the private-exam rule in the per-project deciders
    (creator excluded, soft-deleted excluded, archived included). Empty for
    users without an active staff membership or group-admin role, which
    costs at most two reads. ``memberships`` may pass the already loaded
    ``organization_memberships``.
    """
    if memberships is None:
        loaded = get_user_with_memberships(db, str(user.id))
        memberships = loaded.organization_memberships if loaded is not None else ()
    memberships = [m for m in memberships or () if m.is_active]
    if not memberships:
        return set()
    user_groups = get_user_group_context(db, str(user.id))
    staff_org_ids, staff_group_ids = _lti_staff_reach(memberships, user_groups)
    if not staff_org_ids and not staff_group_ids:
        return set()
    rows = db.execute(
        _build_select_lti_staff_candidates(user.id, staff_org_ids, staff_group_ids)
    ).all()
    if not rows:
        return set()
    protected_org_ids = protected_lti_org_ids(db, {str(r[1]) for r in rows})
    return _pick_lti_staff_projects(rows, memberships, user_groups, protected_org_ids)


async def get_lti_staff_project_ids_async(
    db: AsyncSession, user, memberships=None
) -> set:
    """Async twin of :func:`get_lti_staff_project_ids`."""
    if memberships is None:
        loaded = await get_user_with_memberships_async(db, str(user.id))
        memberships = loaded.organization_memberships if loaded is not None else ()
    memberships = [m for m in memberships or () if m.is_active]
    if not memberships:
        return set()
    user_groups = await get_user_group_context_async(db, str(user.id))
    staff_org_ids, staff_group_ids = _lti_staff_reach(memberships, user_groups)
    if not staff_org_ids and not staff_group_ids:
        return set()
    rows = (
        await db.execute(
            _build_select_lti_staff_candidates(user.id, staff_org_ids, staff_group_ids)
        )
    ).all()
    if not rows:
        return set()
    protected_org_ids = await protected_lti_org_ids_async(
        db, {str(r[1]) for r in rows}
    )
    return _pick_lti_staff_projects(rows, memberships, user_groups, protected_org_ids)


async def get_accessible_project_ids_async(
    db: AsyncSession,
    user,
    include_all_private: bool = False,
) -> Optional[List[str]]:
    """Async equivalent of :func:`get_accessible_project_ids`."""
    if user.is_superadmin:
        if include_all_private:
            return None
        rows = (
            await db.execute(
                select(Project.id).where(
                    or_(
                        Project.is_private == False,  # noqa: E712
                        Project.created_by == str(user.id),
                    ),
                    listable(),
                )
            )
        ).all()
        return _dedup_preserve_order([r.id for r in rows])

    public_rows = (
        await db.execute(
            select(Project.id).where(Project.is_public == True, listable())  # noqa: E712
        )
    ).all()
    public_ids = [r.id for r in public_rows]

    # Lockstep with the sync helper: every membership counts.
    own_rows = (
        await db.execute(
            select(Project.id).where(
                Project.is_private == True,  # noqa: E712
                Project.created_by == str(user.id),
                listable(),
            )
        )
    ).all()
    own_private = [r.id for r in own_rows]
    user_with_memberships = await get_user_with_memberships_async(db, str(user.id))
    memberships = [m for m in _memberships_of(user_with_memberships) if m.is_active]
    lti_staff_ids = await get_lti_staff_project_ids_async(
        db, user, memberships=memberships
    )
    org_arm: List[str] = []
    if memberships:
        active = {str(m.organization_id): m for m in memberships}
        rows = (await db.execute(_build_select_member_org_list_rows(active))).all()
        if rows:
            user_groups = await get_user_group_context_async(db, str(user.id))
            protected = await protected_lti_org_ids_async(
                db, _protected_candidate_orgs(rows, user.id)
            )
            org_arm = _pick_member_org_projects(
                rows, active, user.id, user_groups, lti_staff_ids, protected
            )
    return _dedup_preserve_order(
        own_private + sorted(lti_staff_ids) + org_arm, public_ids
    )


def _org_grants_full_tier(
    project, membership, attachment_group_id=None, user_groups=None
) -> bool:
    """Whether an org membership confers the FULL project tier on ``project``
    through the attachment ``attachment_group_id``.

    An ANNOTATOR attachment role never gets the full tier on exam-kind
    projects - for an exam, full tier means raw ``task.data`` (the
    Musterloesung), exports, settings, and other students' attempts.
    Student-members reach org-shared exams through the narrow participant
    tier instead (``get_student_read_access``). Non-exam projects and staff
    roles are unaffected. On a grouped attachment the group role decides
    (``org_groups.attachment_role``): a group Admin is staff there whatever
    their org role, a group ANNOTATOR is not whatever their org role.
    """
    role = attachment_role(attachment_group_id, membership.role, user_groups)
    return role is not None and grants_full_tier(getattr(project, "kind", None), role)


def _decide_private_project(
    user,
    project,
    user_with_memberships,
    lti_attachments,
    user_groups,
    protected_org_ids=None,
) -> bool:
    """Shared private-project rule of both pure deciders (no DB).

    The creator, plus eligible staff of an org the exam is LMS-linked to
    (``org_groups.lti_staff_role``), whatever org context the client sent.
    ``lti_attachments`` omitted (None) keeps the creator-only rule;
    ``protected_org_ids`` are the linked orgs whose connections stay
    superadmin-run (only their admins count).
    """
    if str(user.id) == str(project.created_by):
        return True
    memberships = (
        user_with_memberships.organization_memberships
        if user_with_memberships is not None
        else None
    )
    return (
        lti_staff_role(
            getattr(project, "kind", None),
            memberships,
            lti_attachments,
            user_groups,
            protected_org_ids=protected_org_ids,
        )
        is not None
    )


def protected_lti_org_ids(db: Session, lti_attachments) -> set:
    """Sync: the linked orgs whose connections stay superadmin-run.

    Fails closed (``extensions.lti_protected_org_subset``): a broken hook
    counts every linked org as protected.
    """
    if not lti_attachments:
        return set()
    import extensions

    return extensions.lti_protected_org_subset(db, list(lti_attachments))


async def protected_lti_org_ids_async(db: AsyncSession, lti_attachments) -> set:
    """Async twin of :func:`protected_lti_org_ids` (the hooks are sync)."""
    if not lti_attachments:
        return set()
    import extensions

    org_ids = list(lti_attachments)
    return await db.run_sync(
        lambda sync_db: extensions.lti_protected_org_subset(sync_db, org_ids)
    )


def _memberships_of(user_with_memberships):
    """The loaded memberships (only iterated when a rule needs them)."""
    if user_with_memberships is None:
        return ()
    return getattr(user_with_memberships, "organization_memberships", None) or ()


def _needs_protected_lti_filter(user, project) -> bool:
    """Whether ``project`` is someone else's non-private exam, where the LMS
    attachments of protected orgs count only for their admins
    (``org_groups.drop_protected_lti_attachments``). Strict string and bool
    checks keep the mock-based unit tests on the generic path."""
    return (
        project is not None
        and getattr(project, "kind", None) == "exam"
        and getattr(project, "is_private", False) is not True
        and not getattr(user, "is_superadmin", False)
        and str(getattr(project, "created_by", "")) != str(getattr(user, "id", user))
    )


def _drop_protected_lti_rows(
    db: Session, user, project, attachment_groups, memberships, user_groups
):
    """Sync: ``attachment_groups`` as they count for ``user`` on ``project``
    (the protected-org rule on non-private exams; fails closed)."""
    if not attachment_groups or not _needs_protected_lti_filter(user, project):
        return attachment_groups
    lti_orgs = get_lti_row_org_ids(db, str(project.id)) & set(attachment_groups)
    protected = protected_lti_org_ids(db, lti_orgs)
    if not protected:
        return attachment_groups
    return drop_protected_lti_attachments(
        attachment_groups, protected, memberships, user_groups
    )


async def _drop_protected_lti_rows_async(
    db: AsyncSession, user, project, attachment_groups, memberships, user_groups
):
    """Async twin of :func:`_drop_protected_lti_rows`."""
    if not attachment_groups or not _needs_protected_lti_filter(user, project):
        return attachment_groups
    lti_orgs = await get_lti_row_org_ids_async(db, str(project.id))
    lti_orgs &= set(attachment_groups)
    protected = await protected_lti_org_ids_async(db, lti_orgs)
    if not protected:
        return attachment_groups
    return drop_protected_lti_attachments(
        attachment_groups, protected, memberships, user_groups
    )


def _decide_project_accessible(
    user,
    project,
    project_org_ids,
    user_with_memberships,
    *,
    attachment_groups=None,
    user_groups=None,
    lti_attachments=None,
    protected_org_ids=None,
) -> bool:
    """The full-tier decision (pure; no DB), whatever the client's context.

    The creator always passes. Otherwise evaluated per attachment (not
    org-set intersection) so a group-scoped attachment only counts through
    an eligible membership; any eligible attachment role that grants the
    full tier wins. ``attachment_groups``
    ({org_id: group_id|None}) and ``user_groups`` ({group_id: group role})
    carry the group axis; omitted (None) they fall back to "every attachment
    is org-wide". Private projects: the creator, plus LMS-linked staff when
    ``lti_attachments`` is given (``protected_org_ids``: linked orgs where
    only admins count).
    """
    if getattr(project, "is_private", False):
        return _decide_private_project(
            user,
            project,
            user_with_memberships,
            lti_attachments,
            user_groups,
            protected_org_ids,
        )

    # The creator keeps their project whatever context the client sends and
    # whether or not they still hold a membership in an attached org (the
    # role model resolves them to ORG_ADMIN and the edit check lets them
    # through; the old private-context branch granted the same).
    if str(user.id) == str(project.created_by):
        return True

    if not project_org_ids:
        return False

    if not user_with_memberships or not user_with_memberships.organization_memberships:
        return False

    project_org_id_set = set(project_org_ids)
    for m in user_with_memberships.organization_memberships:
        if m.organization_id not in project_org_id_set or not m.is_active:
            continue
        group_id = (attachment_groups or {}).get(m.organization_id)
        if _org_grants_full_tier(project, m, group_id, user_groups):
            return True
    return False


def _private_exam_needs_lti_map(project, is_creator: bool) -> bool:
    """Whether the private-project decision needs the LMS attachment map:
    only someone else's private exam can be opened through one."""
    return (
        bool(getattr(project, "is_private", False))
        and not is_creator
        and getattr(project, "kind", None) == "exam"
    )


def check_project_accessible(
    db: Session,
    user,
    project_id: str,
    project: Optional[Project] = None,
) -> bool:
    """Check if a user can access a specific project (sync).

    Args:
        db: Database session
        user: Current authenticated user
        project_id: Project to check access for. Access is decided from
            every active membership (the selected organization used to be a
            read boundary and demoted staff of a started exam to the
            participant tier).
        project: Optional pre-loaded Project object to avoid redundant DB query.
    """
    if user.is_superadmin:
        return True

    if project is None:
        project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return False

    if _is_deleted(project):
        # Soft-deleted: invisible to every non-superadmin (owner included).
        return False

    # Archived projects are read-only to annotators: an annotator who is
    # otherwise a member loses access once a project is archived. Higher roles
    # (and the creator/superadmin, who already short-circuit above / resolve to
    # ORG_ADMIN) keep access so they can view and unarchive.
    if getattr(project, "is_archived", False):
        if get_effective_project_role(db, user, project) == "ANNOTATOR":
            return False

    # Public projects are readable by every authenticated user regardless of context.
    if getattr(project, "is_public", False) is True:
        return True

    # Fast-path that needs no org/group reads: a private project resolves
    # on creatorship alone (the decider applies the same rule). A private
    # exam of someone else falls through: its LMS attachments may grant
    # staff.
    is_creator = str(user.id) == str(project.created_by)
    needs_lti = _private_exam_needs_lti_map(project, is_creator)
    if getattr(project, "is_private", False) and not needs_lti:
        return is_creator

    # Load, then delegate to the pure decider (same as the async lane) so the
    # sync/async semantics, including the group-eligibility axis, cannot
    # drift. The reads stay on the legacy ``db.query`` API for the
    # mock-based unit tests.
    lti_attachments = get_lti_attachment_map(db, project_id) if needs_lti else None
    if needs_lti and not lti_attachments:
        return False
    protected_org_ids = protected_lti_org_ids(db, lti_attachments)
    attachment_groups = get_attachment_group_map(db, project_id)
    user_with_memberships = get_user_with_memberships(db, str(user.id))
    user_groups = get_user_group_context(db, str(user.id))
    attachment_groups = _drop_protected_lti_rows(
        db,
        user,
        project,
        attachment_groups,
        _memberships_of(user_with_memberships),
        user_groups,
    )
    return _decide_project_accessible(
        user,
        project,
        list(attachment_groups.keys()),
        user_with_memberships,
        attachment_groups=attachment_groups,
        user_groups=user_groups,
        lti_attachments=lti_attachments,
        protected_org_ids=protected_org_ids,
    )


def websocket_may_watch_project(db: Session, user_id: Optional[str], project_id: str) -> bool:
    """Whether the user behind a websocket's access token may watch the
    progress of ``project_id``: an existing, active account with access to
    the project. A deactivated (e.g. anonymized) account keeps no live
    channel, even while its access token has not expired yet.

    Sync, for a worker thread (``run_in_threadpool``): the websocket handlers
    must not run psycopg2 queries on the event loop. Closes ``db`` before
    returning, so the session does not linger for the socket's lifetime.
    """
    from auth_module.user_service import get_user_by_id

    try:
        user = get_user_by_id(db, user_id) if user_id else None
        return bool(
            user
            and getattr(user, "is_active", True) is not False
            and check_project_accessible(db, user, project_id)
        )
    finally:
        db.close()


async def check_project_accessible_async(
    db: AsyncSession,
    user,
    project_id: str,
    project: Optional[Project] = None,
) -> bool:
    """Async equivalent of :func:`check_project_accessible`."""
    if user.is_superadmin:
        return True

    if project is None:
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
    if not project:
        return False

    if _is_deleted(project):
        # Soft-deleted: invisible to every non-superadmin (owner included).
        return False

    if getattr(project, "is_archived", False):
        if await get_effective_project_role_async(db, user, project) == "ANNOTATOR":
            return False

    if getattr(project, "is_public", False) is True:
        return True

    # The LMS attachment map is only an input for someone else's private
    # exam (lockstep with the sync lane, which skips every read otherwise).
    is_creator = str(user.id) == str(project.created_by)
    lti_attachments = None
    if _private_exam_needs_lti_map(project, is_creator):
        lti_attachments = await get_lti_attachment_map_async(db, project_id)
        if not lti_attachments:
            return False
    protected_org_ids = await protected_lti_org_ids_async(db, lti_attachments)
    attachment_groups = await get_attachment_group_map_async(db, project_id)
    user_with_memberships = await get_user_with_memberships_async(db, str(user.id))
    user_groups = await get_user_group_context_async(db, str(user.id))
    attachment_groups = await _drop_protected_lti_rows_async(
        db,
        user,
        project,
        attachment_groups,
        _memberships_of(user_with_memberships),
        user_groups,
    )
    return _decide_project_accessible(
        user,
        project,
        list(attachment_groups.keys()),
        user_with_memberships,
        attachment_groups=attachment_groups,
        user_groups=user_groups,
        lti_attachments=lti_attachments,
        protected_org_ids=protected_org_ids,
    )


async def get_share_access_async(
    db: AsyncSession, user, project_id: str
) -> Optional[ProjectShareMember]:
    """Return the user's consented share membership for a project, or None.

    This is the NARROW participant-access primitive for the student exam
    sharing feature (issue #35). It is deliberately NOT folded into
    ``check_project_accessible`` — that helper gates project exports, settings,
    and whole-``task.data`` reads, so granting a share invitee full project
    access there would let them export the Musterlösung and every other
    student's attempt. Instead, the extended attempt / own-review endpoints
    call this to grant ONLY participant-level access (attempt the task, read
    their own annotation + grade, see the cohort leaderboard).

    A pure platform-table read: a membership confers ongoing access while the
    row exists (owner eviction = deleting the row) and consent has been
    captured. Link ``expires_at`` / ``max_uses`` / ``revoked_at`` gate the JOIN
    action only — they do not retroactively evict an existing member — so they
    are intentionally not re-checked here.
    """
    result = await db.execute(
        select(ProjectShareMember).where(
            ProjectShareMember.project_id == project_id,
            ProjectShareMember.user_id == str(user.id),
            ProjectShareMember.gdpr_consent_at.isnot(None),
        )
    )
    # .first(), not scalar_one_or_none: one user can hold memberships via
    # SEVERAL links of the same project (rotated/re-minted links), and a
    # MultipleResultsFound here would 500 every participant surface.
    return result.scalars().first()


async def get_entitlement_access_async(
    db: AsyncSession, user, project_id: str
) -> Optional[MarketplaceEntitlement]:
    """Return the user's active marketplace entitlement for a project, or None.

    The vendor-marketplace twin of ``get_share_access_async``: a student who
    bought (``source='purchase'``) or was unlocked (``source='vendor_grant'``)
    a vendor exam/deck holds an entitlement row that confers the SAME narrow
    participant-level access a consented share member gets — never the full
    ``check_project_accessible`` tier (so the Musterlösung and other students'
    attempts stay gated identically). ``revoked_at`` (manual revocation /
    future refund handling) excludes the row. A pure platform-table read.
    """
    result = await db.execute(
        select(MarketplaceEntitlement).where(
            MarketplaceEntitlement.project_id == project_id,
            MarketplaceEntitlement.user_id == str(user.id),
            MarketplaceEntitlement.revoked_at.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def get_student_read_access_async(
    db: AsyncSession, user, project_id: str
) -> bool:
    """Whether a student has participant access (share, purchase, or org exam).

    The single gate the student exam/deck/SRS read endpoints should use: True
    if the user is a consented share member, holds an active marketplace
    entitlement, OR is an active member of an org that shares this exam
    org-wide (non-private, non-archived, windowless ``kind='exam'`` — the
    LTI/university ongoing-training catalog; a windowed exam counts once its
    window has started — never before). Short-circuits on the share check (the common
    #35 path). All three grant the identical narrow tier; callers that only
    need a yes/no should prefer this over calling the primitives.
    """
    if await get_share_access_async(db, user, project_id):
        return True
    if await get_entitlement_access_async(db, user, project_id) is not None:
        return True
    result = await db.execute(build_select_org_exam_participant(user, project_id))
    return result.first() is not None


def build_select_org_exam_participant(user, project_id: str):
    """Shared SQL builder: participant grant via org membership on an
    org-shared exam or flashcard collection.

    An ACTIVE membership (any role — CONTRIBUTOR+ callers pass
    ``check_project_accessible`` first and never reach this fallback) in an
    org attached to the project grants the narrow tier iff the project is a
    NON-private, non-archived exam or deck whose access window (if any) has
    STARTED. ``is_private=True`` projects
    deliberately stay entitlement/share/creator-only: blanket org membership
    is not per-project consent by anyone, and widening it would expose every
    student-created exam (all private) to the whole university org. Exams
    whose window has NOT YET OPENED are likewise excluded — pre-window entry
    stays explicit-channel-only (LTI launch, share, entitlement) so students
    cannot pre-read the Sachverhalt by browsing the org catalog. Once the
    window has started the grant holds (post-window too, so students keep
    their own review; the read-window enforcement governs the timeline).
    With per-task windows (migration 193) "started" means some task's
    effective window has started (``project_task_started_sql``); the task
    guards keep every task that has not opened yet hidden.
    Decks (``flashcard_collection``, included 2026-08-26) have no windows —
    the clause passes on NULL. Without this arm, an org member studying an
    org deck under a mismatched org context (the vertretbar apex host used
    to select the private context) had no fallback and got 403.
    """
    return (
        select(OrganizationMembership.id)
        .join(
            ProjectOrganization,
            ProjectOrganization.organization_id
            == OrganizationMembership.organization_id,
        )
        .join(Project, Project.id == ProjectOrganization.project_id)
        .where(
            ProjectOrganization.project_id == project_id,
            OrganizationMembership.user_id == str(user.id),
            OrganizationMembership.is_active == True,  # noqa: E712
            Project.kind.in_(("exam", "flashcard_collection")),
            Project.is_private == False,  # noqa: E712
            not_deleted(),
            or_(Project.is_archived.is_(None), Project.is_archived == False),  # noqa: E712
            # Once one of its exams has opened: a task's own window (migration
            # 193) can open before the project's.
            project_task_started_sql(Project),
            # Group axis: a group-scoped attachment grants the participant
            # tier only to that group's members (org admins and the creator
            # keep it — the same eligibility rule as everywhere else).
            attachment_group_clause(
                ProjectOrganization,
                str(user.id),
                membership=OrganizationMembership,
                project=Project,
            ),
        )
    )


def get_student_read_access(db: Session, user, project_id: str) -> bool:
    """Sync twin of :func:`get_student_read_access_async`.

    Participant access via a consented ``ProjectShareMember``, an active
    ``MarketplaceEntitlement`` (vendor purchase / vendor grant / discovery
    enrollment), OR active org membership on an org-shared exam (non-private,
    non-archived, windowless — the university ongoing-training catalog). Used by the sync
    annotation-write path (``create_annotation``) so its submit gate AGREES
    with the read gate the extended student endpoints use: a consented share
    member of a private exam, an entitled/enrolled student, or a university
    org member may attempt the task even though ``check_project_accessible``
    denies them the full tier. Narrow participant tier only — it never widens
    export / settings / whole-``task.data`` access.
    """
    share = (
        db.query(ProjectShareMember)
        .filter(
            ProjectShareMember.project_id == project_id,
            ProjectShareMember.user_id == str(user.id),
            ProjectShareMember.gdpr_consent_at.isnot(None),
        )
        .first()
    )
    if share is not None:
        return True
    ent = (
        db.query(MarketplaceEntitlement)
        .filter(
            MarketplaceEntitlement.project_id == project_id,
            MarketplaceEntitlement.user_id == str(user.id),
            MarketplaceEntitlement.revoked_at.is_(None),
        )
        .first()
    )
    if ent is not None:
        return True
    return db.execute(build_select_org_exam_participant(user, project_id)).first() is not None


def _build_select_org_admin_membership(user_id, project_org_ids):
    """Shared SQL builder: is `user` an active ORG_ADMIN of any of these orgs?"""
    return (
        select(OrganizationMembership.id)
        .where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id.in_(project_org_ids),
            OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
            OrganizationMembership.is_active == True,  # noqa: E712
        )
    )


async def get_soft_deletable_project_ids_async(db: AsyncSession, user, projects) -> set:
    """Ids among the loaded ``projects`` the user may soft-delete (batched).

    The one place of the delete rule (``DELETE /projects/{id}``, bulk delete,
    and the delete controls of the student exam list and detail):
    superadmins delete everything. Only manual org attachments count: an LMS
    link (``attached_via='lti'``) opens an exam to the linking org's staff
    but never hands deletion to them, nor takes it from the creator, at any
    visibility. A private project is its creator's alone. Otherwise a
    project without manual org rows is the creator's, and a project with
    them needs an active ORG_ADMIN membership in one of those orgs or the
    Admin role in the group of one of those rows
    (``org_groups.build_select_admin_group_ids``; a mere CONTRIBUTOR creator
    cannot delete it out from under the org or the group).
    """
    projects = [p for p in projects if p is not None]
    if getattr(user, "is_superadmin", False):
        return {p.id for p in projects}
    uid = str(user.id)
    allowed = set()
    shared = []
    for project in projects:
        if project.is_private:
            if str(project.created_by) == uid:
                allowed.add(project.id)
        else:
            shared.append(project)
    if not shared:
        return allowed
    orgs_by_project: Dict[str, set] = {}
    groups_by_project: Dict[str, set] = {}
    rows = await db.execute(
        select(
            ProjectOrganization.project_id,
            ProjectOrganization.organization_id,
            non_lti_attachment(ProjectOrganization),
            ProjectOrganization.group_id,
        ).where(ProjectOrganization.project_id.in_([p.id for p in shared]))
    )
    for project_id, org_id, is_manual, group_id in rows.all():
        if is_manual:
            orgs_by_project.setdefault(str(project_id), set()).add(str(org_id))
            if group_id:
                groups_by_project.setdefault(str(project_id), set()).add(str(group_id))
    all_orgs = set().union(*orgs_by_project.values()) if orgs_by_project else set()
    admin_orgs = set()
    if all_orgs:
        admin_rows = await db.execute(
            select(OrganizationMembership.organization_id).where(
                OrganizationMembership.user_id == uid,
                OrganizationMembership.organization_id.in_(sorted(all_orgs)),
                OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
                OrganizationMembership.is_active == True,  # noqa: E712
            )
        )
        admin_orgs = {str(org_id) for org_id in admin_rows.scalars().all()}
    admin_groups = set()
    if groups_by_project:
        admin_groups = {
            str(group_id)
            for group_id in (
                await db.execute(build_select_admin_group_ids(uid))
            ).scalars().all()
        }
    for project in shared:
        org_ids = orgs_by_project.get(str(project.id))
        if not org_ids:
            if str(project.created_by) == uid:
                allowed.add(project.id)
        elif org_ids & admin_orgs:
            allowed.add(project.id)
        elif groups_by_project.get(str(project.id), set()) & admin_groups:
            allowed.add(project.id)
    return allowed


def check_user_can_edit_task_data(db: Session, user, project: Project) -> bool:
    """Whether a user may edit the `data` of a task within the given project.

    Editing task data administers the project
    (:func:`check_user_can_administer_project`: superadmins, the effective
    ORG_ADMINs, and the creator only where no organization shares the
    project by hand). This governs *who* may edit; callers still verify
    project/task access separately.
    """
    return check_user_can_administer_project(db, user, str(project.id))


async def check_user_can_edit_task_data_async(db: AsyncSession, user, project: Project) -> bool:
    """Async equivalent of :func:`check_user_can_edit_task_data`."""
    return await check_user_can_administer_project_async(db, user, str(project.id))


def _build_select_task_in_project(task_id: str, project_id):
    """Shared SQL builder: the task id, only when it belongs to the project."""
    return select(Task.id).where(Task.id == task_id, Task.project_id == project_id)


def check_task_assigned_to_user(
    db: Session,
    user,
    task_id: str,
    project: Project,
) -> bool:
    """Check if a task is assigned to the user when in manual/auto assignment mode.

    Aligned with Label Studio Enterprise: unassigned tasks should be invisible
    to annotators (404), not forbidden (403). Callers decide the HTTP status.

    Returns True if:
    - Project assignment_mode is 'open' (no restrictions)
    - User is superadmin
    - User's effective project role is not ANNOTATOR (admins/contributors
      bypass; resolved centrally, so group roles apply)
    - User has an active assignment for this task

    Returns False when the task does not belong to ``project`` (whatever the
    mode or role: callers check access on ``project``, so a task id from
    another project must not ride on that check), or when an annotator tries
    to access an unassigned task in manual/auto mode.
    """
    task_in_project = db.execute(
        _build_select_task_in_project(task_id, getattr(project, "id", None))
    ).first()
    if task_in_project is None:
        return False

    if getattr(project, "assignment_mode", "open") == "open":
        return True

    if user.is_superadmin:
        return True

    # Non-annotator roles (admin, contributor) bypass assignment checks
    if role_at_least(get_effective_project_role(db, user, project), "CONTRIBUTOR"):
        return True

    # Check if user has any assignment for this task (including completed)
    # Completed assignments still grant read access so annotators can review their work
    assignment = (
        db.query(TaskAssignment)
        .filter(
            TaskAssignment.task_id == task_id,
            TaskAssignment.user_id == str(user.id),
            TaskAssignment.status.in_(["assigned", "in_progress", "completed"]),
        )
        .first()
    )
    if assignment is not None:
        return True
    # An own non-cancelled annotation counts as assigned: the submission stays
    # readable (attempted tier) even after the assignment row was removed.
    return user_attempted_task(db, user.id, task_id)


def _build_select_task_assignment(task_id, user_id):
    """Shared SQL builder: active/read-granting assignment of task to user."""
    return select(TaskAssignment).where(
        TaskAssignment.task_id == task_id,
        TaskAssignment.user_id == str(user_id),
        TaskAssignment.status.in_(["assigned", "in_progress", "completed"]),
    )


async def check_task_assigned_to_user_async(
    db: AsyncSession,
    user,
    task_id: str,
    project: Project,
) -> bool:
    """Async equivalent of :func:`check_task_assigned_to_user`."""
    task_in_project = (
        await db.execute(_build_select_task_in_project(task_id, getattr(project, "id", None)))
    ).first()
    if task_in_project is None:
        return False

    if getattr(project, "assignment_mode", "open") == "open":
        return True

    if user.is_superadmin:
        return True

    if role_at_least(
        await get_effective_project_role_async(db, user, project), "CONTRIBUTOR"
    ):
        return True

    # .scalars().first() (NOT scalar_one_or_none): the (task_id, user_id) key is
    # only partially unique (WHERE target_type='task'); item-level Korrektur
    # assignments allow multiple rows per (task_id, user_id), so one_or_none
    # would raise MultipleResultsFound → 500. Matches the sync twin's .first().
    assignment_result = await db.execute(_build_select_task_assignment(task_id, user.id))
    if assignment_result.scalars().first() is not None:
        return True
    # Own non-cancelled annotation counts as assigned (matches the sync twin).
    return await user_attempted_task_async(db, user.id, task_id)




def _build_select_project_org_ids(project_id: str):
    """Shared SQL builder for the org ids a project is assigned to."""
    return select(ProjectOrganization.organization_id).where(
        ProjectOrganization.project_id == project_id
    )


_ROLE_RANK = {"ORG_ADMIN": 3, "CONTRIBUTOR": 2, "ANNOTATOR": 1}


def _role_rank(role) -> int:
    """Rank an OrganizationRole enum or bare string (str() on a str-enum
    yields 'OrganizationRole.X', so normalize via .value)."""
    return _ROLE_RANK.get(str(getattr(role, "value", role)).upper(), 0)


def _resolve_effective_role(
    user,
    project: Project,
    user_with_memberships,
    project_org_ids,
    *,
    attachment_groups=None,
    user_groups=None,
) -> Optional[str]:
    """Pure resolution logic shared by the sync/async role helpers.

    Takes already-loaded data (no DB access) so both lanes share identical
    semantics — only the reads (memberships + attachment group map + user
    group context) differ between sync and async. Group axis: each
    attachment gives :func:`org_groups.attachment_role` (the org role on an
    org-wide attachment, the group role on a grouped one, ORG_ADMIN for org
    admins, nothing when not eligible). All memberships are considered and
    the best role wins. Group inputs omitted (None) = every attachment
    org-wide (pre-groups behavior, kept for legacy callers).
    """
    best: Optional[str] = None
    if user_with_memberships and user_with_memberships.organization_memberships:
        is_creator = str(getattr(user, "id", user)) == str(project.created_by)
        project_org_set = {str(o) for o in project_org_ids or ()}
        roles = []
        for membership in user_with_memberships.organization_memberships:
            org_id = str(membership.organization_id)
            if org_id not in project_org_set or not membership.is_active:
                continue
            role = attachment_role(
                (attachment_groups or {}).get(org_id), membership.role, user_groups
            )
            if role is None and is_creator:
                # Creators never lose sight of their project.
                role = membership.role
            roles.append(role)
        best = best_role(roles)
    if best is not None:
        return best

    if getattr(project, "is_public", False) is True and getattr(project, "public_role", None):
        return project.public_role

    return None


# Participants (consented share members, entitled/enrolled students, org
# members of a windowless org exam) hold the NARROW tier. For every existing
# ``role == "ANNOTATOR"`` branch (task-data blinding, write-role gates, the
# archived carve-out) they must behave exactly like an org annotator, so the
# effective-role resolvers fall back to this value when no membership/public
# claim exists but ``get_student_read_access`` holds.
PARTICIPANT_EFFECTIVE_ROLE = "ANNOTATOR"


def _private_project_role(
    project, user_with_memberships, lti_attachments, user_groups, protected
) -> Optional[str]:
    """Pure: the org role someone else holds on a PRIVATE project.

    Only a live, non-protected LMS link of an exam counts
    (:func:`_private_edit_role`); plain, stale or manual org rows give
    nothing, as in the access and edit checks.
    """
    if getattr(project, "kind", None) != "exam" or not lti_attachments:
        return None
    return _private_edit_role(
        user_with_memberships, lti_attachments, user_groups, protected
    )


def get_effective_project_role(
    db: Session,
    user,
    project: Project,
) -> Optional[str]:
    """Resolve the effective role a user holds within a project (sync).

    Returns one of: "ORG_ADMIN", "CONTRIBUTOR", "ANNOTATOR", or None.
    Resolution order:
      1. Superadmin → ORG_ADMIN. The project creator → ORG_ADMIN where they
         administer it as creator (a private project, or one no organization
         shares by hand, :func:`creator_administers`); on an organization
         project the role their memberships give them, but at least
         CONTRIBUTOR (:func:`creator_role_on_project`).
      2. Someone else's private project: only the staff role a live LMS link
         grants (the private rule of the access and edit checks).
      3. Otherwise, active org membership in any org assigned to this
         project → that role (on someone else's exam, LMS attachments of
         protected orgs count only for their admins).
      4. Project is public and user has no other claim → project.public_role.
      5. A participant grant → ANNOTATOR. Otherwise → None.

    Sync body kept on the legacy ``db.query`` API to preserve the existing
    ``db.query``-mocking unit tests; the async twin lives below.
    """
    if user.is_superadmin:
        return "ORG_ADMIN"
    is_creator = str(project.created_by) == str(user.id)
    if is_creator and creator_administers(
        project, project_has_manual_attachment(db, str(project.id))
    ):
        return "ORG_ADMIN"

    user_with_memberships = get_user_with_memberships(db, str(user.id))
    if _is_private_row(project):
        user_groups = get_user_group_context(db, str(user.id))
        lti_attachments = (
            get_lti_attachment_map(db, str(project.id))
            if getattr(project, "kind", None) == "exam"
            else {}
        )
        role = _private_project_role(
            project,
            user_with_memberships,
            lti_attachments,
            user_groups,
            protected_lti_org_ids(db, lti_attachments),
        )
    else:
        attachment_groups = get_attachment_group_map(db, str(project.id))
        user_groups = get_user_group_context(db, str(user.id))
        attachment_groups = _drop_protected_lti_rows(
            db,
            user,
            project,
            attachment_groups,
            _memberships_of(user_with_memberships),
            user_groups,
        )
        role = _resolve_effective_role(
            user,
            project,
            user_with_memberships,
            list(attachment_groups.keys()),
            attachment_groups=attachment_groups,
            user_groups=user_groups,
        )
    if is_creator:
        return creator_role_on_project(project, role, True)
    if role is None and get_student_read_access(db, user, str(project.id)):
        return PARTICIPANT_EFFECTIVE_ROLE
    return role


async def get_effective_project_role_async(
    db: AsyncSession,
    user,
    project: Project,
) -> Optional[str]:
    """Async equivalent of :func:`get_effective_project_role`."""
    if user.is_superadmin:
        return "ORG_ADMIN"
    is_creator = str(project.created_by) == str(user.id)
    if is_creator and creator_administers(
        project, await project_has_manual_attachment_async(db, str(project.id))
    ):
        return "ORG_ADMIN"

    user_with_memberships = await get_user_with_memberships_async(db, str(user.id))
    if _is_private_row(project):
        user_groups = await get_user_group_context_async(db, str(user.id))
        lti_attachments = (
            await get_lti_attachment_map_async(db, str(project.id))
            if getattr(project, "kind", None) == "exam"
            else {}
        )
        role = _private_project_role(
            project,
            user_with_memberships,
            lti_attachments,
            user_groups,
            await protected_lti_org_ids_async(db, lti_attachments),
        )
    else:
        attachment_groups = await get_attachment_group_map_async(db, str(project.id))
        user_groups = await get_user_group_context_async(db, str(user.id))
        attachment_groups = await _drop_protected_lti_rows_async(
            db,
            user,
            project,
            attachment_groups,
            _memberships_of(user_with_memberships),
            user_groups,
        )
        role = _resolve_effective_role(
            user,
            project,
            user_with_memberships,
            list(attachment_groups.keys()),
            attachment_groups=attachment_groups,
            user_groups=user_groups,
        )
    if is_creator:
        return creator_role_on_project(project, role, True)
    if role is None and await get_student_read_access_async(db, user, str(project.id)):
        return PARTICIPANT_EFFECTIVE_ROLE
    return role



TIER_FULL = "full"
TIER_PARTICIPANT = "participant"
# "attempted": the user has a non-cancelled annotation on the project and
# keeps READ access to that submission (grades, corrections, whatever the
# project reveals after submit) even when nothing else grants access anymore
# — closed / not-yet-open window, archived, flipped private, membership
# deactivated, group moved, roster evicted, share link revoked, or the user
# left. Only the project's soft delete removes it. Never grants a write.
TIER_ATTEMPTED = "attempted"

# Tiers that may still WRITE (submit / edit / draft / skip). ``attempted`` is
# read-only by construction; ``None`` is no access.
WRITE_TIERS = (TIER_FULL, TIER_PARTICIPANT)


def tier_allows_writes(tier: Optional[str]) -> bool:
    """Whether a resolved access tier may mutate solver data on the project."""
    return tier in WRITE_TIERS


def require_write_tier(tier: Optional[str]) -> None:
    """Raise the write-gate 403 unless :func:`tier_allows_writes`.

    ``None`` keeps the plain ``"Access denied"`` detail every read gate
    raises; ``attempted`` raises a coded detail so the client can render the
    read-only state instead of a generic permission error.
    """
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")
    if not tier_allows_writes(tier):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "attempted_read_only",
                "message": "Your submission on this project is read-only.",
            },
        )


def _build_select_user_attempted_project(user_id, project_id: str):
    """Shared SQL builder for the attempted predicate: EXISTS a non-cancelled
    annotation by the user on the project (served by the partial unique
    index ``uq_annotations_active_task_user``)."""
    return (
        select(Annotation.id)
        .where(
            Annotation.project_id == project_id,
            Annotation.completed_by == str(user_id),
            Annotation.was_cancelled == False,  # noqa: E712
        )
        .limit(1)
    )


def _build_select_user_attempted_task(user_id, task_id: str):
    """Task-level twin of :func:`_build_select_user_attempted_project`."""
    return (
        select(Annotation.id)
        .where(
            Annotation.task_id == task_id,
            Annotation.completed_by == str(user_id),
            Annotation.was_cancelled == False,  # noqa: E712
        )
        .limit(1)
    )


def own_active_annotation_exists(user_id):
    """Correlated EXISTS clause over ``Task``: the user has a non-cancelled
    annotation on that task. Used to scope task listings (my-tasks, the
    attempted tier's task list) to the caller's own submissions."""
    from sqlalchemy import exists as sa_exists

    # Correlated to Task only: a query that also joins Annotation (the
    # labeling queue's exclude_my_annotations) must not swallow this
    # subquery's own FROM.
    return (
        sa_exists()
        .where(
            (Annotation.task_id == Task.id)
            & (Annotation.completed_by == str(user_id))
            & (Annotation.was_cancelled == False)  # noqa: E712
        )
        .correlate(Task)
    )


async def user_attempted_project_async(db: AsyncSession, user_id, project_id: str) -> bool:
    """Attempted predicate: the user holds a non-cancelled annotation on the project."""
    result = await db.execute(_build_select_user_attempted_project(user_id, project_id))
    return result.first() is not None


def user_attempted_project(db: Session, user_id, project_id: str) -> bool:
    """Sync twin of :func:`user_attempted_project_async`."""
    return db.execute(_build_select_user_attempted_project(user_id, project_id)).first() is not None


async def user_attempted_task_async(db: AsyncSession, user_id, task_id: str) -> bool:
    """Whether the user holds a non-cancelled annotation on this task."""
    result = await db.execute(_build_select_user_attempted_task(user_id, task_id))
    return result.first() is not None


def user_attempted_task(db: Session, user_id, task_id: str) -> bool:
    """Sync twin of :func:`user_attempted_task_async`."""
    return db.execute(_build_select_user_attempted_task(user_id, task_id)).first() is not None


def _build_select_attempted_project_ids(user_id):
    """Shared SQL builder: every non-deleted project the user has a
    non-cancelled annotation on (the attempted set, before tier precedence)."""
    return (
        select(Annotation.project_id)
        .join(Project, Project.id == Annotation.project_id)
        .where(
            Annotation.completed_by == str(user_id),
            Annotation.was_cancelled == False,  # noqa: E712
            listable(),
        )
        .distinct()
    )


async def get_attempted_project_ids_async(db: AsyncSession, user_id) -> set:
    """Ids of every non-deleted project the user has attempted.

    Deliberately NOT filtered by window / archive / privacy / membership —
    that is the point of the tier. Callers that stamp list rows combine it
    with the full and participant sets (both take precedence).
    """
    result = await db.execute(_build_select_attempted_project_ids(user_id))
    return {str(pid) for pid in result.scalars().all()}


def get_attempted_project_ids(db: Session, user_id) -> set:
    """Sync twin of :func:`get_attempted_project_ids_async`."""
    return {
        str(pid)
        for pid in db.execute(_build_select_attempted_project_ids(user_id)).scalars().all()
    }


async def get_project_access_tier_async(
    db: AsyncSession,
    user,
    project_id: str,
    project: Optional[Project] = None,
) -> Optional[str]:
    """Resolve which access tier a user holds on a project.

    ``"full"`` is exactly today's :func:`check_project_accessible_async`
    (unchanged — exports, settings and whole-``task.data`` reads keep gating
    on it). ``"participant"`` is the narrow tier of
    :func:`get_student_read_access_async` (share member, entitlement, org
    exam) and is only honoured by the explicit allow-list of solver endpoints
    (task listing/next with blinding, own annotations, drafts, my-tasks,
    cohort leaderboard). Archived projects never grant the participant tier
    (mirrors the org-annotator archived carve-out). ``"attempted"`` is the
    read-only tier of :func:`user_attempted_project_async`: an own
    non-cancelled annotation keeps the submission readable whatever happened
    to the window / archive / privacy / membership / share / enrollment since
    — only the project's soft delete removes it. Precedence: full >
    participant > attempted. ``None`` = no access.
    """
    if project is None:
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
    if not project:
        return None
    if _is_deleted(project) and not user.is_superadmin:
        return None
    if await check_project_accessible_async(db, user, project_id, project=project):
        return TIER_FULL
    if getattr(project, "is_archived", False):
        # Archived never grants the narrow tier — but an own submission keeps
        # its read access (attempted) through the archive.
        if await user_attempted_project_async(db, user.id, project_id):
            return TIER_ATTEMPTED
        return None
    if await get_student_read_access_async(db, user, project_id):
        return TIER_PARTICIPANT
    if await user_attempted_project_async(db, user.id, project_id):
        return TIER_ATTEMPTED
    return None


def get_project_access_tier(
    db: Session,
    user,
    project_id: str,
    project: Optional[Project] = None,
) -> Optional[str]:
    """Sync twin of :func:`get_project_access_tier_async`."""
    if project is None:
        project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return None
    if _is_deleted(project) and not user.is_superadmin:
        return None
    if check_project_accessible(db, user, project_id, project=project):
        return TIER_FULL
    if getattr(project, "is_archived", False):
        if user_attempted_project(db, user.id, project_id):
            return TIER_ATTEMPTED
        return None
    if get_student_read_access(db, user, project_id):
        return TIER_PARTICIPANT
    if user_attempted_project(db, user.id, project_id):
        return TIER_ATTEMPTED
    return None


def _build_select_project_attachment_kinds(project_id: str):
    """Shared SQL builder: the project's attachments as (org id, is manual)."""
    return select(
        ProjectOrganization.organization_id,
        non_lti_attachment(ProjectOrganization),
    ).where(ProjectOrganization.project_id == project_id)


def _share_manager_by_attachments(user, project, rows):
    """Pure first step of the share-management gates.

    ``rows`` are (org_id, is_manual) pairs. Returns ``(decided, org_ids)``:
    ``decided`` is True/False when the rows settle it, None when the org
    admin / group admin checks must run over ``org_ids``. Only a MANUAL org
    attachment takes share management away from the creator; linking the
    exam to an LMS activity (``attached_via='lti'``) does not.
    """
    org_ids = [str(org_id) for org_id, _ in rows]
    if not org_ids:
        return str(user.id) == str(project.created_by), org_ids
    if str(user.id) == str(project.created_by) and not any(
        manual for _, manual in rows
    ):
        return True, org_ids
    return None, org_ids


async def check_user_can_manage_shares_async(db: AsyncSession, user, project: Project) -> bool:
    """Whether a user may create / update / revoke share links on a project.

    Org projects (≥1 manual ``ProjectOrganization`` row): only active
    ORG_ADMIN members of one of the project's orgs — deliberately NO creator
    fast-path, so a CONTRIBUTOR who created an org project cannot let outside
    people in on their own. Personal projects (no org rows, or only rows
    created by LMS linking): the creator. The attached orgs' ORG_ADMINs and
    the attachments' group admins also manage an LMS-linked exam.
    Superadmins always. Viewing links / the roster / evicting needs project
    admin rights (:func:`check_user_can_administer_project`).
    """
    if user.is_superadmin:
        return True
    rows = (
        await db.execute(_build_select_project_attachment_kinds(project.id))
    ).all()
    decided, project_org_ids = _share_manager_by_attachments(user, project, rows)
    if decided is not None:
        return decided
    admin_result = await db.execute(
        _build_select_org_admin_membership(user.id, project_org_ids)
    )
    if admin_result.first() is not None:
        return True
    # Group admins manage share links of their group's projects (chair staff
    # must run their own exams without holding org-wide admin).
    group_admin_result = await db.execute(
        build_select_group_admin_on_attachments(user.id, project.id)
    )
    return group_admin_result.first() is not None


def check_user_can_manage_shares(db: Session, user, project: Project) -> bool:
    """Sync twin of :func:`check_user_can_manage_shares_async`."""
    if user.is_superadmin:
        return True
    rows = db.execute(_build_select_project_attachment_kinds(project.id)).all()
    decided, project_org_ids = _share_manager_by_attachments(user, project, rows)
    if decided is not None:
        return decided
    if (
        db.execute(_build_select_org_admin_membership(user.id, project_org_ids)).first()
        is not None
    ):
        return True
    return (
        db.execute(build_select_group_admin_on_attachments(user.id, project.id)).first()
        is not None
    )


PARTICIPANT_VIA_SHARE = "share"
PARTICIPANT_VIA_ENTITLEMENT = "entitlement"
PARTICIPANT_VIA_ORG_EXAM = "org_exam"


async def get_participant_project_ids_async(
    db: AsyncSession, user_id: str
) -> Dict[str, str]:
    """Projects the user reaches ONLY through the participant tier.

    Returns ``{project_id: via}`` with ``via`` ∈ share / entitlement /
    org_exam (first match wins in that order). The three arms mirror the
    per-project predicates — consent filter of :func:`get_share_access_async`,
    revoked filter of :func:`get_entitlement_access_async`, and every
    condition of :func:`build_select_org_exam_participant` — as batch
    queries; change those predicates and this tagging in lockstep. Archived projects and projects
    the user created are excluded — the creator already holds the full tier
    and archived projects never grant the narrow one. Used by the project
    list so joined/enrolled projects show up (tagged) next to the projects
    the user owns or reaches through an org.
    """
    uid = str(user_id)
    not_archived = or_(Project.is_archived.is_(None), Project.is_archived == False)  # noqa: E712
    alive = listable()
    result: Dict[str, str] = {}

    share_rows = await db.execute(
        select(ProjectShareMember.project_id)
        .join(Project, Project.id == ProjectShareMember.project_id)
        .where(
            ProjectShareMember.user_id == uid,
            ProjectShareMember.gdpr_consent_at.isnot(None),
            Project.created_by != uid,
            not_archived,
            alive,
        )
    )
    for pid in share_rows.scalars().all():
        result.setdefault(str(pid), PARTICIPANT_VIA_SHARE)

    ent_rows = await db.execute(
        select(MarketplaceEntitlement.project_id)
        .join(Project, Project.id == MarketplaceEntitlement.project_id)
        .where(
            MarketplaceEntitlement.user_id == uid,
            MarketplaceEntitlement.revoked_at.is_(None),
            Project.created_by != uid,
            not_archived,
            alive,
        )
    )
    for pid in ent_rows.scalars().all():
        result.setdefault(str(pid), PARTICIPANT_VIA_ENTITLEMENT)

    org_rows = await db.execute(
        select(ProjectOrganization.project_id)
        .join(
            OrganizationMembership,
            OrganizationMembership.organization_id == ProjectOrganization.organization_id,
        )
        .join(Project, Project.id == ProjectOrganization.project_id)
        .where(
            OrganizationMembership.user_id == uid,
            OrganizationMembership.is_active == True,  # noqa: E712
            # Lockstep with build_select_org_exam_participant (decks
            # included 2026-08-26, group clause 2026-08-31).
            Project.kind.in_(("exam", "flashcard_collection")),
            Project.is_private == False,  # noqa: E712
            Project.created_by != uid,
            not_archived,
            alive,
            project_task_started_sql(Project),
            attachment_group_clause(
                ProjectOrganization,
                uid,
                membership=OrganizationMembership,
                project=Project,
            ),
        )
    )
    for pid in org_rows.scalars().all():
        result.setdefault(str(pid), PARTICIPANT_VIA_ORG_EXAM)
    return result


# ── Locked list entries (content that has not opened yet) ───────────────────
# A project nothing of which may be read yet is listed to its access group as
# a locked entry: title, type and opening time only, never clickable. The
# org exam arm of the participant grant only starts once the window has
# started (``project_task_started_sql``), so those exams need their own
# lookup; every other locked entry is a row the caller already lists.


async def get_upcoming_org_project_ids_async(db: AsyncSession, user_id) -> set:
    """Org exams and decks the caller will reach once their window opens.

    Every condition of the org exam arm of
    :func:`get_participant_project_ids_async` (and so of
    :func:`build_select_org_exam_participant`), except that the window has
    NOT started yet: the projects that arm will list the moment one of their
    exams opens. Nothing outside the caller's orgs and groups, no private,
    archived, deleted or own project.
    """
    uid = str(user_id)
    rows = await db.execute(
        select(ProjectOrganization.project_id)
        .join(
            OrganizationMembership,
            OrganizationMembership.organization_id == ProjectOrganization.organization_id,
        )
        .join(Project, Project.id == ProjectOrganization.project_id)
        .where(
            OrganizationMembership.user_id == uid,
            OrganizationMembership.is_active == True,  # noqa: E712
            Project.kind.in_(("exam", "flashcard_collection")),
            Project.is_private == False,  # noqa: E712
            Project.created_by != uid,
            or_(Project.is_archived.is_(None), Project.is_archived == False),  # noqa: E712
            listable(),
            ~project_task_started_sql(Project),
            attachment_group_clause(
                ProjectOrganization,
                uid,
                membership=OrganizationMembership,
                project=Project,
            ),
        )
    )
    return {str(pid) for pid in rows.scalars().all()}


async def get_started_project_ids_async(db: AsyncSession, project_ids) -> set:
    """The ``project_ids`` some task of which may be read now (or that have
    no window at all): the complement of the not-yet-open ones."""
    ids = sorted({str(pid) for pid in project_ids or ()})
    if not ids:
        return set()
    rows = await db.execute(
        select(Project.id).where(Project.id.in_(ids), project_task_started_sql(Project))
    )
    return {str(pid) for pid in rows.scalars().all()}


async def get_first_openings_async(db: AsyncSession, projects) -> Dict[str, object]:
    """``{project id: datetime}``: when the first task of each project opens.

    The earliest effective window start over its tasks (a task's own window
    or the project's); a project without tasks opens with its own window.
    Meant for projects that have not opened yet, where every such start
    lies ahead.
    """
    by_id = {str(p.id): p for p in projects or ()}
    if not by_id:
        return {}
    rows = await db.execute(
        select(Task.project_id, func.min(task_effective_start_sql()))
        .where(Task.project_id.in_(sorted(by_id)))
        .group_by(Task.project_id)
    )
    firsts = {str(pid): start for pid, start in rows.all()}
    return {
        pid: firsts.get(pid) or getattr(project, "window_start_at", None)
        for pid, project in by_id.items()
    }


def check_project_write_access(
    db: Session,
    user,
    project_id: str,
    allowed_roles: tuple = ("ORG_ADMIN", "CONTRIBUTOR"),
) -> bool:
    """Check if a user may CONTRIBUTE their own work to a project.

    Combines read access + role gate. The role check honours the public_role
    fallback for public-tier visitors:
      - public_role=ANNOTATOR  → blocked (only ORG_ADMIN/CONTRIBUTOR allowed)
      - public_role=CONTRIBUTOR → allowed
      - org-member with allowed role → allowed
      - creator + superadmin → always allowed (via get_effective_project_role)

    Use only for actions that add the caller's own work: starting a
    generation or an evaluation run. Anything that changes or bulk-writes the
    project itself (imports of every mode, task edits and deletes, task
    metadata, assignments, settings, visibility) needs real membership,
    :func:`check_user_can_edit_project`, so a public project's
    ``public_role=CONTRIBUTOR`` visitors cannot overwrite it.
    """
    if user.is_superadmin:
        return True

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project or _is_deleted(project):
        return False

    role = get_effective_project_role(db, user, project)
    return role in allowed_roles


async def check_project_write_access_async(
    db: AsyncSession,
    user,
    project_id: str,
    allowed_roles: tuple = ("ORG_ADMIN", "CONTRIBUTOR"),
) -> bool:
    """Async equivalent of :func:`check_project_write_access`."""
    if user.is_superadmin:
        return True

    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project or _is_deleted(project):
        return False

    role = await get_effective_project_role_async(db, user, project)
    return role in allowed_roles


def check_user_can_edit_project(
    db: Session,
    user,
    project_id: str,
    allowed_roles: tuple = ("ORG_ADMIN", "CONTRIBUTOR"),
) -> bool:
    """Whether a user may CONTRIBUTE to a project as staff (creator,
    superadmin, or an allowed org role through an eligible attachment).

    The contribute check: reading every submission and the full task data,
    grading, and the editor exemptions of the access windows and the SEB
    gate. It does not decide project administration (settings, setup, runs,
    imports, exports, deletion): that is
    :func:`check_user_can_administer_project`, which a CONTRIBUTOR never
    passes on an organization project, also not as its creator.
    Does NOT check general project accessibility (public projects, archived
    annotators, org context) — call check_project_accessible first. It does
    apply the private-project rule itself (:func:`_private_edit_role`), so a
    caller that skips the access check cannot hand someone else's private
    project to a plain org member.
    """
    if user.is_superadmin:
        return True

    # Check if user is the project creator
    project = db.query(Project).filter(Project.id == project_id).first()
    if _is_deleted(project):
        # Soft-deleted (093): no edit rights for anyone but superadmins.
        return False
    if project and str(project.created_by) == str(user.id):
        return True
    return _attachment_role_allows(db, user, project, project_id, allowed_roles)


def _attachment_role_allows(db: Session, user, project, project_id: str, allowed_roles) -> bool:
    """Sync: does the role ``user`` holds through the project's attachments
    (never through creatorship) lie in ``allowed_roles``?"""
    if _is_private_row(project):
        if getattr(project, "kind", None) != "exam":
            return False
        lti_attachments = get_lti_attachment_map(db, project_id)
        if not lti_attachments:
            return False
        user_with_memberships = get_user_with_memberships(db, str(user.id))
        return (
            _private_edit_role(
                user_with_memberships,
                lti_attachments,
                get_user_group_context(db, str(user.id)),
                protected_lti_org_ids(db, lti_attachments),
            )
            in allowed_roles
        )

    # Check org role — a membership only counts through an ELIGIBLE
    # attachment (group axis), and eligibility via a group the user
    # group-admins upgrades that attachment's role to ORG_ADMIN.
    user_with_memberships = get_user_with_memberships(db, str(user.id))
    if user_with_memberships and user_with_memberships.organization_memberships:
        attachment_groups = get_attachment_group_map(db, project_id)
        user_groups = get_user_group_context(db, str(user.id))
        # On someone else's exam, protected orgs' LMS rows count only for
        # their admins (same rule as the private branch above).
        attachment_groups = _drop_protected_lti_rows(
            db,
            user,
            project,
            attachment_groups,
            user_with_memberships.organization_memberships,
            user_groups,
        )
        return _membership_grants_edit(
            user_with_memberships.organization_memberships,
            attachment_groups,
            user_groups,
            allowed_roles,
        )

    return False


# ── Administering a project ─────────────────────────────────────────────────
# Contributors contribute to a project someone else administers: they read
# it in full, annotate and grade. Everything else - changing settings, the
# label and evaluation setup, tasks, members and visibility, imports, data
# exports, starting generation or evaluation runs, deleting - is project
# administration: superadmins, the effective ORG_ADMINs of the project
# (active org admins of an attached org, Admins of an attachment's group, the
# admin staff of an LMS-linked exam) and the creator only where no
# organization shares the project by hand (a private project, or one without
# manual attachments: personal, public, or only LMS-linked).

ADMIN_ROLES = ("ORG_ADMIN",)


def _build_select_manual_attachment(project_id: str):
    """Shared SQL builder: one manual (non-LMS) attachment of the project."""
    return (
        select(ProjectOrganization.id)
        .where(
            ProjectOrganization.project_id == str(project_id),
            non_lti_attachment(ProjectOrganization),
        )
        .limit(1)
    )


def creator_administers(project, has_manual_attachment: bool) -> bool:
    """Pure: does the project's creator administer it as its creator?

    Yes on a private project and on one no organization shares by hand;
    no on an organization project, which its organization's admins run.
    """
    return _is_private_row(project) or not has_manual_attachment


def project_has_manual_attachment(db: Session, project_id: str) -> bool:
    """Sync: is the project attached to an organization by hand (not only
    through LMS linking)?"""
    # db.query, like the other sync readers here (their mock-based tests).
    return (
        db.query(ProjectOrganization.id)
        .filter(
            ProjectOrganization.project_id == str(project_id),
            non_lti_attachment(ProjectOrganization),
        )
        .first()
        is not None
    )


async def project_has_manual_attachment_async(db: AsyncSession, project_id: str) -> bool:
    """Async twin of :func:`project_has_manual_attachment`."""
    return (
        await db.execute(_build_select_manual_attachment(project_id))
    ).first() is not None


def creator_role_on_project(project, role, has_manual_attachment: bool) -> str:
    """Pure: the effective role of the project's creator, given the role
    ``role`` their memberships give them there.

    ORG_ADMIN where they administer as creator (:func:`creator_administers`);
    on an organization project their own role, but never below CONTRIBUTOR,
    so a creator keeps contributing to (and seeing) their project.
    """
    if creator_administers(project, has_manual_attachment):
        return "ORG_ADMIN"
    return best_role([role, "CONTRIBUTOR"])


def check_user_can_administer_project(db: Session, user, project_id: str) -> bool:
    """Whether a user may administer a project (the rule of the section above).

    Does NOT check general project accessibility; callers still do.
    """
    if user.is_superadmin:
        return True
    project = db.query(Project).filter(Project.id == project_id).first()
    return user_administers_project(db, user, project)


def user_administers_project(db: Session, user, project) -> bool:
    """Sync: :func:`check_user_can_administer_project` for an already loaded
    project row (None: no project, nobody but superadmins)."""
    if user.is_superadmin:
        return True
    if project is None or _is_deleted(project):
        return False
    project_id = str(project.id)
    if str(project.created_by) == str(user.id) and creator_administers(
        project, project_has_manual_attachment(db, project_id)
    ):
        return True
    return _attachment_role_allows(db, user, project, project_id, ADMIN_ROLES)


async def check_user_can_administer_project_async(
    db: AsyncSession, user, project_id: str
) -> bool:
    """Async twin of :func:`check_user_can_administer_project`."""
    if user.is_superadmin:
        return True
    result = await db.execute(select(Project).where(Project.id == project_id))
    return await user_administers_project_async(db, user, result.scalar_one_or_none())


async def user_administers_project_async(db: AsyncSession, user, project) -> bool:
    """Async twin of :func:`user_administers_project`."""
    if user.is_superadmin:
        return True
    if project is None or _is_deleted(project):
        return False
    project_id = str(project.id)
    if str(project.created_by) == str(user.id) and creator_administers(
        project, await project_has_manual_attachment_async(db, project_id)
    ):
        return True
    return await _attachment_role_allows_async(db, user, project, project_id, ADMIN_ROLES)


def _is_private_row(project) -> bool:
    """Whether a loaded project row is private. Strict ``is True`` so the
    mock-based unit tests (whose ``Mock`` rows answer every attribute with a
    truthy ``Mock``) keep the generic path."""
    return project is not None and getattr(project, "is_private", False) is True


def _private_edit_role(user_with_memberships, lti_attachments, user_groups, protected):
    """Pure: the edit role on someone else's private exam (or None).

    Plain org memberships never count on a private project. The only path is
    a live LMS link, with the same staff rule the access deciders apply
    (:func:`org_groups.lti_staff_role`: active, group-eligible CONTRIBUTOR or
    ORG_ADMIN, only admins for protected orgs). Stale or manual attachment
    rows grant nothing.
    """
    memberships = (
        user_with_memberships.organization_memberships
        if user_with_memberships is not None
        else None
    )
    return lti_staff_role(
        "exam",
        memberships,
        lti_attachments,
        user_groups,
        protected_org_ids=protected,
    )


def _membership_grants_edit(
    memberships, attachment_groups, user_groups, allowed_roles
) -> bool:
    """Pure edit-role check shared by the sync/async edit-project gates: the
    best attachment role (:func:`_best_attachment_role`) is in
    ``allowed_roles``."""
    role = _best_attachment_role(memberships, attachment_groups, user_groups)
    return role is not None and role in allowed_roles


def _best_attachment_role(memberships, attachment_groups, user_groups) -> Optional[str]:
    """Pure: the best :func:`org_groups.attachment_role` over the caller's
    ACTIVE memberships in the attached orgs (``attachment_groups``:
    {org_id: group_id|None}), or None when no attachment is eligible."""
    roles = []
    for membership in memberships or ():
        org_id = str(membership.organization_id)
        if org_id not in (attachment_groups or {}) or not membership.is_active:
            continue
        roles.append(
            attachment_role(attachment_groups[org_id], membership.role, user_groups)
        )
    return best_role(roles)


class ProjectRoles(NamedTuple):
    """The caller's per-project answers on a list page."""

    role: Optional[str]
    can_edit: bool
    can_administer: bool


async def resolve_project_roles_batch_async(
    db: AsyncSession,
    user,
    projects,
    *,
    memberships=None,
    user_groups=None,
) -> Dict[str, ProjectRoles]:
    """``{project_id: ProjectRoles(effective_role, can_edit, can_administer)}``
    for one list page.

    The per-row answers of :func:`get_effective_project_role_async`,
    :func:`check_user_can_edit_project_async` and
    :func:`check_user_can_administer_project_async`, computed from data
    loaded once for the page: the caller's memberships and group context,
    and one protected-org hook call over the LMS orgs of the page's foreign
    exams. Each project's ``project_organizations`` must be loaded (the list
    query eager-loads them), so the per-row work is pure. Only someone
    else's private exam (an LMS-staff row) reads its attachment map. A
    ``None`` role on a participant row is the caller's business
    (``PARTICIPANT_EFFECTIVE_ROLE``).
    """
    from types import SimpleNamespace

    out: Dict[str, ProjectRoles] = {}
    if not projects:
        return out
    uid = str(user.id)
    if getattr(user, "is_superadmin", False):
        return {str(p.id): ProjectRoles("ORG_ADMIN", True, True) for p in projects}
    if memberships is None:
        loaded = await get_user_with_memberships_async(db, uid)
        memberships = list(_memberships_of(loaded))
    if user_groups is None:
        user_groups = await get_user_group_context_async(db, uid)
    holder = SimpleNamespace(organization_memberships=memberships)

    def _attachments(project):
        return list(getattr(project, "project_organizations", None) or [])

    lti_orgs = set()
    for p in projects:
        if _needs_protected_lti_filter(user, p):
            lti_orgs |= {
                str(po.organization_id)
                for po in _attachments(p)
                if getattr(po, "attached_via", None) == "lti"
            }
    protected = await protected_lti_org_ids_async(db, lti_orgs)

    editor_roles = ("ORG_ADMIN", "CONTRIBUTOR")
    for p in projects:
        pid = str(p.id)
        if _is_deleted(p):
            out[pid] = ProjectRoles(None, False, False)
            continue
        is_creator = str(p.created_by) == uid
        has_manual = any(
            getattr(po, "attached_via", None) != "lti" for po in _attachments(p)
        )
        if is_creator and creator_administers(p, has_manual):
            out[pid] = ProjectRoles("ORG_ADMIN", True, True)
            continue
        if _is_private_row(p):
            role = None
            if getattr(p, "kind", None) == "exam":
                lti_attachments = await get_lti_attachment_map_async(db, pid)
                if lti_attachments:
                    role = _private_edit_role(
                        holder,
                        lti_attachments,
                        user_groups,
                        await protected_lti_org_ids_async(db, lti_attachments),
                    )
            out[pid] = ProjectRoles(role, role in editor_roles, role in ADMIN_ROLES)
            continue
        attachment_groups = {
            str(po.organization_id): (str(po.group_id) if po.group_id else None)
            for po in _attachments(p)
        }
        if protected and _needs_protected_lti_filter(user, p):
            lti_here = {
                str(po.organization_id)
                for po in _attachments(p)
                if getattr(po, "attached_via", None) == "lti"
            } & protected
            if lti_here:
                attachment_groups = drop_protected_lti_attachments(
                    attachment_groups, lti_here, memberships, user_groups
                )
        role = _resolve_effective_role(
            user,
            p,
            holder,
            list(attachment_groups.keys()),
            attachment_groups=attachment_groups,
            user_groups=user_groups,
        )
        can_administer = _membership_grants_edit(
            memberships, attachment_groups, user_groups, ADMIN_ROLES
        )
        if is_creator:
            out[pid] = ProjectRoles(
                creator_role_on_project(p, role, has_manual), True, can_administer
            )
            continue
        can_edit = _membership_grants_edit(
            memberships, attachment_groups, user_groups, editor_roles
        )
        out[pid] = ProjectRoles(role, can_edit, can_administer)
    return out


async def check_user_can_edit_project_async(
    db: AsyncSession,
    user,
    project_id: str,
    allowed_roles: tuple = ("ORG_ADMIN", "CONTRIBUTOR"),
) -> bool:
    """Async equivalent of :func:`check_user_can_edit_project` (the
    contribute check)."""
    if user.is_superadmin:
        return True

    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if _is_deleted(project):
        # Soft-deleted (093): no edit rights for anyone but superadmins.
        return False
    if project and str(project.created_by) == str(user.id):
        return True
    return await _attachment_role_allows_async(db, user, project, project_id, allowed_roles)


async def _attachment_role_allows_async(
    db: AsyncSession, user, project, project_id: str, allowed_roles
) -> bool:
    """Async twin of :func:`_attachment_role_allows`."""
    if _is_private_row(project):
        # Lockstep with the sync lane: a private project opens to others
        # only through a live LMS link.
        if getattr(project, "kind", None) != "exam":
            return False
        lti_attachments = await get_lti_attachment_map_async(db, project_id)
        if not lti_attachments:
            return False
        user_with_memberships = await get_user_with_memberships_async(db, str(user.id))
        return (
            _private_edit_role(
                user_with_memberships,
                lti_attachments,
                await get_user_group_context_async(db, str(user.id)),
                await protected_lti_org_ids_async(db, lti_attachments),
            )
            in allowed_roles
        )

    user_with_memberships = await get_user_with_memberships_async(db, str(user.id))
    if user_with_memberships and user_with_memberships.organization_memberships:
        attachment_groups = await get_attachment_group_map_async(db, project_id)
        user_groups = await get_user_group_context_async(db, str(user.id))
        attachment_groups = await _drop_protected_lti_rows_async(
            db,
            user,
            project,
            attachment_groups,
            user_with_memberships.organization_memberships,
            user_groups,
        )
        return _membership_grants_edit(
            user_with_memberships.organization_memberships,
            attachment_groups,
            user_groups,
            allowed_roles,
        )

    return False


# ── Timed access window (annotate / generate / evaluate) ─────────────────────
# The pure state predicates (project_window_state / project_reads_allowed /
# project_writes_allowed) live in /shared/project_window.py so the api AND the
# workers (auto-submit timer) agree. Here we add the api-side ENFORCEMENT
# wrappers: they apply the editor-exemption (anyone who can EDIT the project —
# superadmin / creator / ORG_ADMIN / CONTRIBUTOR — is exempt, so a teacher can
# set up before and review/re-grade after) and raise HTTPException. This
# generalizes the is_archived annotator read-only carve-out to a time window,
# adding a pre-open "listed-but-no-data" phase.


def _window_403(project, state: str) -> HTTPException:
    """Build the 403 raised when a non-editor hits a closed/pre-open window."""
    start = getattr(project, "window_start_at", None)
    end = getattr(project, "window_end_at", None)
    message = (
        "This project is not open yet."
        if state == "upcoming"
        else "This project is closed for changes."
    )
    return HTTPException(
        status_code=403,
        detail={
            "code": f"project_window_{state}",
            "message": message,
            "window_start_at": start.isoformat() if start is not None else None,
            "window_end_at": end.isoformat() if end is not None else None,
        },
    )


# ── Exam not open yet (extension seam) ──────────────────────────────────────
# An overlay can keep an exam closed for its participants until it is ready to
# be taken, e.g. until every task has a checked grading sheet: the optional
# worker attribute ``<package>.workers.get_exam_open_block_fn`` returns
# ``fn(db, *, project, user_id[, task_id]) -> None | dict | str``. A dict
# carries at least ``reason`` (``"rubric_missing"``). Only data reads ask it
# (via the read guards below and the ``/api/data`` scope); writes are never
# refused for it, so an answer already being written is not lost. Editors,
# superadmins and the attempted tier pass, like for the window; a caller that
# scopes to own submissions may opt in to demoting any other caller with an
# own submission to the attempted tier (``allow_attempted``). Community
# edition: no package has the attribute, nothing is ever blocked.
#
# Readiness per task (core 2.130): a project with own task windows can hold
# several exams, one per task, and each is judged on its own. A hook that
# takes the keyword ``task_id`` is asked for one task there; without it the
# hook answers for the whole project, and a project-wide None means every
# task is ready (the guards ask that first, so a ready exam costs one call).
# A hook without the keyword is never handed it and keeps the project-wide
# rule. Projects without own task windows always use the project-wide rule.

EXAM_NOT_READY_CODE = "exam_not_ready"


def exam_open_block(
    db: Session, user, project, *, task_id: Optional[str] = None
) -> Optional[dict]:
    """Why ``project`` is not open for ``user`` yet, else None (sync).

    Asks every package's hook in ``BENGER_EXTENSIONS`` order, each in a
    savepoint; the first block wins. A failing hook is logged and counts as
    "not blocked": a broken readiness check must not lock a running exam.

    ``task_id`` asks for that one task: it reaches the hooks that take the
    keyword, the others answer for the whole project.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs("get_exam_open_block_fn"):
        try:
            block_fn = getter()
            if block_fn is None:
                continue
            kwargs = {
                "project": project,
                "user_id": str(user.id) if user is not None else None,
            }
            if task_id is not None and extension_registry.accepts_keyword(
                block_fn, "task_id"
            ):
                kwargs["task_id"] = str(task_id)
            with db.begin_nested():
                block = block_fn(db, **kwargs)
        except Exception:
            logger.exception(
                "exam open block hook of %s failed for project %s; treating it as open",
                package,
                getattr(project, "id", None),
            )
            continue
        if not block:
            continue
        if isinstance(block, dict):
            out = dict(block)
            out["reason"] = str(out.get("reason") or out.get("code") or "not_ready")
            return out
        return {"reason": str(block)}
    return None


def _has_exam_open_hooks() -> bool:
    import extension_registry

    return bool(extension_registry.worker_attrs("get_exam_open_block_fn"))


async def exam_open_block_async(
    db: AsyncSession, user, project, *, task_id: Optional[str] = None
) -> Optional[dict]:
    """Async twin of :func:`exam_open_block` (the hooks are sync)."""
    if not _has_exam_open_hooks():
        return None
    return await db.run_sync(
        lambda sync_db: exam_open_block(sync_db, user, project, task_id=task_id)
    )


def _hooks_judge_tasks() -> bool:
    """Whether a readiness hook takes ``task_id`` (judges one task)."""
    import extension_registry

    for package, getter in extension_registry.worker_attrs("get_exam_open_block_fn"):
        try:
            block_fn = getter()
        except Exception:
            logger.exception("exam open block hook of %s failed to load", package)
            continue
        if block_fn is not None and extension_registry.accepts_keyword(
            block_fn, "task_id"
        ):
            return True
    return False


def _task_open_block(db: Session, user, project, task_id) -> Optional[dict]:
    """:func:`exam_open_block` for one task of ``project``: the project-wide
    answer first (None opens every task), then, in a project with own task
    windows, the task's own answer."""
    block = exam_open_block(db, user, project)
    if block is None or not _hooks_judge_tasks():
        return block
    if not project_has_task_windows(db, project):
        return block
    return exam_open_block(db, user, project, task_id=task_id)


async def _task_open_block_async(
    db: AsyncSession, user, project, task_id
) -> Optional[dict]:
    if not _has_exam_open_hooks():
        return None
    return await db.run_sync(
        lambda sync_db: _task_open_block(sync_db, user, project, task_id)
    )


def _closed_task_blocks(db: Session, user, project, task_ids) -> Dict[str, dict]:
    """``{task id: block}`` of the ``task_ids`` a hook keeps closed, in order."""
    closed: Dict[str, dict] = {}
    for task_id in task_ids:
        block = exam_open_block(db, user, project, task_id=task_id)
        if block is not None:
            closed[str(task_id)] = block
    return closed


def _build_select_readable_task_ids(project_id: str):
    return (
        select(Task.id)
        .where(Task.project_id == project_id, task_readable_sql())
        .order_by(Task.inner_id, Task.id)
    )


def readable_tasks_open_block(
    db: Session, user, project
) -> Tuple[Optional[dict], frozenset]:
    """The readiness of the tasks of ``project`` readable now, for a project
    with own task windows (sync): ``(block, closed_task_ids)``.

    ``block`` is None while at least one readable task is ready, else the
    block to answer with. ``closed_task_ids`` are the readable tasks a hook
    that judges tasks keeps closed; a collection leaves them out. Without
    such a hook the project-wide answer decides for every task and the set
    is empty.
    """
    block = exam_open_block(db, user, project)
    if block is None or not _hooks_judge_tasks():
        return block, frozenset()
    readable = [
        str(tid)
        for tid in db.execute(_build_select_readable_task_ids(project.id)).scalars()
    ]
    closed = _closed_task_blocks(db, user, project, readable)
    if len(closed) < len(readable):
        return None, frozenset(closed)
    return next(iter(closed.values()), block), frozenset(closed)


async def readable_tasks_open_block_async(
    db: AsyncSession, user, project
) -> Tuple[Optional[dict], frozenset]:
    """Async twin of :func:`readable_tasks_open_block`."""
    if not _has_exam_open_hooks():
        return None, frozenset()
    return await db.run_sync(
        lambda sync_db: readable_tasks_open_block(sync_db, user, project)
    )


def _covered_tasks_open_block(db: Session, user, project, task_ids) -> Optional[dict]:
    """The block for an export of ``task_ids`` (every task for None) of a
    project with own task windows: the first covered task a hook keeps
    closed, or the project-wide answer for the whole project."""
    block = exam_open_block(db, user, project)
    if block is None or task_ids is None or not _hooks_judge_tasks():
        return block
    return next(iter(_closed_task_blocks(db, user, project, task_ids).values()), None)


async def _covered_tasks_open_block_async(
    db: AsyncSession, user, project, task_ids
) -> Optional[dict]:
    if not _has_exam_open_hooks():
        return None
    return await db.run_sync(
        lambda sync_db: _covered_tasks_open_block(sync_db, user, project, task_ids)
    )


def _exam_not_ready_403(project, block: dict) -> HTTPException:
    """403 for a participant read of an exam that is not open yet."""
    return HTTPException(
        status_code=403,
        detail={
            "code": EXAM_NOT_READY_CODE,
            "reason": block.get("reason"),
            "message": "This exam is not open yet.",
            "project_id": str(project.id),
        },
    )


def enforce_project_read_window(
    db: Session,
    user,
    project,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """Sync: raise 403 if the pre-open window hides task data from a non-editor.

    No-op when there's no window, when the window is open/closed (reads stay
    allowed then — closed is "viewable but immutable"), or when the user can
    edit the project. Call at the DATA-serving read endpoints only — never the
    project LIST query, so pre-open projects stay listed.

    After the window, an overlay may still keep the exam closed
    (:func:`exam_open_block`): 403 ``{code: "exam_not_ready", reason}``, with
    the same exemptions.

    ``tier``: the caller's already-resolved access tier, if it has one. The
    attempted tier is never window-gated (its whole point is reading an own
    submission after the fact). When no tier is passed the predicate is
    re-checked here, so older call sites stay correct without threading it.

    The readiness block refuses every non-editor, an own submission
    included, unless the caller passes ``allow_attempted=True``: then a
    non-editor with an own submission is demoted to the attempted tier
    instead, whatever tier was passed. Only callers that narrow what they
    serve to the caller's own submissions for the attempted tier may opt in.

    Returns the tier the caller must apply from here on: ``tier`` itself, or
    ``TIER_ATTEMPTED`` after such a demotion.
    """
    if tier == TIER_ATTEMPTED:
        return tier
    if project_reads_allowed(project):
        # The readiness hook decides first: it is cheap for projects it does
        # not gate, while the exemptions below cost queries.
        block = exam_open_block(db, user, project)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _window_403(project, "upcoming")
    if getattr(user, "is_superadmin", False) or check_user_can_edit_project(
        db, user, project.id
    ):
        return tier
    if block is not None:
        if allow_attempted and user_attempted_project(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    if tier is None and user_attempted_project(db, user.id, project.id):
        return tier
    raise refusal


async def enforce_project_read_window_async(
    db: AsyncSession,
    user,
    project,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """Async twin of :func:`enforce_project_read_window`."""
    if tier == TIER_ATTEMPTED:
        return tier
    if project_reads_allowed(project):
        block = await exam_open_block_async(db, user, project)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _window_403(project, "upcoming")
    if getattr(user, "is_superadmin", False) or await check_user_can_edit_project_async(
        db, user, project.id
    ):
        return tier
    if block is not None:
        if allow_attempted and await user_attempted_project_async(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    if tier is None and await user_attempted_project_async(db, user.id, project.id):
        return tier
    raise refusal


def enforce_project_write_window(db: Session, user, project) -> None:
    """Sync: raise 403 if the window (pre-open OR closed) forbids a non-editor's write.

    No-op when there's no window, when the window is open, or when the user can
    edit the project. Call at every annotate / generate / evaluate write
    choke-point (including the auto-submit workers).
    """
    if project_writes_allowed(project):
        return
    if getattr(user, "is_superadmin", False) or check_user_can_edit_project(
        db, user, project.id
    ):
        return
    raise _window_403(project, project_window_state(project))


async def enforce_project_write_window_async(db: AsyncSession, user, project) -> None:
    """Async twin of :func:`enforce_project_write_window`."""
    if project_writes_allowed(project):
        return
    if getattr(user, "is_superadmin", False) or await check_user_can_edit_project_async(
        db, user, project.id
    ):
        return
    raise _window_403(project, project_window_state(project))


# ── Per-task windows (migration 193) ─────────────────────────────────────────
# A task with ``window_mode = 'own'`` replaces the project's window by its own
# (/shared/project_window.py). The guards below apply the effective window of
# one task, or of the tasks an endpoint serves, with the same exemptions as
# the project guards above:
#
# - one task (``enforce_task_read_window`` / ``enforce_task_write_window``):
#   every endpoint that serves or writes a single task. The attempted
#   exemption is per task: an own submission keeps only that task readable.
# - several tasks (``enforce_tasks_read_window``): the collection endpoints
#   pass while at least one task is readable (an upcoming project window does
#   not lock out a task whose own window is open) and narrow their query with
#   ``task_window_filter[_async]``.
# - bulk operations (``enforce_tasks_write_window``,
#   ``enforce_tasks_all_readable``): all or nothing over the tasks touched.
#
# A project none of whose tasks has an own window behaves exactly as before:
# every guard falls back to the project guard and no filter is added. The
# project guards themselves keep their strict project meaning, so overlay
# endpoints that still call them refuse rather than leak.


def _build_select_own_window_task(project_id: str):
    return (
        select(Task.id)
        .where(Task.project_id == project_id, Task.window_mode.isnot(None))
        .limit(1)
    )


def project_has_task_windows(db: Session, project) -> bool:
    """Whether a task of ``project`` replaces the project's window by its own."""
    return db.execute(_build_select_own_window_task(project.id)).first() is not None


async def project_has_task_windows_async(db: AsyncSession, project) -> bool:
    """Async twin of :func:`project_has_task_windows`."""
    return (await db.execute(_build_select_own_window_task(project.id))).first() is not None


def _task_window_403(project, task, state: str) -> HTTPException:
    """The 403 for a task whose effective window refuses a non-editor.

    An inherited window answers exactly as the project guard does
    (``project_window_<state>``); a task's own window answers
    ``task_window_<state>`` with the task id and its bounds.
    """
    start, end, source = effective_window(project, task)
    if source == "project":
        return _window_403(project, state)
    return HTTPException(
        status_code=403,
        detail={
            "code": f"task_window_{state}",
            "message": (
                "This task is not open yet."
                if state == "upcoming"
                else "This task is closed for changes."
            ),
            "task_id": str(task.id),
            "window_start_at": start.isoformat() if start is not None else None,
            "window_end_at": end.isoformat() if end is not None else None,
        },
    )


def _is_window_editor(db: Session, user, project) -> bool:
    return bool(getattr(user, "is_superadmin", False)) or check_user_can_edit_project(
        db, user, project.id
    )


async def _is_window_editor_async(db: AsyncSession, user, project) -> bool:
    return bool(
        getattr(user, "is_superadmin", False)
    ) or await check_user_can_edit_project_async(db, user, project.id)


def enforce_task_read_window(
    db: Session,
    user,
    project,
    task,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """:func:`enforce_project_read_window` for one task's effective window.

    The window exemption for an own submission is per task: any non-editor
    keeps reading a task they hold an own submission on, and a user who
    handed in one exam of a project does not read another before it opens.
    The readiness hook (``exam_open_block``) answers for this task when the
    project has own task windows and the hook takes ``task_id``, else for
    the whole project; the attempted demotion stays project-wide.
    """
    if tier == TIER_ATTEMPTED:
        return tier
    if task_reads_allowed(project, task):
        block = _task_open_block(db, user, project, task.id)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _task_window_403(project, task, "upcoming")
    if _is_window_editor(db, user, project):
        return tier
    if block is not None:
        if allow_attempted and user_attempted_project(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    # An own submission keeps that one task readable whatever the tier (the
    # collection filter lists it too); writing stays with the write guard.
    if user_attempted_task(db, user.id, task.id):
        return tier
    raise refusal


async def enforce_task_read_window_async(
    db: AsyncSession,
    user,
    project,
    task,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """Async twin of :func:`enforce_task_read_window`."""
    if tier == TIER_ATTEMPTED:
        return tier
    if task_reads_allowed(project, task):
        block = await _task_open_block_async(db, user, project, task.id)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _task_window_403(project, task, "upcoming")
    if await _is_window_editor_async(db, user, project):
        return tier
    if block is not None:
        if allow_attempted and await user_attempted_project_async(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    if await user_attempted_task_async(db, user.id, task.id):
        return tier
    raise refusal


def enforce_task_write_window(
    db: Session, user, project, task, *, allow_late=None
) -> None:
    """:func:`enforce_project_write_window` for one task's effective window.

    ``allow_late`` (core 2.135): a callable asked only when the window has
    closed (never while it is upcoming) and the caller is no window editor;
    True lets the write through (the late hand-in of a submit, see
    ``extensions.allows_late_submission``).
    """
    if task_writes_allowed(project, task):
        return
    if _is_window_editor(db, user, project):
        return
    state = task_window_state(project, task)
    if state == "closed" and allow_late is not None and allow_late():
        return
    raise _task_window_403(project, task, state)


async def enforce_task_write_window_async(db: AsyncSession, user, project, task) -> None:
    """Async twin of :func:`enforce_task_write_window`."""
    if task_writes_allowed(project, task):
        return
    if await _is_window_editor_async(db, user, project):
        return
    raise _task_window_403(project, task, task_window_state(project, task))


def _build_select_readable_task(project_id: str):
    return (
        select(Task.id)
        .where(Task.project_id == project_id, task_readable_sql())
        .limit(1)
    )


def _build_select_first_opening(project_id: str):
    return select(func.min(task_effective_start_sql())).where(Task.project_id == project_id)


def _tasks_upcoming_403(project, first_opening) -> HTTPException:
    """403 for a collection none of whose tasks is readable yet: the project
    code, with the moment the first task opens."""
    end = getattr(project, "window_end_at", None)
    return HTTPException(
        status_code=403,
        detail={
            "code": "project_window_upcoming",
            "message": "This project is not open yet.",
            "window_start_at": first_opening.isoformat() if first_opening else None,
            "window_end_at": end.isoformat() if end is not None else None,
        },
    )


async def enforce_project_opened_async(db: AsyncSession, user, project) -> None:
    """403 ``project_window_upcoming`` for a caller to whom nothing of
    ``project`` opens yet: the rule of a locked list row. No task is
    readable now, the caller cannot edit the project and holds no own
    submission on it. ``window_start_at`` is when the first task opens.
    """
    if getattr(user, "is_superadmin", False):
        return
    if await get_started_project_ids_async(db, [project.id]):
        return
    if await check_user_can_edit_project_async(db, user, str(project.id)):
        return
    if await user_attempted_project_async(db, user.id, project.id):
        return
    openings = await get_first_openings_async(db, [project])
    raise _tasks_upcoming_403(project, openings.get(str(project.id)))


def enforce_tasks_read_window(
    db: Session,
    user,
    project,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """:func:`enforce_project_read_window` for an endpoint that serves several
    tasks of ``project``: it passes while at least one task is readable, so
    an upcoming project window does not lock out a task whose own window is
    open, and while one readable task is ready
    (:func:`readable_tasks_open_block`). The caller narrows its query with
    :func:`task_window_filter`. Without own task windows this is the project
    guard.
    """
    if tier == TIER_ATTEMPTED:
        return tier
    if not project_has_task_windows(db, project):
        return enforce_project_read_window(
            db, user, project, tier, allow_attempted=allow_attempted
        )
    if db.execute(_build_select_readable_task(project.id)).first() is not None:
        block, _closed = readable_tasks_open_block(db, user, project)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _tasks_upcoming_403(
            project, db.execute(_build_select_first_opening(project.id)).scalar()
        )
    if _is_window_editor(db, user, project):
        return tier
    if block is not None:
        if allow_attempted and user_attempted_project(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    if tier is None and user_attempted_project(db, user.id, project.id):
        return tier
    raise refusal


async def enforce_tasks_read_window_async(
    db: AsyncSession,
    user,
    project,
    tier: Optional[str] = None,
    *,
    allow_attempted: bool = False,
) -> Optional[str]:
    """Async twin of :func:`enforce_tasks_read_window`."""
    if tier == TIER_ATTEMPTED:
        return tier
    if not await project_has_task_windows_async(db, project):
        return await enforce_project_read_window_async(
            db, user, project, tier, allow_attempted=allow_attempted
        )
    if (await db.execute(_build_select_readable_task(project.id))).first() is not None:
        block, _closed = await readable_tasks_open_block_async(db, user, project)
        if block is None:
            return tier
        refusal = _exam_not_ready_403(project, block)
    else:
        block = None
        refusal = _tasks_upcoming_403(
            project, (await db.execute(_build_select_first_opening(project.id))).scalar()
        )
    if await _is_window_editor_async(db, user, project):
        return tier
    if block is not None:
        if allow_attempted and await user_attempted_project_async(db, user.id, project.id):
            return TIER_ATTEMPTED
        raise refusal
    if tier is None and await user_attempted_project_async(db, user.id, project.id):
        return tier
    raise refusal


def task_window_clause(user_id, *, write: bool = False, closed_task_ids=()):
    """SQL condition over ``Task``: the tasks whose effective window serves
    a non-editor now. Reads: readable tasks plus the user's own submissions
    (the per-task attempted exemption). Writes: writable tasks only.
    ``closed_task_ids``: tasks the readiness hook keeps closed
    (:func:`readable_tasks_open_block`), left out unless own submissions."""
    allowed = task_writable_sql() if write else task_readable_sql()
    if closed_task_ids:
        allowed = and_(allowed, Task.id.notin_(sorted(closed_task_ids)))
    if write:
        return allowed
    return or_(allowed, own_active_annotation_exists(user_id))


def task_window_filter(db: Session, user, project, *, write: bool = False):
    """The :func:`task_window_clause` a collection endpoint adds for ``user``,
    or None when nothing needs filtering: an editor, or a project without own
    task windows (the project guard already decided for every task). It
    leaves out the readable tasks the readiness hook keeps closed."""
    if not project_has_task_windows(db, project):
        return None
    if _is_window_editor(db, user, project):
        return None
    _block, closed = readable_tasks_open_block(db, user, project)
    return task_window_clause(user.id, write=write, closed_task_ids=closed)


async def task_window_filter_async(db: AsyncSession, user, project, *, write: bool = False):
    """Async twin of :func:`task_window_filter`."""
    if not await project_has_task_windows_async(db, project):
        return None
    if await _is_window_editor_async(db, user, project):
        return None
    _block, closed = await readable_tasks_open_block_async(db, user, project)
    return task_window_clause(user.id, write=write, closed_task_ids=closed)


def task_content_clause(db: Session, user, project):
    """SQL condition over ``Task``: the tasks whose content ``user`` may read
    now, or None for all of them. Unlike :func:`task_window_filter` it also
    covers a project-wide window that has not opened (then only the user's
    own submissions), for endpoints that list tasks without a read guard but
    let the caller match their content (the my-tasks search)."""
    if _is_window_editor(db, user, project):
        return None
    if project_has_task_windows(db, project):
        _block, closed = readable_tasks_open_block(db, user, project)
        return task_window_clause(user.id, closed_task_ids=closed)
    if project_reads_allowed(project):
        return None
    return own_active_annotation_exists(user.id)


def _build_select_blocking_tasks(project_id: str, task_ids, *, write: bool):
    """The tasks among ``task_ids`` (all of the project for None) whose
    effective window refuses a non-editor's read (or write)."""
    allowed = task_writable_sql() if write else task_readable_sql()
    stmt = select(Task).where(Task.project_id == project_id, ~allowed)
    if task_ids is not None:
        stmt = stmt.where(Task.id.in_(list(task_ids)))
    return stmt.order_by(Task.inner_id, Task.id).limit(1)


def _blocking_refusal(project, task, *, write: bool) -> Optional[HTTPException]:
    state = task_window_state(project, task)
    if write and state in ("upcoming", "closed"):
        return _task_window_403(project, task, state)
    if not write and state == "upcoming":
        return _task_window_403(project, task, state)
    return None


def enforce_tasks_write_window(db: Session, user, project, task_ids=None) -> None:
    """Bulk writes (generation, evaluation runs) of a non-editor: refused
    when any task they touch (``task_ids``, else every task of the project)
    is not writable now. Without own task windows, the project guard."""
    if not project_has_task_windows(db, project):
        enforce_project_write_window(db, user, project)
        return
    blocking = db.execute(
        _build_select_blocking_tasks(project.id, task_ids, write=True)
    ).scalar_one_or_none()
    refusal = _blocking_refusal(project, blocking, write=True) if blocking else None
    if refusal is None or _is_window_editor(db, user, project):
        return
    raise refusal


async def enforce_tasks_write_window_async(
    db: AsyncSession, user, project, task_ids=None
) -> None:
    """Async twin of :func:`enforce_tasks_write_window`."""
    if not await project_has_task_windows_async(db, project):
        await enforce_project_write_window_async(db, user, project)
        return
    blocking = (
        await db.execute(_build_select_blocking_tasks(project.id, task_ids, write=True))
    ).scalar_one_or_none()
    refusal = _blocking_refusal(project, blocking, write=True) if blocking else None
    if refusal is None or await _is_window_editor_async(db, user, project):
        return
    raise refusal


def enforce_tasks_all_readable(db: Session, user, project, task_ids=None) -> None:
    """Exports of a non-editor: refused when any task they cover
    (``task_ids``, else every task of the project) is still hidden, or when
    the readiness hook (``exam_open_block``) keeps one of them (for a hook
    that judges tasks) or the exam closed. Without own task windows, the
    project read guard."""
    if not project_has_task_windows(db, project):
        enforce_project_read_window(db, user, project)
        return
    blocking = db.execute(
        _build_select_blocking_tasks(project.id, task_ids, write=False)
    ).scalar_one_or_none()
    if blocking:
        refusal = _blocking_refusal(project, blocking, write=False)
    else:
        block = _covered_tasks_open_block(db, user, project, task_ids)
        refusal = _exam_not_ready_403(project, block) if block is not None else None
    if refusal is None or _is_window_editor(db, user, project):
        return
    raise refusal


async def enforce_tasks_all_readable_async(
    db: AsyncSession, user, project, task_ids=None
) -> None:
    """Async twin of :func:`enforce_tasks_all_readable`."""
    if not await project_has_task_windows_async(db, project):
        await enforce_project_read_window_async(db, user, project)
        return
    blocking = (
        await db.execute(_build_select_blocking_tasks(project.id, task_ids, write=False))
    ).scalar_one_or_none()
    if blocking:
        refusal = _blocking_refusal(project, blocking, write=False)
    else:
        block = await _covered_tasks_open_block_async(db, user, project, task_ids)
        refusal = _exam_not_ready_403(project, block) if block is not None else None
    if refusal is None or await _is_window_editor_async(db, user, project):
        return
    raise refusal


# ── Safe Exam Browser ────────────────────────────────────────────────────────
# A project with ``seb_required`` only serves exam content to, and accepts exam
# writes from, non-editors whose request carries an accepted SEB proof (see
# /shared/seb.py). Same exemptions as the window guards: anyone who can EDIT
# the project (so organizers set up and review in a normal browser), and the
# read-only attempted access to an own submission (grades and corrections
# stay readable anywhere). Server-side actions (the auto-submit worker) never
# pass through here.


def _seb_403(code: str, project_id: str) -> HTTPException:
    """403 for the SEB gate. ``project_id`` lets the page tell which exam
    refused when it shows more than one."""
    message = (
        "This exam must be opened in an approved Safe Exam Browser version."
        if code == seb.CODE_SEB_VERSION_NOT_ALLOWED
        else "This exam must be opened in Safe Exam Browser."
    )
    return HTTPException(
        status_code=403,
        detail={"code": code, "message": message, "project_id": project_id},
    )


def _seb_result(request, project) -> "seb.SebCheck":
    return seb.verify_seb_request(
        request.headers,
        request.url.path,
        request.url.query,
        project.seb_config,
        seb.exam_page_paths(str(project.id)),
    )


def seb_request_allowed(
    db: Session, user, project, request, *, tier: Optional[str] = None
) -> bool:
    """Sync: whether this request may see the project's unsubmitted tasks.

    True when the project does not require SEB, for editors, and when the
    request carries a valid SEB proof. List endpoints use it to narrow to the
    caller's own submitted tasks instead of refusing (see :func:`enforce_seb`
    for single-task reads and writes).
    """
    if project is None or not getattr(project, "seb_required", False):
        return True
    if tier == TIER_ATTEMPTED:
        return False
    if getattr(user, "is_superadmin", False) or check_user_can_edit_project(
        db, user, project.id
    ):
        return True
    return _seb_result(request, project).ok


async def seb_request_allowed_async(
    db: AsyncSession, user, project, request, *, tier: Optional[str] = None
) -> bool:
    """Async twin of :func:`seb_request_allowed`."""
    if project is None or not getattr(project, "seb_required", False):
        return True
    if tier == TIER_ATTEMPTED:
        return False
    if getattr(user, "is_superadmin", False) or await check_user_can_edit_project_async(
        db, user, project.id
    ):
        return True
    return _seb_result(request, project).ok


def can_read_all_task_content(db: Session, user, project) -> bool:
    """Sync: whether ``user`` may see every task's content at once.

    For whole-project views (bulk exports, generation and evaluation results
    with reference answers and other people's work). Contributors may: the
    project's editors and public CONTRIBUTOR visitors. Plain members and exam
    participants may not, since that would bypass blinding, access windows and
    the SEB gate. A Safe Exam Browser exam narrows this to its editors.
    """
    if project is None:
        return False
    if getattr(project, "seb_required", False):
        return check_user_can_edit_project(db, user, project.id)
    return check_project_write_access(db, user, project.id)


async def can_read_all_task_content_async(db: AsyncSession, user, project) -> bool:
    """Async twin of :func:`can_read_all_task_content`."""
    if project is None:
        return False
    if getattr(project, "seb_required", False):
        return await check_user_can_edit_project_async(db, user, project.id)
    return await check_project_write_access_async(db, user, project.id)


def can_export_project_data(db: Session, user, project) -> bool:
    """Sync: whether ``user`` may export the project's data in bulk.

    The data exports carry the full task payload (the model solution
    included) and every participant's work. They are no step of grading
    (graders read and grade every submission in the grading views, which
    contributors keep), so exporting administers the project
    (:func:`check_user_can_administer_project`).
    """
    if project is None:
        return False
    return check_user_can_administer_project(db, user, str(project.id))


async def can_export_project_data_async(db: AsyncSession, user, project) -> bool:
    """Async twin of :func:`can_export_project_data`."""
    if project is None:
        return False
    return await check_user_can_administer_project_async(db, user, str(project.id))


def enforce_seb(
    db: Session,
    user,
    project,
    request,
    *,
    tier: Optional[str] = None,
    read_task_id: Optional[str] = None,
) -> None:
    """Sync: raise 403 unless the request may touch this SEB exam.

    No-op when the project does not require SEB, for editors, and for the
    attempted tier unless it reads a task it never submitted. ``read_task_id`` marks a
    read of one task's content: a task the user already submitted stays
    readable outside SEB, so results and corrections open anywhere. Writes
    pass ``None`` and are always checked. Lists of tasks use
    :func:`seb_request_allowed` and narrow instead.
    """
    if project is None or not getattr(project, "seb_required", False):
        return
    # The attempted tier is read-only; a task read still needs an own
    # submission on that task (leaving and rejoining must not unlock others).
    if tier == TIER_ATTEMPTED and read_task_id is None:
        return
    if getattr(user, "is_superadmin", False) or check_user_can_edit_project(
        db, user, project.id
    ):
        return
    if read_task_id is not None and user_attempted_task(db, user.id, read_task_id):
        return
    result = _seb_result(request, project)
    if not result.ok:
        raise _seb_403(result.code, str(project.id))


async def enforce_seb_async(
    db: AsyncSession,
    user,
    project,
    request,
    *,
    tier: Optional[str] = None,
    read_task_id: Optional[str] = None,
) -> None:
    """Async twin of :func:`enforce_seb`."""
    if project is None or not getattr(project, "seb_required", False):
        return
    if tier == TIER_ATTEMPTED and read_task_id is None:
        return
    if getattr(user, "is_superadmin", False) or await check_user_can_edit_project_async(
        db, user, project.id
    ):
        return
    if read_task_id is not None and await user_attempted_task_async(
        db, user.id, read_task_id
    ):
        return
    result = _seb_result(request, project)
    if not result.ok:
        raise _seb_403(result.code, str(project.id))
