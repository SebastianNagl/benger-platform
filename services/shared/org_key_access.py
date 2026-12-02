"""Who may spend an organization's keys.

One rule for every lane that can spend an org's money: the org's provider
keys (``organization_api_keys``) and its shared custom-model credentials
(``custom_model_org_credentials``), in the API and in the workers.

A user may spend an org's keys when they are an ACTIVE member of it, or a
superadmin. Superadmins are few, hand-picked operators of the platform and
may act on any project for any of its organizations, so they use an org's
keys exactly as a member would. Use only: the decrypted key never leaves the
dispatch that needs it.

The rule decides WHO may spend; whether the org pays at all in a scope
(``require_private_keys`` for the org or the project's group) and whether a
custom model is shared with the org stay with the callers. Everything fails
closed.
"""

import logging
from typing import Iterable, Set

logger = logging.getLogger(__name__)


def user_may_spend_org_keys(db, user_id, org_id) -> bool:
    """Sync: active membership of ``user_id`` in ``org_id``, or superadmin."""
    if not user_id or not org_id:
        return False
    try:
        from models import OrganizationMembership, User

        member = (
            db.query(OrganizationMembership.id)
            .filter(
                OrganizationMembership.user_id == str(user_id),
                OrganizationMembership.organization_id == str(org_id),
                OrganizationMembership.is_active.is_(True),
            )
            .first()
        )
        if member is not None:
            return True
        row = db.query(User.is_superadmin).filter(User.id == str(user_id)).first()
        return bool(row and row[0])
    except Exception:
        logger.warning(
            "org-key access check failed for user %s / org %s; refusing org key",
            user_id,
            org_id,
            exc_info=True,
        )
        return False


async def user_may_spend_org_keys_async(db, user_id, org_id) -> bool:
    """Async twin of :func:`user_may_spend_org_keys`."""
    return bool(await spendable_org_ids_async(db, user_id, [org_id]))


async def spendable_org_ids_async(db, user_id, org_ids: Iterable) -> Set[str]:
    """The subset of ``org_ids`` whose keys ``user_id`` may spend (batch)."""
    wanted = {str(o) for o in org_ids if o}
    if not user_id or not wanted:
        return set()
    try:
        from sqlalchemy import select

        from models import OrganizationMembership, User

        superadmin = (
            await db.execute(select(User.is_superadmin).where(User.id == str(user_id)))
        ).scalar_one_or_none()
        if superadmin:
            return wanted
        rows = (
            await db.execute(
                select(OrganizationMembership.organization_id).where(
                    OrganizationMembership.user_id == str(user_id),
                    OrganizationMembership.organization_id.in_(wanted),
                    OrganizationMembership.is_active.is_(True),
                )
            )
        ).all()
        return {str(r[0]) for r in rows}
    except Exception:
        logger.warning(
            "org-key access check failed for user %s; refusing org keys",
            user_id,
            exc_info=True,
        )
        return set()
