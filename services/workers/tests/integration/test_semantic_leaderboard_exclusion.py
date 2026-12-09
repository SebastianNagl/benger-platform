"""Lowercased legacy results are never ranked on the cross-project LLM
leaderboards.

BERTScore and Semantic Similarity results computed on lowercased text carry
their legacy ids (migration 184): they are not what the metric names claim,
so the leaderboards leave them out (metric_filters.CROSS_PROJECT_EXCLUDED_METRICS).
The fixed BERTScore and Semantic Similarity of the same rows, and the other
metrics, stay ranked.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.database]


def test_legacy_labels_are_left_out_while_the_fixed_metrics_are_ranked(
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
            model_id="semantic-run",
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
                    evaluation_config_id="semantic",
                    field_name="semantic|model:answer|task.solution",
                    answer_type="text",
                    ground_truth="reference",
                    prediction="answer",
                    metrics={
                        "bertscore_lowercased_legacy": {"value": 0.3},
                        "semantic_similarity_lowercased_legacy": {"value": 0.6},
                        "factcc": {"value": 0.2},
                        "qags": {"value": 1.0},
                        "coherence": {"value": 0.4},
                        "bertscore": {"value": 0.38},
                        "semantic_similarity": {"value": 0.8},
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
    assert {r["metric"] for r in rows} == {
        "bleu",
        "bertscore",
        "semantic_similarity",
        "factcc",
        "qags",
        "coherence",
    }
    assert {r["model_id"] for r in rows} == {"sys-a", "sys-b"}
