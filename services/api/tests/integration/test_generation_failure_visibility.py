"""Failed and cut-off generations are visible where results are read.

In the Qwen/Qwen4-35B-A3B benchmark of 2026-12-12, 174 of 581 ZJS Fälle cells
reasoned until max_tokens and gave no answer, and 23 answers stopped
mid-sentence at max_tokens. The results grid showed the first as "n/a", like
a cell never generated, and the second as ordinary scores; the generation
result view kept no usage, finish reason or reasoning of a failed call; and
the cost estimate priced the model at 60 % of the project's 4,000 default
(2,400 tokens) while it used a median of 41,619. These tests cover:

* the project results grid: ``failed_generations`` and ``truncated_models``
  per task, ``no_answer`` and ``truncated`` per model;
* ``/generation-tasks/generation-result``: ``failure_details``,
  ``failure_reasoning`` and ``failed_attempts`` of a failed job,
  ``finish_reason`` and ``truncated`` of an answer; the generation grid's
  ``truncated`` per cell;
* a retry, which clears the latest failure but keeps ``failed_attempts``;
* the generation cost estimate from a model's earlier calls.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from models import Generation, ResponseGeneration
from project_models import Task
from tests.integration.test_cost_estimate_branches import (
    _as_user as _cost_as_user,
    _per_model,
    _post,
    _seed_model,
    _seed_project,
    _seed_user,
)
from tests.integration.test_eval_results_branches import (
    BASE,
    _as_user,
    _make_eval_run,
    _make_generation,
    _make_org,
    _make_owner,
    _make_task_evaluation,
    _setup_project,
)

CFG = "llm_judge_custom-fallloesung"
REASONING = "Zunächst ist zu prüfen, ob ein Anspruch besteht. " * 50
FAILURE = {
    "finish_reason": "length",
    "truncated": True,
    "max_tokens": 64000,
    "usage": {
        "prompt_tokens": 2279,
        "completion_tokens": 64000,
        "total_tokens": 66279,
        "reasoning_tokens": 64000,
        "cost_usd": 0.0232,
    },
    "reasoning_chars": len(REASONING),
    "error_type": None,
    "response_time_ms": 412000,
    "run_index": 0,
}
ATTEMPT = {**FAILURE, "failed_at": "2026-12-12T10:00:00+00:00"}
ERROR = "AI service returned an empty answer for gpt-4; the model returned only reasoning (2500 chars)"


def _configs():
    return {
        "evaluation_configs": [
            {
                "id": CFG, "metric": "llm_judge_custom",
                "display_name": "Falllösung judge",
                "prediction_fields": ["__all_model__"],
                "reference_fields": ["task.musterloesung"],
                "enabled": True,
            }
        ]
    }


def _failed_job(task, *, model_id="gpt-4", structure_key="fallloesung", created_at=None):
    return ResponseGeneration(
        id=str(uuid.uuid4()),
        project_id=task.project_id,
        task_id=task.id,
        model_id=model_id,
        structure_key=structure_key,
        status="failed",
        error_message=ERROR,
        failure_details=FAILURE,
        failure_reasoning=REASONING,
        failed_attempts=[ATTEMPT],
        created_by=task.created_by,
        **({"created_at": created_at} if created_at else {}),
    )


async def _seed_grid(db):
    """Three tasks, one model:

    * task 0: a scored answer cut off at max_tokens (0.3);
    * task 1: a scored complete answer (0.7) and an older failed job of the
      same cell, superseded by it;
    * task 2: a failed job only, the model gave no answer.
    """
    owner = await _make_owner(db)
    org = await _make_org(db)
    project, tasks = await _setup_project(db, owner, org, num_tasks=3)
    project.evaluation_config = _configs()
    project.generation_config = {
        "prompt_structures": {
            "fallloesung": {"name": "Falllösung", "system_prompt": "S", "instruction_prompt": "$q"}
        },
        "selected_configuration": {"models": ["gpt-4"]},
    }
    now = datetime.now(timezone.utc)
    run = await _make_eval_run(db, project)

    gen_cut, _ = await _make_generation(db, tasks[0], structure_key="fallloesung")
    gen_cut.truncated = True
    gen_cut.finish_reason = "length"
    await _make_task_evaluation(
        db, run, tasks[0], generation=gen_cut, field_name="__all_model__",
        metrics={"score": 0.3}, evaluation_config_id=CFG,
    )

    db.add(_failed_job(tasks[1], created_at=now - timedelta(hours=2)))
    gen_ok, _ = await _make_generation(db, tasks[1], structure_key="fallloesung")
    await _make_task_evaluation(
        db, run, tasks[1], generation=gen_ok, field_name="__all_model__",
        metrics={"score": 0.7}, evaluation_config_id=CFG,
    )

    db.add(_failed_job(tasks[2]))
    await db.commit()
    return owner, project, tasks


def _task(body, task_id):
    return next(t for t in body["tasks"] if t["task_id"] == task_id)


@pytest.mark.asyncio
async def test_results_grid_marks_no_answer_and_cut_off(async_test_client, async_test_db):
    owner, project, tasks = await _seed_grid(async_test_db)
    with _as_user(owner):
        resp = await async_test_client.get(
            f"{BASE}/projects/{project.id}/results/by-task-model?evaluation_config_id={CFG}"
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    cut, answered, failed = (_task(body, t.id) for t in tasks)
    assert cut["scores"]["gpt-4"] == 0.3
    assert cut["truncated_models"] == ["gpt-4"]
    assert cut["failed_generations"] == {}

    # The failed job was superseded by a later answer: no failure shown.
    assert answered["scores"]["gpt-4"] == 0.7
    assert answered["truncated_models"] == []
    assert answered["failed_generations"] == {}

    assert "gpt-4" not in failed["scores"]
    assert failed["failed_generations"] == {
        "gpt-4": {
            "error_message": ERROR,
            "structure_key": "fallloesung",
            "finish_reason": "length",
            "truncated": True,
        }
    }

    summary = body["summary"]["gpt-4"]
    assert summary["count"] == 2
    assert summary["no_answer"] == 1
    assert summary["truncated"] == 1


@pytest.mark.asyncio
async def test_results_grid_history_mode_marks_cut_off(async_test_client, async_test_db):
    owner, project, tasks = await _seed_grid(async_test_db)
    with _as_user(owner):
        resp = await async_test_client.get(
            f"{BASE}/projects/{project.id}/results/by-task-model"
            f"?evaluation_config_id={CFG}&include_history=true"
        )
    assert resp.status_code == 200, resp.text
    assert _task(resp.json(), tasks[0].id)["truncated_models"] == ["gpt-4"]


@pytest.mark.asyncio
async def test_generation_result_carries_failure_record(async_test_client, async_test_db):
    owner, project, tasks = await _seed_grid(async_test_db)
    with _as_user(owner):
        resp = await async_test_client.get(
            f"/api/generation-tasks/generation-result?task_id={tasks[2].id}&model_id=gpt-4"
        )
    assert resp.status_code == 200, resp.text
    (result,) = resp.json()["results"]
    assert result["status"] == "failed"
    assert result["error_message"] == ERROR
    assert result["failure_details"] == FAILURE
    assert result["failure_reasoning"] == REASONING
    assert result["failed_attempts"] == [ATTEMPT]


@pytest.mark.asyncio
async def test_retry_keeps_the_failed_attempts(async_test_client, async_test_db):
    """The benchmark retried its failed cells; the usage and cost of the
    first, failed call must outlive the retry that clears the latest
    failure."""
    owner, project, tasks = await _seed_grid(async_test_db)
    job_id = (
        await async_test_db.execute(
            select(ResponseGeneration.id).where(ResponseGeneration.task_id == tasks[2].id)
        )
    ).scalar_one()
    with _as_user(owner), patch("routers.generation.celery_app", MagicMock()):
        resp = await async_test_client.post(f"/api/generation/{job_id}/retry")
    assert resp.status_code == 200, resp.text
    async_test_db.expire_all()
    job = await async_test_db.get(ResponseGeneration, job_id)
    assert job.status == "running"
    assert job.failure_details is None
    assert job.failed_attempts == [ATTEMPT]


@pytest.mark.asyncio
async def test_generation_result_and_grid_mark_cut_off_answers(async_test_client, async_test_db):
    owner, project, tasks = await _seed_grid(async_test_db)
    with _as_user(owner):
        cut = await async_test_client.get(
            f"/api/generation-tasks/generation-result?task_id={tasks[0].id}&model_id=gpt-4"
        )
        complete = await async_test_client.get(
            f"/api/generation-tasks/generation-result?task_id={tasks[1].id}&model_id=gpt-4"
        )
        grid = await async_test_client.get(
            f"/api/generation-tasks/projects/{project.id}/task-status?page_size=50"
        )
    for resp in (cut, complete, grid):
        assert resp.status_code == 200, resp.text
    cut_result = cut.json()["results"][0]["result"]
    assert cut_result["truncated"] is True
    assert cut_result["finish_reason"] == "length"
    assert complete.json()["results"][0]["result"]["truncated"] is False

    cells = {
        t["id"]: [s for s in t["generation_status"].get("gpt-4", []) if s["status"]]
        for t in grid.json()["tasks"]
    }
    assert [s["truncated"] for s in cells[tasks[0].id]] == [True]
    assert [s["truncated"] for s in cells[tasks[1].id]] == [False]
    assert [(s["status"], s["truncated"]) for s in cells[tasks[2].id]] == [("failed", False)]


# ---------------------------------------------------------------------------
# Cost estimate from a model's earlier calls
# ---------------------------------------------------------------------------
async def _answers(db, project, model_id, outputs, *, failed_outputs=()):
    """Completed answers with the given output token counts on the project's
    tasks, and jobs whose failed calls recorded their usage (one list of
    output token counts per job; a job a retry answered is completed)."""
    task_ids = (
        await db.execute(
            select(Task.id).where(Task.project_id == project.id).order_by(Task.inner_id)
        )
    ).scalars().all()
    for i, output in enumerate(outputs):
        rg = ResponseGeneration(
            id=str(uuid.uuid4()), project_id=project.id, task_id=task_ids[i % len(task_ids)],
            model_id=model_id, status="completed", created_by=project.created_by,
        )
        db.add(rg)
        await db.flush()
        db.add(Generation(
            id=str(uuid.uuid4()), generation_id=rg.id, task_id=rg.task_id,
            model_id=model_id, run_index=0, case_data="{}", response_content="x",
            status="completed", input_tokens=100, output_tokens=output,
            usage_stats={"prompt_tokens": 100, "completion_tokens": output,
                         "total_tokens": 100 + output},
        ))
    for i, (status, attempts) in enumerate(failed_outputs):
        db.add(ResponseGeneration(
            id=str(uuid.uuid4()), project_id=project.id, task_id=task_ids[i % len(task_ids)],
            model_id=model_id, status=status, created_by=project.created_by,
            failed_attempts=[
                {"usage": {"prompt_tokens": 100, "completion_tokens": output,
                           "total_tokens": 100 + output}}
                for output in attempts
            ],
        ))
    await db.flush()


def _gen_config(model_id, max_tokens):
    return {
        "prompt_structures": {"s0": {"name": "s0", "system_prompt": "S", "instruction_prompt": "$q"}},
        "selected_configuration": {
            "parameters": {"max_tokens": 4000},
            "model_configs": {model_id: {"max_tokens": max_tokens}},
        },
    }


@pytest.mark.asyncio
async def test_generation_estimate_uses_the_project_history(async_test_client, async_test_db):
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 64000))
    # Answers of 40,000 tokens and one call that used its whole 64,000 budget.
    await _answers(async_test_db, project, model_id, [40000] * 5,
                   failed_outputs=[("failed", [64000])])
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    row = _per_model(body, model_id)
    assert row["output_basis"] == "history_project"
    assert row["output_history_count"] == 6
    assert row["output_tokens_per_call"] == pytest.approx((5 * 40000 + 64000) / 6)
    assert body["output_basis"] == "model_history"
    assert "mean output of the model's earlier calls" in body["note"]


@pytest.mark.asyncio
async def test_generation_estimate_counts_every_failed_attempt(async_test_client, async_test_db):
    """A cell answered on retry and a job whose two trials both failed: all
    three failed calls were paid for and count beside the answers."""
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 64000))
    await _answers(async_test_db, project, model_id, [40000] * 5,
                   failed_outputs=[("completed", [64000]), ("failed", [64000, 64000])])
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    row = _per_model(resp.json(), model_id)
    assert row["output_history_count"] == 8
    assert row["output_tokens_per_call"] == pytest.approx((5 * 40000 + 3 * 64000) / 8)


@pytest.mark.asyncio
async def test_jobs_without_failed_calls_do_not_crowd_out_failed_ones(
    async_test_client, async_test_db, monkeypatch
):
    """Imported jobs carry ``failed_attempts: null``. They hold no failed
    call and must not take the places of the newest failed calls within
    the history limit."""
    import routers.cost_estimate as cost_estimate

    monkeypatch.setattr(cost_estimate, "OUTPUT_HISTORY_LIMIT", 6)
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 64000))
    await _answers(async_test_db, project, model_id, [40000] * 5,
                   failed_outputs=[("completed", [64000])])
    task_id = (
        await async_test_db.execute(select(Task.id).where(Task.project_id == project.id))
    ).scalars().first()
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    for _ in range(6):
        async_test_db.add(ResponseGeneration(
            id=str(uuid.uuid4()), project_id=project.id, task_id=task_id,
            model_id=model_id, status="completed", created_by=project.created_by,
            failed_attempts=None, failure_details=None, created_at=later,
        ))
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    row = _per_model(resp.json(), model_id)
    assert row["output_history_count"] == 6
    assert row["output_tokens_per_call"] == pytest.approx((5 * 40000 + 64000) / 6)


@pytest.mark.asyncio
async def test_history_is_capped_at_max_tokens(async_test_client, async_test_db):
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 16000))
    await _answers(async_test_db, project, model_id, [40000] * 5)
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    assert _per_model(resp.json(), model_id)["output_tokens_per_call"] == pytest.approx(16000)


@pytest.mark.asyncio
async def test_new_project_uses_the_model_history_elsewhere(async_test_client, async_test_db):
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    earlier = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 64000))
    await _answers(async_test_db, earlier, model_id, [30000] * 5)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 64000))
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    row = _per_model(resp.json(), model_id)
    assert row["output_basis"] == "history_all"
    assert row["output_tokens_per_call"] == pytest.approx(30000)


@pytest.mark.asyncio
async def test_too_little_history_keeps_the_max_tokens_share(async_test_client, async_test_db):
    model_id = f"hist-model-{uuid.uuid4().hex[:6]}"
    user = await _seed_user(async_test_db)
    await _seed_model(async_test_db, model_id)
    project = await _seed_project(async_test_db, user, generation_config=_gen_config(model_id, 10000))
    await _answers(async_test_db, project, model_id, [500] * 4)
    await async_test_db.commit()
    with _cost_as_user(user):
        resp = await _post(async_test_client, project_id=project.id, mode="generation",
                           model_ids=[model_id], structure_keys=["s0"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    row = _per_model(body, model_id)
    assert row["output_basis"] == "utilization"
    assert row["output_history_count"] == 0
    assert row["output_tokens_per_call"] == pytest.approx(6000)
    assert body["output_basis"] == "utilization"
