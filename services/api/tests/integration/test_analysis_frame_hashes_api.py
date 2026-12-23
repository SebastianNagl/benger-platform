"""The frame-hash API: ``POST /api/projects/{id}/analysis-frame-hashes`` queues
a hash-only read of a spec's frame and ``GET .../{id}`` returns it. The worker
body is covered in services/workers/tests/integration/test_analysis_run_e2e.py;
here ``send_task_safe`` is patched so only the endpoints run.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from models import AnalysisFrameHash, AnalysisRun, OrganizationRole
from tests.fixtures.access_keys import make_membership, make_user, seed_world
from tests.fixtures.v1 import make_project, v1_auth

from .test_analysis_runs_api import SPEC

pytestmark = pytest.mark.flags_on("variant_experiments")


@pytest.fixture
async def world(async_test_db):
    db = async_test_db
    w = await seed_world(db, group=False)
    annotator = make_user(name="Annotator")
    db.add(annotator)
    await db.flush()
    db.add(make_membership(annotator.id, w["org"].id, OrganizationRole.ANNOTATOR))
    w["annotator"] = annotator
    w["project"] = await make_project(db, w["admin"].id, org_id=w["org"].id, title="variants")
    other = await seed_world(db, group=False)
    other["project"] = await make_project(db, other["admin"].id, org_id=other["org"].id, title="other")
    w["other"] = other
    await db.commit()
    return w


def _queued(task_id="celery-hash-1"):
    result = MagicMock()
    result.id = task_id
    return patch("routers.analysis.send_task_safe", return_value=result)


async def _start(client, project_id, spec=SPEC):
    return await client.post(f"/api/projects/{project_id}/analysis-frame-hashes", json={"spec": spec})


async def test_start_queues_a_hash_only_read(async_test_client, async_test_db, world):
    project = world["project"]
    with v1_auth(async_test_db, session_user=world["admin"]), _queued() as send:
        r = await _start(async_test_client, project.id)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "pending" and body["frame_hash"] is None
    assert r.headers["location"] == f"/api/projects/{project.id}/analysis-frame-hashes/{body['id']}"
    assert send.call_args.args[0] == "tasks.hash_analysis_frame"
    assert send.call_args.kwargs["args"] == [body["id"]]
    row = (
        await async_test_db.execute(select(AnalysisFrameHash).where(AnalysisFrameHash.id == body["id"]))
    ).scalar_one()
    assert row.celery_task_id == "celery-hash-1" and row.created_by == world["admin"].id
    assert row.spec == SPEC and len(row.spec_hash) == 64 and row.spec_hash == body["spec_hash"]
    # it is not an analysis run: nothing listed, nothing counted
    runs = (await async_test_db.execute(select(AnalysisRun).where(AnalysisRun.project_id == project.id))).all()
    assert runs == []
    with v1_auth(async_test_db, session_user=world["member"]):
        listed = await async_test_client.get(f"/api/projects/{project.id}/analysis-runs")
    assert listed.json() == {"items": [], "total": 0}


async def test_start_needs_admin_rights_and_a_valid_spec(async_test_client, async_test_db, world):
    project = world["project"]
    with _queued() as send:
        with v1_auth(async_test_db, session_user=world["annotator"]):
            denied = await _start(async_test_client, project.id)
        # Contributors read the project in full but do not start reads of it.
        with v1_auth(async_test_db, session_user=world["member"]):
            contributor_denied = await _start(async_test_client, project.id)
        with v1_auth(async_test_db, session_user=world["admin"]):
            invalid = await _start(async_test_client, project.id, spec={"spec_version": 1})
            no_spec = await async_test_client.post(
                f"/api/projects/{project.id}/analysis-frame-hashes", json={}
            )
            unknown = await _start(async_test_client, str(uuid.uuid4()))
        with v1_auth(async_test_db, session_user=world["other"]["admin"]):
            foreign = await _start(async_test_client, project.id)
    assert denied.status_code == 403
    assert contributor_denied.status_code == 403
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "invalid_analysis_spec"
    assert no_spec.status_code == 422 and unknown.status_code == 404
    assert foreign.status_code in (403, 404)
    send.assert_not_called()
    rows = (
        await async_test_db.execute(select(AnalysisFrameHash).where(AnalysisFrameHash.project_id == project.id))
    ).all()
    assert rows == []


async def test_an_unreachable_queue_fails_the_request(async_test_client, async_test_db, world):
    with v1_auth(async_test_db, session_user=world["admin"]), patch(
        "routers.analysis.send_task_safe", side_effect=RuntimeError("broker down at redis://secret")
    ):
        r = await _start(async_test_client, world["project"].id)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "analysis_queue_unavailable"
    row = (
        await async_test_db.execute(
            select(AnalysisFrameHash).where(AnalysisFrameHash.project_id == world["project"].id)
        )
    ).scalar_one()
    assert row.status == "failed" and "secret" not in row.error_message


async def test_read_returns_the_worker_result(async_test_client, async_test_db, world):
    project = world["project"]
    with v1_auth(async_test_db, session_user=world["admin"]), _queued():
        started = (await _start(async_test_client, project.id)).json()
    row = (
        await async_test_db.execute(select(AnalysisFrameHash).where(AnalysisFrameHash.id == started["id"]))
    ).scalar_one()
    row.status, row.frame_hash, row.frame_rows = "completed", "c" * 64, 12
    row.frame_counts = {"observations": 12}
    await async_test_db.commit()
    url = f"/api/projects/{project.id}/analysis-frame-hashes/{started['id']}"
    with v1_auth(async_test_db, session_user=world["member"]):
        r = await async_test_client.get(url)
        missing = await async_test_client.get(f"/api/projects/{project.id}/analysis-frame-hashes/{uuid.uuid4()}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed" and body["frame_hash"] == "c" * 64
    assert body["frame_rows"] == 12 and body["frame_counts"] == {"observations": 12}
    assert body["engine_version"] and body["spec_hash"] == started["spec_hash"]
    assert missing.status_code == 404
    # another project's member cannot read it, not even through their own project's path
    with v1_auth(async_test_db, session_user=world["other"]["admin"]):
        foreign = await async_test_client.get(url)
        crossed = await async_test_client.get(
            f"/api/projects/{world['other']['project'].id}/analysis-frame-hashes/{started['id']}"
        )
    assert foreign.status_code in (403, 404) and crossed.status_code == 404
