"""Real names of LMS users in the API's lists (owner decision D8).

LMS accounts carry the clear name and email of the learning platform and are
shown by pseudonym by default. This module applies the extension hooks
``extensions.privacy_protected_member_ids`` and
``extensions.project_real_name_user_ids`` on the async lane:

- **Org lists** (org member list, ``/organizations/manage/users``, group
  roster): a masked user shows the real name and email only to superadmins
  and to the admins of an org whose own connections the user belongs to
  (``privacy_protected_member_ids(db, org_id, ids)``). A group admin who is
  not an org admin sees the real names of the LMS users of connections
  scoped to the groups they administer
  (``privacy_protected_member_ids(db, org_id, ids, group_ids=...)``, see
  :func:`reveal_group_accounts`), not of whoever is a member of their
  group: group membership is something a group admin can change. That
  holds while the group's real-name switch is off. When a group admin turns
  it on, the switch takes precedence: the group's admins see the real
  names of all the group's members, including LMS accounts of the org's
  own connections and members they added themselves; LMS accounts of
  another org's connection stay masked (``shared/real_name_access.py``,
  see the switches below). In an org
  whose LMS connections only superadmins run, the contributors see the
  names its admins see (:func:`name_admin_org_ids`): the platform operator
  appoints them. This covers names only; their access stays as it is.
- **Project lists** (project members, task listing and assignments):
  masked unless ``project_real_name_user_ids`` names the person for this
  viewer. That set holds only people who take part in the exam through a
  connection whose students the viewer may see, so an org-wide member list
  of a linked exam never unmasks the rest of the university (or, on a
  platform-wide org, every other university's students).
- **Public visitors**: on a public project, a viewer without edit rights
  (who reaches it through ``public_role`` or as a plain member or
  participant) sees EVERY user who shows their pseudonym by default under
  that pseudonym, not only LMS users (:func:`public_visitor_project_ids`).
  Sharing a project publicly must not hand its annotators' real names and
  emails to everyone on the platform. The same holds on any project for a
  viewer who reaches it only at the participant tier (a share link,
  an enrollment, an org exam) or only through an own submission after
  leaving or the archive: joining through a link must not hand them the
  owner's or the other people's real names either.

- **Real-name switches** (``shared/real_name_access.py``, which states
  whom a switch reveals to whom): :func:`real_name_access` asks it with
  the LMS hook, :func:`apply_real_name_switches` unmasks the answer in a
  mask; project masks do it with the project as context, org lists call
  it with their org. The unmasked ids are kept in ``NameMask.switch_ids``
  so a view can mark the names it shows only because of a switch.

A user is a masking candidate when they are an LMS user
(``privacy_protected_member_ids(db, None, ids)``), show their pseudonym by
default and are not the viewer. Masked rows keep their ids and show
:func:`user_display.masked_name`; emails are left out.

The hooks are sync and read only; they run through ``AsyncSession.run_sync``.
Id lists go to the hooks in chunks of :data:`_HOOK_CHUNK`, so a large org
never exceeds the database driver's bind-parameter limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

import extensions
from real_name_access import RealNameAccess, resolve, resolve_async, viewer_has_switch_async
from user_display import masked_name, prefers_pseudonym

__all__ = [
    "NameMask",
    "apply_real_name_switches",
    "lms_ids_sync",
    "real_name_access",
    "real_name_access_sync",
    "is_public_visitor",
    "lms_account_ids",
    "masked_org_member_ids",
    "name_admin_org_ids",
    "org_name_mask",
    "outside_full_tier_project_ids",
    "project_name_mask",
    "project_name_masks",
    "public_visitor_project_ids",
    "reveal_group_accounts",
    "staff_name_org_ids",
    "masked_name",
]

# Ids per hook call. asyncpg refuses more than 32767 bind parameters, and the
# hooks bind one per id (``IN (...)``).
_HOOK_CHUNK = 5000


@dataclass(frozen=True)
class NameMask:
    """Result for one list: which users are LMS users, which are masked."""

    lms_ids: frozenset = field(default_factory=frozenset)
    masked_ids: frozenset = field(default_factory=frozenset)
    #: Users shown by real name only because a real-name switch is on.
    switch_ids: frozenset = field(default_factory=frozenset)

    def is_lms(self, user_id: Any) -> bool:
        return str(user_id) in self.lms_ids

    def is_masked(self, user_id: Any) -> bool:
        return str(user_id) in self.masked_ids

    def by_switch(self, user_id: Any) -> bool:
        return str(user_id) in self.switch_ids

    def label(self, user: Any) -> Optional[str]:
        """The name to show for ``user`` (an ORM row)."""
        if user is None:
            return None
        if self.is_masked(user.id):
            return masked_name(user)
        return user.name

    def email(self, user: Any) -> Optional[str]:
        """The email to show for ``user``; None when masked."""
        if user is None or self.is_masked(user.id):
            return None
        return user.email


def _clean(user_ids: Iterable[Any]) -> list:
    return sorted({str(uid) for uid in user_ids if uid})


def _is_superadmin(viewer: Any) -> bool:
    return bool(viewer is not None and getattr(viewer, "is_superadmin", False) is True)


def _viewer_id(viewer: Any) -> str:
    return str(getattr(viewer, "id", "") or "") if viewer is not None else ""


def _chunks(ids: list) -> list:
    return [ids[i : i + _HOOK_CHUNK] for i in range(0, len(ids), _HOOK_CHUNK)]


def _protected_ids_sync(sync_db, organization_id, ids: list, **kwargs) -> set:
    """``privacy_protected_member_ids`` over ``ids`` in chunks. Each chunk
    fails closed on its own (the wrapper's safe value)."""
    found: set = set()
    for chunk in _chunks(ids):
        found |= extensions.privacy_protected_member_ids(
            sync_db, organization_id, chunk, **kwargs
        )
    return found


def lms_ids_sync(sync_db, organization_id, user_ids) -> set:
    """``real_name_access.LmsIds`` over the extension hook (chunked, fails
    closed like :func:`_protected_ids_sync`)."""
    ids = _clean(user_ids)
    if not ids:
        return set()
    return _protected_ids_sync(sync_db, organization_id, ids)


def real_name_access_sync(
    sync_db, viewer, user_ids, *, organization_ids=None, project_id=None
) -> RealNameAccess:
    """``real_name_access.resolve`` with the LMS hook (sync lane)."""
    return resolve(
        sync_db,
        viewer,
        user_ids,
        lms_ids=lms_ids_sync,
        organization_ids=organization_ids,
        project_id=project_id,
    )


async def real_name_access(
    db, viewer, user_ids, *, organization_ids=None, project_id=None
) -> RealNameAccess:
    """Which of ``user_ids`` ``viewer`` sees by real name because of a
    real-name switch (``shared/real_name_access.py``), on the async lane."""
    return await resolve_async(
        db,
        viewer,
        user_ids,
        lms_ids=lms_ids_sync,
        organization_ids=organization_ids,
        project_id=project_id,
    )


async def lms_account_ids(db, user_ids: Iterable[Any]) -> set:
    """The LMS users among ``user_ids``."""
    ids = _clean(user_ids)
    if not ids:
        return set()
    return await db.run_sync(lambda sync_db: _protected_ids_sync(sync_db, None, ids))


async def _org_lms_account_ids(
    db, organization_id: str, user_ids: Iterable[Any], group_ids=None
) -> set:
    ids = _clean(user_ids)
    if not ids or not organization_id:
        return set()
    kwargs = {} if group_ids is None else {"group_ids": sorted(group_ids)}
    return await db.run_sync(
        lambda sync_db: _protected_ids_sync(
            sync_db, str(organization_id), ids, **kwargs
        )
    )


async def masked_org_member_ids(
    db, candidate_ids: Iterable[Any], *, viewer, admin_org_ids: Iterable[str] = ()
) -> set:
    """Which of ``candidate_ids`` stay masked in an org list.

    ``candidate_ids`` are LMS users with the pseudonym on (the viewer is
    dropped here). ``admin_org_ids`` are the orgs in which the viewer may
    unmask the LMS users of that org's own connections.
    """
    candidates = set(_clean(candidate_ids))
    candidates.discard(_viewer_id(viewer))
    if not candidates or _is_superadmin(viewer):
        return set()
    revealed: set = set()
    for org_id in sorted({str(o) for o in admin_org_ids if o}):
        remaining = candidates - revealed
        if not remaining:
            break
        revealed |= await _org_lms_account_ids(db, org_id, remaining)
    return candidates - revealed


async def staff_name_org_ids(db, organization_ids: Iterable[Any]) -> set:
    """The orgs among ``organization_ids`` whose contributors see LMS names
    in org lists like its org admins do.

    These are the orgs whose LMS connections only superadmins run. The
    platform operator appoints their contributors, so the names of the
    org's own connections need no masking for them. Names only: access
    decisions keep the fail-closed ``extensions.lti_protected_org_subset``.
    This lookup fails the other way (``extensions.lti_protected_org_ids``
    answers an empty set), so a broken hook never reveals a name.
    """
    ids = _clean(organization_ids)
    if not ids:
        return set()
    found = await db.run_sync(extensions.lti_protected_org_ids)
    return {str(oid) for oid in (found or ())} & set(ids)


async def name_admin_org_ids(db, org_roles: Iterable[Any]) -> list:
    """The orgs of ``org_roles`` (``(org_id, role)`` pairs of the viewer's
    active memberships) in which the viewer unmasks the LMS users of the
    org's own connections: every ORG_ADMIN seat, and the CONTRIBUTOR seats
    in the orgs :func:`staff_name_org_ids` names."""
    admin: set = set()
    contributor: set = set()
    for org_id, role in org_roles or ():
        if not org_id:
            continue
        name = str(getattr(role, "value", role) or "").upper()
        if name == "ORG_ADMIN":
            admin.add(str(org_id))
        elif name == "CONTRIBUTOR":
            contributor.add(str(org_id))
    contributor -= admin
    if contributor:
        admin |= await staff_name_org_ids(db, contributor)
    return sorted(admin)


async def reveal_group_accounts(
    db,
    mask: NameMask,
    organization_id: str,
    admin_group_ids: Iterable[Any],
    user_ids: Iterable[Any],
) -> NameMask:
    """``mask`` with the LMS users among ``user_ids`` unmasked that belong
    to ``organization_id``'s connections scoped to one of
    ``admin_group_ids`` (a group admin's view, D1/D8).

    Org-wide connections and connections of other groups do not count, and
    neither does membership in the group. No groups: nothing is unmasked.
    """
    candidates = set(_clean(user_ids)) & set(mask.masked_ids)
    groups = set(_clean(admin_group_ids))
    if not candidates or not organization_id or not groups:
        return mask
    revealed = await _org_lms_account_ids(
        db, organization_id, candidates, group_ids=groups
    )
    if not revealed:
        return mask
    return NameMask(
        mask.lms_ids, frozenset(set(mask.masked_ids) - revealed), mask.switch_ids
    )


async def apply_real_name_switches(
    db,
    mask: NameMask,
    viewer,
    *,
    organization_ids: Optional[Iterable[Any]] = None,
    project_id: Optional[str] = None,
) -> NameMask:
    """``mask`` with the masked users unmasked whom ``viewer`` sees by real
    name because a real-name switch is on (``real_name_access.resolve``,
    same context arguments). They go to ``switch_ids``."""
    if not mask.masked_ids or viewer is None:
        return mask
    access = await real_name_access(
        db,
        viewer,
        mask.masked_ids,
        organization_ids=organization_ids,
        project_id=project_id,
    )
    revealed = set(access.revealed) & set(mask.masked_ids)
    if not revealed:
        return mask
    return NameMask(
        mask.lms_ids,
        frozenset(set(mask.masked_ids) - revealed),
        frozenset(set(mask.switch_ids) | revealed),
    )


def _candidates(users_by_id: dict, lms_ids: set, viewer) -> set:
    viewer_id = _viewer_id(viewer)
    return {
        uid
        for uid in lms_ids
        if uid != viewer_id and uid in users_by_id and prefers_pseudonym(users_by_id[uid])
    }


def _pseudonym_candidates(users_by_id: dict, viewer) -> set:
    """Every user in ``users_by_id`` but the viewer who shows their
    pseudonym by default (the candidate set for a public visitor)."""
    viewer_id = _viewer_id(viewer)
    return {
        uid
        for uid, user in users_by_id.items()
        if uid != viewer_id and prefers_pseudonym(user)
    }


async def public_visitor_project_ids(db, viewer, project_ids: Iterable[Any]) -> set:
    """The projects among ``project_ids`` that ``viewer`` sees as a visitor:
    the public ones the viewer may not edit, and those the viewer reaches
    only below the full tier (:func:`outside_full_tier_project_ids`).

    On those, every user who prefers their pseudonym is masked for the
    viewer (module docstring). Editors (creator, superadmins, editor-tier
    org members, LMS staff) and full-tier members of a non-public project
    keep the LMS-only rule.
    """
    ids = _clean(project_ids)
    if not ids or viewer is None or _is_superadmin(viewer):
        return set()
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from project_models import Project
    from services.project_access import resolve_project_roles_batch_async

    visitor = await outside_full_tier_project_ids(db, viewer, ids)
    projects = (
        (
            await db.execute(
                select(Project)
                .options(selectinload(Project.project_organizations))
                .where(Project.id.in_(ids), Project.is_public.is_(True))
            )
        )
        .scalars()
        .all()
    )
    if projects:
        roles = await resolve_project_roles_batch_async(db, viewer, projects)
        visitor |= {pid for pid, (_role, can_edit) in roles.items() if not can_edit}
    return visitor


async def outside_full_tier_project_ids(db, viewer, project_ids: Iterable[Any]) -> set:
    """The projects among ``project_ids`` that ``viewer`` reaches only at the
    participant tier (joined by share link, enrolled, or an org exam's
    student) or the attempted tier (an own submission after leaving, an
    eviction or the archive; ``services.project_access``). Such a viewer
    never edits the project. Only the joined and attempted projects are
    checked against the full tier: a single one with the per-project
    check, several at once against the viewer's full-tier set and the
    projects they created.
    """
    ids = set(_clean(project_ids))
    if not ids or viewer is None or _is_superadmin(viewer):
        return set()
    from sqlalchemy import select

    from project_models import Project
    from services.project_access import (
        check_project_accessible_async,
        get_accessible_project_ids_async,
        get_attempted_project_ids_async,
        get_participant_project_ids_async,
    )

    uid = _viewer_id(viewer)
    reached = set(await get_participant_project_ids_async(db, uid))
    reached |= await get_attempted_project_ids_async(db, uid)
    reached &= ids
    if len(reached) <= 1:
        return {
            pid
            for pid in reached
            if not await check_project_accessible_async(db, viewer, pid)
        }
    own = (
        await db.execute(
            select(Project.id).where(Project.id.in_(reached), Project.created_by == uid)
        )
    ).scalars().all()
    full = await get_accessible_project_ids_async(db, viewer)
    return reached - {str(pid) for pid in [*own, *(full or ())]}


async def is_public_visitor(db, viewer, project_id: Any) -> bool:
    """Whether ``viewer`` sees ``project_id`` as a visitor: a public
    project's, a participant or one who only keeps an own submission
    (:func:`public_visitor_project_ids`)."""
    return bool(await public_visitor_project_ids(db, viewer, [project_id]))


def _by_id(users: Iterable[Any]) -> dict:
    return {str(u.id): u for u in users if u is not None and getattr(u, "id", None)}


async def org_name_mask(
    db, users: Iterable[Any], *, viewer, admin_org_ids: Iterable[str] = ()
) -> NameMask:
    """Mask for an org-scoped list of ORM users (see module docstring)."""
    users_by_id = _by_id(users)
    lms = await lms_account_ids(db, users_by_id)
    candidates = _candidates(users_by_id, lms, viewer)
    masked = await masked_org_member_ids(
        db, candidates, viewer=viewer, admin_org_ids=admin_org_ids
    )
    return NameMask(frozenset(lms), frozenset(masked))


async def project_name_mask(
    db,
    users: Iterable[Any],
    *,
    viewer,
    project_id: str,
    lms_ids: Optional[Iterable[Any]] = None,
) -> NameMask:
    """Mask for a project-scoped list of ORM users (see module docstring).

    ``lms_ids``: the caller's answer of :func:`lms_account_ids` for (at
    least) these users, so it is not asked again.
    """
    users_by_id = _by_id(users)
    if lms_ids is None:
        lms = await lms_account_ids(db, users_by_id)
    else:
        lms = {str(uid) for uid in lms_ids} & set(users_by_id)
    candidates = _candidates(users_by_id, lms, viewer)
    if users_by_id and await is_public_visitor(db, viewer, project_id):
        candidates |= _pseudonym_candidates(users_by_id, viewer)
    if not candidates or _is_superadmin(viewer):
        return NameMask(frozenset(lms), frozenset())
    ids = sorted(candidates)

    def _revealed(sync_db) -> set:
        found: set = set()
        for chunk in _chunks(ids):
            found |= extensions.project_real_name_user_ids(
                sync_db, viewer, project_id, chunk
            )
        return found

    revealed = await db.run_sync(_revealed)
    mask = NameMask(frozenset(lms), frozenset(candidates - set(revealed)))
    return await apply_real_name_switches(db, mask, viewer, project_id=project_id)


async def project_name_masks(
    db,
    users_by_project: dict,
    *,
    viewer,
    lms_ids: Optional[Iterable[Any]] = None,
) -> dict:
    """:func:`project_name_mask` for many projects with one hook call.

    ``users_by_project`` maps project ids to their ORM users (for example
    each project's creator). Returns a :class:`NameMask` per project id.
    ``lms_ids`` as in :func:`project_name_mask`; without it one lookup
    covers every user of every project.
    """
    by_project = {
        str(pid): _by_id(users) for pid, users in (users_by_project or {}).items() if pid
    }
    if lms_ids is None:
        every = set()
        for users_by_id in by_project.values():
            every |= set(users_by_id)
        lms_all = await lms_account_ids(db, every)
    else:
        lms_all = {str(uid) for uid in lms_ids}
    lms_by_project = {
        pid: lms_all & set(users_by_id) for pid, users_by_id in by_project.items()
    }
    candidates = {
        pid: _candidates(users_by_id, lms_by_project[pid], viewer)
        for pid, users_by_id in by_project.items()
    }
    public = await public_visitor_project_ids(
        db, viewer, [pid for pid, users_by_id in by_project.items() if users_by_id]
    )
    for pid in public:
        candidates[pid] |= _pseudonym_candidates(by_project[pid], viewer)
    wanted = {pid: sorted(ids) for pid, ids in candidates.items() if ids}
    revealed: dict = {}
    if wanted and not _is_superadmin(viewer):
        revealed = await db.run_sync(
            lambda sync_db: extensions.projects_real_name_user_ids(
                sync_db, viewer, wanted
            )
        )
    masks = {}
    for pid in by_project:
        lms = frozenset(lms_by_project[pid])
        if _is_superadmin(viewer):
            masks[pid] = NameMask(lms, frozenset())
            continue
        shown = set(revealed.get(pid) or ())
        masks[pid] = NameMask(lms, frozenset(candidates[pid] - shown))
    if any(m.masked_ids for m in masks.values()) and await viewer_has_switch_async(
        db, viewer
    ):
        for pid, mask in masks.items():
            masks[pid] = await apply_real_name_switches(db, mask, viewer, project_id=pid)
    return masks
