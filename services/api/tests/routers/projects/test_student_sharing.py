"""Integration tests for the student exam-sharing + view-mode endpoints (#35).

Drives the security-critical share lifecycle (create → join with consent →
roster → withdraw / evict), the password + lifecycle gates, and the
write-once kind/origin + preferred_ui_mode plumbing through the real async
HTTP stack.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from models import User
from project_models import Project


@contextmanager
def _as_user(db_user):
    from auth_module.dependencies import require_user
    from auth_module.models import User as AuthUser
    from main import app

    auth_user = AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=db_user.is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=db_user.created_at or datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


async def _make_user(db, *, superadmin=False) -> User:
    u = User(
        id=str(uuid.uuid4()),
        username=f"student-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name="Student",
        is_superadmin=superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _make_exam(db, owner) -> Project:
    p = Project(
        id=str(uuid.uuid4()),
        title="Probeklausur BGB AT",
        created_by=owner.id,
        is_private=True,
        kind="exam",
        origin="student",
    )
    db.add(p)
    await db.commit()
    return p


async def _make_deck(db, owner, *, title="Stapel BGB AT", kind="flashcard_collection") -> Project:
    p = Project(
        id=str(uuid.uuid4()),
        title=title,
        created_by=owner.id,
        is_private=True,
        kind=kind,
        origin="student",
    )
    db.add(p)
    await db.commit()
    return p


@pytest.mark.integration
@pytest.mark.asyncio
async def test_share_lifecycle_join_roster_withdraw(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    invitee = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)

    # Owner mints a share link.
    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares", json={"password": "klausur2026"}
        )
        assert r.status_code == 201, r.text
        token = r.json()["token"]
        assert token and len(token) >= 20  # urlsafe(32) entropy

    # Invitee cannot join with the wrong password.
    with _as_user(invitee):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "wrong", "gdpr_consent": True},
        )
        assert r.status_code == 403

        # Joining requires consent.
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "klausur2026", "gdpr_consent": False},
        )
        assert r.status_code == 400

        # Correct password + consent → joined.
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "klausur2026", "gdpr_consent": True},
        )
        assert r.status_code == 200
        assert r.json()["status"] == "joined"

    # Owner sees the consented invitee on the roster.
    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200
        roster = r.json()
        assert len(roster) == 1
        assert roster[0]["user_id"] == invitee.id

    # Invitee withdraws (GDPR) → roster empties.
    with _as_user(invitee):
        r = await async_test_client.delete(f"/api/shares/{token}/membership")
        assert r.status_code == 204
    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.json() == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_revoked_link_blocks_join(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    invitee = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)

    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares", json={"password": "pw12"}
        )
        share_id = r.json()["id"]
        token = r.json()["token"]
        r = await async_test_client.delete(
            f"/api/projects/{exam.id}/shares/{share_id}"
        )
        assert r.status_code == 204

    with _as_user(invitee):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        assert r.status_code == 410  # gone


@pytest.mark.integration
@pytest.mark.asyncio
async def test_max_uses_enforced(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    a = await _make_user(async_test_db)
    b = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)

    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares",
            json={"password": "pw12", "max_uses": 1},
        )
        token = r.json()["token"]

    with _as_user(a):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        assert r.status_code == 200
    with _as_user(b):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        assert r.status_code == 410  # cap reached


@pytest.mark.integration
@pytest.mark.asyncio
async def test_owner_can_evict_member(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    invitee = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)

    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{exam.id}/shares", json={"password": "pw12"}
            )
        ).json()["token"]
    with _as_user(invitee):
        await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
    with _as_user(owner):
        r = await async_test_client.delete(
            f"/api/projects/{exam.id}/shares/roster/{invitee.id}"
        )
        assert r.status_code == 204
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.json() == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_preferred_ui_mode_endpoint_persists_without_side_effects(
    async_test_client, async_test_db
):
    user = await _make_user(async_test_db)
    with _as_user(user):
        r = await async_test_client.put(
            "/api/auth/me/ui-mode", json={"preferred_ui_mode": "student"}
        )
        assert r.status_code == 200
        assert r.json()["preferred_ui_mode"] == "student"

    # Persisted on the row; the dedicated endpoint must NOT stamp profile
    # confirmation (that side effect belongs to PUT /profile only).
    row = (
        await async_test_db.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert row.preferred_ui_mode == "student"
    assert row.profile_confirmed_at is None
    assert not row.mandatory_profile_completed


@pytest.mark.asyncio
async def test_vertretbar_onboarding_endpoint_persists_without_side_effects(
    async_test_client, async_test_db
):
    """POST /me/vertretbar-onboarding stamps the completion timestamp (extended
    plan-choice modal gate) and, like the ui-mode endpoint, must NOT trigger any
    profile-confirmation side effects."""
    user = await _make_user(async_test_db)
    assert user.vertretbar_onboarding_completed_at is None

    with _as_user(user):
        r = await async_test_client.post("/api/auth/me/vertretbar-onboarding")
        assert r.status_code == 200
        assert r.json()["vertretbar_onboarding_completed_at"] is not None

    row = (
        await async_test_db.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert row.vertretbar_onboarding_completed_at is not None
    assert row.profile_confirmed_at is None
    assert not row.mandatory_profile_completed


@pytest.mark.asyncio
async def test_auth_me_surfaces_vertretbar_onboarding_flag(
    async_test_client, async_test_db
):
    """The one-time modal gates on user.vertretbar_onboarding_completed_at read
    from the user-hydration endpoints, so both /auth/me (fallback) and
    /auth/me/contexts (primary) must carry the flag — null before, set after."""
    user = await _make_user(async_test_db)

    with _as_user(user):
        before_me = await async_test_client.get("/api/auth/me")
        assert before_me.status_code == 200
        assert before_me.json()["vertretbar_onboarding_completed_at"] is None
        # /contexts nests the user payload under "user" (the frontend reads
        # contexts.user to hydrate the auth store).
        before_ctx = await async_test_client.get("/api/auth/me/contexts")
        assert before_ctx.status_code == 200
        assert before_ctx.json()["user"]["vertretbar_onboarding_completed_at"] is None

        await async_test_client.post("/api/auth/me/vertretbar-onboarding")

        after_me = await async_test_client.get("/api/auth/me")
        assert after_me.json()["vertretbar_onboarding_completed_at"] is not None
        after_ctx = await async_test_client.get("/api/auth/me/contexts")
        assert after_ctx.json()["user"]["vertretbar_onboarding_completed_at"] is not None


_MODERN_LAYOUT = {
    "mode": "modern",
    "case_position": "left",
    "notes_position": "right",
    "outline_position": "none",
}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_exam_layout_endpoint_persists_without_side_effects(
    async_test_client, async_test_db
):
    """PUT /me/exam-layout stores the complete layout object and, like the
    ui-mode endpoint, must NOT trigger any profile-confirmation side effects."""
    user = await _make_user(async_test_db)
    with _as_user(user):
        r = await async_test_client.put(
            "/api/auth/me/exam-layout", json={"exam_layout_prefs": _MODERN_LAYOUT}
        )
        assert r.status_code == 200, r.text
        assert r.json()["exam_layout_prefs"] == _MODERN_LAYOUT

    row = (
        await async_test_db.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert row.exam_layout_prefs == _MODERN_LAYOUT
    assert row.profile_confirmed_at is None
    assert not row.mandatory_profile_completed


@pytest.mark.asyncio
async def test_exam_layout_state_mode(async_test_client, async_test_db):
    """Mode "state" (state-specific exam interface) needs a Bundesland code;
    its display settings are validated and survive a switch to another mode."""
    user = await _make_user(async_test_db)

    async def _row():
        return (
            await async_test_db.execute(select(User).where(User.id == user.id))
        ).scalar_one()

    with _as_user(user):
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "state"}},
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "state", "state_code": "XX"}},
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={
                "exam_layout_prefs": {
                    "mode": "state",
                    "state_code": "BW",
                    "state_ui": {"align": "sideways"},
                }
            },
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={
                "exam_layout_prefs": {
                    "mode": "state",
                    "state_code": "NW",
                    "state_ui": {"theme": "neon"},
                }
            },
        )
        assert r.status_code == 422

        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={
                "exam_layout_prefs": {
                    "mode": "state",
                    "state_code": "NW",
                    "state_ui": {"theme": "contrast", "spellcheck": False},
                }
            },
        )
        assert r.status_code == 200, r.text
        stored = (await _row()).exam_layout_prefs
        assert stored["state_code"] == "NW"
        assert stored["state_ui"] == {"theme": "contrast", "spellcheck": False}

        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={
                "exam_layout_prefs": {
                    "mode": "state",
                    "state_code": "BW",
                    "state_ui": {"align": "justify", "hide_time": True},
                }
            },
        )
        assert r.status_code == 200, r.text
        stored = (await _row()).exam_layout_prefs
        assert stored["mode"] == "state"
        assert stored["state_code"] == "BW"
        assert stored["state_ui"] == {"align": "justify", "hide_time": True}

        # Switching to modern keeps the state settings for a later switch back.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {**stored, "mode": "modern"}},
        )
        assert r.status_code == 200
        stored = (await _row()).exam_layout_prefs
        assert stored["mode"] == "modern"
        assert stored["state_code"] == "BW"
        assert stored["state_ui"] == {"align": "justify", "hide_time": True}


@pytest.mark.asyncio
async def test_exam_layout_validation_and_defaults(async_test_client, async_test_db):
    """The Pydantic layer owns the shape: minimal bodies complete to the
    canonical object, bad literals 422, unknown keys never reach the row,
    null clears, and a classic write keeps the stored docking positions."""
    user = await _make_user(async_test_db)

    async def _row():
        return (
            await async_test_db.execute(select(User).where(User.id == user.id))
        ).scalar_one()

    with _as_user(user):
        # Minimal modern body -> panel-position defaults fill in.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout", json={"exam_layout_prefs": {"mode": "modern"}}
        )
        assert r.status_code == 200, r.text
        assert r.json()["exam_layout_prefs"] == {
            "mode": "modern",
            "case_position": "left",
            "notes_position": "right",
            "outline_position": "right",
        }

        # Invalid literals are rejected by validation.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "sideways"}},
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "modern", "case_position": "none"}},
        )
        assert r.status_code == 422

        # Unknown keys are dropped (extra='ignore'), never stored.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {**_MODERN_LAYOUT, "case_width": 480}},
        )
        assert r.status_code == 200
        assert "case_width" not in r.json()["exam_layout_prefs"]
        assert (await _row()).exam_layout_prefs == _MODERN_LAYOUT

        # A classic write stores the full object — docking positions survive
        # the round-trip instead of being reset.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={
                "exam_layout_prefs": {
                    "mode": "classic",
                    "case_position": "right",
                    "notes_position": "none",
                    "outline_position": "left",
                }
            },
        )
        assert r.status_code == 200
        assert (await _row()).exam_layout_prefs == {
            "mode": "classic",
            "case_position": "right",
            "notes_position": "none",
            "outline_position": "left",
        }

        # Drag-resized panel widths: optional, bounded, and only stored once
        # actually set (exclude_none keeps the canonical shape lean).
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "modern", "left_panel_width": 500}},
        )
        assert r.status_code == 200
        stored = (await _row()).exam_layout_prefs
        assert stored["left_panel_width"] == 500
        assert "right_panel_width" not in stored

        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "modern", "left_panel_width": 100}},
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            "/api/auth/me/exam-layout",
            json={"exam_layout_prefs": {"mode": "modern", "right_panel_width": 9000}},
        )
        assert r.status_code == 422

        # Explicit null clears back to never-configured.
        r = await async_test_client.put(
            "/api/auth/me/exam-layout", json={"exam_layout_prefs": None}
        )
        assert r.status_code == 200
        assert r.json()["exam_layout_prefs"] is None
        assert (await _row()).exam_layout_prefs is None


@pytest.mark.asyncio
async def test_auth_me_surfaces_exam_layout_prefs(async_test_client, async_test_db):
    """The labeling hosts resolve the layout preference from the boot fetch,
    so /auth/me (fallback), /auth/me/contexts (primary), and /auth/profile must
    all carry it — null before, the stored object after."""
    user = await _make_user(async_test_db)

    with _as_user(user):
        assert (await async_test_client.get("/api/auth/me")).json()[
            "exam_layout_prefs"
        ] is None
        assert (await async_test_client.get("/api/auth/me/contexts")).json()["user"][
            "exam_layout_prefs"
        ] is None
        assert (await async_test_client.get("/api/auth/profile")).json()[
            "exam_layout_prefs"
        ] is None

        await async_test_client.put(
            "/api/auth/me/exam-layout", json={"exam_layout_prefs": _MODERN_LAYOUT}
        )

        assert (await async_test_client.get("/api/auth/me")).json()[
            "exam_layout_prefs"
        ] == _MODERN_LAYOUT
        assert (await async_test_client.get("/api/auth/me/contexts")).json()["user"][
            "exam_layout_prefs"
        ] == _MODERN_LAYOUT
        assert (await async_test_client.get("/api/auth/profile")).json()[
            "exam_layout_prefs"
        ] == _MODERN_LAYOUT


@pytest.mark.integration
@pytest.mark.asyncio
async def test_dashboard_reads_are_valid_sql(async_test_client, async_test_db):
    """Score-history (.as_float on JSON) + retention (CASE) must execute.

    These power the dashboard charts; both previously risked a Postgres error
    (JSONB-only accessor / bool->float cast). Empty data should yield [].
    """
    user = await _make_user(async_test_db)
    with _as_user(user):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200
        assert r.json() == []
        r = await async_test_client.get("/api/student/retention")
        assert r.status_code == 200
        assert r.json() == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_srs_stats_empty_deck(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    deck = Project(
        id=str(uuid.uuid4()),
        title="Deck",
        created_by=owner.id,
        is_private=True,
        kind="flashcard_collection",
        origin="student",
    )
    async_test_db.add(deck)
    await async_test_db.commit()
    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{deck.id}/srs/stats")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 0 and body["due_today"] == 0
        r = await async_test_client.get(f"/api/projects/{deck.id}/srs/due")
        assert r.status_code == 200
        assert r.json() == {"cards": [], "total": 0}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_share_info_returns_kind(async_test_client, async_test_db):
    """The join-page preview exposes the project kind so the client can route to
    the exam vs deck surface after joining (issue #35 discovery)."""
    owner = await _make_user(async_test_db)
    invitee = await _make_user(async_test_db)
    deck = await _make_deck(async_test_db, owner)
    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{deck.id}/shares", json={"password": "pw12"}
            )
        ).json()["token"]
    with _as_user(invitee):
        r = await async_test_client.get(f"/api/shares/{token}")
        assert r.status_code == 200, r.text
        assert r.json()["kind"] == "flashcard_collection"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_discover_lists_only_listed_student_shares(
    async_test_client, async_test_db
):
    """GET /shares/discover surfaces listed student exams + decks (not unlisted,
    not the caller's own), tags kind, and marks already-joined items."""
    owner = await _make_user(async_test_db)
    browser = await _make_user(async_test_db)
    listed_exam = await _make_exam(async_test_db, owner)
    unlisted_exam = await _make_exam(async_test_db, owner)
    listed_deck = await _make_deck(async_test_db, owner)

    with _as_user(owner):
        listed_token = (
            await async_test_client.post(
                f"/api/projects/{listed_exam.id}/shares",
                json={"password": "pw12", "is_listed": True},
            )
        ).json()["token"]
        await async_test_client.post(
            f"/api/projects/{unlisted_exam.id}/shares",
            json={"password": "pw12", "is_listed": False},
        )
        await async_test_client.post(
            f"/api/projects/{listed_deck.id}/shares",
            json={"password": "pw12", "is_listed": True},
        )

    with _as_user(browser):
        r = await async_test_client.get("/api/shares/discover")
        assert r.status_code == 200, r.text
        by_pid = {it["project_id"]: it for it in r.json()}
        assert listed_exam.id in by_pid
        assert listed_deck.id in by_pid
        assert unlisted_exam.id not in by_pid  # listing is opt-in
        assert by_pid[listed_exam.id]["kind"] == "exam"
        assert by_pid[listed_deck.id]["kind"] == "flashcard_collection"
        assert by_pid[listed_exam.id]["already_member"] is False
        assert "owner_name" in by_pid[listed_exam.id]

    # Owner does not see their OWN shares in the directory.
    with _as_user(owner):
        r = await async_test_client.get("/api/shares/discover")
        assert all(it["project_id"] != listed_exam.id for it in r.json())

    # After joining, the item flips to already_member.
    with _as_user(browser):
        await async_test_client.post(
            f"/api/shares/{listed_token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        r = await async_test_client.get("/api/shares/discover")
        by_pid = {it["project_id"]: it for it in r.json()}
        assert by_pid[listed_exam.id]["already_member"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_revoked_link_not_discoverable(async_test_client, async_test_db):
    owner = await _make_user(async_test_db)
    browser = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    with _as_user(owner):
        res = (
            await async_test_client.post(
                f"/api/projects/{exam.id}/shares",
                json={"password": "pw12", "is_listed": True},
            )
        ).json()
        await async_test_client.delete(
            f"/api/projects/{exam.id}/shares/{res['id']}"
        )
    with _as_user(browser):
        r = await async_test_client.get("/api/shares/discover")
        assert all(it["project_id"] != exam.id for it in r.json())


@pytest.mark.integration
@pytest.mark.asyncio
async def test_srs_reads_allow_consented_member_deny_stranger(
    async_test_client, async_test_db
):
    """A consented share member can study a shared deck (own per-user SRS); a
    stranger is denied (issue #35 deck discovery)."""
    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    stranger = await _make_user(async_test_db)
    deck = await _make_deck(async_test_db, owner)

    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{deck.id}/shares",
                json={"password": "pw12", "is_listed": True},
            )
        ).json()["token"]

    with _as_user(member):
        await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        assert (
            await async_test_client.get(f"/api/projects/{deck.id}/srs/due")
        ).status_code == 200
        assert (
            await async_test_client.get(f"/api/projects/{deck.id}/srs/stats")
        ).status_code == 200

    with _as_user(stranger):
        assert (
            await async_test_client.get(f"/api/projects/{deck.id}/srs/due")
        ).status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["exam", None])
async def test_srs_routes_only_serve_flashcard_collections(
    async_test_client, async_test_db, kind
):
    """The study queue hands out task fields; on an exam (or a generic
    project) that would bypass blinding and the SEB gate, so only flashcard
    collections are decks. A participant who joined the exam gets 404."""
    from project_models import Task

    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    project = await _make_exam(async_test_db, owner)
    async_test_db.add(
        Task(
            id=str(uuid.uuid4()),
            project_id=project.id,
            data={"front": "Frage", "back": "Lösung"},
            inner_id=1,
        )
    )
    await async_test_db.commit()
    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{project.id}/shares",
                json={"password": "pw12", "is_listed": True},
            )
        ).json()["token"]
    with _as_user(member):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "pw12", "gdpr_consent": True},
        )
        assert r.status_code in (200, 201), r.text
    # A generic project keeps the members it had when it was an exam.
    project.kind = kind
    await async_test_db.commit()

    base = f"/api/projects/{project.id}/srs"
    for user in (member, owner):
        with _as_user(user):
            for path in (f"{base}/due", f"{base}/stats", f"{base}/settings"):
                r = await async_test_client.get(path)
                assert r.status_code == 404, (path, r.text)
                assert r.json()["detail"] == "Deck not found"
            r = await async_test_client.put(f"{base}/settings", json={"new_per_day": 5})
            assert r.status_code == 404


@pytest.mark.integration
@pytest.mark.asyncio
async def test_kind_origin_write_once_on_create(async_test_client, async_test_db):
    user = await _make_user(async_test_db)
    with _as_user(user):
        r = await async_test_client.post(
            "/api/projects/",
            json={
                "title": "Deck",
                "is_private": True,
                "kind": "flashcard_collection",
                "origin": "student",
            },
        )
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body["kind"] == "flashcard_collection"
        assert body["origin"] == "student"


async def _seed_graded_attempt(db, exam, student, *, grader_id):
    """Task + student annotation + AI-judge and human-Korrektur evaluation rows.

    Persists the nested-canonical ``metrics`` shape every writer produces
    (``{"<metric>": {"value": ...}}``) — the roster/score-history regression
    this file guards is that readers must extract the nested value, not a
    top-level ``metrics->>'value'`` no writer ever wrote.
    """
    from datetime import timedelta

    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation, Task

    t0 = datetime.now(timezone.utc)
    task = Task(
        id=str(uuid.uuid4()),
        project_id=exam.id,
        data={"sachverhalt": "A verkauft B ein Auto.", "musterloesung": "..."},
        inner_id=1,
    )
    db.add(task)
    await db.flush()
    annotation = Annotation(
        id=str(uuid.uuid4()),
        task_id=task.id,
        project_id=exam.id,
        completed_by=student.id,
        result=[{"from_name": "loesung", "value": {"text": ["Anspruch aus § 433 II BGB..."]}}],
    )
    db.add(annotation)
    run = EvaluationRun(
        id=str(uuid.uuid4()),
        project_id=exam.id,
        model_id="immediate",
        evaluation_type_ids=[],
        metrics={},
        created_by=grader_id,
    )
    db.add(run)
    await db.flush()
    judge_run = EvaluationJudgeRun(
        id=str(uuid.uuid4()), evaluation_id=run.id, judge_model_id="gpt-5.4-mini"
    )
    db.add(judge_run)
    await db.flush()

    # The Korrektur is the teacher's own grading run (model_id "human").
    human_run = EvaluationRun(
        id=str(uuid.uuid4()),
        project_id=exam.id,
        model_id="human",
        evaluation_type_ids=[],
        metrics={},
        created_by=grader_id,
    )
    db.add(human_run)
    await db.flush()
    human_judge_run = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=human_run.id)
    db.add(human_judge_run)
    await db.flush()

    def _eval_row(metric_key: str, value: float, grade_points: int, created_at, created_by):
        human = metric_key.startswith("korrektur_")
        return TaskEvaluation(
            id=str(uuid.uuid4()),
            evaluation_id=(human_run if human else run).id,
            judge_run_id=(human_judge_run if human else judge_run).id,
            task_id=task.id,
            annotation_id=annotation.id,
            field_name="loesung",
            evaluation_config_id=metric_key,
            answer_type="long_text",
            ground_truth="...",
            prediction="Anspruch aus § 433 II BGB...",
            metrics={
                metric_key: {
                    "value": value,
                    "method": metric_key,
                    "details": {
                        "raw_score": int(value * 100),
                        "grade_points": grade_points,
                        "passed": grade_points >= 4,
                    },
                    "error": None,
                }
            },
            passed=grade_points >= 4,
            created_at=created_at,
            created_by=created_by,
        )

    # AI judge first (0.83 → 12 Punkte), human Korrektur later (0.66 → 8
    # Punkte): the Korrektur is the attempt's grade, so "best" and "last"
    # are 0.66 although the AI graded higher, and both rows on ONE
    # annotation are ONE attempt. They must differ by grader:
    # uq_task_evaluations_cell (migration 049) is unique per grader, so the
    # AI row is grader-less (created_by=None) and the human Korrektur row
    # carries the grader — otherwise the two rows collide on the same cell.
    db.add(_eval_row("llm_judge_falloesung", 0.83, 12, t0, None))
    db.add(_eval_row("korrektur_falloesung", 0.66, 8, t0 + timedelta(minutes=5), grader_id))
    await db.commit()
    return annotation


@pytest.mark.integration
@pytest.mark.asyncio
async def test_roster_scores_read_nested_canonical_metrics(
    async_test_client, async_test_db
):
    """Regression: roster/cohort scores were dead because readers looked for a
    top-level ``metrics->>'value'`` that no metric writer produces."""
    owner = await _make_user(async_test_db)
    invitee = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)

    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares", json={"password": "klausur2026"}
        )
        token = r.json()["token"]
    with _as_user(invitee):
        r = await async_test_client.post(
            f"/api/shares/{token}/join",
            json={"password": "klausur2026", "gdpr_consent": True},
        )
        assert r.status_code == 200

    await _seed_graded_attempt(async_test_db, exam, invitee, grader_id=owner.id)

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        (member,) = r.json()
        assert member["user_id"] == invitee.id
        # The human Korrektur replaces the higher AI grade of the same answer.
        assert member["best_score"] == pytest.approx(0.66)
        assert member["last_score"] == pytest.approx(0.66)
        assert member["attempts"] == 1  # two eval rows, one annotation

        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200
        (ranked,) = r.json()
        assert ranked["best_score"] == pytest.approx(0.66)
        assert ranked["rank"] == 1
        # The owner looks at someone else's row.
        assert ranked["is_current_user"] is False

    # The invitee sees the same row marked as their own: names can be
    # pseudonyms, so the "Du" pill needs the server to say which row it is.
    with _as_user(invitee):
        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200
        (own,) = r.json()
        assert own["user_id"] == invitee.id
        assert own["is_current_user"] is True


async def _seed_attempt_rows(db, exam, student, rows, *, cancelled=False, attempted_at=None):
    """A task, one annotation of ``student`` (``was_cancelled=cancelled``,
    created at ``attempted_at`` when given) and one ``task_evaluations`` row
    per ``(model_id, config_id, metrics, created_at[, grading_origin[,
    field_name]]])`` in ``rows`` (field ``loesung`` by default), each in its
    own run."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation, Task

    task = Task(id=str(uuid.uuid4()), project_id=exam.id, data={"sachverhalt": "S"}, inner_id=1)
    db.add(task)
    await db.flush()
    annotation = Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=exam.id, completed_by=student.id,
        result=[{"from_name": "loesung", "value": {"text": ["..."]}}],
        was_cancelled=cancelled,
    )
    if attempted_at is not None:
        annotation.created_at = attempted_at
    db.add(annotation)
    await db.flush()
    for model_id, config_id, metrics, created_at, *rest in rows:
        origin = rest[0] if rest else None
        field_name = rest[1] if len(rest) > 1 else "loesung"
        run = EvaluationRun(
            id=str(uuid.uuid4()), project_id=exam.id, model_id=model_id,
            evaluation_type_ids=[], metrics={}, created_by=exam.created_by,
        )
        db.add(run)
        await db.flush()
        judge_run = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id)
        db.add(judge_run)
        await db.flush()
        db.add(TaskEvaluation(
            id=str(uuid.uuid4()), evaluation_id=run.id, judge_run_id=judge_run.id,
            task_id=task.id, annotation_id=annotation.id, field_name=field_name,
            evaluation_config_id=config_id, answer_type="long_text",
            ground_truth="M", prediction="...", metrics=metrics, passed=True,
            created_at=created_at, grading_origin=origin,
        ))
    await db.commit()
    return annotation


async def _join(client, owner, member, exam):
    with _as_user(owner):
        r = await client.post(f"/api/projects/{exam.id}/shares", json={"password": "klausur2026"})
        token = r.json()["token"]
    with _as_user(member):
        r = await client.post(
            f"/api/shares/{token}/join", json={"password": "klausur2026", "gdpr_consent": True}
        )
        assert r.status_code == 200, r.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cohort_scores_read_only_the_current_grading_of_each_cell(
    async_test_client, async_test_db
):
    """The roster and the cohort leaderboard read a member's current grading
    (shared/current_scores.py), not every row ever written: a re-grade
    replaces the earlier grading of its cell, and a draft that waits for the
    teacher's release is no score yet."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _join(async_test_client, owner, member, exam)
    t0 = datetime.now(timezone.utc)
    judge = "cfg-judge"
    await _seed_attempt_rows(async_test_db, exam, member, [
        # First grading on submit, then a released re-grade of the same cell.
        ("immediate", judge, {"llm_judge_custom": 0.9, "raw_score": 0.9}, t0),
        ("immediate", judge, {"llm_judge_custom": 0.4, "raw_score": 0.4}, t0 + timedelta(minutes=1)),
        # A newer re-grade that still waits for the teacher.
        ("immediate", judge, {
            "llm_judge_custom": 0.95,
            "llm_judge_custom_details": {"review": {"status": "draft", "reason": "regrade"}},
        }, t0 + timedelta(minutes=2)),
        # A teacher's later batch run of a semantic metric over the graded
        # answer: it filled no gap, so it is no grade of the student.
        ("gpt-5-mini", "cfg-bert", {
            "bertscore": {"value": 0.99, "method": "bertscore", "details": {}},
        }, t0 + timedelta(minutes=3), "batch"),
    ])

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        (row,) = r.json()
        assert row["best_score"] == pytest.approx(0.4)
        assert row["last_score"] == pytest.approx(0.4)
        assert row["attempts"] == 1
        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200, r.text
        (ranked,) = r.json()
        assert ranked["best_score"] == pytest.approx(0.4)


def _graded(metric: str, value: float) -> dict:
    """A nested-canonical grading row of ``metric`` scoring ``value``."""
    return {metric: {"value": value, "method": metric, "details": {}, "error": None}}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cohort_scores_take_the_korrektur_over_the_ai_grade(
    async_test_client, async_test_db
):
    """A human Korrektur is the attempt's grade, as in the LMS grade
    passback: a passing AI grade never outranks a failing Korrektur of the
    same answer, also when the AI grading is newer; with several graders
    the most recently edited Korrektur counts; an attempt without a
    Korrektur keeps its AI grade."""
    from datetime import timedelta

    from sqlalchemy import update

    from models import TaskEvaluation

    owner = await _make_user(async_test_db)
    corrected = await _make_user(async_test_db)
    ai_only = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _join(async_test_client, owner, corrected, exam)
    await _join(async_test_client, owner, ai_only, exam)
    t0 = datetime.now(timezone.utc)

    # First attempt: AI 0.9, a failing Korrektur 0.3, then a newer AI
    # re-grade 0.95 of the same answer. The Korrektur stays the grade.
    await _seed_attempt_rows(async_test_db, exam, corrected, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.9), t0),
        ("human", "korrektur_falloesung", _graded("korrektur_falloesung", 0.3),
         t0 + timedelta(minutes=1)),
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.95),
         t0 + timedelta(minutes=2), "regrade"),
    ], attempted_at=t0)
    # Second attempt: two graders of the same method. The first-written
    # Korrektur (0.2) was edited last, so it is final over the later-written
    # one (0.7).
    second = await _seed_attempt_rows(async_test_db, exam, corrected, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.8),
         t0 + timedelta(hours=1)),
        ("human", "korrektur_custom", _graded("korrektur_custom", 0.2),
         t0 + timedelta(hours=1, minutes=1)),
        ("human", "korrektur_custom_b", _graded("korrektur_custom", 0.7),
         t0 + timedelta(hours=1, minutes=2)),
    ], attempted_at=t0 + timedelta(hours=1))
    edited_first = (
        await async_test_db.execute(
            select(TaskEvaluation.id).where(
                TaskEvaluation.annotation_id == second.id,
                TaskEvaluation.evaluation_config_id == "korrektur_custom",
            )
        )
    ).scalar_one()
    await async_test_db.execute(
        update(TaskEvaluation)
        .where(TaskEvaluation.id == edited_first)
        .values(updated_at=t0 + timedelta(hours=2))
    )
    await async_test_db.commit()
    # A member graded by the AI only keeps the AI grade.
    await _seed_attempt_rows(async_test_db, exam, ai_only, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.5), t0),
    ], attempted_at=t0)

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        by_user = {row["user_id"]: row for row in r.json()}
        assert by_user[corrected.id]["best_score"] == pytest.approx(0.3)
        assert by_user[corrected.id]["last_score"] == pytest.approx(0.2)
        assert by_user[corrected.id]["attempts"] == 2
        assert by_user[ai_only.id]["best_score"] == pytest.approx(0.5)

        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200, r.text
        ranked = r.json()
        assert [row["user_id"] for row in ranked] == [ai_only.id, corrected.id]
        # Each seeded attempt is its own task, so across the tasks the
        # member ranks by the mean of their best per task (0.3 and 0.2).
        assert ranked[1]["best_score"] == pytest.approx(0.25)
        assert ranked[1]["last_score"] == pytest.approx(0.2)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cohort_score_of_several_ai_cells_ignores_the_write_order(
    async_test_client, async_test_db
):
    """An attempt with several current AI gradings takes the one of the
    headline metric (the report's headline order: the Falllösung judge
    before the custom judge), and among cells of the same metric the same
    one whichever was written first."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    t0 = datetime.now(timezone.utc)
    later = t0 + timedelta(minutes=1)
    custom = ("immediate", "cfg-custom", _graded("llm_judge_custom", 0.2))
    falloesung = ("immediate", "cfg-falloesung", _graded("llm_judge_falloesung", 0.9))
    field_a = ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.6))
    field_b = ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.3))
    seeds = {
        "metrics_custom_first": [(*custom, t0), (*falloesung, later)],
        "metrics_falloesung_first": [(*falloesung, t0), (*custom, later)],
        "fields_a_first": [(*field_a, t0, None, "teil_a"), (*field_b, later, None, "teil_b")],
        "fields_b_first": [(*field_b, t0, None, "teil_b"), (*field_a, later, None, "teil_a")],
    }
    members = {}
    for name, rows in seeds.items():
        members[name] = await _make_user(async_test_db)
        await _join(async_test_client, owner, members[name], exam)
        await _seed_attempt_rows(async_test_db, exam, members[name], rows, attempted_at=t0)

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        by_user = {row["user_id"]: row for row in r.json()}
    scores = {
        name: (by_user[m.id]["best_score"], by_user[m.id]["last_score"])
        for name, m in members.items()
    }
    assert scores["metrics_custom_first"] == pytest.approx((0.9, 0.9))
    assert scores["metrics_falloesung_first"] == pytest.approx((0.9, 0.9))
    assert scores["fields_a_first"][0] is not None
    assert scores["fields_a_first"] == scores["fields_b_first"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cohort_scores_leave_out_cancelled_annotations(
    async_test_client, async_test_db
):
    """A cancelled annotation is no attempt: its grading neither raises the
    best score nor counts as an attempt."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _join(async_test_client, owner, member, exam)
    t0 = datetime.now(timezone.utc)
    await _seed_attempt_rows(async_test_db, exam, member, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.4), t0),
    ], attempted_at=t0)
    await _seed_attempt_rows(async_test_db, exam, member, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.9),
         t0 + timedelta(hours=1)),
    ], cancelled=True, attempted_at=t0 + timedelta(hours=1))

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        (row,) = r.json()
        assert row["best_score"] == pytest.approx(0.4)
        assert row["last_score"] == pytest.approx(0.4)
        assert row["attempts"] == 1
        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200, r.text
        (ranked,) = r.json()
        assert ranked["best_score"] == pytest.approx(0.4)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cohort_leaderboard_shape_is_the_bare_list_unless_opted_in(
    async_test_client, async_test_db
):
    """Callers from before core 2.126 (API keys with results:read included)
    keep the bare list of rows; ``include_tasks=true`` or a ``task_id``
    returns the object with the task list, ranking the same rows."""
    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _join(async_test_client, owner, member, exam)
    t0 = datetime.now(timezone.utc)
    annotation = await _seed_attempt_rows(async_test_db, exam, member, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.4), t0),
    ], attempted_at=t0)
    url = f"/api/projects/{exam.id}/cohort-leaderboard"

    with _as_user(owner):
        r = await async_test_client.get(url)
        assert r.status_code == 200, r.text
        bare = r.json()
        assert isinstance(bare, list)
        (row,) = bare
        assert row["user_id"] == member.id
        assert row["best_score"] == pytest.approx(0.4)
        assert row["rank"] == 1

        r = await async_test_client.get(url, params={"include_tasks": "true"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["leaderboard"] == bare
        assert body["total"] == 1
        assert body["task_id"] is None
        assert body["score_rule"] == "mean_of_task_bests"
        assert [t["id"] for t in body["tasks"]] == [annotation.task_id]
        assert body["default_task_id"] is None

        r = await async_test_client.get(url, params={"task_id": annotation.task_id})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["leaderboard"] == bare
        assert body["task_id"] == annotation.task_id
        assert body["score_rule"] == "best_attempt"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_reads_the_flat_judge_row(async_test_client, async_test_db):
    """The judge's grading on submit is stored flat (``{"llm_judge_custom":
    0.71, "llm_judge_custom_details": {...}}``), the lexical metrics nested.
    Both reach the student's score history through the one row-score reader;
    the flat row's ``_grade_points`` twin is no second score."""
    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    t0 = datetime.now(timezone.utc)
    await _seed_attempt_rows(async_test_db, exam, student, [
        ("immediate", "cfg-judge", {
            "llm_judge_custom": 0.71,
            "llm_judge_custom_details": {"score": 4, "reasoning": "ok"},
            "raw_score": 0.71,
        }, t0),
        ("immediate", "cfg-bleu", {
            "bleu": {"value": 0.32, "method": "bleu", "details": {}},
            "raw_score": 0.32,
        }, t0),
    ])

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        scores = sorted(round(p["score"], 2) for p in r.json())
    assert scores == [0.32, 0.71]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_leaves_out_a_cancelled_attempt(async_test_client, async_test_db):
    """A withdrawn, already graded attempt is no point of the progress
    chart; the resubmitted attempt is."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    t0 = datetime.now(timezone.utc)
    await _seed_attempt_rows(async_test_db, exam, student, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.9), t0),
    ], cancelled=True, attempted_at=t0)
    await _seed_attempt_rows(async_test_db, exam, student, [
        ("immediate", "cfg-judge", _graded("llm_judge_falloesung", 0.4),
         t0 + timedelta(hours=1)),
    ], attempted_at=t0 + timedelta(hours=1))

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        scores = [round(p["score"], 2) for p in r.json()]
    assert scores == [0.4]


async def _configure(db, exam, metrics_by_config, key="evaluation_configs"):
    exam.evaluation_config = {
        key: [
            {"id": config_id, "metric": metric, "enabled": True}
            for config_id, metric in metrics_by_config.items()
        ]
    }
    db.add(exam)
    await db.commit()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("config_key", ["evaluation_configs", "multi_field_evaluations"])
async def test_member_grade_is_the_judge_not_the_semantic_metric(
    async_test_client, async_test_db, config_key
):
    """A student's grade comes from the LLM judge or the Korrektur, never from
    a lexical or semantic metric. With an LLM judge and bertscore on submit,
    the bertscore row written 20 s after the judge (0.91) is neither the
    member's best nor last score, and the score history plots only the
    judge's 0.55. A project stored under the legacy
    ``multi_field_evaluations`` key grades the same way."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _configure(
        async_test_db, exam, {"cfg-judge": "llm_judge_custom", "cfg-bert": "bertscore"}, config_key
    )
    await _join(async_test_client, owner, member, exam)
    t0 = datetime.now(timezone.utc)
    await _seed_attempt_rows(async_test_db, exam, member, [
        ("immediate", "cfg-judge", {"llm_judge_custom": 0.55, "raw_score": 0.55}, t0),
        ("immediate", "cfg-bert", {
            "bertscore": {"value": 0.91, "method": "bertscore", "details": {}},
        }, t0 + timedelta(seconds=20)),
    ])

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        (row,) = r.json()
        assert row["best_score"] == pytest.approx(0.55)
        assert row["last_score"] == pytest.approx(0.55)
        assert row["attempts"] == 1
        r = await async_test_client.get(f"/api/projects/{exam.id}/cohort-leaderboard")
        assert r.status_code == 200, r.text
        (ranked,) = r.json()
        assert ranked["best_score"] == pytest.approx(0.55)
    with _as_user(member):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        assert [round(p["score"], 2) for p in r.json()] == [0.55]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_member_grade_falls_back_without_a_grade_bearing_method(
    async_test_client, async_test_db
):
    """A project with only lexical and semantic methods has no judge or
    Korrektur to grade by, so its scores still reach the roster and the
    score history."""
    from datetime import timedelta

    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _configure(async_test_db, exam, {"cfg-bleu": "bleu", "cfg-bert": "bertscore"})
    await _join(async_test_client, owner, member, exam)
    t0 = datetime.now(timezone.utc)
    await _seed_attempt_rows(async_test_db, exam, member, [
        ("immediate", "cfg-bleu", {"bleu": {"value": 0.32, "method": "bleu", "details": {}}}, t0),
        ("immediate", "cfg-bert", {
            "bertscore": {"value": 0.91, "method": "bertscore", "details": {}},
        }, t0 + timedelta(seconds=20)),
    ])

    with _as_user(owner):
        r = await async_test_client.get(f"/api/projects/{exam.id}/shares/roster")
        assert r.status_code == 200, r.text
        (row,) = r.json()
        assert row["best_score"] == pytest.approx(0.91)
        assert row["last_score"] == pytest.approx(0.91)
    with _as_user(member):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        assert sorted(round(p["score"], 2) for p in r.json()) == [0.32, 0.91]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_reads_nested_canonical_metrics(
    async_test_client, async_test_db
):
    """Same regression for the student dashboard's /score-history curve."""
    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    await _seed_graded_attempt(async_test_db, exam, student, grader_id=owner.id)

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        points = r.json()
        assert len(points) == 2  # one point per evaluation row, ascending
        assert points[0]["score"] == pytest.approx(0.83)
        assert points[1]["score"] == pytest.approx(0.66)
        assert points[0]["project_id"] == exam.id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_labels_sources_and_excludes_batch_runs(
    async_test_client, async_test_db
):
    """Issue #322: points carry a ``source`` lane label ('ki' for the
    immediate grading, 'human' for Korrektur runs), and batch/research runs
    (any other model_id — they grade BOTH tier variants of every exam) are
    excluded so the curve doesn't double-count."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation, Task

    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    task = Task(
        id=str(uuid.uuid4()),
        project_id=exam.id,
        data={"sachverhalt": "S", "musterloesung": "M"},
        inner_id=1,
    )
    async_test_db.add(task)
    await async_test_db.flush()
    annotation = Annotation(
        id=str(uuid.uuid4()),
        task_id=task.id,
        project_id=exam.id,
        completed_by=student.id,
        result=[{"from_name": "loesung", "value": {"text": ["..."]}}],
    )
    async_test_db.add(annotation)
    await async_test_db.flush()

    async def _run_with_row(model_id, metric_key, value, *, judge_model, created_by):
        run = EvaluationRun(
            id=str(uuid.uuid4()),
            project_id=exam.id,
            model_id=model_id,
            evaluation_type_ids=[],
            metrics={},
            created_by=owner.id,
        )
        async_test_db.add(run)
        await async_test_db.flush()
        jr = EvaluationJudgeRun(
            id=str(uuid.uuid4()), evaluation_id=run.id, judge_model_id=judge_model
        )
        async_test_db.add(jr)
        await async_test_db.flush()
        async_test_db.add(
            TaskEvaluation(
                id=str(uuid.uuid4()),
                evaluation_id=run.id,
                judge_run_id=jr.id,
                task_id=task.id,
                annotation_id=annotation.id,
                field_name="loesung",
                answer_type="long_text",
                ground_truth="M",
                prediction="...",
                metrics={
                    metric_key: {"value": value, "method": metric_key, "error": None}
                },
                passed=True,
                created_by=created_by,
            )
        )

    await _run_with_row(
        "immediate", "llm_judge_falloesung", 0.8, judge_model="gpt-5.4-mini",
        created_by=None,
    )
    # Human Korrektur run: model_id='human', judge_model_id NULL (prod shape).
    await _run_with_row(
        "human", "korrektur_falloesung", 0.6, judge_model=None, created_by=owner.id
    )
    # A batch/research run on the same annotation must NOT surface.
    await _run_with_row(
        "gpt-5.4-mini", "llm_judge_falloesung", 0.99, judge_model="gpt-5.4-mini",
        created_by=owner.id,
    )
    await async_test_db.commit()

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        points = r.json()
    assert len(points) == 2
    by_source = {p["source"]: p for p in points}
    assert by_source["ki"]["score"] == pytest.approx(0.8)
    assert by_source["human"]["score"] == pytest.approx(0.6)
    assert not any(p["score"] == pytest.approx(0.99) for p in points)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_carries_grade_points(async_test_client, async_test_db):
    """Each point lifts Notenpunkte from ``details.grade_points`` or the
    ``<metric>_grade_points`` sibling (rubric exams with their own
    Notenschlüssel chart through it instead of the Falllösung table); rows
    without a grade carry ``null``."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation, Task

    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    exam = await _make_exam(async_test_db, owner)
    task = Task(id=str(uuid.uuid4()), project_id=exam.id, data={"sachverhalt": "S"}, inner_id=1)
    async_test_db.add(task)
    await async_test_db.flush()
    annotation = Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=exam.id, completed_by=student.id,
        result=[{"from_name": "loesung", "value": {"text": ["..."]}}],
    )
    async_test_db.add(annotation)
    await async_test_db.flush()

    async def _row(model_id, metrics, field_name):
        run = EvaluationRun(
            id=str(uuid.uuid4()), project_id=exam.id, model_id=model_id,
            evaluation_type_ids=[], metrics={}, created_by=owner.id,
        )
        async_test_db.add(run)
        await async_test_db.flush()
        jr = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id, judge_model_id="gpt-5-mini")
        async_test_db.add(jr)
        await async_test_db.flush()
        async_test_db.add(TaskEvaluation(
            id=str(uuid.uuid4()), evaluation_id=run.id, judge_run_id=jr.id, task_id=task.id,
            annotation_id=annotation.id, field_name=field_name, answer_type="long_text",
            ground_truth="M", prediction="...", metrics=metrics, passed=True,
        ))

    # nested details.grade_points (immediate rubric judging, korrektur rows)
    await _row("immediate", {
        "llm_judge_rubric": {"value": 0.725, "method": "llm_judge_rubric", "error": None,
                             "details": {"grade_points": 12, "passed": True, "rubric_id": "r"}},
        "raw_score": 0.725,
    }, "loesung")
    # sibling key only (bulk-shaped row)
    await _row("human", {
        "korrektur_custom": {"value": 0.4, "method": "korrektur_custom", "error": None, "details": {}},
        "korrektur_custom_grade_points": 4.0,
    }, "loesung|b")
    # no grade at all → null
    await _row("immediate", {
        "llm_judge_custom": {"value": 0.5, "method": "llm_judge_custom", "error": None, "details": {}},
    }, "loesung|c")
    await async_test_db.commit()

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200, r.text
        points = r.json()
    by_score = {round(p["score"], 3): p for p in points}
    assert by_score[0.725]["grade_points"] == 12.0
    assert by_score[0.4]["grade_points"] == 4.0
    assert by_score[0.5]["grade_points"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_collection_kind_deck_shares_list_and_join(async_test_client, async_test_db):
    """The current student collections are kind='flashcard_collection' (the
    legacy cases above use 'flashcard_collection'); both list in the directory and
    join to the deck surface."""
    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    deck = await _make_deck(async_test_db, owner, kind="flashcard_collection")

    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{deck.id}/shares",
                json={"password": "pw12", "is_listed": True},
            )
        ).json()["token"]

    with _as_user(member):
        listed = {r["project_id"]: r for r in (await async_test_client.get("/api/shares/discover")).json()}
        assert listed[deck.id]["kind"] == "flashcard_collection"
        info = (await async_test_client.get(f"/api/shares/{token}")).json()
        assert info["kind"] == "flashcard_collection"
        r = await async_test_client.post(
            f"/api/shares/{token}/join", json={"password": "pw12", "gdpr_consent": True}
        )
        assert r.status_code == 200 and r.json()["status"] == "joined"
        assert (await async_test_client.get(f"/api/projects/{deck.id}/srs/due")).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_join_is_rate_limited_before_the_password_check(
    async_test_client, async_test_db, monkeypatch
):
    """Brute-force guard: when the shared limiter reports the user is over
    budget, join returns 429 with Retry-After and never touches the link (the
    limiter itself is a no-op under TESTING=true, so we force its verdict)."""
    owner = await _make_user(async_test_db)
    member = await _make_user(async_test_db)
    deck = await _make_deck(async_test_db, owner)
    with _as_user(owner):
        token = (
            await async_test_client.post(
                f"/api/projects/{deck.id}/shares", json={"password": "pw12"}
            )
        ).json()["token"]

    seen = {}

    async def _limited(request, endpoint, limits, user=None):
        seen["endpoint"], seen["limits"], seen["user"] = endpoint, limits, user
        return {"error": "Rate limit exceeded", "retry_after": 42}

    from rate_limiter import rate_limiter

    monkeypatch.setattr(rate_limiter, "check_rate_limit", _limited)
    with _as_user(member):
        r = await async_test_client.post(
            f"/api/shares/{token}/join", json={"password": "pw12", "gdpr_consent": True}
        )
    assert r.status_code == 429
    assert r.headers["retry-after"] == "42"
    assert seen["endpoint"] == "share_join"
    assert seen["limits"] == {"minute": (10, 60), "hour": (30, 3600)}
    assert str(seen["user"].id) == member.id
    # Not joined.
    with _as_user(member):
        assert (await async_test_client.get(f"/api/projects/{deck.id}/srs/due")).status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
async def test_score_history_scope_all_includes_research_projects(
    async_test_client, async_test_db
):
    """benger dashboard: scope=all drops the origin/kind filter so graded
    attempts on research projects count too; the default stays student-only."""
    owner = await _make_user(async_test_db)
    student = await _make_user(async_test_db)
    research = Project(
        id=str(uuid.uuid4()), title="Forschung", created_by=owner.id,
        is_private=False, is_public=True, public_role="ANNOTATOR",
    )
    async_test_db.add(research)
    await async_test_db.commit()
    await _seed_graded_attempt(async_test_db, research, student, grader_id=owner.id)

    with _as_user(student):
        r = await async_test_client.get("/api/student/score-history")
        assert r.status_code == 200 and r.json() == []
        r = await async_test_client.get("/api/student/score-history", params={"scope": "all"})
        assert r.status_code == 200, r.text
        points = r.json()
        assert len(points) == 2
        assert {p["project_id"] for p in points} == {research.id}
        assert points[0]["kind"] is None
