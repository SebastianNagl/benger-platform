"""The leaderboard ranks MoverScore only on one IDF, judged by current rows.

MoverScore IDF is fitted over a project field's pooled answers, so a score
fitted on another corpus is not comparable (Zhao et al., 2019, Sec. 3). A run
that adds a fourth system changes the corpus and re-scores the first three
(``moverscore_corpus.plan_rescoring``). The superseded rows of the first run
stay as history and must neither block nor dilute the new ranking.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.database]

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def world(db_conn, make_project, make_user, make_task, make_generation):
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

    user = make_user()
    project = make_project(created_by=user.id, label_config="<View/>")
    task = make_task(project.id, {"solution": "reference"})
    gens = {}
    for model in ("sys-a", "sys-b", "sys-c", "sys-d"):
        _rg, gens[model] = make_generation(
            project_id=project.id, task_id=task.id, model_id=model,
            created_by=user.id, response_content=f"{model} answer", run_index=0,
        )

    def run(minutes, scores):
        """One completed run whose rows hold {model: (moverscore, idf_version)}."""
        at = T0 + timedelta(minutes=minutes)
        er = EvaluationRun(
            id=str(uuid.uuid4()), project_id=project.id, model_id="ms-run",
            evaluation_type_ids=[], metrics={}, eval_metadata={}, status="completed",
            created_by=user.id, created_at=at, completed_at=at,
        )
        db_conn.add(er)
        db_conn.commit()
        jr = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=er.id,
                                judge_model_id=None, run_index=0, status="completed")
        db_conn.add(jr)
        db_conn.commit()
        for model, (value, version) in scores.items():
            db_conn.add(TaskEvaluation(
                id=str(uuid.uuid4()), evaluation_id=er.id, judge_run_id=jr.id,
                task_id=task.id, generation_id=gens[model].id,
                evaluation_config_id="mover", field_name="mover|model:answer|task.solution",
                answer_type="text", ground_truth="reference", prediction="answer",
                metrics={"moverscore": {"value": value, "details": {"idf_version": version}},
                         "bleu": 0.5},
                passed=True, created_at=at,
            ))
        db_conn.commit()
        return er.id

    return run


def ranked(db, run_ids):
    from aggregate_summaries import _aggregate_leaderboard_rows

    rows = _aggregate_leaderboard_rows(db, run_ids, scope="live", period="overall",
                                       computed_at=datetime.now(timezone.utc))
    return ({r["model_id"]: r["score"] for r in rows if r["metric"] == "moverscore"},
            {r["model_id"] for r in rows if r["metric"] == "bleu"})


def test_three_systems_then_a_fourth_ranks_the_rescored_current_rows(db_conn, world):
    first = world(0, {"sys-a": (0.4, "v1"), "sys-b": (0.3, "v1"), "sys-c": (0.2, "v1")})
    assert ranked(db_conn, [first])[0] == {"sys-a": 0.4, "sys-b": 0.3, "sys-c": 0.2}

    # The fourth system changes the corpus; the run re-scores all four on v2.
    second = world(10, {"sys-a": (0.35, "v2"), "sys-b": (0.25, "v2"),
                        "sys-c": (0.15, "v2"), "sys-d": (0.1, "v2")})
    moverscore, bleu = ranked(db_conn, [first, second])
    # Only the current v2 rows count: no v1 history in the means.
    assert moverscore == {"sys-a": 0.35, "sys-b": 0.25, "sys-c": 0.15, "sys-d": 0.1}
    assert bleu == {"sys-a", "sys-b", "sys-c", "sys-d"}


def test_current_rows_on_different_idf_are_not_ranked(db_conn, world):
    """Without rescoring, the fourth system's v2 score would sit beside v1
    scores: MoverScore is left out, other metrics are unaffected."""
    first = world(0, {"sys-a": (0.4, "v1"), "sys-b": (0.3, "v1"), "sys-c": (0.2, "v1")})
    second = world(10, {"sys-d": (0.1, "v2")})
    moverscore, bleu = ranked(db_conn, [first, second])
    assert moverscore == {}
    assert bleu == {"sys-a", "sys-b", "sys-c", "sys-d"}
