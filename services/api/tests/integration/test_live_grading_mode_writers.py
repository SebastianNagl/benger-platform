"""The live grading mode on both platform writers of ``evaluation_config``
(core 2.143): the eval-config PUT and the project PATCH accept the two modes
only, and every switch lands in the server-owned
``live_grading_mode_history`` with who and when; a body cannot forge it."""

from __future__ import annotations

import pytest

from live_grading_mode import HISTORY_KEY, MODE_KEY
from project_models import Project
from tests.integration.test_rubric_mirror_grade_key import (
    BASE,
    _as_user,
    _make_exam,
    _make_user,
    _seed_project,
    _stored_config,
)


def _put(client, auth_headers, project_id, body):
    return client.put(f"{BASE}/projects/{project_id}/evaluation-config", json=body,
                      headers=auth_headers["admin"])


def _config(test_db, project_id):
    test_db.expire_all()
    return test_db.query(Project).filter(Project.id == project_id).one().evaluation_config or {}


@pytest.mark.integration
class TestEvalConfigPut:
    def test_a_switch_is_stored_and_recorded(self, client, test_db, test_users, auth_headers, test_org):
        project = _seed_project(test_db, test_users, test_org, {})
        resp = _put(client, auth_headers, project.id,
                    {MODE_KEY: "one_pass", HISTORY_KEY: [{"forged": True}]})
        assert resp.status_code == 200, resp.text
        stored = _config(test_db, project.id)
        assert stored[MODE_KEY] == "one_pass"
        [entry] = stored[HISTORY_KEY]
        assert (entry["from"], entry["to"]) == ("two_pass", "one_pass")
        assert entry["changed_by"] == str(test_users[0].id) and entry["changed_at"]

        # A save that leaves the mode alone adds nothing.
        assert _put(client, auth_headers, project.id, {"runs_per_task": 2}).status_code == 200
        assert len(_config(test_db, project.id)[HISTORY_KEY]) == 1
        # Back to two passes: recorded too.
        assert _put(client, auth_headers, project.id, {MODE_KEY: "two_pass"}).status_code == 200
        assert [e["to"] for e in _config(test_db, project.id)[HISTORY_KEY]] == ["one_pass", "two_pass"]

    def test_an_unknown_mode_writes_nothing(self, client, test_db, test_users, auth_headers, test_org):
        project = _seed_project(test_db, test_users, test_org, {})
        resp = _put(client, auth_headers, project.id, {MODE_KEY: "fast"})
        assert resp.status_code == 422
        assert "live_grading_mode must be one of" in resp.text
        assert MODE_KEY not in _config(test_db, project.id)


@pytest.mark.integration
class TestProjectPatch:
    @pytest.mark.asyncio
    async def test_the_patch_records_a_switch(self, async_test_client, async_test_db):
        owner = await _make_user(async_test_db)
        project = await _make_exam(async_test_db, owner, {"runs_per_task": 1})
        project_id, owner_id = project.id, owner.id
        await async_test_db.commit()
        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}", json={"evaluation_config": {MODE_KEY: "one_pass"}}
            )
            assert resp.status_code == 200, resp.text
            bad = await async_test_client.patch(
                f"/api/projects/{project_id}", json={"evaluation_config": {MODE_KEY: "fast"}}
            )
            assert bad.status_code == 422
        config = await _stored_config(async_test_db, project_id)
        assert config[MODE_KEY] == "one_pass" and config["runs_per_task"] == 1
        [entry] = config[HISTORY_KEY]
        assert entry["to"] == "one_pass" and entry["changed_by"] == owner_id
