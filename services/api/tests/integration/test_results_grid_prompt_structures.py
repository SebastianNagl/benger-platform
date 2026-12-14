"""The results grid keeps each prompt structure's newest generation.

A model answers a task once per prompt structure (ZJS Fälle: the Falllösung
prompt and the LEXam prompt), and each evaluation method grades the answers
of its own structure. The grid used to keep only the newest generation per
(task, model) across all structures, so a newer LEXam answer hid the
Falllösung answer and with it the Falllösung judge score: the cell showed
n/a although the score existed and the exports counted it. These tests
rebuild that case. The newest generation now counts per (task, model,
structure); a newer answer in the same structure still blanks the cell until
it is graded.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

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

CFG_FALL = "llm_judge_custom-fallloesung"
CFG_LEXAM = "llm_judge_custom-lexam"


def _configs():
    return {
        "evaluation_configs": [
            {
                "id": CFG_FALL, "metric": "llm_judge_custom",
                "display_name": "Falllösung judge",
                "prediction_fields": ["__all_model__"],
                "reference_fields": ["task.musterloesung"],
                "enabled": True,
            },
            {
                "id": CFG_LEXAM, "metric": "llm_judge_custom",
                "display_name": "LEXam judge",
                "prediction_fields": ["__all_model__"],
                "reference_fields": ["task.musterloesung"],
                "enabled": True,
            },
        ]
    }


async def _seed(db):
    """One task, one model, two structures: the Falllösung answer (2 h old)
    graded 0.4 by the Falllösung run, the newer LEXam answer (1 h old)
    graded 0.8 by the LEXam run."""
    owner = await _make_owner(db)
    org = await _make_org(db)
    project, tasks = await _setup_project(db, owner, org, num_tasks=1)
    project.evaluation_config = _configs()
    task = tasks[0]
    now = datetime.now(timezone.utc)
    gen_fall, _ = await _make_generation(
        db, task, model_id="gpt-4", structure_key="fallloesung",
        created_at=now - timedelta(hours=2),
    )
    gen_lexam, _ = await _make_generation(
        db, task, model_id="gpt-4", structure_key="lexam",
        created_at=now - timedelta(hours=1),
    )
    run_fall = await _make_eval_run(
        db, project, eval_metadata={"structure_keys": ["fallloesung"]}
    )
    run_lexam = await _make_eval_run(
        db, project, eval_metadata={"structure_keys": ["lexam"]}
    )
    await _make_task_evaluation(
        db, run_fall, task, generation=gen_fall, field_name="__all_model__",
        metrics={"score": 0.4}, evaluation_config_id=CFG_FALL,
    )
    await _make_task_evaluation(
        db, run_lexam, task, generation=gen_lexam, field_name="__all_model__",
        metrics={"score": 0.8}, evaluation_config_id=CFG_LEXAM,
    )
    await db.commit()
    return owner, project, task, run_fall, run_lexam


def _cell(body, task_id, model_id="gpt-4"):
    for t in body["tasks"]:
        if t["task_id"] == task_id:
            return t["scores"].get(model_id)
    return None


@pytest.mark.asyncio
async def test_run_grid_shows_its_structure_under_a_newer_other_structure(
    async_test_client, async_test_db
):
    owner, _, task, run_fall, run_lexam = await _seed(async_test_db)
    with _as_user(owner):
        fall = await async_test_client.get(f"{BASE}/{run_fall.id}/results/by-task-model")
        lexam = await async_test_client.get(f"{BASE}/{run_lexam.id}/results/by-task-model")
    assert fall.status_code == 200, fall.text
    assert lexam.status_code == 200, lexam.text
    # Before the fix the Falllösung run's grid was empty: its answer was not
    # the newest of the (task, model) pair.
    assert _cell(fall.json(), task.id) == 0.4
    assert fall.json()["summary"]["gpt-4"]["count"] == 1
    assert _cell(lexam.json(), task.id) == 0.8


@pytest.mark.asyncio
async def test_project_grid_shows_each_method_on_its_own_structure(
    async_test_client, async_test_db
):
    owner, project, task, run_fall, _ = await _seed(async_test_db)
    url = f"{BASE}/projects/{project.id}/results/by-task-model"
    with _as_user(owner):
        by_config = await async_test_client.get(f"{url}?evaluation_config_id={CFG_FALL}")
        by_run = await async_test_client.get(f"{url}?evaluation_ids={run_fall.id}")
        lexam = await async_test_client.get(f"{url}?evaluation_config_id={CFG_LEXAM}")
    for resp in (by_config, by_run, lexam):
        assert resp.status_code == 200, resp.text
    assert _cell(by_config.json(), task.id) == 0.4
    assert _cell(by_run.json(), task.id) == 0.4
    assert _cell(lexam.json(), task.id) == 0.8


@pytest.mark.asyncio
async def test_cell_modal_shows_the_structure_of_the_cell(
    async_test_client, async_test_db
):
    owner, _, task, _, _ = await _seed(async_test_db)
    with _as_user(owner):
        resp = await async_test_client.get(
            f"{BASE}/sample-result?task_id={task.id}&model_id=gpt-4"
            f"&include_history=false&evaluation_config_ids={CFG_FALL}"
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_count"] == 1
    assert body["results"][0]["metrics"] == {"score": 0.4}


@pytest.mark.asyncio
async def test_newer_answer_in_the_same_structure_still_blanks_the_cell(
    async_test_client, async_test_db
):
    """A regenerated Falllösung answer that is not graded yet leaves the
    Falllösung cell empty (the grid shows the current answer's score or
    n/a, never an older answer's), and the LEXam cell keeps its score."""
    owner, project, task, run_fall, run_lexam = await _seed(async_test_db)
    await _make_generation(
        async_test_db, task, model_id="gpt-4", structure_key="fallloesung",
        created_at=datetime.now(timezone.utc),
    )
    await async_test_db.commit()
    url = f"{BASE}/projects/{project.id}/results/by-task-model"
    with _as_user(owner):
        fall_run = await async_test_client.get(f"{BASE}/{run_fall.id}/results/by-task-model")
        fall = await async_test_client.get(f"{url}?evaluation_config_id={CFG_FALL}")
        lexam = await async_test_client.get(f"{url}?evaluation_config_id={CFG_LEXAM}")
        modal = await async_test_client.get(
            f"{BASE}/sample-result?task_id={task.id}&model_id=gpt-4"
            f"&include_history=false&evaluation_config_ids={CFG_FALL}"
        )
    assert _cell(fall_run.json(), task.id) is None
    assert _cell(fall.json(), task.id) is None
    assert _cell(lexam.json(), task.id) == 0.8
    assert modal.json()["results"] == []
