"""MoverScore is never ranked on the cross-project LLM leaderboards.

Its IDF is fitted over one project field's pooled answers (Zhao et al., 2019,
Sec. 3), so a MoverScore of one project is not comparable with another
project's. Within a project, the rescoring rule keeps a field's current scores
on one IDF; across projects there is no common corpus, so the leaderboards
leave the metric out while other metrics of the same rows stay ranked.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.database]


def test_moverscore_is_left_out_while_other_metrics_are_ranked(
    db_conn, make_project, make_user, make_task, make_generation
):
    from aggregate_summaries import _aggregate_leaderboard_rows
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

    user = make_user()
    run_ids = []
    for project_index in range(2):
        project = make_project(created_by=user.id, label_config="<View/>")
        task = make_task(project.id, {"solution": "reference"})
        now = datetime.now(timezone.utc)
        er = EvaluationRun(
            id=str(uuid.uuid4()),
            project_id=project.id,
            model_id="ms-run",
            evaluation_type_ids=[],
            metrics={},
            eval_metadata={},
            status="completed",
            created_by=user.id,
            created_at=now,
            completed_at=now,
        )
        db_conn.add(er)
        db_conn.commit()
        jr = EvaluationJudgeRun(
            id=str(uuid.uuid4()),
            evaluation_id=er.id,
            judge_model_id=None,
            run_index=0,
            status="completed",
        )
        db_conn.add(jr)
        db_conn.commit()
        for model in ("sys-a", "sys-b"):
            _rg, gen = make_generation(
                project_id=project.id,
                task_id=task.id,
                model_id=model,
                created_by=user.id,
                response_content=f"{model} answer",
                run_index=0,
            )
            db_conn.add(
                TaskEvaluation(
                    id=str(uuid.uuid4()),
                    evaluation_id=er.id,
                    judge_run_id=jr.id,
                    task_id=task.id,
                    generation_id=gen.id,
                    evaluation_config_id="mover",
                    field_name="mover|model:answer|task.solution",
                    answer_type="text",
                    ground_truth="reference",
                    prediction="answer",
                    metrics={
                        "moverscore": {
                            "value": 0.3,
                            "details": {"idf_version": f"v{project_index}"},
                        },
                        "bleu": 0.5,
                    },
                    passed=True,
                )
            )
        db_conn.commit()
        run_ids.append(er.id)

    rows = _aggregate_leaderboard_rows(
        db_conn,
        run_ids,
        scope="live",
        period="overall",
        computed_at=datetime.now(timezone.utc),
    )
    assert {r["metric"] for r in rows} == {"bleu"}
    assert {r["model_id"] for r in rows} == {"sys-a", "sys-b"}
