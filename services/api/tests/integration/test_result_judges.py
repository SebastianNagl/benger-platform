"""Stored results are labelled with the judge model that graded them.

The case these tests rebuild: migration ``161_retired_model_references``
pointed a saved ``llm_judge_falloesung`` config from the retired gpt-5-nano
to its replacement gpt-6-luna and renamed it "Falllösung LLM Judge
(gpt-6-luna)", while every stored result of the config stayed graded by
gpt-5-nano (``evaluation_judge_runs.judge_model_id`` and the run's
``metric_parameters_snapshot._resolved_judge``). Before, every results view
labelled those gpt-5-nano scores "(gpt-6-luna)"; now each names the judge
that ran, and the config itself keeps gpt-6-luna for new gradings.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from report_snapshot import build_report_snapshot
from tests.integration.test_eval_results_branches import (
    BASE,
    _as_user,
    _make_annotation,
    _make_eval_run,
    _make_generation,
    _make_org,
    _make_owner,
    _make_task_evaluation,
    _setup_project,
)

CFG = "llm_judge_falloesung-moved"
MOVED_NAME = "Falllösung LLM Judge (gpt-6-luna)"
GRADED_NAME = "Falllösung LLM Judge (gpt-5-nano)"
MIXED_NAME = "Falllösung LLM Judge (gpt-5-nano / gpt-6-luna, mixed)"


def _config():
    return {
        "id": CFG,
        "metric": "llm_judge_falloesung",
        "display_name": MOVED_NAME,
        "prediction_fields": ["__all_model__", "human:loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {"judge_model": "gpt-6-luna"},
        "enabled": True,
    }


async def _judge(db, eval_run, judge_model):
    """The run's judge run graded with ``judge_model``, as the worker records
    it (``judge_model_id`` and the snapshot's ``_resolved_judge``)."""
    jr = eval_run._test_judge_run
    jr.judge_model_id = judge_model
    jr.metric_parameters_snapshot = {"judge_model": judge_model, "_resolved_judge": judge_model}
    await db.flush()
    return jr


async def _seed(
    db, *, with_new_judge=False, with_failed_luna=False, with_cancelled_luna=False,
    with_luna_regrade=False, with_new_answers=None,
):
    """A submission and a model answer, both graded by gpt-5-nano under the
    config that now names gpt-6-luna; optionally one more model answer
    graded by gpt-6-luna after the move, a completed gpt-6-luna run whose
    judge call failed on the submission (no result), a gpt-6-luna run
    cancelled after it regraded the submission, or a full regrade of both
    answers by gpt-6-luna. ``with_new_answers`` regenerates the model answer
    and resubmits the submission (the first one withdrawn), both graded by gpt-6-luna ("graded") or
    not graded yet ("ungraded")."""
    owner = await _make_owner(db)
    org = await _make_org(db)
    project, tasks = await _setup_project(db, owner, org, num_tasks=2)
    project.evaluation_config = {"evaluation_configs": [_config()]}
    student = await _make_owner(db, name="Student One", is_superadmin=False)
    ann = await _make_annotation(db, tasks[0], project, student.id)
    metric = lambda v: {"llm_judge_falloesung": v}  # noqa: E731
    submission_field = f"{CFG}|human:loesung|task.musterloesung"
    graded_at = datetime(2026, 11, 1, tzinfo=timezone.utc)

    old_run = await _make_eval_run(db, project, model_id="annotator:Student One")
    old_jr = await _judge(db, old_run, "gpt-5-nano")
    await _make_task_evaluation(
        db, old_run, tasks[0], annotation=ann, judge_run=old_jr,
        field_name=submission_field, created_at=graded_at,
        evaluation_config_id=CFG, metrics=metric(0.8),
    )
    gen, _ = await _make_generation(db, tasks[0], model_id="gpt-4")
    await _make_task_evaluation(
        db, old_run, tasks[0], generation=gen, judge_run=old_jr,
        field_name=f"{CFG}|__all_model__|task.musterloesung",
        created_at=graded_at, evaluation_config_id=CFG, metrics=metric(0.6),
    )
    if with_new_judge:
        new_run = await _make_eval_run(db, project, model_id="gpt-4")
        new_jr = await _judge(db, new_run, "gpt-6-luna")
        gen2, _ = await _make_generation(db, tasks[1], model_id="gpt-4")
        await _make_task_evaluation(
            db, new_run, tasks[1], generation=gen2, judge_run=new_jr,
            field_name=f"{CFG}|__all_model__|task.musterloesung",
            evaluation_config_id=CFG, metrics=metric(0.7),
        )
    if with_failed_luna:
        failed_run = await _make_eval_run(db, project, model_id="annotator:Student One")
        failed_jr = await _judge(db, failed_run, "gpt-6-luna")
        await _make_task_evaluation(
            db, failed_run, tasks[0], annotation=ann, judge_run=failed_jr,
            field_name=submission_field, created_at=graded_at + timedelta(days=1),
            evaluation_config_id=CFG, metrics={"error": "judge API error"},
        )
    if with_cancelled_luna:
        cancelled_run = await _make_eval_run(
            db, project, model_id="annotator:Student One", status="cancelled"
        )
        cancelled_jr = await _judge(db, cancelled_run, "gpt-6-luna")
        await _make_task_evaluation(
            db, cancelled_run, tasks[0], annotation=ann, judge_run=cancelled_jr,
            field_name=submission_field, created_at=graded_at + timedelta(days=2),
            evaluation_config_id=CFG, metrics=metric(0.4),
        )
    if with_luna_regrade:
        regrade_run = await _make_eval_run(db, project, model_id="gpt-4")
        regrade_jr = await _judge(db, regrade_run, "gpt-6-luna")
        await _make_task_evaluation(
            db, regrade_run, tasks[0], annotation=ann, judge_run=regrade_jr,
            field_name=submission_field, created_at=graded_at + timedelta(days=3),
            evaluation_config_id=CFG, metrics=metric(0.5),
        )
        await _make_task_evaluation(
            db, regrade_run, tasks[0], generation=gen, judge_run=regrade_jr,
            field_name=f"{CFG}|__all_model__|task.musterloesung",
            created_at=graded_at + timedelta(days=3),
            evaluation_config_id=CFG, metrics=metric(0.3),
        )
    if with_new_answers:
        later = datetime.now(timezone.utc) + timedelta(days=1)
        new_gen, _ = await _make_generation(db, tasks[0], model_id="gpt-4", created_at=later)
        ann.was_cancelled = True
        await db.flush()
        new_ann = await _make_annotation(db, tasks[0], project, student.id)
        new_ann.created_at = later
        await db.flush()
        if with_new_answers == "graded":
            new_run = await _make_eval_run(db, project, model_id="gpt-4")
            new_jr = await _judge(db, new_run, "gpt-6-luna")
            await _make_task_evaluation(
                db, new_run, tasks[0], annotation=new_ann, judge_run=new_jr,
                field_name=submission_field, created_at=later,
                evaluation_config_id=CFG, metrics=metric(0.5),
            )
            await _make_task_evaluation(
                db, new_run, tasks[0], generation=new_gen, judge_run=new_jr,
                field_name=f"{CFG}|__all_model__|task.musterloesung",
                created_at=later, evaluation_config_id=CFG, metrics=metric(0.3),
            )
    await db.commit()
    return {"owner": owner, "project": project, "tasks": tasks, "student": student}


@pytest.mark.integration
class TestResultJudgesEndpoint:
    @pytest.mark.asyncio
    async def test_lists_the_judges_that_graded_per_config(self, async_test_client, async_test_db):
        s = await _seed(async_test_db, with_new_judge=True)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["configs"] == {
            CFG: [
                {"judge_model_id": "gpt-5-nano", "rows": 2},
                {"judge_model_id": "gpt-6-luna", "rows": 1},
            ]
        }

    @pytest.mark.asyncio
    async def test_a_failed_judge_attempt_names_no_judge(self, async_test_client, async_test_db):
        s = await _seed(async_test_db, with_failed_luna=True)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
            csv_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/by-submission"
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["configs"] == {
            CFG: [{"judge_model_id": "gpt-5-nano", "rows": 2}]
        }
        assert csv_resp.status_code == 200, csv_resp.text
        header = next(csv.reader(io.StringIO(csv_resp.text)))
        assert GRADED_NAME in header
        assert not any("gpt-6-luna" in h for h in header)

    @pytest.mark.asyncio
    async def test_a_cancelled_run_names_the_judge_of_its_shown_scores(
        self, async_test_client, async_test_db
    ):
        s = await _seed(async_test_db, with_cancelled_luna=True)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
            csv_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/by-submission"
            )
        assert resp.status_code == 200, resp.text
        # Current rows: the submission's cell shows the cancelled run's
        # gpt-6-luna score, the model answer's cell its gpt-5-nano score.
        assert resp.json()["configs"] == {
            CFG: [
                {"judge_model_id": "gpt-5-nano", "rows": 1},
                {"judge_model_id": "gpt-6-luna", "rows": 1},
            ]
        }
        assert csv_resp.status_code == 200, csv_resp.text
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        header = rows[0]
        assert MOVED_NAME in header
        assert not any("gpt-5-nano" in h for h in header)
        col = header.index(MOVED_NAME)
        assert [float(r[col]) for r in rows[1:] if r[col]] == [0.4]

    @pytest.mark.asyncio
    async def test_a_full_regrade_names_only_the_new_judge(
        self, async_test_client, async_test_db
    ):
        s = await _seed(async_test_db, with_luna_regrade=True)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
            csv_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/by-submission"
            )
            methods_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/methods"
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["configs"] == {
            CFG: [{"judge_model_id": "gpt-6-luna", "rows": 2}]
        }
        assert csv_resp.status_code == 200, csv_resp.text
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        header = rows[0]
        assert MOVED_NAME in header
        assert not any("gpt-5-nano" in h for h in header)
        col = header.index(MOVED_NAME)
        assert [float(r[col]) for r in rows[1:] if r[col]] == [0.5]
        assert methods_resp.status_code == 200, methods_resp.text
        assert "gpt-5-nano" not in methods_resp.text

    @pytest.mark.asyncio
    async def test_new_answers_graded_by_the_new_judge_name_it_alone(
        self, async_test_client, async_test_db
    ):
        s = await _seed(async_test_db, with_new_answers="graded")
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
            methods_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/methods"
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["configs"] == {
            CFG: [{"judge_model_id": "gpt-6-luna", "rows": 2}]
        }
        assert methods_resp.status_code == 200, methods_resp.text
        assert "gpt-5-nano" not in methods_resp.text

    @pytest.mark.asyncio
    async def test_ungraded_new_answers_name_no_judge(self, async_test_client, async_test_db):
        s = await _seed(async_test_db, with_new_answers="ungraded")
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/result-judges"
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["configs"] == {}

    @pytest.mark.asyncio
    async def test_the_config_keeps_its_replacement_judge(self, async_test_client, async_test_db):
        s = await _seed(async_test_db)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/evaluation-config"
            )
        assert resp.status_code == 200, resp.text
        (cfg,) = resp.json()["evaluation_configs"]
        assert cfg["metric_parameters"]["judge_model"] == "gpt-6-luna"
        assert cfg["display_name"] == MOVED_NAME


@pytest.mark.integration
class TestResultViewsNameTheJudgeThatRan:
    @pytest.mark.asyncio
    async def test_results_file_and_method_list(self, async_test_client, async_test_db):
        s = await _seed(async_test_db)
        with _as_user(s["owner"]):
            csv_resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/results/by-submission"
            )
        assert csv_resp.status_code == 200, csv_resp.text
        header = next(csv.reader(io.StringIO(csv_resp.text)))
        assert GRADED_NAME in header
        assert not any("gpt-6-luna" in h for h in header)

    @pytest.mark.asyncio
    async def test_sample_result_names_the_row_judge(self, async_test_client, async_test_db):
        s = await _seed(async_test_db)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/sample-result?task_id={s['tasks'][0].id}"
                "&model_id=annotator:Student One&include_history=true"
            )
        assert resp.status_code == 200, resp.text
        rows = resp.json()["results"]
        assert rows
        for row in rows:
            assert row["judge_model_id"] == "gpt-5-nano"
            assert row["evaluation_config_label"] == GRADED_NAME

    @pytest.mark.asyncio
    async def test_history_series(self, async_test_client, async_test_db):
        s = await _seed(async_test_db, with_new_judge=True)
        with _as_user(s["owner"]):
            resp = await async_test_client.get(
                f"{BASE}/projects/{s['project'].id}/evaluation-history"
                "?model_ids=gpt-4&metrics=llm_judge_falloesung"
            )
        assert resp.status_code == 200, resp.text
        names = {x["evaluation_config_id"]: x["display_name"] for x in resp.json()["series"]}
        assert names == {CFG: MIXED_NAME}

    @pytest.mark.asyncio
    async def test_field_statistics(self, async_test_client, async_test_db):
        s = await _seed(async_test_db)
        with _as_user(s["owner"]):
            resp = await async_test_client.post(
                f"{BASE}/projects/{s['project'].id}/statistics",
                json={
                    "metrics": ["llm_judge_falloesung"],
                    "aggregation": "field",
                    "methods": ["ci"],
                },
            )
        assert resp.status_code == 200, resp.text
        by_field = resp.json()["by_field"]
        assert by_field
        for field in by_field.values():
            assert field["evaluation_config_id"] == CFG
            assert field["display_name"] == GRADED_NAME


@pytest.mark.integration
class TestReportSnapshot:
    @pytest.mark.asyncio
    async def test_names_the_judge_that_graded(self, async_test_db):
        s = await _seed(async_test_db)
        snap = await async_test_db.run_sync(
            lambda session: build_report_snapshot(session, s["project"].id, report_paper=True)
        )
        cfg = {c["id"]: c for c in snap["configs"]}[CFG]
        assert cfg["judge_model"] == "gpt-5-nano"
        assert cfg["name"] == GRADED_NAME
        (repro,) = [
            c for c in snap["reproducibility"]["evaluation_configs"] if c["id"] == CFG
        ]
        assert repro["name"] == GRADED_NAME

    @pytest.mark.asyncio
    async def test_marks_results_of_both_judges_as_mixed(self, async_test_db):
        s = await _seed(async_test_db, with_new_judge=True)
        snap = await async_test_db.run_sync(build_report_snapshot, s["project"].id)
        cfg = {c["id"]: c for c in snap["configs"]}[CFG]
        assert cfg["judge_model"] == "gpt-5-nano"
        assert cfg["judge_label"].endswith(", mixed")
        assert cfg["name"] == MIXED_NAME

    @pytest.mark.asyncio
    async def test_reads_completed_runs_only(self, async_test_db):
        s = await _seed(async_test_db, with_failed_luna=True, with_cancelled_luna=True)
        snap = await async_test_db.run_sync(build_report_snapshot, s["project"].id)
        cfg = {c["id"]: c for c in snap["configs"]}[CFG]
        assert cfg["judge_model"] == "gpt-5-nano"
        assert cfg["name"] == GRADED_NAME
