"""Which configured methods a grading on submit runs, against the real test
Postgres.

Owner's rule (core 2.118): a grading on submit runs the deterministic
methods and the LLM judges a project configures. The semantic and
factuality metrics (``metric_filters.BATCH_ONLY_METRICS``: BERTScore,
MoverScore, semantic similarity, the historical word-level mover label,
FactCC, QAGS, coherence) run in batch evaluation only.

* A batch-only metric is neither listed nor run: the dispatcher leaves it
  out, and the worker leaves it out of a run an older release listed it on.
  No model is loaded on submit.
* A method the worker never runs is never listed: ``text_pattern`` with its
  feature flag off for the submitter is neither counted nor shown.
* A hand-off to the retired evaluation lane that an older release queued is
  closed without computing anything (``tasks.close_retired_heavy_lane``).

The extended package is faked through ``sys.modules``; the Celery sends are
captured. The semantic metric's computation is recorded, not run, so the
test loads no model and sees any attempt to compute one.
"""

import sys
import types
import uuid

import pytest

import celery_queues
import immediate_eval_dispatch as ied
import tasks
from metric_filters import BATCH_ONLY_METRICS
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]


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
def computed(monkeypatch):
    """Records every metric the evaluator computes; a batch-only metric is
    answered with a fixed value instead of loading its model."""
    from ml_evaluation.sample_evaluator import SampleEvaluator

    seen = []
    original = SampleEvaluator._compute_metric_with_details

    def _compute(self, metric_name, *args, **kwargs):
        seen.append(metric_name)
        if metric_name in BATCH_ONLY_METRICS:
            return {"value": 0.76, "method": metric_name, "details": {}, "error": None}
        return original(self, metric_name, *args, **kwargs)

    monkeypatch.setattr(SampleEvaluator, "_compute_metric_with_details", _compute)
    return seen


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


@pytest.fixture
def lanes(monkeypatch):
    """Records the finalize hook, the student's notices and the dispatches
    (captured, not run)."""
    seen = {"settled": [], "notified": [], "dispatched": []}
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
    monkeypatch.setattr(
        ied,
        "_dispatch_task",
        lambda name, kwargs, queue: seen["dispatched"].append((name, kwargs)),
    )
    return seen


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


def _grade_on_submit(db_conn, cleanup, grading, configs):
    """Run the on-submit worker for ``configs``; returns the run id."""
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


@pytest.mark.parametrize("metric", sorted(BATCH_ONLY_METRICS))
def test_dispatch_lists_neither_a_batch_only_nor_a_flagged_off_method(
    db_conn, cleanup, grading, lanes, metric
):
    user, project, task, annotation = grading
    project.evaluation_config = {
        "evaluation_configs": [CONFIGS[0], _config("cfg-batch", metric), CONFIGS[2]]
    }
    db_conn.commit()

    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation
    )
    cleanup.evaluation_run_ids.append(outcome.run_id)

    assert outcome.status == ied.OUTCOME_DISPATCHED
    run = _run(db_conn, outcome.run_id)
    assert [c["id"] for c in run.eval_metadata["configs"]] == ["cfg-exact"]
    assert run.eval_metadata["expected_config_count"] == 1
    ((name, kwargs),) = lanes["dispatched"]
    assert name == "tasks.run_single_sample_evaluation"
    assert [c["id"] for c in kwargs["evaluation_configs"]] == ["cfg-exact"]


def test_a_project_with_only_semantic_methods_grades_nothing_on_submit(
    db_conn, cleanup, grading, lanes
):
    """No eligible method: no run, no dispatch, no sweep candidate."""
    user, project, task, annotation = grading
    project.evaluation_config = {
        "evaluation_configs": [CONFIGS[1], _config("cfg-sim", "semantic_similarity")]
    }
    db_conn.commit()

    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation
    )

    assert outcome.status == ied.OUTCOME_NO_CONFIGS
    assert outcome.run_id is None
    assert lanes["dispatched"] == []
    assert ied.scan_ungraded(db_conn, project) == ([], [])
    assert (
        ied.grading_retry_state(db_conn, project, annotation)["state"] == ied.RETRY_NONE
    )

    project.evaluation_config = {"evaluation_configs": [CONFIGS[0]]}
    db_conn.commit()
    candidates, _partials = ied.scan_ungraded(db_conn, project)
    assert [a.id for a, _task in candidates] == [annotation.id]
    assert (
        ied.grading_retry_state(db_conn, project, annotation)["state"]
        == ied.RETRY_SWEEP
    )


def test_the_worker_never_runs_a_semantic_metric_it_is_handed(
    db_conn, cleanup, grading, computed, lanes
):
    """A message queued by an older release still names BERTScore: the worker
    grades the lexical method, never computes the semantic one, completes
    the run at once and settles it once."""
    run_id = _grade_on_submit(db_conn, cleanup, grading, CONFIGS[:2])

    assert "bertscore" not in computed
    rows = _rows(db_conn, run_id)
    assert [r.evaluation_config_id for r in rows] == ["cfg-exact"]
    assert rows[0].metrics["exact_match"]["value"] == 1.0
    assert rows[0].grading_origin == "submit"
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert "heavy_lane" not in (run.eval_metadata or {})
    assert lanes["settled"] == [(run_id, True)]
    assert lanes["notified"] == [run_id]


def test_worker_unlists_a_method_it_does_not_run(
    db_conn, cleanup, grading, computed, lanes
):
    """A run created before dispatch that lists ``bertscore`` (batch only)
    and ``text_pattern`` (flag off for the submitter) loses both from its
    list, so the modal never shows a method the worker does not run."""
    user, project, task, annotation = grading
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    db_conn.add(
        EvaluationRun(
            id=run_id,
            project_id=project.id,
            model_id="immediate",
            evaluation_type_ids=[c["metric"] for c in CONFIGS],
            status="running",
            created_by=user.id,
            eval_metadata={
                "evaluation_type": "immediate",
                "annotation_id": annotation.id,
                "expected_config_count": 3,
                "configs": [
                    {"id": c["id"], "metric": c["metric"], "display_name": c["id"]}
                    for c in CONFIGS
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
        evaluation_configs=CONFIGS,
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )

    run = _run(db_conn, run_id)
    assert [c["id"] for c in run.eval_metadata["configs"]] == ["cfg-exact"]
    assert run.eval_metadata["expected_config_count"] == 1
    assert computed == ["exact_match"]
    assert run.status == "completed"


# ---------------------------------------------------------------------------
# A hand-off to the evaluation lane an older release queued.
# ---------------------------------------------------------------------------


def _old_release_run(db_conn, cleanup, grading, *, settled, with_lexical_row):
    """The state a pre-2.118 grading on submit left while its semantic metric
    waited on the evaluation lane: the run in flight, a judge run per method,
    the lexical row (when graded) and ``eval_metadata["heavy_lane"]``.
    Returns the run id and the kwargs of the queued message."""
    user, project, task, annotation = grading
    run_id = str(uuid.uuid4())
    cleanup.evaluation_run_ids.append(run_id)
    configs = CONFIGS[:2] if with_lexical_row else [CONFIGS[1]]
    db_conn.add(
        EvaluationRun(
            id=run_id,
            project_id=project.id,
            model_id="immediate",
            evaluation_type_ids=[c["metric"] for c in configs],
            status="running",
            created_by=user.id,
            eval_metadata={
                "evaluation_type": "immediate",
                "annotation_id": annotation.id,
                "expected_config_count": len(configs),
                "configs": [
                    {"id": c["id"], "metric": c["metric"], "display_name": c["id"]}
                    for c in configs
                ],
            },
            metrics={},
        )
    )
    db_conn.flush()
    semantic_judge_run = str(uuid.uuid4())
    db_conn.add(
        EvaluationJudgeRun(
            id=semantic_judge_run, evaluation_id=run_id, run_index=1, status="running"
        )
    )
    if with_lexical_row:
        lexical_judge_run = str(uuid.uuid4())
        db_conn.add(
            EvaluationJudgeRun(
                id=lexical_judge_run,
                evaluation_id=run_id,
                run_index=0,
                status="running",
            )
        )
        db_conn.flush()
        db_conn.add(
            TaskEvaluation(
                id=str(uuid.uuid4()),
                evaluation_id=run_id,
                judge_run_id=lexical_judge_run,
                evaluation_config_id="cfg-exact",
                task_id=task.id,
                annotation_id=annotation.id,
                field_name="loesung",
                answer_type="text",
                ground_truth="ja",
                prediction="ja",
                metrics={"exact_match": {"value": 1.0, "method": "exact_match"}},
                passed=True,
                grading_origin="submit",
            )
        )
    job = {
        "metric_type": "bertscore",
        "field_name": "loesung",
        "judge_run_id": semantic_judge_run,
        "evaluation_config_id": "cfg-bert",
    }
    run = db_conn.query(EvaluationRun).filter(EvaluationRun.id == run_id).one()
    run.eval_metadata = {
        **run.eval_metadata,
        ied.HEAVY_LANE_KEY: {
            "settled": settled,
            "task_id": task.id,
            "annotation_id": annotation.id,
            "jobs": [job],
        },
    }
    db_conn.commit()
    kwargs = {
        "evaluation_record_id": run_id,
        "project_id": project.id,
        "task_id": task.id,
        "annotation_id": annotation.id,
        "jobs": [{**job, "prediction_value": "ja", "reference_value": "ja"}],
        "evaluation_configs": configs,
        "task_data": task.data,
        "organization_id": None,
        "user_id": user.id,
        "settled": settled,
    }
    return run_id, kwargs


def test_the_old_task_name_still_has_a_consumer():
    """Messages an older release queued keep landing on the evaluation pool."""
    assert celery_queues.HEAVY_LANE_TASK in tasks.app.tasks
    # The module attribute is a Celery proxy; compare the task it resolves to.
    assert (
        tasks.app.tasks[celery_queues.HEAVY_LANE_TASK]
        is tasks.close_retired_heavy_lane._get_current_object()
    )
    assert (
        celery_queues.queue_for(celery_queues.HEAVY_LANE_TASK)
        == celery_queues.EVALUATION
    )


def test_a_queued_hand_off_closes_the_settled_grading_without_computing(
    db_conn, cleanup, grading, computed, lanes
):
    """The fast lane already settled the grading: the semantic metric gets an
    error row saying it no longer runs on submit, the run completes with the
    lexical grade, and nothing is settled or announced again."""
    run_id, kwargs = _old_release_run(
        db_conn, cleanup, grading, settled=True, with_lexical_row=True
    )

    out = tasks.close_retired_heavy_lane.run(**kwargs)

    assert out == {"status": "closed", "evaluation_record_id": run_id}
    assert computed == []
    by_config = {r.evaluation_config_id: r for r in _rows(db_conn, run_id)}
    assert set(by_config) == {"cfg-exact", "cfg-bert"}
    assert by_config["cfg-bert"].metrics["bertscore"]["error"] == ied.HEAVY_LANE_RETIRED
    assert by_config["cfg-exact"].metrics["exact_match"]["value"] == 1.0
    run = _run(db_conn, run_id)
    assert run.status == "completed"
    assert any(k.endswith("|exact_match") for k in run.metrics)
    assert lanes["settled"] == []
    assert lanes["notified"] == []

    again = tasks.close_retired_heavy_lane.run(**kwargs)
    assert again["status"] == "skipped"
    assert len(_rows(db_conn, run_id)) == 2


def test_a_queued_semantic_only_hand_off_fails_the_grading_once(
    db_conn, cleanup, grading, computed, lanes
):
    run_id, kwargs = _old_release_run(
        db_conn, cleanup, grading, settled=False, with_lexical_row=False
    )

    tasks.close_retired_heavy_lane.run(**kwargs)

    assert computed == []
    (row,) = _rows(db_conn, run_id)
    assert row.metrics["bertscore"]["error"] == ied.HEAVY_LANE_RETIRED
    assert _run(db_conn, run_id).status == "failed"
    assert lanes["settled"] == [(run_id, False)]
    assert lanes["notified"] == []


# ---------------------------------------------------------------------------
# What the sweep and the retrigger count as graded.
# ---------------------------------------------------------------------------


JUDGE = "llm_judge_reach_probe"


class _ProbeJudge:
    """An overlay judge: fails while ``down``, else writes a 0.55 row."""

    down = True

    def evaluate_single(
        self,
        *,
        db,
        record_id,
        immediate_eval_id,
        task_id,
        annotation_id,
        field_name,
        prediction,
        judge_run_id,
        evaluation_config_id,
        metric,
        **_kwargs
    ):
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
    db_conn, cleanup, grading, computed, lanes, monkeypatch, judge_down
):
    """Judge + lexical on submit. A failed judge leaves the answer ungraded
    for the sweep and the retrigger although the lexical row is in; a judge
    row grades it."""
    from evaluation import orchestration

    judge = _ProbeJudge()
    judge.down = judge_down
    monkeypatch.setattr(
        orchestration,
        "resolve_inline_judge",
        lambda name: judge if name == JUDGE else None,
    )
    user, project, task, annotation = grading
    configs = [_config("cfg-judge", JUDGE), CONFIGS[0], CONFIGS[1]]
    project.evaluation_config = {"evaluation_configs": configs}
    db_conn.commit()
    run_id = _grade_on_submit(db_conn, cleanup, grading, configs)
    rows = {r.evaluation_config_id: r for r in _rows(db_conn, run_id)}
    assert set(rows) == {"cfg-judge", "cfg-exact"}
    assert rows["cfg-exact"].metrics["exact_match"]["value"] == 1.0
    assert bool(rows["cfg-judge"].metrics[JUDGE].get("error")) is judge_down
    assert "bertscore" not in computed

    candidates, partials = ied.scan_ungraded(db_conn, project)
    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation
    )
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
    ((_name, kwargs),) = lanes["dispatched"]
    assert [c["id"] for c in kwargs["evaluation_configs"]] == ["cfg-exact"]
    tasks.run_single_sample_evaluation.run(**kwargs)
    assert lanes["notified"] == [first.run_id]

    again = ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)
    candidates, _partials = ied.scan_ungraded(db_conn, project)

    assert (again.status, again.run_id) == (ied.OUTCOME_GRADED, first.run_id)
    assert candidates == []
    assert len(lanes["dispatched"]) == 1
    assert [r.evaluation_config_id for r in _rows(db_conn, first.run_id)] == [
        "cfg-exact"
    ]
    assert lanes["notified"] == [first.run_id]


def test_a_regrade_into_the_same_run_revives_the_judge_run_a_cancel_left_failed(
    db_conn, cleanup, grading, lanes, monkeypatch
):
    """A later dispatch into the same run reuses that run's judge run. One a
    cancel left 'failed' is revived to 'running' (no error) before the grading
    jobs start, so the regrade is not shown as failed while it runs."""
    user, project, task, annotation = grading
    run_id = _grade_on_submit(db_conn, cleanup, grading, CONFIGS[:1])
    for row in _rows(db_conn, run_id):
        db_conn.delete(row)
    judge_runs = (
        db_conn.query(EvaluationJudgeRun)
        .filter(EvaluationJudgeRun.evaluation_id == run_id)
        .all()
    )
    assert judge_runs
    for jr in judge_runs:
        jr.status = "failed"
        jr.error_message = "Parent EvaluationRun cancelled"
    db_conn.commit()
    reused_ids = {jr.id for jr in judge_runs}

    at_start = []
    real_run_jobs = tasks._run_immediate_jobs_in_threads

    def _spy(jobs, **kwargs):
        db_conn.expire_all()
        for job in jobs:
            jr = (
                db_conn.query(EvaluationJudgeRun)
                .filter(EvaluationJudgeRun.id == job["judge_run_id"])
                .one()
            )
            at_start.append((jr.id in reused_ids, jr.status, jr.error_message))
        return real_run_jobs(jobs, **kwargs)

    monkeypatch.setattr(tasks, "_run_immediate_jobs_in_threads", _spy)

    tasks.run_single_sample_evaluation.run(
        evaluation_record_id=run_id,
        project_id=project.id,
        task_id=task.id,
        annotation_id=annotation.id,
        evaluation_configs=CONFIGS[:1],
        annotation_results={"loesung": "ja"},
        task_data=task.data,
        user_id=user.id,
    )

    assert at_start == [(True, "running", None)]
    assert [r.evaluation_config_id for r in _rows(db_conn, run_id)] == ["cfg-exact"]
