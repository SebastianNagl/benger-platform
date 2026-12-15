"""Penalty lines of grading sheets survive a project export and import.

The full export formats (comprehensive JSON and NDJSON) carry each sheet's
``penalties`` and the import stores them in their normal form. A nested
(per-task) import validates them: a document that breaks the contract (a
hand-edited export, an anchor naming no step of the sheet's own outline) is
left out with a warning, a sheet without lines keeps none.
"""

from __future__ import annotations

import io
import json
import logging
import uuid

import pytest

from project_models import Project, ProjectOrganization, Task, TaskRubric
from routers.projects._export_stream import (
    stream_comprehensive_project_data_json,
    stream_export_ndjson,
)
from routers.projects._import_stream import run_full_project_import, run_nested_import

pytestmark = pytest.mark.integration

STORED = {
    "version": 1,
    "lines": [
        {
            "key": "p1",
            "text": "Unzulässige Sanktion gefordert",
            "points": 0,
            "mode": "fixed",
            "knockout": True,
            "boundary": None,
            "hints": ["Todesstrafe"],
            "anchor": None,
        },
        {
            "key": "p4",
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


def _uid() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def source(test_db, test_users, test_org):
    admin = test_users[0]
    project = Project(id=_uid(), title=f"Abzüge {_uid()[:8]}", created_by=admin.id)
    test_db.add(project)
    test_db.flush()
    test_db.add(
        ProjectOrganization(
            id=_uid(),
            project_id=project.id,
            organization_id=test_org.id,
            assigned_by=admin.id,
        )
    )
    task = Task(
        id=_uid(),
        project_id=project.id,
        inner_id=1,
        data={"text": "Fall"},
        created_by=admin.id,
    )
    test_db.add(task)
    test_db.flush()
    for title, penalties in (("Mit Abzügen", STORED), ("Ohne", None)):
        test_db.add(
            TaskRubric(
                id=_uid(),
                task_id=task.id,
                project_id=project.id,
                title=title,
                criteria={"s01": {"name": "A", "rubric": "r", "max_score": 10}},
                total_points=10,
                source="human",
                status="candidate",
                penalties=penalties,
                created_by=admin.id,
            )
        )
    test_db.commit()
    return project, task, admin


def _penalties_by_title(db, project_id):
    db.expire_all()
    return {
        s.title: s.penalties
        for s in db.query(TaskRubric).filter(TaskRubric.project_id == project_id)
    }


@pytest.mark.parametrize(
    "export", [stream_comprehensive_project_data_json, stream_export_ndjson]
)
def test_a_full_import_keeps_the_lines(test_db, source, export):
    project, _, admin = source
    body = "".join(export(test_db, project.id))
    new_pid = run_full_project_import(test_db, io.BytesIO(body.encode()), admin.id)[
        "project_id"
    ]
    assert _penalties_by_title(test_db, new_pid) == {
        "Mit Abzügen": STORED,
        "Ohne": None,
    }


def test_a_nested_import_normalizes_valid_lines_and_drops_broken_ones(
    test_db, source, caplog
):
    project, task, admin = source
    target = Project(id=_uid(), title=f"Ziel {_uid()[:8]}", created_by=admin.id)
    test_db.add(target)
    test_db.commit()

    def sheet(title, penalties, structure=None):
        return {
            "id": _uid(),
            "title": title,
            "total_points": 10,
            "source": "human",
            "status": "candidate",
            "penalties": penalties,
            "structure": structure,
            "criteria": {"s01": {"name": "A", "rubric": "r", "max_score": 10}},
        }

    outline = {
        "version": 1,
        "nodes": [
            {
                "id": "n1",
                "level": 0,
                "kind": "step",
                "title": "Kaufvertrag",
                "key": "s01_kaufvertrag",
                "max_score": 4,
            },
            {
                "id": "n2",
                "level": 0,
                "kind": "step",
                "title": "Übereignung",
                "key": "s02_uebereignung",
                "max_score": 6,
            },
        ],
    }

    def anchored(step_key):
        return {
            "version": 1,
            "lines": [
                {
                    "text": "Trennungsprinzip",
                    "knockout": True,
                    "anchor": {"step_key": step_key, "step_title": "von Hand"},
                }
            ],
        }

    rubrics = [
        sheet("Gültig", {"lines": [{"text": " Kardinalfehler ", "points": 2}]}),
        sheet("Kaputt", {"version": 1, "lines": [{"text": "x", "points": -3}]}),
        sheet("Leer", {"version": 1, "lines": []}),
        sheet("Ohne", None),
        sheet("Verankert", anchored("s02_uebereignung"), outline),
        sheet("Falscher Schritt", anchored("s05_weg"), outline),
        sheet("Ohne Gliederung", anchored("s02_uebereignung")),
    ]
    body = {"data": [{"id": task.id, "data": {"text": "Fall"}, "rubrics": rubrics}]}
    with caplog.at_level(logging.WARNING):
        run_nested_import(
            test_db, target.id, io.BytesIO(json.dumps(body).encode()), admin.id
        )
    assert _penalties_by_title(test_db, target.id) == {
        "Gültig": {
            "version": 1,
            "lines": [
                {
                    "key": "p1",
                    "text": "Kardinalfehler",
                    "points": 2,
                    "mode": "fixed",
                    "knockout": False,
                    "boundary": None,
                    "hints": [],
                    "anchor": None,
                }
            ],
        },
        "Kaputt": None,
        "Leer": None,
        "Ohne": None,
        "Verankert": {
            "version": 1,
            "lines": [
                {
                    "key": "p1",
                    "text": "Trennungsprinzip",
                    "points": 0,
                    "mode": "fixed",
                    "knockout": True,
                    "boundary": None,
                    "hints": [],
                    "anchor": {
                        "step_key": "s02_uebereignung",
                        "step_title": "Übereignung",
                    },
                }
            ],
        },
        "Falscher Schritt": None,
        "Ohne Gliederung": None,
    }
    assert any(
        "dropping its penalty lines" in record.getMessage()
        and "points must be 0 to 1000" in record.getMessage()
        for record in caplog.records
    )
    assert any(
        "dropping its penalty lines" in record.getMessage()
        and "(s05_weg) is not a step of the outline" in record.getMessage()
        for record in caplog.records
    )
