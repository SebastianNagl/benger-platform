"""Who sees real names because an admin turned a real-name switch on.

Accounts are shown by pseudonym (``user_display``). Two switches, both off
by default, let admins see the real names (and emails) of the people they
are responsible for wherever the app would show a pseudonym:

- ``organizations.admins_see_real_names``: the org's admins (an active
  ``ORG_ADMIN`` membership) see the real names of the org's members (active
  memberships). Superadmins see them too while they work in that org.
- ``organization_groups.admins_see_real_names``: the group's admins (group
  role ``ORG_ADMIN``, the group active, an active membership in its org;
  ``org_groups.build_select_admin_group_ids``) see the real names of the
  group's members, in the projects attached to that group, for the members
  who take part in that project (a submission or a task assignment there).

Two limits keep a switch from reaching further than the people an admin is
responsible for, because admins can add people: an org admin can add any
account to the org, a group admin any org member to the group.

- An LMS account of another org's connection (the extended rule D8: such
  an account stays masked even for the admins of an org it also joined)
  is never revealed by a switch; the ``lms_ids`` callable passed in answers
  which accounts are LMS accounts at all (``organization_id=None``) and
  which belong to a given org's connections. Superadmins, who already see
  every name in the lists, are exempt.
- A group switch reveals nobody in org-wide lists, only the group's
  participants in the group's projects: adding someone to the group
  reveals nothing until they take part in a project of the group.

Nobody else gains anything: graders, annotators, contributors and students
keep the names they see today. The one entry point is :func:`resolve`
(viewer, subjects, context; :func:`resolve_async` on an ``AsyncSession``):
which of the subjects the viewer sees by real name because of a switch.
Callers combine it with their own rule, so a user's own ``use_pseudonym``
choice keeps deciding every other view.

Context narrows a switch to the place it was given for:

- ``organization_ids``: the orgs the view is about (an org's member list).
  Only switches of those orgs count. ``None`` means a view without one
  org (a list over the viewer's orgs); then every org switch of the viewer
  counts.
- ``project_id``: a project view. Only switches of the project's attached
  orgs count (``project_organizations``), and only there group switches
  count at all.

Blind grading (the extended Korrektur policy ``hide_names``) is honoured by
the views that grade, which all live in the extended package: they do not
call this module while names are hidden, so an admin who grades in a blind
project grades blind like everyone else.

Plain SQL over platform tables; no fastapi imports, so the api and the
extended package share one implementation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional, Set

SETTING = "admins_see_real_names"

#: ``lms_ids(db, organization_id, user_ids) -> set``: the LMS accounts among
#: ``user_ids`` (``organization_id=None``), or those of that org's own
#: connections. The API passes ``extensions.privacy_protected_member_ids``.
LmsIds = Callable[[Any, Optional[str], list], Set[str]]

__all__ = [
    "SETTING",
    "LmsIds",
    "RealNameAccess",
    "NO_ACCESS",
    "resolve",
    "resolve_async",
    "viewer_has_switch",
    "viewer_has_switch_async",
]


@dataclass(frozen=True)
class RealNameAccess:
    """The subjects a viewer sees by real name because of a switch."""

    revealed: frozenset = field(default_factory=frozenset)

    def reveals(self, user_id: Any) -> bool:
        return bool(user_id) and str(user_id) in self.revealed

    def __bool__(self) -> bool:
        return bool(self.revealed)


NO_ACCESS = RealNameAccess()

# Ids per statement: asyncpg refuses more than 32767 bind parameters.
_CHUNK = 5000


def _clean(ids: Optional[Iterable[Any]]) -> list:
    return sorted({str(i) for i in (ids or ()) if i})


def _chunks(ids: list) -> list:
    return [ids[i : i + _CHUNK] for i in range(0, len(ids), _CHUNK)]


def _viewer_id(viewer: Any) -> str:
    return str(getattr(viewer, "id", "") or "") if viewer is not None else ""


def _is_superadmin(viewer: Any) -> bool:
    return bool(viewer is not None and getattr(viewer, "is_superadmin", False) is True)


# --------------------------------------------------------------------------- #
# SQL
# --------------------------------------------------------------------------- #
def _project_attachments(db, project_id: str) -> list:
    """``(organization_id, group_id)`` rows of the project's attachments."""
    from sqlalchemy import select

    from project_models import ProjectOrganization

    return [
        (str(org_id), str(group_id) if group_id else None)
        for org_id, group_id in db.execute(
            select(
                ProjectOrganization.organization_id, ProjectOrganization.group_id
            ).where(ProjectOrganization.project_id == str(project_id))
        ).all()
    ]


def _switched_org_ids(db, viewer, organization_ids: Optional[list]) -> list:
    """Orgs whose switch is on and which the viewer administers (any such
    org for a superadmin)."""
    from sqlalchemy import select

    from models import Organization, OrganizationMembership, OrganizationRole

    stmt = select(Organization.id).where(Organization.admins_see_real_names.is_(True))
    if organization_ids is not None:
        stmt = stmt.where(Organization.id.in_(organization_ids))
    if not _is_superadmin(viewer):
        stmt = stmt.where(
            Organization.id.in_(
                select(OrganizationMembership.organization_id).where(
                    OrganizationMembership.user_id == _viewer_id(viewer),
                    OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
                    OrganizationMembership.is_active.is_(True),
                )
            )
        )
    return _clean(db.execute(stmt).scalars().all())


def _switched_group_ids(db, viewer, group_ids: list) -> Dict[str, str]:
    """Of ``group_ids``, the groups whose switch is on and which the viewer
    administers: ``{group_id: organization_id}``."""
    from sqlalchemy import select

    from models import OrganizationGroup
    from org_groups import build_select_admin_group_ids

    if not group_ids:
        return {}
    rows = db.execute(
        select(OrganizationGroup.id, OrganizationGroup.organization_id).where(
            OrganizationGroup.id.in_(group_ids),
            OrganizationGroup.admins_see_real_names.is_(True),
            OrganizationGroup.id.in_(build_select_admin_group_ids(_viewer_id(viewer))),
        )
    ).all()
    return {str(gid): str(oid) for gid, oid in rows}


def _org_members(db, organization_id: str, subjects: list) -> set:
    from sqlalchemy import select

    from models import OrganizationMembership

    found: set = set()
    for chunk in _chunks(subjects):
        found |= {
            str(uid)
            for uid in db.execute(
                select(OrganizationMembership.user_id).where(
                    OrganizationMembership.organization_id == organization_id,
                    OrganizationMembership.is_active.is_(True),
                    OrganizationMembership.user_id.in_(chunk),
                )
            ).scalars()
        }
    return found


def _group_members(db, group_id: str, organization_id: str, subjects: list) -> set:
    """Members of the group with an active membership in its org."""
    from sqlalchemy import select

    from models import OrganizationGroupMembership, OrganizationMembership

    found: set = set()
    for chunk in _chunks(subjects):
        found |= {
            str(uid)
            for uid in db.execute(
                select(OrganizationGroupMembership.user_id)
                .join(
                    OrganizationMembership,
                    (OrganizationMembership.user_id == OrganizationGroupMembership.user_id)
                    & (OrganizationMembership.organization_id == organization_id),
                )
                .where(
                    OrganizationGroupMembership.group_id == group_id,
                    OrganizationMembership.is_active.is_(True),
                    OrganizationGroupMembership.user_id.in_(chunk),
                )
            ).scalars()
        }
    return found


def _participants(db, project_id: str, subjects: list) -> set:
    """Subjects with a submission or a task assignment in the project."""
    from sqlalchemy import select, union

    from project_models import Annotation, Task, TaskAssignment

    found: set = set()
    for chunk in _chunks(subjects):
        stmt = union(
            select(Annotation.completed_by).where(
                Annotation.project_id == str(project_id),
                Annotation.completed_by.in_(chunk),
            ),
            select(TaskAssignment.user_id)
            .join(Task, Task.id == TaskAssignment.task_id)
            .where(
                Task.project_id == str(project_id),
                TaskAssignment.user_id.in_(chunk),
            ),
        )
        found |= {str(uid) for uid in db.execute(stmt).scalars() if uid}
    return found


def _drop_foreign_lms(db, lms_ids: LmsIds, by_org: Dict[str, set]) -> set:
    """Union of ``by_org``'s users minus, per org, the LMS accounts that do
    not belong to that org's own connections."""
    every = sorted(set().union(*by_org.values())) if by_org else []
    if not every:
        return set()
    lms_any = {str(u) for u in (lms_ids(db, None, every) or ())}
    kept: set = set()
    for org_id, users in by_org.items():
        lms_here = sorted(users & lms_any)
        own = {str(u) for u in (lms_ids(db, org_id, lms_here) or ())} if lms_here else set()
        kept |= users - (lms_any - own)
    return kept


# --------------------------------------------------------------------------- #
# Entry points
# --------------------------------------------------------------------------- #
def resolve(
    db,
    viewer,
    subject_ids: Iterable[Any],
    *,
    lms_ids: LmsIds,
    organization_ids: Optional[Iterable[Any]] = None,
    project_id: Optional[str] = None,
) -> RealNameAccess:
    """Which of ``subject_ids`` ``viewer`` sees by real name because of a
    switch (module docstring). Sync ``Session``."""
    subjects = _clean(subject_ids)
    if viewer is None or not subjects:
        return NO_ACCESS
    orgs = None if organization_ids is None else _clean(organization_ids)
    attachments: list = []
    if project_id:
        attachments = _project_attachments(db, project_id)
        project_orgs = _clean(org for org, _group in attachments)
        orgs = project_orgs if orgs is None else sorted(set(orgs) & set(project_orgs))
    if orgs is not None and not orgs:
        return NO_ACCESS

    by_org: Dict[str, set] = {}
    for org_id in _switched_org_ids(db, viewer, orgs):
        members = _org_members(db, org_id, subjects)
        if members:
            by_org.setdefault(org_id, set()).update(members)

    if project_id:
        attached_groups = _clean(
            group for org, group in attachments if group and org in set(orgs or ())
        )
        groups = _switched_group_ids(db, viewer, attached_groups)
        if groups:
            taking_part = sorted(_participants(db, project_id, subjects))
            for group_id, org_id in groups.items():
                members = (
                    _group_members(db, group_id, org_id, taking_part) if taking_part else set()
                )
                if members:
                    by_org.setdefault(org_id, set()).update(members)

    if not by_org:
        return NO_ACCESS
    if _is_superadmin(viewer):
        return RealNameAccess(frozenset(set().union(*by_org.values())))
    return RealNameAccess(frozenset(_drop_foreign_lms(db, lms_ids, by_org)))


def viewer_has_switch(db, viewer) -> bool:
    """Whether any switch could reveal a name to ``viewer`` (a cheap check
    before resolving many contexts)."""
    if viewer is None:
        return False
    if _switched_org_ids(db, viewer, None):
        return True
    from sqlalchemy import select

    from models import OrganizationGroup
    from org_groups import build_select_admin_group_ids

    return bool(
        db.execute(
            select(OrganizationGroup.id)
            .where(
                OrganizationGroup.admins_see_real_names.is_(True),
                OrganizationGroup.id.in_(build_select_admin_group_ids(_viewer_id(viewer))),
            )
            .limit(1)
        ).first()
    )


async def resolve_async(
    db,
    viewer,
    subject_ids: Iterable[Any],
    *,
    lms_ids: LmsIds,
    organization_ids: Optional[Iterable[Any]] = None,
    project_id: Optional[str] = None,
) -> RealNameAccess:
    """:func:`resolve` on an ``AsyncSession`` (through ``run_sync``)."""
    subjects = _clean(subject_ids)
    if viewer is None or not subjects:
        return NO_ACCESS
    return await db.run_sync(
        lambda sync_db: resolve(
            sync_db,
            viewer,
            subjects,
            lms_ids=lms_ids,
            organization_ids=organization_ids,
            project_id=project_id,
        )
    )


async def viewer_has_switch_async(db, viewer) -> bool:
    """:func:`viewer_has_switch` on an ``AsyncSession``."""
    if viewer is None:
        return False
    return await db.run_sync(lambda sync_db: viewer_has_switch(sync_db, viewer))
