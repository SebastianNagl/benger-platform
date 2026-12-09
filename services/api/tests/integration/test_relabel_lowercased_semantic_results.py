"""The post-rollout command moves lowercased semantic results stored after
migration 184 to their legacy ids.

Migration 184 runs before the workers roll, so a worker of the previous
release can still store a BERTScore row computed on lowercased text under the
fixed id ``bertscore``. Such a row records the old backend (``pytorch``) and
no scorer hash; a cased row records ``backend: "bert_score"`` and the hash
(docs/development/semantic-metrics.md). The command must give the first the
legacy id and move its config to ``<id>-cased``, leave the second alone, move
nothing on a second run, and move nothing at all under ``--dry-run``.

A config re-run on the new workers before the command ran (``bert-mixed``)
holds both: its lowercased row gets the legacy id, but the config keeps its
id, because renaming it would cut its cased rows off from it.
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
                {"id": "bert-mixed", "metric": "bertscore"},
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
        samples_evaluated=4,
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
    for key, config_id, metrics in (
        ("old", "bert-old", LOWERCASED),
        ("new", "bert-new", CASED),
        ("mixed-lowercased", "bert-mixed", LOWERCASED),
        ("mixed-cased", "bert-mixed", CASED),
    ):
        row = TaskEvaluation(
            id=_uid(),
            evaluation_id=run.id,
            judge_run_id=judge.id,
            task_id=task.id,
            evaluation_config_id=config_id,
            field_name=f"{config_id}|{key}|reference",
            answer_type="text",
            ground_truth="Der Vertrag ist wirksam.",
            prediction="Der Vertrag ist gültig.",
            metrics=metrics,
        )
        test_db.add(row)
        rows[key] = row
    test_db.commit()
    return project, rows


def _state(test_db, project, rows):
    test_db.expire_all()
    configs = test_db.get(Project, project.id).evaluation_config["evaluation_configs"]
    stored = {key: test_db.get(TaskEvaluation, row.id) for key, row in rows.items()}
    return (
        {key: row.metrics for key, row in stored.items()},
        {key: row.evaluation_config_id for key, row in stored.items()},
        [c["id"] for c in configs],
    )


ROW_CONFIGS = {
    "old": "bert-old",
    "new": "bert-new",
    "mixed-lowercased": "bert-mixed",
    "mixed-cased": "bert-mixed",
}
LEGACY = {
    "bertscore_lowercased_legacy": {
        "value": 0.31,
        "method": "bertscore_lowercased_legacy",
        "details": {"backend": "pytorch"},
    }
}


def test_dry_run_moves_nothing(test_db, stored_rows, capsys):
    project, rows = stored_rows
    assert main(["--dry-run"], db=test_db) == 0
    assert _state(test_db, project, rows) == (
        {"old": LOWERCASED, "new": CASED, "mixed-lowercased": LOWERCASED, "mixed-cased": CASED},
        ROW_CONFIGS,
        ["bert-old", "bert-new", "bert-mixed"],
    )
    assert f"project={project.id}: {{'bertscore': 2}}" in capsys.readouterr().out


def test_moves_lowercased_rows_once(test_db, stored_rows, capsys):
    project, rows = stored_rows
    assert main([], db=test_db) == 0
    after = _state(test_db, project, rows)
    assert after == (
        {"old": LEGACY, "new": CASED, "mixed-lowercased": LEGACY, "mixed-cased": CASED},
        ROW_CONFIGS,
        ["bert-old-cased", "bert-new", "bert-mixed"],
    )
    assert f"project={project.id}: {{'bertscore': 2}}" in capsys.readouterr().out

    assert main([], db=test_db) == 0
    assert _state(test_db, project, rows) == after
    assert f"project={project.id}" not in capsys.readouterr().out
