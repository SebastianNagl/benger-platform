"""Solution graphs on grading sheets and the second active sheet (core 2.141).

Covered: the append-only revision history of a sheet's graph
(``task_rubric_graphs``) with its base rule, the re-import of a new base
and the trigger that keeps ``task_rubrics.graph_revision_id``; the service
writes that carry a graph (create, edit in place, the clone of a graded
sheet, the projection a new revision must come with, the refusal of an
outline or penalty edit without a new revision, the refusal of a graph
edit of a replaced sheet); a key change of a sheet that carries a graph
(the ``rekeyed`` row in place and on the clone, the replay of a grading
made before it, the refused activation of the replaced sheet under its
old key); the second active sheet (activation,
demotion, the mirror, the unique index, clones, the check); the selector by
slot and by immutable revision against the database; and the platform
routes (``activate?slot=2`` and the graph reads behind ``solution_graphs``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from project_models import TaskRubric, TaskRubricGraph
from rubric_structure import applied_grade_scale, grade_for_rubric, grade_with_applied_scale
from task_rubric_graphs import (
    GraphDocumentError,
    GraphRevisionConflict,
    current_graph,
    graph_history,
    record_graph_revision,
)
from task_rubric_resolution import (
    replay_grade_scale,
    resolve_grading_rubric,
    resolve_grading_rubric_ids,
)
from task_rubric_service import (
    GRAPH_BACKED_EDIT,
    GRAPH_PROJECTION_MISSING,
    RubricReviewRequired,
    RubricValidationError,
    activate_task_rubric,
    archive_task_rubric,
    create_task_rubric,
    edit_task_rubric,
)
from tests.fixtures.solution_graphs import GRAPH_REVISION_ID, graph_document
from tests.integration.test_task_rubrics_router import (
    SCALE_72,
    _as_user,
    _make_project,
    _make_task,
    _make_user,
    _reload_rubric,
    _seed_grading,
    _seed_rubric,
    _structure,
)



async def _world(db):
    owner = await _make_user(db)
    project = await _make_project(db, owner)
    task = await _make_task(db, project)
    return owner, project, task


async def _stored_revision(db, rubric_id):
    """``graph_revision_id`` as the database holds it (not the loaded row)."""
    return (
        await db.execute(select(TaskRubric.graph_revision_id).where(TaskRubric.id == rubric_id))
    ).scalar_one()


def _second_doc(parent=GRAPH_REVISION_ID):
    return graph_document(text="Klagebefugnis (§ 42 II VwGO)", parent=parent)


def _projection(structure=None):
    """The projection a new graph revision comes with (the fixture outline,
    no penalty lines)."""
    return {"structure": structure or _structure(), "penalties": None}


async def _graph_sheet(db, project, task, owner, **kwargs):
    """A sheet created with the fixture graph and its projection."""
    values = {"status": "candidate", "grade_scale": None, "title": "Graph", **kwargs}
    return await create_task_rubric(
        db, task=task, project_id=project.id, actor_id=owner.id,
        graph=values.pop("graph", None) or graph_document(), **_projection(), **values,
    )


class TestRevisionHistory:
    @pytest.mark.asyncio
    async def test_record_numbers_revisions_and_keeps_the_current_one(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)

        first = await record_graph_revision(db, sheet, graph_document(), actor_id=owner.id)
        assert (first.version, first.change, first.contract) == (1, "recorded", "routes-v1")
        assert first.revision_id == GRAPH_REVISION_ID and first.parent_revision is None
        assert first.task_id == task.id and first.project_id == project.id
        assert first.actor_id == owner.id and first.scoring_version == 1
        assert sheet.graph_revision_id == GRAPH_REVISION_ID
        assert await _stored_revision(db, sheet.id) == GRAPH_REVISION_ID

        second = await record_graph_revision(db, sheet, _second_doc(), actor_id=owner.id)
        assert second.version == 2 and second.parent_revision == GRAPH_REVISION_ID
        assert await _stored_revision(db, sheet.id) == second.revision_id
        assert (await current_graph(db, sheet.id)).id == second.id
        assert [r.version for r in await graph_history(db, sheet.id)] == [1, 2]

    @pytest.mark.asyncio
    async def test_an_identical_document_records_nothing(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        first = await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        again = await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        assert again.id == first.id
        assert len(await graph_history(db, sheet.id)) == 1

    @pytest.mark.asyncio
    async def test_a_new_revision_record_keeps_the_revision_id(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        first = await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        signed = graph_document(approvals=[{"rolle": "freigabe", "am": "2027-02-10"}])
        row = await record_graph_revision(db, sheet, signed, actor_id=None)
        assert row.version == 2 and row.revision_id == first.revision_id
        assert row.document_sha256 != first.document_sha256
        assert row.document["revision"]["approvals"] == [{"rolle": "freigabe", "am": "2027-02-10"}]

    @pytest.mark.asyncio
    async def test_a_stale_base_is_a_conflict(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        await record_graph_revision(db, sheet, _second_doc(), actor_id=None)
        # A third editor still works on the first revision.
        stale = graph_document(text="Beteiligtenfähigkeit", parent=GRAPH_REVISION_ID)
        with pytest.raises(GraphRevisionConflict) as caught:
            await record_graph_revision(db, sheet, stale, actor_id=None)
        assert caught.value.parent_revision == GRAPH_REVISION_ID
        no_parent = graph_document(text="Beteiligtenfähigkeit")
        with pytest.raises(GraphRevisionConflict):
            await record_graph_revision(db, sheet, no_parent, actor_id=None)
        assert len(await graph_history(db, sheet.id)) == 2

    @pytest.mark.asyncio
    async def test_a_first_graph_names_no_parent_or_one_of_the_task(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        creator = await _seed_rubric(db, project, task, source="human")
        revised = await _seed_rubric(db, project, task)
        orphan = _second_doc(parent="f" * 64)
        with pytest.raises(GraphDocumentError, match="nicht gespeichert"):
            await record_graph_revision(db, revised, orphan, actor_id=None)
        await record_graph_revision(db, creator, graph_document(), actor_id=None)
        row = await record_graph_revision(db, revised, _second_doc(), actor_id=None)
        assert row.version == 1 and row.parent_revision == GRAPH_REVISION_ID

    @pytest.mark.asyncio
    async def test_a_document_whose_id_does_not_match_is_refused(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        doc = graph_document()
        doc["nodes"][3]["text"] = "nachträglich geändert"
        with pytest.raises(GraphDocumentError, match="stimmt nicht"):
            await record_graph_revision(db, sheet, doc, actor_id=None)
        assert await _stored_revision(db, sheet.id) is None

    @pytest.mark.asyncio
    async def test_the_stored_document_hashes_to_its_revision_id(self, async_test_db):
        from task_rubric_graphs import revision_id_of, sha256_of

        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        row = await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        stored = (
            await db.execute(
                text("SELECT document FROM task_rubric_graphs WHERE id = :id"), {"id": row.id}
            )
        ).scalar_one()
        assert revision_id_of(stored) == GRAPH_REVISION_ID
        assert sha256_of(stored) == row.document_sha256

    @pytest.mark.asyncio
    async def test_the_table_is_append_only(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        row = await record_graph_revision(db, sheet, graph_document(), actor_id=owner.id)
        for statement in (
            "UPDATE task_rubric_graphs SET document = '{}'::jsonb WHERE id = :id",
            "UPDATE task_rubric_graphs SET revision_id = repeat('0', 64) WHERE id = :id",
            "UPDATE task_rubric_graphs SET actor_id = NULL, version = 7 WHERE id = :id",
        ):
            savepoint = await db.begin_nested()
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(statement), {"id": row.id})
            await savepoint.rollback()
        await db.execute(
            text("UPDATE task_rubric_graphs SET actor_id = NULL WHERE id = :id"), {"id": row.id}
        )

    @pytest.mark.asyncio
    async def test_a_raw_insert_moves_the_current_revision_too(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await db.execute(
            text(
                "INSERT INTO task_rubric_graphs (rubric_id, task_id, project_id, version, change, "
                "contract, revision_id, document_sha256, document) VALUES (:r, :t, :p, 1, "
                "'recorded', 'routes-v1', :rev, :rev, '{}'::jsonb)"
            ),
            {"r": sheet.id, "t": task.id, "p": project.id, "rev": "d" * 64},
        )
        assert await _stored_revision(db, sheet.id) == "d" * 64

    @pytest.mark.asyncio
    async def test_deleting_the_task_removes_the_history(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        await db.execute(text("DELETE FROM tasks WHERE id = :id"), {"id": task.id})
        left = await db.execute(
            select(TaskRubricGraph.id).where(TaskRubricGraph.rubric_id == sheet.id)
        )
        assert left.first() is None


class TestServiceWrites:
    @pytest.mark.asyncio
    async def test_create_with_a_graph_records_its_first_revision(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        assert sheet.graph_revision_id == GRAPH_REVISION_ID
        [row] = await graph_history(db, sheet.id)
        assert row.actor_id == owner.id

    @pytest.mark.asyncio
    async def test_create_with_an_invalid_graph_writes_nothing(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        broken = graph_document()
        broken["contract"] = "checklist-9"
        with pytest.raises(RubricValidationError, match="Graph-Vertrag"):
            await create_task_rubric(
                db, task=task, project_id=project.id, actor_id=owner.id,
                structure=_structure(), grade_scale=None, title="Graph", graph=broken,
            )
        rows = await db.execute(select(TaskRubric.id).where(TaskRubric.task_id == task.id))
        assert rows.first() is None

    @pytest.mark.asyncio
    async def test_an_outline_edit_without_a_graph_is_refused(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        edited = _structure()
        edited["nodes"][1]["title"] = "Wirksamer Kaufvertrag (geändert)"
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(db, sheet, task, structure=edited, actor_id=owner.id)
        assert caught.value.errors == [GRAPH_BACKED_EDIT]
        knockout = {"version": 1, "lines": [{"text": "Trennungsprinzip verkannt", "knockout": True}]}
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(db, sheet, task, penalties=knockout, actor_id=owner.id)
        assert caught.value.errors == [GRAPH_BACKED_EDIT]
        # Nor with a document of the same revision (a new revision record).
        same_revision = graph_document(approvals=[{"by": "pruefer"}])
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(
                db, sheet, task, structure=edited, graph=same_revision, actor_id=owner.id
            )
        assert caught.value.errors == [GRAPH_BACKED_EDIT]
        assert [r.version for r in await graph_history(db, sheet.id)] == [1]
        # The title is not part of the graph.
        result = await edit_task_rubric(db, sheet, task, title="Neu", actor_id=owner.id)
        assert result.id == sheet.id and result.title == "Neu"
        assert result.graph_revision_id == GRAPH_REVISION_ID
        assert [r.version for r in await graph_history(db, sheet.id)] == [1]
        revised = await edit_task_rubric(
            db, sheet, task, structure=edited, penalties=None, graph=_second_doc(),
            actor_id=owner.id,
        )
        assert revised.id == sheet.id
        assert revised.structure["nodes"][1]["title"].endswith("(geändert)")
        assert await _stored_revision(db, sheet.id) == _second_doc()["revision"]["revision_id"]

    @pytest.mark.asyncio
    async def test_an_edit_with_a_graph_records_it_in_place(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        edited = _structure()
        edited["nodes"][1]["title"] = "Klagebefugnis"
        result = await edit_task_rubric(
            db, sheet, task, structure=edited, penalties=None, graph=_second_doc(),
            actor_id=owner.id,
        )
        assert result.id == sheet.id
        assert result.structure["nodes"][1]["title"] == "Klagebefugnis"
        assert await _stored_revision(db, sheet.id) == _second_doc()["revision"]["revision_id"]
        assert [r.version for r in await graph_history(db, sheet.id)] == [1, 2]

    @pytest.mark.asyncio
    async def test_a_stale_graph_edit_writes_nothing(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        await edit_task_rubric(
            db, sheet, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        edited = _structure()
        edited["nodes"][1]["title"] = "Veraltet"
        stale = graph_document(text="Veraltet", parent=GRAPH_REVISION_ID)
        with pytest.raises(GraphRevisionConflict):
            await edit_task_rubric(
                db, sheet, task, structure=edited, penalties=None, graph=stale,
                actor_id=owner.id,
            )
        assert (await _reload_rubric(db, sheet.id)).structure["nodes"][1]["title"] != "Veraltet"

    @pytest.mark.asyncio
    async def test_a_graded_sheet_is_cloned_with_the_new_graph(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(
            db, sheet, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        assert clone.id != sheet.id and clone.status == "active"
        assert (await _reload_rubric(db, sheet.id)).status == "archived"
        # The graded sheet keeps the revision it graded with.
        assert await _stored_revision(db, sheet.id) == GRAPH_REVISION_ID
        [row] = await graph_history(db, clone.id)
        assert row.change == "recorded" and row.parent_revision == GRAPH_REVISION_ID
        assert clone.graph_revision_id == row.revision_id

    @pytest.mark.asyncio
    async def test_a_stale_graph_edit_of_a_replaced_sheet_is_a_conflict(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(
            db, sheet, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        # A second editor still on the old page saves against the replaced
        # sheet with the old base: refused, naming the successor's revision,
        # instead of a silent second clone that takes the active slot over.
        stale = graph_document(text="Veraltet", parent=GRAPH_REVISION_ID)
        with pytest.raises(GraphRevisionConflict) as caught:
            await edit_task_rubric(db, sheet, task, graph=stale, **_projection(), actor_id=owner.id)
        assert caught.value.rubric_id == sheet.id
        assert caught.value.current_revision == _second_doc()["revision"]["revision_id"]
        # Even with the successor's revision as its base it goes to the successor.
        newer = graph_document(text="Neuer", parent=_second_doc()["revision"]["revision_id"])
        with pytest.raises(GraphRevisionConflict):
            await edit_task_rubric(db, sheet, task, graph=newer, **_projection(), actor_id=owner.id)
        count = await db.execute(
            select(func.count()).select_from(TaskRubric).where(TaskRubric.task_id == task.id)
        )
        assert count.scalar_one() == 2
        assert (await _reload_rubric(db, clone.id)).status == "active"
        result = await edit_task_rubric(
            db, clone, task, graph=newer, **_projection(), actor_id=owner.id
        )
        assert result.id == clone.id

    @pytest.mark.asyncio
    async def test_a_conflict_names_the_last_sheet_of_the_chain(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        first = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, first, owner)
        second_rev = _second_doc()["revision"]["revision_id"]
        middle = await edit_task_rubric(
            db, first, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        await _seed_grading(db, project, task, middle, owner)
        third_doc = graph_document(text="Dritte Fassung", parent=second_rev)
        last = await edit_task_rubric(
            db, middle, task, graph=third_doc, **_projection(), actor_id=owner.id
        )
        assert len({first.id, middle.id, last.id}) == 3
        stale = graph_document(text="Veraltet", parent=GRAPH_REVISION_ID)
        with pytest.raises(GraphRevisionConflict) as caught:
            await edit_task_rubric(db, first, task, graph=stale, **_projection(), actor_id=owner.id)
        assert caught.value.successor_id == last.id
        assert caught.value.current_revision == third_doc["revision"]["revision_id"]
        # Rebased on what the conflict named, the edit goes through on that sheet.
        rebased = graph_document(text="Vierte Fassung", parent=caught.value.current_revision)
        result = await edit_task_rubric(
            db, last, task, graph=rebased, **_projection(), actor_id=owner.id
        )
        assert result.id == last.id

    @pytest.mark.asyncio
    async def test_a_revision_names_one_key_per_task(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        # A second sheet with the same revision under another key: refused.
        with pytest.raises(RubricValidationError):
            async with db.begin_nested():
                await create_task_rubric(
                    db, task=task, project_id=project.id, actor_id=owner.id,
                    structure=_structure(), grade_scale=SCALE_72, title="Anders",
                    graph=graph_document(), penalties=None,
                )
        plain = await create_task_rubric(
            db, task=task, project_id=project.id, actor_id=owner.id,
            structure=_structure(), grade_scale=SCALE_72, title="Ohne Graph",
        )
        # Nor may another sheet take the revision with its own key by an edit.
        with pytest.raises(RubricValidationError):
            await edit_task_rubric(
                db, plain, task, graph=graph_document(), **_projection(), actor_id=owner.id
            )
        assert await _stored_revision(db, plain.id) is None
        # The same key is fine.
        twin = await _graph_sheet(db, project, task, owner, title="Zwilling")
        assert twin.graph_revision_id == sheet.graph_revision_id == GRAPH_REVISION_ID
        rekeyed = await edit_task_rubric(
            db, plain, task, grade_scale=None, graph=graph_document(), **_projection(),
            actor_id=owner.id,
        )
        assert rekeyed.graph_revision_id == GRAPH_REVISION_ID
        # Another key is refused while a live sheet carries the revision; an
        # archived one no longer counts (its gradings keep their key).
        with pytest.raises(RubricValidationError, match="anderen Notenschlüssel") as caught:
            await edit_task_rubric(db, plain, task, grade_scale=SCALE_72, actor_id=owner.id)
        [message] = caught.value.errors
        live = sorted([sheet.id, twin.id])[0]
        assert message == (
            f"Bogen {live} trägt die Graph-Revision {GRAPH_REVISION_ID} schon mit einem "
            f"anderen Notenschlüssel als Bogen {plain.id}, und die nicht archivierten "
            "Bögen einer Aufgabe bewerten eine Revision mit demselben Notenschlüssel. "
            f"Zuerst Bogen {live} archivieren oder für Bogen {plain.id} "
            "eine neue Graph-Revision aufzeichnen."
        )
        await archive_task_rubric(db, sheet, task, actor_id=owner.id)
        await archive_task_rubric(db, twin, task, actor_id=owner.id)
        rekeyed = await edit_task_rubric(db, plain, task, grade_scale=SCALE_72, actor_id=owner.id)
        assert rekeyed.id == plain.id and rekeyed.graph_revision_id == GRAPH_REVISION_ID

    @pytest.mark.asyncio
    async def test_a_sheet_without_a_graph_edits_as_before(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db, task=task, project_id=project.id, actor_id=owner.id,
            structure=_structure(), grade_scale=None, title="Ohne",
        )
        edited = _structure()
        edited["nodes"][1]["title"] = "Anders"
        result = await edit_task_rubric(db, sheet, task, structure=edited, actor_id=owner.id)
        assert result.id == sheet.id and result.graph_revision_id is None


async def _seed_graded_with_key(db, project, task, sheet, owner, points):
    """A sheet grading of ``points`` that records what it graded with, as
    the sheet judges do: the sheet, its revision, the key table it applied
    and the Notenpunkte it gave."""
    te = await _seed_grading(db, project, task, sheet, owner)
    applied = applied_grade_scale(sheet, None, project.evaluation_config)
    details = {
        **te.metrics["llm_judge_rubric"]["details"],
        "total_score": points,
        "graph_revision_id": sheet.graph_revision_id,
        "grade_scale_used": applied,
        "grade_points": grade_with_applied_scale(points, applied)[0],
    }
    judged = {**te.metrics["llm_judge_rubric"], "details": details}
    te.metrics = {**te.metrics, "llm_judge_rubric": judged}
    await db.flush()
    return details


def _pin(task, rubric_id, **extra):
    entry = {"rubric_id": rubric_id, "revision_id": GRAPH_REVISION_ID, **extra}
    return {"rubric_selector": {"graph_revisions": {task.id: entry}}}


class TestKeyChange:
    @pytest.mark.asyncio
    async def test_a_key_change_records_the_revision_again_in_place(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        result = await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        assert result.id == sheet.id and result.grade_scale["thresholds"] == SCALE_72["thresholds"]
        assert result.graph_revision_id == GRAPH_REVISION_ID
        first, rekeyed = await graph_history(db, sheet.id)
        assert (first.change, first.grade_scale) == ("recorded", None)
        assert (rekeyed.version, rekeyed.change, rekeyed.actor_id) == (2, "rekeyed", owner.id)
        assert rekeyed.grade_scale == result.grade_scale
        assert (rekeyed.revision_id, rekeyed.document_sha256) == (
            first.revision_id,
            first.document_sha256,
        )
        # The same key again changes nothing; clearing it is another change.
        await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        assert len(await graph_history(db, sheet.id)) == 2
        await edit_task_rubric(db, sheet, task, grade_scale=None, actor_id=owner.id)
        last = await current_graph(db, sheet.id)
        assert (last.version, last.change, last.grade_scale) == (3, "rekeyed", None)
        assert (await _reload_rubric(db, sheet.id)).grade_scale is None

    @pytest.mark.asyncio
    async def test_a_key_change_with_a_new_revision_record_is_one_row(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        signed = graph_document(approvals=[{"rolle": "freigabe"}])
        await edit_task_rubric(
            db, sheet, task, grade_scale=SCALE_72, graph=signed, actor_id=owner.id
        )
        [_, row] = await graph_history(db, sheet.id)
        assert row.change == "rekeyed" and row.document["revision"]["approvals"] == [
            {"rolle": "freigabe"}
        ]
        assert row.grade_scale["thresholds"] == SCALE_72["thresholds"]

    @pytest.mark.asyncio
    async def test_a_graded_sheet_is_cloned_with_the_same_revision(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        assert clone.id != sheet.id and clone.status == "active"
        assert clone.grade_scale["thresholds"] == SCALE_72["thresholds"]
        assert clone.graph_revision_id == GRAPH_REVISION_ID
        assert clone.structure == sheet.structure
        old = await _reload_rubric(db, sheet.id)
        assert old.status == "archived" and old.grade_scale is None
        assert [(r.change, r.grade_scale) for r in await graph_history(db, sheet.id)] == [
            ("recorded", None)
        ]
        [row] = await graph_history(db, clone.id)
        assert (row.change, row.revision_id) == ("rekeyed", GRAPH_REVISION_ID)
        assert row.grade_scale == clone.grade_scale
        # The replaced sheet takes no more key changes: they go to the clone.
        with pytest.raises(GraphRevisionConflict) as caught:
            await edit_task_rubric(db, old, task, grade_scale=SCALE_72, actor_id=owner.id)
        assert caught.value.successor_id == clone.id

    @pytest.mark.asyncio
    async def test_the_replaced_sheet_is_not_made_live_under_its_old_key(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        old = await _reload_rubric(db, sheet.id)
        assert old.status == "archived" and old.graph_revision_id == GRAPH_REVISION_ID
        for slot in (1, 2):
            with pytest.raises(RubricValidationError, match="anderen Notenschlüssel") as caught:
                await activate_task_rubric(db, old, task, actor_id=owner.id, slot=slot)
            [message] = caught.value.errors
            # Why (the live clone carries the revision under another key, by
            # name) and what resolves it, never the new revision a key
            # change no longer needs.
            assert message.startswith(f"Bogen {old.id} lässt sich nicht wieder aktivieren: ")
            assert f"Bogen {clone.id} trägt die Graph-Revision {GRAPH_REVISION_ID}" in message
            assert f"Zuerst Bogen {clone.id} archivieren oder seinen Notenschlüssel" in message
            assert "neue Graph-Revision" not in message
        assert (await _reload_rubric(db, old.id)).status == "archived"
        assert (await _reload_rubric(db, clone.id)).status == "active"
        # Once no live sheet carries the revision under another key, it may.
        await archive_task_rubric(db, clone, task, actor_id=owner.id)
        await activate_task_rubric(db, old, task, actor_id=owner.id)
        assert (await _reload_rubric(db, old.id)).status == "active"

    @pytest.mark.asyncio
    async def test_an_old_grading_replays_with_its_key_after_a_key_change(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active", grade_scale=SCALE_72)
        points = 40
        graded = await _seed_graded_with_key(db, project, task, sheet, owner, points)
        assert graded["grade_scale_used"]["source"] == "rubric"
        clone = await edit_task_rubric(db, sheet, task, grade_scale=None, actor_id=owner.id)
        assert clone.id != sheet.id and clone.graph_revision_id == GRAPH_REVISION_ID
        replay = _pin(
            task, graded["rubric_id"], replay=True, grade_scale_used=graded["grade_scale_used"]
        )

        def resolve(session, params):
            row = resolve_grading_rubric(session, task, params)
            return row.id if row is not None else None

        # The replay resolves the sheet the grading names, archived or not,
        # and grades with the table it recorded: the same Notenpunkte.
        assert await db.run_sync(resolve, replay) == sheet.id
        table = replay_grade_scale(replay, task.id)
        assert grade_with_applied_scale(points, table)[0] == graded["grade_points"]
        # The sheet it names still has the key it was graded with, so a
        # plain pin of the grading grades the same points the same way.
        pinned = await db.run_sync(lambda s: resolve_grading_rubric(s, task, _pin(task, sheet.id)))
        assert grade_for_rubric(pinned, points, None)[0] == graded["grade_points"]
        # The clone grades today's key, which gives other Notenpunkte.
        now = await db.run_sync(lambda s: resolve_grading_rubric(s, task, _pin(task, clone.id)))
        assert now.id == clone.id
        assert grade_for_rubric(now, points, None)[0] != graded["grade_points"]
        assert await db.run_sync(resolve, {}) == clone.id
        # Both sheets carry the revision now: a bare revision pin is ambiguous.
        bare = {"rubric_selector": {"graph_revisions": {task.id: GRAPH_REVISION_ID}}}
        assert await db.run_sync(resolve, bare) is None


class TestReimport:
    @pytest.mark.asyncio
    async def test_a_reimport_records_a_new_base_after_the_first_revision(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        await record_graph_revision(db, sheet, _second_doc(), actor_id=None)
        outline = graph_document(text="Beteiligtenfähigkeit (§ 61 VwGO)")
        with pytest.raises(GraphRevisionConflict):
            await record_graph_revision(db, sheet, outline, actor_id=None)
        row = await record_graph_revision(
            db, sheet, outline, actor_id=owner.id, change="reimported"
        )
        assert (row.version, row.change, row.parent_revision) == (3, "reimported", None)
        assert await _stored_revision(db, sheet.id) == outline["revision"]["revision_id"]
        assert [r.change for r in await graph_history(db, sheet.id)] == [
            "recorded",
            "recorded",
            "reimported",
        ]
        # The line goes on from the re-import.
        next_doc = graph_document(text="Neu", parent=row.revision_id)
        assert (await record_graph_revision(db, sheet, next_doc, actor_id=None)).version == 4

    @pytest.mark.asyncio
    async def test_a_reimport_names_no_parent(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await record_graph_revision(db, sheet, graph_document(), actor_id=None)
        with pytest.raises(GraphDocumentError, match="parent_revision muss null"):
            await record_graph_revision(
                db, sheet, _second_doc(), actor_id=None, change="reimported"
            )
        # The platform sets "rekeyed" itself; a writer cannot ask for it.
        with pytest.raises(ValueError):
            await record_graph_revision(
                db, sheet, graph_document(text="x"), actor_id=None, change="rekeyed"
            )
        assert len(await graph_history(db, sheet.id)) == 1

    @pytest.mark.asyncio
    async def test_the_service_records_a_reimport_in_place_and_on_the_clone(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await edit_task_rubric(
            db, sheet, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        edited = _structure()
        edited["nodes"][1]["title"] = "Im Prüfschritt geändert"
        reimport = graph_document(text="Im Prüfschritt geändert")
        with pytest.raises(GraphRevisionConflict):
            await edit_task_rubric(
                db, sheet, task, graph=reimport, **_projection(edited), actor_id=owner.id
            )
        result = await edit_task_rubric(
            db, sheet, task, graph=reimport, graph_change="reimported",
            **_projection(edited), actor_id=owner.id,
        )
        assert result.id == sheet.id
        assert result.structure["nodes"][1]["title"] == "Im Prüfschritt geändert"
        assert [r.change for r in await graph_history(db, sheet.id)] == [
            "recorded",
            "recorded",
            "reimported",
        ]
        await _seed_grading(db, project, task, sheet, owner)
        again = graph_document(text="Noch einmal geändert")
        clone = await edit_task_rubric(
            db, sheet, task, graph=again, graph_change="reimported",
            **_projection(), actor_id=owner.id,
        )
        assert clone.id != sheet.id
        [row] = await graph_history(db, clone.id)
        assert (row.change, row.parent_revision) == ("reimported", None)

    @pytest.mark.asyncio
    async def test_the_service_refuses_a_broken_graph_change(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        for kwargs in (
            {"graph_change": "reimported"},
            {"graph_change": "rekeyed", "graph": graph_document(text="x"), **_projection()},
            {"graph_change": "reimported", "graph": _second_doc(), **_projection()},
        ):
            with pytest.raises(RubricValidationError):
                await edit_task_rubric(db, sheet, task, actor_id=owner.id, **kwargs)
        assert len(await graph_history(db, sheet.id)) == 1


class TestProjection:
    @pytest.mark.asyncio
    async def test_a_new_revision_comes_with_its_projection(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        for kwargs in ({}, {"structure": _structure()}, {"penalties": None}):
            with pytest.raises(RubricValidationError) as caught:
                await edit_task_rubric(
                    db, sheet, task, graph=_second_doc(), actor_id=owner.id, **kwargs
                )
            assert caught.value.errors == [GRAPH_PROJECTION_MISSING]
        assert await _stored_revision(db, sheet.id) == GRAPH_REVISION_ID
        assert len(await graph_history(db, sheet.id)) == 1
        result = await edit_task_rubric(
            db, sheet, task, graph=_second_doc(), **_projection(), actor_id=owner.id
        )
        assert result.graph_revision_id == _second_doc()["revision"]["revision_id"]

    @pytest.mark.asyncio
    async def test_a_first_graph_comes_with_its_projection(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        # A create takes the outline anyway; omitted penalties store none,
        # which is a valid projection.
        created = await create_task_rubric(
            db, task=task, project_id=project.id, actor_id=owner.id,
            structure=_structure(), grade_scale=None, title="Graph", graph=graph_document(),
        )
        assert created.penalties is None
        assert created.graph_revision_id == GRAPH_REVISION_ID
        plain = await create_task_rubric(
            db, task=task, project_id=project.id, actor_id=owner.id,
            structure=_structure(), grade_scale=None, title="Ohne Graph",
        )
        assert plain.penalties is None
        with pytest.raises(RubricValidationError) as caught:
            await edit_task_rubric(db, plain, task, graph=graph_document(), actor_id=owner.id)
        assert caught.value.errors == [GRAPH_PROJECTION_MISSING]
        assert await _stored_revision(db, plain.id) is None

    @pytest.mark.asyncio
    async def test_a_new_revision_record_needs_no_projection(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner)
        signed = graph_document(approvals=[{"rolle": "freigabe"}])
        result = await edit_task_rubric(db, sheet, task, graph=signed, actor_id=owner.id)
        assert result.id == sheet.id
        assert [(r.version, r.change) for r in await graph_history(db, sheet.id)] == [
            (1, "recorded"),
            (2, "recorded"),
        ]


class TestSecondActiveSheet:
    @pytest.mark.asyncio
    async def test_slot_two_activates_beside_the_active_sheet(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        creator = await _seed_rubric(db, project, task, status="active", source="human")
        generated = await _seed_rubric(db, project, task)
        earlier = await _seed_rubric(db, project, task, status="second_active")
        await db.refresh(task)
        mirror_before = (task.data or {}).get("bewertungsbogen")

        await activate_task_rubric(db, generated, task, actor_id=owner.id, slot=2)
        assert generated.status == "second_active"
        assert (await _reload_rubric(db, creator.id)).status == "active"
        assert (await _reload_rubric(db, earlier.id)).status == "candidate"
        assert (task.data or {}).get("bewertungsbogen") == mirror_before

    @pytest.mark.asyncio
    async def test_moving_the_active_sheet_to_slot_two_removes_the_mirror(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await activate_task_rubric(db, sheet, task, actor_id=owner.id)
        assert "bewertungsbogen" in task.data
        await activate_task_rubric(db, sheet, task, actor_id=owner.id, slot=2)
        assert sheet.status == "second_active"
        assert "bewertungsbogen" not in task.data

    @pytest.mark.asyncio
    async def test_slot_one_takes_a_second_active_sheet_over(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        active = await _seed_rubric(db, project, task, status="active")
        second = await _seed_rubric(db, project, task, status="second_active")
        await activate_task_rubric(db, second, task, actor_id=owner.id)
        assert second.status == "active"
        assert (await _reload_rubric(db, active.id)).status == "candidate"
        assert "bewertungsbogen" in task.data

    @pytest.mark.asyncio
    async def test_an_invalid_slot_is_refused(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        with pytest.raises(ValueError):
            await activate_task_rubric(db, sheet, task, actor_id=owner.id, slot=3)

    @pytest.mark.asyncio
    async def test_one_second_active_sheet_per_task(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        await _seed_rubric(db, project, task, status="second_active")
        savepoint = await db.begin_nested()
        with pytest.raises(IntegrityError, match="ux_task_rubrics_one_second_active"):
            await _seed_rubric(db, project, task, status="second_active")
        await savepoint.rollback()

    @pytest.mark.asyncio
    async def test_the_clone_of_a_graded_second_sheet_keeps_the_slot(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await create_task_rubric(
            db, task=task, project_id=project.id, actor_id=owner.id, status="second_active",
            structure=_structure(), grade_scale=None, title="Zweit",
        )
        assert sheet.status == "second_active"
        await _seed_grading(db, project, task, sheet, owner)
        edited = _structure()
        edited["nodes"][1]["title"] = "Neu"
        clone = await edit_task_rubric(db, sheet, task, structure=edited, actor_id=owner.id)
        assert clone.id != sheet.id and clone.status == "second_active"
        assert (await _reload_rubric(db, sheet.id)).status == "archived"

    @pytest.mark.asyncio
    async def test_the_check_applies_to_slot_two(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        project.rubric_review_required = True
        sheet = await _seed_rubric(db, project, task)
        with pytest.raises(RubricReviewRequired):
            await activate_task_rubric(db, sheet, task, actor_id=owner.id, slot=2)
        assert (await _reload_rubric(db, sheet.id)).status == "candidate"

    @pytest.mark.asyncio
    async def test_archiving_frees_the_slot(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        active = await _seed_rubric(db, project, task)
        await activate_task_rubric(db, active, task, actor_id=owner.id)
        second = await _seed_rubric(db, project, task, status="second_active")
        await archive_task_rubric(db, second, task, actor_id=owner.id)
        assert second.status == "archived"
        assert "bewertungsbogen" in task.data
        await _seed_rubric(db, project, task, status="second_active")


class TestSelection:
    @pytest.mark.asyncio
    async def test_slot_and_revision_selectors_against_the_database(self, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        other = await _make_task(db, project, inner_id=2)
        active = await _seed_rubric(db, project, task, status="active")
        second = await _seed_rubric(db, project, task, status="second_active")
        pinned = await _seed_rubric(db, project, task, status="archived")
        await record_graph_revision(db, pinned, graph_document(), actor_id=None)
        await _seed_rubric(db, project, other, status="active")

        def resolve(session, params, target=task):
            row = resolve_grading_rubric(session, target, params)
            return row.id if row is not None else None

        pin = {
            "rubric_selector": {
                "graph_revisions": {
                    task.id: {"rubric_id": pinned.id, "revision_id": GRAPH_REVISION_ID}
                }
            }
        }
        bare = {"rubric_selector": {"graph_revisions": {task.id: GRAPH_REVISION_ID}}}
        assert await db.run_sync(resolve, {}) == active.id
        assert await db.run_sync(resolve, {"rubric_selector": {"slot": 2}}) == second.id
        assert await db.run_sync(resolve, pin) == pinned.id
        # A task the pin does not name grades with nothing, not its active sheet.
        assert await db.run_sync(resolve, pin, other) is None
        assert await db.run_sync(resolve, bare) == pinned.id
        wrong = {"rubric_selector": {"graph_revisions": {task.id: "e" * 64}}}
        assert await db.run_sync(resolve, wrong) is None
        # The named sheet does not carry the revision: nothing, no guess.
        mismatch = {
            "rubric_selector": {
                "graph_revisions": {
                    task.id: {"rubric_id": active.id, "revision_id": GRAPH_REVISION_ID}
                }
            }
        }
        assert await db.run_sync(resolve, mismatch) is None

        def ids(session, params):
            return resolve_grading_rubric_ids(session, [task.id, other.id], params)

        assert await db.run_sync(ids, pin) == {task.id: pinned.id}
        assert await db.run_sync(ids, mismatch) == {}
        # Two sheets carry the revision: each pinned by id grades, whichever
        # of the two graded (older or newer); the bare id is ambiguous.
        twin = await _seed_rubric(db, project, task, status="candidate")
        await record_graph_revision(db, twin, graph_document(), actor_id=None)
        twin_pin = {
            "rubric_selector": {
                "graph_revisions": {
                    task.id: {"rubric_id": twin.id, "revision_id": GRAPH_REVISION_ID}
                }
            }
        }
        assert await db.run_sync(resolve, pin) == pinned.id
        assert await db.run_sync(resolve, twin_pin) == twin.id
        assert await db.run_sync(resolve, bare) is None
        assert await db.run_sync(ids, bare) == {}
        assert await db.run_sync(ids, twin_pin) == {task.id: twin.id}
        assert await db.run_sync(ids, {"rubric_selector": {"slot": 2}}) == {task.id: second.id}


@pytest.mark.flags_on("solution_graphs")
class TestRoutesWithTheFlag:
    @pytest.mark.asyncio
    async def test_activate_slot_two(self, async_test_client, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        active = await _seed_rubric(db, project, task, status="active")
        sheet = await _seed_rubric(db, project, task)
        await db.commit()
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}/activate",
                params={"slot": 2},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["status"] == "second_active"
            listed = await async_test_client.get(
                f"/api/projects/{project.id}/task-rubrics", params={"status": "second_active"}
            )
            assert [row["id"] for row in listed.json()] == [sheet.id]
            bad = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}/activate",
                params={"slot": 3},
            )
            assert bad.status_code == 422
        assert (await _reload_rubric(db, active.id)).status == "active"

    @pytest.mark.asyncio
    async def test_graph_reads(self, async_test_client, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        plain = await _seed_rubric(db, project, task)
        await record_graph_revision(db, sheet, graph_document(), actor_id=owner.id)
        await record_graph_revision(db, sheet, _second_doc(), actor_id=owner.id)
        await db.commit()
        base = f"/api/projects/{project.id}/task-rubrics"
        with _as_user(owner):
            listed = await async_test_client.get(f"{base}/{sheet.id}/graphs")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert [(r["version"], r["change"]) for r in body] == [(1, "recorded"), (2, "recorded")]
            assert body[0]["revision_id"] == GRAPH_REVISION_ID and "document" not in body[0]
            assert body[0]["grade_scale"] is None
            one = await async_test_client.get(f"{base}/{sheet.id}/graphs/1")
            assert one.status_code == 200
            assert one.json()["document"]["revision"]["revision_id"] == GRAPH_REVISION_ID
            assert one.json()["rubric_id"] == sheet.id
            assert (await async_test_client.get(f"{base}/{sheet.id}/graphs/3")).status_code == 404
            assert (await async_test_client.get(f"{base}/{plain.id}/graphs")).json() == []
            row = (await async_test_client.get(f"{base}/{sheet.id}")).json()
            assert row["graph_revision_id"] == body[1]["revision_id"]

    @pytest.mark.asyncio
    async def test_activate_refuses_a_replaced_sheet_under_its_old_key(
        self, async_test_client, async_test_db
    ):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        await db.commit()
        with _as_user(owner):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}/activate"
            )
        assert resp.status_code == 422, resp.text
        detail = resp.json()["detail"]
        assert f"Bogen {sheet.id} lässt sich nicht wieder aktivieren" in detail
        assert f"Zuerst Bogen {clone.id} archivieren" in detail
        assert "neue Graph-Revision" not in detail
        assert (await _reload_rubric(db, clone.id)).status == "active"

    @pytest.mark.asyncio
    async def test_a_key_change_of_a_replaced_sheet_is_a_conflict(
        self, async_test_client, async_test_db
    ):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _graph_sheet(db, project, task, owner, status="active")
        await _seed_grading(db, project, task, sheet, owner)
        clone = await edit_task_rubric(db, sheet, task, grade_scale=SCALE_72, actor_id=owner.id)
        await db.commit()
        rows = (await db.execute(select(func.count()).select_from(TaskRubric))).scalar_one()
        with _as_user(owner):
            resp = await async_test_client.put(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}",
                json={"grade_scale": SCALE_72},
            )
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "graph_revision_conflict"
        assert (detail["rubric_id"], detail["successor_id"]) == (sheet.id, clone.id)
        assert detail["current_revision"] == GRAPH_REVISION_ID
        assert clone.id in detail["message"]
        assert (await db.execute(select(func.count()).select_from(TaskRubric))).scalar_one() == rows
        assert (await _reload_rubric(db, sheet.id)).status == "archived"
        kept = await _reload_rubric(db, clone.id)
        assert kept.status == "active"
        assert kept.grade_scale["thresholds"] == SCALE_72["thresholds"]
        assert len(await graph_history(db, clone.id)) == 1

    @pytest.mark.asyncio
    async def test_graph_reads_need_the_task_content(self, async_test_client, async_test_db):
        from tests.integration.test_task_rubrics_router import _make_org_exam

        db = async_test_db
        owner = await _make_user(db)
        member = await _make_user(db)
        _org, project = await _make_org_exam(db, owner, (member, "ANNOTATOR"), kind=None)
        task = await _make_task(db, project)
        sheet = await _seed_rubric(db, project, task, status="active")
        await record_graph_revision(db, sheet, graph_document(), actor_id=owner.id)
        await db.commit()
        with _as_user(member):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/task-rubrics/{sheet.id}/graphs"
            )
        assert resp.status_code == 403


class TestRoutesWithoutTheFlag:
    @pytest.mark.asyncio
    async def test_slot_two_and_the_graph_reads_answer_404(self, async_test_client, async_test_db):
        db = async_test_db
        owner, project, task = await _world(db)
        sheet = await _seed_rubric(db, project, task)
        await db.commit()
        base = f"/api/projects/{project.id}/task-rubrics/{sheet.id}"
        with _as_user(owner):
            resp = await async_test_client.post(f"{base}/activate", params={"slot": 2})
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "feature_disabled"
            assert (await async_test_client.get(f"{base}/graphs")).status_code == 404
            # Slot 1 is today's activation and needs no flag.
            assert (await async_test_client.post(f"{base}/activate")).status_code == 200
        assert (await _reload_rubric(db, sheet.id)).status == "active"

