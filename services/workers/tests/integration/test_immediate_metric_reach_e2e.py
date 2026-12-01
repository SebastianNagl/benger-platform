"""Which configured methods a grading on submit runs, against the real test
Postgres.

Owner's rule: when a project grades on submit, the student also gets the
scores of every automatic method it configures, lexical and semantic alike,
right away or arriving while the results modal stays open.

* A semantic metric (``metric_filters.HEAVY_METRICS``, e.g. ``bertscore``)
  is part of the grading on submit. It is listed with the other methods, so
  the modal shows it as pending, and it runs on the evaluation lane (the
  pool that holds the embedding models; the interactive pool runs no local
  ML). The run stays open until its row is written; the fast methods'
  results, the billing settlement and the student's notice do not wait.
* A method the worker never runs is never listed: ``text_pattern`` with its
  feature flag off for the submitter is neither counted nor shown.

The extended package is faked through ``sys.modules``; the Celery sends are
captured and the heavy lane's task is then run in-process. The semantic
metric's model is replaced by a fixed value, so the test loads no model.
"""

import sys
import types
import uuid

import pytest

import celery_queues
import immediate_eval_dispatch as ied
import tasks
from models import EvaluationRun, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]

HEAVY_TASK = "tasks.run_single_sample_heavy_metrics"


def _install_extended(monkeypatch, **hooks):
    pkg = types.ModuleType("benger_extended")
    workers = types.ModuleType("benger_extended.workers")
    for name, fn in hooks.items():
        setattr(workers, name, (lambda f: (lambda: f))(fn))
    pkg.workers = workers
    monkeypatch.setitem(sys.modules, "benger_extended", pkg)
    monkeypatch.setitem(sys.modules, "benger_extended.workers", workers)


def _config(cid, metric):
    return {
        "id": cid,
        "metric": metric,
        "display_name": cid,
        "enabled": True,
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.expected"],
        "metric_parameters": {},
    }


CONFIGS = [
    _config("cfg-exact", "exact_match"),
    _config("cfg-bert", "bertscore"),
    _config("cfg-pattern", "text_pattern"),
]


def _textarea(name, text):
    return {
        "from_name": name,
        "to_name": "text",
        "type": "textarea",
        "value": {"text": [text]},
    }


@pytest.fixture
def heavy_model(monkeypatch):
    """The semantic metric's model, replaced by a fixed score; records which
    metrics were computed."""
    from ml_evaluation.sample_evaluator import SampleEvaluator

    computed = []
    original = SampleEvaluator._compute_metric_with_details

    def _compute(self, metric_name, *args, **kwargs):
        computed.append(metric_name)
        if metric_name == "bertscore":
            return {"value": 0.76, "method": "bertscore", "details": {}, "error": None}
        return original(self, metric_name, *args, **kwargs)

    monkeypatch.setattr(SampleEvaluator, "_compute_metric_with_details", _compute)
    return computed


@pytest.fixture
def grading(db_conn, cleanup, make_user, make_project, make_task, make_annotation):
    user = make_user()
    project = make_project(created_by=user.id)
    project.immediate_evaluation_enabled = True
    project.evaluation_config = {"evaluation_configs": CONFIGS}
    db_conn.commit()
    task = make_task(project.id, {"expected": "ja"}, created_by=user.id)
    annotation = make_annotation(
        project.id, task.id, completed_by=user.id, result=[_textarea("loesung", "ja")]
    )
    return user, project, task, annotation


def _rows(db_conn, run_id):
    db_conn.expire_all()
    return (
        db_conn.query(TaskEvaluation)
        .filter(TaskEvaluation.evaluation_id == run_id)
        .all()
    )


def _run(db_conn, run_id):
    db_conn.expire_all()
    return db_conn.query(EvaluationRun).filter(EvaluationRun.id == run_id).one()


def test_dispatch_lists_the_semantic_metric_and_not_a_flagged_off_one(
    db_conn, cleanup, grading, monkeypatch
):
    user, project, task, annotation = grading
    sent = []
    monkeypatch.setattr(
        ied,
        "_dispatch_task",
        lambda name, kwargs, queue: sent.append((name, kwargs, queue)),
    )
    _install_extended(monkeypatch)

    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation
    )
    cleanup.evaluation_run_ids.append(outcome.run_id)

    assert outcome.status == ied.OUTCOME_DISPATCHED
    run = _run(db_conn, outcome.run_id)
    listed = [c["id"] for c in run.eval_metadata["configs"]]
    assert listed == ["cfg-exact", "cfg-bert"]
    assert run.eval_metadata["expected_config_count"] == 2
    ((name, kwargs, _queue),) = sent
    assert name == "tasks.run_single_sample_evaluation"
    assert [c["id"] for c in kwargs["evaluation_configs"]] == ["cfg-exact", "cfg-bert"]


def test_semantic_metric_runs_on_the_evaluation_lane_and_reaches_the_run(
    db_conn, cleanup, grading, heavy_model, monkeypatch
):
    user, project, task, annotation = grading
    settled, notified, heavy_sends = [], [], []
    _install_extended(
        monkeypatch,
        get_grading_finalize_fn=lambda run_id, success: settled.append(
            (run_id, success)
        ),
    )
    monkeypatch.setattr(
        tasks,
        "_notify_immediate_grading_received",
        lambda db, run_id, *a, **k: notified.append(run_id),
    )
    monkeypatch.setattr(
        tasks, "_send_heavy_lane", lambda kwargs: heavy_sends.append(kwargs)
    )
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)

    out = tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=CONFIGS[:2],
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )

    # The interactive lane graded the fast method and loaded no model.
    assert "bertscore" not in heavy_model
    rows = _rows(db_conn, run_id)
    assert {r.evaluation_config_id for r in rows} == {"cfg-exact"}
    # Already the student's grading on submit, before the semantic lane ends.
    assert rows[0].grading_origin == "submit"
    run = _run(db_conn, run_id)
    assert run.status == "running"  # the modal keeps the semantic metric pending
    assert out["status"] == "running"
    # The fast result is settled and announced without waiting for the model.
    assert settled == [(run_id, True)]
    assert notified == [run_id]

    # The semantic metric went to the evaluation lane.
    (kwargs,) = heavy_sends
    assert celery_queues.queue_for(HEAVY_TASK) == celery_queues.EVALUATION
    assert [j["evaluation_config_id"] for j in kwargs["jobs"]] == ["cfg-bert"]

    out = tasks.run_single_sample_heavy_metrics.run(**kwargs)

    assert out["status"] == "completed"
    rows = _rows(db_conn, run_id)
    by_config = {r.evaluation_config_id: r for r in rows}
    assert set(by_config) == {"cfg-exact", "cfg-bert"}
    assert by_config["cfg-bert"].metrics["bertscore"]["value"] == pytest.approx(0.76)
    assert {r.grading_origin for r in rows} == {"submit"}
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert run.samples_evaluated == 2
    assert any(k.endswith("|bertscore") for k in run.metrics)
    # Settled and announced once, by the fast lane.
    assert settled == [(run_id, True)]
    assert notified == [run_id]


def test_only_semantic_metrics_settle_on_the_evaluation_lane(
    db_conn, cleanup, grading, heavy_model, monkeypatch
):
    user, project, task, annotation = grading
    settled, heavy_sends = [], []
    _install_extended(
        monkeypatch,
        get_grading_finalize_fn=lambda run_id, success: settled.append(
            (run_id, success)
        ),
    )
    monkeypatch.setattr(
        tasks, "_notify_immediate_grading_received", lambda *a, **k: None
    )
    monkeypatch.setattr(
        tasks, "_send_heavy_lane", lambda kwargs: heavy_sends.append(kwargs)
    )
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)

    tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=[CONFIGS[1]],
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )
    assert settled == []
    assert _run(db_conn, run_id).status == "running"

    tasks.run_single_sample_heavy_metrics.run(**heavy_sends[0])

    assert settled == [(run_id, True)]
    assert _run(db_conn, run_id).status == "completed"


def test_worker_unlists_a_method_it_does_not_run(
    db_conn, cleanup, grading, heavy_model, monkeypatch
):
    """A run created before dispatch that lists ``text_pattern`` (flag off
    for the submitter) loses it from its list, so the modal never shows a
    method as skipped that the worker simply does not run."""
    user, project, task, annotation = grading
    _install_extended(monkeypatch)
    monkeypatch.setattr(
        tasks, "_notify_immediate_grading_received", lambda *a, **k: None
    )
    monkeypatch.setattr(tasks, "_send_heavy_lane", lambda kwargs: None)
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    listed = [CONFIGS[0], CONFIGS[2]]
    db_conn.add(
        EvaluationRun(
            id=run_id,
            project_id=project.id,
            model_id="immediate",
            evaluation_type_ids=[c["metric"] for c in listed],
            status="running",
            created_by=user.id,
            eval_metadata={
                "evaluation_type": "immediate",
                "annotation_id": annotation.id,
                "expected_config_count": 2,
                "configs": [
                    {"id": c["id"], "metric": c["metric"], "display_name": c["id"]}
                    for c in listed
                ],
            },
            metrics={},
        )
    )
    db_conn.commit()

    tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=listed,
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )

    run = _run(db_conn, run_id)
    assert [c["id"] for c in run.eval_metadata["configs"]] == ["cfg-exact"]
    assert run.eval_metadata["expected_config_count"] == 1
    assert "text_pattern" not in heavy_model
    assert run.status == "completed"
