"""Readiness per task: the exam-open hook answers for one exam of a project.

A project can hold several exams as tasks with their own windows. An overlay
whose ``get_exam_open_block_fn`` hook takes the keyword ``task_id`` judges
each of them on its own: a participant opens a ready exam B while another
open exam A of the same project is not ready yet. Without ``task_id`` the
hook answers for the whole project (a project-wide None means every task is
ready), and a hook that does not take the keyword keeps the project-wide
rule everywhere. Projects none of whose tasks has its own window keep the
project-wide rule too.

The world is the per-task window world of ``test_task_schedule_windows``:
``open`` (exam B, ready) and ``closed`` (exam A, reopened here, not ready)
carry their own open windows, ``inherit`` follows the project's (no window),
``upcoming`` has not opened.
"""

import pytest
from fastapi import HTTPException

from services.project_access import (
    EXAM_NOT_READY_CODE,
    TIER_ATTEMPTED,
    enforce_task_read_window,
    enforce_task_read_window_async,
    enforce_tasks_all_readable_async,
    enforce_tasks_read_window_async,
    exam_open_block,
    task_window_filter_async,
)
from tests.integration.test_exam_open_block import _extended, _Hook
from tests.integration.test_task_schedule_windows import (
    OPEN,
    _annotation,
    _as_user,
    _assign,
    _code,
    _my_task_ids,
    _sync_world,
    _world,
)

NOT_READY = {"reason": "rubric_missing"}


class _TaskHook:
    """A readiness hook that judges each task: the ``unready`` ones are
    closed, and without a task the project is closed while any of them is."""

    def __init__(self, unready):
        self.unready = {str(t) for t in unready}
        self.calls = []

    def __call__(self, db, *, project, user_id, task_id=None):
        self.calls.append(task_id)
        if task_id is None:
            return dict(NOT_READY) if self.unready else None
        return dict(NOT_READY) if str(task_id) in self.unready else None


class _KwargsHook(_TaskHook):
    """The same rule behind ``**kwargs``: it receives ``task_id`` too."""

    def __call__(self, db, *, project, user_id, **kwargs):
        return super().__call__(db, project=project, user_id=user_id, **kwargs)


async def _two_exams(db, project_window="none"):
    """The world with exam A (``closed``, reopened) next to exam B (``open``)."""
    w = await _world(db, project_window)
    w.tasks["closed"].window_start_at, w.tasks["closed"].window_end_at = OPEN
    await db.commit()
    w.exam_a, w.exam_b = w.tasks["closed"], w.tasks["open"]
    return w


async def _refusal(coro):
    try:
        result = await coro
    except HTTPException as exc:
        assert exc.status_code == 403
        return exc.detail["code"]
    return result


async def _listed_ids(client, project_id):
    r = await client.get(f"/api/projects/{project_id}/tasks", params={"page_size": 100})
    assert r.status_code == 200, r.text
    return {t["id"] for t in r.json()["items"]}


async def _data_ids(client, project_id):
    r = await client.get(
        "/api/data/", params={"project_ids": [project_id], "page_size": 100}
    )
    assert r.status_code == 200, r.text
    return {t["id"] for t in r.json()["items"]}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_ready_exam_opens_while_another_exam_of_the_project_is_not_ready(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _two_exams(db)
    hook = _TaskHook([w.exam_a.id])
    with _extended(hook), _as_user(w.annotator):
        # Exam B is ready: its task and its annotations are served.
        r = await async_test_client.get(f"/api/projects/tasks/{w.exam_b.id}")
        assert r.status_code == 200, r.text
        r = await async_test_client.get(
            f"/api/projects/tasks/{w.exam_b.id}/annotations"
        )
        assert r.status_code == 200, r.text
        # Exam A is not: 403 exam_not_ready.
        r = await async_test_client.get(f"/api/projects/tasks/{w.exam_a.id}")
        assert r.status_code == 403 and _code(r) == EXAM_NOT_READY_CODE, r.text
        assert r.json()["detail"]["reason"] == "rubric_missing"
        # The collections serve the ready exams and leave exam A out.
        ready = {w.exam_b.id, w.tasks["inherit"].id}
        assert await _listed_ids(async_test_client, w.project.id) == ready
        assert await _data_ids(async_test_client, w.project.id) == ready
        r = await async_test_client.get(f"/api/projects/{w.project.id}/next")
        assert r.status_code == 200, r.text
        assert r.json()["task"]["id"] == w.exam_b.id
    # The hook was asked for the tasks it judges.
    assert w.exam_a.id in hook.calls and w.exam_b.id in hook.calls

    # Editors read every exam and list every task.
    with _extended(hook), _as_user(w.owner):
        r = await async_test_client.get(f"/api/projects/tasks/{w.exam_a.id}")
        assert r.status_code == 200, r.text
        assert len(await _listed_ids(async_test_client, w.project.id)) == 4


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_guards_judge_each_task(async_test_db):
    db = async_test_db
    w = await _two_exams(db)
    a, b = w.exam_a, w.exam_b
    for hook in (_TaskHook([a.id]), _KwargsHook([a.id])):
        with _extended(hook):
            assert (
                await _refusal(
                    enforce_task_read_window_async(db, w.annotator, w.project, b)
                )
                is None
            )
            assert (
                await _refusal(
                    enforce_task_read_window_async(db, w.annotator, w.project, a)
                )
                == EXAM_NOT_READY_CODE
            )
            assert (
                await db.run_sync(
                    lambda s: enforce_task_read_window(s, w.annotator, w.project, b)
                )
                is None
            )
            # The collection passes while one readable exam is ready ...
            assert (
                await _refusal(
                    enforce_tasks_read_window_async(db, w.annotator, w.project)
                )
                is None
            )
            # ... and exports pass only when every covered exam is.
            assert (
                await _refusal(
                    enforce_tasks_all_readable_async(db, w.annotator, w.project, [b.id])
                )
                is None
            )
            assert (
                await _refusal(
                    enforce_tasks_all_readable_async(
                        db, w.annotator, w.project, [a.id, b.id]
                    )
                )
                == EXAM_NOT_READY_CODE
            )
            assert (
                await _refusal(
                    enforce_tasks_all_readable_async(
                        db, w.annotator, w.project, [b.id, w.tasks["inherit"].id]
                    )
                )
                is None
            )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_no_ready_exam_keeps_the_collection_closed(
    async_test_db, async_test_client
):
    """With every readable exam not ready the collection refuses as before,
    and a caller with an own submission is demoted to it."""
    db = async_test_db
    w = await _two_exams(db)
    readable = [w.exam_a.id, w.exam_b.id, w.tasks["inherit"].id]
    with _extended(_TaskHook(readable)):
        assert (
            await _refusal(enforce_tasks_read_window_async(db, w.annotator, w.project))
            == EXAM_NOT_READY_CODE
        )
        db.add(_annotation(w.exam_a, w.annotator))
        await db.commit()
        assert (
            await _refusal(
                enforce_tasks_read_window_async(
                    db, w.annotator, w.project, allow_attempted=True
                )
            )
            == TIER_ATTEMPTED
        )
        with _as_user(w.annotator):
            assert await _listed_ids(async_test_client, w.project.id) == {w.exam_a.id}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_own_submission_on_a_not_ready_exam_stays_listed(
    async_test_db, async_test_client
):
    db = async_test_db
    w = await _two_exams(db)
    db.add(_annotation(w.exam_a, w.annotator))
    await db.commit()
    with _extended(_TaskHook([w.exam_a.id])), _as_user(w.annotator):
        assert w.exam_a.id in await _listed_ids(async_test_client, w.project.id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_hook_without_task_id_keeps_the_project_rule(async_test_db):
    """A hook that does not take ``task_id`` is never handed it and keeps
    answering for the whole project (it would fail, and count as open, if
    it were)."""
    db = async_test_db
    w = await _two_exams(db)
    hook = _Hook(block=dict(NOT_READY))
    with _extended(hook):
        for task in (w.exam_a, w.exam_b):
            assert (
                await _refusal(
                    enforce_task_read_window_async(db, w.annotator, w.project, task)
                )
                == EXAM_NOT_READY_CODE
            )
        assert (
            await _refusal(enforce_tasks_read_window_async(db, w.annotator, w.project))
            == EXAM_NOT_READY_CODE
        )
        assert await task_window_filter_async(db, w.annotator, w.project) is not None
    assert hook.calls


@pytest.mark.integration
@pytest.mark.asyncio
async def test_projects_without_task_windows_keep_the_project_rule(async_test_db):
    """No task has its own window: readiness stays project-wide, even for a
    hook that judges tasks."""
    db = async_test_db
    w = await _two_exams(db)
    for task in w.tasks.values():
        task.window_mode = task.window_start_at = task.window_end_at = None
    await db.commit()
    hook = _TaskHook([w.exam_a.id])
    with _extended(hook):
        assert (
            await _refusal(
                enforce_task_read_window_async(db, w.annotator, w.project, w.exam_b)
            )
            == EXAM_NOT_READY_CODE
        )
        assert (
            await _refusal(enforce_tasks_read_window_async(db, w.annotator, w.project))
            == EXAM_NOT_READY_CODE
        )
    assert set(hook.calls) == {None}


@pytest.mark.integration
def test_my_tasks_search_does_not_match_an_exam_that_is_not_ready(client, test_db):
    w = _sync_world(test_db, "none", assignment_mode="manual")
    w.tasks["closed"].window_start_at, w.tasks["closed"].window_end_at = OPEN
    for name in ("open", "closed"):
        _assign(test_db, w.tasks[name], w.annotator, w.owner)
    test_db.commit()
    with _extended(_TaskHook([w.tasks["closed"].id])), _as_user(w.annotator):
        assert _my_task_ids(client, w.project.id, search="geheimwort-open") == {
            w.tasks["open"].id
        }
        assert _my_task_ids(client, w.project.id, search="geheimwort-closed") == set()


@pytest.mark.integration
def test_exam_open_block_hands_task_id_only_to_hooks_that_take_it(test_db):
    from tests.integration.test_exam_open_block import _sync_world as _hook_world

    ns = _hook_world(test_db)
    project, student, task = ns["project"], ns["student"], ns["task"]

    task_hook = _TaskHook([task.id])
    with _extended(task_hook):
        assert exam_open_block(test_db, student, project, task_id=task.id) == NOT_READY
        assert exam_open_block(test_db, student, project, task_id="other") is None
        assert exam_open_block(test_db, student, project) == NOT_READY
    assert task_hook.calls == [task.id, "other", None]

    legacy = _Hook(block=dict(NOT_READY))
    with _extended(legacy):
        assert exam_open_block(test_db, student, project, task_id=task.id) == NOT_READY
    assert legacy.calls == [(project.id, student.id)]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_dashboard_counts_only_exams_the_participant_can_open(
    async_test_db, async_test_client
):
    """The personal dashboard counts as open only the tasks the student can
    open: exam A, which the hook keeps closed while exam B is ready, is not
    an open task, as ``GET /api/projects/tasks/{id}`` refuses it."""
    from routers.dashboard import _personal_stats_async

    db = async_test_db
    w = await _two_exams(db)
    # Exam A, exam B and the task that inherits the (absent) project window
    # take answers now; the others do not.
    answerable = [w.exam_a.id, w.exam_b.id, w.tasks["inherit"].id]
    assert (await _personal_stats_async(db, w.annotator))["open_tasks"] == 3

    with _extended(_TaskHook([w.exam_a.id])), _as_user(w.annotator):
        r = await async_test_client.get("/api/dashboard/stats")
        assert r.status_code == 200, r.text
        stats = r.json()
        opens = set()
        for task_id in answerable:
            r = await async_test_client.get(f"/api/projects/tasks/{task_id}")
            assert r.status_code in (200, 403), r.text
            if r.status_code == 200:
                opens.add(task_id)
    assert opens == {w.exam_b.id, w.tasks["inherit"].id}
    assert stats["scope"] == "personal", stats
    assert stats["open_tasks"] == len(opens), stats
    assert stats["open_exams"] == 1, stats

    # Every answerable exam not ready: nothing is open.
    with _extended(_TaskHook(answerable)):
        stats = await _personal_stats_async(db, w.annotator)
    assert stats["open_tasks"] == 0 and stats["open_exams"] == 0, stats
