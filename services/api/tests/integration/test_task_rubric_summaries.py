"""Every grading sheet of a task on the data surfaces.

``task.data["bewertungsbogen"]`` mirrors only the ACTIVE sheet (a prompt
variable). A task can carry more sheets, for example the candidate a second
grading method grades with on its own generator's sheet, so the lists that
show a task's data show every sheet that is not archived
(``task_rubric_summaries``):

- ``GET /api/projects/{id}/tasks`` (the project data table) lists them per
  task under ``rubrics`` for readers of every task's content, active first,
  with role, check state and the generator model's display name; a blinded
  annotator gets no ``rubrics`` key;
- the flat CSV/TSV export carries them in its ``task_rubrics`` column.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import LLMModel, Organization, OrganizationMembership, User
from project_models import Project, ProjectOrganization, Task, TaskRubric

LABEL_CONFIG = (
    '<View><Text name="sachverhalt" value="$sachverhalt"/>'
    '<TextArea name="loesung" toName="sachverhalt"/></View>'
)
MODEL_A = "test-sheet-model-a"
MODEL_B = "custom-00000000-0000-4000-8000-0000000000b2"


def _uid() -> str:
    return str(uuid.uuid4())


@contextmanager
def _as_user(db_user: User):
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


def _seed(db):
    """An org exam with a contributor (owner) and an annotator, two tasks:
    the first with an active sheet, a checked candidate of another model
    and an archived sheet, the second without a sheet. Returns the rows.
    ``db`` is a sync or async session (only ``add`` is used)."""
    now = datetime.now(timezone.utc)
    owner = User(
        id=_uid(), username=f"owner-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Owner", is_superadmin=False, is_active=True, email_verified=True,
        created_at=now,
    )
    annotator = User(
        id=_uid(), username=f"annot-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Annotator", is_superadmin=False, is_active=True, email_verified=True,
        created_at=now,
    )
    slug = f"ts-org-{uuid.uuid4().hex[:8]}"
    org = Organization(id=_uid(), name=slug, display_name=slug, slug=slug)
    project = Project(
        id=_uid(), title="Probeklausur", created_by=owner.id, is_private=False,
        kind="exam", label_config=LABEL_CONFIG,
    )
    first = Task(
        id=_uid(), project_id=project.id, inner_id=1,
        data={"sachverhalt": "S", "musterloesung": "M", "bewertungsbogen": "BOGEN A"},
    )
    second = Task(id=_uid(), project_id=project.id, inner_id=2, data={"sachverhalt": "S2"})
    models = [
        LLMModel(
            id=MODEL_A, name="Service - Model A", provider="openai", model_type="chat",
            capabilities=["text_generation"], is_official=True,
        ),
        # An organization's own endpoint: its id says nothing to a reader.
        LLMModel(
            id=MODEL_B, name="Service - Model B", provider="custom", model_type="chat",
            capabilities=["text_generation"], is_private=True, created_by=owner.id,
            base_url="https://llm.example.test/v1", endpoint_model_name="model-b",
        ),
    ]

    def _sheet(status, model, *, review_state=None, age=0, title="Bogen"):
        return TaskRubric(
            id=_uid(), task_id=first.id, project_id=project.id, title=title,
            criteria={"s01": {"name": "S", "rubric": "r", "max_score": 100}},
            total_points=100.0, source="llm", generator_model_id=model, status=status,
            review_state=review_state, created_at=now - timedelta(minutes=age),
        )

    active = _sheet("active", MODEL_A, review_state="confirmed", age=30, title="Bogen A")
    candidate = _sheet("candidate", MODEL_B, review_state="confirmed", age=10, title="Bogen B")
    archived = _sheet("archived", MODEL_A, age=60, title="Alt")
    return {
        "owner": owner, "annotator": annotator, "org": org, "project": project,
        "first": first, "second": second, "models": models,
        "active": active, "candidate": candidate, "archived": archived,
        "rows": [
            owner, annotator, org,
            OrganizationMembership(
                id=_uid(), user_id=owner.id, organization_id=org.id,
                role="CONTRIBUTOR", is_active=True,
            ),
            OrganizationMembership(
                id=_uid(), user_id=annotator.id, organization_id=org.id,
                role="ANNOTATOR", is_active=True,
            ),
            *models, project,
            ProjectOrganization(
                id=_uid(), project_id=project.id, organization_id=org.id,
                assigned_by=owner.id,
            ),
            first, second, active, candidate, archived,
        ],
    }


def _expected(w):
    return [
        {
            "id": w["active"].id, "title": "Bogen A", "status": "active",
            "review_state": "confirmed", "source": "llm", "generator_model_id": MODEL_A,
            "generator_model_name": "Service - Model A", "total_points": 100.0,
        },
        {
            "id": w["candidate"].id, "title": "Bogen B", "status": "candidate",
            "review_state": "confirmed", "source": "llm", "generator_model_id": MODEL_B,
            "generator_model_name": "Service - Model B", "total_points": 100.0,
        },
    ]


@pytest_asyncio.fixture
async def world(async_test_db):
    w = _seed(async_test_db)
    for row in w["rows"]:
        async_test_db.add(row)
        await async_test_db.flush()
    await async_test_db.commit()
    return w


class TestTaskList:
    @pytest.mark.asyncio
    async def test_the_editor_sees_every_sheet_that_is_not_archived(
        self, async_test_client, world
    ):
        with _as_user(world["owner"]):
            resp = await async_test_client.get(f"/api/projects/{world['project'].id}/tasks")
        assert resp.status_code == 200, resp.text
        rows = {row["id"]: row for row in resp.json()["items"]}
        assert rows[world["first"].id]["rubrics"] == _expected(world)
        assert rows[world["second"].id]["rubrics"] == []
        # The prompt variable stays what it is: the active sheet's mirror.
        assert rows[world["first"].id]["data"]["bewertungsbogen"] == "BOGEN A"

    @pytest.mark.asyncio
    async def test_a_blinded_annotator_gets_no_sheets(self, async_test_client, world):
        with _as_user(world["annotator"]):
            resp = await async_test_client.get(f"/api/projects/{world['project'].id}/tasks")
        assert resp.status_code == 200, resp.text
        for row in resp.json()["items"]:
            assert "rubrics" not in row


class TestFlatExport:
    @pytest.mark.parametrize("fmt, delimiter", [("csv", ","), ("tsv", "\t")])
    def test_the_sheets_column(self, test_db, fmt, delimiter):
        from export_stream import select_export_generator

        w = _seed(test_db)
        for row in w["rows"]:
            test_db.add(row)
            test_db.flush()
        test_db.commit()

        body = "".join(select_export_generator(test_db, w["project"], fmt))

        rows = list(csv.reader(io.StringIO(body), delimiter=delimiter))
        header = rows[0]
        assert "task_rubrics" in header
        column = header.index("task_rubrics")
        by_task = {row[0]: row[column] for row in rows[1:]}
        assert json.loads(by_task[w["first"].id]) == _expected(w)
        assert by_task[w["second"].id] == ""
