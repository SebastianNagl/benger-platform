"""
Reusable FastAPI dependencies for project-scoped routers.

The project routers repeat a near-identical access preamble dozens of times::

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not check_project_accessible(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")

``require_project_access`` factors that preamble into a single FastAPI
dependency. It loads the project, runs the existing
``check_project_accessible`` authorization helper, raises the same 404/403
status codes with the same messages, and hands the resolved objects back to the
handler via a small :class:`ProjectAccess` container — so adopting it changes
neither behavior nor the HTTP contract.

Authorization semantics are intentionally unchanged: this dependency only calls
the canonical ``check_project_accessible`` (and, when ``min_role="edit"``,
``check_user_can_edit_project``; when ``min_role="admin"``,
``check_user_can_administer_project``) that live in
``services/project_access.py``. It adds no new policy of its own.

Adoption note: several existing project endpoints have unit tests that patch the
authorization helpers on the *handler's own module* (e.g.
``@patch("routers.projects.tasks.check_project_accessible")``). Because this
dependency calls the helper from ``routers.projects.deps`` instead, those
endpoints cannot adopt the dependency without also re-pointing their test
patches. New endpoints (and any endpoint whose tests patch
``routers.projects.deps.*`` or go through the real authorization path) can use it
as a clean drop-in.
"""

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import require_user
from database import get_async_db
from project_models import Project

from services.project_access import (
    check_project_accessible_async,
    check_user_can_administer_project_async,
    check_user_can_edit_project_async,
    get_project_access_tier_async,
)

#: The ``min_role`` levels above plain read access.
_STAFF_LEVELS = ("edit", "admin")


class ProjectAccess:
    """Resolved project-access context returned by ``require_project_access``.

    Attributes:
        project: The loaded :class:`Project` (guaranteed non-None).
        user: The authenticated user.
    """

    __slots__ = ("project", "user", "tier")

    def __init__(self, project: Project, user, tier: str = "full"):
        self.project = project
        self.user = user
        # "full" (check_project_accessible), "participant" (narrow tier) or
        # "attempted" (read-only: own submission) — the latter two only when
        # the dependency was built with allow_participant=True. Handlers that
        # WRITE behind allow_participant must call require_write_tier(tier).
        self.tier = tier


def require_project_access(
    min_role: str = "view",
    *,
    not_found_detail: str = "Project not found",
    access_denied_detail: str = "Access denied",
    edit_denied_detail: str = "You don't have permission to edit this project",
    allow_participant: bool = False,
):
    """Build a FastAPI dependency that enforces project access.

    Args:
        min_role: ``"view"`` (default) checks read access via
            ``check_project_accessible``; ``"edit"`` additionally requires
            the contribute check ``check_user_can_edit_project`` (staff who
            read everything and grade); ``"admin"`` instead requires
            ``check_user_can_administer_project`` (settings, setup, members,
            runs: never a CONTRIBUTOR on an organization project). All
            decide from every active org membership.
        not_found_detail: Detail message for the 404 when the project is absent.
        access_denied_detail: Detail message for the 403 on failed read access.
        edit_denied_detail: Detail message for the 403 on failed edit access.
        allow_participant: when True (view only), consented share members /
            entitled students / org-exam participants pass with
            ``ProjectAccess.tier == "participant"`` — the explicit allow-list
            for solver endpoints — and users with an own non-cancelled
            annotation pass with ``tier == "attempted"`` (read-only; the
            handler scopes to their own tasks and refuses writes via
            ``require_write_tier``). Never combined with ``min_role="edit"``
            or ``"admin"``.

    Returns:
        A dependency callable yielding a :class:`ProjectAccess`. It raises
        ``HTTPException`` 404 / 403 with the same status codes and (by default)
        the same messages the inline preamble used.
    """

    async def _dependency(
        project_id: str,
        current_user=Depends(require_user),
        db: AsyncSession = Depends(get_async_db),
    ) -> ProjectAccess:
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
        if not project:
            raise HTTPException(status_code=404, detail=not_found_detail)
        # Soft-deleted projects don't exist for non-superadmins (093).
        if getattr(project, "deleted_at", None) is not None and not current_user.is_superadmin:
            raise HTTPException(status_code=404, detail=not_found_detail)

        tier = "full"
        if allow_participant and min_role not in _STAFF_LEVELS:
            tier = await get_project_access_tier_async(
                db, current_user, project_id, project=project
            )
            if tier is None:
                raise HTTPException(status_code=403, detail=access_denied_detail)
        elif not await check_project_accessible_async(
            db, current_user, project_id, project=project
        ):
            raise HTTPException(status_code=403, detail=access_denied_detail)

        if min_role == "edit" and not await check_user_can_edit_project_async(
            db, current_user, project_id
        ):
            raise HTTPException(status_code=403, detail=edit_denied_detail)
        if min_role == "admin" and not await check_user_can_administer_project_async(
            db, current_user, project_id
        ):
            raise HTTPException(status_code=403, detail=edit_denied_detail)

        return ProjectAccess(project=project, user=current_user, tier=tier)

    return _dependency
