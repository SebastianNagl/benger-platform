"""Invite links: reusable links (and QR codes) into an organization or group.

The rules every path shares, so the manager endpoints, the public join
endpoint, sign-up through a link and the email confirmation that completes
such a sign-up cannot drift apart:

- Tokens come from ``secrets`` (256 bits). Only their sha256 is a lookup
  key; the Fernet ciphertext lets managers show the link again.
- A link is usable while it is not revoked, not expired, below its
  ``max_uses``, its organization (and group) is active, and its creator may
  still invite with its roles (:func:`creator_still_authorized`). Every
  redemption checks all of that again on the locked row, so a creator who
  lost their rights, a revocation or a reached cap stops new joins at once.
- Joining grants the link's organization role to a newcomer and the group
  role in the link's group, like an accepted email invitation. An existing
  active member keeps their organization role. A membership an admin
  removed is not brought back by a link: that needs a personal invitation.
- Each person is recorded once per link (``InviteLinkRedemption``), the
  record of who joined through which link.
- A link may carry an alias (:func:`normalize_alias`), a short name people
  type instead of the token (``/join/<alias>``). Every path that takes a
  token takes an alias too (:func:`find_link`) and applies the same rules to
  the same row, so an alias grants exactly what its link's token grants and
  ends with it. Aliases are unique among links that are not revoked; an
  expired or used-up link gives its alias up when another link takes it
  (:func:`assign_alias`).

All functions are synchronous (``Session``) and do not commit unless they
say so; callers commit.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy.orm import Session

from models import (
    InviteLink,
    InviteLinkRedemption,
    Organization,
    OrganizationGroup,
    OrganizationMembership,
    User,
)

logger = logging.getLogger(__name__)

# 32 bytes from the CSPRNG: 256 bits, URL-safe base64 (43 characters).
TOKEN_BYTES = 32
MAX_USES_LIMIT = 100_000

# Reasons a link is not usable. The public endpoints only ever say which of
# these applies, never anything about the target of an unusable link.
INVALID = "invalid"
EXPIRED = "expired"
REVOKED = "revoked"
USED_UP = "used_up"

# Redemption statuses.
PENDING = "pending"
JOINED = "joined"
REJECTED = "rejected"

# Aliases: lowercase letters, digits and single hyphens between them. At
# most 40 characters, so an alias can never have the shape of a token (43).
ALIAS_MIN_LENGTH = 3
ALIAS_MAX_LENGTH = 40
ALIAS_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Words that read as part of the platform rather than as a link's name.
RESERVED_ALIASES = frozenset(
    {
        "admin",
        "api",
        "app",
        "auth",
        "create",
        "dashboard",
        "delete",
        "edit",
        "help",
        "invite",
        "invite-link",
        "invite-links",
        "invites",
        "join",
        "login",
        "logout",
        "new",
        "null",
        "public",
        "register",
        "settings",
        "signup",
        "sign-up",
        "static",
        "support",
        "token",
        "undefined",
        "www",
    }
)

# Why an alias is refused (the API's error codes).
ALIAS_INVALID = "invite_link_alias_invalid"
ALIAS_RESERVED = "invite_link_alias_reserved"
ALIAS_TAKEN = "invite_link_alias_taken"


class AliasRefused(Exception):
    """An alias that cannot be given to a link; ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def normalize_alias(value: Optional[str]) -> Optional[str]:
    """The alias to store for ``value`` (trimmed; empty means none), or
    :class:`AliasRefused` with :data:`ALIAS_INVALID` or
    :data:`ALIAS_RESERVED`. Upper case is refused rather than folded, so
    what a manager types is what people see printed."""
    if value is None:
        return None
    alias = value.strip()
    if not alias:
        return None
    if (
        not ALIAS_MIN_LENGTH <= len(alias) <= ALIAS_MAX_LENGTH
        or not ALIAS_PATTERN.fullmatch(alias)
    ):
        raise AliasRefused(ALIAS_INVALID)
    if alias in RESERVED_ALIASES:
        raise AliasRefused(ALIAS_RESERVED)
    return alias


def generate_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def encrypt_token(token: str) -> str:
    from encryption_service import encryption_service

    encrypted = encryption_service.encrypt_api_key(token)
    if not encrypted:
        raise RuntimeError("Could not encrypt the invite link token")
    return encrypted


def decrypt_token(link: InviteLink) -> Optional[str]:
    from encryption_service import encryption_service

    return encryption_service.decrypt_api_key(link.token_encrypted)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def is_expired(link: InviteLink, now: datetime) -> bool:
    """Whether the link's expiry date has passed (never, without one)."""
    return link.expires_at is not None and _aware(link.expires_at) <= now


def find_by_token(db: Session, token: str, *, lock: bool = False) -> Optional[InviteLink]:
    """The link a raw token belongs to (``lock``: ``SELECT ... FOR UPDATE``)."""
    if not token or len(token) > 128:
        return None
    query = db.query(InviteLink).filter(InviteLink.token_hash == hash_token(token))
    if lock:
        query = query.with_for_update()
    return query.first()


def _alias_key(key: Optional[str]) -> Optional[str]:
    """``key`` as the alias it would name (lower case), or None when it
    cannot be one."""
    alias = (key or "").lower()
    if not ALIAS_MIN_LENGTH <= len(alias) <= ALIAS_MAX_LENGTH or not ALIAS_PATTERN.fullmatch(
        alias
    ):
        return None
    return alias


def rate_limit_key(key: str) -> str:
    """The per-link rate-limit bucket for a token or alias: every spelling
    of an alias that resolves to the same link shares one bucket."""
    return f"invite-link:{_alias_key(key) or key}"


def find_by_alias(db: Session, alias: str, *, lock: bool = False) -> Optional[InviteLink]:
    """The link an alias names: the one link that is not revoked and carries
    it, else the latest revoked one (so the landing page can say the link
    was revoked). Case is ignored, since people type it from a flyer."""
    alias = _alias_key(alias)
    if alias is None:
        return None
    query = db.query(InviteLink).filter(InviteLink.alias == alias)
    query = query.order_by(
        InviteLink.revoked_at.is_(None).desc(), InviteLink.revoked_at.desc()
    )
    if lock:
        query = query.with_for_update()
    return query.first()


def find_link(db: Session, key: str, *, lock: bool = False) -> Optional[InviteLink]:
    """The link a token or an alias belongs to. Tokens come first, so an
    alias can never shadow one."""
    return find_by_token(db, key, lock=lock) or find_by_alias(db, key, lock=lock)


def assign_alias(db: Session, link: InviteLink, alias: Optional[str], now: datetime) -> None:
    """Give ``link`` the (normalized) alias, or none (flushes, no commit).

    Another link that is not revoked and holds the alias keeps it while it
    has not ended (:class:`AliasRefused` with :data:`ALIAS_TAKEN`); an
    expired or used-up one gives it up. The unique index decides between
    two managers taking the same alias at once.
    """
    if alias == link.alias:
        return
    if alias is not None:
        holder = (
            db.query(InviteLink)
            .filter(
                InviteLink.alias == alias,
                InviteLink.revoked_at.is_(None),
                InviteLink.id != link.id,
            )
            .with_for_update()
            .first()
        )
        if holder is not None:
            if link_status(holder, now=now) == "active":
                raise AliasRefused(ALIAS_TAKEN)
            logger.info(
                "invite_link_alias_released link=%s alias=%s to=%s", holder.id, alias, link.id
            )
            holder.alias = None
            db.flush()
    link.alias = alias
    db.flush()


def creator_still_authorized(db: Session, link: InviteLink) -> bool:
    """Whether the link's creator may still invite with the link's roles.

    The same rule as creating it (``routers.invitations._authorize_invitation``):
    superadmins and org admins for any role; a group's admin only into that
    group with the organization role ANNOTATOR. A deleted or deactivated
    creator invalidates the link.
    """
    from fastapi import HTTPException

    from routers.invitations import _authorize_invitation

    if not link.created_by:
        return False
    creator = db.query(User).filter(User.id == link.created_by).first()
    if creator is None or not creator.is_active:
        return False
    try:
        _authorize_invitation(db, creator, link.organization_id, link.role, link.group_id)
    except HTTPException:
        return False
    return True


def unusable_reason(
    db: Session, link: Optional[InviteLink], *, now: Optional[datetime] = None
) -> Optional[str]:
    """Why a link cannot be redeemed right now, or None when it can.

    Revocation and expiry are named (people need to know the link is over);
    everything about the target or its creator reads as ``invalid``, the
    same as an unknown token.
    """
    if link is None:
        return INVALID
    now = now or datetime.now(timezone.utc)
    if link.revoked_at is not None:
        return REVOKED
    if is_expired(link, now):
        return EXPIRED
    if link.max_uses is not None and link.use_count >= link.max_uses:
        return USED_UP
    organization = db.query(Organization).filter(Organization.id == link.organization_id).first()
    if organization is None or not organization.is_active:
        return INVALID
    if link.group_id:
        group = (
            db.query(OrganizationGroup)
            .filter(
                OrganizationGroup.id == link.group_id,
                OrganizationGroup.organization_id == link.organization_id,
            )
            .first()
        )
        if group is None or not group.is_active:
            return INVALID
    if not creator_still_authorized(db, link):
        return INVALID
    return None


def link_status(link: InviteLink, *, now: Optional[datetime] = None) -> str:
    """Status shown to the link's managers: active, revoked, expired, used_up."""
    now = now or datetime.now(timezone.utc)
    if link.revoked_at is not None:
        return REVOKED
    if is_expired(link, now):
        return EXPIRED
    if link.max_uses is not None and link.use_count >= link.max_uses:
        return USED_UP
    return "active"


class MembershipRemoved(Exception):
    """The person's membership was removed by an admin; a link does not
    bring it back."""


def grant_memberships(db: Session, link: InviteLink, user_id: str) -> bool:
    """Give ``user_id`` the memberships the link grants (flushes, no commit).

    Returns True when something was granted, False when the person already
    had everything the link gives. Raises :class:`MembershipRemoved` for a
    removed (inactive) organization membership.
    """
    from org_groups import ensure_invitation_group_membership

    membership = (
        db.query(OrganizationMembership)
        .filter(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id == link.organization_id,
        )
        .first()
    )
    if membership is not None and not membership.is_active:
        raise MembershipRemoved()
    granted = False
    if membership is None:
        db.add(
            OrganizationMembership(
                id=str(uuid4()),
                user_id=user_id,
                organization_id=link.organization_id,
                role=link.role,
                is_active=True,
            )
        )
        granted = True
    if ensure_invitation_group_membership(db, link, user_id):
        granted = True
    db.flush()
    return granted


def _redemption(db: Session, link: InviteLink, user_id: str) -> Optional[InviteLinkRedemption]:
    return (
        db.query(InviteLinkRedemption)
        .filter(
            InviteLinkRedemption.invite_link_id == link.id,
            InviteLinkRedemption.user_id == user_id,
        )
        .first()
    )


@dataclass
class JoinResult:
    # joined | already_member
    status: str
    organization_id: str
    group_id: Optional[str]


def join(db: Session, link: InviteLink, user: User) -> JoinResult:
    """Redeem a link (already locked and checked usable) for a signed-in
    user. Records the redemption and counts the use; commits."""
    now = datetime.now(timezone.utc)
    granted = grant_memberships(db, link, str(user.id))
    if not granted:
        db.rollback()
        return JoinResult("already_member", link.organization_id, link.group_id)
    redemption = _redemption(db, link, str(user.id))
    if redemption is None:
        db.add(
            InviteLinkRedemption(
                id=str(uuid4()),
                invite_link_id=link.id,
                user_id=str(user.id),
                status=JOINED,
                joined_at=now,
            )
        )
        link.use_count = (link.use_count or 0) + 1
    else:
        # Joined before through this link and left the group since, or a
        # pending sign-up completed by signing in: one row per person, one
        # use per person.
        redemption.status = JOINED
        redemption.joined_at = now
    db.commit()
    logger.info(
        "invite_link_joined link=%s user=%s org=%s group=%s",
        link.id,
        user.id,
        link.organization_id,
        link.group_id,
    )
    _notify_admins(db, link, user)
    return JoinResult("joined", link.organization_id, link.group_id)


def reserve_for_signup(db: Session, link: InviteLink, user_id: str) -> None:
    """Record a sign-up through a link (already locked and checked usable):
    the place is taken now, the memberships follow on the email
    confirmation (:func:`complete_pending`). Commits."""
    db.add(
        InviteLinkRedemption(
            id=str(uuid4()),
            invite_link_id=link.id,
            user_id=user_id,
            status=PENDING,
        )
    )
    link.use_count = (link.use_count or 0) + 1
    db.commit()
    logger.info("invite_link_signup_pending link=%s user=%s", link.id, user_id)


def complete_pending(db: Session, user: User) -> int:
    """Grant the memberships of the user's pending link sign-ups, now that
    the address is confirmed. Revocation and the creator's rights are
    checked again; expiry and the cap are not (the place was taken at
    sign-up). Best effort: never raises. Returns how many were completed.
    """
    try:
        pending = (
            db.query(InviteLinkRedemption)
            .filter(
                InviteLinkRedemption.user_id == str(user.id),
                InviteLinkRedemption.status == PENDING,
            )
            .all()
        )
        completed = 0
        for redemption in pending:
            link = (
                db.query(InviteLink)
                .filter(InviteLink.id == redemption.invite_link_id)
                .with_for_update()
                .first()
            )
            reason = unusable_reason(db, link) if link is not None else INVALID
            # The place was reserved at sign-up: expiry and the cap passed then.
            if reason in (EXPIRED, USED_UP):
                reason = None
            if reason is not None:
                redemption.status = REJECTED
                db.commit()
                logger.info(
                    "invite_link_signup_rejected link=%s user=%s reason=%s",
                    redemption.invite_link_id,
                    user.id,
                    reason,
                )
                continue
            try:
                grant_memberships(db, link, str(user.id))
            except MembershipRemoved:
                redemption.status = REJECTED
                db.commit()
                continue
            redemption.status = JOINED
            redemption.joined_at = datetime.now(timezone.utc)
            db.commit()
            completed += 1
            logger.info(
                "invite_link_joined link=%s user=%s org=%s group=%s via=signup",
                link.id,
                user.id,
                link.organization_id,
                link.group_id,
            )
            _notify_admins(db, link, user)
        return completed
    except Exception as e:  # noqa: BLE001 - best effort, logged
        logger.error(f"Completing invite link sign-ups failed for user {user.id}: {e}")
        db.rollback()
        return 0


def joined_since(db: Session, user_id: str, since: datetime) -> list[dict]:
    """What ``user_id`` joined through invite links at or after ``since``
    (the start of an email confirmation): one entry per link, with the
    organization's and the group's name (None for an organization link)."""
    rows = (
        db.query(InviteLinkRedemption, InviteLink)
        .join(InviteLink, InviteLink.id == InviteLinkRedemption.invite_link_id)
        .filter(
            InviteLinkRedemption.user_id == str(user_id),
            InviteLinkRedemption.status == JOINED,
            InviteLinkRedemption.joined_at >= since,
        )
        .order_by(InviteLinkRedemption.joined_at)
        .all()
    )
    joins = []
    for _redemption, link in rows:
        organization = (
            db.query(Organization).filter(Organization.id == link.organization_id).first()
        )
        group = (
            db.query(OrganizationGroup).filter(OrganizationGroup.id == link.group_id).first()
            if link.group_id
            else None
        )
        joins.append(
            {
                "organization_name": organization.name if organization else "",
                "group_name": group.name if group else None,
            }
        )
    return joins


def _notify_admins(db: Session, link: InviteLink, user: User) -> None:
    try:
        from notification_service import notify_organization_invitation_accepted

        organization = (
            db.query(Organization).filter(Organization.id == link.organization_id).first()
        )
        notify_organization_invitation_accepted(
            db=db,
            organization_id=link.organization_id,
            organization_name=organization.name if organization else "",
            new_member_name=user.name or user.email,
            new_member_email=user.email,
            new_member_user_id=str(user.id),
            organization_group_id=link.group_id,
        )
    except Exception as e:  # noqa: BLE001 - best effort, logged
        logger.error(f"Invite link join notification failed for link {link.id}: {e}")
