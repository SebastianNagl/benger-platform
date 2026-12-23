"""Per-task access windows (migration 193) on every platform endpoint.

One exam project holds four tasks: ``open`` / ``upcoming`` / ``closed``
carry their own window, ``inherit`` follows the project's. The project's own
window varies (none, upcoming, closed), so the matrix also covers the case a
plain project guard gets wrong: an upcoming project window must not lock out
a task whose own window is open.

The access group is an org ANNOTATOR (full tier, not an editor) unless a
test says otherwise; the project's creator is the editor and is exempt
everywhere. Async endpoints run on ``async_test_client``, the sync ones
(annotation create, my-tasks) on the sync ``client``.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import FeatureFlag, Organization, OrganizationMembership, User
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

NOW = datetime.now(timezone.utc)
OPEN = (NOW - timedelta(hours=1), NOW + timedelta(hours=1))
UPCOMING = (NOW + timedelta(days=1), NOW + timedelta(days=2))
CLOSED = (NOW - timedelta(days=2), NOW - timedelta(days=1))
PROJECT_WINDOWS = {"none": (None, None), "upcoming": UPCOMING, "closed": CLOSED}


def _user(**kw) -> User:
    return User(
        id=str(uuid.uuid4()),
        username=f"u-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name="Person",
        is_active=True,
        email_verified=True,
        created_at=NOW,
        **kw,
    )


def _world_rows(project_window="none", *, assignment_mode="open"):
    """Rows of the standard world, in insertion order, and a namespace."""
    owner, annotator, other, student = _user(), _user(), _user(), _user()
    slug = f"org-{uuid.uuid4().hex[:8]}"
    org = Organization(id=str(uuid.uuid4()), name=slug, display_name=slug, slug=slug)
    memberships = [
        OrganizationMembership(
            id=str(uuid.uuid4()), user_id=u.id, organization_id=org.id,
            role="ANNOTATOR", is_active=True,
        )
        for u in (annotator, other)
    ] + [
        OrganizationMembership(
            id=str(uuid.uuid4()), user_id=owner.id, organization_id=org.id,
            role="ORG_ADMIN", is_active=True,
        )
    ]
    start, end = PROJECT_WINDOWS[project_window]
    project = Project(
        id=str(uuid.uuid4()),
        title=f"Klausurensammlung {uuid.uuid4().hex[:6]}",
        created_by=owner.id,
        kind="exam",
        is_private=False,
        label_config=EXAM_CONFIG,
        assignment_mode=assignment_mode,
        maximum_annotations=0,
        window_start_at=start,
        window_end_at=end,
    )
    attach = ProjectOrganization(
        id=str(uuid.uuid4()), project_id=project.id, organization_id=org.id,
        assigned_by=owner.id,
    )
    tasks = {}
    # The task order (created_at) puts the tasks no one may answer first, so
    # /next has to skip them.
    for i, (name, window) in enumerate(
        (("upcoming", UPCOMING), ("closed", CLOSED), ("open", OPEN), ("inherit", None))
    ):
        task = Task(
            id=str(uuid.uuid4()),
            project_id=project.id,
            inner_id=i + 1,
            title=f"Klausur {name}",
            data={"sachverhalt": f"Sachverhalt {name} geheimwort-{name}"},
            created_by=owner.id,
            created_at=NOW - timedelta(minutes=10 - i),
        )
        if window is not None:
            task.window_mode = "own"
            task.window_start_at, task.window_end_at = window
        tasks[name] = task
    # A participant through a share link: unlike org members (who reach an
    # exam only once one of its tasks has opened) they hold the narrow tier
    # before that too.
    link = ProjectShareLink(
        id=str(uuid.uuid4()), token=uuid.uuid4().hex, project_id=project.id,
        created_by=owner.id, password_hash="x", is_listed=False,
    )
    share = ProjectShareMember(
        id=str(uuid.uuid4()), share_link_id=link.id, project_id=project.id,
        user_id=student.id, attempts=0, gdpr_consent_at=NOW, consent_version="1",
    )
    rows = [
        owner, annotator, other, student, org, *memberships, project, attach,
        *tasks.values(), link, share,
    ]
    world = type("World", (), {})()
    world.owner, world.annotator, world.other = owner, annotator, other
    world.student = student
    world.org, world.project, world.tasks = org, project, tasks
    return rows, world


async def _world(db, project_window="none", **kw):
    rows, world = _world_rows(project_window, **kw)
    for row in rows:
        db.add(row)
        await db.flush()
    await db.commit()
    return world


def _sync_world(db, project_window="none", **kw):
    rows, world = _world_rows(project_window, **kw)
    for row in rows:
        db.add(row)
        db.flush()
    db.commit()
    return world


def _annotation(task, user, *, result=None) -> Annotation:
    return Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=task.project_id,
        completed_by=user.id, result=result or [{"v": "antwort"}], was_cancelled=False,
    )


@contextmanager
def _as_user(db_user):
    auth_user = AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=bool(db_user.is_superadmin),
        is_active=True,
        email_verified=True,
        created_at=NOW,
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


def _code(response):
    detail = response.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else detail


# ── single task reads ───────────────────────────────────────────────────────

#: Expected answer of a single-task read for the access group:
#: {project window: {task: status or 403 code}}.
READ_MATRIX = {
    "none": {"open": 200, "upcoming": "task_window_upcoming", "closed": 200, "inherit": 200},
    "upcoming": {
        "open": 200,
        "upcoming": "task_window_upcoming",
        "closed": 200,
        "inherit": "project_window_upcoming",
    },
    "closed": {"open": 200, "upcoming": "task_window_upcoming", "closed": 200, "inherit": 200},
}


def _assert_expected(response, expected, label):
    if expected == 200:
        assert response.status_code == 200, (label, response.text)
    else:
        assert response.status_code == 403, (label, response.text)
        assert _code(response) == expected, (label, response.text)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("project_window", ["none", "upcoming", "closed"])
async def test_single_task_reads_follow_the_tasks_window(
    async_test_db, async_test_client, project_window
):
    db = async_test_db
    w = await _world(db, project_window)
    # The annotator answered every task, so the annotation list has a row.
    for task in w.tasks.values():
        db.add(_annotation(task, w.other))
    await db.commit()

    for name, task in w.tasks.items():
        expected = READ_MATRIX[project_window][name]
        with _as_user(w.annotator):
            r = await async_test_client.get(f"/api/projects/tasks/{task.id}")
            _assert_expected(r, expected, f"GET task {name}")
            r = await async_test_client.get(f"/api/projects/tasks/{task.id}/annotations")
            _assert_expected(r, expected, f"GET annotations {name}")
        with _as_user(w.owner):
            r = await async_test_client.get(f"/api/projects/tasks/{task.id}")
            assert r.status_code == 200, (name, r.text)

    # The 403 of a task's own window names the task and its bounds.
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/tasks/{w.tasks['upcoming'].id}")
    detail = r.json()["detail"]
    assert detail["task_id"] == w.tasks["upcoming"].id
    assert datetime.fromisoformat(detail["window_start_at"]) == UPCOMING[0]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_task_payload_carries_the_effective_schedule(async_test_db, async_test_client):
    db = async_test_db
    w = await _world(db, "closed")
    w.project.annotation_time_limit_enabled = True
    w.project.annotation_time_limit_seconds = 7200
    w.tasks["open"].time_limit_mode = "own"
    w.tasks["open"].time_limit_seconds = 1800
    await db.commit()

    with _as_user(w.annotator):
        own = (await async_test_client.get(f"/api/projects/tasks/{w.tasks['open'].id}")).json()
        inherited = (
            await async_test_client.get(f"/api/projects/tasks/{w.tasks['inherit'].id}")
        ).json()
    assert own["window_mode"] == "own"
    assert own["window_source"] == "task"
    assert own["window_state"] == "open"
    assert datetime.fromisoformat(own["effective_window_end_at"]) == OPEN[1]
    assert own["time_limit_mode"] == "own"
    assert own["effective_time_limit_seconds"] == 1800

    assert inherited["window_mode"] is None
    assert inherited["window_source"] == "project"
    assert inherited["window_state"] == "closed"
    assert datetime.fromisoformat(inherited["effective_window_start_at"]) == CLOSED[0]
    assert inherited["effective_time_limit_seconds"] == 7200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_project_detail_says_whether_a_task_has_its_own_window(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _world(db, "none")
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/{w.project.id}")
        assert r.status_code == 200, r.text
        assert r.json()["has_task_windows"] is True
    for task in w.tasks.values():
        task.window_mode = task.window_start_at = task.window_end_at = None
    await db.commit()
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/{w.project.id}")
        assert r.json()["has_task_windows"] is False


# ── collections ─────────────────────────────────────────────────────────────


async def _listed(client, project_id):
    r = await client.get(f"/api/projects/{project_id}/tasks", params={"page_size": 100})
    assert r.status_code == 200, r.text
    return {t["title"] for t in r.json()["items"]}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_task_list_shows_the_access_group_only_readable_tasks(
    async_test_db, async_test_client
):
    db = async_test_db
    # The project's own window has not opened, yet the task with its own
    # open window must be listed (a plain project guard would 403 here).
    w = await _world(db, "upcoming")
    with _as_user(w.annotator):
        assert await _listed(async_test_client, w.project.id) == {
            "Klausur open",
            "Klausur closed",
        }
    with _as_user(w.owner):
        assert len(await _listed(async_test_client, w.project.id)) == 4

    # An own submission keeps its task listed and readable even before the
    # window opens again (the per-task attempted exemption), and opens no
    # other task.
    db.add(_annotation(w.tasks["upcoming"], w.annotator))
    await db.commit()
    with _as_user(w.annotator):
        assert "Klausur upcoming" in await _listed(async_test_client, w.project.id)
        assert "Klausur inherit" not in await _listed(async_test_client, w.project.id)
        r = await async_test_client.get(f"/api/projects/tasks/{w.tasks['upcoming'].id}")
        assert r.status_code == 200, r.text
        r = await async_test_client.get(f"/api/projects/tasks/{w.tasks['inherit'].id}")
        assert r.status_code == 403 and _code(r) == "project_window_upcoming"
        # Reading it back never reopens writing.
        r = await async_test_client.patch(
            f"/api/projects/annotations/{(await db.execute(select(Annotation.id).where(Annotation.task_id == w.tasks['upcoming'].id))).scalar()}",
            json={"result": [{"v": "neu"}], "was_cancelled": False},
        )
        assert r.status_code == 403 and _code(r) == "task_window_upcoming"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_labeling_queue_lists_the_readable_tasks_still_to_answer(
    async_test_db, async_test_client
):
    """The labeling page fills its queue from the task list with
    ``exclude_my_annotations``: that query joins Annotation, and the window
    filter's own-submission arm must still find its own rows (it answered
    500 when the EXISTS correlated to the join)."""
    db = async_test_db
    w = await _world(db, "upcoming")
    db.add(_annotation(w.tasks["closed"], w.annotator))
    await db.commit()
    with _as_user(w.annotator):
        r = await async_test_client.get(
            f"/api/projects/{w.project.id}/tasks",
            params={"exclude_my_annotations": "true", "page_size": 100},
        )
    assert r.status_code == 200, r.text
    assert [t["title"] for t in r.json()["items"]] == ["Klausur open"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_collection_with_no_readable_task_is_refused_until_the_first_opens(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _world(db, "upcoming")
    for name in ("open", "closed"):
        await db.delete(w.tasks[name])
    await db.commit()

    # Org members do not reach an exam none of whose tasks has opened.
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/tasks")
        assert r.status_code == 403 and r.json()["detail"] == "Access denied"
    with _as_user(w.student):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/tasks")
        assert r.status_code == 403, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "project_window_upcoming"
        # The moment the first task opens (both open with the project here).
        assert datetime.fromisoformat(detail["window_start_at"]) == UPCOMING[0]
        r = await async_test_client.get(f"/api/projects/{w.project.id}/next")
        assert r.status_code == 403, r.text
    with _as_user(w.owner):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/tasks")
        assert r.status_code == 200, r.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_next_hands_out_only_writable_tasks(async_test_db, async_test_client):
    db = async_test_db
    w = await _world(db, "none")
    served = []
    with _as_user(w.annotator):
        for _ in range(3):
            r = await async_test_client.get(f"/api/projects/{w.project.id}/next")
            assert r.status_code == 200, r.text
            task = r.json()["task"]
            if task is None:
                break
            served.append(task["title"])
            assert task["window_state"] in ("open", "none")
            db.add(_annotation(next(t for t in w.tasks.values() if t.id == task["id"]), w.annotator))
            await db.commit()
    assert served == ["Klausur open", "Klausur inherit"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_next_skips_closed_tasks_in_auto_assignment(async_test_db, async_test_client):
    db = async_test_db
    w = await _world(db, "upcoming", assignment_mode="auto")
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/next")
    assert r.status_code == 200, r.text
    assert r.json()["task"]["title"] == "Klausur open"
    assigned = (
        await db.execute(select(TaskAssignment.task_id).where(TaskAssignment.user_id == w.annotator.id))
    ).scalars().all()
    assert assigned == [w.tasks["open"].id]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_task_fields_sample_only_readable_tasks(async_test_db, async_test_client):
    db = async_test_db
    w = await _world(db, "upcoming")
    # Org members read a plain (non-exam) project with the full tier, which
    # this endpoint needs.
    w.project.kind = None
    # Only the hidden tasks carry a second field: it must not be discovered.
    w.tasks["upcoming"].data = {"sachverhalt": "x", "geheim_feld": "y"}
    w.tasks["inherit"].data = {"sachverhalt": "x", "geheim_feld": "y"}
    await db.commit()
    with _as_user(w.owner):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/task-fields")
        assert r.status_code == 200, r.text
        owner_paths = {f["path"] for f in r.json()["fields"]}
    assert "$geheim_feld" in owner_paths
    # The access group is blinded to bound keys anyway; the sample must not
    # come from a hidden task either (its sample count says so).
    with _as_user(w.annotator):
        r = await async_test_client.get(f"/api/projects/{w.project.id}/task-fields")
        assert r.status_code == 200, r.text
        assert "$geheim_feld" not in {f["path"] for f in r.json()["fields"]}
        assert r.json()["sample_task_count"] == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_data_page_lists_only_readable_tasks(async_test_db, async_test_client):
    db = async_test_db
    w = await _world(db, "upcoming")
    with _as_user(w.annotator):
        r = await async_test_client.get(
            "/api/data/", params={"project_ids": [w.project.id], "page_size": 100}
        )
    assert r.status_code == 200, r.text
    assert {t["id"] for t in r.json()["items"]} == {
        w.tasks["open"].id,
        w.tasks["closed"].id,
    }
    with _as_user(w.owner):
        r = await async_test_client.get(
            "/api/data/", params={"project_ids": [w.project.id], "page_size": 100}
        )
    assert len(r.json()["items"]) == 4


@pytest.mark.integration
@pytest.mark.asyncio
async def test_dashboard_counts_writable_tasks(async_test_db):
    from routers.dashboard import _personal_stats_async

    db = async_test_db
    w = await _world(db, "upcoming")
    stats = await _personal_stats_async(db, w.annotator)
    # Only the task with its own open window takes answers now.
    assert stats["open_tasks"] == 1, stats
    assert stats["open_exams"] == 1, stats


# ── single task writes (async lane) ─────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_annotation_edit_and_withdraw_follow_the_tasks_window(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _world(db, "closed")
    annotations = {name: _annotation(task, w.annotator) for name, task in w.tasks.items()}
    for ann in annotations.values():
        db.add(ann)
    await db.commit()
    body = {"result": [{"v": "neu"}], "was_cancelled": False}
    with _as_user(w.annotator):
        r = await async_test_client.patch(
            f"/api/projects/annotations/{annotations['open'].id}", json=body
        )
        assert r.status_code == 200, r.text
        for name, code in (
            ("closed", "task_window_closed"),
            ("upcoming", "task_window_upcoming"),
            ("inherit", "project_window_closed"),
        ):
            r = await async_test_client.patch(
                f"/api/projects/annotations/{annotations[name].id}", json=body
            )
            assert r.status_code == 403 and _code(r) == code, (name, r.text)
            r = await async_test_client.post(
                f"/api/projects/annotations/{annotations[name].id}/withdraw",
                json={"reason": "zurück"},
            )
            assert r.status_code == 403 and _code(r) == code, (name, r.text)
        r = await async_test_client.post(
            f"/api/projects/annotations/{annotations['open'].id}/withdraw",
            json={"reason": "zurück"},
        )
        assert r.status_code == 200, r.text


# ── bulk guards ─────────────────────────────────────────────────────────────


async def _refusal(coro):
    try:
        await coro
    except HTTPException as exc:
        assert exc.status_code == 403
        return exc.detail["code"]
    return None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_bulk_guards_are_all_or_nothing_for_the_access_group(async_test_db):
    from services.project_access import (
        enforce_tasks_all_readable_async,
        enforce_tasks_write_window_async,
    )

    db = async_test_db
    w = await _world(db, "none")
    t = w.tasks
    annotator, owner, p = w.annotator, w.owner, w.project

    # Writes (generation, evaluation runs): every touched task writable.
    assert await _refusal(enforce_tasks_write_window_async(db, annotator, p)) == (
        "task_window_upcoming"
    )
    assert await _refusal(
        enforce_tasks_write_window_async(db, annotator, p, [t["open"].id, t["inherit"].id])
    ) is None
    assert await _refusal(
        enforce_tasks_write_window_async(db, annotator, p, [t["open"].id, t["closed"].id])
    ) == "task_window_closed"
    assert await _refusal(enforce_tasks_write_window_async(db, owner, p)) is None

    # Exports: every covered task readable (closed is readable).
    assert await _refusal(enforce_tasks_all_readable_async(db, annotator, p)) == (
        "task_window_upcoming"
    )
    assert await _refusal(
        enforce_tasks_all_readable_async(db, annotator, p, [t["closed"].id, t["open"].id])
    ) is None
    assert await _refusal(enforce_tasks_all_readable_async(db, owner, p)) is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_export_guard_asks_the_readiness_hook_with_task_windows(async_test_db):
    """Exports of tasks whose own windows let them be read still answer
    exam_not_ready while the overlay readiness hook keeps the exam closed,
    as the single-task and collection guards do; editors stay exempt."""
    from services.project_access import (
        EXAM_NOT_READY_CODE,
        enforce_tasks_all_readable,
        enforce_tasks_all_readable_async,
    )
    from tests.integration.test_exam_open_block import _extended, _Hook

    db = async_test_db
    w = await _world(db, "none")
    p, covered = w.project, [w.tasks["open"].id, w.tasks["closed"].id]

    def sync_refusal(user):
        def run(sync_db):
            try:
                enforce_tasks_all_readable(sync_db, user, p, covered)
            except HTTPException as exc:
                return exc.detail["code"]
            return None

        return db.run_sync(run)

    assert await _refusal(enforce_tasks_all_readable_async(db, w.annotator, p, covered)) is None
    with _extended(_Hook(block={"reason": "rubric_missing"})):
        assert await _refusal(
            enforce_tasks_all_readable_async(db, w.annotator, p, covered)
        ) == EXAM_NOT_READY_CODE
        assert await sync_refusal(w.annotator) == EXAM_NOT_READY_CODE
        assert await _refusal(enforce_tasks_all_readable_async(db, w.owner, p, covered)) is None
        assert await sync_refusal(w.owner) is None
        # An upcoming task still answers with its own window first.
        assert await _refusal(
            enforce_tasks_all_readable_async(db, w.annotator, p, [w.tasks["upcoming"].id])
        ) == "task_window_upcoming"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_guards_without_task_windows_keep_the_project_rule(async_test_db):
    """A project none of whose tasks has its own window answers exactly as
    the project guards always did."""
    from services.project_access import (
        enforce_tasks_read_window_async,
        enforce_tasks_write_window_async,
        task_window_filter_async,
    )

    db = async_test_db
    w = await _world(db, "upcoming")
    for task in w.tasks.values():
        task.window_mode = task.window_start_at = task.window_end_at = None
    await db.commit()
    assert await _refusal(
        enforce_tasks_read_window_async(db, w.annotator, w.project)
    ) == "project_window_upcoming"
    assert await _refusal(
        enforce_tasks_write_window_async(db, w.annotator, w.project)
    ) == "project_window_upcoming"
    assert await task_window_filter_async(db, w.annotator, w.project) is None


@pytest.mark.integration
def test_evaluation_run_is_for_admins_who_are_exempt_from_task_windows(client, test_db):
    """Starting evaluation runs administers the project: a public CONTRIBUTOR
    visitor is refused, whatever the task windows say, and the project's owner
    (an editor, exempt from the windows) runs over the whole project while a
    task is closed."""
    from unittest.mock import MagicMock, patch

    w = _sync_world(test_db, "none")
    w.project.is_public = True
    w.project.public_role = "CONTRIBUTOR"
    visitor = _user()
    test_db.add(visitor)
    test_db.commit()
    body = {
        "project_id": w.project.id,
        "evaluation_configs": [{
            "id": "cfg-bleu", "metric": "bleu", "prediction_fields": ["loesung"],
            "reference_fields": ["sachverhalt"], "enabled": True,
        }],
    }
    with patch(
        "routers.evaluations.multi_field.run.celery_app.send_task",
        MagicMock(return_value=MagicMock(id="celery-run")),
    ), patch(
        "routers.evaluations.multi_field.run.resolve_user_org_for_project",
        return_value=None,
    ):
        with _as_user(visitor):
            for task_ids in (None, [w.tasks["open"].id]):
                extra = {"task_ids": task_ids} if task_ids else {}
                r = client.post("/api/evaluations/run", json={**body, **extra})
                assert r.status_code == 403, r.text
                assert "project admins" in r.json()["detail"], r.text
        with _as_user(w.owner):
            r = client.post("/api/evaluations/run", json=body)
            assert r.status_code == 200, r.text


# ── participant grants ──────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_org_participant_grant_opens_with_the_first_task(async_test_db):
    from project_models import Project as P
    from project_window import project_task_started_sql

    db = async_test_db
    w = await _world(db, "upcoming")

    async def started():
        return (
            await db.execute(select(project_task_started_sql(P)).where(P.id == w.project.id))
        ).scalar()

    assert await started() is True  # the task with its own open window
    for name in ("open", "closed"):
        w.tasks[name].window_start_at = UPCOMING[0]
        w.tasks[name].window_end_at = UPCOMING[1]
    await db.commit()
    assert await started() is False
    # Every task inherits an open project window: started.
    w.project.window_start_at, w.project.window_end_at = OPEN
    for task in w.tasks.values():
        task.window_mode = task.window_start_at = task.window_end_at = None
    await db.commit()
    assert await started() is True
    # Every task replaces the open project window by an upcoming own one.
    for task in w.tasks.values():
        task.window_mode = "own"
        task.window_start_at, task.window_end_at = UPCOMING
    await db.commit()
    assert await started() is False


# ── PATCH: setting a schedule ───────────────────────────────────────────────


async def _flag(db, state):
    from feature_flags import TASK_SCHEDULES, service

    service.reset_registry_sync_state()
    await service.sync_registry(db)
    await db.execute(
        FeatureFlag.__table__.update()
        .where(FeatureFlag.name == TASK_SCHEDULES)
        .values(state=state)
    )
    await db.commit()
    service.invalidate_cache()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_patch_sets_and_clears_a_schedule_behind_the_flag(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _world(db, "none")
    task = w.tasks["inherit"]
    url = f"/api/projects/{w.project.id}/tasks/{task.id}"
    start = (NOW + timedelta(days=3)).replace(microsecond=0)
    end = start + timedelta(hours=2)
    own = {
        "window_mode": "own",
        "window_start_at": start.isoformat(),
        "window_end_at": end.isoformat(),
    }

    await _flag(db, "off")
    try:
        with _as_user(w.owner):
            r = await async_test_client.patch(url, json=own)
            assert r.status_code == 404, r.text
            assert r.json()["detail"] == {"code": "feature_disabled", "flag": "task_schedules"}
            # The title stays writable with the flag off.
            r = await async_test_client.patch(url, json={"title": "Klausur 4"})
            assert r.status_code == 200, r.text

        await _flag(db, "everyone")
        with _as_user(w.annotator):
            r = await async_test_client.patch(url, json=own)
            assert r.status_code == 403, r.text
        with _as_user(w.owner):
            r = await async_test_client.patch(
                url, json={**own, "time_limit_mode": "own", "time_limit_seconds": 5400}
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["window_mode"] == "own" and body["window_state"] == "upcoming"
            assert body["effective_time_limit_seconds"] == 5400
            # Invalid groups.
            for bad in (
                {"window_start_at": start.isoformat()},
                {"window_mode": None, "window_end_at": end.isoformat()},
                {"window_mode": "own", "window_start_at": end.isoformat(),
                 "window_end_at": start.isoformat()},
                {"time_limit_seconds": 60},
                {"time_limit_mode": None, "time_limit_seconds": 60},
                {"time_limit_mode": "own", "time_limit_seconds": 0},
                {"window_mode": "custom"},
            ):
                r = await async_test_client.patch(url, json=bad)
                assert r.status_code == 422, (bad, r.text)

        # The stored window now hides the task from the access group.
        with _as_user(w.annotator):
            r = await async_test_client.get(f"/api/projects/tasks/{task.id}")
            assert r.status_code == 403 and _code(r) == "task_window_upcoming"

        # Inherit again: the project's (absent) window and limit apply.
        with _as_user(w.owner):
            r = await async_test_client.patch(
                url, json={"window_mode": None, "time_limit_mode": None}
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["window_mode"] is None and body["window_start_at"] is None
            assert body["time_limit_seconds"] is None
            assert body["window_state"] == "none"
        # Switching the flag off never opens a stored schedule.
        with _as_user(w.owner):
            await async_test_client.patch(url, json=own)
        await _flag(db, "off")
        with _as_user(w.annotator):
            r = await async_test_client.get(f"/api/projects/tasks/{task.id}")
            assert r.status_code == 403
    finally:
        from feature_flags import service

        service.invalidate_cache()


# ── v1 ──────────────────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_v1_task_reads_follow_the_tasks_window(async_test_db, async_test_client):
    from services import api_key_service as svc
    from tests.fixtures.access_keys import seed_world
    from tests.fixtures.v1 import bearer, make_project, make_tasks, v1_auth

    db = async_test_db
    world = await seed_world(db, group=False)
    project = await make_project(
        db, world["admin"].id, org_id=world["org"].id, title="v1 sammlung",
        window_start_at=UPCOMING[0], window_end_at=UPCOMING[1],
    )
    opened, hidden = await make_tasks(db, project, 2, world["admin"].id)
    opened.window_mode = "own"
    opened.window_start_at, opened.window_end_at = OPEN
    await db.commit()
    key = (
        await svc.create_org_key(
            db, world["admin"].id, world["org"].id,
            {"name": "k", "org_role": "ANNOTATOR", "scopes": ["projects:read", "tasks:read"]},
        )
    )[1]
    with v1_auth(db):
        r = await async_test_client.get(
            f"/api/v1/projects/{project.id}/tasks", headers=bearer(key)
        )
        assert r.status_code == 200, r.text
        assert [t["id"] for t in r.json()["items"]] == [opened.id]
        r = await async_test_client.get(
            f"/api/v1/projects/{project.id}/tasks/{opened.id}", headers=bearer(key)
        )
        assert r.status_code == 200, r.text
        r = await async_test_client.get(
            f"/api/v1/projects/{project.id}/tasks/{hidden.id}", headers=bearer(key)
        )
        assert r.status_code == 403, r.text
        assert r.json()["error"]["code"] == "project_window_upcoming"


# ── sync lane: annotation create and my-tasks ───────────────────────────────


#: The access group's submit: {project window: {task: status or 403 code}}.
WRITE_MATRIX = {
    "none": {
        "open": 200,
        "upcoming": "task_window_upcoming",
        "closed": "task_window_closed",
        "inherit": 200,
    },
    "upcoming": {
        "open": 200,
        "upcoming": "task_window_upcoming",
        "closed": "task_window_closed",
        "inherit": "project_window_upcoming",
    },
    "closed": {
        "open": 200,
        "upcoming": "task_window_upcoming",
        "closed": "task_window_closed",
        "inherit": "project_window_closed",
    },
}


@pytest.mark.integration
@pytest.mark.parametrize("project_window", ["none", "upcoming", "closed"])
def test_submit_follows_the_tasks_window(client, test_db, project_window):
    w = _sync_world(test_db, project_window)
    body = {"result": [{"v": "antwort"}], "was_cancelled": False}
    for name, task in w.tasks.items():
        with _as_user(w.annotator):
            r = client.post(f"/api/projects/tasks/{task.id}/annotations", json=body)
        expected = WRITE_MATRIX[project_window][name]
        if expected == 200:
            assert r.status_code == 200, (name, r.text)
        else:
            assert r.status_code == 403, (name, r.text)
            assert _code(r) == expected, (name, r.text)
        with _as_user(w.owner):
            r = client.post(f"/api/projects/tasks/{task.id}/annotations", json=body)
            assert r.status_code == 200, (name, r.text)


@pytest.mark.integration
def test_share_participant_submits_only_inside_the_tasks_window(client, test_db):
    w = _sync_world(test_db, "upcoming")
    body = {"result": [{"v": "antwort"}], "was_cancelled": False}
    with _as_user(w.student):
        r = client.post(f"/api/projects/tasks/{w.tasks['open'].id}/annotations", json=body)
        assert r.status_code == 200, r.text
        r = client.post(f"/api/projects/tasks/{w.tasks['inherit'].id}/annotations", json=body)
        assert r.status_code == 403 and _code(r) == "project_window_upcoming", r.text


def _assign(db, task, user, owner):
    db.add(
        TaskAssignment(
            id=str(uuid.uuid4()), task_id=task.id, user_id=user.id,
            assigned_by=owner.id, status="assigned",
        )
    )
    db.flush()


def _my_task_ids(client, project_id, **params):
    r = client.get(f"/api/projects/{project_id}/my-tasks", params=params)
    assert r.status_code == 200, r.text
    return {t["id"] for t in r.json()["tasks"]}


@pytest.mark.integration
def test_my_tasks_search_does_not_match_a_project_that_has_not_opened(client, test_db):
    """Pre-existing leak: the my-tasks search matched the content of tasks a
    participant may not read yet, so the hit count answered whether a word
    occurs in an exam before it opened."""
    w = _sync_world(test_db, "upcoming", assignment_mode="manual")
    for task in w.tasks.values():
        task.window_mode = task.window_start_at = task.window_end_at = None
    _assign(test_db, w.tasks["inherit"], w.student, w.owner)
    test_db.commit()
    with _as_user(w.student):
        # Listed (title, due date), but the content cannot be searched.
        assert _my_task_ids(client, w.project.id) == {w.tasks["inherit"].id}
        assert _my_task_ids(client, w.project.id, search="geheimwort-inherit") == set()
    with _as_user(w.owner):
        _assign(test_db, w.tasks["inherit"], w.owner, w.owner)
        test_db.commit()
        assert _my_task_ids(client, w.project.id, search="geheimwort-inherit") == {
            w.tasks["inherit"].id
        }


@pytest.mark.integration
def test_my_tasks_search_matches_only_readable_tasks(client, test_db):
    w = _sync_world(test_db, "none", assignment_mode="manual")
    for name in ("open", "upcoming"):
        _assign(test_db, w.tasks[name], w.annotator, w.owner)
    test_db.commit()
    with _as_user(w.annotator):
        rows = client.get(f"/api/projects/{w.project.id}/my-tasks").json()["tasks"]
        assert {t["id"] for t in rows} == {w.tasks["open"].id, w.tasks["upcoming"].id}
        # Every row carries its schedule, so the list can show the dates.
        upcoming = next(t for t in rows if t["id"] == w.tasks["upcoming"].id)
        assert upcoming["window_state"] == "upcoming"
        assert _my_task_ids(client, w.project.id, search="geheimwort-open") == {
            w.tasks["open"].id
        }
        assert _my_task_ids(client, w.project.id, search="geheimwort-upcoming") == set()


# ── export and import ───────────────────────────────────────────────────────


def _schedules_by_title(db, project_id):
    return {
        t.title: (
            t.window_mode,
            t.window_start_at,
            t.window_end_at,
            t.time_limit_mode,
            t.time_limit_seconds,
        )
        for t in db.query(Task).filter(Task.project_id == project_id)
    }


@pytest.mark.integration
@pytest.mark.parametrize("flag_on", [True, False], ids=["flag_on", "flag_off"])
@pytest.mark.parametrize("fmt", ["nested", "comprehensive", "ndjson"])
def test_export_and_import_carry_the_schedule(test_db, fmt, flag_on):
    """With task_schedules on for the importer the schedule is restored;
    off, every task inherits the project's values and the result names each
    task whose schedule was left out."""
    import io
    import json

    from export_stream import stream_export_json
    from feature_flags import TASK_SCHEDULES
    from feature_flags.scope import flag_scope
    from import_stream import run_full_project_import, run_nested_import
    from routers.projects._export_stream import (
        stream_comprehensive_project_data_json,
        stream_export_ndjson,
    )

    w = _sync_world(test_db, "none")
    w.tasks["open"].time_limit_mode = "own"
    w.tasks["open"].time_limit_seconds = 5400
    w.tasks["inherit"].time_limit_mode = "own"  # own, no limit
    test_db.commit()
    exported_schedules = _schedules_by_title(test_db, w.project.id)
    assert exported_schedules["Klausur open"][0] == "own"
    # Every task of the world carries an own window or an own limit.
    with_schedule = {(t.id, t.title) for t in w.tasks.values()}

    with flag_scope({TASK_SCHEDULES: flag_on}):
        if fmt == "nested":
            exported = json.loads("".join(stream_export_json(test_db, w.project.id, None, {})))
            target = Project(
                id=str(uuid.uuid4()), title="Ziel", created_by=w.owner.id, kind="exam",
                label_config=EXAM_CONFIG,
            )
            test_db.add(target)
            test_db.commit()
            result = run_nested_import(
                test_db, target.id,
                io.BytesIO(json.dumps({"data": exported["tasks"]}).encode("utf-8")),
                w.owner.id,
            )
            target_id = target.id
            skipped = result["skipped_task_schedules"]
        else:
            gen = (
                stream_export_ndjson if fmt == "ndjson"
                else stream_comprehensive_project_data_json
            )
            text = "".join(gen(test_db, w.project.id))
            result = run_full_project_import(
                test_db, io.BytesIO(text.encode("utf-8")), w.owner.id
            )
            target_id = result["project_id"]
            skipped = result["statistics"]["skipped_task_schedules"]

    imported = _schedules_by_title(test_db, target_id)
    if flag_on:
        assert imported == exported_schedules
        assert skipped == []
    else:
        assert imported == {title: (None,) * 5 for title in exported_schedules}
        assert {(s["source_task_id"], s["title"]) for s in skipped} == with_schedule
