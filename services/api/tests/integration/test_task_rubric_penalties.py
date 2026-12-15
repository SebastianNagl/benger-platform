"""Penalty lines on grading sheets (``task_rubrics.penalties``) end to end.

Through the platform routes and the shared service, against PostgreSQL:
creating and editing a sheet with penalty lines (validated, stored in their
normal form, refused with 422 when they break the contract), lines anchored
to a step of the outline (the anchor following its step through outline
edits by the step's title, an edit that removes the step refused), a
penalty edit
on a sheet that already graded answers making a clone, the clone of any
other edit keeping the penalties, the version history recording penalty
changes, what a participant sees of the lines, and project export and
import carrying them.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text

from project_models import TaskRubric, TaskRubricVersion
from serializers import serialize_task_rubric
from task_rubric_service import (
    RubricValidationError,
    create_task_rubric,
    edit_task_rubric,
)
from tests.integration.test_task_rubrics_router import (
    TestReadAccessForPlainMembers,
    _as_user,
    _make_project,
    _make_task,
    _make_user,
    _reload_rubric,
    _seed_grading,
    _seed_rubric,
    _structure,
    _submit,
)

PENALTIES = {
    "version": 1,
    "lines": [
        {
            "text": "Verstoß gegen das Trennungs- und Abstraktionsprinzip",
            "knockout": True,
            "boundary": "Nicht bei bloß sprachlicher Ungenauigkeit",
            "hints": ["Eigentum geht mit dem Kaufvertrag über"],
            "anchor": None,
        },
        {"text": "Grobe Mängel im Gutachtenstil", "points": 5, "mode": "up_to"},
    ],
}

STORED = {
    "version": 1,
    "lines": [
        {
            "key": "p1",
            "text": "Verstoß gegen das Trennungs- und Abstraktionsprinzip",
            "points": 0,
            "mode": "fixed",
            "knockout": True,
            "boundary": "Nicht bei bloß sprachlicher Ungenauigkeit",
            "hints": ["Eigentum geht mit dem Kaufvertrag über"],
            "anchor": None,
        },
        {
            "key": "p2",
            "text": "Grobe Mängel im Gutachtenstil",
            "points": 5,
            "mode": "up_to",
            "knockout": False,
            "boundary": None,
            "hints": [],
            "anchor": None,
        },
    ],
}


async def _commit(db) -> None:
    """What a commit does to the version trigger: run its queued events."""
    await db.flush()
    await db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record IMMEDIATE"))
    await db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record DEFERRED"))


async def _world(db):
    owner = await _make_user(db)
    project = await _make_project(db, owner)
    task = await _make_task(db, project)
    return owner, project, task


class TestRoutes:
    @pytest.mark.asyncio
    async def test_create_stores_the_lines_in_their_normal_form(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics",
                json={
                    "task_id": task.id,
                    "structure": _structure(),
                    "penalties": PENALTIES,
                },
            )
        assert resp.status_code == 201, resp.text
        assert resp.json()["penalties"] == STORED
        row = await _reload_rubric(async_test_db, resp.json()["id"])
        assert row.penalties == STORED

    @pytest.mark.asyncio
    async def test_a_sheet_without_penalties_stores_none(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        await async_test_db.commit()
        with _as_user(owner):
            for body in (
                {},
                {"penalties": None},
                {"penalties": {"version": 1, "lines": []}},
            ):
                resp = await async_test_client.post(
                    f"/api/projects/{project.id}/task-rubrics",
                    json={"task_id": task.id, "structure": _structure(), **body},
                )
                assert resp.status_code == 201, resp.text
                assert resp.json()["penalties"] is None

    @pytest.mark.asyncio
    async def test_invalid_lines_are_refused_and_nothing_is_stored(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        await async_test_db.commit()
        bad = {
            "version": 1,
            "lines": [{"text": "Weder Abzug noch Knockout", "points": 0}],
        }
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics",
                json={"task_id": task.id, "structure": _structure(), "penalties": bad},
            )
        assert resp.status_code == 422, resp.text
        assert "must deduct points or be a cardinal error" in resp.json()["detail"]
        rows = (
            (
                await async_test_db.execute(
                    select(TaskRubric).where(TaskRubric.task_id == task.id)
                )
            )
            .scalars()
            .all()
        )
        assert rows == []

    @pytest.mark.asyncio
    async def test_edit_in_place_adds_changes_and_clears_the_lines(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        sheet = await create_task_rubric(
            async_test_db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="llm",
        )
        await async_test_db.commit()
        path = f"/api/projects/{project.id}/task-rubrics/{sheet.id}"
        with _as_user(owner):
            added = await async_test_client.put(path, json={"penalties": PENALTIES})
            assert added.status_code == 200, added.text
            assert added.json()["id"] == sheet.id
            assert added.json()["replaced_rubric_id"] is None
            assert added.json()["penalties"] == STORED
            # Adding a line to a generated sheet makes it an edited one.
            assert added.json()["source"] == "llm_edited"

            # A line keeps its key; a new line gets the next one.
            changed = {
                "version": 1,
                "lines": [
                    {**STORED["lines"][1], "points": 4},
                    {"text": "Neu", "points": 1},
                ],
            }
            resp = await async_test_client.put(path, json={"penalties": changed})
            assert [line["key"] for line in resp.json()["penalties"]["lines"]] == [
                "p2",
                "p3",
            ]
            assert resp.json()["penalties"]["lines"][0]["points"] == 4

            # A title-only edit leaves them alone.
            resp = await async_test_client.put(path, json={"title": "Neuer Titel"})
            assert resp.json()["penalties"]["lines"][1]["key"] == "p3"

            cleared = await async_test_client.put(path, json={"penalties": None})
            assert cleared.json()["penalties"] is None

            refused = await async_test_client.put(
                path, json={"penalties": {"version": 1, "lines": [{"points": 1}]}}
            )
            assert refused.status_code == 422
            assert "text is required" in refused.json()["detail"]

    @pytest.mark.asyncio
    async def test_a_penalty_edit_of_a_graded_sheet_makes_a_clone(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        sheet = await create_task_rubric(
            async_test_db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="human",
            status="active",
        )
        await _seed_grading(async_test_db, project, task, sheet, owner)
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.put(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}",
                json={"penalties": PENALTIES},
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["replaced_rubric_id"] == sheet.id and body["id"] != sheet.id
        assert body["penalties"] == STORED and body["status"] == "active"
        old = await _reload_rubric(async_test_db, sheet.id)
        await async_test_db.refresh(old)
        # The sheet the grading was computed against keeps what it had.
        assert old.status == "archived" and old.penalties is None

    @pytest.mark.asyncio
    async def test_the_same_lines_again_change_nothing(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        sheet = await create_task_rubric(
            async_test_db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="llm",
            penalties=PENALTIES,
        )
        await _seed_grading(async_test_db, project, task, sheet, owner)
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.put(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}",
                json={"penalties": STORED},
            )
        assert resp.status_code == 200, resp.text
        assert (
            resp.json()["id"] == sheet.id and resp.json()["replaced_rubric_id"] is None
        )
        assert resp.json()["source"] == "llm"


class TestService:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("edit", ["structure", "grade_scale", "title"])
    async def test_the_clone_of_any_other_edit_keeps_the_lines(
        self, async_test_db, edit
    ):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="llm",
            penalties=PENALTIES,
        )
        await _seed_grading(db, project, task, sheet, owner)
        structure = _structure()
        structure["nodes"][1]["max_score"] = 60
        changes = {
            "structure": {"structure": structure},
            "grade_scale": {
                "grade_scale": {
                    "unit": "percent",
                    "preset": "uebungsklausur",
                    "rounding": "floor",
                    "pass_grade": 4,
                    "thresholds": [
                        10,
                        20,
                        30,
                        40,
                        44,
                        48,
                        52,
                        56,
                        60,
                        64,
                        68,
                        72,
                        76,
                        80,
                        84,
                        88,
                        92,
                        96,
                    ],
                }
            },
            "title": {"title": "Anders"},
        }[edit]
        result = await edit_task_rubric(db, sheet, task, actor_id=owner.id, **changes)
        if edit == "title":
            # A title is no content: edited in place.
            assert result.id == sheet.id
        else:
            assert result.id != sheet.id
        assert result.penalties == STORED

    @pytest.mark.asyncio
    async def test_the_clone_of_a_penalty_edit_keeps_the_rendered_text(
        self, async_test_db
    ):
        """The outline did not change, so the generator's rendered text and
        scoring data (its alternative solution paths) still describe the
        clone."""
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="llm",
            generation_metadata={
                "rendered_text": "BEWERTUNGSBOGEN ...",
                "checklist_spec": {"weichenstellungen": [{"id": "W1"}]},
            },
        )
        await _seed_grading(db, project, task, sheet, owner)
        result = await edit_task_rubric(
            db, sheet, task, actor_id=owner.id, penalties=PENALTIES
        )
        assert result.id != sheet.id
        assert result.generation_metadata["rendered_text"] == "BEWERTUNGSBOGEN ..."
        assert result.generation_metadata["checklist_spec"] == {
            "weichenstellungen": [{"id": "W1"}]
        }
        assert "rendered_text_invalidated_by_edit" not in result.generation_metadata
        assert result.source == "llm_edited"


def _outline(*steps):
    """An outline with these ``(title, max_score)`` steps in this order. The
    platform keys a step ``s<position>_<title in lower case>``."""
    return {
        "version": 1,
        "nodes": [
            {
                "id": f"x{index}",
                "kind": "step",
                "level": 0,
                "title": title,
                "max_score": score,
            }
            for index, (title, score) in enumerate(steps, start=1)
        ],
    }


def _anchored(step_key, step_title=None):
    return {
        "version": 1,
        "lines": [
            {
                "text": "Verstoß gegen das Trennungsprinzip",
                "knockout": True,
                "anchor": {"step_key": step_key, "step_title": step_title},
            },
            {"text": "Grobe Mängel im Gutachtenstil", "points": 2},
        ],
    }


def _anchor_of(sheet):
    return sheet.penalties["lines"][0]["anchor"]


class TestAnchors:
    @pytest.mark.asyncio
    async def test_the_route_stores_an_anchor_with_the_title_of_the_outline(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics",
                json={
                    "task_id": task.id,
                    "structure": _structure(),
                    "penalties": _anchored("s02_obersatz", "alter Titel"),
                },
            )
        assert resp.status_code == 201, resp.text
        lines = resp.json()["penalties"]["lines"]
        assert lines[0]["anchor"] == {
            "step_key": "s02_obersatz",
            "step_title": "Obersatz",
        }
        assert lines[1]["anchor"] is None

    @pytest.mark.asyncio
    async def test_the_route_refuses_an_anchor_naming_no_step(
        self, async_test_client, async_test_db
    ):
        owner, project, task = await _world(async_test_db)
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics",
                json={
                    "task_id": task.id,
                    "structure": _structure(),
                    "penalties": _anchored("s07_gibt_es_nicht"),
                },
            )
        assert resp.status_code == 422, resp.text
        assert "penalty line 1" in resp.json()["detail"]
        assert "is not a step of the outline" in resp.json()["detail"]

    async def _sheet(self, db, *steps, graded=False):
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_outline(*steps),
            grade_scale=None,
            title="Bogen",
            source="human",
            penalties=_anchored("s02_uebereignung"),
        )
        if graded:
            await _seed_grading(db, project, task, sheet, owner)
        return owner, task, sheet

    @pytest.mark.asyncio
    async def test_renaming_another_step_keeps_the_anchor(self, async_test_db):
        owner, task, sheet = await self._sheet(
            async_test_db, ("Kaufvertrag", 10), ("Übereignung", 10)
        )
        result = await edit_task_rubric(
            async_test_db,
            sheet,
            task,
            actor_id=owner.id,
            structure=_outline(("Wirksamer Kaufvertrag", 10), ("Übereignung", 10)),
        )
        assert result.id == sheet.id
        assert _anchor_of(result) == {
            "step_key": "s02_uebereignung",
            "step_title": "Übereignung",
        }

    @pytest.mark.asyncio
    async def test_reordering_the_steps_re_points_the_anchor_by_title(
        self, async_test_db
    ):
        owner, task, sheet = await self._sheet(
            async_test_db, ("Kaufvertrag", 10), ("Übereignung", 10)
        )
        result = await edit_task_rubric(
            async_test_db,
            sheet,
            task,
            actor_id=owner.id,
            structure=_outline(("Übereignung", 10), ("Kaufvertrag", 10)),
        )
        assert _anchor_of(result) == {
            "step_key": "s01_uebereignung",
            "step_title": "Übereignung",
        }

    @pytest.mark.asyncio
    async def test_an_edit_that_removes_the_anchored_step_is_refused(
        self, async_test_db
    ):
        owner, task, sheet = await self._sheet(
            async_test_db, ("Kaufvertrag", 10), ("Übereignung", 10)
        )
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(
                async_test_db,
                sheet,
                task,
                actor_id=owner.id,
                structure=_outline(("Kaufvertrag", 10), ("Rechtsfolge", 10)),
            )
        assert any(
            error.startswith("penalty line 1:")
            and "'Übereignung'" in error
            and "anchor the line to another step or remove it" in error
            for error in caught.value.errors
        ), caught.value.errors
        assert _anchor_of(sheet)["step_key"] == "s02_uebereignung"
        assert [n["title"] for n in sheet.structure["nodes"]] == [
            "Kaufvertrag",
            "Übereignung",
        ]

    @pytest.mark.asyncio
    async def test_the_clone_of_an_outline_edit_keeps_the_re_pointed_anchor(
        self, async_test_db
    ):
        owner, task, sheet = await self._sheet(
            async_test_db, ("Kaufvertrag", 10), ("Übereignung", 10), graded=True
        )
        result = await edit_task_rubric(
            async_test_db,
            sheet,
            task,
            actor_id=owner.id,
            structure=_outline(("Übereignung", 10), ("Kaufvertrag", 12)),
        )
        assert result.id != sheet.id
        assert _anchor_of(result)["step_key"] == "s01_uebereignung"
        # The sheet the grading was computed against keeps its own anchor.
        assert _anchor_of(sheet)["step_key"] == "s02_uebereignung"

    @pytest.mark.asyncio
    async def test_a_penalty_edit_is_checked_against_the_stored_outline(
        self, async_test_db
    ):
        owner, task, sheet = await self._sheet(
            async_test_db, ("Kaufvertrag", 10), ("Übereignung", 10)
        )
        with pytest.raises(RubricValidationError):
            await edit_task_rubric(
                async_test_db,
                sheet,
                task,
                actor_id=owner.id,
                penalties=_anchored("s03_rechtsfolge"),
            )
        result = await edit_task_rubric(
            async_test_db,
            sheet,
            task,
            actor_id=owner.id,
            penalties=_anchored("s01_kaufvertrag"),
        )
        assert _anchor_of(result) == {
            "step_key": "s01_kaufvertrag",
            "step_title": "Kaufvertrag",
        }

    @pytest.mark.asyncio
    async def test_a_sheet_without_an_outline_takes_no_anchor(self, async_test_db):
        owner, project, task = await _world(async_test_db)
        legacy = await _seed_rubric(async_test_db, project, task)
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(
                async_test_db,
                legacy,
                task,
                actor_id=owner.id,
                penalties=_anchored("s01_alt"),
            )
        assert any("is not a step of the outline" in e for e in caught.value.errors)
        case_wide = {"version": 1, "lines": [{"text": "Stil", "points": 2}]}
        result = await edit_task_rubric(
            async_test_db, legacy, task, actor_id=owner.id, penalties=case_wide
        )
        assert result.penalties["lines"][0]["anchor"] is None


class TestVersions:
    @pytest.mark.asyncio
    async def test_a_penalty_change_is_a_version(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db,
            task=task,
            project_id=project.id,
            actor_id=owner.id,
            structure=_structure(),
            grade_scale=None,
            title="Bogen",
            source="human",
        )
        await _commit(db)
        await edit_task_rubric(db, sheet, task, actor_id=owner.id, penalties=PENALTIES)
        await _commit(db)
        await edit_task_rubric(db, sheet, task, actor_id=owner.id, penalties=STORED)
        await _commit(db)
        versions = (
            (
                await db.execute(
                    select(TaskRubricVersion)
                    .where(TaskRubricVersion.rubric_id == sheet.id)
                    .order_by(TaskRubricVersion.version)
                )
            )
            .scalars()
            .all()
        )
        assert [(v.version, v.change, v.changed_fields) for v in versions] == [
            (1, "created", None),
            (2, "updated", ["penalties"]),
        ]
        assert versions[0].penalties is None
        assert versions[1].penalties == STORED
        assert versions[1].actor_id == owner.id


class TestParticipantView:
    @pytest.mark.asyncio
    async def test_the_steps_only_view_drops_how_a_line_is_recognised(
        self, async_test_client, async_test_db
    ):
        db = async_test_db
        w = await TestReadAccessForPlainMembers()._world(db, reveal=False)
        w["project"].annotator_step_detail_after_submit = True
        w["done_rubric"].penalties = STORED
        await _submit(db, w["project"], w["done"], w["member"])
        await db.commit()
        path = f"/api/projects/{w['project'].id}/task-rubrics/{w['done_rubric'].id}"
        with _as_user(w["member"]):
            resp = await async_test_client.get(path)
        assert resp.status_code == 200, resp.text
        lines = resp.json()["penalties"]["lines"]
        assert [
            (line["key"], line["text"], line["points"], line["knockout"])
            for line in lines
        ] == [
            ("p1", STORED["lines"][0]["text"], 0, True),
            ("p2", STORED["lines"][1]["text"], 5, False),
        ]
        assert all(line["boundary"] is None and line["hints"] == [] for line in lines)
        assert "Kaufvertrag" not in resp.text
        with _as_user(w["owner"]):
            assert (await async_test_client.get(path)).json()["penalties"] == STORED

    @pytest.mark.asyncio
    async def test_the_full_reveal_keeps_the_lines(
        self, async_test_client, async_test_db
    ):
        db = async_test_db
        w = await TestReadAccessForPlainMembers()._world(db, reveal=True)
        w["done_rubric"].penalties = STORED
        await _submit(db, w["project"], w["done"], w["member"])
        await db.commit()
        path = f"/api/projects/{w['project'].id}/task-rubrics/{w['done_rubric'].id}"
        with _as_user(w["member"]):
            assert (await async_test_client.get(path)).json()["penalties"] == STORED


def test_the_export_carries_the_lines():
    sheet = TaskRubric(
        id=str(uuid.uuid4()),
        task_id="t",
        project_id="p",
        criteria={},
        total_points=10,
        penalties=STORED,
    )
    assert serialize_task_rubric(sheet)["penalties"] == STORED
