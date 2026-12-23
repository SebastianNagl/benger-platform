"""Gradings on submit by a slow custom model, on the real test Postgres.

Lecturer report after a real exam (2026-12): a self-hosted model with a
long request timeout graded on submit under the quick lane's fixed limit
(420 s soft), so every judge call got 390 s whatever the model allowed; a
grading that timed out was retried by the hourly sweep under the same
limit, so a model that is always slower failed every time.

Now:

* a grading whose custom judge has a request timeout longer than the quick
  lane leaves its calls runs as ``SLOW_GRADING_TASK`` on the evaluation
  queue; one whose judge fits stays on the quick lane;
* the quick task hands such a grading to the slow lane under the same run
  when a dispatcher sent it the quick way;
* a grading that times out on the quick lane is graded again on the slow
  lane at once; one that times out there again ten minutes later (well
  within the hour), and after ``SLOW_LANE_MAX_TIMEOUTS`` slow timeouts the
  answer is left alone and its retry state says ``model_timeout``.

The judge is a local OpenAI-compatible stub; its silence limit is scaled
down to one second so a "slow" endpoint times out in tests.
"""

import importlib
import json
import time
import types
import uuid

import pytest
from mock_chat_server import mock_chat_server
from models import EvaluationRun, LLMModel

import celery_queues
import eval_field_classification
import immediate_eval_dispatch as ied
import tasks
from ai_services import deepinfra_service

# The package exports the service instance under the module's name.
user_aware_ai_service = importlib.import_module("ai_services.user_aware_ai_service")

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIG_ID = "slow-judge-cfg"
SCORE = json.dumps({"score": 0.8, "reasoning": "Richtig."})
#: Silence limit of the stub judge in these tests, and how long a "slow"
#: request of the stub stays silent.
SILENCE_S = 1
SLOW_S = 1.6


@pytest.fixture(autouse=True)
def answers_are_human_fields(monkeypatch):
    monkeypatch.setitem(
        eval_field_classification._RULES,
        "llm_judge_correctness",
        eval_field_classification.unprefixed_is_human,
    )


@pytest.fixture()
def custom_judge(db_conn, cleanup, monkeypatch):
    """A custom judge model of ``owner`` at ``base_url``."""
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)

    def _make(base_url, owner, request_timeout_seconds=None):
        model = LLMModel(
            id=f"custom-{uuid.uuid4()}",
            name="Self-hosted judge",
            provider="Custom",
            model_type="chat",
            capabilities=["text_generation"],
            is_official=False,
            is_private=True,
            created_by=owner.id,
            base_url=base_url,
            endpoint_model_name="uni/judge",
            requires_api_key=False,
            request_timeout_seconds=request_timeout_seconds,
        )
        db_conn.add(model)
        db_conn.commit()
        cleanup.model_ids.append(model.id)
        return model

    return _make


def _config(model_id):
    return {
        "id": CONFIG_ID,
        "metric": "llm_judge_correctness",
        "enabled": True,
        "prediction_fields": ["loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {"judge_model": model_id, "score_scale": "0-1"},
    }


@pytest.fixture()
def submission(db_conn, make_user, make_project, make_task, make_annotation):
    student = make_user()
    project = make_project(created_by=student.id)
    project.immediate_evaluation_enabled = True
    db_conn.commit()
    task = make_task(
        project.id, {"musterloesung": "Die Klage ist zulässig."}, created_by=student.id
    )
    annotation = make_annotation(
        project.id,
        task.id,
        completed_by=student.id,
        result=[
            {"from_name": "loesung", "type": "textarea", "value": {"text": ["Sie ist zulässig."]}}
        ],
    )
    return student, project, task, annotation


@pytest.fixture()
def dispatch(cleanup, monkeypatch):
    """Capture every Celery send of the dispatcher and the worker. Gradings
    run inline on the task they were sent to; a regrade is only recorded,
    so a test runs it when it means to."""
    sent = []
    graders = {
        ied.QUICK_GRADING_TASK: tasks.run_single_sample_evaluation,
        ied.SLOW_GRADING_TASK: tasks.run_single_sample_evaluation_slow,
    }

    def _send(name, kwargs, queue, countdown=0):
        sent.append(types.SimpleNamespace(name=name, kwargs=kwargs, queue=queue, countdown=countdown))
        if name in graders:
            cleanup.evaluation_run_ids.append(kwargs["evaluation_record_id"])
            graders[name].run(**kwargs)

    monkeypatch.setattr(ied, "_dispatch_task", _send)
    return sent


@pytest.fixture()
def stub_judge(monkeypatch):
    """The stub endpoint, silent past the judge's silence limit while
    ``slow`` is set, answering at once otherwise."""

    async def _no_wait(_delay):
        return None

    monkeypatch.setattr(deepinfra_service, "_sleep", _no_wait)
    monkeypatch.setattr(
        user_aware_ai_service, "custom_model_request_timeout", lambda _model: SILENCE_S
    )
    with mock_chat_server() as server:
        server.slow = True

        def _on_request(_body):
            if server.slow:
                time.sleep(SLOW_S)

        server.on_request = _on_request
        yield server


def _runs(db_conn, project_id):
    db_conn.expire_all()
    return (
        db_conn.query(EvaluationRun)
        .filter(EvaluationRun.project_id == project_id, EvaluationRun.model_id == "immediate")
        .order_by(EvaluationRun.created_at, EvaluationRun.id)
        .all()
    )


def _grade_with(db_conn, project, model):
    project.evaluation_config = {"evaluation_configs": [_config(model.id)]}
    db_conn.commit()


def _ensure(db_conn, project, task, annotation):
    return ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation)


def _gradings(sent):
    return [s for s in sent if s.name in (ied.QUICK_GRADING_TASK, ied.SLOW_GRADING_TASK)]


def _regrades(sent):
    return [s for s in sent if s.name == tasks.REGRADE_TIMED_OUT_TASK]


@pytest.mark.parametrize(
    "request_timeout,lane",
    [(None, ied.LANE_QUICK), (300, ied.LANE_QUICK), (390, ied.LANE_QUICK), (391, ied.LANE_SLOW), (900, ied.LANE_SLOW)],
)
def test_the_lane_follows_the_judges_request_timeout(
    db_conn, custom_judge, submission, dispatch, request_timeout, lane
):
    student, project, task, annotation = submission
    with mock_chat_server() as server:
        server.reply(SCORE)
        model = custom_judge(server.base_url, student, request_timeout)
        _grade_with(db_conn, project, model)
        outcome = _ensure(db_conn, project, task, annotation)

    assert outcome.status == ied.OUTCOME_DISPATCHED
    [grading] = _gradings(dispatch)
    assert grading.name == ied.grading_task(lane)
    assert grading.queue == celery_queues.queue_for(grading.name)
    assert grading.queue == (
        celery_queues.EVALUATION if lane == ied.LANE_SLOW else celery_queues.INTERACTIVE
    )
    [run] = _runs(db_conn, project.id)
    assert run.eval_metadata[ied.LANE_KEY] == lane
    if lane == ied.LANE_SLOW:
        assert run.eval_metadata[ied.SLOW_LANE_REASON_KEY] == {"slow_judge_models": [model.id]}
    # Graded either way; the slow lane runs the same grading.
    assert run.status == "completed"
    assert _regrades(dispatch) == []


def test_a_quick_send_of_a_slow_grading_is_handed_to_the_slow_lane(
    db_conn, cleanup, custom_judge, submission, dispatch
):
    """The overlay's /immediate endpoint sends the quick task itself."""
    student, project, task, annotation = submission
    with mock_chat_server() as server:
        server.reply(SCORE)
        model = custom_judge(server.base_url, student, 900)
        run_id = str(uuid.uuid4())
        db_conn.add(
            EvaluationRun(
                id=run_id,
                project_id=project.id,
                model_id="immediate",
                evaluation_type_ids=["llm_judge_correctness"],
                status="running",
                created_by=student.id,
                eval_metadata={"evaluation_type": "immediate", "annotation_id": annotation.id},
                metrics={},
            )
        )
        db_conn.commit()
        cleanup.evaluation_run_ids.append(run_id)
        kwargs = dict(
            evaluation_record_id=run_id,
            project_id=project.id,
            task_id=task.id,
            annotation_id=annotation.id,
            evaluation_configs=[_config(model.id)],
            annotation_results={"loesung": "Sie ist zulässig."},
            task_data=task.data,
            organization_id=None,
            user_id=student.id,
        )
        result = tasks.run_single_sample_evaluation.run(**kwargs)

    assert result == {"status": "handed_off", "evaluation_record_id": run_id, "lane": "slow"}
    [grading] = _gradings(dispatch)
    assert grading.name == ied.SLOW_GRADING_TASK
    assert grading.queue == celery_queues.EVALUATION
    assert grading.kwargs == kwargs
    [run] = _runs(db_conn, project.id)
    assert run.id == run_id
    assert run.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
    assert run.status == "completed"


def test_a_timed_out_grading_is_regraded_on_the_slow_lane_until_the_cap(
    db_conn, custom_judge, submission, dispatch, stub_judge
):
    student, project, task, annotation = submission
    model = custom_judge(stub_judge.base_url, student)
    _grade_with(db_conn, project, model)

    # Submit: the quick lane, the judge times out.
    _ensure(db_conn, project, task, annotation)
    [quick] = _runs(db_conn, project.id)
    assert quick.eval_metadata[ied.LANE_KEY] == ied.LANE_QUICK
    assert quick.status == "failed"
    assert quick.eval_metadata[ied.TIMED_OUT_KEY] is True
    # Regraded at once, not after the next hourly sweep.
    [regrade] = _regrades(dispatch)
    assert regrade.countdown == 0
    assert regrade.queue == celery_queues.INTERACTIVE
    assert regrade.kwargs == {
        "project_id": project.id, "task_id": task.id, "annotation_id": annotation.id
    }
    state = ied.grading_retry_state(db_conn, project, annotation)
    assert (state["state"], state["reason"]) == (ied.RETRY_SWEEP, ied.MODEL_TIMEOUT)

    # The regrade runs on the slow lane and times out there too: the next
    # one comes ten minutes later.
    assert tasks.regrade_timed_out_grading.run(**regrade.kwargs)["status"] == ied.OUTCOME_DISPATCHED
    runs = _runs(db_conn, project.id)
    assert len(runs) == 2
    slow = runs[1]
    assert slow.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
    assert slow.eval_metadata[ied.SLOW_LANE_REASON_KEY] == {"previous_timeout": True}
    assert slow.eval_metadata["trigger"] == ied.TIMEOUT_RETRY_TRIGGER
    assert slow.eval_metadata[ied.TIMED_OUT_KEY] is True
    assert _gradings(dispatch)[-1].name == ied.SLOW_GRADING_TASK
    second = _regrades(dispatch)[-1]
    assert second.countdown == tasks.SLOW_LANE_REGRADE_DELAY_SECONDS
    assert second.countdown < 3600

    # The second slow timeout reaches the cap: nothing grades it any more,
    # and the answer says why.
    tasks.regrade_timed_out_grading.run(**second.kwargs)
    assert len(_runs(db_conn, project.id)) == 3
    assert ied.slow_lane_timeout_counts(db_conn, project.id, [annotation.id]) == {
        annotation.id: ied.SLOW_LANE_MAX_TIMEOUTS
    }
    assert tasks.regrade_timed_out_grading.run(**_regrades(dispatch)[-1].kwargs) == {
        "status": "skipped", "reason": "slow_lane_timeouts"
    }
    state = ied.grading_retry_state(db_conn, project, annotation)
    assert (state["state"], state["reason"]) == (ied.RETRY_EXHAUSTED, ied.MODEL_TIMEOUT)

    # The hourly sweep leaves it alone as well.
    graded_before = len(_gradings(dispatch))
    annotation.created_at = annotation.created_at.replace(year=annotation.created_at.year - 1)
    db_conn.commit()
    result = tasks.sweep_missing_immediate_evals.run()
    assert result["timed_out"] >= 1
    assert len(_gradings(dispatch)) == graded_before


def test_the_slow_lane_grades_what_the_quick_lane_could_not(
    db_conn, custom_judge, submission, dispatch, stub_judge
):
    student, project, task, annotation = submission
    model = custom_judge(stub_judge.base_url, student)
    _grade_with(db_conn, project, model)
    _ensure(db_conn, project, task, annotation)
    [regrade] = _regrades(dispatch)

    stub_judge.slow = False
    stub_judge.reply(SCORE)
    tasks.regrade_timed_out_grading.run(**regrade.kwargs)

    quick, slow = _runs(db_conn, project.id)
    assert quick.status == "failed"
    assert slow.status == "completed"
    assert slow.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
    assert not slow.eval_metadata.get(ied.TIMED_OUT_KEY)
    assert len(_regrades(dispatch)) == 1
    # Graded: the sweep has nothing left for it.
    assert ied.graded_run_id(
        db_conn, annotation.id, ied.graded_metrics([_config(model.id)])
    ) == slow.id


def test_the_sweep_retries_a_timed_out_grading_on_the_slow_lane(
    db_conn, custom_judge, submission, dispatch, stub_judge
):
    """When the immediate regrade got lost, the hourly sweep is the
    backstop, and it too grades on the slow lane."""
    student, project, task, annotation = submission
    model = custom_judge(stub_judge.base_url, student)
    _grade_with(db_conn, project, model)
    _ensure(db_conn, project, task, annotation)

    stub_judge.slow = False
    stub_judge.reply(SCORE)
    annotation.created_at = annotation.created_at.replace(year=annotation.created_at.year - 1)
    db_conn.commit()
    assert tasks.sweep_missing_immediate_evals.run()["dispatched"] >= 1

    sweep_runs = [r for r in _runs(db_conn, project.id) if r.eval_metadata["trigger"] == ied.SWEEP_TRIGGER]
    [sweep_run] = sweep_runs
    assert sweep_run.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
    assert sweep_run.status == "completed"
