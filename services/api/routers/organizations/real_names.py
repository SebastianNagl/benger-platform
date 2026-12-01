"""The real-name switches of an organization and its groups, and their history.

- ``PUT /organizations/{id}/real-names``: the org's switch
  (``organizations.admins_see_real_names``); org admins and superadmins.
- ``PUT /organizations/{id}/groups/{group_id}/real-names``: a group's switch
  (``organization_groups.admins_see_real_names``); the group's admins, the
  org's admins and superadmins.
- ``GET /organizations/{id}/setting-events``: who changed a switch and
  when, newest first; the org's admins and superadmins.

What a switch does is decided in one place, ``shared/real_name_access.py``.
Every change that flips a value writes one ``organization_setting_events``
row in the same transaction; a request that keeps the value writes none.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import require_user
from auth_module.dependencies import require_org_admin_async
from auth_module.models import User as AuthUser
from database import get_async_db
from models import Organization, OrganizationSettingEvent, User as DBUser
from real_name_access import SETTING
from user_display import display_name

from ._common import router
from .groups import _load_group_or_404, _require_can_manage_group


class RealNamesUpdate(BaseModel):
    enabled: bool


class RealNamesResponse(BaseModel):
    organization_id: str
    group_id: Optional[str] = None
    admins_see_real_names: bool


class SettingEventResponse(BaseModel):
    id: str
    organization_id: str
    group_id: Optional[str] = None
    group_name: Optional[str] = None
    setting: str
    old_value: Optional[object] = None
    new_value: Optional[object] = None
    actor_user_id: Optional[str] = None
    actor_name: Optional[str] = None
    created_at: datetime


def _event(org_id, actor, old, new, group=None) -> OrganizationSettingEvent:
    return OrganizationSettingEvent(
        id=str(uuid.uuid4()),
        organization_id=str(org_id),
        group_id=str(group.id) if group is not None else None,
        group_name=group.name if group is not None else None,
        actor_user_id=str(actor.id),
        setting=SETTING,
        old_value=bool(old),
        new_value=bool(new),
        created_at=datetime.now(timezone.utc),
    )


@router.put("/{organization_id}/real-names", response_model=RealNamesResponse)
async def update_organization_real_names(
    organization_id: str,
    body: RealNamesUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Turn the org's real-name switch on or off (org admin or superadmin)."""
    await require_org_admin_async(db, current_user, organization_id)
    organization = (
        await db.execute(
            select(Organization).where(Organization.id == organization_id).with_for_update()
        )
    ).scalar_one_or_none()
    if organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    old = bool(organization.admins_see_real_names)
    if old != body.enabled:
        organization.admins_see_real_names = body.enabled
        organization.updated_at = datetime.now(timezone.utc)
        db.add(_event(organization_id, current_user, old, body.enabled))
    await db.commit()
    return RealNamesResponse(
        organization_id=organization_id, admins_see_real_names=body.enabled
    )


@router.put(
    "/{organization_id}/groups/{group_id}/real-names",
    response_model=RealNamesResponse,
)
async def update_group_real_names(
    organization_id: str,
    group_id: str,
    body: RealNamesUpdate,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Turn a group's real-name switch on or off (that group's admin, org
    admin or superadmin)."""
    await _require_can_manage_group(current_user, organization_id, group_id, db)
    group = await _load_group_or_404(db, organization_id, group_id)
    await db.refresh(group, with_for_update=True)
    old = bool(group.admins_see_real_names)
    if old != body.enabled:
        group.admins_see_real_names = body.enabled
        db.add(_event(organization_id, current_user, old, body.enabled, group=group))
    await db.commit()
    return RealNamesResponse(
        organization_id=organization_id,
        group_id=group_id,
        admins_see_real_names=body.enabled,
    )


@router.get(
    "/{organization_id}/setting-events",
    response_model=List[SettingEventResponse],
)
async def list_organization_setting_events(
    organization_id: str,
    limit: int = Query(100, ge=1, le=500),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """The org's setting changes, newest first (org admin or superadmin).

    The actor is shown by name: the people who change these switches are
    the org's admins, whom its admins know.
    """
    await require_org_admin_async(db, current_user, organization_id)
    rows = (
        await db.execute(
            select(OrganizationSettingEvent, DBUser)
            .outerjoin(DBUser, DBUser.id == OrganizationSettingEvent.actor_user_id)
            .where(OrganizationSettingEvent.organization_id == organization_id)
            .order_by(
                OrganizationSettingEvent.created_at.desc(),
                OrganizationSettingEvent.id.desc(),
            )
            .limit(limit)
        )
    ).all()
    return [
        SettingEventResponse(
            id=event.id,
            organization_id=event.organization_id,
            group_id=event.group_id,
            group_name=event.group_name,
            setting=event.setting,
            old_value=event.old_value,
            new_value=event.new_value,
            actor_user_id=event.actor_user_id,
            actor_name=(display_name(actor, True) or None) if actor is not None else None,
            created_at=event.created_at,
        )
        for event, actor in rows
    ]
