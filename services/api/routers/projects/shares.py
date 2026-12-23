"""Per-project password sharing for student exams (issue #35).

An owner mints a share link, optionally password-protected per link
(``password_required``: off by default, on when a password is given); an
invitee (who must already have a BenGER account) joins (entering the
password on a protected link), which records a
``ProjectShareMember`` and captures GDPR consent. The owner sees an invitee
roster ranked by score; the cohort leaderboard ranks the same members plus
everyone who submitted an answer, per task or across the tasks.

Two routers:
- ``router`` — project-scoped owner operations, mounted under ``/api/projects``.
- ``token_router`` — invitee operations keyed by the opaque share token,
  mounted at ``/api/shares`` in ``main.py``.

Security notes:
- Passwords are bcrypt-hashed via ``auth_module.user_service.get_password_hash``
  (never md5 — the prod Postgres runs FIPS OpenSSL where md5 raises).
- The full token / password are never logged.
- ``expires_at`` / ``max_uses`` / ``revoked_at`` gate JOIN only; ongoing access
  is governed by membership existence (owner eviction removes the row).
- ``max_uses`` is enforced transactionally (``SELECT ... FOR UPDATE`` on the
  link) so concurrent joins can't overshoot the cap.
- Join is rate-limited per user (``_JOIN_RATE_LIMITS``, Redis fixed window via
  the shared limiter; in-process fallback when Redis is down, skipped under
  ``TESTING=true``) so a listed link's password can't be brute-forced.

Since the benger Entdecken work (platform 2.9) this module also hosts the
generic surfaces built on the same tables: the ``scope=all`` discover
directory (every listed project kind, not just student shares), the
caller-relative participation endpoints (``GET/DELETE
/projects/{id}/participation``) and the ORG_ADMIN-only share governance
(``_require_share_admin``).
"""

import asyncio
import secrets
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_module import require_user
from auth_module.user_service import get_password_hash, verify_password
from database import get_async_db
from services import auth_rate_limit
from services.link_expiry import checked_future_expiry, checked_new_link_expiry
from feature_flags.deps import require_leaderboards
from metric_filters import metric_awaits_release, metric_key_counts_as_evaluation
from models import User
from project_models import (
    Annotation,
    MarketplaceEntitlement,
    Project,
    ProjectOrganization,
    ProjectShareLink,
    ProjectShareMember,
    Task,
)
from models import EvaluationRun, TaskEvaluation
from report_snapshot import headline_metric_rank
from routers.projects.deps import ProjectAccess, require_project_access
from routers.projects.helpers import attempt_score_from_metrics, student_grade_rows
from services.project_access import (
    check_user_can_manage_shares_async,
    get_share_access_async,
    get_student_read_access_async,
)

router = APIRouter()
token_router = APIRouter(prefix="/api/shares", tags=["shares"])

# Password attempts per joining user (all attempts count, not just failures —
# a legitimate student needs a handful per link, a guesser needs thousands).
_JOIN_RATE_LIMITS = {"minute": (10, 60), "hour": (30, 3600)}


async def _enforce_join_rate_limit(request: Request, current_user) -> None:
    from rate_limiter import rate_limiter

    error = await rate_limiter.check_rate_limit(
        request, "share_join", _JOIN_RATE_LIMITS, user=current_user
    )
    if error:
        raise HTTPException(
            status_code=429,
            detail=error,
            headers={"Retry-After": str(error["retry_after"])},
        )

# Bump when the consent copy materially changes so withdrawals/re-consents are
# auditable. Kept here (not the DB) because it tracks the wording, not data.
CONSENT_VERSION = "1"


# --------------------------------------------------------------------------- #
# Request / response models
# --------------------------------------------------------------------------- #
def _clean_label(label: Optional[str]) -> Optional[str]:
    """A link label without surrounding whitespace; blank is no label."""
    if label is None:
        return None
    return label.strip() or None


class ShareCreate(BaseModel):
    # Required while ``password_required`` is on; ignored and not stored
    # when it is off.
    password: Optional[str] = Field(None, min_length=4, max_length=128)
    # Off: anyone holding the link joins without a password (still bound by
    # expires_at / max_uses / revocation and the GDPR consent). Omitted: on
    # exactly when a password is given, so a new link needs no password
    # unless the owner sets one.
    password_required: Optional[bool] = None
    expires_at: Optional[datetime] = None
    max_uses: Optional[int] = Field(None, ge=1)
    # Opt-in: surface this share in the global discovery directory. A listed
    # link must require a password (422 ``listed_share_needs_password``).
    is_listed: bool = False
    # The owner's name for the link; blank means none.
    label: Optional[str] = Field(None, max_length=200)

    @model_validator(mode="after")
    def _password_when_required(self):
        self.label = _clean_label(self.label)
        if self.password_required is None:
            self.password_required = bool(self.password)
        if self.password_required and not self.password:
            raise ValueError("password is required unless password_required is false")
        if not self.password_required:
            self.password = None
        return self


class ShareUpdate(BaseModel):
    # All optional — rotate the password and/or adjust the lifecycle.
    password: Optional[str] = Field(None, min_length=4, max_length=128)
    # Switching the password back on needs a password: in this request, or
    # one the link still has. Omitted while a password is given: on.
    password_required: Optional[bool] = None
    expires_at: Optional[datetime] = None
    max_uses: Optional[int] = Field(None, ge=1)
    # A listed link must require a password (422 ``listed_share_needs_password``).
    is_listed: Optional[bool] = None
    # Sent: the new label; null or blank removes it. Omitted: unchanged.
    label: Optional[str] = Field(None, max_length=200)


def _refuse_listed_without_password(is_listed: bool, password_required: bool) -> None:
    if is_listed and not password_required:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "listed_share_needs_password",
                "message": (
                    "Ein Link, der unter Entdecken gelistet ist, braucht ein "
                    "Passwort. Setze ein Passwort oder nimm den Link aus der Liste."
                ),
            },
        )


class ShareJoin(BaseModel):
    # Ignored on a link that needs no password.
    password: str = Field("", max_length=128)
    gdpr_consent: bool = Field(
        description="Must be true: consent to share identifiable performance "
        "data with the exam owner and cohort."
    )


async def _use_counts(db: AsyncSession, link_ids: list[str]) -> dict[str, int]:
    """How many people joined through each link: its ``ProjectShareMember``
    rows, the same count ``max_uses`` is checked against on join."""
    if not link_ids:
        return {}
    rows = await db.execute(
        select(ProjectShareMember.share_link_id, func.count(ProjectShareMember.id))
        .where(ProjectShareMember.share_link_id.in_(link_ids))
        .group_by(ProjectShareMember.share_link_id)
    )
    return {str(link_id): count for link_id, count in rows.all()}


def _share_public_dict(link: ProjectShareLink, use_count: int = 0) -> dict:
    """Owner-facing link representation (includes the token for copy-link).

    ``use_count``: the people who joined through this link (``_use_counts``).
    """
    return {
        "id": link.id,
        "token": link.token,
        "project_id": link.project_id,
        "label": link.label,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "max_uses": link.max_uses,
        "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None,
        "is_listed": link.is_listed,
        "password_required": link.password_required,
        "use_count": use_count,
        "created_at": link.created_at.isoformat() if link.created_at else None,
    }


async def _attempt_scores(
    db: AsyncSession, project_id: str, user_ids: Optional[list[str]]
) -> list[dict]:
    """The final score of every graded attempt of ``user_ids`` (``None``:
    of everyone) in the project, oldest attempt first.

    Scores live canonically in ``task_evaluations`` (never denormalized onto
    the membership row, which drifts on re-grades). Only the gradings a
    member sees as their grade count, by the rule every student view uses
    (``routers.projects.helpers.student_visible_rows``: per cell the current
    grading among the grading on submit, the human Korrektur, a re-grade and
    a batch row that filled a gap or that a teacher released). A re-grade
    replaces the grading before it, a draft that waits for the teacher's
    release is no score yet, and a batch or research run over graded answers
    adds nothing. Of those, only grade-bearing rows count
    (``routers.projects.helpers.student_grade_rows``: an LLM judge or a
    Korrektur; lexical and semantic rows only where the project has no
    grade-bearing method). A row's score is read by :func:`attempt_score_from_metrics`
    (nested and flat shapes).

    One score per attempt (a submitted annotation, neither cancelled nor
    a reference answer), by the
    final-grade rule of the LMS grade passback (docs/lms-integration.md,
    "Automated assessment"): the human Korrektur where one carries a score
    (with several, the most recently edited), else the AI grading. Within
    that lane the row of the headline metric counts
    (``report_snapshot.headline_metric_rank``); among AI rows of the same
    metric the lowest cell key (config id, field, row id), so the write
    order never moves the score. A human grade replaces the AI grade,
    so a passing AI grade never outranks a failing Korrektur of the same
    answer. Returns ``[{"user_id", "task_id", "score"}]``; an attempt
    without a scored grading is left out.
    """
    if user_ids is not None and not user_ids:
        return []

    stmt = (
        select(
            Annotation.completed_by.label("user_id"),
            Annotation.created_at.label("attempted_at"),
            Task.project_id.label("project_id"),
            Project.evaluation_config.label("evaluation_config"),
            TaskEvaluation.id.label("id"),
            TaskEvaluation.task_id,
            TaskEvaluation.annotation_id,
            TaskEvaluation.generation_id,
            TaskEvaluation.field_name,
            TaskEvaluation.evaluation_config_id,
            TaskEvaluation.grading_origin,
            TaskEvaluation.created_at,
            TaskEvaluation.updated_at,
            TaskEvaluation.metrics.label("metrics"),
            EvaluationRun.model_id.label("run_model_id"),
        )
        .select_from(TaskEvaluation)
        .join(Annotation, Annotation.id == TaskEvaluation.annotation_id)
        .join(Task, Task.id == TaskEvaluation.task_id)
        .join(Project, Project.id == Task.project_id)
        .join(EvaluationRun, EvaluationRun.id == TaskEvaluation.evaluation_id)
        .where(
            Task.project_id == project_id,
            Annotation.was_cancelled.is_(False),
            Annotation.ground_truth.is_(False),
        )
        # Ascending by attempt: the newest attempt is "last".
        .order_by(
            Annotation.created_at.asc(), TaskEvaluation.created_at.asc(), TaskEvaluation.id.asc()
        )
    )
    if user_ids is not None:
        stmt = stmt.where(Annotation.completed_by.in_(user_ids))
    rows = (await db.execute(stmt)).all()
    configs = {str(r.project_id): r.evaluation_config for r in rows}

    # Per attempt (in attempt order) the scored human and AI gradings.
    attempts: dict[str, dict] = {}
    for r in student_grade_rows(rows, configs):
        score = attempt_score_from_metrics(r.metrics)
        if score is None:
            continue
        attempt = attempts.setdefault(
            r.annotation_id,
            {"user_id": r.user_id, "task_id": str(r.task_id), "human": [], "ai": []},
        )
        attempt["human" if r.run_model_id == "human" else "ai"].append((r, score))

    out = []
    for attempt in attempts.values():
        if attempt["human"]:
            # With several graders the most recently edited grade is final.
            _, score = min(
                attempt["human"],
                key=lambda item: (
                    _headline_rank(item[0].metrics),
                    -(item[0].updated_at or item[0].created_at).timestamp(),
                ),
            )
        else:
            _, score = min(
                attempt["ai"],
                key=lambda item: (
                    _headline_rank(item[0].metrics),
                    item[0].evaluation_config_id or "",
                    item[0].field_name or "",
                    str(item[0].id),
                ),
            )
        out.append({"user_id": attempt["user_id"], "task_id": attempt["task_id"], "score": score})
    return out


def _aggregate_attempts(attempts: list[dict], user_ids: list[str]) -> dict[str, dict]:
    """``{user_id: {"best", "last", "attempts"}}`` over ``attempts`` (oldest
    first, as :func:`_attempt_scores` returns them): ``best`` = max across
    the attempts, ``last`` = the score of the newest attempt."""
    out: dict[str, dict] = {uid: {"best": None, "last": None, "attempts": 0} for uid in user_ids}
    for attempt in attempts:
        score = attempt["score"]
        agg = out.setdefault(attempt["user_id"], {"best": None, "last": None, "attempts": 0})
        agg["attempts"] += 1
        agg["last"] = score
        agg["best"] = score if agg["best"] is None else max(agg["best"], score)
    return out


async def _compute_member_scores(
    db: AsyncSession, project_id: str, user_ids: list[str]
) -> dict[str, dict]:
    """Best/last score per member across all tasks of the project, by the
    attempt rule of :func:`_attempt_scores`. ``best`` = max across the
    attempts, ``last`` = the score of the newest attempt. Returns
    ``{user_id: {"best": float|None, "last": float|None, "attempts": int}}``.
    """
    return _aggregate_attempts(await _attempt_scores(db, project_id, user_ids), user_ids)


def _headline_rank(metrics) -> int:
    """The headline rank (``report_snapshot.headline_metric_rank``) of the
    best-placed metric a grading row scores."""
    if not isinstance(metrics, dict):
        return headline_metric_rank("")
    return min(
        (
            headline_metric_rank(key)
            for key in metrics
            if metric_key_counts_as_evaluation(key) and not metric_awaits_release(metrics, key)
        ),
        default=headline_metric_rank(""),
    )


def _display_name(user: User) -> str:
    """Pseudonym-aware display name (privacy-first; honors use_pseudonym)."""
    if getattr(user, "use_pseudonym", True) and getattr(user, "pseudonym", None):
        return user.pseudonym
    return user.name or user.username


# --------------------------------------------------------------------------- #
# Owner operations (project-scoped, /api/projects/{id}/shares...)
# --------------------------------------------------------------------------- #
async def _require_share_admin(db: AsyncSession, current_user, project: Project) -> None:
    """Org projects: only ORG_ADMINs may let outside people in (create /
    update / list / revoke links). Personal projects: the owner. Viewing links,
    the roster and evicting need project admin rights (``min_role="admin"``)."""
    if not await check_user_can_manage_shares_async(db, current_user, project):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "share_admin_only",
                "message": "Only organization admins can manage share links for this project",
            },
        )


@router.post("/{project_id}/shares", status_code=201)
async def create_share(
    project_id: str,
    body: ShareCreate,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Mint a share link, password-protected when ``password_required``
    (personal: owner; org project: ORG_ADMIN)."""
    await _require_share_admin(db, current_user, access.project)
    if access.project.is_wizard_draft:
        # Nobody joins an unfinished wizard draft (409 ``wizard_draft``).
        from wizard_drafts import wizard_draft_refusal

        raise HTTPException(status_code=409, detail=wizard_draft_refusal("share"))
    _refuse_listed_without_password(body.is_listed, body.password_required)
    # None: no expiry date; otherwise at least a day ahead (400 otherwise).
    expires_at = checked_new_link_expiry(body.expires_at)
    link = ProjectShareLink(
        id=str(uuid.uuid4()),
        token=secrets.token_urlsafe(32),
        project_id=project_id,
        created_by=str(current_user.id),
        password_hash=get_password_hash(body.password) if body.password else None,
        password_required=body.password_required,
        expires_at=expires_at,
        max_uses=body.max_uses,
        is_listed=body.is_listed,
        label=body.label,
    )
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return _share_public_dict(link)


@router.get("/{project_id}/shares")
async def list_shares(
    project_id: str,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    db: AsyncSession = Depends(get_async_db),
):
    """List the project's share links (owner/editor)."""
    rows = (
        await db.execute(
            select(ProjectShareLink)
            .where(ProjectShareLink.project_id == project_id)
            .order_by(ProjectShareLink.created_at.desc())
        )
    ).scalars().all()
    counts = await _use_counts(db, [link.id for link in rows])
    return [_share_public_dict(link, counts.get(str(link.id), 0)) for link in rows]


async def _load_owned_link(
    db: AsyncSession, project_id: str, share_id: str
) -> ProjectShareLink:
    link = (
        await db.execute(
            select(ProjectShareLink).where(
                ProjectShareLink.id == share_id,
                ProjectShareLink.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Share link not found")
    return link


@router.put("/{project_id}/shares/{share_id}")
async def update_share(
    project_id: str,
    share_id: str,
    body: ShareUpdate,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Rotate the password and/or adjust expiry / max_uses / listing /
    label (personal: owner; org project: ORG_ADMIN)."""
    await _require_share_admin(db, current_user, access.project)
    link = await _load_owned_link(db, project_id, share_id)
    password_required = body.password_required
    if password_required is None:
        password_required = True if body.password is not None else link.password_required
    if password_required and body.password is None and not link.password_hash:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "password_needed",
                "message": "Set a password to require one on this link",
            },
        )
    _refuse_listed_without_password(
        link.is_listed if body.is_listed is None else body.is_listed,
        password_required,
    )
    if body.password is not None:
        link.password_hash = get_password_hash(body.password)
    link.password_required = password_required
    if body.expires_at is not None:
        # A new date on an existing link only has to lie in the future.
        link.expires_at = checked_future_expiry(body.expires_at)
    if body.max_uses is not None:
        link.max_uses = body.max_uses
    if body.is_listed is not None:
        link.is_listed = body.is_listed
    if "label" in body.model_fields_set:
        link.label = _clean_label(body.label)
    await db.commit()
    await db.refresh(link)
    counts = await _use_counts(db, [link.id])
    return _share_public_dict(link, counts.get(str(link.id), 0))


@router.delete("/{project_id}/shares/{share_id}", status_code=204)
async def revoke_share(
    project_id: str,
    share_id: str,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Revoke a link (blocks future joins; existing members keep access until
    explicitly evicted). Personal: owner; org project: ORG_ADMIN."""
    await _require_share_admin(db, current_user, access.project)
    link = await _load_owned_link(db, project_id, share_id)
    if link.revoked_at is None:
        link.revoked_at = datetime.now(timezone.utc)
        await db.commit()


@router.get("/{project_id}/shares/roster")
async def get_roster(
    project_id: str,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    db: AsyncSession = Depends(get_async_db),
):
    """Invitee roster with attempts + best/last score (owner/editor).

    Only consented members appear (GDPR). Names are pseudonym-aware.
    """
    members = (
        await db.execute(
            select(ProjectShareMember, User)
            .join(User, User.id == ProjectShareMember.user_id)
            .where(
                ProjectShareMember.project_id == project_id,
                ProjectShareMember.gdpr_consent_at.isnot(None),
            )
        )
    ).all()
    user_ids = [m.ProjectShareMember.user_id for m in members]
    scores = await _compute_member_scores(db, project_id, user_ids)
    # Admins whose real-name switch covers a member see the real name.
    from services.member_privacy import real_name_access
    from user_display import display_name

    switch = await real_name_access(db, access.user, user_ids, project_id=project_id)
    out = []
    for row in members:
        member, user = row.ProjectShareMember, row.User
        s = scores.get(member.user_id, {})
        label = _display_name(user)
        real = display_name(user, True)
        by_switch = switch.reveals(member.user_id) and bool(real) and real != label
        out.append(
            {
                "user_id": member.user_id,
                "display_name": real if by_switch else label,
                "real_name_via_admin_setting": by_switch,
                # Computed from task_evaluations like best/last — the
                # ProjectShareMember.attempts column has no writer and is
                # permanently 0 (kept only for API/schema stability).
                "attempts": s.get("attempts", 0),
                "best_score": s.get("best"),
                "last_score": s.get("last"),
                "joined_at": member.created_at.isoformat() if member.created_at else None,
            }
        )
    return out


@router.delete("/{project_id}/shares/roster/{user_id}", status_code=204)
async def evict_member(
    project_id: str,
    user_id: str,
    access: ProjectAccess = Depends(require_project_access(min_role="admin")),
    db: AsyncSession = Depends(get_async_db),
):
    """Evict a member — removes ongoing participant access (owner/editor)."""
    member = (
        await db.execute(
            select(ProjectShareMember).where(
                ProjectShareMember.project_id == project_id,
                ProjectShareMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if member:
        await db.delete(member)
        await db.commit()


#: How a cohort row's ``best_score`` is formed in the object response (the
#: response's ``score_rule``): the best attempt at the chosen task, or, in the
#: all-exams view without a task, the mean of each person's best per task over
#: every task with a graded attempt in the cohort (the people the full tier
#: ranks), a task without their score counting as 0, so in a project of
#: several exams one good exam does not outrank steady results across all of
#: them. In a project with one graded task the two are the same number. The
#: bare list keeps the best single attempt across the tasks.
SCORE_RULE_TASK = "best_attempt"
SCORE_RULE_ALL_TASKS = "mean_of_task_bests"


@router.get(
    "/{project_id}/cohort-leaderboard",
    dependencies=[Depends(require_leaderboards)],
)
async def cohort_leaderboard(
    project_id: str,
    task_id: Optional[str] = Query(
        None,
        description=(
            "Rank one task (one exam of the project) by each person's best "
            "attempt at it. Implies the object response."
        ),
    ),
    include_tasks: bool = Query(
        False,
        description=(
            "Return the object response with the task list instead of the "
            "bare list of rows. Without task_id it ranks every person by the "
            "mean of their best score per task over every task with a graded "
            "attempt in the cohort, a missing score counting as 0."
        ),
    ),
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Rank a project's cohort per task or across its tasks.

    A per-project *cohort* view, NOT a global human ranking. Who is ranked:
    the members who joined through a share link and consented, plus everyone
    who submitted an answer (a non-cancelled annotation) to the project, or
    with ``task_id`` to that task. Organisation and LMS participants never
    join through a share link, so without the second group an organisation
    exam would rank nobody.

    Visible to the full tier (owner, editors, org members) and to any
    participant. The full tier, which already reads every grading, sees
    every ranked person under the name the project's lists show them by
    (pseudonym-aware, LMS accounts masked, real names through a real-name
    switch). A participant sees only the consented share members and their
    own row, as before; every other submitter stays with the full tier.

    Scores: the bare list ranks by the best single attempt across the
    tasks (``best_score``) and the newest attempt (``last_score``), as
    before core 2.126. With ``task_id`` ``best_score`` is the best attempt
    at that task. With ``include_tasks=true`` and no ``task_id`` it is the
    mean of the person's best per task over every task with a graded
    attempt in the cohort (everyone the full tier ranks, so the same tasks
    for every viewer), a task without their score counting as 0. A person
    without any graded attempt stays unscored and ranks last.

    Response: the bare list of rows, as before core 2.126. With
    ``include_tasks=true`` or a ``task_id`` it is ``{"leaderboard": [...],
    "total": n, "task_id", "score_rule", "tasks": [...],
    "default_task_id"}``. ``tasks`` lists the tasks with at least one
    submission (id, inner_id, title, submitters, scored) for a task picker,
    the counts covering the people the viewer may see; ``default_task_id``
    is the newest of them when there are several, else ``null`` (one board
    covers the project).
    """
    from services.member_privacy import project_name_mask, real_name_access
    from services.project_access import TIER_FULL, get_project_access_tier_async
    from user_display import display_name, masked_name

    tier = await get_project_access_tier_async(db, current_user, project_id)
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")
    if task_id is not None:
        task_in_project = (
            await db.execute(
                select(Task.id).where(Task.id == task_id, Task.project_id == project_id)
            )
        ).first()
        if task_in_project is None:
            raise HTTPException(status_code=404, detail="Task not found in this project")

    members = (
        await db.execute(
            select(ProjectShareMember.user_id).where(
                ProjectShareMember.project_id == project_id,
                ProjectShareMember.gdpr_consent_at.isnot(None),
            )
        )
    ).scalars().all()
    consented = {str(uid) for uid in members}
    # Every (person, task) with a submitted answer; reference answers
    # (ground truth) are no attempt.
    submissions = (
        await db.execute(
            select(Annotation.completed_by, Annotation.task_id)
            .where(
                Annotation.project_id == project_id,
                Annotation.was_cancelled.is_(False),
                Annotation.ground_truth.is_(False),
            )
            .distinct()
        )
    ).all()
    submitters_by_task: dict[str, set[str]] = {}
    for uid, tid in submissions:
        submitters_by_task.setdefault(str(tid), set()).add(str(uid))
    everyone = set(consented)
    for uids in submitters_by_task.values():
        everyone |= uids
    viewer_id = str(current_user.id)
    full_tier = tier == TIER_FULL
    # A participant sees the members who consented on joining to share their
    # results with the cohort, and themself.
    visible = everyone if full_tier else everyone & (consented | {viewer_id})

    mean_view = task_id is None and include_tasks
    # The all-exams view needs the graded tasks of the whole cohort; else a
    # participant's request loads only the people they see.
    cohort_attempts = [
        a
        for a in await _attempt_scores(
            db, project_id, None if full_tier or mean_view else sorted(visible)
        )
        if a["user_id"] in everyone
    ]
    attempts = [a for a in cohort_attempts if a["user_id"] in visible]

    # The picker: every task someone submitted to, in task order.
    task_rows = []
    if submitters_by_task:
        task_rows = (
            await db.execute(
                select(Task.id, Task.inner_id, Task.title)
                .where(Task.project_id == project_id, Task.id.in_(list(submitters_by_task)))
                .order_by(Task.inner_id.asc(), Task.id.asc())
            )
        ).all()
    scored_by_task: dict[str, set[str]] = {}
    for attempt in attempts:
        scored_by_task.setdefault(attempt["task_id"], set()).add(attempt["user_id"])
    tasks = [
        {
            "id": str(row.id),
            "inner_id": row.inner_id,
            "title": row.title,
            "submitters": len(submitters_by_task.get(str(row.id), set()) & visible),
            "scored": len(scored_by_task.get(str(row.id), ())),
        }
        for row in task_rows
    ]
    default_task_id = tasks[-1]["id"] if len(tasks) > 1 else None

    if task_id is not None:
        ranked_ids = (consented | submitters_by_task.get(str(task_id), set())) & visible
        scores = _aggregate_attempts(
            [a for a in attempts if a["task_id"] == str(task_id)], sorted(ranked_ids)
        )
        score_rule = SCORE_RULE_TASK
    else:
        ranked_ids = visible
        scores = _aggregate_attempts(attempts, sorted(ranked_ids))
        score_rule = SCORE_RULE_ALL_TASKS
        if mean_view:
            graded_tasks = {a["task_id"] for a in cohort_attempts}
            best_per_task: dict[str, dict[str, float]] = {}
            for attempt in attempts:
                per_task = best_per_task.setdefault(attempt["user_id"], {})
                tid = attempt["task_id"]
                per_task[tid] = max(per_task.get(tid, attempt["score"]), attempt["score"])
            for uid, per_task in best_per_task.items():
                scores[uid]["best"] = sum(per_task.values()) / len(graded_tasks)

    users = (
        (await db.execute(select(User).where(User.id.in_(sorted(ranked_ids)))))
        .scalars()
        .all()
        if ranked_ids
        else []
    )
    if full_tier and users:
        # The names the project's lists show (LMS accounts masked), with the
        # real names a real-name switch reveals, as on the roster.
        mask = await project_name_mask(db, users, viewer=current_user, project_id=project_id)
        switch = await real_name_access(
            db, current_user, [str(u.id) for u in users], project_id=project_id
        )

    ranked = []
    for user in users:
        uid = str(user.id)
        s = scores.get(uid, {})
        own = uid == viewer_id
        by_switch = False
        if full_tier:
            real = display_name(user, True)
            if switch.reveals(uid) and real and real != _display_name(user):
                label, by_switch = real, True
            elif mask.is_masked(uid):
                label = masked_name(user)
            else:
                label = _display_name(user)
        else:
            label = _display_name(user)
        ranked.append(
            {
                "user_id": uid,
                "display_name": label,
                "real_name_via_admin_setting": by_switch,
                "best_score": s.get("best"),
                "last_score": s.get("last"),
                "attempts": s.get("attempts", 0),
                # Names may be pseudonyms, so the client cannot tell which
                # row is the viewer's own; the table marks it ("Du").
                "is_current_user": own,
            }
        )
    # Rank by best score desc, then last score desc; unscored people last;
    # equal scores in name order, so the order never depends on the query.
    ranked.sort(key=lambda r: (r["display_name"].casefold(), r["user_id"]))
    ranked.sort(
        key=lambda r: (
            r["best_score"] is not None,
            r["best_score"] or 0,
            r["last_score"] or 0,
        ),
        reverse=True,
    )
    for i, r in enumerate(ranked, start=1):
        r["rank"] = i
    if task_id is None and not include_tasks:
        return ranked
    return {
        "leaderboard": ranked,
        "total": len(ranked),
        "task_id": task_id,
        "score_rule": score_rule,
        "tasks": tasks,
        "default_task_id": default_task_id,
    }


# --------------------------------------------------------------------------- #
# Invitee operations (token-scoped, /api/shares/{token}...)
# --------------------------------------------------------------------------- #

# Student-generated project kinds that may be discovered + joined.
STUDENT_SHARE_KINDS = ("exam", "flashcard_collection")


# NOTE: declared BEFORE the "/{token}" route so a request to /api/shares/discover
# matches this literal route rather than being captured as token="discover".
@token_router.get("/discover")
async def discover_shares(
    scope: Literal["student", "all"] = Query(
        "student",
        description=(
            "student: listed student-created exams/decks (vertretbar Entdecken). "
            "all: every listed project of any kind (benger Entdecken)."
        ),
    ),
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Browse projects whose owners/org admins opted to list them (issue #35).

    Global directory: any logged-in user sees every listed, still-joinable
    share except their own. Browsing reveals only title + owner name; a
    password (unless the link needs none) is still required to JOIN (via
    POST /shares/{token}/join).
    Revoked/expired links and archived projects are filtered out here; the
    rare max_uses-exhausted case is left to the join endpoint's 410.
    """
    now = datetime.now(timezone.utc)
    uid = str(current_user.id)

    filters = [
        ProjectShareLink.is_listed.is_(True),
        ProjectShareLink.revoked_at.is_(None),
        or_(
            ProjectShareLink.expires_at.is_(None),
            ProjectShareLink.expires_at > now,
        ),
        Project.created_by != uid,
        or_(Project.is_archived.is_(None), Project.is_archived.is_(False)),
        Project.deleted_at.is_(None),
    ]
    if scope == "student":
        filters += [
            Project.origin == "student",
            Project.kind.in_(STUDENT_SHARE_KINDS),
        ]
    else:
        # scope=all: peer (student-origin) shares stay listable even though
        # they are private by design; any OTHER private project (org
        # research, personal work) must not surface its title/owner in a
        # global directory just because a link was once listed.
        filters.append(
            or_(Project.origin == "student", Project.is_private == False)  # noqa: E712
        )

    rows = (
        await db.execute(
            select(ProjectShareLink, Project, User)
            .join(Project, Project.id == ProjectShareLink.project_id)
            .join(User, User.id == Project.created_by)
            .where(*filters)
            .order_by(ProjectShareLink.created_at.desc())
        )
    ).all()

    org_pids: set = set()
    if rows:
        org_pids = set(
            (
                await db.execute(
                    select(ProjectOrganization.project_id).where(
                        ProjectOrganization.project_id.in_(
                            list({p.id for _, p, _ in rows})
                        )
                    )
                )
            )
            .scalars()
            .all()
        )

    # One query for the caller's consented memberships -> mark already-joined.
    member_pids = set(
        (
            await db.execute(
                select(ProjectShareMember.project_id).where(
                    ProjectShareMember.user_id == uid,
                    ProjectShareMember.gdpr_consent_at.isnot(None),
                )
            )
        )
        .scalars()
        .all()
    )

    # One entry per project (newest listed link wins) so a project with several
    # listed links isn't shown multiple times.
    seen = set()
    out = []
    for link, project, owner in rows:
        if project.id in seen:
            continue
        seen.add(project.id)
        out.append(
            {
                "token": link.token,
                "password_required": link.password_required,
                "project_id": project.id,
                "title": project.title,
                "kind": project.kind,
                "owner_name": _display_name(owner) if owner else None,
                "already_member": project.id in member_pids,
                "origin": project.origin,
                "icon": project.icon,
                "is_org_project": project.id in org_pids,
            }
        )
    return out


# --------------------------------------------------------------------------
# Participation (the caller's own narrow-tier standing on a project)
# --------------------------------------------------------------------------


@router.get("/{project_id}/participation")
async def get_participation(
    project_id: str,
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """How the caller reaches this project and whether they can leave it.

    ``tier``: full | participant | attempted. ``via`` (participant only):
    share | entitlement | org_exam; for the attempted tier ``via`` is
    ``"attempted"`` (read access through an own submission, nothing to
    leave). ``can_leave``: share memberships and discovery enrollments can
    be left; purchases / vendor grants and org-wide exam access cannot
    (money, resp. org membership is managed by the org).
    ``share_tokens`` lists only the caller's OWN memberships' link tokens.
    """
    from services.project_access import TIER_ATTEMPTED, get_project_access_tier_async

    tier = await get_project_access_tier_async(db, current_user, project_id)
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")
    uid = str(current_user.id)

    share_rows = (
        await db.execute(
            select(ProjectShareLink.token)
            .join(ProjectShareMember, ProjectShareMember.share_link_id == ProjectShareLink.id)
            .where(
                ProjectShareMember.project_id == project_id,
                ProjectShareMember.user_id == uid,
                ProjectShareMember.gdpr_consent_at.isnot(None),
            )
        )
    ).scalars().all()
    entitlement = (
        await db.execute(
            select(MarketplaceEntitlement).where(
                MarketplaceEntitlement.project_id == project_id,
                MarketplaceEntitlement.user_id == uid,
                MarketplaceEntitlement.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    via = None
    if tier == TIER_ATTEMPTED:
        # Whatever rows linger (e.g. a share membership on an archived
        # project), the standing that is left is the own submission.
        via = "attempted"
    elif share_rows:
        via = "share"
    elif entitlement is not None:
        via = "entitlement"
    elif tier == "participant":
        via = "org_exam"

    leavable_entitlement = entitlement is not None and entitlement.source == "discovered"
    can_leave = tier != TIER_ATTEMPTED and (bool(share_rows) or leavable_entitlement)
    blocked = None
    if not can_leave:
        if tier == TIER_ATTEMPTED:
            blocked = "attempted"
        elif entitlement is not None:
            blocked = "entitlement_not_leavable"
        elif via == "org_exam":
            blocked = "org_membership"
    return {
        "tier": tier,
        "via": via,
        "can_leave": can_leave,
        "cannot_leave_reason": blocked,
        "share_tokens": list(share_rows),
        "entitlement_source": entitlement.source if entitlement is not None else None,
    }


@router.delete("/{project_id}/participation", status_code=204)
async def leave_project(
    project_id: str,
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Leave a project joined via share link(s) and/or discovery enrollment.

    Deletes every consented share membership of the caller on the project
    (GDPR Art. 7(3): withdrawal as easy as consent) and soft-revokes a
    ``source='discovered'`` entitlement. 409 when the only standing is a
    purchase / vendor grant (``entitlement_not_leavable``) or org-wide exam
    access (``org_membership``); 404 when there is nothing to leave.
    """
    uid = str(current_user.id)
    # Deliberately NOT consent-filtered (unlike the participation read):
    # leaving must purge every membership row of the caller, including a
    # half-joined row whose consent was never captured.
    members = (
        await db.execute(
            select(ProjectShareMember).where(
                ProjectShareMember.project_id == project_id,
                ProjectShareMember.user_id == uid,
            )
        )
    ).scalars().all()
    entitlement = (
        await db.execute(
            select(MarketplaceEntitlement).where(
                MarketplaceEntitlement.project_id == project_id,
                MarketplaceEntitlement.user_id == uid,
                MarketplaceEntitlement.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    left = False
    for m in members:
        await db.delete(m)
        left = True
    if entitlement is not None:
        if entitlement.source == "discovered":
            entitlement.revoked_at = datetime.now(timezone.utc)
            left = True
        elif not left:
            raise HTTPException(
                status_code=409,
                detail={"code": "entitlement_not_leavable", "message": "Purchased access cannot be left"},
            )
    if left:
        await db.commit()
        return None

    if await get_student_read_access_async(db, current_user, project_id):
        raise HTTPException(
            status_code=409,
            detail={"code": "org_membership", "message": "Access comes from your organization"},
        )
    raise HTTPException(status_code=404, detail="Not a participant")


async def _load_link_by_token(db: AsyncSession, token: str) -> ProjectShareLink:
    link = (
        await db.execute(
            select(ProjectShareLink).where(ProjectShareLink.token == token)
        )
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Share link not found")
    await _ensure_link_project_alive(db, link)
    return link


async def _ensure_link_project_alive(db: AsyncSession, link: ProjectShareLink) -> None:
    """A soft-deleted project's links don't resolve (behaves like the project
    is gone — preview, join and withdrawal all 404), and neither do the links
    of a creation-wizard draft (none can be minted; this covers any other
    way one got there)."""
    row = (
        await db.execute(
            select(Project.deleted_at, Project.is_wizard_draft).where(
                Project.id == link.project_id
            )
        )
    ).first()
    if row is not None and (row[0] is not None or row[1]):
        raise HTTPException(status_code=404, detail="Share link not found")


@token_router.get("/{token}")
async def get_share_info(
    token: str,
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Minimal pre-join info for the join page: exam title + owner name.

    Reveals nothing sensitive (no roster, no Musterlösung) to a token holder
    who has not yet entered the password.
    """
    link = await _load_link_by_token(db, token)
    project = (
        await db.execute(select(Project).where(Project.id == link.project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    owner = (
        await db.execute(select(User).where(User.id == project.created_by))
    ).scalar_one_or_none()
    already_member = await get_share_access_async(db, current_user, link.project_id)
    return {
        "project_id": link.project_id,
        "title": project.title,
        # kind lets the join page route to the exam vs deck surface afterwards.
        "kind": project.kind,
        "owner_name": _display_name(owner) if owner else None,
        "revoked": link.revoked_at is not None,
        "password_required": link.password_required,
        "already_member": already_member is not None,
        "consent_version": CONSENT_VERSION,
    }


def _ensure_link_open(link: ProjectShareLink, now: datetime) -> None:
    """410 for a revoked or expired link."""
    if link.revoked_at is not None:
        raise HTTPException(status_code=410, detail="This share link has been revoked.")
    if link.expires_at is not None and link.expires_at <= now:
        raise HTTPException(status_code=410, detail="This share link has expired.")


async def _ensure_link_has_uses_left(db: AsyncSession, link: ProjectShareLink) -> None:
    """410 for a link whose ``max_uses`` memberships are all taken."""
    if link.max_uses is None:
        return
    used = (
        await db.execute(
            select(func.count(ProjectShareMember.id)).where(
                ProjectShareMember.share_link_id == link.id
            )
        )
    ).scalar_one()
    if used >= link.max_uses:
        raise HTTPException(
            status_code=410, detail="This share link has reached its usage limit."
        )


@token_router.get("/{token}/public")
async def get_public_share_info(
    token: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """The title of a share link's project, without signing in.

    For the check-your-inbox page after a sign-up through the link, which
    names the project the person returns to. Only title and kind: no owner,
    no membership. An ended link (revoked, expired, used up) answers 410 like
    a join would, so the page leaves the notice out.
    """
    await asyncio.to_thread(
        auth_rate_limit.enforce_ip_limit, request, auth_rate_limit.SHARE_LINK_LOOKUP
    )
    await asyncio.to_thread(
        auth_rate_limit.enforce_account_limit,
        request,
        f"share-link:{token}",
        auth_rate_limit.SHARE_LINK_LOOKUP,
        auth_rate_limit.SHARE_LINK_TOKEN_LOOKUP_LIMIT,
    )
    link = await _load_link_by_token(db, token)
    _ensure_link_open(link, datetime.now(timezone.utc))
    await _ensure_link_has_uses_left(db, link)
    project = (
        await db.execute(select(Project.title, Project.kind).where(Project.id == link.project_id))
    ).first()
    if project is None:
        raise HTTPException(status_code=404, detail="Share link not found")
    return {"title": project.title, "kind": project.kind}


@token_router.post("/{token}/join")
async def join_share(
    token: str,
    body: ShareJoin,
    request: Request,
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Join a shared exam/deck by password, capturing GDPR consent.

    Enforces revoked/expired/max_uses gates transactionally; password guesses
    are rate-limited per user (see ``_enforce_join_rate_limit``).
    """
    await _enforce_join_rate_limit(request, current_user)
    if not body.gdpr_consent:
        raise HTTPException(
            status_code=400,
            detail="Consent is required to join a shared exam.",
        )

    # Lock the link row so a concurrent join can't overshoot max_uses.
    link = (
        await db.execute(
            select(ProjectShareLink)
            .where(ProjectShareLink.token == token)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Share link not found")
    await _ensure_link_project_alive(db, link)

    now = datetime.now(timezone.utc)
    _ensure_link_open(link, now)

    # A link without a password lets every holder in; all other gates
    # (revocation, expiry, max_uses, consent, rate limit) stay the same.
    if link.password_required and not (
        link.password_hash and verify_password(body.password, link.password_hash)
    ):
        raise HTTPException(status_code=403, detail="Incorrect password.")

    # Idempotent PER PROJECT, not per link: a user who already joined this
    # project through ANY link (a rotated/re-minted one included) keeps a
    # single membership row — a second row per (project, user) would break
    # the scalar membership lookups and double the roster.
    existing = (
        await db.execute(
            select(ProjectShareMember).where(
                ProjectShareMember.project_id == link.project_id,
                ProjectShareMember.user_id == str(current_user.id),
            )
        )
    ).scalars().first()
    if existing:
        existing.gdpr_consent_at = now
        existing.consent_version = CONSENT_VERSION
        await db.commit()
        return {"project_id": link.project_id, "status": "already_member"}

    await _ensure_link_has_uses_left(db, link)

    member = ProjectShareMember(
        id=str(uuid.uuid4()),
        share_link_id=link.id,
        project_id=link.project_id,
        user_id=str(current_user.id),
        attempts=0,
        gdpr_consent_at=now,
        consent_version=CONSENT_VERSION,
    )
    db.add(member)
    await db.commit()
    return {"project_id": link.project_id, "status": "joined"}


@token_router.delete("/{token}/membership", status_code=204)
async def withdraw_membership(
    token: str,
    current_user=Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Self-service withdrawal (GDPR Art. 7(3)) — leave the cohort.

    Withdrawal must be as easy as consent: this deletes the caller's own
    membership row, removing them from the roster/leaderboard and revoking
    their participant access.
    """
    link = await _load_link_by_token(db, token)
    member = (
        await db.execute(
            select(ProjectShareMember).where(
                ProjectShareMember.share_link_id == link.id,
                ProjectShareMember.user_id == str(current_user.id),
            )
        )
    ).scalar_one_or_none()
    if member:
        await db.delete(member)
        await db.commit()
