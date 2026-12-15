"""Edit-clone lineages of grading sheets survive a project import.

A clone names the sheet it was cloned from in ``generation_metadata`` and
the original names its successor (``cloned_from``, ``superseded_by``). An
import gives every sheet a fresh id, so it must point those links at the
imported sheets, and drop a link to a sheet that did not come along: the
version trigger reads ``cloned_from`` to place a sheet in its lineage, and
the imported project starts a history of its own (docs/project-migration.md).

The source project holds a generated sheet, its cleared clone and a clone of
a sheet that no longer exists. Expected, independent of the importer: the
imported clone's ``cloned_from`` and lineage root are the imported original,
the original's ``superseded_by`` is the imported clone, and the dangling link
is gone (its sheet is its own root). Before the fix the imported clone kept
the source sheet's id and joined the source project's lineage.
"""

from __future__ import annotations

import io
import json
import uuid

import pytest
from sqlalchemy import text

from project_models import Project, ProjectOrganization, Task, TaskRubric
from routers.projects._export_stream import (
    stream_comprehensive_project_data_json,
    stream_export_ndjson,
)
from routers.projects._import_stream import run_full_project_import, run_nested_import

pytestmark = pytest.mark.integration


def _uid() -> str:
    return str(uuid.uuid4())


def _run_version_trigger(db) -> None:
    db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record IMMEDIATE"))
    db.execute(text("SET CONSTRAINTS trg_task_rubric_versions_record DEFERRED"))


def _criteria():
    return {"s01": {"name": "A", "rubric": "r", "max_score": 10}}


@pytest.fixture
def source(test_db, test_users, test_org):
    admin = test_users[0]
    project = Project(id=_uid(), title=f"Lineage {_uid()[:8]}", created_by=admin.id)
    test_db.add(project)
    test_db.flush()
    test_db.add(
        ProjectOrganization(
            id=_uid(), project_id=project.id, organization_id=test_org.id,
            assigned_by=admin.id,
        )
    )
    task = Task(
        id=_uid(), project_id=project.id, inner_id=1, data={"text": "Fall"},
        created_by=admin.id,
    )
    test_db.add(task)
    test_db.flush()
    original_id, clone_id = _uid(), _uid()

    def sheet(sheet_id, title, status, metadata):
        test_db.add(
            TaskRubric(
                id=sheet_id, task_id=task.id, project_id=project.id, title=title,
                criteria=_criteria(), total_points=10, source="llm", status=status,
                generation_metadata=metadata, created_by=admin.id,
            )
        )
        test_db.flush()

    sheet(original_id, "Erzeugt", "archived", {"model": "m", "superseded_by": clone_id})
    sheet(clone_id, "Freigegeben", "active", {"cloned_from": original_id})
    sheet(_uid(), "Waise", "candidate", {"cloned_from": "gone-sheet", "model": "m"})
    test_db.commit()
    _run_version_trigger(test_db)
    return project, task, admin


def _imported(db, project_id):
    sheets = {
        s.title: s
        for s in db.query(TaskRubric).filter(TaskRubric.project_id == project_id)
    }
    assert set(sheets) == {"Erzeugt", "Freigegeben", "Waise"}
    return sheets


def _latest_version(db, rubric_id):
    return db.execute(
        text(
            "SELECT lineage_root_id, cloned_from FROM task_rubric_versions "
            "WHERE rubric_id = :id ORDER BY version DESC LIMIT 1"
        ),
        {"id": rubric_id},
    ).one()


def _assert_links_point_into(db, project_id, source_project_id):
    _run_version_trigger(db)
    db.expire_all()
    sheets = _imported(db, project_id)
    original, clone, orphan = sheets["Erzeugt"], sheets["Freigegeben"], sheets["Waise"]

    assert clone.generation_metadata == {"cloned_from": original.id}
    assert original.generation_metadata == {"model": "m", "superseded_by": clone.id}
    assert orphan.generation_metadata == {"model": "m"}

    assert tuple(_latest_version(db, original.id)) == (original.id, None)
    assert tuple(_latest_version(db, clone.id)) == (original.id, original.id)
    assert tuple(_latest_version(db, orphan.id)) == (orphan.id, None)
    source_ids = {
        s.id for s in db.query(TaskRubric).filter(TaskRubric.project_id == source_project_id)
    }
    assert not source_ids & {original.id, clone.id, orphan.id}


def test_comprehensive_import_keeps_the_lineage_inside_the_project(test_db, source):
    project, _, admin = source
    body = "".join(stream_comprehensive_project_data_json(test_db, project.id))
    new_pid = run_full_project_import(test_db, io.BytesIO(body.encode()), admin.id)[
        "project_id"
    ]
    _assert_links_point_into(test_db, new_pid, project.id)


def test_ndjson_import_keeps_the_lineage_inside_the_project(test_db, source):
    project, _, admin = source
    body = "".join(stream_export_ndjson(test_db, project.id))
    new_pid = run_full_project_import(test_db, io.BytesIO(body.encode()), admin.id)[
        "project_id"
    ]
    _assert_links_point_into(test_db, new_pid, project.id)


def test_nested_import_keeps_the_lineage_inside_the_project(test_db, source):
    project, task, admin = source
    target = Project(id=_uid(), title=f"Ziel {_uid()[:8]}", created_by=admin.id)
    test_db.add(target)
    test_db.commit()
    rubrics = [
        {
            "id": s.id, "title": s.title, "criteria": s.criteria, "total_points": 10,
            "source": s.source, "status": s.status,
            "generation_metadata": s.generation_metadata,
        }
        # The clone first: a link can name a sheet that comes later.
        for s in sorted(
            test_db.query(TaskRubric).filter(TaskRubric.project_id == project.id),
            key=lambda s: s.title != "Freigegeben",
        )
    ]
    body = {"data": [{"id": task.id, "data": {"text": "Fall"}, "rubrics": rubrics}]}
    run_nested_import(test_db, target.id, io.BytesIO(json.dumps(body).encode()), admin.id)
    _assert_links_point_into(test_db, target.id, project.id)
