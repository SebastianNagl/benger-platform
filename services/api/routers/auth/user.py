"""Auth: user info and profile handlers."""
import asyncio

from auth_module import email_change
from database import commit_keeping_loaded
from services import auth_rate_limit

from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def get_user_primary_role(user: User, db: Session) -> Optional[str]:
    """Get the user's primary organization role.

    Returns:
        The user's organization role (ORG_ADMIN, CONTRIBUTOR, ANNOTATOR) or None if no memberships.
        Does NOT return 'superadmin' - that's tracked separately via is_superadmin flag.
    """
    from models import OrganizationMembership

    # Get active organization memberships for the user
    memberships = (
        db.query(OrganizationMembership)
        .filter(OrganizationMembership.user_id == user.id, OrganizationMembership.is_active == True)  # noqa: E712
        .all()
    )

    if not memberships:
        return None

    # If user has multiple memberships, prioritize by role hierarchy
    # ORG_ADMIN > CONTRIBUTOR > ANNOTATOR
    for role in ['ORG_ADMIN', 'CONTRIBUTOR', 'ANNOTATOR']:
        if any(m.role.value == role for m in memberships):
            return role

    # Fallback to first membership's role
    return memberships[0].role.value if memberships else None


async def get_user_primary_role_async(user: User, db: AsyncSession) -> Optional[str]:
    """Async twin of :func:`get_user_primary_role`."""
    from models import OrganizationMembership

    result = await db.execute(
        select(OrganizationMembership).where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.is_active == True,  # noqa: E712
        )
    )
    memberships = result.scalars().all()

    if not memberships:
        return None

    for role in ['ORG_ADMIN', 'CONTRIBUTOR', 'ANNOTATOR']:
        if any(m.role.value == role for m in memberships):
            return role

    return memberships[0].role.value if memberships else None


# Shared with the lean auth User builder (db_user_to_user); kept under the old
# name so the routers.auth re-export and existing patch paths stay valid.
from auth_module.serialization import ensure_dict as _ensure_dict  # noqa: E402,F401
from auth_module.serialization import iso_or_none as _iso_or_none  # noqa: E402


def _str_or_none(value) -> Optional[str]:
    return value if isinstance(value, str) else None


def _profile_kwargs(db_user, *, role) -> dict:
    """The full UserProfile field mapping from a DB user — the single source of
    truth shared by the sync and async builders (which differ ONLY in how they
    resolve ``role``). Keeping this in one place stops GET (sync/async) and PUT
    /profile from drifting across the ~40 fields.
    """
    return dict(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        pending_email=_str_or_none(getattr(db_user, "pending_email", None)),
        pending_email_sent_at=_iso_or_none(getattr(db_user, "pending_email_sent_at", None)),
        role=role,
        is_superadmin=db_user.is_superadmin,
        is_active=db_user.is_active,
        created_at=(db_user.created_at.isoformat() if db_user.created_at else None),
        updated_at=(db_user.updated_at.isoformat() if db_user.updated_at else None),
        # Pseudonymization fields (Issue #790)
        pseudonym=getattr(db_user, "pseudonym", None),
        use_pseudonym=getattr(db_user, "use_pseudonym", True),
        # Demographic fields
        age=getattr(db_user, "age", None),
        job=getattr(db_user, "job", None),
        years_of_experience=getattr(db_user, "years_of_experience", None),
        # Legal expertise fields
        legal_expertise_level=getattr(db_user, "legal_expertise_level", None),
        german_proficiency=getattr(db_user, "german_proficiency", None),
        degree_program_type=getattr(db_user, "degree_program_type", None),
        current_semester=getattr(db_user, "current_semester", None),
        legal_specializations=getattr(db_user, "legal_specializations", None),
        # German state exam fields
        german_state_exams_count=getattr(db_user, "german_state_exams_count", None),
        german_state_exams_data=getattr(db_user, "german_state_exams_data", None),
        # Issue #1206 fields
        gender=getattr(db_user, "gender", None),
        subjective_competence_civil=getattr(db_user, "subjective_competence_civil", None),
        subjective_competence_public=getattr(db_user, "subjective_competence_public", None),
        subjective_competence_criminal=getattr(db_user, "subjective_competence_criminal", None),
        grade_zwischenpruefung=getattr(db_user, "grade_zwischenpruefung", None),
        grade_vorgeruecktenubung=getattr(db_user, "grade_vorgeruecktenubung", None),
        grade_first_staatsexamen=getattr(db_user, "grade_first_staatsexamen", None),
        grade_second_staatsexamen=getattr(db_user, "grade_second_staatsexamen", None),
        ati_s_scores=_ensure_dict(getattr(db_user, "ati_s_scores", None)),
        ptt_a_scores=_ensure_dict(getattr(db_user, "ptt_a_scores", None)),
        ki_experience_scores=_ensure_dict(getattr(db_user, "ki_experience_scores", None)),
        mandatory_profile_completed=getattr(db_user, "mandatory_profile_completed", None),
        profile_confirmed_at=(
            db_user.profile_confirmed_at.isoformat()
            if getattr(db_user, "profile_confirmed_at", None)
            else None
        ),
        # Extended student experience (issue #35): persisted view-mode hint.
        preferred_ui_mode=getattr(db_user, "preferred_ui_mode", None),
        vertretbar_onboarding_completed_at=(
            db_user.vertretbar_onboarding_completed_at.isoformat()
            if getattr(db_user, "vertretbar_onboarding_completed_at", None)
            else None
        ),
        # Exam interface layout preference (extended): the complete stored
        # object or None (= classic default).
        exam_layout_prefs=_ensure_dict(getattr(db_user, "exam_layout_prefs", None)),
        exam_bundesland=getattr(db_user, "exam_bundesland", None),
        onboarding_state=_ensure_dict(getattr(db_user, "onboarding_state", None)),
    )


def _build_user_profile_response(db_user, db: Session) -> UserProfile:
    """Build a UserProfile response from a database user object (sync role lookup).
    The field mapping lives in :func:`_profile_kwargs` so GET and PUT /profile
    can't drift.
    """
    return UserProfile(**_profile_kwargs(db_user, role=get_user_primary_role(db_user, db)))


async def _build_user_profile_response_async(db_user, db: AsyncSession) -> UserProfile:
    """Async twin of :func:`_build_user_profile_response` — same mapping (via
    :func:`_profile_kwargs`), only the role lookup is async, so the large field
    mapping is genuinely shared, not duplicated.
    """
    role = await get_user_primary_role_async(db_user, db)
    return UserProfile(**_profile_kwargs(db_user, role=role))


async def _get_me_pref_extras(user_id: str, db: AsyncSession) -> dict:
    """Preference columns surfaced on the user-hydration endpoints
    (/auth/me[/contexts]) that ``require_user``'s lean Pydantic user doesn't
    carry: the Vertretbar plan-choice greeting stamp (the one-time
    VertretbarPlanModal gates on it), the exam interface layout preference
    (the labeling hosts resolve it from the boot fetch, no second request),
    the exam Bundesland and the first-visit onboarding progress (the extended
    onboarding decides on boot whether to greet), and the display-name fields: ``pseudonym``, ``use_pseudonym`` and
    ``is_lms_account`` (an LMS launch created the account, so its login name
    is generated; the header then shows the pseudonym instead. An existing
    account linked to an LMS identity by proof keeps its own header).

    One indexed-PK lookup for the columns plus one indexed lookup on the LMS
    link table — not one per field.
    """
    from lms_name_masking import is_lms_provisioned_account
    from models import User as DBUser

    row = (
        await db.execute(
            select(
                DBUser.vertretbar_onboarding_completed_at,
                DBUser.exam_layout_prefs,
                DBUser.pseudonym,
                DBUser.use_pseudonym,
                DBUser.exam_bundesland,
                DBUser.onboarding_state,
            ).where(DBUser.id == str(user_id))
        )
    ).one_or_none()
    (
        onboarding_ts,
        exam_layout,
        pseudonym,
        use_pseudonym,
        exam_bundesland,
        onboarding_state,
    ) = tuple(row) if row else (None,) * 6
    return {
        "vertretbar_onboarding_completed_at": _iso_or_none(onboarding_ts),
        "exam_layout_prefs": _ensure_dict(exam_layout),
        "exam_bundesland": exam_bundesland,
        "onboarding_state": _ensure_dict(onboarding_state),
        "pseudonym": pseudonym,
        # NULL means the column default (pseudonym on).
        "use_pseudonym": True if use_pseudonym is None else bool(use_pseudonym),
        "is_lms_account": (
            await is_lms_provisioned_account(db, str(user_id)) if row else False
        ),
    }


@router.get("/me")
async def get_current_user(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get current authenticated user with organization role"""
    user_role = await get_user_primary_role_async(current_user, db)

    user_dict = {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "email_verified": current_user.email_verified,
        "name": current_user.name,
        "is_superadmin": current_user.is_superadmin,
        "is_active": current_user.is_active,
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
        "role": user_role,
        **(await _get_me_pref_extras(current_user.id, db)),
    }

    return user_dict


@router.get("/me/contexts")
async def get_user_contexts(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get current user info and organization contexts in a single call.

    Combines GET /auth/me and GET /organizations/ into one response,
    reducing page load from 2 API calls to 1.
    """
    from sqlalchemy import func

    from org_jurisdiction import is_valid_jurisdiction, org_jurisdiction

    from models import (
        Organization,
        OrganizationGroup,
        OrganizationGroupMembership,
        OrganizationMembership,
    )

    # The caller's own group memberships, keyed by org — lets the frontend
    # permission layer (canManageGroup, group pickers) decide without extra
    # fetches. One joined query regardless of org count.
    group_rows = (
        await db.execute(
            select(
                OrganizationGroup.organization_id,
                OrganizationGroup.id,
                OrganizationGroup.name,
                OrganizationGroup.is_active,
                OrganizationGroupMembership.role,
            )
            .join(
                OrganizationGroupMembership,
                OrganizationGroupMembership.group_id == OrganizationGroup.id,
            )
            .where(OrganizationGroupMembership.user_id == current_user.id)
        )
    ).all()
    groups_by_org: dict = {}
    for org_id, gid, gname, g_active, group_role in group_rows:
        groups_by_org.setdefault(org_id, []).append(
            {
                "id": gid,
                "name": gname,
                "is_active": bool(g_active),
                # The caller's role in this group: 'ORG_ADMIN' | 'CONTRIBUTOR'
                # | 'ANNOTATOR' (independent of the org role).
                "role": getattr(group_role, "value", group_role),
            }
        )

    # Build user dict (same as /me)
    user_role = await get_user_primary_role_async(current_user, db)
    user_dict = {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "email_verified": current_user.email_verified,
        "name": current_user.name,
        "is_superadmin": current_user.is_superadmin,
        "is_active": current_user.is_active,
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
        "role": user_role,
        **(await _get_me_pref_extras(current_user.id, db)),
    }

    # Build organization contexts
    if current_user.is_superadmin:
        organizations = (
            await db.execute(
                select(Organization)
                .where(Organization.is_active == True)  # noqa: E712
                .order_by(func.lower(Organization.name), Organization.id)
            )
        ).scalars().all()

        member_counts = dict(
            (
                await db.execute(
                    select(
                        OrganizationMembership.organization_id,
                        func.count(OrganizationMembership.id),
                    )
                    .where(OrganizationMembership.is_active == True)  # noqa: E712
                    .group_by(OrganizationMembership.organization_id)
                )
            ).all()
        )

        user_roles = dict(
            (
                await db.execute(
                    select(
                        OrganizationMembership.organization_id, OrganizationMembership.role
                    ).where(
                        OrganizationMembership.user_id == current_user.id,
                        OrganizationMembership.is_active == True,  # noqa: E712
                    )
                )
            ).all()
        )

        org_entries = [
            {
                "id": org.id,
                "name": org.name,
                "display_name": org.display_name,
                "slug": org.slug,
                "description": org.description,
                "is_active": org.is_active,
                "role": user_roles[org.id].value if org.id in user_roles else None,
                "member_count": member_counts.get(org.id, 0),
                "groups": groups_by_org.get(org.id, []),
                # Picks the wizard's jurisdiction-specific project types.
                "jurisdiction": org_jurisdiction(org.settings),
            }
            for org in organizations
        ]
    else:
        user_orgs_with_roles = (
            await db.execute(
                select(Organization, OrganizationMembership.role)
                .join(
                    OrganizationMembership,
                    Organization.id == OrganizationMembership.organization_id,
                )
                .where(
                    OrganizationMembership.user_id == current_user.id,
                    OrganizationMembership.is_active == True,  # noqa: E712
                    Organization.is_active == True,  # noqa: E712
                )
                .order_by(func.lower(Organization.name), Organization.id)
            )
        ).all()

        org_ids = [org.id for org, _ in user_orgs_with_roles]
        member_counts = {}
        if org_ids:
            member_counts = dict(
                (
                    await db.execute(
                        select(
                            OrganizationMembership.organization_id,
                            func.count(OrganizationMembership.id),
                        )
                        .where(
                            OrganizationMembership.organization_id.in_(org_ids),
                            OrganizationMembership.is_active == True,  # noqa: E712
                        )
                        .group_by(OrganizationMembership.organization_id)
                    )
                ).all()
            )

        org_entries = [
            {
                "id": org.id,
                "name": org.name,
                "display_name": org.display_name,
                "slug": org.slug,
                "description": org.description,
                "is_active": org.is_active,
                "role": role.value if role else None,
                "member_count": member_counts.get(org.id, 0),
                "groups": groups_by_org.get(org.id, []),
                # Picks the wizard's jurisdiction-specific project types.
                "jurisdiction": org_jurisdiction(org.settings),
            }
            for org, role in user_orgs_with_roles
        ]

    # Group jurisdiction overrides per org (only groups that set one): the
    # wizard offers a group-scoped project its group's project types, also
    # for groups the caller is not in (org admins may target any group).
    group_jurisdictions: dict = {}
    entry_org_ids = [entry["id"] for entry in org_entries]
    if entry_org_ids:
        override_rows = (
            await db.execute(
                select(
                    OrganizationGroup.organization_id,
                    OrganizationGroup.id,
                    OrganizationGroup.jurisdiction,
                ).where(
                    OrganizationGroup.organization_id.in_(entry_org_ids),
                    OrganizationGroup.jurisdiction.is_not(None),
                )
            )
        ).all()
        for org_id, gid, value in override_rows:
            if is_valid_jurisdiction(value):
                group_jurisdictions.setdefault(org_id, {})[gid] = value
    for entry in org_entries:
        entry["group_jurisdictions"] = group_jurisdictions.get(entry["id"], {})

    return {
        "user": user_dict,
        "organizations": org_entries,
        "private_mode_available": True,
    }


@router.get("/verify")
async def verify_token_endpoint(current_user: User = Depends(require_user)):
    """Verify if token is valid"""
    return {"valid": True, "user": current_user}


@router.get("/profile", response_model=UserProfile)
async def get_user_profile(
    current_user: User = Depends(require_user), db: AsyncSession = Depends(get_async_db)
):
    """Get current user's profile information"""
    try:
        from models import User as DBUser

        user_id = str(current_user.id)
        logger.debug(f"Fetching profile for user ID: {user_id}")

        db_user = (
            await db.execute(select(DBUser).where(DBUser.id == user_id))
        ).scalar_one_or_none()

        if not db_user:
            logger.warning(f"User not found in database: {user_id}")
            user_role = await get_user_primary_role_async(current_user, db)
            return UserProfile(
                id=current_user.id,
                username=current_user.username,
                email=current_user.email,
                name=current_user.name,
                role=user_role,
                is_superadmin=current_user.is_superadmin,
                is_active=current_user.is_active,
                created_at=(
                    current_user.created_at.isoformat()
                    if hasattr(current_user, "created_at") and current_user.created_at
                    else None
                ),
                updated_at=None,
            )

        # Validate that we got the correct user
        if str(db_user.id) != user_id:
            logger.error(f"User ID mismatch! Requested: {user_id}, Got: {db_user.id}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: User data mismatch"
            )

        return await _build_user_profile_response_async(db_user, db)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching user profile for {current_user.id}: {e}")
        user_role = await get_user_primary_role_async(current_user, db)
        return UserProfile(
            id=current_user.id,
            username=current_user.username,
            email=current_user.email,
            name=current_user.name,
            role=user_role,
            is_superadmin=current_user.is_superadmin,
            is_active=True,
            created_at=None,
            updated_at=None,
        )


@router.put("/profile", response_model=UserProfile)
async def update_profile(
    profile_data: UserUpdate,
    request: Request,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Update current user's profile information.

    A new email address does not replace the login address: it is stored as
    ``pending_email`` and a confirmation link is mailed to it
    (``auth_module.email_change``). The response carries ``pending_email``
    and ``pending_email_sent_at`` (None when the mail could not be sent).

    The DB work stays on the SYNC lane (in a worker thread):
    ``update_user_profile`` carries profile-history snapshotting /
    mandatory-field side effects and has no async twin. The read profile
    endpoints (/profile GET, /me, /me/contexts, history, status, confirm) are
    on the async lane.
    """
    from models import User as DBUser

    db_user = await asyncio.to_thread(
        lambda: db.query(DBUser).filter(DBUser.id == current_user.id).first()
    )
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Validate a requested address before anything is saved.
    new_email = None
    if profile_data.email is not None:
        new_email = await asyncio.to_thread(
            email_change.requested_email_change, db, db_user, profile_data.email
        )
    if new_email:
        await asyncio.to_thread(_enforce_email_change_mail_limits, request, db_user, new_email)

    updated_user = await asyncio.to_thread(
        update_user_profile,
        db=db,
        user_id=current_user.id,
        name=profile_data.name,
        use_pseudonym=profile_data.use_pseudonym,
        age=profile_data.age,
        job=profile_data.job,
        years_of_experience=profile_data.years_of_experience,
        legal_expertise_level=profile_data.legal_expertise_level,
        german_proficiency=profile_data.german_proficiency,
        degree_program_type=profile_data.degree_program_type,
        current_semester=profile_data.current_semester,
        legal_specializations=profile_data.legal_specializations,
        german_state_exams_count=profile_data.german_state_exams_count,
        german_state_exams_data=profile_data.german_state_exams_data,
        exam_bundesland=profile_data.exam_bundesland,
        # Issue #1206: Mandatory profile fields
        gender=profile_data.gender,
        subjective_competence_civil=profile_data.subjective_competence_civil,
        subjective_competence_public=profile_data.subjective_competence_public,
        subjective_competence_criminal=profile_data.subjective_competence_criminal,
        grade_zwischenpruefung=profile_data.grade_zwischenpruefung,
        grade_vorgeruecktenubung=profile_data.grade_vorgeruecktenubung,
        grade_first_staatsexamen=profile_data.grade_first_staatsexamen,
        grade_second_staatsexamen=profile_data.grade_second_staatsexamen,
        ati_s_scores=profile_data.ati_s_scores,
        ptt_a_scores=profile_data.ptt_a_scores,
        ki_experience_scores=profile_data.ki_experience_scores,
    )

    if not updated_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if new_email:
        token = email_change.stage_email_change(updated_user, new_email)
        await asyncio.to_thread(commit_keeping_loaded, db)
        # sync-db-ok: commits via asyncio.to_thread
        await email_change.send_email_change_mail(
            db,
            updated_user,
            token,
            host=_request_host(request),
            language=profile_data.language,
        )

    return await asyncio.to_thread(_build_user_profile_response, updated_user, db)


def _request_host(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    return request.headers.get("x-forwarded-host") or request.headers.get("host")


def _enforce_email_change_mail_limits(request, db_user, new_email: str) -> None:
    """Confirmation mails go to addresses the caller types, so cap them per
    account and per target address (429 ``rate_limited``)."""
    auth_rate_limit.enforce_account_limit(
        request,
        f"user:{db_user.id}",
        auth_rate_limit.EMAIL_CHANGE_MAIL,
        auth_rate_limit.EMAIL_CHANGE_USER_LIMIT,
    )
    auth_rate_limit.enforce_account_limit(
        request,
        new_email,
        auth_rate_limit.EMAIL_CHANGE_MAIL,
        auth_rate_limit.MAIL_ACCOUNT_LIMIT,
    )


@router.put("/me/ui-mode", response_model=UserProfile)
async def update_preferred_ui_mode(
    body: UiModeUpdate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Persist the student/expert view preference (extended, issue #35).

    Deliberately separate from ``PUT /profile``: that path runs
    ``update_user_profile`` (profile-history snapshot + ``profile_confirmed_at``
    / ``mandatory_profile_completed`` side effects) which must NOT fire on a
    view toggle. This is a single-column write, no side effects.

    The stored value is a default HINT only — it is never an authorization
    input. Expert-view access is always recomputed from role/org membership on
    the client every render, so persisting "expert" here can never grant an
    annotator-only user expert access.
    """
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    db_user.preferred_ui_mode = body.preferred_ui_mode
    await db.commit()
    await db.refresh(db_user)

    return await _build_user_profile_response_async(db_user, db)


@router.put("/me/exam-layout", response_model=UserProfile)
async def update_exam_layout_prefs(
    body: ExamLayoutUpdate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Persist the exam interface layout preference (extended).

    Deliberately separate from ``PUT /profile``: that path runs
    ``update_user_profile`` (profile-history snapshot + ``profile_confirmed_at``
    / ``mandatory_profile_completed`` side effects) which must NOT fire on a
    UI preference change. This is a single-column write, no side effects
    (mirrors ``PUT /me/ui-mode``).

    The stored value is always the complete validated object (Pydantic fills
    the panel-position defaults), so a user's modern docking survives classic
    round-trips; ``{"exam_layout_prefs": null}`` clears the column back to the
    never-configured classic default. Purely a display preference — never an
    authorization or exam-integrity input.
    """
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # exclude_none: optional extras (panel widths) only appear in the stored
    # object once actually set — the canonical 4-key shape stays canonical.
    db_user.exam_layout_prefs = (
        body.exam_layout_prefs.model_dump(exclude_none=True)
        if body.exam_layout_prefs is not None
        else None
    )
    await db.commit()
    await db.refresh(db_user)

    return await _build_user_profile_response_async(db_user, db)


@router.put("/me/onboarding", response_model=UserProfile)
async def update_onboarding_state(
    body: OnboardingStateUpdate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Record first-visit onboarding progress (extended setup modal + tours).

    Deep-merges the given keys into ``users.onboarding_state`` so the setup
    modal and each tour write only what they own; ``reset_tours`` drops the
    stored tour versions first (the "restart the tour" action). Separate from
    ``PUT /profile`` for the same reason as ``PUT /me/ui-mode``: no profile
    history side effects for a UI progress marker. Never an authorization
    input.
    """
    from models import User as DBUser
    from utils.json_merge import deep_merge_dicts

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    current = dict(_ensure_dict(db_user.onboarding_state) or {})
    if body.reset_tours:
        current.pop("tours", None)
    patch = body.model_dump(exclude_none=True, exclude={"reset_tours"})
    # A fresh dict so SQLAlchemy sees the plain-JSON column as changed.
    db_user.onboarding_state = deep_merge_dicts(current, patch)
    await db.commit()
    await db.refresh(db_user)

    return await _build_user_profile_response_async(db_user, db)


@router.post("/me/vertretbar-onboarding", response_model=UserProfile)
async def complete_vertretbar_onboarding(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Mark the Vertretbar plan-choice greeting as completed (extended).

    Stamped when the student picks Free or starts the subscription checkout so
    the one-time modal never shows again, on any device. Single-column write,
    no side effects (mirrors ``PUT /me/ui-mode``); idempotent — a repeat call
    just refreshes the timestamp.
    """
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    db_user.vertretbar_onboarding_completed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(db_user)

    return await _build_user_profile_response_async(db_user, db)


@router.post("/complete-profile", response_model=ProfileCompletionResponse)
async def complete_profile(
    profile_data: ProfileCompletionRequest,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Complete profile setup for invited users"""
    from auth_module.user_service import get_password_hash, get_user_by_username_async
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not db_user.created_via_invitation:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Profile completion is only for invited users",
        )

    if db_user.profile_completed:
        return ProfileCompletionResponse(
            success=True,
            message="Profile already completed",
            user_id=str(db_user.id),
            username=db_user.username,
            email=db_user.email,
            profile_completed=True,
            redirect_url="/dashboard",
        )

    from auth_module.user_service import _reject_reserved_username, sanitize_user_input

    _reject_reserved_username(profile_data.username)
    existing_user = await get_user_by_username_async(db, profile_data.username)
    if existing_user and existing_user.id != db_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Username already taken"
        )

    db_user.username = profile_data.username
    db_user.hashed_password = get_password_hash(profile_data.password)
    if profile_data.name:
        # Same sanitiser as signup and profile update.
        db_user.name = sanitize_user_input(profile_data.name)
    db_user.profile_completed = True

    try:
        await db.commit()
        logger.info(f"Profile completed for user {db_user.id}")

        return ProfileCompletionResponse(
            success=True,
            message="Profile completed successfully",
            user_id=str(db_user.id),
            username=db_user.username,
            email=db_user.email,
            profile_completed=True,
            redirect_url="/dashboard",
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Error completing profile for user {db_user.id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to complete profile"
        )


@router.get("/check-profile-status", response_model=ProfileStatusResponse)
async def check_profile_status(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Check if user needs to complete their profile"""
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    has_password = bool(db_user.hashed_password)
    needs_completion = db_user.created_via_invitation and not db_user.profile_completed

    return ProfileStatusResponse(
        user_id=str(db_user.id),
        email=db_user.email,
        profile_completed=db_user.profile_completed,
        created_via_invitation=db_user.created_via_invitation,
        has_password=has_password,
        needs_profile_completion=needs_completion,
        message="Profile completion required" if needs_completion else None,
    )


# === Issue #1206: Mandatory profile endpoints ===


@router.get("/mandatory-profile-status", response_model=MandatoryProfileStatusResponse)
async def get_mandatory_profile_status(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Check mandatory profile completion and re-confirmation status"""
    from auth_module.user_service import check_confirmation_due, get_mandatory_profile_fields
    from models import User as DBUser

    db_user = (
        await db.execute(select(DBUser).where(DBUser.id == str(current_user.id)))
    ).scalar_one_or_none()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    missing_fields = get_mandatory_profile_fields(db_user)
    is_due, next_deadline = check_confirmation_due(db_user)

    # Create in-app notification if confirmation is due (deduplicated)
    if is_due:
        try:
            from models import Notification, NotificationType
            existing = (
                await db.execute(
                    select(Notification).where(
                        Notification.user_id == str(current_user.id),
                        Notification.type == NotificationType.PROFILE_CONFIRMATION_DUE,
                        Notification.is_read == False,  # noqa: E712
                    )
                )
            ).scalars().first()  # tolerate duplicate unread rows (matches sync .first())
            if not existing:
                import uuid as _uuid
                deadline_str = next_deadline.strftime("%d.%m.%Y") if next_deadline else ""
                notification = Notification(
                    id=str(_uuid.uuid4()),
                    user_id=str(current_user.id),
                    type=NotificationType.PROFILE_CONFIRMATION_DUE,
                    title="Profile confirmation due",
                    message=f"Please confirm your research profile by {deadline_str}. Visit your profile page to review and confirm your data.",
                    data={"deadline": next_deadline.isoformat() if next_deadline else None},
                )
                db.add(notification)
                await db.commit()
                from fastapi.concurrency import run_in_threadpool

                from notification_events import publish_new_notifications

                # Wake the user's open notification streams (sync Redis call).
                await run_in_threadpool(publish_new_notifications, [str(current_user.id)])
        except Exception:
            await db.rollback()  # Don't break the status check if notification fails

    return MandatoryProfileStatusResponse(
        mandatory_profile_completed=getattr(db_user, "mandatory_profile_completed", False),
        confirmation_due=is_due,
        confirmation_due_date=next_deadline.isoformat() if next_deadline else None,
        missing_fields=missing_fields,
    )


@router.post("/confirm-profile", response_model=ProfileConfirmationResponse)
async def confirm_profile_endpoint(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Confirm that the user's profile data is still up to date (half-yearly re-confirmation)"""
    from auth_module.user_service import confirm_profile_async

    updated_user = await confirm_profile_async(db, str(current_user.id))
    if not updated_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    return ProfileConfirmationResponse(
        success=True,
        confirmed_at=updated_user.profile_confirmed_at.isoformat(),
        message="Profile confirmed successfully",
    )


@router.get("/profile-history")
async def get_profile_history(
    user_id: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get profile change history for the current user or (superadmin) another user"""
    from models import User as DBUser, UserProfileHistory

    target_user_id = str(current_user.id)

    if user_id and user_id != target_user_id:
        # Only superadmins can view other users' history
        db_current = (
            await db.execute(select(DBUser).where(DBUser.id == target_user_id))
        ).scalar_one_or_none()
        if not db_current or not db_current.is_superadmin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only superadmins can view other users' profile history",
            )
        target_user_id = user_id

    entries = (
        await db.execute(
            select(UserProfileHistory)
            .where(UserProfileHistory.user_id == target_user_id)
            .order_by(UserProfileHistory.changed_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()

    return [
        {
            "id": entry.id,
            "changed_at": entry.changed_at.isoformat() if entry.changed_at else None,
            "change_type": entry.change_type,
            "snapshot": entry.snapshot,
            "changed_fields": entry.changed_fields,
        }
        for entry in entries
    ]
