"""Contributors contribute; admins administer.

A CONTRIBUTOR reads an organization project in full (the model solution
included), annotates and grades it, but creating organization projects,
changing a project's settings, its evaluation setup, its tasks and members,
importing, exporting its data, starting generation or evaluation runs and
deleting it belong to its admins: superadmins, the project's effective
ORG_ADMINs (org admins, the Admin of an attachment's group) and the creator
only where no organization shares the project by hand. A CONTRIBUTOR who
created an organization project keeps contributing to it but no longer
administers it. ANNOTATOR behaviour is unchanged.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from models import (
    Organization,
    OrganizationGroup,
    OrganizationGroupMembership,
    OrganizationMembership,
    OrganizationRole,
    User,
)
from project_models import Project, ProjectOrganization, Task
from services.project_access import (
    can_export_project_data,
    can_export_project_data_async,
    check_user_can_administer_project,
    check_user_can_administer_project_async,
    check_user_can_edit_project_async,
    creator_administers,
    creator_role_on_project,
    get_effective_project_role,
    get_effective_project_role_async,
)

pytestmark = [pytest.mark.integration]

LABEL_CONFIG = (
    '<View><Text name="sv" value="$sachverhalt"/>'
    '<TextArea name="loesung" toName="sv"/></View>'
)


@contextmanager
def _as_user(db_user):
    from auth_module.dependencies import get_current_user, require_user
    from main import app

    auth_user = _principal(db_user)
    app.dependency_overrides[require_user] = lambda: auth_user
    app.dependency_overrides[get_current_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)
        app.dependency_overrides.pop(get_current_user, None)


def _principal(db_user):
    from auth_module.models import User as AuthUser

    return AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=db_user.is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=db_user.created_at or datetime.now(timezone.utc),
    )


def _run_sync(coro):
    """Run a world builder on a sync session: its awaits never suspend."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise RuntimeError("the world builder suspended on a sync session")


class _SyncDb:
    """Lets the async world builders seed a sync session too."""

    def __init__(self, db):
        self._db = db

    def add(self, row):
        self._db.add(row)

    async def flush(self):
        self._db.flush()

    async def commit(self):
        self._db.commit()


async def _user(db, superadmin=False) -> User:
    u = User(
        id=str(uuid.uuid4()),
        username=f"u-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name="Person",
        is_superadmin=superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _project(db, owner, *, private=False) -> Project:
    p = Project(
        id=str(uuid.uuid4()),
        title=f"P {uuid.uuid4().hex[:6]}",
        created_by=owner.id,
        is_private=private,
        is_public=False,
        label_config=LABEL_CONFIG,
        assignment_mode="open",
    )
    db.add(p)
    await db.flush()
    db.add(
        Task(
            id=str(uuid.uuid4()),
            project_id=p.id,
            inner_id=1,
            data={"sachverhalt": "Fall", "musterloesung": "MODEL-SOLUTION"},
            created_by=owner.id,
        )
    )
    await db.flush()
    return p


def _attach(db, project, org, by, group=None, via="manual"):
    db.add(
        ProjectOrganization(
            id=str(uuid.uuid4()),
            project_id=project.id,
            organization_id=org.id,
            group_id=group.id if group else None,
            assigned_by=by.id,
            attached_via=via,
        )
    )


async def _world(db):
    """One org with an admin, a contributor, an annotator and a contributor
    who is the Admin of a group; projects created by the admin, by the
    contributor (org-wide and private) and by the group Admin (in the
    group), plus a superadmin."""
    admin, contributor, annotator, group_admin = [await _user(db) for _ in range(4)]
    superadmin = await _user(db, superadmin=True)
    slug = f"org-{uuid.uuid4().hex[:8]}"
    org = Organization(
        id=str(uuid.uuid4()), name=slug, display_name=slug, slug=slug, settings={}
    )
    db.add(org)
    await db.flush()
    for user, role in (
        (admin, OrganizationRole.ORG_ADMIN),
        (contributor, OrganizationRole.CONTRIBUTOR),
        (annotator, OrganizationRole.ANNOTATOR),
        (group_admin, OrganizationRole.CONTRIBUTOR),
    ):
        db.add(
            OrganizationMembership(
                id=str(uuid.uuid4()),
                user_id=user.id,
                organization_id=org.id,
                role=role,
                is_active=True,
            )
        )
    group = OrganizationGroup(
        id=str(uuid.uuid4()), organization_id=org.id, name="Chair", is_active=True
    )
    db.add(group)
    await db.flush()
    db.add(
        OrganizationGroupMembership(
            id=str(uuid.uuid4()),
            group_id=group.id,
            user_id=group_admin.id,
            role=OrganizationRole.ORG_ADMIN,
        )
    )
    admins_project = await _project(db, admin)
    _attach(db, admins_project, org, admin)
    contributors_project = await _project(db, contributor)
    _attach(db, contributors_project, org, contributor)
    private_project = await _project(db, contributor, private=True)
    group_project = await _project(db, group_admin)
    _attach(db, group_project, org, group_admin, group=group)
    await db.commit()
    return {
        "org": org,
        "group": group,
        "admin": admin,
        "contributor": contributor,
        "annotator": annotator,
        "group_admin": group_admin,
        "superadmin": superadmin,
        "admins_project": admins_project,
        "contributors_project": contributors_project,
        "private_project": private_project,
        "group_project": group_project,
    }


# ---------------------------------------------------------------------------
# The rule itself (both lanes)
# ---------------------------------------------------------------------------


def test_creator_administers_only_projects_no_organization_shares():
    org_project = Project(id="p", created_by="u", is_private=False)
    private = Project(id="p", created_by="u", is_private=True)
    assert creator_administers(private, True) is True
    assert creator_administers(private, False) is True
    assert creator_administers(org_project, False) is True
    assert creator_administers(org_project, True) is False
    assert creator_role_on_project(org_project, None, True) == "CONTRIBUTOR"
    assert creator_role_on_project(org_project, "ANNOTATOR", True) == "CONTRIBUTOR"
    assert creator_role_on_project(org_project, "ORG_ADMIN", True) == "ORG_ADMIN"
    assert creator_role_on_project(org_project, "CONTRIBUTOR", False) == "ORG_ADMIN"


@pytest.mark.parametrize(
    "who, project, administers, role",
    [
        ("admin", "admins_project", True, "ORG_ADMIN"),
        ("admin", "contributors_project", True, "ORG_ADMIN"),
        ("contributor", "admins_project", False, "CONTRIBUTOR"),
        ("contributor", "contributors_project", False, "CONTRIBUTOR"),
        ("contributor", "private_project", True, "ORG_ADMIN"),
        ("annotator", "admins_project", False, "ANNOTATOR"),
        ("group_admin", "group_project", True, "ORG_ADMIN"),
        ("group_admin", "admins_project", False, "CONTRIBUTOR"),
        ("superadmin", "contributors_project", True, "ORG_ADMIN"),
    ],
)
async def test_admin_check_and_effective_role_agree_in_both_lanes(
    async_test_db, who, project, administers, role
):
    db = async_test_db
    w = await _world(db)
    user = _principal(w[who])
    p = w[project]
    assert await check_user_can_administer_project_async(db, user, p.id) is administers
    assert (
        await db.run_sync(lambda s: check_user_can_administer_project(s, user, p.id))
        is administers
    )
    assert await get_effective_project_role_async(db, user, p) == role
    assert await db.run_sync(lambda s: get_effective_project_role(s, user, s.get(Project, p.id))) == role
    assert await can_export_project_data_async(db, user, p) is administers
    assert (
        await db.run_sync(lambda s: can_export_project_data(s, user, s.get(Project, p.id)))
        is administers
    )


async def test_contributor_keeps_the_contribute_check_on_their_own_org_project(
    async_test_db,
):
    db = async_test_db
    w = await _world(db)
    for project in ("admins_project", "contributors_project"):
        assert await check_user_can_edit_project_async(
            db, _principal(w["contributor"]), w[project].id
        )
    assert not await check_user_can_edit_project_async(
        db, _principal(w["annotator"]), w["admins_project"].id
    )


async def test_an_lms_link_alone_keeps_the_project_with_its_creator(async_test_db):
    db = async_test_db
    w = await _world(db)
    linked = await _project(db, w["contributor"])
    _attach(db, linked, w["org"], w["contributor"], via="lti")
    await db.commit()
    user = _principal(w["contributor"])
    assert await check_user_can_administer_project_async(db, user, linked.id)
    assert await get_effective_project_role_async(db, user, linked) == "ORG_ADMIN"


# ---------------------------------------------------------------------------
# What the API answers
# ---------------------------------------------------------------------------


async def test_project_responses_carry_both_decisions(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    cases = [
        ("contributor", "contributors_project", "CONTRIBUTOR", True, False),
        ("contributor", "admins_project", "CONTRIBUTOR", True, False),
        ("contributor", "private_project", "ORG_ADMIN", True, True),
        ("admin", "contributors_project", "ORG_ADMIN", True, True),
        ("group_admin", "group_project", "ORG_ADMIN", True, True),
        ("annotator", "admins_project", "ANNOTATOR", False, False),
    ]
    for who, project, role, can_edit, can_administer in cases:
        with _as_user(w[who]):
            single = await async_test_client.get(f"/api/projects/{w[project].id}")
            listing = await async_test_client.get("/api/projects/?page_size=500")
        assert single.status_code == 200, (who, project, single.text)
        body = single.json()
        assert body["effective_role"] == role, (who, project)
        assert body["can_edit"] is can_edit, (who, project)
        assert body["can_administer"] is can_administer, (who, project)
        rows = {row["id"]: row for row in listing.json()["items"]}
        row = rows[w[project].id]
        assert row["effective_role"] == role, (who, project)
        assert row["can_edit"] is can_edit, (who, project)
        assert row["can_administer"] is can_administer, (who, project)


async def test_contributor_still_reads_the_full_task_data(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    with _as_user(w["contributor"]):
        r = await async_test_client.get(f"/api/projects/{w['admins_project'].id}/tasks")
    assert r.status_code == 200, r.text
    assert "MODEL-SOLUTION" in r.text


async def _status(client, user, method, url, **kwargs):
    with _as_user(user):
        r = await client.request(method, url, **kwargs)
    return r.status_code, r.text


# The async endpoints (the async client and session); the sync ones follow.
def _async_admin_only_requests(project_id, task_id):
    return [
        ("PATCH", f"/api/projects/{project_id}", {"json": {"title": "Renamed"}}),
        (
            "POST",
            f"/api/generation-tasks/projects/{project_id}/generate",
            {"json": {"mode": "missing"}},
        ),
        ("POST", f"/api/projects/{project_id}/exports", {}),
        ("GET", f"/api/projects/{project_id}/shares", {}),
        (
            "PATCH",
            f"/api/projects/{project_id}/visibility",
            {"json": {"is_private": True}},
        ),
        (
            "PATCH",
            f"/api/projects/{project_id}/tasks/{task_id}",
            {"json": {"title": "Task title"}},
        ),
        ("DELETE", f"/api/projects/{project_id}", {}),
    ]


def _sync_admin_only_requests(project_id, task_id, member_id):
    return [
        (
            "PUT",
            f"/api/evaluations/projects/{project_id}/evaluation-config",
            {"json": {"evaluation_configs": []}},
        ),
        (
            "POST",
            "/api/evaluations/run",
            {"json": {"project_id": project_id, "evaluation_configs": []}},
        ),
        (
            "POST",
            f"/api/projects/{project_id}/tasks/bulk-export",
            {"json": {"format": "json"}},
        ),
        (
            "POST",
            f"/api/projects/{project_id}/tasks/assign",
            {"json": {"task_ids": [task_id], "user_ids": [member_id]}},
        ),
    ]


def _first_task_id(db, project_id):
    return db.query(Task.id).filter(Task.project_id == project_id).first()[0]


@pytest.mark.parametrize("project", ["admins_project", "contributors_project"])
async def test_contributor_is_refused_every_async_admin_action(
    async_test_client, async_test_db, project
):
    db = async_test_db
    w = await _world(db)
    p = w[project]
    task_id = await db.run_sync(lambda s: _first_task_id(s, p.id))
    for method, url, kwargs in _async_admin_only_requests(p.id, task_id):
        status, text = await _status(async_test_client, w["contributor"], method, url, **kwargs)
        assert status == 403, (method, url, status, text)


@pytest.mark.parametrize("project", ["admins_project", "contributors_project"])
def test_contributor_is_refused_every_sync_admin_action(client, test_db, project):
    w = _run_sync(_world(_SyncDb(test_db)))
    p = w[project]
    task_id = _first_task_id(test_db, p.id)
    for method, url, kwargs in _sync_admin_only_requests(p.id, task_id, w["annotator"].id):
        with _as_user(w["contributor"]):
            r = client.request(method, url, **kwargs)
        assert r.status_code == 403, (method, url, r.status_code, r.text)


async def test_admins_pass_the_async_gates(async_test_client, async_test_db):
    """On the contributor's own org project, an org admin and a superadmin
    are past the permission gates the contributor is refused."""
    db = async_test_db
    w = await _world(db)
    p = w["contributors_project"]
    for who in ("admin", "superadmin"):
        status, text = await _status(
            async_test_client, w[who], "PATCH", f"/api/projects/{p.id}",
            json={"title": f"Renamed by {who}"},
        )
        assert status == 200, (who, text)
        status, text = await _status(
            async_test_client, w[who], "GET", f"/api/projects/{p.id}/shares"
        )
        assert status == 200, (who, text)


def test_admins_pass_the_sync_gates(client, test_db):
    w = _run_sync(_world(_SyncDb(test_db)))
    p = w["contributors_project"]
    for who in ("admin", "superadmin"):
        with _as_user(w[who]):
            r = client.put(
                f"/api/evaluations/projects/{p.id}/evaluation-config",
                json={"evaluation_configs": []},
            )
            assert r.status_code == 200, (who, r.text)
            r = client.post(
                "/api/evaluations/run",
                json={"project_id": p.id, "evaluation_configs": []},
            )
            # Past the launch gate: refused for the empty config list instead.
            assert r.status_code == 400, (who, r.text)
            r = client.post(
                f"/api/projects/{p.id}/tasks/bulk-export",
                json={"format": "json", "task_ids": [_first_task_id(test_db, p.id)]},
            )
            assert r.status_code == 200, (who, r.text)
            assert "MODEL-SOLUTION" in r.text


async def test_group_admin_administers_the_group_project(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    status, text = await _status(
        async_test_client, w["group_admin"], "PATCH",
        f"/api/projects/{w['group_project'].id}", json={"title": "Chair exam"},
    )
    assert status == 200, text
    # Their org role CONTRIBUTOR gives them nothing to administer org-wide.
    status, text = await _status(
        async_test_client, w["group_admin"], "PATCH",
        f"/api/projects/{w['admins_project'].id}", json={"title": "Nope"},
    )
    assert status == 403, text


async def test_contributor_administers_their_private_project(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    status, text = await _status(
        async_test_client, w["contributor"], "PATCH",
        f"/api/projects/{w['private_project'].id}", json={"title": "Mine"},
    )
    assert status == 200, text


async def test_annotator_is_refused_as_before(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    status, text = await _status(
        async_test_client, w["annotator"], "PATCH",
        f"/api/projects/{w['admins_project'].id}", json={"title": "Nope"},
    )
    assert status == 403, text


async def test_only_admins_create_organization_projects(async_test_client, async_test_db):
    db = async_test_db
    w = await _world(db)
    org_id = w["org"].id
    status, text = await _status(
        async_test_client, w["contributor"], "POST", "/api/projects/",
        json={"title": "Org project", "organization_id": org_id},
    )
    assert status == 403, text
    status, text = await _status(
        async_test_client, w["contributor"], "POST", "/api/projects/",
        json={"title": "My own project"},
    )
    assert status == 200, text
    status, text = await _status(
        async_test_client, w["admin"], "POST", "/api/projects/",
        json={"title": "Org project", "organization_id": org_id},
    )
    assert status == 200, text
    # A group Admin creates in their group, not org-wide.
    status, text = await _status(
        async_test_client, w["group_admin"], "POST", "/api/projects/",
        json={
            "title": "Chair project",
            "organization_id": org_id,
            "organization_group_id": w["group"].id,
        },
    )
    assert status == 200, text
    status, text = await _status(
        async_test_client, w["group_admin"], "POST", "/api/projects/",
        json={"title": "Org-wide", "organization_id": org_id},
    )
    assert status == 403, text
