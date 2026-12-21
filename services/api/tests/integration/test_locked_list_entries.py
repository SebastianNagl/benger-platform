"""Content that has not opened yet is listed as a locked entry, not left out.

A regular member sees a project, exam or deck whose access window has not
started in the project list (``GET /api/projects/`` with
``include_locked=true``) as a locked row: id, title, type and ``opens_at``
only. The project itself stays closed: its detail answers 403
``project_window_upcoming`` with the opening time, like its task endpoints.
Editors and own submissions are exempt, and nobody sees an entry they would
not see once it opens. The my-tasks rows mark a task that has not
opened yet the same way.

Real PostgreSQL: the async lane for the list, the sync lane for my-tasks.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from models import Organization, OrganizationMembership, User
from project_models import (
    Annotation,
    Project,
    ProjectOrganization,
    ProjectShareLink,
    ProjectShareMember,
    Task,
    TaskAssignment,
)

EXAM_CONFIG = (
    '<View><Text name="sv" value="$sachverhalt"/>'
    '<TextArea name="loesung" toName="sv"/></View>'
)


def _uid():
    return str(uuid.uuid4())


def _now():
    return datetime.now(timezone.utc)


def _window(state):
    now = _now()
    return {
        "upcoming": (now + timedelta(days=1), now + timedelta(days=1, hours=2)),
        "open": (now - timedelta(hours=1), now + timedelta(hours=1)),
        "closed": (now - timedelta(hours=3), now - timedelta(hours=1)),
        "none": (None, None),
    }[state]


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
        created_at=db_user.created_at or _now(),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


# ── builders (plain rows, for either session) ───────────────────────────────


def _new_user(superadmin=False):
    return User(
        id=_uid(),
        username=f"u-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Person",
        is_superadmin=superadmin,
        is_active=True,
        email_verified=True,
        created_at=_now(),
    )


def _new_org():
    return Organization(
        id=_uid(),
        name=f"org-{_uid()[:8]}",
        slug=f"org-{_uid()[:8]}",
        display_name="Org",
        created_at=_now(),
    )


def _new_membership(user, org, role):
    return OrganizationMembership(
        id=_uid(),
        user_id=user.id,
        organization_id=org.id,
        role=role,
        is_active=True,
        joined_at=_now(),
    )


def _new_project(owner, *, state="upcoming", kind="exam", private=False,
                 title=None, description="Sachverhalt: K kauft bei V"):
    start, end = _window(state)
    return Project(
        id=_uid(),
        title=title or f"Exam {_uid()[:6]}",
        description=description,
        created_by=owner.id,
        kind=kind,
        is_private=private,
        is_public=False,
        label_config=EXAM_CONFIG,
        assignment_mode="open",
        evaluation_config={"judge": "secret-prompt"},
        window_start_at=start,
        window_end_at=end,
    )


def _new_attachment(project, org, owner):
    return ProjectOrganization(
        id=_uid(), project_id=project.id, organization_id=org.id, assigned_by=owner.id
    )


def _new_task(project, owner, i=1, *, own_window=None, title=None):
    start, end = _window(own_window) if own_window else (None, None)
    return Task(
        id=_uid(),
        project_id=project.id,
        inner_id=i,
        title=title,
        data={"sachverhalt": f"Fall {i}", "musterloesung": "GEHEIM"},
        created_by=owner.id,
        window_mode="own" if own_window else None,
        window_start_at=start,
        window_end_at=end,
    )


async def _add(db, *rows):
    for row in rows:
        db.add(row)
        await db.flush()


async def _world(db, *, state="upcoming", kind="exam", **project_kw):
    """An org with an admin who created one windowed project, and a student
    (ANNOTATOR member) of that org."""
    org, owner, student = _new_org(), _new_user(), _new_user()
    await _add(db, org, owner, student)
    await _add(
        db,
        _new_membership(owner, org, "ORG_ADMIN"),
        _new_membership(student, org, "ANNOTATOR"),
    )
    project = _new_project(owner, state=state, kind=kind, **project_kw)
    await _add(db, project, _new_attachment(project, org, owner))
    await _add(db, _new_task(project, owner))
    return org, owner, student, project


async def _list(client, *, include_locked=True, **params):
    query = {"page_size": 500, **params}
    if include_locked:
        query["include_locked"] = "true"
    r = await client.get("/api/projects/", params=query)
    assert r.status_code == 200, r.text
    return {row["id"]: row for row in r.json()["items"]}


# ── an org exam before, during and after its window ─────────────────────────


@pytest.mark.asyncio
async def test_org_exam_before_window_is_a_locked_row(async_test_db, async_test_client):
    db = async_test_db
    _org, _owner, student, exam = await _world(db, state="upcoming")

    with _as_user(student):
        # Without the flag the list is what it always was.
        assert exam.id not in await _list(async_test_client, include_locked=False)

        rows = await _list(async_test_client)
        row = rows[exam.id]
        assert row["locked"] is True
        assert row["title"] == exam.title
        assert row["kind"] == "exam"
        opens_at = datetime.fromisoformat(row["opens_at"].replace("Z", "+00:00"))
        assert abs((opens_at - exam.window_start_at).total_seconds()) < 1
        # Nothing beyond what a locked entry needs.
        assert row["description"] is None
        assert row["label_config"] is None
        assert row["evaluation_config"] is None
        assert row["created_by"] == ""
        assert row["created_by_name"] is None
        assert row["organizations"] in (None, [])
        assert row["task_count"] == 0
        assert row["access_tier"] is None
        assert row["can_edit"] is False
        assert row["window_end_at"] is None

        # The exam itself stays closed.
        r = await async_test_client.get(f"/api/projects/{exam.id}")
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] == "project_window_upcoming"
        r = await async_test_client.get(f"/api/projects/{exam.id}/tasks")
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_org_exam_during_window_is_an_ordinary_row(async_test_db, async_test_client):
    db = async_test_db
    _org, _owner, student, exam = await _world(db, state="open")

    with _as_user(student):
        for include_locked in (False, True):
            row = (await _list(async_test_client, include_locked=include_locked))[exam.id]
            assert row["locked"] is False
            assert row["opens_at"] is None
            assert row["access_tier"] == "participant"
            assert row["description"] == exam.description


@pytest.mark.asyncio
async def test_org_exam_after_window_keeps_todays_row(async_test_db, async_test_client):
    db = async_test_db
    _org, _owner, student, exam = await _world(db, state="closed")

    with _as_user(student):
        row = (await _list(async_test_client))[exam.id]
        assert row["locked"] is False
        assert row["access_tier"] == "participant"


# ── nobody sees more than they would once it opens ──────────────────────────


@pytest.mark.asyncio
async def test_no_locked_rows_outside_the_callers_reach(async_test_db, async_test_client):
    db = async_test_db
    org, owner, _student, exam = await _world(db, state="upcoming")
    # A private exam of the same org (never reached through org membership).
    private = _new_project(owner, state="upcoming", private=True)
    await _add(db, private, _new_attachment(private, org, owner))
    # Someone of another org.
    other_org, outsider = _new_org(), _new_user()
    await _add(db, other_org, outsider)
    await _add(db, _new_membership(outsider, other_org, "ANNOTATOR"))

    with _as_user(outsider):
        rows = await _list(async_test_client)
        assert exam.id not in rows
        assert private.id not in rows

    member = _new_user()
    await _add(db, member)
    await _add(db, _new_membership(member, org, "ANNOTATOR"))
    with _as_user(member):
        rows = await _list(async_test_client)
        assert exam.id in rows
        assert private.id not in rows


@pytest.mark.asyncio
async def test_editors_and_superadmins_get_the_full_row(async_test_db, async_test_client):
    db = async_test_db
    org, owner, _student, exam = await _world(db, state="upcoming")
    contributor, superadmin = _new_user(), _new_user(superadmin=True)
    await _add(db, contributor, superadmin)
    await _add(db, _new_membership(contributor, org, "CONTRIBUTOR"))

    for editor in (owner, contributor, superadmin):
        with _as_user(editor):
            row = (await _list(async_test_client))[exam.id]
            assert row["locked"] is False
            assert row["description"] == exam.description
            r = await async_test_client.get(f"/api/projects/{exam.id}")
            assert r.status_code == 200, r.text
            assert r.json()["description"] == exam.description


@pytest.mark.asyncio
async def test_own_submission_keeps_the_row_open(async_test_db, async_test_client):
    db = async_test_db
    _org, _owner, student, exam = await _world(db, state="upcoming")
    task_id = (
        await db.execute(select(Task.id).where(Task.project_id == exam.id))
    ).scalar_one()
    await _add(
        db,
        Annotation(
            id=_uid(),
            task_id=task_id,
            project_id=exam.id,
            completed_by=student.id,
            result=[{"v": "mine"}],
            was_cancelled=False,
        ),
    )

    with _as_user(student):
        row = (await _list(async_test_client))[exam.id]
        assert row["locked"] is False
        assert row["access_tier"] == "attempted"
        r = await async_test_client.get(f"/api/projects/{exam.id}")
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_a_listed_project_before_its_window_is_locked(async_test_db, async_test_client):
    """A generic project an org annotator lists anyway, and an exam reached
    through a share link, show as locked rows before they open, whatever the
    flag says."""
    db = async_test_db
    org, owner, student, project = await _world(db, state="upcoming", kind=None)
    shared = _new_project(owner, state="upcoming", private=True)
    link = ProjectShareLink(
        id=_uid(), token=uuid.uuid4().hex, project_id=shared.id,
        created_by=owner.id, password_hash="x", is_listed=False,
    )
    await _add(db, shared, link)
    await _add(
        db,
        ProjectShareMember(
            id=_uid(), share_link_id=link.id, project_id=shared.id,
            user_id=student.id, attempts=0, gdpr_consent_at=_now(),
            consent_version="1",
        ),
    )

    with _as_user(student):
        for include_locked in (False, True):
            rows = await _list(async_test_client, include_locked=include_locked)
            for p in (project, shared):
                assert rows[p.id]["locked"] is True
                assert rows[p.id]["description"] is None
                assert rows[p.id]["opens_at"] is not None


def _assert_upcoming_refusal(r, opens_at):
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "project_window_upcoming"
    assert "K kauft bei V" not in r.text
    start = datetime.fromisoformat(detail["window_start_at"])
    assert abs((start - opens_at).total_seconds()) < 1


@pytest.mark.asyncio
async def test_detail_of_a_locked_project_is_refused_with_its_opening(
    async_test_db, async_test_client
):
    """The project behind a locked row cannot be opened by URL either: an
    org member and a share member get the window refusal with the opening
    time, the project's editor the detail."""
    db = async_test_db
    _org, owner, student, project = await _world(db, state="upcoming", kind=None)
    shared = _new_project(owner, state="upcoming", private=True)
    link = ProjectShareLink(
        id=_uid(), token=uuid.uuid4().hex, project_id=shared.id,
        created_by=owner.id, password_hash="x", is_listed=False,
    )
    sharer = _new_user()
    await _add(db, shared, link, sharer, _new_task(shared, owner))
    await _add(
        db,
        ProjectShareMember(
            id=_uid(), share_link_id=link.id, project_id=shared.id,
            user_id=sharer.id, attempts=0, gdpr_consent_at=_now(),
            consent_version="1",
        ),
    )

    with _as_user(student):
        r = await async_test_client.get(f"/api/projects/{project.id}")
        _assert_upcoming_refusal(r, project.window_start_at)
    with _as_user(sharer):
        r = await async_test_client.get(f"/api/projects/{shared.id}")
        _assert_upcoming_refusal(r, shared.window_start_at)
    with _as_user(owner):
        for p in (project, shared):
            r = await async_test_client.get(f"/api/projects/{p.id}")
            assert r.status_code == 200, r.text
            assert r.json()["description"] == p.description


@pytest.mark.asyncio
async def test_archived_locked_row_keeps_its_archive_flag(async_test_db, async_test_client):
    """A locked row of an archived public project a visitor contributes to
    stays in the archived view (the list filters on the flag)."""
    db = async_test_db
    owner, visitor = _new_user(), _new_user()
    await _add(db, owner, visitor)
    public = _new_project(owner, state="upcoming", kind=None)
    public.is_public = True
    public.public_role = "CONTRIBUTOR"
    public.is_archived = True
    await _add(db, public, _new_task(public, owner))

    with _as_user(visitor):
        row = (await _list(async_test_client, is_archived="true"))[public.id]
        assert row["locked"] is True
        assert row["is_archived"] is True


@pytest.mark.asyncio
async def test_own_task_windows_lock_until_the_first_task_opens(async_test_db, async_test_client):
    db = async_test_db
    org, owner, student = _new_org(), _new_user(), _new_user()
    await _add(db, org, owner, student)
    await _add(
        db,
        _new_membership(owner, org, "ORG_ADMIN"),
        _new_membership(student, org, "ANNOTATOR"),
    )
    # A collection without a project window whose only exam opens tomorrow.
    collection = _new_project(owner, state="none")
    first = _new_task(collection, owner, 1, own_window="upcoming")
    await _add(db, collection, _new_attachment(collection, org, owner), first)

    with _as_user(student):
        row = (await _list(async_test_client))[collection.id]
        assert row["locked"] is True
        opens_at = datetime.fromisoformat(row["opens_at"].replace("Z", "+00:00"))
        assert abs((opens_at - first.window_start_at).total_seconds()) < 1
        r = await async_test_client.get(f"/api/projects/{collection.id}")
        _assert_upcoming_refusal(r, first.window_start_at)

    # A second exam that is open now opens the collection.
    await _add(db, _new_task(collection, owner, 2, own_window="open"))
    with _as_user(student):
        row = (await _list(async_test_client))[collection.id]
        assert row["locked"] is False
        assert row["access_tier"] == "participant"
        r = await async_test_client.get(f"/api/projects/{collection.id}")
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_search_matches_a_locked_row_by_title_only(async_test_db, async_test_client):
    db = async_test_db
    _org, _owner, student, exam = await _world(
        db, state="upcoming", title="Klausur Sachenrecht", description="Geheimwort Vindikation"
    )

    with _as_user(student):
        assert exam.id in await _list(async_test_client, search="Sachenrecht")
        assert exam.id not in await _list(async_test_client, search="Vindikation")


@pytest.mark.asyncio
async def test_search_matches_listed_locked_rows_by_title_only(
    async_test_db, async_test_client
):
    """A generic org project and a shared exam the caller lists anyway are
    found by title but not by description before they open; their editors
    and, once open, the members find them by description too."""
    db = async_test_db
    org, owner, student, project = await _world(
        db, state="upcoming", kind=None,
        title="Projekt Sachenrecht", description="Geheimwort Vindikation",
    )
    shared = _new_project(
        owner, state="upcoming", private=True,
        title="Klausur Sachenrecht", description="Geheimwort Vindikation",
    )
    link = ProjectShareLink(
        id=_uid(), token=uuid.uuid4().hex, project_id=shared.id,
        created_by=owner.id, password_hash="x", is_listed=False,
    )
    await _add(db, shared, link, _new_task(shared, owner))
    await _add(
        db,
        ProjectShareMember(
            id=_uid(), share_link_id=link.id, project_id=shared.id,
            user_id=student.id, attempts=0, gdpr_consent_at=_now(),
            consent_version="1",
        ),
    )
    contributor = _new_user()
    await _add(db, contributor)
    await _add(db, _new_membership(contributor, org, "CONTRIBUTOR"))

    with _as_user(student):
        by_title = await _list(async_test_client, search="Sachenrecht")
        by_description = await _list(async_test_client, search="Vindikation")
        for p in (project, shared):
            assert by_title[p.id]["locked"] is True
            assert p.id not in by_description

    with _as_user(owner):
        rows = await _list(async_test_client, search="Vindikation")
        assert project.id in rows
        assert shared.id in rows
    with _as_user(contributor):
        assert project.id in await _list(async_test_client, search="Vindikation")

    start, end = _window("open")
    for p in (project, shared):
        p.window_start_at, p.window_end_at = start, end
    await db.flush()
    with _as_user(student):
        rows = await _list(async_test_client, search="Vindikation")
        for p in (project, shared):
            assert rows[p.id]["locked"] is False


# ── my-tasks (sync lane) ────────────────────────────────────────────────────


def _sync_add(db, *rows):
    for row in rows:
        db.add(row)
        db.flush()


@pytest.mark.integration
def test_my_tasks_marks_tasks_that_have_not_opened(client, test_db):
    org, owner, student = _new_org(), _new_user(), _new_user()
    _sync_add(test_db, org, owner, student)
    _sync_add(
        test_db,
        _new_membership(owner, org, "ORG_ADMIN"),
        _new_membership(student, org, "ANNOTATOR"),
    )
    project = _new_project(owner, state="open", kind=None)
    opened = _new_task(project, owner, 1, title="Fall 1")
    later = _new_task(project, owner, 2, own_window="upcoming", title="Fall 2")
    _sync_add(test_db, project, _new_attachment(project, org, owner), opened, later)
    for task in (opened, later):
        for person in (student, owner):
            _sync_add(
                test_db,
                TaskAssignment(
                    id=_uid(), task_id=task.id, user_id=person.id,
                    assigned_by=owner.id, target_type="task",
                ),
            )
    test_db.commit()

    with _as_user(student):
        r = client.get(f"/api/projects/{project.id}/my-tasks")
    assert r.status_code == 200, r.text
    rows = {row["id"]: row for row in r.json()["tasks"]}
    assert rows[opened.id]["locked"] is False
    assert rows[opened.id]["opens_at"] is None
    assert rows[later.id]["locked"] is True
    opens_at = datetime.fromisoformat(rows[later.id]["opens_at"].replace("Z", "+00:00"))
    assert abs((opens_at - later.window_start_at).total_seconds()) < 1

    # Editors are never locked out.
    with _as_user(owner):
        r = client.get(f"/api/projects/{project.id}/my-tasks")
    assert r.status_code == 200, r.text
    assert all(row["locked"] is False for row in r.json()["tasks"])
