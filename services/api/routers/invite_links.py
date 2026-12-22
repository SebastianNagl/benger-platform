"""Invite links: join an organization or group through a link or QR code.

Managers (who may send email invitations there) create links with the roles
they grant, an optional expiry date (none, or at least a day ahead; see
``services/link_expiry.py``) and an optional cap on uses, list them with their
use counts, and revoke them. They may give a link an alias, a short name
people type instead of the token (``/join/<alias>``); every public endpoint
takes the alias wherever it takes the token and answers the same. Anyone
holding a link can look at what it joins and, signed in, join; a new person
signs up through it (``POST /api/auth/signup`` with ``invite_link_token``,
a token or an alias) and joins once their email address is confirmed. The
rules live in ``services/invite_link_service.py``.

The public endpoints are rate limited per client address and per token, the
join endpoint also per account. An unusable link answers 404 with
``{"code": "invite_link_unavailable", "reason": <invalid|expired|revoked|
used_up>}`` and nothing about its target.
"""

import logging
from datetime import datetime, timezone
from typing import List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth_module import require_user
from database import get_db
from models import (
    InviteLink,
    InviteLinkRedemption,
    Organization,
    OrganizationGroup,
    OrganizationRole,
    User,
)
from routers.invitations import _authorize_invitation
from routers.organizations import can_manage_group, can_manage_organization
from services import auth_rate_limit
from services import invite_link_service as svc
from services.link_expiry import checked_new_link_expiry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/invite-links", tags=["invite-links"])


class InviteLinkCreate(BaseModel):
    organization_id: str
    group_id: Optional[str] = None
    # Organization role a newcomer gets. Group admins may only grant
    # ANNOTATOR here (as with email invitations).
    role: OrganizationRole = OrganizationRole.ANNOTATOR
    # Role in the group; required with group_id, ignored without.
    group_role: Optional[OrganizationRole] = None
    # None: the link has no expiry date (valid until revoked or used up).
    expires_at: Optional[datetime] = None
    max_uses: Optional[int] = Field(None, ge=1, le=svc.MAX_USES_LIMIT)
    label: Optional[str] = Field(None, max_length=200)
    # Optional short name for /join/<alias> (svc.normalize_alias).
    alias: Optional[str] = Field(None, max_length=200)

    @model_validator(mode="after")
    def _check(self):
        if not self.group_id:
            self.group_id = None
            self.group_role = None
        elif self.group_role is None:
            self.group_role = OrganizationRole.ANNOTATOR
        if self.label is not None:
            self.label = self.label.strip() or None
        return self


class InviteLinkUpdate(BaseModel):
    # The new alias, or null (or empty) to remove it.
    alias: Optional[str] = Field(None, max_length=200)


class InviteLinkResponse(BaseModel):
    id: str
    organization_id: str
    group_id: Optional[str] = None
    group_name: Optional[str] = None
    role: OrganizationRole
    group_role: Optional[OrganizationRole] = None
    label: Optional[str] = None
    # Only while the link is usable: a managing caller copies it or shows
    # its QR code. Ended links carry no token.
    token: Optional[str] = None
    # The link's alias (/join/<alias>), if it has one.
    alias: Optional[str] = None
    # active | expired | revoked | used_up | invalid
    status: str
    # None: no expiry date.
    expires_at: Optional[datetime] = None
    max_uses: Optional[int] = None
    use_count: int
    joined_count: int = 0
    pending_count: int = 0
    created_at: datetime
    created_by_name: Optional[str] = None
    revoked_at: Optional[datetime] = None


class InviteLinkPublic(BaseModel):
    organization_name: str
    group_name: Optional[str] = None
    role: OrganizationRole
    group_role: Optional[OrganizationRole] = None
    # None: no expiry date.
    expires_at: Optional[datetime] = None


class InviteLinkJoinResponse(BaseModel):
    # joined | already_member
    status: str
    organization_id: str
    group_id: Optional[str] = None


def _alias_refused(code: str) -> HTTPException:
    return HTTPException(
        status_code=(
            status.HTTP_409_CONFLICT if code == svc.ALIAS_TAKEN else status.HTTP_400_BAD_REQUEST
        ),
        detail={"code": code},
    )


def _checked_alias(value: Optional[str]) -> Optional[str]:
    try:
        return svc.normalize_alias(value)
    except svc.AliasRefused as refused:
        raise _alias_refused(refused.code)


def _save_alias(db: Session, link: InviteLink, alias: Optional[str], now: datetime) -> None:
    """Give the link its alias and commit; refusals roll back."""
    try:
        svc.assign_alias(db, link, alias, now)
        db.commit()
    except svc.AliasRefused as refused:
        db.rollback()
        raise _alias_refused(refused.code)
    except IntegrityError:
        # Another manager took the alias at the same moment.
        db.rollback()
        raise _alias_refused(svc.ALIAS_TAKEN)


def _unavailable(reason: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "invite_link_unavailable", "reason": reason},
    )


def _serialize(db: Session, link: InviteLink, counts: dict, now: datetime) -> InviteLinkResponse:
    link_state = svc.link_status(link, now=now)
    if link_state == "active" and svc.unusable_reason(db, link, now=now) == svc.INVALID:
        # Not expired, revoked or full, yet nobody can join: the creator may
        # no longer invite, or the group or organization was deactivated.
        # Shown as such, so the list never claims a link works that does not.
        link_state = svc.INVALID
    creator = db.query(User).filter(User.id == link.created_by).first() if link.created_by else None
    group = (
        db.query(OrganizationGroup).filter(OrganizationGroup.id == link.group_id).first()
        if link.group_id
        else None
    )
    return InviteLinkResponse(
        id=link.id,
        organization_id=link.organization_id,
        group_id=link.group_id,
        group_name=group.name if group else None,
        role=link.role,
        group_role=link.group_role,
        label=link.label,
        token=svc.decrypt_token(link) if link_state == "active" else None,
        alias=link.alias,
        status=link_state,
        expires_at=link.expires_at,
        max_uses=link.max_uses,
        use_count=link.use_count or 0,
        joined_count=counts.get((link.id, svc.JOINED), 0),
        pending_count=counts.get((link.id, svc.PENDING), 0),
        created_at=link.created_at,
        created_by_name=creator.name if creator else None,
        revoked_at=link.revoked_at,
    )


def _redemption_counts(db: Session, link_ids: List[str]) -> dict:
    if not link_ids:
        return {}
    rows = (
        db.query(
            InviteLinkRedemption.invite_link_id,
            InviteLinkRedemption.status,
            func.count(InviteLinkRedemption.id),
        )
        .filter(InviteLinkRedemption.invite_link_id.in_(link_ids))
        .group_by(InviteLinkRedemption.invite_link_id, InviteLinkRedemption.status)
        .all()
    )
    return {(link_id, state): count for link_id, state, count in rows}


def _can_manage_link(db: Session, user: User, link: InviteLink) -> bool:
    if can_manage_organization(user, link.organization_id, db):
        return True
    return bool(link.group_id) and can_manage_group(
        user, link.organization_id, link.group_id, db
    )


@router.post("", response_model=InviteLinkResponse, status_code=status.HTTP_201_CREATED)
def create_invite_link(
    body: InviteLinkCreate,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Create an invite link (org admins; group admins into their groups)."""
    organization = (
        db.query(Organization).filter(Organization.id == body.organization_id).first()
    )
    if organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    # Same authority and role cap as email invitations: org admins grant any
    # role, a group's admins only into their group with the org role
    # ANNOTATOR (and any group role, up to the Admin role they hold).
    _authorize_invitation(db, current_user, body.organization_id, body.role, body.group_id)

    now = datetime.now(timezone.utc)
    expires_at = checked_new_link_expiry(body.expires_at, now)
    alias = _checked_alias(body.alias)

    token = svc.generate_token()
    link = InviteLink(
        id=str(uuid4()),
        organization_id=body.organization_id,
        group_id=body.group_id,
        role=body.role,
        group_role=body.group_role,
        label=body.label,
        token_hash=svc.hash_token(token),
        token_encrypted=svc.encrypt_token(token),
        created_by=str(current_user.id),
        expires_at=expires_at,
        max_uses=body.max_uses,
        use_count=0,
    )
    db.add(link)
    db.flush()
    _save_alias(db, link, alias, now)
    db.refresh(link)
    logger.info(
        "invite_link_created link=%s by=%s org=%s group=%s role=%s group_role=%s "
        "expires_at=%s max_uses=%s alias=%s",
        link.id,
        current_user.id,
        link.organization_id,
        link.group_id,
        link.role.value,
        link.group_role.value if link.group_role else None,
        link.expires_at.isoformat() if link.expires_at else None,
        link.max_uses,
        link.alias,
    )
    return _serialize(db, link, {}, now)


@router.patch("/{link_id}", response_model=InviteLinkResponse)
def update_invite_link(
    link_id: str,
    body: InviteLinkUpdate,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Set or remove a link's alias (whoever may revoke the link). Only a
    link that has not ended takes a new alias; its token, roles, expiry and
    cap stay as they are."""
    link = db.query(InviteLink).filter(InviteLink.id == link_id).with_for_update().first()
    if link is None or not _can_manage_link(db, current_user, link):
        # 404 for both, as for revoking.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invite link not found")
    alias = _checked_alias(body.alias)
    now = datetime.now(timezone.utc)
    if alias != link.alias:
        if svc.link_status(link, now=now) != "active":
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "invite_link_ended"},
            )
        previous = link.alias
        _save_alias(db, link, alias, now)
        db.refresh(link)
        logger.info(
            "invite_link_alias_set link=%s by=%s alias=%s previous=%s",
            link.id,
            current_user.id,
            link.alias,
            previous,
        )
    counts = _redemption_counts(db, [link.id])
    return _serialize(db, link, counts, now)


@router.get("", response_model=List[InviteLinkResponse])
def list_invite_links(
    organization_id: str = Query(...),
    group_id: Optional[str] = Query(None),
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """The organization's links (org admins), or one group's links (that
    group's admins too), newest first, ended ones included."""
    if group_id:
        if not can_manage_group(current_user, organization_id, group_id, db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed")
    elif not can_manage_organization(current_user, organization_id, db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed")

    query = db.query(InviteLink).filter(InviteLink.organization_id == organization_id)
    if group_id:
        query = query.filter(InviteLink.group_id == group_id)
    links = query.order_by(InviteLink.created_at.desc()).all()
    counts = _redemption_counts(db, [link.id for link in links])
    now = datetime.now(timezone.utc)
    return [_serialize(db, link, counts, now) for link in links]


@router.post("/{link_id}/revoke", response_model=InviteLinkResponse)
def revoke_invite_link(
    link_id: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Revoke a link: nobody joins through it any more, and sign-ups that
    wait for their email confirmation do not join either."""
    link = db.query(InviteLink).filter(InviteLink.id == link_id).with_for_update().first()
    if link is None or not _can_manage_link(db, current_user, link):
        # 404 for both: a link id of another organization reveals nothing.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invite link not found")
    if link.revoked_at is None:
        link.revoked_at = datetime.now(timezone.utc)
        link.revoked_by = str(current_user.id)
        db.commit()
        db.refresh(link)
        logger.info("invite_link_revoked link=%s by=%s", link.id, current_user.id)
    counts = _redemption_counts(db, [link.id])
    return _serialize(db, link, counts, datetime.now(timezone.utc))


def _limit_public(request: Request, token: str, bucket: str, token_limit) -> None:
    auth_rate_limit.enforce_ip_limit(request, bucket)
    auth_rate_limit.enforce_account_limit(request, svc.rate_limit_key(token), bucket, token_limit)


@router.get("/public/{token}", response_model=InviteLinkPublic)
def get_public_invite_link(token: str, request: Request, db: Session = Depends(get_db)):
    """What a link joins, for its landing page (no sign-in needed). ``token``
    is the link's token or its alias; both answer the same."""
    _limit_public(
        request,
        token,
        auth_rate_limit.INVITE_LINK_LOOKUP,
        auth_rate_limit.INVITE_LINK_TOKEN_LOOKUP_LIMIT,
    )
    link = svc.find_link(db, token)
    reason = svc.unusable_reason(db, link)
    if reason is not None:
        raise _unavailable(reason)
    organization = db.query(Organization).filter(Organization.id == link.organization_id).first()
    group = (
        db.query(OrganizationGroup).filter(OrganizationGroup.id == link.group_id).first()
        if link.group_id
        else None
    )
    return InviteLinkPublic(
        organization_name=organization.display_name or organization.name,
        group_name=group.name if group else None,
        role=link.role,
        group_role=link.group_role,
        expires_at=link.expires_at,
    )


@router.post("/public/{token}/join", response_model=InviteLinkJoinResponse)
def join_invite_link(
    token: str,
    request: Request,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Join through a link (its token or its alias) as the signed-in user."""
    _limit_public(
        request,
        token,
        auth_rate_limit.INVITE_LINK_JOIN,
        auth_rate_limit.INVITE_LINK_TOKEN_JOIN_LIMIT,
    )
    auth_rate_limit.enforce_account_limit(
        request,
        f"invite-link-user:{current_user.id}",
        auth_rate_limit.INVITE_LINK_JOIN,
        auth_rate_limit.INVITE_LINK_USER_JOIN_LIMIT,
    )
    # Locked: the cap, revocation and expiry are decided on the row the
    # use is counted on, so concurrent joins cannot overshoot max_uses.
    link = svc.find_link(db, token, lock=True)
    reason = svc.unusable_reason(db, link)
    if reason is not None:
        db.rollback()
        raise _unavailable(reason)
    user = db.query(User).filter(User.id == str(current_user.id)).first()
    if user is None:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    try:
        result = svc.join(db, link, user)
    except svc.MembershipRemoved:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "membership_removed"},
        )
    return InviteLinkJoinResponse(
        status=result.status,
        organization_id=result.organization_id,
        group_id=result.group_id,
    )
