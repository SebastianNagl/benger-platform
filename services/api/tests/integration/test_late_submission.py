"""Late hand-in after the access window closed (core 2.135).

``POST /tasks/{task_id}/annotations`` asks the ``allows_late_submission``
hook when the task's effective window has closed and the caller is no
window editor. An overlay answers True while the caller's exam timer
session still runs, and marks the submission ``submitted_late``. Before the
window opens, for editors and on every other write the hook is never asked.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

import extensions
from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import Organization, OrganizationMembership, User
from project_models import Annotation, Project, ProjectOrganization, Task
from serializers import serialize_annotation

LATE = "allows_late_submission"
NOW = datetime.now(timezone.utc)
WINDOWS = {
    "open": (NOW - timedelta(hours=1), NOW + timedelta(hours=1)),
    "upcoming": (NOW + timedelta(hours=1), NOW + timedelta(hours=3)),
    "closed": (NOW - timedelta(hours=3), NOW - timedelta(minutes=5)),
}
BODY = {"result": [{"from_name": "loesung", "to_name": "sv", "type": "textarea",
                    "value": {"text": ["Antwort"]}}]}


class _FakePackage:
    def __init__(self, hooks):
        self._hooks = hooks

    def get_hooks(self):
        return self._hooks


def _install(monkeypatch, *packages):
    names = ["benger_extended", "benger_other", "benger_third"]
    monkeypatch.setattr(
        extensions, "_packages", lambda: list(zip(names, packages, strict=False))
    )


@pytest.fixture(autouse=True)
def _mute_celery():
    with patch("celery_client.get_celery_app", return_value=MagicMock()):
        yield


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


def _world(db, state, *, own_task_window=False):
    """A project whose task follows ``state`` (the project's window, or the
    task's own), an org ANNOTATOR (the access group) and the owner. Not an
    exam: org members reach an exam only once it opened, so an upcoming
    exam would refuse before the window guard is asked."""
    owner, annotator = _user(), _user()
    slug = f"org-{uuid.uuid4().hex[:8]}"
    org = Organization(id=str(uuid.uuid4()), name=slug, display_name=slug, slug=slug)
    start, end = WINDOWS[state]
    project = Project(
        id=str(uuid.uuid4()),
        title="Klausur",
        created_by=owner.id,
        is_private=False,
        label_config=(
            '<View><Text name="sv" value="$sachverhalt"/>'
            '<TextArea name="loesung" toName="sv"/></View>'
        ),
        assignment_mode="open",
        maximum_annotations=0,
        window_start_at=None if own_task_window else start,
        window_end_at=None if own_task_window else end,
    )
    task = Task(
        id=str(uuid.uuid4()), project_id=project.id, inner_id=1,
        data={"sachverhalt": "Sachverhalt"}, created_by=owner.id,
    )
    if own_task_window:
        task.window_mode = "own"
        task.window_start_at, task.window_end_at = start, end
    rows = [
        owner, annotator, org,
        OrganizationMembership(
            id=str(uuid.uuid4()), user_id=annotator.id, organization_id=org.id,
            role="ANNOTATOR", is_active=True,
        ),
        OrganizationMembership(
            id=str(uuid.uuid4()), user_id=owner.id, organization_id=org.id,
            role="ORG_ADMIN", is_active=True,
        ),
        project,
        ProjectOrganization(
            id=str(uuid.uuid4()), project_id=project.id, organization_id=org.id,
            assigned_by=owner.id,
        ),
        task,
    ]
    for row in rows:
        db.add(row)
        db.flush()
    db.commit()
    world = type("World", (), {})()
    world.owner, world.annotator, world.project, world.task = owner, annotator, project, task
    return world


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


def _answer(calls, value):
    def hook(db, task_id, user_id, project_id):
        calls.append((task_id, user_id, project_id))
        return value

    return hook


def _submit(client, world, user):
    with _as_user(user):
        return client.post(f"/api/projects/tasks/{world.task.id}/annotations", json=BODY)


def _rows(db, task):
    db.expire_all()
    return db.query(Annotation).filter(Annotation.task_id == task.id).all()


# --------------------------------------------------------------------------- #
# The hook wrapper
# --------------------------------------------------------------------------- #
class TestWrapper:
    def test_false_without_package(self, monkeypatch):
        monkeypatch.setattr(extensions, "_packages", lambda: [])
        assert extensions.allows_late_submission(None, "t", "u", "p") is False

    def test_contract(self):
        assert extensions.HOOK_SPECS[LATE] == extensions.ANY_TRUE
        assert LATE in extensions.OPTIONAL_HOOK_KEYS

    def test_true_when_any_package_says_so(self, monkeypatch):
        calls = []
        _install(
            monkeypatch,
            _FakePackage({LATE: _answer(calls, False)}),
            _FakePackage({}),
            _FakePackage({LATE: _answer(calls, True)}),
        )
        assert extensions.allows_late_submission(None, "t", "u", "p") is True
        assert calls == [("t", "u", "p"), ("t", "u", "p")]

    def test_false_when_every_package_says_no(self, monkeypatch):
        calls = []
        _install(
            monkeypatch,
            _FakePackage({LATE: _answer(calls, False)}),
            _FakePackage({LATE: _answer(calls, None)}),
        )
        assert extensions.allows_late_submission(None, "t", "u", "p") is False

    def test_exception_counts_as_false_and_is_logged(self, monkeypatch, caplog):
        def broken(*args):
            raise RuntimeError("session lookup failed")

        _install(monkeypatch, _FakePackage({LATE: broken}))
        assert extensions.allows_late_submission(None, "t", "u", "p") is False
        assert "allows_late_submission hook of benger_extended failed" in caplog.text

    def test_a_failing_package_does_not_silence_a_later_one(self, monkeypatch):
        def broken(*args):
            raise RuntimeError("boom")

        _install(
            monkeypatch,
            _FakePackage({LATE: broken}),
            _FakePackage({LATE: _answer([], True)}),
        )
        assert extensions.allows_late_submission(None, "t", "u", "p") is True


# --------------------------------------------------------------------------- #
# POST /tasks/{task_id}/annotations
# --------------------------------------------------------------------------- #
@pytest.mark.integration
class TestSubmitAfterTheWindow:
    @pytest.mark.parametrize("own_task_window", [False, True])
    def test_closed_window_and_no_answer_refuses(
        self, monkeypatch, client, test_db, own_task_window
    ):
        w = _world(test_db, "closed", own_task_window=own_task_window)
        calls = []
        _install(monkeypatch, _FakePackage({LATE: _answer(calls, False)}))
        r = _submit(client, w, w.annotator)
        assert r.status_code == 403, r.text
        assert _code(r) == (
            "task_window_closed" if own_task_window else "project_window_closed"
        )
        assert calls == [(w.task.id, w.annotator.id, w.project.id)]
        assert _rows(test_db, w.task) == []

    def test_community_edition_refuses(self, monkeypatch, client, test_db):
        w = _world(test_db, "closed")
        monkeypatch.setattr(extensions, "_packages", lambda: [])
        r = _submit(client, w, w.annotator)
        assert r.status_code == 403 and _code(r) == "project_window_closed", r.text

    @pytest.mark.parametrize("own_task_window", [False, True])
    def test_closed_window_and_a_yes_accepts(
        self, monkeypatch, client, test_db, own_task_window
    ):
        w = _world(test_db, "closed", own_task_window=own_task_window)
        _install(monkeypatch, _FakePackage({LATE: _answer([], True)}))
        r = _submit(client, w, w.annotator)
        assert r.status_code == 200, r.text
        # The platform never marks it; the overlay does.
        assert r.json()["submitted_late"] is False
        [row] = _rows(test_db, w.task)
        assert row.completed_by == w.annotator.id
        assert row.submitted_late is False

    def test_the_overlay_marks_the_submission_late(self, monkeypatch, client, test_db):
        """The flow the overlay implements: it allows the hand-in and marks
        the row in on_annotation_created; the answer carries the mark."""
        w = _world(test_db, "closed")

        def mark_late(db, task_id, user_id, annotation_id, project_id):
            row = db.query(Annotation).filter(Annotation.id == annotation_id).one()
            row.submitted_late = True
            db.commit()

        _install(
            monkeypatch,
            _FakePackage(
                {LATE: _answer([], True), "on_annotation_created": mark_late}
            ),
        )
        r = _submit(client, w, w.annotator)
        assert r.status_code == 200, r.text
        assert r.json()["submitted_late"] is True
        [row] = _rows(test_db, w.task)
        assert row.submitted_late is True
        # When it was handed in: the row's created_at, in the answer too.
        assert r.json()["created_at"]
        # Exports carry the mark.
        assert serialize_annotation(row)["submitted_late"] is True

    def test_upcoming_window_is_never_opened_by_the_hook(
        self, monkeypatch, client, test_db
    ):
        w = _world(test_db, "upcoming")
        calls = []
        _install(monkeypatch, _FakePackage({LATE: _answer(calls, True)}))
        r = _submit(client, w, w.annotator)
        assert r.status_code == 403 and _code(r) == "project_window_upcoming", r.text
        assert calls == []

    def test_open_window_does_not_ask(self, monkeypatch, client, test_db):
        w = _world(test_db, "open")
        calls = []
        _install(monkeypatch, _FakePackage({LATE: _answer(calls, False)}))
        r = _submit(client, w, w.annotator)
        assert r.status_code == 200, r.text
        assert calls == []

    def test_editor_is_exempt_without_asking(self, monkeypatch, client, test_db):
        w = _world(test_db, "closed")
        calls = []
        _install(monkeypatch, _FakePackage({LATE: _answer(calls, False)}))
        r = _submit(client, w, w.owner)
        assert r.status_code == 200, r.text
        assert calls == []

    def test_failing_hook_refuses(self, monkeypatch, client, test_db):
        w = _world(test_db, "closed")

        def broken(*args):
            raise RuntimeError("timer lookup failed")

        _install(monkeypatch, _FakePackage({LATE: broken}))
        r = _submit(client, w, w.annotator)
        assert r.status_code == 403 and _code(r) == "project_window_closed", r.text
        assert _rows(test_db, w.task) == []

    def test_write_hook_still_runs_on_a_late_submit(self, monkeypatch, client, test_db):
        w = _world(test_db, "closed")

        def refuse(db, task_id, user_id, project_id, **kwargs):
            raise extensions.AnnotationWriteRejected(
                {"code": "timer_expired", "message": "time is up"}
            )

        _install(
            monkeypatch,
            _FakePackage({LATE: _answer([], True), "before_annotation_write": refuse}),
        )
        r = _submit(client, w, w.annotator)
        assert r.status_code == 409 and _code(r) == "timer_expired", r.text
        assert _rows(test_db, w.task) == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_edits_keep_the_plain_window_guard(
    monkeypatch, async_test_client, async_test_db
):
    """Only the create path has the seam: PATCH of an own submission after
    the window closed stays refused, whatever the hook says."""
    db = async_test_db
    owner, annotator = _user(), _user()
    slug = f"org-{uuid.uuid4().hex[:8]}"
    org = Organization(id=str(uuid.uuid4()), name=slug, display_name=slug, slug=slug)
    start, end = WINDOWS["closed"]
    project = Project(
        id=str(uuid.uuid4()), title="Klausur", created_by=owner.id, is_private=False,
        label_config='<View><Text name="sv" value="$sachverhalt"/></View>',
        assignment_mode="open", maximum_annotations=0,
        window_start_at=start, window_end_at=end,
    )
    task = Task(
        id=str(uuid.uuid4()), project_id=project.id, inner_id=1,
        data={"sachverhalt": "Sachverhalt"}, created_by=owner.id,
    )
    row = Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=project.id,
        completed_by=annotator.id, result=BODY["result"],
    )
    for item in (
        owner, annotator, org,
        OrganizationMembership(
            id=str(uuid.uuid4()), user_id=annotator.id, organization_id=org.id,
            role="ANNOTATOR", is_active=True,
        ),
        project,
        ProjectOrganization(
            id=str(uuid.uuid4()), project_id=project.id, organization_id=org.id,
            assigned_by=owner.id,
        ),
        task,
        row,
    ):
        db.add(item)
        await db.flush()
    await db.commit()
    calls = []
    _install(monkeypatch, _FakePackage({LATE: _answer(calls, True)}))
    with _as_user(annotator):
        r = await async_test_client.patch(
            f"/api/projects/annotations/{row.id}", json=BODY
        )
    assert r.status_code == 403, r.text
    assert _code(r) == "project_window_closed"
    assert calls == []


# --------------------------------------------------------------------------- #
# The shared submit core
# --------------------------------------------------------------------------- #
@pytest.mark.integration
class TestPersistSubmission:
    def _persist(self, db, w, **kwargs):
        from annotation_submission import persist_submission

        return persist_submission(
            db, task=w.task, project=w.project, user_id=w.annotator.id,
            fields={"result": BODY["result"]}, **kwargs,
        )

    def test_new_rows_are_on_time_unless_marked(self, test_db):
        w = _world(test_db, "closed")
        assert self._persist(test_db, w).submitted_late is False

    def test_mark_on_create_and_kept_on_an_unmarked_update(self, test_db):
        w = _world(test_db, "closed")
        row = self._persist(test_db, w, submitted_late=True)
        assert row.submitted_late is True
        again = self._persist(test_db, w)
        assert again.id == row.id
        assert again.submitted_late is True
        cleared = self._persist(test_db, w, submitted_late=False)
        assert cleared.id == row.id
        assert cleared.submitted_late is False
