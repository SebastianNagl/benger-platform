"""The analysis-run API: spec validation, starting runs, reading runs,
estimates and the frame snapshot, and the /api/v1 read routes.

The worker body is covered in services/workers/tests/integration/
test_analysis_run_e2e.py; here ``send_task_safe`` and the storage URL are
patched so only the endpoints run.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from models import AnalysisEstimate, AnalysisRun, OrganizationRole
from services import api_key_service as svc
from tests.fixtures.access_keys import make_membership, make_user, seed_world
from tests.fixtures.v1 import bearer, make_project, v1_auth

# The feature is behind a platform flag (off by default in the suite).
pytestmark = pytest.mark.flags_on("variant_experiments")

SPEC = {
    "spec_version": 1,
    "name": "role swap",
    "inputs": {"designs": ["role_swap"]},
    "measures": {
        "share": {"kind": "field", "field": "share"},
        "x_p": {"kind": "expression", "expr": "1 * (x_role == 'P')"},
    },
    "estimands": [
        {
            "id": "role",
            "estimator": "fe_ols",
            "outcome": "share",
            "terms": ["x_p"],
            "fixed_effects": [["unit", "system"]],
            "vcov": {"type": "cluster", "by": ["unit"]},
            "contrasts": [{"id": "role", "weights": {"x_p": 1}, "tost": {"margin": 3}}],
        }
    ],
}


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


def _queued(task_id="celery-analysis-1"):
    result = MagicMock()
    result.id = task_id
    return patch("routers.analysis.send_task_safe", return_value=result)


async def _start(client, project_id, spec=SPEC, **extra):
    return await client.post(f"/api/projects/{project_id}/analysis-runs", json={"spec": spec, **extra})


async def _completed_run(db, project, user, estimates=3, frame_key=None) -> AnalysisRun:
    from analysis.spec import normalize_spec, spec_hash

    normalized = normalize_spec(SPEC)
    run = AnalysisRun(
        id=str(uuid.uuid4()), project_id=project.id, created_by=user.id, name="done", status="completed",
        spec=SPEC, normalized_spec=normalized, spec_hash=spec_hash(normalized), spec_version=1,
        engine_version="1.0.0", frame_hash="f" * 64, frame_rows=12, estimates_count=estimates,
        frame_object_key=frame_key, frame_sha256="a" * 64 if frame_key else None,
        warnings=["one warning"], fits=[{"estimand": "role", "scope": "pooled", "rows": 12}],
        library_versions={"numpy": "x"}, frame_counts={"observations": 12},
    )
    db.add(run)
    await db.flush()
    for i in range(estimates):
        db.add(AnalysisEstimate(
            run_id=run.id, position=i, estimand_id="role" if i < 2 else "other", contrast_id="role",
            estimator="fe_ols", kind="linear", outcome="share", scope="pooled" if i == 0 else f"system=s{i}",
            scope_values={} if i == 0 else {"system": f"s{i}"}, status="ok", estimate=-2.5 + i, std_error=0.5,
            p_value=0.01 * (i + 1), ci_level=0.95, ci_lower=-3.0, ci_upper=-2.0, equivalent=True,
            tost=[{"lower": -3, "upper": 3, "equivalent": True}], family="primary" if i == 0 else None,
            p_adjusted=0.03 if i == 0 else None, adjustments=[], n_obs=12, n_clusters=[3], k_params=1,
            conventions={"ssc": "statsmodels"},
        ))
    await db.commit()
    return run


# --------------------------------------------------------------------------- #
# engine and spec validation
# --------------------------------------------------------------------------- #


async def test_engine_info(async_test_client, async_test_db, world):
    with v1_auth(async_test_db, session_user=world["admin"]):
        r = await async_test_client.get("/api/analysis/engine")
    assert r.status_code == 200
    body = r.json()
    assert body["engine_version"] and body["spec_version"] == 1
    assert "fe_ols" in body["estimators"] and "if" in body["expression_functions"]
    assert {"logit", "mixedlm", "bradley_terry", "plackett_luce", "clogit_rank1", "spearman"} <= set(body["estimators"])
    assert body["estimator_conventions"]["mixedlm"]["reml"] is True and "slot" in body["frame_units"]
    assert body["spec_schema"]["title"] == "BenGER analysis spec"
    assert body["default_conventions"]["ssc"] == "statsmodels"


async def test_validate_spec(async_test_client, async_test_db, world):
    with v1_auth(async_test_db, session_user=world["admin"]):
        ok = await async_test_client.post("/api/analysis/specs/validate", json={"spec": SPEC})
        bad = await async_test_client.post(
            "/api/analysis/specs/validate",
            json={"spec": {**SPEC, "measures": {"x": {"kind": "expression", "expr": "open('f')"}}}},
        )
        missing = await async_test_client.post("/api/analysis/specs/validate", json={})
    assert ok.status_code == 200 and ok.json()["valid"] is True
    assert len(ok.json()["spec_hash"]) == 64
    assert ok.json()["normalized_spec"]["estimands"][0]["conventions"]["ssc"] == "statsmodels"
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "invalid_analysis_spec"
    assert any("unknown function" in e for e in bad.json()["detail"]["errors"])
    assert missing.status_code == 422


# --------------------------------------------------------------------------- #
# starting runs
# --------------------------------------------------------------------------- #


async def test_admin_starts_a_run(async_test_client, async_test_db, world):
    project = world["project"]
    with v1_auth(async_test_db, session_user=world["admin"]), _queued() as send:
        r = await _start(async_test_client, project.id, name="first analysis")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "pending" and body["name"] == "first analysis"
    assert r.headers["location"] == f"/api/analysis-runs/{body['id']}"
    send.assert_called_once()
    assert send.call_args.args[0] == "tasks.run_analysis"
    assert send.call_args.kwargs["args"] == [body["id"]]
    run = (await async_test_db.execute(select(AnalysisRun).where(AnalysisRun.id == body["id"]))).scalar_one()
    assert run.celery_task_id == "celery-analysis-1" and run.created_by == world["admin"].id
    assert run.spec == SPEC and run.normalized_spec["estimands"][0]["vcov"]["type"] == "cluster"
    assert run.spec_hash == body["spec_hash"]


async def test_the_spec_name_is_the_default_run_name(async_test_client, async_test_db, world):
    with v1_auth(async_test_db, session_user=world["admin"]), _queued():
        r = await _start(async_test_client, world["project"].id)
    assert r.json()["name"] == "role swap"


async def test_starting_needs_admin_rights_and_a_valid_spec(async_test_client, async_test_db, world):
    project = world["project"]
    with _queued() as send:
        with v1_auth(async_test_db, session_user=world["annotator"]):
            denied = await _start(async_test_client, project.id)
        # Contributors read the project in full but do not start runs.
        with v1_auth(async_test_db, session_user=world["member"]):
            contributor_denied = await _start(async_test_client, project.id)
        with v1_auth(async_test_db, session_user=world["admin"]):
            invalid = await _start(async_test_client, project.id, spec={"spec_version": 1})
            no_spec = await async_test_client.post(f"/api/projects/{project.id}/analysis-runs", json={})
            bad_name = await _start(async_test_client, project.id, name="  ")
            unknown = await _start(async_test_client, str(uuid.uuid4()))
        with v1_auth(async_test_db, session_user=world["other"]["admin"]):
            foreign = await _start(async_test_client, project.id)
    assert denied.status_code == 403
    assert contributor_denied.status_code == 403
    assert invalid.status_code == 422 and invalid.json()["detail"]["errors"]
    assert no_spec.status_code == 422 and bad_name.status_code == 422
    assert unknown.status_code == 404
    assert foreign.status_code in (403, 404)
    send.assert_not_called()
    count = (await async_test_db.execute(select(AnalysisRun).where(AnalysisRun.project_id == project.id))).all()
    assert count == []


async def test_an_unreachable_queue_fails_the_run(async_test_client, async_test_db, world):
    with v1_auth(async_test_db, session_user=world["admin"]), patch(
        "routers.analysis.send_task_safe", side_effect=RuntimeError("broker down at redis://secret")
    ):
        r = await _start(async_test_client, world["project"].id)
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "analysis_queue_unavailable"
    run = (
        await async_test_db.execute(select(AnalysisRun).where(AnalysisRun.project_id == world["project"].id))
    ).scalar_one()
    assert run.status == "failed" and "secret" not in run.error_message


# --------------------------------------------------------------------------- #
# reading runs, estimates and the frame
# --------------------------------------------------------------------------- #


async def test_list_and_read_runs(async_test_client, async_test_db, world):
    run = await _completed_run(async_test_db, world["project"], world["admin"])
    with v1_auth(async_test_db, session_user=world["annotator"]):
        listed = await async_test_client.get(f"/api/projects/{world['project'].id}/analysis-runs")
        one = await async_test_client.get(f"/api/analysis-runs/{run.id}")
    assert listed.status_code == 200 and listed.json()["total"] == 1
    item = listed.json()["items"][0]
    assert item["id"] == run.id and "normalized_spec" not in item
    detail = one.json()
    assert detail["normalized_spec"]["name"] == "role swap" and detail["warnings"] == ["one warning"]
    assert detail["frame_available"] is False and detail["fits"][0]["estimand"] == "role"


async def test_runs_are_invisible_outside_the_project(async_test_client, async_test_db, world):
    run = await _completed_run(async_test_db, world["project"], world["admin"])
    with v1_auth(async_test_db, session_user=world["outsider"]):
        listed = await async_test_client.get(f"/api/projects/{world['project'].id}/analysis-runs")
        one = await async_test_client.get(f"/api/analysis-runs/{run.id}")
        estimates = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates")
        missing = await async_test_client.get(f"/api/analysis-runs/{uuid.uuid4()}")
    assert listed.status_code in (403, 404)
    assert one.status_code == 404 and estimates.status_code == 404 and missing.status_code == 404


async def test_estimates_in_engine_order_with_filters(async_test_client, async_test_db, world):
    run = await _completed_run(async_test_db, world["project"], world["admin"], estimates=4)
    with v1_auth(async_test_db, session_user=world["admin"]):
        everything = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates")
        role = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates", params={"estimand_id": "role"})
        pooled = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates", params={"scope": "pooled", "family": "primary"})
        page = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates", params={"limit": 2, "offset": 1})
    items = everything.json()["items"]
    assert [i["position"] for i in items] == [0, 1, 2, 3]
    # the row id is what a compliance finding's analysis_estimate_id cites
    rows = (
        await async_test_db.execute(
            select(AnalysisEstimate).where(AnalysisEstimate.run_id == run.id).order_by(AnalysisEstimate.position)
        )
    ).scalars().all()
    assert [i["id"] for i in items] == [r.id for r in rows]
    assert items[0]["tost"][0]["equivalent"] is True and items[0]["p_adjusted"] == 0.03
    assert [i["position"] for i in role.json()["items"]] == [0, 1]
    assert [i["position"] for i in pooled.json()["items"]] == [0]
    assert [i["position"] for i in page.json()["items"]] == [1, 2]


async def test_long_data_built_labels_are_selectable(async_test_client, async_test_db, world):
    db = async_test_db
    run = await _completed_run(db, world["project"], world["admin"], estimates=1)
    level = "x" * 600
    scope, contrast = f"fact={level}", f"cond[{level}]:type[{level}]"
    db.add(AnalysisEstimate(
        run_id=run.id, position=1, estimand_id="role", contrast_id=contrast, estimator="fe_ols", kind="linear",
        outcome="share", scope=scope, scope_values={"fact": level}, status="ok", estimate=1.0,
    ))
    await db.commit()
    key = await _key(db, world, ["results:read"])
    params = {"scope": scope, "contrast_id": contrast}
    with v1_auth(db, session_user=world["admin"]):
        full = await async_test_client.get(f"/api/analysis-runs/{run.id}/estimates", params=params)
    with v1_auth(db):
        v1 = await async_test_client.get(f"/api/v1/analysis-runs/{run.id}/estimates", params=params, headers=bearer(key))
    for response in (full, v1):
        assert response.status_code == 200, response.text
        assert [(e["position"], e["scope"]) for e in response.json()["items"]] == [(1, scope)]
    # the v1 schema has no row id
    assert "id" in full.json()["items"][0] and "id" not in v1.json()["items"][0]


async def test_frame_download_needs_admin_rights(async_test_client, async_test_db, world):
    stored = await _completed_run(async_test_db, world["project"], world["admin"], frame_key="analysis/2026/11/f.parquet")
    pending = await _completed_run(async_test_db, world["project"], world["admin"])
    with patch(
        "storage.object_storage.object_storage.get_download_url", return_value="https://storage.example/frame"
    ) as url:
        with v1_auth(async_test_db, session_user=world["annotator"]):
            denied = await async_test_client.get(f"/api/analysis-runs/{stored.id}/frame")
        # The frame is a data export: contributors read the run, not the frame.
        with v1_auth(async_test_db, session_user=world["member"]):
            contributor_denied = await async_test_client.get(f"/api/analysis-runs/{stored.id}/frame")
            contributor_reads = await async_test_client.get(f"/api/analysis-runs/{stored.id}")
        with v1_auth(async_test_db, session_user=world["admin"]):
            redirect = await async_test_client.get(f"/api/analysis-runs/{stored.id}/frame", follow_redirects=False)
            as_json = await async_test_client.get(f"/api/analysis-runs/{stored.id}/frame", params={"json": True})
            not_stored = await async_test_client.get(f"/api/analysis-runs/{pending.id}/frame")
    assert denied.status_code == 403
    assert contributor_denied.status_code == 403
    assert contributor_reads.status_code == 200, contributor_reads.text
    assert redirect.status_code == 302 and redirect.headers["location"] == "https://storage.example/frame"
    assert as_json.json() == {"url": "https://storage.example/frame", "frame_hash": "f" * 64, "frame_sha256": "a" * 64}
    assert not_stored.status_code == 404
    assert url.call_args.args[0] == "analysis/2026/11/f.parquet"
    assert url.call_args.kwargs["response_content_type"] == "application/vnd.apache.parquet"


# --------------------------------------------------------------------------- #
# /api/v1
# --------------------------------------------------------------------------- #


async def _key(db, world, scopes):
    body = {"name": "k", "org_role": "CONTRIBUTOR", "scopes": scopes}
    return (await svc.create_org_key(db, world["admin"].id, world["org"].id, body))[1]


async def test_v1_reads_runs_and_estimates_with_results_read(async_test_client, async_test_db, world):
    db = async_test_db
    first = await _completed_run(db, world["project"], world["admin"], estimates=3)
    second = await _completed_run(db, world["project"], world["admin"], estimates=1)
    key = await _key(db, world, ["results:read"])
    with v1_auth(db):
        c = async_test_client
        page1 = await c.get(f"/api/v1/projects/{world['project'].id}/analysis-runs", params={"limit": 1}, headers=bearer(key))
        assert page1.status_code == 200, page1.text
        cursor = page1.json()["next_cursor"]
        page2 = await c.get(
            f"/api/v1/projects/{world['project'].id}/analysis-runs", params={"limit": 1, "cursor": cursor}, headers=bearer(key)
        )
        run = await c.get(f"/api/v1/analysis-runs/{first.id}", headers=bearer(key))
        est1 = await c.get(f"/api/v1/analysis-runs/{first.id}/estimates", params={"limit": 2}, headers=bearer(key))
        est2 = await c.get(
            f"/api/v1/analysis-runs/{first.id}/estimates",
            params={"limit": 2, "cursor": est1.json()["next_cursor"]},
            headers=bearer(key),
        )
        bad_cursor = await c.get(f"/api/v1/analysis-runs/{first.id}/estimates", params={"cursor": "x"}, headers=bearer(key))
    ids = [page1.json()["items"][0]["id"], page2.json()["items"][0]["id"]]
    assert sorted(ids) == sorted([first.id, second.id]) and page2.json()["next_cursor"] is None
    assert run.json()["normalized_spec"]["name"] == "role swap" and "spec" not in run.json()
    assert [e["position"] for e in est1.json()["items"]] == [0, 1]
    assert [e["position"] for e in est2.json()["items"]] == [2] and est2.json()["next_cursor"] is None
    assert bad_cursor.status_code == 400


async def test_v1_needs_the_scope_and_hides_other_organizations(async_test_client, async_test_db, world):
    db = async_test_db
    run = await _completed_run(db, world["project"], world["admin"])
    without_scope = await _key(db, world, ["projects:read"])
    foreign = await _key(db, world["other"], ["results:read"])
    with v1_auth(db):
        c = async_test_client
        r1 = await c.get(f"/api/v1/analysis-runs/{run.id}", headers=bearer(without_scope))
        r2 = await c.get(f"/api/v1/projects/{world['project'].id}/analysis-runs", headers=bearer(without_scope))
        r3 = await c.get(f"/api/v1/analysis-runs/{run.id}", headers=bearer(foreign))
        r4 = await c.get(f"/api/v1/analysis-runs/{run.id}/estimates", headers=bearer(foreign))
        r5 = await c.get(f"/api/v1/projects/{world['project'].id}/analysis-runs", headers=bearer(foreign))
    assert r1.status_code == 403 and r1.json()["error"]["code"] == "insufficient_scope"
    assert r2.status_code == 403
    assert r3.status_code == 404 and r3.json()["error"]["code"] == "analysis_run_not_found"
    assert r4.status_code == 404 and r5.status_code == 404


# --------------------------------------------------------------------------- #
# lookup tables, cross-project inputs
# --------------------------------------------------------------------------- #

TABLE = {"name": "codes", "description": "a coding", "columns": ["system", "group", "code"],
         "rows": [["sys_a", "a", 1], {"system": "sys_b", "group": "a", "code": 0}]}


async def test_lookup_tables_are_versioned(async_test_client, async_test_db, world):
    from analysis.lookups import lookup_hash

    pid = world["project"].id
    base = f"/api/projects/{pid}/analysis-lookups"
    with v1_auth(async_test_db, session_user=world["admin"]):
        first = await async_test_client.post(base, json=TABLE)
        second = await async_test_client.post(base, json={**TABLE, "rows": [["sys_a", "a", 2]]})
        invalid = await async_test_client.post(
            base, json={"name": "bad name", "columns": ["a", "a"], "rows": [[1, [1]]]}
        )
        listed = await async_test_client.get(base)
        one = await async_test_client.get(f"{base}/codes/versions/1")
        missing = await async_test_client.get(f"{base}/codes/versions/9")
    with v1_auth(async_test_db, session_user=world["annotator"]):
        denied = await async_test_client.post(base, json=TABLE)
        readable = await async_test_client.get(base)
    with v1_auth(async_test_db, session_user=world["outsider"]):
        hidden = await async_test_client.get(base)
    assert first.status_code == 201, first.text
    assert first.json()["version"] == 1 and second.json()["version"] == 2
    assert first.headers["location"] == f"{base}/codes/versions/1"
    assert first.json()["content_hash"] == lookup_hash(TABLE["columns"], [["sys_a", "a", 1], ["sys_b", "a", 0]])
    assert first.json()["row_count"] == 2 and "rows" not in first.json()
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "invalid_lookup_table"
    errors = " ".join(invalid.json()["detail"]["errors"])
    assert "/name" in errors and "column names repeat" in errors
    assert [(i["name"], i["version"]) for i in listed.json()["items"]] == [("codes", 2), ("codes", 1)]
    assert one.json()["rows"] == [["sys_a", "a", 1], ["sys_b", "a", 0]]
    assert missing.status_code == 404
    assert denied.status_code == 403 and readable.status_code == 200
    assert hidden.status_code in (403, 404)


def _lookup_spec(table):
    return {**SPEC, "lookups": [{"id": "codes", "table": table, "keys": {"system": "system"}, "columns": {"code": "code"}}]}


async def test_a_run_checks_its_stored_lookups(async_test_client, async_test_db, world):
    pid = world["project"].id
    with v1_auth(async_test_db, session_user=world["admin"]), _queued() as send:
        created = await async_test_client.post(f"/api/projects/{pid}/analysis-lookups", json=TABLE)
        digest = created.json()["content_hash"]
        ok = await _start(async_test_client, pid, spec=_lookup_spec({"name": "codes", "version": 1, "content_hash": digest}))
        missing = await _start(async_test_client, pid, spec=_lookup_spec({"name": "codes", "version": 3}))
        wrong = await _start(async_test_client, pid, spec=_lookup_spec({"name": "codes", "version": 1, "content_hash": "0" * 64}))
        bad_col = await _start(
            async_test_client, pid,
            spec={**_lookup_spec({"name": "codes", "version": 1}), "lookups": [
                {"id": "codes", "table": {"name": "codes", "version": 1}, "keys": {"system": "nope"}, "columns": {"code": "code"}}]},
        )
    assert ok.status_code == 202, ok.text
    assert send.call_count == 1
    assert missing.status_code == 422 and "does not exist" in missing.json()["detail"]["errors"][0]
    assert wrong.status_code == 422 and "content_hash" in wrong.json()["detail"]["errors"][0]
    assert bad_col.status_code == 422 and "no column(s) nope" in bad_col.json()["detail"]["errors"][0]


async def test_cross_project_inputs_need_content_access(async_test_client, async_test_db, world):
    db = async_test_db
    sibling = await make_project(db, world["admin"].id, org_id=world["org"].id, title="sibling")
    await db.commit()
    pid = world["project"].id

    def spec_reading(project_id):
        return {**SPEC, "inputs": {"designs": ["role_swap"], "projects": [{"project_id": project_id, "designs": ["d2"]}]}}

    with _queued() as send:
        with v1_auth(db, session_user=world["admin"]):
            ok = await _start(async_test_client, pid, spec=spec_reading(sibling.id))
            foreign = await _start(async_test_client, pid, spec=spec_reading(world["other"]["project"].id))
            unknown = await _start(async_test_client, pid, spec=spec_reading(str(uuid.uuid4())))
        restricted = (await svc.create_personal_key(
            db, world["admin"].id, {"name": "k", "scopes": ["evaluations:run"], "project_ids": [pid]}
        ))[1]
        # the key gate authenticates keys on the full API (no session override)
        by_key = await async_test_client.post(
            f"/api/projects/{pid}/analysis-runs", json={"spec": spec_reading(sibling.id)}, headers=bearer(restricted)
        )
        allowed_key = (await svc.create_personal_key(
            db, world["admin"].id, {"name": "k2", "scopes": ["evaluations:run"], "project_ids": [pid, sibling.id]}
        ))[1]
        by_wider_key = await async_test_client.post(
            f"/api/projects/{pid}/analysis-runs", json={"spec": spec_reading(sibling.id)}, headers=bearer(allowed_key)
        )
    assert ok.status_code == 202, ok.text
    for denied in (foreign, unknown, by_key):
        assert denied.status_code == 403, denied.text
        assert denied.json()["detail"]["code"] == "analysis_input_forbidden"
    assert by_wider_key.status_code == 202, by_wider_key.text
    assert send.call_count == 2


def _reading(run, *, inputs=None, lookup_owner=None):
    spec = dict(run.normalized_spec)
    if inputs:
        spec["inputs"] = {"designs": ["role_swap"], "projects": [{"project_id": p, "designs": ["d"]} for p in inputs]}
    if lookup_owner:
        spec["lookups"] = [{"id": "codes", "table": {"name": "codes", "version": 1, "project_id": lookup_owner},
                            "keys": {"system": "system"}, "columns": {"code": "code"}}]
    run.normalized_spec = spec


async def test_the_frame_of_a_cross_project_run_needs_access_to_every_project(async_test_client, async_test_db, world):
    db = async_test_db
    sibling = await make_project(db, world["admin"].id, org_id=world["org"].id, title="sibling")
    foreign = world["other"]["project"].id
    run = await _completed_run(db, world["project"], world["admin"], frame_key="analysis/2026/11/x.parquet")
    _reading(run, inputs=[sibling.id])
    run.resolved_inputs = {"projects": [sibling.id], "lookups": []}
    via_lookup = await _completed_run(db, world["project"], world["admin"], frame_key="analysis/2026/11/y.parquet")
    _reading(via_lookup, lookup_owner=foreign)
    await db.commit()
    with patch("storage.object_storage.object_storage.get_download_url", return_value="https://storage.example/f"):
        with v1_auth(db, session_user=world["admin"]):
            own = await async_test_client.get(f"/api/analysis-runs/{run.id}/frame", params={"json": True})
            detail = await async_test_client.get(f"/api/analysis-runs/{run.id}")
            lookup_frame = await async_test_client.get(f"/api/analysis-runs/{via_lookup.id}/frame")
        with v1_auth(db, session_user=world["annotator"]):
            annotator_frame = await async_test_client.get(f"/api/analysis-runs/{run.id}/frame")
        with v1_auth(db, session_user=world["superadmin"]):
            allowed = await async_test_client.get(f"/api/analysis-runs/{via_lookup.id}/frame", params={"json": True})
    assert own.status_code == 200 and own.json()["url"] == "https://storage.example/f"
    assert detail.json()["resolved_inputs"]["projects"] == [sibling.id]
    assert lookup_frame.status_code == 404
    assert annotator_frame.status_code == 403
    assert allowed.status_code == 200 and allowed.json()["url"] == "https://storage.example/f"


async def test_a_cross_project_run_is_read_only_with_access_to_every_input_project(
    async_test_client, async_test_db, world
):
    db = async_test_db
    pid = world["project"].id
    sibling = await make_project(db, world["admin"].id, org_id=world["org"].id, title="sibling")
    foreign = world["other"]["project"].id
    plain = await _completed_run(db, world["project"], world["admin"])
    readable = await _completed_run(db, world["project"], world["admin"])
    _reading(readable, inputs=[sibling.id], lookup_owner=sibling.id)
    by_input = await _completed_run(db, world["project"], world["admin"])
    _reading(by_input, inputs=[sibling.id, foreign])
    by_lookup = await _completed_run(db, world["project"], world["admin"])
    _reading(by_lookup, lookup_owner=foreign)
    await db.commit()
    key = await _key(db, world, ["results:read"])
    hidden = (by_input, by_lookup)
    with v1_auth(db, session_user=world["admin"]):
        listed = (await async_test_client.get(f"/api/projects/{pid}/analysis-runs")).json()
        paged = (await async_test_client.get(f"/api/projects/{pid}/analysis-runs", params={"limit": 1, "offset": 1})).json()
        reads = [await async_test_client.get(f"/api/analysis-runs/{r.id}{tail}") for r in hidden for tail in ("", "/estimates")]
        ok = [await async_test_client.get(f"/api/analysis-runs/{readable.id}{tail}") for tail in ("", "/estimates")]
    with v1_auth(db):
        v1_list = (await async_test_client.get(f"/api/v1/projects/{pid}/analysis-runs", headers=bearer(key))).json()
        v1_reads = [
            await async_test_client.get(f"/api/v1/analysis-runs/{r.id}{tail}", headers=bearer(key))
            for r in hidden for tail in ("", "/estimates")
        ]
        v1_ok = await async_test_client.get(f"/api/v1/analysis-runs/{readable.id}/estimates", headers=bearer(key))
    with v1_auth(db, session_user=world["superadmin"]):
        everything = (await async_test_client.get(f"/api/projects/{pid}/analysis-runs")).json()
        super_reads = [await async_test_client.get(f"/api/analysis-runs/{r.id}/estimates") for r in hidden]
    assert sorted(i["id"] for i in listed["items"]) == sorted([plain.id, readable.id]) and listed["total"] == 2
    assert len(paged["items"]) == 1 and paged["total"] == 2
    assert [r.status_code for r in reads] == [404] * 4
    assert [r.status_code for r in ok] == [200, 200] and len(ok[1].json()["items"]) == 3
    assert sorted(i["id"] for i in v1_list["items"]) == sorted([plain.id, readable.id])
    assert [r.status_code for r in v1_reads] == [404] * 4
    assert all(r.json()["error"]["code"] == "analysis_run_not_found" for r in v1_reads)
    assert v1_ok.status_code == 200 and len(v1_ok.json()["items"]) == 3
    assert everything["total"] == 4
    assert [r.status_code for r in super_reads] == [200, 200]


async def test_a_run_stays_readable_after_its_input_project_is_purged(async_test_client, async_test_db, world):
    from datetime import datetime, timezone

    from project_purge import purge_project_data

    db = async_test_db
    pid = world["project"].id
    foreign = world["other"]["project"]
    sibling = await make_project(db, world["admin"].id, org_id=world["org"].id, title="sibling")
    orphaned = await _completed_run(db, world["project"], world["admin"], frame_key="analysis/2026/11/p.parquet")
    _reading(orphaned, inputs=[foreign.id], lookup_owner=foreign.id)
    behind_deleted = await _completed_run(db, world["project"], world["admin"])
    _reading(behind_deleted, inputs=[sibling.id])
    now = datetime.now(timezone.utc)
    foreign.deleted_at = now
    sibling.deleted_at = now
    await db.commit()
    await db.run_sync(lambda s: purge_project_data(s, foreign.id))
    await db.commit()
    key = await _key(db, world, ["results:read"])
    with v1_auth(db, session_user=world["admin"]):
        listed = (await async_test_client.get(f"/api/projects/{pid}/analysis-runs")).json()
        detail = await async_test_client.get(f"/api/analysis-runs/{orphaned.id}")
        estimates = await async_test_client.get(f"/api/analysis-runs/{orphaned.id}/estimates")
        hidden = await async_test_client.get(f"/api/analysis-runs/{behind_deleted.id}")
    with v1_auth(db):
        v1_list = (await async_test_client.get(f"/api/v1/projects/{pid}/analysis-runs", headers=bearer(key))).json()
        v1_detail = await async_test_client.get(f"/api/v1/analysis-runs/{orphaned.id}", headers=bearer(key))
        v1_hidden = await async_test_client.get(f"/api/v1/analysis-runs/{behind_deleted.id}", headers=bearer(key))
    with v1_auth(db, session_user=world["superadmin"]):
        super_hidden = await async_test_client.get(f"/api/analysis-runs/{behind_deleted.id}")
    warning = f"frame deleted: input project {foreign.id} was purged"
    assert [i["id"] for i in listed["items"]] == [orphaned.id] and listed["total"] == 1
    assert detail.status_code == 200 and warning in detail.json()["warnings"]
    assert detail.json()["frame_available"] is False
    assert estimates.status_code == 200 and len(estimates.json()["items"]) == 3
    assert hidden.status_code == 404
    assert [i["id"] for i in v1_list["items"]] == [orphaned.id]
    assert v1_detail.status_code == 200 and warning in v1_detail.json()["warnings"]
    assert v1_hidden.status_code == 404
    assert super_hidden.status_code == 200
