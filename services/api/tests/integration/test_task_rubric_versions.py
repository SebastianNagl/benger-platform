"""The content history of grading sheets (``task_rubric_versions``).

A deferred constraint trigger on ``task_rubrics`` records the committed
state of a sheet at commit. The test session never commits its outer
transaction, so :func:`_commit` stands in for the commit: ``SET CONSTRAINTS
... IMMEDIATE`` runs the queued trigger events at that point, exactly as a
commit would, and switches the trigger back to deferred for what follows.

Covered: one version per transaction of the committed state (insert plus
activation, change and change back), no version for writes outside the
content columns, the changed fields, the person behind a change (the
transaction setting the service sets, else the creator or the checker, never
an id that is no user), the deployment, clone lineages through the service
and the platform route, and what deleting a sheet or a task does to them.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from models import User
from project_models import Project, Task, TaskRubric, TaskRubricVersion
from task_rubric_service import (
    activate_task_rubric,
    archive_task_rubric,
    create_task_rubric,
    edit_task_rubric,
    set_rubric_actor,
)
from tests.integration.test_task_rubrics_router import _as_user, _seed_grading, _structure


async def _commit(db) -> None:
    """What a commit does to the version trigger: run its queued events."""
    await db.flush()
    await db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record IMMEDIATE"))
    await db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record DEFERRED"))


async def _user(db, name="Sheet Author") -> User:
    user = User(
        id=str(uuid.uuid4()),
        username=f"trv-{uuid.uuid4().hex[:8]}",
        email=f"trv-{uuid.uuid4().hex[:8]}@example.com",
        name=name,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.flush()
    return user


async def _project_and_task(db, owner):
    project = Project(
        id=str(uuid.uuid4()), title="Versionen", created_by=owner.id, is_private=True,
        kind="exam", origin="student",
    )
    db.add(project)
    await db.flush()
    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"sachverhalt": "S"}, inner_id=1)
    db.add(task)
    await db.flush()
    return project, task


def _sheet(project, task, **fields) -> TaskRubric:
    values = dict(
        id=str(uuid.uuid4()),
        task_id=task.id,
        project_id=project.id,
        title="Bogen",
        criteria={"s01": {"name": "A", "rubric": "r", "max_score": 10}},
        total_points=10.0,
        source="llm",
        status="candidate",
        generation_metadata={"full_document": "..."},
    )
    values.update(fields)
    return TaskRubric(**values)


async def _versions(db, rubric_id):
    rows = await db.execute(
        select(TaskRubricVersion)
        .where(TaskRubricVersion.rubric_id == rubric_id)
        .order_by(TaskRubricVersion.version)
    )
    return rows.scalars().all()


class TestOneVersionPerCommit:
    async def test_insert_then_activate_records_only_the_committed_state(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, created_by=owner.id)
        async_test_db.add(sheet)
        await async_test_db.flush()
        sheet.status = "active"
        await _commit(async_test_db)

        [version] = await _versions(async_test_db, sheet.id)
        assert version.version == 1
        assert version.change == "created"
        assert version.changed_fields is None
        assert version.status == "active"
        assert version.task_id == task.id and version.project_id == project.id
        assert version.lineage_root_id == sheet.id and version.cloned_from is None
        assert version.criteria == sheet.criteria and version.total_points == 10.0
        assert version.source == "llm"
        assert version.actor_id == owner.id and version.actor_source == "created_by"

    async def test_a_change_undone_in_the_same_transaction_records_nothing(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        sheet.review_state = "confirmed"
        await async_test_db.flush()
        sheet.review_state = None
        await _commit(async_test_db)

        assert [v.version for v in await _versions(async_test_db, sheet.id)] == [1]

    async def test_metadata_and_provenance_writes_record_nothing(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        sheet.generation_metadata = {"full_document": "...", "superseded_by": "x"}
        sheet.generator_model_id = "another-model"
        sheet.prompt_version = "p2"
        await _commit(async_test_db)
        # Assigning the same value is an UPDATE of the column, not a change.
        await async_test_db.execute(
            text("UPDATE task_rubrics SET title = title, status = status WHERE id = :id"),
            {"id": sheet.id},
        )
        await _commit(async_test_db)

        assert [v.version for v in await _versions(async_test_db, sheet.id)] == [1]

    async def test_each_commit_with_a_content_change_adds_a_version(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        sheet.criteria = {"s01": {"name": "A", "rubric": "r", "max_score": 12}}
        sheet.total_points = 12.0
        sheet.source = "llm_edited"
        await _commit(async_test_db)
        sheet.grade_scale = {"unit": "BE"}
        sheet.title = "Bogen 2"
        await _commit(async_test_db)

        versions = await _versions(async_test_db, sheet.id)
        assert [(v.version, v.change) for v in versions] == [
            (1, "created"), (2, "updated"), (3, "updated"),
        ]
        assert versions[1].changed_fields == ["criteria", "total_points", "source"]
        assert versions[1].total_points == 12.0 and versions[0].total_points == 10.0
        assert versions[2].changed_fields == ["title", "grade_scale"]
        assert versions[2].grade_scale == {"unit": "BE"}
        assert {v.lineage_root_id for v in versions} == {sheet.id}
        # No person named and no check changed: nobody is inferred.
        assert versions[1].actor_id is None and versions[1].actor_source is None

    async def test_raw_sql_writers_are_recorded_too(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        rubric_id = str(uuid.uuid4())
        await async_test_db.execute(
            text(
                "INSERT INTO task_rubrics (id, task_id, project_id, criteria, total_points, "
                "source, status) VALUES (:id, :t, :p, '{}'::jsonb, 5, 'human', 'candidate')"
            ),
            {"id": rubric_id, "t": task.id, "p": project.id},
        )
        await async_test_db.execute(
            text("UPDATE task_rubrics SET status = 'archived' WHERE id = :id"), {"id": rubric_id}
        )
        await _commit(async_test_db)
        [version] = await _versions(async_test_db, rubric_id)
        assert version.status == "archived" and version.source == "human"


class TestActor:
    async def test_the_transaction_setting_names_the_person(self, async_test_db):
        owner = await _user(async_test_db)
        editor = await _user(async_test_db, "Editor")
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, created_by=owner.id)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        await set_rubric_actor(async_test_db, editor.id)
        sheet.title = "Neu"
        await _commit(async_test_db)

        latest = (await _versions(async_test_db, sheet.id))[-1]
        assert latest.actor_id == editor.id and latest.actor_source == "session"

    async def test_none_keeps_the_setting(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        await set_rubric_actor(async_test_db, owner.id)
        await set_rubric_actor(async_test_db, None)
        setting = await async_test_db.execute(
            text("SELECT current_setting('benger.actor_id', true)")
        )
        assert setting.scalar_one() == owner.id

    async def test_a_changed_check_without_a_setting_names_the_checker(self, async_test_db):
        owner = await _user(async_test_db)
        checker = await _user(async_test_db, "Checker")
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, created_by=owner.id)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        sheet.review_state = "confirmed"
        sheet.reviewed_by = checker.id
        sheet.reviewed_at = datetime.now(timezone.utc)
        await _commit(async_test_db)

        latest = (await _versions(async_test_db, sheet.id))[-1]
        assert latest.changed_fields == ["review_state", "reviewed_at", "reviewed_by"]
        assert latest.review_state == "confirmed" and latest.reviewed_by == checker.id
        assert latest.actor_id == checker.id and latest.actor_source == "reviewed_by"

    async def test_an_id_that_is_no_user_is_not_stored(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        await set_rubric_actor(async_test_db, "no-such-user")
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        [version] = await _versions(async_test_db, sheet.id)
        assert version.actor_id is None and version.actor_source is None

    async def test_the_deployment_comes_from_the_session_setting(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        await async_test_db.execute(
            text("SELECT set_config('benger.app_version', 'v2026.12.15-aaa-bbb', true)")
        )
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        [version] = await _versions(async_test_db, sheet.id)
        assert version.app_version == "v2026.12.15-aaa-bbb"


class TestServiceAndRoutes:
    async def test_service_writes_carry_their_actor(self, async_test_db):
        owner = await _user(async_test_db)
        editor = await _user(async_test_db, "Editor")
        project, task = await _project_and_task(async_test_db, owner)

        sheet = await create_task_rubric(
            async_test_db, task=task, project_id=project.id, actor_id=owner.id,
            structure=_structure(), grade_scale=None, title="Eigener Bogen",
        )
        await _commit(async_test_db)
        await activate_task_rubric(async_test_db, sheet, task, actor_id=editor.id)
        await _commit(async_test_db)
        await archive_task_rubric(async_test_db, sheet, task, actor_id=owner.id)
        await _commit(async_test_db)

        versions = await _versions(async_test_db, sheet.id)
        assert [(v.status, v.actor_id, v.actor_source) for v in versions] == [
            ("candidate", owner.id, "session"),
            ("active", editor.id, "session"),
            ("archived", owner.id, "session"),
        ]
        assert versions[0].structure == sheet.structure
        assert versions[0].source == "human"

    async def test_an_edit_clone_continues_the_lineage(self, async_test_db):
        owner = await _user(async_test_db)
        editor = await _user(async_test_db, "Editor")
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, status="active", created_by=owner.id)
        async_test_db.add(sheet)
        await async_test_db.flush()
        await _seed_grading(async_test_db, project, task, sheet, owner)
        await _commit(async_test_db)

        clone = await edit_task_rubric(
            async_test_db, sheet, task, structure=_structure(), actor_id=editor.id
        )
        await _commit(async_test_db)
        assert clone.id != sheet.id

        old_versions = await _versions(async_test_db, sheet.id)
        assert [(v.version, v.status) for v in old_versions] == [(1, "active"), (2, "archived")]
        assert old_versions[1].changed_fields == ["status"]
        assert old_versions[1].actor_id == editor.id
        # The clone was inserted as a candidate and promoted in the same
        # transaction: one version, active.
        [clone_version] = await _versions(async_test_db, clone.id)
        assert clone_version.status == "active" and clone_version.source == "llm_edited"
        assert clone_version.change == "created"
        assert clone_version.cloned_from == sheet.id
        assert clone_version.lineage_root_id == sheet.id
        assert clone_version.structure == clone.structure
        assert clone_version.actor_id == editor.id and clone_version.actor_source == "session"

        # A clone of the clone still belongs to the first sheet's lineage.
        await _seed_grading(async_test_db, project, task, clone, owner)
        changed = _structure()
        changed["nodes"][1]["max_score"] = 60
        second = await edit_task_rubric(
            async_test_db, clone, task, structure=changed, actor_id=editor.id
        )
        await _commit(async_test_db)
        [second_version] = await _versions(async_test_db, second.id)
        assert second_version.cloned_from == clone.id
        assert second_version.lineage_root_id == sheet.id

    async def test_the_platform_edit_route_records_the_signed_in_editor(
        self, async_test_client, async_test_db
    ):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, created_by=None)
        async_test_db.add(sheet)
        await _commit(async_test_db)
        await async_test_db.commit()

        with _as_user(owner):
            response = await async_test_client.put(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}",
                json={"structure": _structure()},
            )
        assert response.status_code == 200, response.text
        await _commit(async_test_db)

        versions = await _versions(async_test_db, sheet.id)
        assert [v.version for v in versions] == [1, 2]
        assert versions[0].actor_id is None  # created by nobody known
        assert versions[1].actor_id == owner.id and versions[1].actor_source == "session"
        assert "structure" in versions[1].changed_fields
        assert versions[1].source == "llm_edited"


class TestDeletes:
    async def test_a_deleted_sheet_keeps_its_history_and_a_deleted_task_takes_it(
        self, async_test_db
    ):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await _commit(async_test_db)

        await async_test_db.execute(
            text("DELETE FROM task_rubrics WHERE id = :id"), {"id": sheet.id}
        )
        async_test_db.expunge(sheet)
        await _commit(async_test_db)
        assert [v.version for v in await _versions(async_test_db, sheet.id)] == [1]

        await async_test_db.execute(text("DELETE FROM tasks WHERE id = :id"), {"id": task.id})
        async_test_db.expunge(task)
        assert await _versions(async_test_db, sheet.id) == []

    async def test_a_sheet_deleted_before_commit_records_nothing(self, async_test_db):
        owner = await _user(async_test_db)
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await async_test_db.flush()
        await async_test_db.delete(sheet)
        await _commit(async_test_db)
        assert await _versions(async_test_db, sheet.id) == []

    async def test_a_deleted_person_leaves_the_version(self, async_test_db):
        owner = await _user(async_test_db)
        checker = await _user(async_test_db, "Checker")
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task, reviewed_by=checker.id, review_state="confirmed")
        async_test_db.add(sheet)
        await set_rubric_actor(async_test_db, checker.id)
        await _commit(async_test_db)

        await async_test_db.execute(text("DELETE FROM users WHERE id = :id"), {"id": checker.id})
        async_test_db.expunge(checker)
        # The sheet's reviewed_by was emptied by the same delete, and so was
        # the version's: no difference, so the commit records nothing new.
        await _commit(async_test_db)
        [version] = await _versions(async_test_db, sheet.id)
        assert version.actor_id is None and version.reviewed_by is None
        assert version.review_state == "confirmed"


class TestAppendOnly:
    async def test_a_version_cannot_be_rewritten(self, async_test_db):
        owner = await _user(async_test_db)
        other = await _user(async_test_db, "Other")
        project, task = await _project_and_task(async_test_db, owner)
        sheet = _sheet(project, task)
        async_test_db.add(sheet)
        await set_rubric_actor(async_test_db, owner.id)
        await _commit(async_test_db)
        [version] = await _versions(async_test_db, sheet.id)

        for statement in (
            "UPDATE task_rubric_versions SET title = 'anders' WHERE id = :id",
            "UPDATE task_rubric_versions SET version = 7 WHERE id = :id",
            "UPDATE task_rubric_versions SET actor_id = :other WHERE id = :id",
        ):
            savepoint = await async_test_db.begin_nested()
            with pytest.raises(DBAPIError, match="append-only"):
                await async_test_db.execute(
                    text(statement), {"id": version.id, "other": other.id}
                )
            await savepoint.rollback()

        await async_test_db.execute(
            text("UPDATE task_rubric_versions SET actor_id = NULL WHERE id = :id"),
            {"id": version.id},
        )


class TestConnectionSetting:
    def test_a_connection_made_with_the_options_carries_the_version(self, monkeypatch):
        """The api and worker engines append ``postgres_options()`` to their
        startup options; a connection made that way has the setting the
        trigger reads, for every transaction."""
        import os

        from sqlalchemy import create_engine

        from app_version import ENV_VAR, postgres_options

        monkeypatch.setenv(ENV_VAR, "v2026.12.15-abc1234-def5678")
        engine = create_engine(
            os.environ["DATABASE_URL"],
            connect_args={"options": "-c statement_timeout=15000" + postgres_options()},
        )
        try:
            with engine.connect() as conn:
                for _ in range(2):
                    with conn.begin():
                        value = conn.execute(
                            text("SELECT current_setting('benger.app_version', true)")
                        ).scalar_one()
                        assert value == "v2026.12.15-abc1234-def5678"
        finally:
            engine.dispose()
