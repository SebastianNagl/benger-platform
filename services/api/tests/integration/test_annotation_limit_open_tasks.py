"""A task that refuses a submit never appears open to its user.

``persist_submission`` refuses a new submission once a task holds
``project.maximum_annotations`` of them (``MaximumAnnotationsReached``), but
the open-mode queue (the task list with ``exclude_my_annotations`` and
``/next``) still handed such a task to a second student, who filled it in
and only learned at submit time that it would not be accepted. The queues
now leave out every task the user cannot submit to, by the same rule
(``annotation_submission.tasks_closed_to``): a task at its limit on which
the user holds no annotation of their own. A user's own draft annotation
is updated in place, so that task stays open to them.
"""

import uuid

import pytest

from tests.integration.test_tasks_coverage import (
    _annotate,
    _as_user,
    _make_org,
    _make_users,
    _project,
    _tasks,
)
from project_models import Annotation

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _queue(client, project_id):
    r = await client.get(
        f"/api/projects/{project_id}/tasks?exclude_my_annotations=true"
    )
    assert r.status_code == 200, r.text
    listed = {t["id"] for t in r.json()["items"]}
    r = await client.get(f"/api/projects/{project_id}/next")
    assert r.status_code == 200, r.text
    task = r.json().get("task")
    return listed, task["id"] if task else None


async def test_open_queue_leaves_out_a_task_at_its_limit(
    async_test_client, async_test_db
):
    users = await _make_users(async_test_db)
    org = await _make_org(async_test_db, users)
    project = await _project(async_test_db, users[0], org, maximum_annotations=1)
    full, free = await _tasks(async_test_db, project, users[0], count=2)
    await _annotate(async_test_db, project, [full], users[1].id)
    await async_test_db.commit()

    with _as_user(users[2]):
        listed, next_id = await _queue(async_test_client, project.id)
        assert listed == {free.id}
        assert next_id == free.id


async def test_a_full_task_with_the_users_own_draft_stays_open(
    async_test_client, async_test_db
):
    users = await _make_users(async_test_db)
    org = await _make_org(async_test_db, users)
    project = await _project(async_test_db, users[0], org, maximum_annotations=1)
    (task,) = await _tasks(async_test_db, project, users[0], count=1)
    await _annotate(async_test_db, project, [task], users[1].id)
    async_test_db.add(
        Annotation(
            id=str(uuid.uuid4()),
            task_id=task.id,
            project_id=project.id,
            completed_by=users[2].id,
            result=[],
            draft=[{"from_name": "answer"}],
            was_cancelled=False,
        )
    )
    await async_test_db.commit()

    with _as_user(users[2]):
        listed, next_id = await _queue(async_test_client, project.id)
    assert listed == {task.id}
    assert next_id == task.id


async def test_no_limit_keeps_every_task_open(async_test_client, async_test_db):
    users = await _make_users(async_test_db)
    org = await _make_org(async_test_db, users)
    project = await _project(async_test_db, users[0], org, maximum_annotations=0)
    tasks = await _tasks(async_test_db, project, users[0], count=2)
    await _annotate(async_test_db, project, tasks, users[1].id)
    await async_test_db.commit()

    with _as_user(users[2]):
        listed, _next_id = await _queue(async_test_client, project.id)
    assert listed == {t.id for t in tasks}
