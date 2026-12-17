"""Project share links: optional password, and who gains access.

A share link (the project invite) adds exactly the people who redeem it to
the project's audience, also on a private project and for people outside
its organization, and only at the participant tier: they see and take the
project, they do not edit, export or manage it. Nobody without the link
gains anything.

New links need no password unless the owner sets one (``password_required``
follows the password when omitted); links from before migration 197 keep
theirs.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from models import Organization, OrganizationMembership, OrganizationRole, User
from project_models import Project, ProjectOrganization, ProjectShareLink, ProjectShareMember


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


async def _user(db) -> User:
    u = User(
        id=str(uuid.uuid4()),
        username=f"share-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name="Person",
        is_superadmin=False,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _org(db) -> Organization:
    org = Organization(
        id=str(uuid.uuid4()),
        name=f"Uni {uuid.uuid4().hex[:6]}",
        display_name="Uni",
        slug=f"uni-{uuid.uuid4().hex[:8]}",
    )
    db.add(org)
    await db.flush()
    return org


async def _member(db, user, org, role=OrganizationRole.ORG_ADMIN):
    db.add(
        OrganizationMembership(
            id=str(uuid.uuid4()),
            user_id=user.id,
            organization_id=org.id,
            role=role,
            is_active=True,
        )
    )
    await db.flush()


async def _private_org_exam(db, owner, org) -> Project:
    """A private exam of an organization, created by one of its admins."""
    p = Project(
        id=str(uuid.uuid4()),
        title="Klausur Schuldrecht",
        created_by=owner.id,
        is_private=True,
        kind="exam",
    )
    db.add(p)
    await db.flush()
    db.add(
        ProjectOrganization(
            id=str(uuid.uuid4()),
            project_id=p.id,
            organization_id=org.id,
            assigned_by=owner.id,
        )
    )
    await db.commit()
    return p


async def _setup(db):
    org = await _org(db)
    owner = await _user(db)
    await _member(db, owner, org)
    exam = await _private_org_exam(db, owner, org)
    return org, owner, exam


async def _mint(client, owner, exam, **body):
    with _as_user(owner):
        r = await client.post(f"/api/projects/{exam.id}/shares", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _join(client, user, token, password=""):
    with _as_user(user):
        return await client.post(
            f"/api/shares/{token}/join",
            json={"password": password, "gdpr_consent": True},
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_new_link_needs_no_password_by_default(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam)
    assert link["password_required"] is False

    outsider = await _user(async_test_db)
    with _as_user(outsider):
        info = await async_test_client.get(f"/api/shares/{link['token']}")
    assert info.json()["password_required"] is False

    r = await _join(async_test_client, outsider, link["token"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "joined"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_link_with_password_requires_it(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam, password="geheim26")
    assert link["password_required"] is True

    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, link["token"])).status_code == 403
    assert (await _join(async_test_client, person, link["token"], "falsch")).status_code == 403
    assert (await _join(async_test_client, person, link["token"], "geheim26")).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_password_required_without_password_refused(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares", json={"password_required": True}
        )
    assert r.status_code == 422


@pytest.mark.integration
@pytest.mark.asyncio
async def test_existing_link_keeps_requiring_its_password(async_test_client, async_test_db):
    """A link stored before migration 197 (password_required TRUE, as the
    migration sets it for every existing row) still needs its password."""
    from auth_module.user_service import get_password_hash

    _, owner, exam = await _setup(async_test_db)
    link = ProjectShareLink(
        id=str(uuid.uuid4()),
        token=uuid.uuid4().hex + uuid.uuid4().hex,
        project_id=exam.id,
        created_by=owner.id,
        password_hash=get_password_hash("altes-pw"),
        password_required=True,
    )
    async_test_db.add(link)
    await async_test_db.commit()

    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, link.token)).status_code == 403
    assert (await _join(async_test_client, person, link.token, "altes-pw")).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_owner_switches_password_off_and_on(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    protected = await _mint(async_test_client, owner, exam, password="geheim26")
    with _as_user(owner):
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{protected['id']}",
            json={"password_required": False},
        )
    assert r.status_code == 200 and r.json()["password_required"] is False
    assert (
        await _join(async_test_client, await _user(async_test_db), protected["token"])
    ).status_code == 200

    open_link = await _mint(async_test_client, owner, exam)
    with _as_user(owner):
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{open_link['id']}",
            json={"password_required": True},
        )
        assert r.status_code == 422
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{open_link['id']}",
            json={"password_required": True, "password": "neu-2026"},
        )
    assert r.status_code == 200 and r.json()["password_required"] is True
    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, open_link["token"])).status_code == 403
    assert (
        await _join(async_test_client, person, open_link["token"], "neu-2026")
    ).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_password_free_link_keeps_other_gates(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam, max_uses=1)
    assert (await _join(async_test_client, await _user(async_test_db), link["token"])).status_code == 200
    assert (await _join(async_test_client, await _user(async_test_db), link["token"])).status_code == 410

    other = await _mint(async_test_client, owner, exam)
    with _as_user(owner):
        await async_test_client.delete(f"/api/projects/{exam.id}/shares/{other['id']}")
    assert (await _join(async_test_client, await _user(async_test_db), other["token"])).status_code == 410

    third = await _mint(async_test_client, owner, exam)
    person = await _user(async_test_db)
    with _as_user(person):
        r = await async_test_client.post(
            f"/api/shares/{third['token']}/join",
            json={"gdpr_consent": False},
        )
    assert r.status_code == 400


@pytest.mark.integration
@pytest.mark.asyncio
async def test_link_opens_private_project_to_exactly_its_holders(
    async_test_client, async_test_db
):
    """A person outside the organization who joins through the link sees and
    takes the private project at the participant tier only; a second
    outsider without the link gets nothing."""
    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam)
    joiner = await _user(async_test_db)
    stranger = await _user(async_test_db)

    assert (await _join(async_test_client, joiner, link["token"])).status_code == 200

    with _as_user(joiner):
        part = await async_test_client.get(f"/api/projects/{exam.id}/participation")
        tasks = await async_test_client.get(f"/api/projects/{exam.id}/tasks")
        shares = await async_test_client.get(f"/api/projects/{exam.id}/shares")
        members = await async_test_client.get(f"/api/projects/{exam.id}/members")
    assert part.status_code == 200
    assert part.json()["tier"] == "participant" and part.json()["via"] == "share"
    assert tasks.status_code == 200
    # Participant tier only: no managing views.
    assert shares.status_code == 403
    assert members.status_code == 403

    with _as_user(stranger):
        part = await async_test_client.get(f"/api/projects/{exam.id}/participation")
        tasks = await async_test_client.get(f"/api/projects/{exam.id}/tasks")
    assert part.status_code == 403
    assert tasks.status_code in (403, 404)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_org_membership_alone_does_not_open_private_project(
    async_test_client, async_test_db
):
    """What an organization (or group) invite grants, an active membership,
    does not open the organization's private projects."""
    org, owner, exam = await _setup(async_test_db)
    member = await _user(async_test_db)
    await _member(async_test_db, member, org, role=OrganizationRole.ANNOTATOR)
    await async_test_db.commit()

    with _as_user(member):
        part = await async_test_client.get(f"/api/projects/{exam.id}/participation")
        tasks = await async_test_client.get(f"/api/projects/{exam.id}/tasks")
    assert part.status_code == 403
    assert tasks.status_code in (403, 404)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_joining_through_share_link_keeps_existing_memberships(
    async_test_client, async_test_db
):
    """A person already on the platform extends their account: their
    organization memberships and roles stay as they are."""
    _, owner, exam = await _setup(async_test_db)
    elsewhere = await _org(async_test_db)
    person = await _user(async_test_db)
    await _member(async_test_db, person, elsewhere, role=OrganizationRole.CONTRIBUTOR)
    await async_test_db.commit()

    link = await _mint(async_test_client, owner, exam)
    assert (await _join(async_test_client, person, link["token"])).status_code == 200
    # Joining again through the link adds no second participant row.
    assert (await _join(async_test_client, person, link["token"])).json()["status"] == (
        "already_member"
    )

    memberships = (
        await async_test_db.execute(
            select(OrganizationMembership).where(OrganizationMembership.user_id == person.id)
        )
    ).scalars().all()
    assert [(m.organization_id, m.role) for m in memberships] == [
        (elsewhere.id, OrganizationRole.CONTRIBUTOR)
    ]
    rows = (
        await async_test_db.execute(
            select(ProjectShareMember).where(ProjectShareMember.user_id == person.id)
        )
    ).scalars().all()
    assert len(rows) == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_password_only_update_turns_password_on(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    open_link = await _mint(async_test_client, owner, exam)
    with _as_user(owner):
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{open_link['id']}",
            json={"password": "neu-2026"},
        )
    assert r.status_code == 200 and r.json()["password_required"] is True
    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, open_link["token"])).status_code == 403
    assert (
        await _join(async_test_client, person, open_link["token"], "neu-2026")
    ).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_listed_link_needs_password_on_create(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    with _as_user(owner):
        r = await async_test_client.post(
            f"/api/projects/{exam.id}/shares", json={"is_listed": True}
        )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "listed_share_needs_password"
    rows = (
        await async_test_db.execute(
            select(ProjectShareLink).where(ProjectShareLink.project_id == exam.id)
        )
    ).scalars().all()
    assert rows == []

    listed = await _mint(async_test_client, owner, exam, is_listed=True, password="geheim26")
    assert listed["is_listed"] is True and listed["password_required"] is True
    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, listed["token"])).status_code == 403
    assert (
        await _join(async_test_client, person, listed["token"], "geheim26")
    ).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_password_free_link_cannot_be_listed(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    open_link = await _mint(async_test_client, owner, exam)
    with _as_user(owner):
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{open_link['id']}",
            json={"is_listed": True},
        )
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "listed_share_needs_password"
        listing = await async_test_client.get(f"/api/projects/{exam.id}/shares")
    stored = next(s for s in listing.json() if s["id"] == open_link["id"])
    assert stored["is_listed"] is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_listed_link_keeps_its_password(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)
    listed = await _mint(async_test_client, owner, exam, is_listed=True, password="geheim26")
    with _as_user(owner):
        r = await async_test_client.put(
            f"/api/projects/{exam.id}/shares/{listed['id']}",
            json={"password_required": False},
        )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "listed_share_needs_password"
    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, listed["token"])).status_code == 403
    assert (
        await _join(async_test_client, person, listed["token"], "geheim26")
    ).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_existing_listed_link_still_needs_its_password(async_test_client, async_test_db):
    """A listed link from before migration 197 (password_required TRUE)."""
    from auth_module.user_service import get_password_hash

    _, owner, exam = await _setup(async_test_db)
    link = ProjectShareLink(
        id=str(uuid.uuid4()),
        token=uuid.uuid4().hex + uuid.uuid4().hex,
        project_id=exam.id,
        created_by=owner.id,
        password_hash=get_password_hash("altes-pw"),
        password_required=True,
        is_listed=True,
    )
    async_test_db.add(link)
    await async_test_db.commit()

    person = await _user(async_test_db)
    assert (await _join(async_test_client, person, link.token)).status_code == 403
    assert (await _join(async_test_client, person, link.token, "altes-pw")).status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_link_label_and_use_count(async_test_client, async_test_db):
    """A link carries an optional label (trimmed, blank is none; an update
    that leaves it out keeps it) and how many people joined through it, in
    the create, list and update answers."""
    _, owner, exam = await _setup(async_test_db)
    labelled = await _mint(async_test_client, owner, exam, label="  Kurs A  ")
    plain = await _mint(async_test_client, owner, exam, label="   ")
    assert labelled["label"] == "Kurs A" and labelled["use_count"] == 0
    assert plain["label"] is None and plain["use_count"] == 0

    for _ in range(2):
        joiner = await _user(async_test_db)
        assert (await _join(async_test_client, joiner, labelled["token"])).status_code == 200
    # Joining the same project again through the other link adds nobody.
    assert (await _join(async_test_client, joiner, plain["token"])).json()[
        "status"
    ] == "already_member"

    base = f"/api/projects/{exam.id}/shares"
    with _as_user(owner):
        listed = await async_test_client.get(base)
        kept = await async_test_client.put(f"{base}/{labelled['id']}", json={"max_uses": 5})
        renamed = await async_test_client.put(
            f"{base}/{plain['id']}", json={"label": "Aushang"}
        )
        cleared = await async_test_client.put(
            f"{base}/{labelled['id']}", json={"label": None}
        )
        too_long = await async_test_client.put(
            f"{base}/{plain['id']}", json={"label": "x" * 201}
        )
    assert listed.status_code == 200, listed.text
    rows = {r["id"]: r for r in listed.json()}
    assert (rows[labelled["id"]]["label"], rows[labelled["id"]]["use_count"]) == ("Kurs A", 2)
    assert (rows[plain["id"]]["label"], rows[plain["id"]]["use_count"]) == (None, 0)
    assert kept.status_code == 200, kept.text
    assert (kept.json()["label"], kept.json()["use_count"]) == ("Kurs A", 2)
    assert renamed.json()["label"] == "Aushang"
    assert (cleared.json()["label"], cleared.json()["use_count"]) == (None, 2)
    assert too_long.status_code == 422


@pytest.mark.integration
@pytest.mark.asyncio
async def test_participant_sees_the_creator_by_pseudonym(async_test_client, async_test_db):
    """Someone who joined a private project through a link sees its creator
    under the pseudonym in the project detail and in the project list, as
    the join page shows them; the creator's colleagues in the organization
    keep seeing the name."""
    org, owner, exam = await _setup(async_test_db)
    owner.pseudonym = f"Kluge Eule {uuid.uuid4().hex[:6]}"
    owner.name = "Erika Mustermann"
    colleague = await _user(async_test_db)
    await _member(async_test_db, colleague, org, role=OrganizationRole.CONTRIBUTOR)
    exam.is_private = False
    await async_test_db.commit()
    link = await _mint(async_test_client, owner, exam)
    joiner = await _user(async_test_db)
    assert (await _join(async_test_client, joiner, link["token"])).status_code == 200

    async def creator_names(viewer):
        with _as_user(viewer):
            info = await async_test_client.get(f"/api/shares/{link['token']}")
            detail = await async_test_client.get(f"/api/projects/{exam.id}")
            listing = await async_test_client.get(
                "/api/projects/", params={"page_size": 500}
            )
        assert detail.status_code == 200, detail.text
        assert listing.status_code == 200, listing.text
        names = {i["id"]: i["created_by_name"] for i in listing.json()["items"]}
        return info.json()["owner_name"], detail.json()["created_by_name"], names[exam.id]

    assert await creator_names(joiner) == (owner.pseudonym,) * 3
    _, detail, listed = await creator_names(colleague)
    assert (detail, listed) == (owner.name, owner.name)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_participant_masking_on_a_private_project(async_test_client, async_test_db):
    """The rule holds on a private project too, and a creator who turned the
    pseudonym off is shown by name to everyone."""
    _, owner, exam = await _setup(async_test_db)
    owner.pseudonym = f"Stilles Wasser {uuid.uuid4().hex[:6]}"
    await async_test_db.commit()
    link = await _mint(async_test_client, owner, exam)
    joiner = await _user(async_test_db)
    assert (await _join(async_test_client, joiner, link["token"])).status_code == 200

    with _as_user(joiner):
        detail = await async_test_client.get(f"/api/projects/{exam.id}")
    assert detail.json()["created_by_name"] == owner.pseudonym

    owner.use_pseudonym = False
    await async_test_db.commit()
    with _as_user(joiner):
        detail = await async_test_client.get(f"/api/projects/{exam.id}")
    assert detail.json()["created_by_name"] == owner.name


@pytest.mark.integration
@pytest.mark.asyncio
async def test_former_participant_keeps_seeing_the_pseudonym(async_test_client, async_test_db):
    """Someone who joined through a link, submitted, and then left keeps
    reading their submission (attempted tier) and keeps seeing the creator
    under the pseudonym, in the detail and the list, also once the owner
    archives the project."""
    from project_models import Annotation, Task

    _, owner, exam = await _setup(async_test_db)
    owner.pseudonym = f"Ruhiger Fluss {uuid.uuid4().hex[:6]}"
    owner.name = "Erika Mustermann"
    await async_test_db.commit()
    link = await _mint(async_test_client, owner, exam)
    joiner = await _user(async_test_db)
    assert (await _join(async_test_client, joiner, link["token"])).status_code == 200

    task = Task(id=str(uuid.uuid4()), project_id=exam.id, data={"sachverhalt": "S"}, inner_id=1)
    async_test_db.add(task)
    await async_test_db.flush()
    async_test_db.add(
        Annotation(
            id=str(uuid.uuid4()),
            task_id=task.id,
            project_id=exam.id,
            completed_by=joiner.id,
            result=[{"from_name": "loesung", "value": {"text": ["Antwort"]}}],
        )
    )
    membership = (
        await async_test_db.execute(
            select(ProjectShareMember).where(
                ProjectShareMember.project_id == exam.id,
                ProjectShareMember.user_id == joiner.id,
            )
        )
    ).scalar_one()
    await async_test_db.delete(membership)
    await async_test_db.commit()

    async def creator_names():
        with _as_user(joiner):
            detail = await async_test_client.get(f"/api/projects/{exam.id}")
            listing = await async_test_client.get(
                "/api/projects/", params={"page_size": 500}
            )
        assert detail.status_code == 200, detail.text
        assert detail.json()["access_tier"] == "attempted"
        rows = {i["id"]: i for i in listing.json()["items"]}
        assert rows[exam.id]["access_tier"] == "attempted"
        return detail.json()["created_by_name"], rows[exam.id]["created_by_name"]

    assert await creator_names() == (owner.pseudonym, owner.pseudonym)

    exam.is_archived = True
    await async_test_db.commit()
    assert await creator_names() == (owner.pseudonym, owner.pseudonym)


async def _attempt(db, project, user):
    from project_models import Annotation, Task

    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"sachverhalt": "S"}, inner_id=1)
    db.add(task)
    await db.flush()
    db.add(
        Annotation(
            id=str(uuid.uuid4()),
            task_id=task.id,
            project_id=project.id,
            completed_by=user.id,
            result=[{"from_name": "loesung", "value": {"text": ["Antwort"]}}],
        )
    )
    await db.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_own_submission_does_not_make_a_full_member_a_visitor(
    async_test_client, async_test_db
):
    """A submission of one's own never turns a full-tier viewer into a
    visitor: the creator of an org project who left the organization and
    test-ran it still sees the members by name, and an org annotator who
    worked on two projects is a visitor on neither."""
    from services.member_privacy import public_visitor_project_ids

    org, owner, first = await _setup(async_test_db)
    second = await _private_org_exam(async_test_db, owner, org)
    for project in (first, second):
        project.is_private = False
        project.kind = "annotation"
    colleague = await _user(async_test_db)
    colleague.name = "Max Mustermann"
    colleague.pseudonym = f"Flinker Fuchs {uuid.uuid4().hex[:6]}"
    await _member(async_test_db, colleague, org, role=OrganizationRole.ANNOTATOR)
    membership = (
        await async_test_db.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.user_id == owner.id,
                OrganizationMembership.organization_id == org.id,
            )
        )
    ).scalar_one()
    membership.is_active = False
    await async_test_db.commit()
    for project in (first, second):
        await _attempt(async_test_db, project, owner)
        await _attempt(async_test_db, project, colleague)

    with _as_user(owner):
        members = await async_test_client.get(f"/api/projects/{first.id}/members")
    assert members.status_code == 200, members.text
    names = {m["user_id"]: m["name"] for m in members.json()}
    assert names[colleague.id] == "Max Mustermann"

    both = [first.id, second.id]
    assert await public_visitor_project_ids(async_test_db, owner, both) == set()
    assert await public_visitor_project_ids(async_test_db, colleague, both) == set()
    assert await public_visitor_project_ids(async_test_db, colleague, [first.id]) == set()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_public_preview_names_the_project_without_sign_in(
    async_test_client, async_test_db
):
    """The check-your-inbox page after a sign-up through a share link names
    the project; the person has no session yet. Only title and kind."""
    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam, password="geheim26")

    r = await async_test_client.get(f"/api/shares/{link['token']}/public")
    assert r.status_code == 200, r.text
    assert r.json() == {"title": "Klausur Schuldrecht", "kind": "exam"}

    # The full preview (owner, membership) still needs a session.
    assert (await async_test_client.get(f"/api/shares/{link['token']}")).status_code == 401
    assert (await async_test_client.get("/api/shares/no-such-token/public")).status_code == 404


@pytest.mark.integration
@pytest.mark.asyncio
async def test_public_preview_of_an_ended_link(async_test_client, async_test_db):
    _, owner, exam = await _setup(async_test_db)

    async def ended(token, detail):
        preview = await async_test_client.get(f"/api/shares/{token}/public")
        join = await _join(async_test_client, await _user(async_test_db), token)
        for r in (preview, join):
            assert r.status_code == 410
            assert r.json()["detail"] == detail

    revoked = await _mint(async_test_client, owner, exam)
    with _as_user(owner):
        await async_test_client.delete(f"/api/projects/{exam.id}/shares/{revoked['id']}")
    await ended(revoked["token"], "This share link has been revoked.")

    used_up = await _mint(async_test_client, owner, exam, max_uses=1)
    first = await _user(async_test_db)
    assert (await _join(async_test_client, first, used_up["token"])).status_code == 200
    await ended(used_up["token"], "This share link has reached its usage limit.")
    rejoin = await _join(async_test_client, first, used_up["token"])
    assert rejoin.status_code == 200 and rejoin.json()["status"] == "already_member"

    expired = await _mint(async_test_client, owner, exam)
    row = (
        await async_test_db.execute(
            select(ProjectShareLink).where(ProjectShareLink.id == expired["id"])
        )
    ).scalar_one()
    row.expires_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    await async_test_db.commit()
    await ended(expired["token"], "This share link has expired.")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_public_preview_is_rate_limited(async_test_client, async_test_db, monkeypatch):
    import fakeredis

    from services import auth_rate_limit
    from services import rate_limiter as rl

    _, owner, exam = await _setup(async_test_db)
    link = await _mint(async_test_client, owner, exam)
    url = f"/api/shares/{link['token']}/public"

    monkeypatch.setenv("TESTING", "false")
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    fake = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    monkeypatch.setattr(rl.rate_limiter, "redis_client", fake)

    # Per address.
    monkeypatch.setenv("AUTH_IP_LIMIT_SHARE_LINK_LOOKUP", "2")
    headers = {"X-Forwarded-For": "198.51.100.7"}
    assert (await async_test_client.get(url, headers=headers)).status_code == 200
    assert (await async_test_client.get(url, headers=headers)).status_code == 200
    r = await async_test_client.get(url, headers=headers)
    assert r.status_code == 429
    assert r.json()["detail"]["code"] == "rate_limited"

    # Per token, across addresses: the two counted lookups above fill it
    # (the refused one stopped at the address bucket).
    monkeypatch.delenv("AUTH_IP_LIMIT_SHARE_LINK_LOOKUP")
    monkeypatch.setattr(auth_rate_limit, "SHARE_LINK_TOKEN_LOOKUP_LIMIT", (2, 3600))
    assert (
        await async_test_client.get(url, headers={"X-Forwarded-For": "203.0.113.1"})
    ).status_code == 429


@pytest.mark.integration
@pytest.mark.asyncio
async def test_share_link_expiry_none_or_at_least_a_day_ahead(async_test_client, async_test_db):
    """The same creation rule as invite links: no expiry date, or one at least
    a day ahead; a past date is refused as such. A new date on an existing
    link only has to lie in the future."""
    from datetime import timedelta

    _, owner, exam = await _setup(async_test_db)
    now = datetime.now(timezone.utc)

    async def create(expires_at):
        with _as_user(owner):
            return await async_test_client.post(
                f"/api/projects/{exam.id}/shares",
                json={"expires_at": expires_at.isoformat() if expires_at else None},
            )

    async def update(link_id, expires_at):
        with _as_user(owner):
            return await async_test_client.put(
                f"/api/projects/{exam.id}/shares/{link_id}",
                json={"expires_at": expires_at.isoformat()},
            )

    past = await create(now - timedelta(minutes=1))
    assert past.status_code == 400
    assert past.json()["detail"] == {"code": "expiry_in_past"}

    for hours in (12, 22):
        soon = await create(now + timedelta(hours=hours))
        assert soon.status_code == 400
        assert soon.json()["detail"] == {"code": "expiry_too_soon", "min_days": 1}

    # The end of "tomorrow" chosen on the evening before a spring-forward
    # switch lies only about 23 hours ahead.
    assert (await create(now + timedelta(hours=23))).status_code == 201

    for days in (1, 400, 3650):
        assert (await create(now + timedelta(days=days))).status_code == 201

    open_link = await create(None)
    assert open_link.status_code == 201, open_link.text
    assert open_link.json()["expires_at"] is None
    assert (
        await _join(async_test_client, await _user(async_test_db), open_link.json()["token"])
    ).status_code == 200

    link_id = open_link.json()["id"]
    later_today = now + timedelta(hours=2)
    moved = await update(link_id, later_today)
    assert moved.status_code == 200, moved.text
    assert datetime.fromisoformat(moved.json()["expires_at"]) == later_today

    in_past = await update(link_id, now - timedelta(minutes=1))
    assert in_past.status_code == 400
    assert in_past.json()["detail"] == {"code": "expiry_in_past"}
