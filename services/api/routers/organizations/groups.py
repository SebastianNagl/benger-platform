"""Organization group management (org → group → user layer).

Groups partition project visibility and provider API keys inside an org
(see ``services/shared/org_groups.py`` for the eligibility rule). This
module owns the generic CRUD + membership surface:

- Group CRUD is org-admin territory (``can_manage_organization``).
- Group MEMBER management (adding, removing, setting the per-group
  ``role``, up to ORG_ADMIN = group Admin) extends to the group's own
  admins (``org_groups.build_select_admin_group_ids``: group role
  ORG_ADMIN, active group, active org membership) via ``can_manage_group``.
  Org roles stay untouchable for group admins.
- Any active org member may list the org's groups (names are needed for
  pickers); per-group member lists stay behind ``can_manage_group``.

Handlers run on the async lane (new-code default) with inline async gates,
following the ``org_api_keys.py`` pattern; the sync ``can_manage_group``
helper lives beside ``can_manage_organization`` in ``_common`` for sync
callers. Schemas stay endpoint-local (``org_api_keys.py`` precedent).
"""

import logging
from datetime import datetime, timezone
from typing import List, Optional
from uuid import uuid4

from fastapi import Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from auth_module import require_user
from auth_module.dependencies import is_org_admin_async, require_org_admin_async
from auth_module.models import User as AuthUser
from database import get_async_db
from models import (
    OrganizationApiKey,
    OrganizationGroup,
    OrganizationGroupMembership,
    OrganizationMembership,
    OrganizationRole,
)
from org_groups import build_select_admin_group_ids
from project_models import ProjectOrganization
from services.member_privacy import (
    apply_real_name_switches,
    name_admin_org_ids,
    org_name_mask,
    reveal_group_accounts,
)

from ._common import router

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class GroupCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None


class GroupUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    is_active: Optional[bool] = None


class GroupResponse(BaseModel):
    id: str
    organization_id: str
    name: str
    description: Optional[str] = None
    is_active: bool
    created_at: datetime
    updated_at: Optional[datetime] = None
    member_count: Optional[int] = None
    is_member: bool = False
    # The caller's own group role (None when not a member of the group).
    my_role: Optional[OrganizationRole] = None
    # The group's own jurisdiction override; None = follows the org.
    jurisdiction: Optional[str] = None
    # The group's real-name switch (shared/real_name_access.py).
    admins_see_real_names: bool = False

    class Config:
        from_attributes = True


class GroupJurisdictionUpdate(BaseModel):
    # None clears the override (the group follows its organization again).
    jurisdiction: Optional[str] = None


class GroupMemberUpsert(BaseModel):
    user_id: str
    role: OrganizationRole = OrganizationRole.ANNOTATOR


class GroupMemberUpdate(BaseModel):
    role: OrganizationRole


class GroupMemberResponse(BaseModel):
    id: str
    group_id: str
    user_id: str
    role: OrganizationRole
    created_at: datetime
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    org_role: Optional[OrganizationRole] = None
    # The account came from, or is linked to, an LMS connection.
    is_lms_account: bool = False
    # The viewer sees the pseudonym, without email (owner decision D8).
    is_pseudonymized: bool = False
    # The real name is shown only because a real-name switch is on.
    real_name_via_admin_setting: bool = False

    class Config:
        from_attributes = True


# ---------------------------------------------------------------------------
# Gates (async inline copies — org_api_keys.py pattern)
# ---------------------------------------------------------------------------


def _human_group_member():
    """Group members that are people, not access-key service accounts."""
    from models import User as DBUser

    return OrganizationGroupMembership.user_id.not_in(
        select(DBUser.id).where(DBUser.is_service_account.is_(True))
    )


async def _get_membership(
    db: AsyncSession, user_id: str, org_id: str
) -> Optional[OrganizationMembership]:
    result = await db.execute(
        select(OrganizationMembership).where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id == org_id,
            OrganizationMembership.is_active == True,  # noqa: E712
        )
    )
    return result.scalar_one_or_none()


async def _require_org_member(user: AuthUser, org_id: str, db: AsyncSession):
    if user.is_superadmin:
        return
    if await _get_membership(db, user.id, org_id) is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this organization",
        )


async def _require_org_admin(user: AuthUser, org_id: str, db: AsyncSession):
    """Superadmin or active ORG_ADMIN (``require_org_admin_async``)."""
    await require_org_admin_async(db, user, org_id)


async def _load_group_or_404(
    db: AsyncSession, org_id: str, group_id: str
) -> OrganizationGroup:
    result = await db.execute(
        select(OrganizationGroup).where(
            OrganizationGroup.id == group_id,
            OrganizationGroup.organization_id == org_id,
        )
    )
    group = result.scalar_one_or_none()
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Group not found"
        )
    return group


async def _require_can_manage_group(
    user: AuthUser, org_id: str, group_id: str, db: AsyncSession
):
    """Superadmin ∨ org ORG_ADMIN ∨ that group's admin (async; group admin
    per ``org_groups.build_select_admin_group_ids``)."""
    if await is_org_admin_async(db, user, org_id):
        return
    result = await db.execute(
        build_select_admin_group_ids(str(user.id), org_id).where(
            OrganizationGroupMembership.group_id == group_id
        )
    )
    if result.first() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to manage this group",
        )


# ---------------------------------------------------------------------------
# Group CRUD
# ---------------------------------------------------------------------------


@router.get("/{organization_id}/groups", response_model=List[GroupResponse])
async def list_organization_groups(
    organization_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List an org's groups. Any active member (names feed the pickers);
    member counts are included for CONTRIBUTOR+ callers only."""
    await _require_org_member(current_user, organization_id, db)
    membership = await _get_membership(db, current_user.id, organization_id)
    include_counts = current_user.is_superadmin or (
        membership is not None and membership.role != OrganizationRole.ANNOTATOR
    )

    groups = (
        (
            await db.execute(
                select(OrganizationGroup)
                .where(OrganizationGroup.organization_id == organization_id)
                .order_by(OrganizationGroup.created_at)
            )
        )
        .scalars()
        .all()
    )

    counts: dict = {}
    if include_counts and groups:
        count_rows = await db.execute(
            select(
                OrganizationGroupMembership.group_id,
                func.count(OrganizationGroupMembership.id),
            )
            .where(
                OrganizationGroupMembership.group_id.in_([g.id for g in groups]),
                _human_group_member(),
            )
            .group_by(OrganizationGroupMembership.group_id)
        )
        counts = {gid: n for gid, n in count_rows.all()}

    own_rows = await db.execute(
        select(
            OrganizationGroupMembership.group_id,
            OrganizationGroupMembership.role,
        ).where(
            OrganizationGroupMembership.user_id == current_user.id,
            OrganizationGroupMembership.group_id.in_([g.id for g in groups])
            if groups
            else False,
        )
    )
    own = {gid: role for gid, role in own_rows.all()}

    return [
        GroupResponse(
            id=g.id,
            organization_id=g.organization_id,
            name=g.name,
            description=g.description,
            is_active=g.is_active,
            created_at=g.created_at,
            updated_at=g.updated_at,
            member_count=counts.get(g.id, 0) if include_counts else None,
            is_member=g.id in own,
            my_role=own.get(g.id),
            jurisdiction=g.jurisdiction,
            admins_see_real_names=bool(g.admins_see_real_names),
        )
        for g in groups
    ]


@router.post(
    "/{organization_id}/groups",
    response_model=GroupResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_organization_group(
    organization_id: str,
    payload: GroupCreate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a group (org admin / superadmin)."""
    await _require_org_admin(current_user, organization_id, db)

    duplicate = await db.execute(
        select(OrganizationGroup.id).where(
            OrganizationGroup.organization_id == organization_id,
            OrganizationGroup.name == payload.name,
        )
    )
    if duplicate.first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A group with this name already exists in the organization",
        )

    group = OrganizationGroup(
        id=str(uuid4()),
        organization_id=organization_id,
        name=payload.name,
        description=payload.description,
        is_active=True,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    return GroupResponse(
        id=group.id,
        organization_id=group.organization_id,
        name=group.name,
        description=group.description,
        is_active=group.is_active,
        created_at=group.created_at,
        updated_at=group.updated_at,
        member_count=0,
        is_member=False,
        my_role=None,
    )


@router.patch("/{organization_id}/groups/{group_id}", response_model=GroupResponse)
async def update_organization_group(
    organization_id: str,
    group_id: str,
    payload: GroupUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Rename / describe / (de)activate a group (org admin / superadmin).

    Deactivation hides the group from pickers and blocks new attachments;
    it never changes visibility or key scope of existing rows.
    """
    await _require_org_admin(current_user, organization_id, db)
    group = await _load_group_or_404(db, organization_id, group_id)

    if payload.name is not None and payload.name != group.name:
        duplicate = await db.execute(
            select(OrganizationGroup.id).where(
                OrganizationGroup.organization_id == organization_id,
                OrganizationGroup.name == payload.name,
                OrganizationGroup.id != group_id,
            )
        )
        if duplicate.first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A group with this name already exists in the organization",
            )
        group.name = payload.name
    if payload.description is not None:
        group.description = payload.description
    if payload.is_active is not None:
        group.is_active = payload.is_active

    await db.commit()
    await db.refresh(group)
    count = (
        await db.execute(
            select(func.count(OrganizationGroupMembership.id)).where(
                OrganizationGroupMembership.group_id == group_id,
                _human_group_member(),
            )
        )
    ).scalar_one()
    return GroupResponse(
        id=group.id,
        organization_id=group.organization_id,
        name=group.name,
        description=group.description,
        is_active=group.is_active,
        created_at=group.created_at,
        updated_at=group.updated_at,
        member_count=count,
        jurisdiction=group.jurisdiction,
        admins_see_real_names=bool(group.admins_see_real_names),
    )


@router.put("/{organization_id}/groups/{group_id}/jurisdiction")
async def update_organization_group_jurisdiction(
    organization_id: str,
    group_id: str,
    payload: GroupJurisdictionUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Set or clear a group's jurisdiction (org admin, that group's admin or
    superadmin; the ``api-keys/settings`` group-scope precedent). ``None``
    makes the group follow its organization again."""
    from org_jurisdiction import JURISDICTIONS, is_valid_jurisdiction

    if payload.jurisdiction is not None and not is_valid_jurisdiction(
        payload.jurisdiction
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"jurisdiction must be one of {', '.join(JURISDICTIONS)} or null",
        )
    await _require_can_manage_group(current_user, organization_id, group_id, db)
    group = await _load_group_or_404(db, organization_id, group_id)
    group.jurisdiction = payload.jurisdiction
    await db.commit()
    return {"id": group_id, "jurisdiction": payload.jurisdiction}


@router.delete("/{organization_id}/groups/{group_id}")
async def delete_organization_group(
    organization_id: str,
    group_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete a group (org admin / superadmin).

    409 while project attachments, group API keys, LTI (Moodle/ILIAS)
    registrations or open LTI registration invites still reference it —
    detach/delete those first, explicitly. A delete never silently widens
    visibility (project attachments), promotes keys org-wide, or re-scopes an
    LMS integration. An open invite would otherwise lose its group (the FK
    sets NULL) and then create an org-wide connection, active right away.
    Used and expired invites do not block. Group memberships cascade away
    with the group.
    """
    await _require_org_admin(current_user, organization_id, db)
    group = await _load_group_or_404(db, organization_id, group_id)

    from models import LtiPlatformRegistration, LtiRegistrationInvite

    attachment_count = (
        await db.execute(
            select(func.count(ProjectOrganization.id)).where(
                ProjectOrganization.group_id == group_id
            )
        )
    ).scalar_one()
    key_count = (
        await db.execute(
            select(func.count(OrganizationApiKey.id)).where(
                OrganizationApiKey.group_id == group_id
            )
        )
    ).scalar_one()
    lti_count = (
        await db.execute(
            select(func.count(LtiPlatformRegistration.id)).where(
                LtiPlatformRegistration.group_id == group_id
            )
        )
    ).scalar_one()
    invite_count = (
        await db.execute(
            select(func.count(LtiRegistrationInvite.id)).where(
                LtiRegistrationInvite.group_id == group_id,
                LtiRegistrationInvite.used_at.is_(None),
                LtiRegistrationInvite.expires_at > datetime.now(timezone.utc),
            )
        )
    ).scalar_one()
    if attachment_count or key_count or lti_count or invite_count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Group still has {attachment_count} project attachment(s), "
                f"{key_count} API key(s), {lti_count} LMS connection(s), "
                f"and {invite_count} open LTI invite(s). "
                "Reassign the projects and remove the keys first. Move or "
                "delete the LMS connections and revoke the invites in the "
                "organization's learning platform panel (LTI)."
            ),
        )

    # Access keys scoped to the group die with it (FK cascade); revoke them
    # first so their service accounts and memberships are retired too.
    from services.api_key_service import revoke_all_for_group

    await revoke_all_for_group(db, group_id, current_user.id, "group_deleted")
    await db.delete(group)
    await db.commit()
    return {"message": "Group deleted"}


# ---------------------------------------------------------------------------
# Group members
# ---------------------------------------------------------------------------


@router.get(
    "/{organization_id}/groups/{group_id}/members",
    response_model=List[GroupMemberResponse],
)
async def list_group_members(
    organization_id: str,
    group_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List a group's members (org admin / group admin / superadmin).

    Org admins see the real names of the LMS accounts of this org's own
    connections, and so do contributors of an org whose LMS connections
    only superadmins run. A group admin sees those of the org's connections
    scoped to a group they administer (not of every member of their group:
    they may add any org member to it). Everyone else on the list appears
    by pseudonym, without email (superadmins see all names).
    """
    await _load_group_or_404(db, organization_id, group_id)
    await _require_can_manage_group(current_user, organization_id, group_id, db)

    rows = (
        (
            await db.execute(
                select(OrganizationGroupMembership)
                .options(joinedload(OrganizationGroupMembership.user))
                .where(
                    OrganizationGroupMembership.group_id == group_id,
                    _human_group_member(),
                )
                .order_by(OrganizationGroupMembership.created_at)
            )
        )
        .scalars()
        .unique()
        .all()
    )
    org_roles = {
        uid: role
        for uid, role in (
            await db.execute(
                select(
                    OrganizationMembership.user_id, OrganizationMembership.role
                ).where(
                    OrganizationMembership.organization_id == organization_id,
                    OrganizationMembership.user_id.in_([m.user_id for m in rows])
                    if rows
                    else False,
                )
            )
        ).all()
    }
    # Every caller passed the org-admin / group-admin gate above.
    viewer_membership = (
        None
        if current_user.is_superadmin
        else await _get_membership(db, current_user.id, organization_id)
    )
    # Org admins, and contributors of an org whose LMS connections only
    # superadmins run (names only; the gate above decides access).
    name_admin_ids = (
        await name_admin_org_ids(db, [(organization_id, viewer_membership.role)])
        if viewer_membership is not None
        else []
    )
    mask = await org_name_mask(
        db,
        [m.user for m in rows],
        viewer=current_user,
        admin_org_ids=name_admin_ids,
    )
    if mask.masked_ids and not name_admin_ids:
        admin_group_ids = (
            (
                await db.execute(
                    build_select_admin_group_ids(str(current_user.id), organization_id)
                )
            )
            .scalars()
            .all()
        )
        mask = await reveal_group_accounts(
            db, mask, organization_id, admin_group_ids, mask.masked_ids
        )
    mask = await apply_real_name_switches(
        db, mask, current_user, organization_ids=[organization_id]
    )
    return [
        GroupMemberResponse(
            id=m.id,
            group_id=m.group_id,
            user_id=m.user_id,
            role=m.role,
            created_at=m.created_at,
            user_name=mask.label(m.user),
            user_email=mask.email(m.user),
            org_role=org_roles.get(m.user_id),
            is_lms_account=mask.is_lms(m.user_id),
            is_pseudonymized=mask.is_masked(m.user_id),
            real_name_via_admin_setting=mask.by_switch(m.user_id),
        )
        for m in rows
    ]


@router.post(
    "/{organization_id}/groups/{group_id}/members",
    response_model=GroupMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_group_member(
    organization_id: str,
    group_id: str,
    payload: GroupMemberUpsert,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Add an existing org member to the group with a group ``role`` (org
    admin / group admin; a group admin may grant any role up to ORG_ADMIN in
    their group). An existing group member gets the new role."""
    group = await _load_group_or_404(db, organization_id, group_id)
    await _require_can_manage_group(current_user, organization_id, group_id, db)
    if not group.is_active:
        raise HTTPException(status_code=400, detail="Group is not active")

    target_membership = await _get_membership(db, payload.user_id, organization_id)
    if target_membership is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User must be an active member of the organization first",
        )

    existing = (
        await db.execute(
            select(OrganizationGroupMembership).where(
                OrganizationGroupMembership.group_id == group_id,
                OrganizationGroupMembership.user_id == payload.user_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.role = payload.role
        await db.commit()
        await db.refresh(existing)
        member = existing
    else:
        member = OrganizationGroupMembership(
            id=str(uuid4()),
            group_id=group_id,
            user_id=payload.user_id,
            role=payload.role,
        )
        db.add(member)
        await db.commit()
        await db.refresh(member)

    return GroupMemberResponse(
        id=member.id,
        group_id=member.group_id,
        user_id=member.user_id,
        role=member.role,
        created_at=member.created_at,
        org_role=target_membership.role,
    )


@router.patch(
    "/{organization_id}/groups/{group_id}/members/{user_id}",
    response_model=GroupMemberResponse,
)
async def update_group_member(
    organization_id: str,
    group_id: str,
    user_id: str,
    payload: GroupMemberUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Set a member's group role (org admin / group admin). A group admin may
    set any role up to ORG_ADMIN in their group, demoting other group admins
    included; the org role is never touched here."""
    await _load_group_or_404(db, organization_id, group_id)
    await _require_can_manage_group(current_user, organization_id, group_id, db)

    member = (
        await db.execute(
            select(OrganizationGroupMembership).where(
                OrganizationGroupMembership.group_id == group_id,
                OrganizationGroupMembership.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Group member not found"
        )
    member.role = payload.role
    await db.commit()
    await db.refresh(member)
    org_membership = await _get_membership(db, user_id, organization_id)
    return GroupMemberResponse(
        id=member.id,
        group_id=member.group_id,
        user_id=member.user_id,
        role=member.role,
        created_at=member.created_at,
        org_role=org_membership.role if org_membership is not None else None,
    )


@router.delete("/{organization_id}/groups/{group_id}/members/{user_id}")
async def remove_group_member(
    organization_id: str,
    group_id: str,
    user_id: str,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Remove a member from the group (org admin / group admin)."""
    await _load_group_or_404(db, organization_id, group_id)
    await _require_can_manage_group(current_user, organization_id, group_id, db)

    member = (
        await db.execute(
            select(OrganizationGroupMembership).where(
                OrganizationGroupMembership.group_id == group_id,
                OrganizationGroupMembership.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Group member not found"
        )
    await db.delete(member)
    await db.commit()
    return {"message": "Group member removed"}
