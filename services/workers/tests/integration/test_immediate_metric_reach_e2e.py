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


# ---------------------------------------------------------------------------
# The evaluation lane failing, lost or late.
# ---------------------------------------------------------------------------


@pytest.fixture
def lanes(monkeypatch):
    """Records the finalize hook, the student's notices and the hand-offs to
    the evaluation lane (captured, not run)."""
    seen = {"settled": [], "notified": [], "heavy": [], "dispatched": []}
    _install_extended(
        monkeypatch,
        get_grading_finalize_fn=lambda run_id, success: seen["settled"].append(
            (run_id, success)
        ),
    )
    monkeypatch.setattr(
        tasks,
        "_notify_immediate_grading_received",
        lambda db, run_id, *a, **k: seen["notified"].append(run_id),
    )
    monkeypatch.setattr(tasks, "_send_heavy_lane", seen["heavy"].append)
    monkeypatch.setattr(
        ied,
        "_dispatch_task",
        lambda name, kwargs, queue: seen["dispatched"].append(kwargs),
    )
    return seen


def _grade_on_submit(db_conn, cleanup, grading, configs):
    """Run the interactive lane for ``configs``; returns the run id."""
    user, project, task, annotation = grading
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=configs,
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )
    return run_id


def _fail_heavy_jobs(monkeypatch):
    from celery.exceptions import SoftTimeLimitExceeded

    def _timeout(**_kwargs):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(tasks, "_run_immediate_config_job", _timeout)


def test_a_late_semantic_failure_keeps_the_settled_grading(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    """The fast lane already settled the grading and told the student; the
    semantic metric then times out. The run holds the student's grade, so it
    completes with an error row for the semantic metric instead of failing."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, CONFIGS[:2])
    (kwargs,) = lanes["heavy"]
    _fail_heavy_jobs(monkeypatch)

    out = tasks.run_single_sample_heavy_metrics.run(**kwargs)

    assert out["status"] == "error"
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert "error" not in run.eval_metadata
    by_config = {r.evaluation_config_id: r for r in _rows(db_conn, run_id)}
    assert set(by_config) == {"cfg-exact", "cfg-bert"}
    assert by_config["cfg-bert"].metrics["bertscore"]["error"] == "Evaluation timed out"
    assert by_config["cfg-exact"].metrics["exact_match"]["value"] == 1.0
    assert any(k.endswith("|exact_match") for k in run.metrics)
    # Settled and announced once, as a success, by the fast lane.
    assert lanes["settled"] == [(run_id, True)]
    assert lanes["notified"] == [run_id]


def test_a_semantic_only_failure_fails_the_grading(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    _fail_heavy_jobs(monkeypatch)

    tasks.run_single_sample_heavy_metrics.run(**lanes["heavy"][0])

    assert _run(db_conn, run_id).status == "failed"
    assert lanes["settled"] == [(run_id, False)]
    assert lanes["notified"] == []


def test_the_evaluation_lane_is_redelivered_without_grading_twice(
    db_conn, cleanup, grading, heavy_model, lanes
):
    """A worker killed mid-task hands the message back (acks_late,
    reject_on_worker_lost); the redelivered task does not write a second row
    for a job whose row is already in, and completes the run."""
    task = tasks.run_single_sample_heavy_metrics
    assert task.acks_late is True
    assert task.reject_on_worker_lost is True

    run_id = _grade_on_submit(db_conn, cleanup, grading, CONFIGS[:2])
    (kwargs,) = lanes["heavy"]
    user, project, task_row, annotation = grading
    # The lost worker wrote the semantic row, then died before completing.
    tasks._run_immediate_config_job(
        job=kwargs["jobs"][0],
        dispatch_eval_id=run_id,
        project_id=project.id,
        task_id=task_row.id,
        annotation_id=annotation.id,
        organization_id=None,
        user_id=user.id,
        task_data=task_row.data,
    )
    assert heavy_model.count("bertscore") == 1

    out = task.run(**kwargs)

    assert out["status"] == "completed"
    assert heavy_model.count("bertscore") == 1
    rows = _rows(db_conn, run_id)
    assert sorted(r.evaluation_config_id for r in rows) == ["cfg-bert", "cfg-exact"]
    assert _run(db_conn, run_id).status == "completed"


def _ago(minutes):
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _lane_times(db_conn, run_id, **times):
    """Set the run's hand-off times (``queued_at`` / ``started_at``)."""
    run = _run(db_conn, run_id)
    run.eval_metadata = {
        **run.eval_metadata,
        ied.HEAVY_LANE_KEY: {**run.eval_metadata[ied.HEAVY_LANE_KEY], **times},
    }
    db_conn.commit()


def _later(minutes):
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def test_a_job_queued_behind_a_batch_still_delivers_its_score(
    db_conn, cleanup, grading, heavy_model, lanes
):
    """The semantic job waits 20 min in the evaluation queue behind a teacher
    batch (cells of up to an hour). The settler leaves it alone: a queued job
    is lost only after two batch-cell hard limits (2 x 3600 s). The job then
    starts, writes its score and completes the run."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    (heavy,) = lanes["heavy"]
    _lane_times(db_conn, run_id, queued_at=_ago(20))

    assert ied.settle_overdue_heavy_lane(db_conn, _run(db_conn, run_id)) is False
    out = tasks.run_single_sample_heavy_metrics.run(**heavy)

    assert out["status"] == "completed"
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["value"] == pytest.approx(0.76)
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert run.eval_metadata[ied.HEAVY_LANE_KEY]["started_at"]
    assert lanes["settled"] == [(run_id, True)]


def test_a_lost_semantic_only_grading_is_settled_when_the_dispatcher_looks(
    db_conn, cleanup, grading, heavy_model, lanes
):
    """The semantic job never ran. While it may still be queued the run
    counts as in flight; queued for more than two hours with no start, the
    next look of the dispatcher settles it with an error row, reports the
    grading as failed, and dispatches a new one. The late task then does
    nothing (the settler finished first)."""
    user, project, task, annotation = grading
    project.evaluation_config = {"evaluation_configs": [CONFIGS[1]]}
    db_conn.commit()
    first = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    cleanup.evaluation_run_ids.append(first.run_id)
    assert first.status == ied.OUTCOME_DISPATCHED
    tasks.run_single_sample_evaluation.run(**lanes["dispatched"][0])
    (heavy,) = lanes["heavy"]

    _lane_times(db_conn, first.run_id, queued_at=_ago(119))
    waiting = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    assert (waiting.status, waiting.run_id) == (ied.OUTCOME_IN_FLIGHT, first.run_id)

    _lane_times(db_conn, first.run_id, queued_at=_ago(121))
    again = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    cleanup.evaluation_run_ids.append(again.run_id)

    run = _run(db_conn, first.run_id)
    assert run.status == "completed"
    (row,) = _rows(db_conn, first.run_id)
    assert row.evaluation_config_id == "cfg-bert"
    assert row.metrics["bertscore"]["error"] == ied.HEAVY_LANE_TIMEOUT
    assert lanes["settled"] == [(first.run_id, False)]
    assert again.status == ied.OUTCOME_DISPATCHED
    assert again.run_id != first.run_id

    late = tasks.run_single_sample_heavy_metrics.run(**heavy)
    assert late["status"] == "skipped"
    assert "bertscore" not in heavy_model
    assert len(_rows(db_conn, first.run_id)) == 1
    assert lanes["settled"] == [(first.run_id, False)]


def test_a_started_task_is_not_settled_under_it(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    """The task started (its queue wait was long, past the queue-wait limit
    measured from the hand-off). While it computes, the settler looks: the
    task's own deadline (start + 660 s hard limit + 5 min) has not passed,
    so it does nothing, and the task finishes the run alone."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    (heavy,) = lanes["heavy"]
    _lane_times(db_conn, run_id, queued_at=_ago(180))
    looks = []
    compute = tasks._run_immediate_config_job

    def _job_while_the_settler_looks(**kwargs):
        looks.append(
            ied.settle_overdue_heavy_lane(db_conn, _run(db_conn, run_id), now=_later(15))
        )
        return compute(**kwargs)

    monkeypatch.setattr(tasks, "_run_immediate_config_job", _job_while_the_settler_looks)

    out = tasks.run_single_sample_heavy_metrics.run(**heavy)

    assert looks == [False]
    assert out["status"] == "completed"
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["value"] == pytest.approx(0.76)
    assert lanes["settled"] == [(run_id, True)]


def test_a_task_settled_under_it_writes_nothing_more(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    """The task stamped its start, then hung past its deadline (start + 660 s
    + 5 min) and the settler finished the run. The task, resuming, writes no
    second row, does not complete the run again and settles nothing."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    (heavy,) = lanes["heavy"]
    started = ied.start_heavy_lane

    def _start_then_hang(db, rid):
        ok = started(db, rid)
        assert ied.settle_overdue_heavy_lane(
            db_conn, _run(db_conn, run_id), now=_later(17)
        ) is True
        return ok

    monkeypatch.setattr(ied, "start_heavy_lane", _start_then_hang)

    out = tasks.run_single_sample_heavy_metrics.run(**heavy)

    assert out["status"] == "skipped"
    assert "bertscore" not in heavy_model
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["error"] == ied.HEAVY_LANE_TIMEOUT
    assert _run(db_conn, run_id).status == "completed"
    assert lanes["settled"] == [(run_id, False)]
    assert lanes["notified"] == []


def test_the_sweep_settles_a_graded_run_whose_semantic_task_died(
    db_conn, cleanup, grading, heavy_model, lanes
):
    """The fast lane graded and settled; the semantic task started and was
    killed. Past its deadline (start + 660 s + 5 min) the hourly sweep
    completes the run (error row for the semantic metric) without a second
    settlement."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, CONFIGS[:2])
    assert lanes["settled"] == [(run_id, True)]
    _lane_times(db_conn, run_id, started_at=_ago(15))
    assert ied.settle_overdue_heavy_lane(db_conn, _run(db_conn, run_id)) is False

    _lane_times(db_conn, run_id, started_at=_ago(17))
    out = tasks.sweep_missing_immediate_evals.run()

    assert out["settled_overdue"] >= 1
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert run.samples_evaluated == 2
    by_config = {r.evaluation_config_id: r for r in _rows(db_conn, run_id)}
    assert by_config["cfg-bert"].metrics["bertscore"]["error"] == ied.HEAVY_LANE_TIMEOUT
    assert by_config["cfg-exact"].metrics["exact_match"]["value"] == 1.0
    assert lanes["settled"] == [(run_id, True)]


# ---------------------------------------------------------------------------
# What the sweep and the retrigger count as graded.
# ---------------------------------------------------------------------------


def test_semantic_metrics_alone_never_make_a_sweep_candidate(
    db_conn, cleanup, grading
):
    """An old answer of a project whose only automatic method is semantic is
    not backfilled; the same answer under a lexical method is."""
    user, project, task, annotation = grading
    project.evaluation_config = {"evaluation_configs": [CONFIGS[1]]}
    db_conn.commit()

    assert ied.scan_ungraded(db_conn, project) == ([], [])
    assert ied.grading_retry_state(db_conn, project, annotation)["state"] == ied.RETRY_NONE

    project.evaluation_config = {"evaluation_configs": [CONFIGS[0]]}
    db_conn.commit()
    candidates, _partials = ied.scan_ungraded(db_conn, project)
    assert [a.id for a, _task in candidates] == [annotation.id]
    assert ied.grading_retry_state(db_conn, project, annotation)["state"] == ied.RETRY_SWEEP


JUDGE = "llm_judge_reach_probe"


class _ProbeJudge:
    """An overlay judge: fails while ``down``, else writes a 0.55 row."""

    down = True

    def evaluate_single(self, *, db, record_id, immediate_eval_id, task_id,
                        annotation_id, field_name, prediction, judge_run_id,
                        evaluation_config_id, metric, **_kwargs):
        if self.down:
            raise RuntimeError("judge outage")
        db.add(
            TaskEvaluation(
                id=record_id,
                evaluation_id=immediate_eval_id,
                judge_run_id=judge_run_id,
                task_id=task_id,
                annotation_id=annotation_id,
                generation_id=None,
                field_name=field_name,
                evaluation_config_id=evaluation_config_id,
                answer_type="text",
                ground_truth="",
                prediction=prediction,
                metrics={metric: {"value": 0.55, "method": metric, "details": {}}},
                passed=True,
            )
        )
        db.commit()
        return {"status": "completed", "record_id": record_id, "metric": metric}


@pytest.mark.parametrize("judge_down", [True, False])
def test_only_the_judge_counts_as_graded_when_one_is_configured(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch, judge_down
):
    """Judge + lexical + semantic on submit. A failed judge leaves the answer
    ungraded for the sweep and the retrigger although the lexical and the
    semantic rows are in; a judge row grades it."""
    from evaluation import orchestration

    judge = _ProbeJudge()
    judge.down = judge_down
    monkeypatch.setattr(
        orchestration, "resolve_inline_judge", lambda name: judge if name == JUDGE else None
    )
    user, project, task, annotation = grading
    configs = [_config("cfg-judge", JUDGE), CONFIGS[0], CONFIGS[1]]
    project.evaluation_config = {"evaluation_configs": configs}
    db_conn.commit()
    run_id = _grade_on_submit(db_conn, cleanup, grading, configs)
    tasks.run_single_sample_heavy_metrics.run(**lanes["heavy"][0])
    rows = {r.evaluation_config_id: r for r in _rows(db_conn, run_id)}
    assert rows["cfg-exact"].metrics["exact_match"]["value"] == 1.0
    assert rows["cfg-bert"].metrics["bertscore"]["value"] == pytest.approx(0.76)
    assert bool(rows["cfg-judge"].metrics[JUDGE].get("error")) is judge_down

    candidates, partials = ied.scan_ungraded(db_conn, project)
    outcome = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    if outcome.run_id != run_id:
        cleanup.evaluation_run_ids.append(outcome.run_id)

    if judge_down:
        assert [a.id for a, _task in candidates] == [annotation.id]
        assert outcome.status == ied.OUTCOME_DISPATCHED
    else:
        assert candidates == [] and partials == []
        assert (outcome.status, outcome.run_id) == (ied.OUTCOME_GRADED, run_id)


def test_a_held_sheet_judge_leaves_the_lexical_grade_standing(
    db_conn, cleanup, grading, lanes
):
    """A sheet judge on a task without a Bewertungsbogen is held; the lexical
    method grades the answer and the student is told once. The retrigger and
    the sweep take that lexical row as the grade while the judge is held:
    no second dispatch, no duplicate row, no second notice."""
    user, project, task, annotation = grading
    sheet_judge = {**_config("cfg-sheet", "llm_judge_rubric")}
    project.evaluation_config = {"evaluation_configs": [sheet_judge, CONFIGS[0]]}
    db_conn.commit()
    first = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    cleanup.evaluation_run_ids.append(first.run_id)
    assert first.status == ied.OUTCOME_DISPATCHED
    (kwargs,) = lanes["dispatched"]
    assert [c["id"] for c in kwargs["evaluation_configs"]] == ["cfg-exact"]
    tasks.run_single_sample_evaluation.run(**kwargs)
    assert lanes["notified"] == [first.run_id]

    again = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    candidates, _partials = ied.scan_ungraded(db_conn, project)

    assert (again.status, again.run_id) == (ied.OUTCOME_GRADED, first.run_id)
    assert candidates == []
    assert len(lanes["dispatched"]) == 1
    assert [r.evaluation_config_id for r in _rows(db_conn, first.run_id)] == ["cfg-exact"]
    assert lanes["notified"] == [first.run_id]


def test_a_task_starting_during_settlement_waits_and_does_nothing(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    """The settler holds the run's lock from its check to the commit that
    completes the run. A task that starts while the error row is being
    written waits for that commit, then finds the run terminal: one
    completion, one settlement (failed), no notice."""
    import threading

    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    (heavy,) = lanes["heavy"]
    _lane_times(db_conn, run_id, queued_at=_ago(121))
    late = []
    write_rows = ied.write_heavy_lane_error_rows

    def _rows_while_a_task_starts(db, run, message):
        written = write_rows(db, run, message)
        task = threading.Thread(
            target=lambda: late.append(tasks.run_single_sample_heavy_metrics.run(**heavy))
        )
        task.start()
        task.join(timeout=1)
        assert task.is_alive(), "the task must wait for the settler's lock"
        late.append(task)
        return written

    monkeypatch.setattr(ied, "write_heavy_lane_error_rows", _rows_while_a_task_starts)

    assert ied.settle_overdue_heavy_lane(db_conn, _run(db_conn, run_id)) is True
    task = late.pop()
    task.join(timeout=30)

    assert late == [{"status": "skipped", "evaluation_record_id": run_id}]
    assert "bertscore" not in heavy_model
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["error"] == ied.HEAVY_LANE_TIMEOUT
    assert _run(db_conn, run_id).status == "completed"
    assert lanes["settled"] == [(run_id, False)]
    assert lanes["notified"] == []


def test_a_redelivered_task_is_measured_from_its_own_start(
    db_conn, cleanup, grading, heavy_model, lanes, monkeypatch
):
    """The first worker started the job 25 min ago and was lost (past its
    deadline, start + 660 s + 5 min). The message was redelivered and waited
    20 min behind a batch. The redelivered task stamps its own start, so the
    settler looking while it computes does nothing, and the task delivers
    the score."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, [CONFIGS[1]])
    (heavy,) = lanes["heavy"]
    _lane_times(db_conn, run_id, queued_at=_ago(45), started_at=_ago(25))
    looks = []
    compute = tasks._run_immediate_config_job

    def _job_while_the_settler_looks(**kwargs):
        looks.append(ied.settle_overdue_heavy_lane(db_conn, _run(db_conn, run_id)))
        return compute(**kwargs)

    monkeypatch.setattr(tasks, "_run_immediate_config_job", _job_while_the_settler_looks)

    out = tasks.run_single_sample_heavy_metrics.run(**heavy)

    assert looks == [False]
    assert out["status"] == "completed"
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["value"] == pytest.approx(0.76)
    assert _run(db_conn, run_id).status == "completed"
    assert lanes["settled"] == [(run_id, True)]
