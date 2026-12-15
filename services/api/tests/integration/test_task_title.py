"""Task titles through the API, the task list and export/import (core 2.125).

``PATCH /api/projects/{project_id}/tasks/{task_id}`` sets ``tasks.title``
for project editors; the project task list returns, sorts and searches it;
every export format carries it as a top-level task field and the nested and
full imports restore it, while a ``title`` key inside ``data`` stays data.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from export_stream import (
    EXPORT_FLAT_CSV_COLUMNS,
    stream_export_flat_csv,
    stream_export_json,
    stream_export_txt,
)
from import_stream import run_full_project_import, run_nested_import
from main import app
from models import User
from project_models import Project, Task
from routers.projects._export_stream import (
    stream_comprehensive_project_data_json,
    stream_export_ndjson,
)

BASE = "/api/projects"


def _uid() -> str:
    return str(uuid.uuid4())


@contextmanager
def _as_user(db_user):
    au = AuthUser(
        id=db_user.id, username=db_user.username, email=db_user.email, name=db_user.name,
        is_superadmin=db_user.is_superadmin, is_active=True, email_verified=True,
        created_at=getattr(db_user, "created_at", None) or datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: au
    try:
        yield au
    finally:
        app.dependency_overrides.pop(require_user, None)


def _user(*, superadmin=False) -> User:
    return User(
        id=_uid(), username=f"u-{_uid()[:8]}", email=f"{_uid()[:8]}@e.com", name="U",
        is_superadmin=superadmin, is_active=True, email_verified=True,
        created_at=datetime.now(timezone.utc),
    )


async def _seed(db, *, titles=(None,), owner_superadmin=False, **project_kwargs):
    owner = _user(superadmin=owner_superadmin)
    db.add(owner)
    await db.flush()
    project = Project(
        id=_uid(), title="Titles", created_by=owner.id, kind="exam",
        label_config='<View><Text name="text" value="$text"/></View>',
        **project_kwargs,
    )
    db.add(project)
    await db.flush()
    tasks = []
    for n, title in enumerate(titles, start=1):
        task = Task(
            id=_uid(), project_id=project.id, data={"text": f"Sachverhalt {n}"},
            inner_id=n, title=title,
        )
        db.add(task)
        tasks.append(task)
    await db.flush()
    await db.commit()
    return owner, project, tasks


async def _title(db, task_id):
    # A column select reads the row, not the identity map.
    return (await db.execute(select(Task.title).where(Task.id == task_id))).scalar_one()


@pytest.mark.integration
class TestPatchTitle:
    @pytest.mark.asyncio
    async def test_editor_sets_a_normalized_title(self, async_test_client, async_test_db):
        owner, project, (task,) = await _seed(async_test_db)

        with _as_user(owner):
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{task.id}",
                json={"title": "  Klausur\n Sachenrecht "},
            )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["title"] == "Klausur Sachenrecht"
        assert body["inner_id"] == 1
        assert await _title(async_test_db, task.id) == "Klausur Sachenrecht"

    @pytest.mark.asyncio
    async def test_blank_or_null_removes_it(self, async_test_client, async_test_db):
        owner, project, (first, second) = await _seed(async_test_db, titles=("A", "B"))

        with _as_user(owner):
            blank = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{first.id}", json={"title": "   "}
            )
            null = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{second.id}", json={"title": None}
            )
        assert blank.status_code == null.status_code == 200
        assert await _title(async_test_db, first.id) is None
        assert await _title(async_test_db, second.id) is None

    @pytest.mark.asyncio
    async def test_an_empty_body_changes_nothing(self, async_test_client, async_test_db):
        owner, project, (task,) = await _seed(async_test_db, titles=("Bleibt",))

        with _as_user(owner):
            r = await async_test_client.patch(f"{BASE}/{project.id}/tasks/{task.id}", json={})
        assert r.status_code == 200, r.text
        assert r.json()["title"] == "Bleibt"

    @pytest.mark.asyncio
    async def test_the_edit_leaves_data_and_meta_alone(self, async_test_client, async_test_db):
        owner, project, (task,) = await _seed(async_test_db)

        with _as_user(owner):
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{task.id}", json={"title": "Klausur 1"}
            )
        assert r.status_code == 200, r.text
        row = (
            await async_test_db.execute(
                select(Task.data, Task.meta, Task.updated_by).where(Task.id == task.id)
            )
        ).one()
        assert row.data == {"text": "Sachverhalt 1"}
        assert row.meta is None
        assert row.updated_by == owner.id

    @pytest.mark.asyncio
    async def test_too_long_is_refused(self, async_test_client, async_test_db):
        owner, project, (task,) = await _seed(async_test_db)

        with _as_user(owner):
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{task.id}", json={"title": "x" * 201}
            )
        assert r.status_code == 422
        assert await _title(async_test_db, task.id) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{"title": 5}, {"title": "A", "data": {"x": 1}}])
    async def test_bad_bodies_are_refused(self, async_test_client, async_test_db, body):
        owner, project, (task,) = await _seed(async_test_db)

        with _as_user(owner):
            r = await async_test_client.patch(f"{BASE}/{project.id}/tasks/{task.id}", json=body)
        assert r.status_code == 422
        assert await _title(async_test_db, task.id) is None

    @pytest.mark.asyncio
    async def test_a_task_of_another_project_is_not_found(
        self, async_test_client, async_test_db
    ):
        owner, project, _ = await _seed(async_test_db)
        _, _, (foreign,) = await _seed(async_test_db)

        with _as_user(owner):
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{foreign.id}", json={"title": "Nope"}
            )
        assert r.status_code == 404
        assert await _title(async_test_db, foreign.id) is None

    @pytest.mark.asyncio
    async def test_a_public_visitor_cannot_set_it(self, async_test_client, async_test_db):
        _, project, (task,) = await _seed(
            async_test_db, is_public=True, public_role="CONTRIBUTOR"
        )
        visitor = _user()
        async_test_db.add(visitor)
        await async_test_db.commit()

        with _as_user(visitor):
            listed = await async_test_client.get(f"{BASE}/{project.id}/tasks")
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{task.id}", json={"title": "Nope"}
            )
        assert listed.status_code == 200, listed.text
        assert r.status_code == 403
        assert await _title(async_test_db, task.id) is None

    @pytest.mark.asyncio
    async def test_an_outsider_cannot_set_it(self, async_test_client, async_test_db):
        _, project, (task,) = await _seed(async_test_db, is_private=True)
        outsider = _user()
        async_test_db.add(outsider)
        await async_test_db.commit()

        with _as_user(outsider):
            r = await async_test_client.patch(
                f"{BASE}/{project.id}/tasks/{task.id}", json={"title": "Nope"}
            )
        assert r.status_code in (403, 404)
        assert await _title(async_test_db, task.id) is None


@pytest.mark.integration
class TestTaskListing:
    @pytest.mark.asyncio
    async def test_list_and_single_task_carry_the_title(
        self, async_test_client, async_test_db
    ):
        owner, project, (titled, untitled) = await _seed(
            async_test_db, titles=("Klausur Sachenrecht", None)
        )

        with _as_user(owner):
            listed = await async_test_client.get(f"{BASE}/{project.id}/tasks")
            single = await async_test_client.get(f"{BASE}/tasks/{titled.id}")
        assert listed.status_code == 200, listed.text
        assert {t["id"]: t["title"] for t in listed.json()["items"]} == {
            titled.id: "Klausur Sachenrecht",
            untitled.id: None,
        }
        assert single.status_code == 200, single.text
        assert single.json()["title"] == "Klausur Sachenrecht"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "order, expected",
        [("asc", ["Alpha", "Beta", None, None]), ("desc", ["Beta", "Alpha", None, None])],
    )
    async def test_sorts_by_title_untitled_last(
        self, async_test_client, async_test_db, order, expected
    ):
        owner, project, _ = await _seed(async_test_db, titles=(None, "Beta", None, "Alpha"))

        with _as_user(owner):
            r = await async_test_client.get(
                f"{BASE}/{project.id}/tasks", params={"sort_by": "title", "sort_order": order}
            )
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert [t["title"] for t in items] == expected
        # Untitled tasks keep their numbered order.
        assert [t["inner_id"] for t in items if t["title"] is None] == [1, 3]

    @pytest.mark.asyncio
    async def test_search_finds_the_title(self, async_test_client, async_test_db):
        owner, project, (titled, _) = await _seed(
            async_test_db, titles=("Klausur Sachenrecht", None)
        )

        with _as_user(owner):
            r = await async_test_client.get(
                f"{BASE}/{project.id}/tasks", params={"search": "sachenrecht"}
            )
        assert r.status_code == 200, r.text
        assert [t["id"] for t in r.json()["items"]] == [titled.id]


# ---------------------------------------------------------------------------
# Export and import (sync session)
# ---------------------------------------------------------------------------


@pytest.fixture
def exam(test_db):
    owner = _user(superadmin=True)
    test_db.add(owner)
    test_db.flush()
    project = Project(
        id=_uid(), title=f"Exam {_uid()[:8]}", created_by=owner.id, kind="exam",
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    test_db.add(project)
    test_db.flush()
    for n, title in enumerate(("Klausur Sachenrecht", None), start=1):
        test_db.add(
            Task(
                id=_uid(), project_id=project.id, inner_id=n, title=title,
                # A dataset's own "title" field is data, never the task title.
                data={"text": f"Sachverhalt {n}", "title": f"data title {n}"},
            )
        )
    test_db.commit()
    return {"owner": owner, "project": project}


def _titles_by_text(db, project_id):
    return {
        t.data["text"]: (t.title, t.data.get("title"))
        for t in db.query(Task).filter(Task.project_id == project_id)
    }


EXPECTED = {
    "Sachverhalt 1": ("Klausur Sachenrecht", "data title 1"),
    "Sachverhalt 2": (None, "data title 2"),
}


@pytest.mark.integration
class TestExportImport:
    def test_json_export_carries_the_title_beside_data(self, test_db, exam):
        body = json.loads(
            "".join(stream_export_json(test_db, exam["project"].id, None, {}))
        )
        assert {t["data"]["text"]: t["title"] for t in body["tasks"]} == {
            "Sachverhalt 1": "Klausur Sachenrecht",
            "Sachverhalt 2": None,
        }

    def test_nested_import_restores_the_title(self, test_db, exam):
        exported = json.loads(
            "".join(stream_export_json(test_db, exam["project"].id, None, {}))
        )
        target = Project(
            id=_uid(), title="Target", created_by=exam["owner"].id, kind="exam",
            label_config=exam["project"].label_config,
        )
        test_db.add(target)
        test_db.commit()

        run_nested_import(
            test_db, target.id,
            io.BytesIO(json.dumps({"data": exported["tasks"]}).encode("utf-8")),
            exam["owner"].id,
        )
        assert _titles_by_text(test_db, target.id) == EXPECTED

    def test_nested_import_tolerates_a_bad_title(self, test_db, exam):
        target = exam["project"]
        items = [
            {"data": {"text": "long"}, "title": "y" * 300},
            {"data": {"text": "number"}, "title": 7},
            {"text": "flat", "title": "stays data"},
        ]
        run_nested_import(
            test_db, target.id,
            io.BytesIO(json.dumps({"data": items}).encode("utf-8")),
            exam["owner"].id,
        )
        rows = {
            t.data["text"]: (t.title, t.data.get("title"))
            for t in test_db.query(Task).filter(
                Task.project_id == target.id, Task.data["text"].as_string().in_(
                    ["long", "number", "flat"]
                )
            )
        }
        assert rows == {
            "long": ("y" * 200, None),
            "number": (None, None),
            "flat": (None, "stays data"),
        }

    @pytest.mark.parametrize("fmt", ["comprehensive", "ndjson"])
    def test_full_export_import_round_trip(self, test_db, exam, fmt):
        gen = stream_export_ndjson if fmt == "ndjson" else stream_comprehensive_project_data_json
        text = "".join(gen(test_db, exam["project"].id))
        result = run_full_project_import(
            test_db, io.BytesIO(text.encode("utf-8")), exam["owner"].id
        )
        assert _titles_by_text(test_db, result["project_id"]) == EXPECTED

    def test_flat_csv_has_a_title_column_last(self, test_db, exam):
        assert EXPORT_FLAT_CSV_COLUMNS[-1] == "task_title"
        rows = list(
            csv.DictReader(io.StringIO("".join(stream_export_flat_csv(test_db, exam["project"].id, ","))))
        )
        assert {json.loads(r["task_data"])["text"]: r["task_title"] for r in rows} == {
            "Sachverhalt 1": "Klausur Sachenrecht",
            "Sachverhalt 2": "",
        }

    def test_txt_names_the_titled_task(self, test_db, exam):
        text = "".join(stream_export_txt(test_db, exam["project"].id, "Exam", ""))
        assert text.count("Title: ") == 1
        assert "Title: Klausur Sachenrecht" in text
