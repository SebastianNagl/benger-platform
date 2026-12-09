"""The post-rollout command moves lowercased semantic results stored after
migration 184 to their legacy ids.

Migration 184 runs before the workers roll, so a worker of the previous
release can still store a BERTScore row computed on lowercased text under the
fixed id ``bertscore``. Such a row records the old backend (``pytorch``) and
no scorer hash; a cased row records ``backend: "bert_score"`` and the hash
(docs/development/semantic-metrics.md). The command must give the first the
legacy id and move its config to ``<id>-cased``, leave the second alone, move
nothing on a second run, and move nothing at all under ``--dry-run``.
"""

import uuid

import pytest

from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
from project_models import Project, Task
from scripts.relabel_lowercased_semantic_results import main

LOWERCASED = {
    "bertscore": {"value": 0.31, "method": "bertscore", "details": {"backend": "pytorch"}}
}
CASED = {
    "bertscore": {
        "value": 0.38,
        "method": "bertscore",
        "details": {"backend": "bert_score", "hash": "bert-base-multilingual-cased_L9"},
    }
}


def _uid() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def stored_rows(test_db, test_users):
    admin = test_users[0]
    project = Project(
        id=_uid(),
        title=f"Relabel {_uid()[:8]}",
        label_config='<View><Text name="text" value="$text"/></View>',
        created_by=admin.id,
        evaluation_config={
            "evaluation_configs": [
                {"id": "bert-old", "metric": "bertscore"},
                {"id": "bert-new", "metric": "bertscore"},
            ]
        },
    )
    test_db.add(project)
    test_db.flush()
    task = Task(
        id=_uid(), project_id=project.id, inner_id=1, data={"text": "Fall"}, created_by=admin.id
    )
    test_db.add(task)
    run = EvaluationRun(
        id=_uid(),
        project_id=project.id,
        model_id="gpt-4o",
        evaluation_type_ids=["bertscore"],
        metrics={"bert-old|answer|reference|bertscore": 0.31},
        status="completed",
        samples_evaluated=2,
        created_by=admin.id,
    )
    test_db.add(run)
    test_db.flush()
    judge = EvaluationJudgeRun(
        id=_uid(), evaluation_id=run.id, judge_model_id=None, run_index=0, status="completed"
    )
    test_db.add(judge)
    test_db.flush()
    rows = {}
    for config_id, metrics in (("bert-old", LOWERCASED), ("bert-new", CASED)):
        row = TaskEvaluation(
            id=_uid(),
            evaluation_id=run.id,
            judge_run_id=judge.id,
            task_id=task.id,
            evaluation_config_id=config_id,
            field_name=f"{config_id}|answer|reference",
            answer_type="text",
            ground_truth="Der Vertrag ist wirksam.",
            prediction="Der Vertrag ist gültig.",
            metrics=metrics,
        )
        test_db.add(row)
        rows[config_id] = row
    test_db.commit()
    return project, rows


def _state(test_db, project, rows):
    test_db.expire_all()
    configs = test_db.get(Project, project.id).evaluation_config["evaluation_configs"]
    return (
        test_db.get(TaskEvaluation, rows["bert-old"].id).metrics,
        test_db.get(TaskEvaluation, rows["bert-new"].id).metrics,
        [c["id"] for c in configs],
    )


def test_dry_run_moves_nothing(test_db, stored_rows, capsys):
    project, rows = stored_rows
    assert main(["--dry-run"], db=test_db) == 0
    assert _state(test_db, project, rows) == (LOWERCASED, CASED, ["bert-old", "bert-new"])
    assert f"project={project.id}: {{'bertscore': 1}}" in capsys.readouterr().out


def test_moves_lowercased_rows_once(test_db, stored_rows, capsys):
    project, rows = stored_rows
    assert main([], db=test_db) == 0
    lowercased, cased, config_ids = _state(test_db, project, rows)
    assert lowercased == {
        "bertscore_lowercased_legacy": {
            "value": 0.31,
            "method": "bertscore_lowercased_legacy",
            "details": {"backend": "pytorch"},
        }
    }
    assert cased == CASED
    assert config_ids == ["bert-old-cased", "bert-new"]
    assert f"project={project.id}: {{'bertscore': 1}}" in capsys.readouterr().out

    assert main([], db=test_db) == 0
    assert _state(test_db, project, rows) == (lowercased, CASED, config_ids)
    assert f"project={project.id}" not in capsys.readouterr().out
