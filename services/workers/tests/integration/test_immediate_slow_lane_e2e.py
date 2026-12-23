"""Gradings on submit by a slow custom model, on the real test Postgres.

Lecturer report after a real exam (2026-12): a self-hosted model with a
long request timeout graded on submit under the quick lane's fixed limit
(420 s soft), so every judge call got 390 s whatever the model allowed; a
grading that timed out was retried by the hourly sweep under the same
limit, so a model that is always slower failed every time.

Now:

* a grading whose custom judge has a request timeout longer than the quick
  lane leaves its calls runs as ``SLOW_GRADING_TASK`` on its own queue;
  one whose judge fits stays on the quick lane;
* the quick task hands such a grading to the slow lane under the same run
  when a dispatcher sent it the quick way;
* a grading that times out on the quick lane is graded again on the slow
  lane at once (a partly graded answer only for the configs still without
  a grade); one that times out there again ten minutes later (well
  within the hour), and after ``SLOW_LANE_MAX_TIMEOUTS`` slow timeouts the
  answer is left alone and its retry state says ``model_timeout``;
* a grading whose worker was lost (killed past its shutdown grace) is
  failed by the hourly sweep and graded again, and its message, delivered
  again later, grades nothing.

The judge is a local OpenAI-compatible stub; its silence limit is scaled
down to one second so a "slow" endpoint times out in tests.
"""

import importlib
import json
import time
import types
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from mock_chat_server import mock_chat_server
from models import EvaluationRun, LLMModel, TaskEvaluation

import celery_queues
import eval_field_classification
import immediate_eval_dispatch as ied
import tasks
from ai_services import deepinfra_service

# The package exports the service instance under the module's name.
user_aware_ai_service = importlib.import_module("ai_services.user_aware_ai_service")

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIG_ID = "slow-judge-cfg"
FAST_CONFIG_ID = "fast-judge-cfg"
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


def _config(model_id, config_id=CONFIG_ID):
    return {
        "id": config_id,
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
        celery_queues.SLOW_GRADING if lane == ied.LANE_SLOW else celery_queues.INTERACTIVE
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
    assert grading.queue == celery_queues.SLOW_GRADING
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


def _rows(db_conn, run_id):
    db_conn.expire_all()
    return db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()


def _partly_timed_out_grading(db_conn, custom_judge, submission, dispatch, stub_judge, fast_server):
    """Submit with two judges: the slow one times out, the fast one grades."""
    student, project, task, annotation = submission
    slow_model = custom_judge(stub_judge.base_url, student)
    fast_model = custom_judge(fast_server.base_url, student)
    fast_server.reply(SCORE)
    project.evaluation_config = {
        "evaluation_configs": [_config(slow_model.id), _config(fast_model.id, FAST_CONFIG_ID)]
    }
    db_conn.commit()
    _ensure(db_conn, project, task, annotation)
    [first] = _runs(db_conn, project.id)
    assert first.eval_metadata[ied.TIMED_OUT_KEY] is True
    scored = {
        row.evaluation_config_id
        for row in _rows(db_conn, first.id)
        if ied.row_has_real_score_for(row.metrics, {"llm_judge_correctness"})
    }
    assert scored == {FAST_CONFIG_ID}
    stub_judge.slow = False
    stub_judge.reply(SCORE)
    return first


def _assert_only_the_timed_out_config_was_graded_again(db_conn, project, task, annotation, first, regrade_run, fast_server):
    assert regrade_run.status == "completed"
    assert regrade_run.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
    assert [c["id"] for c in regrade_run.eval_metadata["configs"]] == [CONFIG_ID]
    [row] = _rows(db_conn, regrade_run.id)
    assert row.evaluation_config_id == CONFIG_ID
    assert ied.row_has_real_score_for(row.metrics, {"llm_judge_correctness"})
    # The fast judge's grade stands: it was called once, on submit.
    assert len(fast_server.bodies) == 1
    assert [r.evaluation_config_id for r in _rows(db_conn, first.id) if r.evaluation_config_id == FAST_CONFIG_ID] == [FAST_CONFIG_ID]
    assert _ensure(db_conn, project, task, annotation).status == ied.OUTCOME_GRADED


def test_a_partly_timed_out_grading_regrades_only_the_timed_out_config(
    db_conn, custom_judge, submission, dispatch, stub_judge
):
    """The fast judge's real score made the answer count as graded, so the
    regrade used to grade nothing and the slow judge's grade stayed missing."""
    _student, project, task, annotation = submission
    with mock_chat_server() as fast_server:
        first = _partly_timed_out_grading(
            db_conn, custom_judge, submission, dispatch, stub_judge, fast_server
        )
        [regrade] = _regrades(dispatch)
        assert regrade.countdown == 0
        assert tasks.regrade_timed_out_grading.run(**regrade.kwargs)["status"] == ied.OUTCOME_DISPATCHED
        _first, second = _runs(db_conn, project.id)
        assert second.eval_metadata["trigger"] == ied.TIMEOUT_RETRY_TRIGGER
        _assert_only_the_timed_out_config_was_graded_again(
            db_conn, project, task, annotation, first, second, fast_server
        )


def test_the_sweep_regrades_the_timed_out_config_of_a_partly_graded_answer(
    db_conn, custom_judge, submission, dispatch, stub_judge
):
    """When the immediate regrade got lost, the hourly sweep picks the
    partly graded answer up instead of only reporting it."""
    _student, project, task, annotation = submission
    with mock_chat_server() as fast_server:
        first = _partly_timed_out_grading(
            db_conn, custom_judge, submission, dispatch, stub_judge, fast_server
        )
        annotation.created_at = annotation.created_at.replace(year=annotation.created_at.year - 1)
        db_conn.commit()
        candidates, partials = ied.scan_ungraded(db_conn, project)
        assert [a.id for a, _t in candidates] == [annotation.id]
        assert partials == []
        assert tasks.sweep_missing_immediate_evals.run()["dispatched"] >= 1
        [sweep_run] = [
            r for r in _runs(db_conn, project.id) if r.eval_metadata["trigger"] == ied.SWEEP_TRIGGER
        ]
        _assert_only_the_timed_out_config_was_graded_again(
            db_conn, project, task, annotation, first, sweep_run, fast_server
        )


def _in_flight_run(db_conn, cleanup, project, student, annotation_id, **meta):
    run_id = str(uuid.uuid4())
    db_conn.add(
        EvaluationRun(
            id=run_id,
            project_id=project.id,
            model_id="immediate",
            evaluation_type_ids=["llm_judge_correctness"],
            status="running",
            created_by=student.id,
            eval_metadata={
                "evaluation_type": "immediate",
                "annotation_id": str(annotation_id),
                "configs": [{"id": CONFIG_ID, "metric": "llm_judge_correctness"}],
                "expected_config_count": 1,
                **meta,
            },
            metrics={},
        )
    )
    db_conn.commit()
    cleanup.evaluation_run_ids.append(run_id)
    return run_id


def _ago(delta):
    return (datetime.now(timezone.utc) - delta).isoformat()


def test_only_a_grading_past_its_lanes_lease_counts_as_lost(db_conn, cleanup, submission):
    """The lease is the lane's hard limit (3600 s slow, 480 s quick) plus
    five minutes; a grading not started yet has no stamp and may wait."""
    student, project, _task, _annotation = submission
    stamp = ied.GRADING_STARTED_KEY
    lost_slow = _in_flight_run(
        db_conn, cleanup, project, student, uuid.uuid4(),
        lane=ied.LANE_SLOW, **{stamp: _ago(timedelta(minutes=66))},
    )
    alive_slow = _in_flight_run(
        db_conn, cleanup, project, student, uuid.uuid4(),
        lane=ied.LANE_SLOW, **{stamp: _ago(timedelta(minutes=30))},
    )
    lost_quick = _in_flight_run(
        db_conn, cleanup, project, student, uuid.uuid4(),
        lane=ied.LANE_QUICK, **{stamp: _ago(timedelta(minutes=14))},
    )
    queued = _in_flight_run(db_conn, cleanup, project, student, uuid.uuid4(), lane=ied.LANE_SLOW)

    reaped = ied.reap_lost_immediate_runs(db_conn)

    assert {lost_slow, lost_quick} <= set(reaped)
    assert not {alive_slow, queued} & set(reaped)
    db_conn.expire_all()
    status = {r.id: r.status for r in _runs(db_conn, project.id)}
    assert status == {lost_slow: "failed", lost_quick: "failed", alive_slow: "running", queued: "running"}


def test_a_grading_whose_worker_was_lost_is_graded_again_and_its_message_grades_nothing(
    db_conn, cleanup, custom_judge, submission, dispatch
):
    """A slow-lane grading killed with its worker (a rollout past the 600 s
    grace) stayed ``running``, so every retry took it for in flight and the
    answer was never graded."""
    student, project, task, annotation = submission
    with mock_chat_server() as server:
        server.reply(SCORE)
        model = custom_judge(server.base_url, student, 900)
        _grade_with(db_conn, project, model)
        lost = _in_flight_run(
            db_conn, cleanup, project, student, annotation.id,
            lane=ied.LANE_SLOW,
            **{ied.GRADING_STARTED_KEY: _ago(timedelta(minutes=66))},
        )
        assert _ensure(db_conn, project, task, annotation).status == ied.OUTCOME_IN_FLIGHT
        annotation.created_at = annotation.created_at.replace(year=annotation.created_at.year - 1)
        db_conn.commit()

        result = tasks.sweep_missing_immediate_evals.run()

        assert result["lost"] >= 1
        lost_run, regrade = _runs(db_conn, project.id)
        assert lost_run.id == lost
        assert lost_run.status == "failed"
        assert lost_run.eval_metadata[ied.TIMED_OUT_KEY] is True
        assert lost_run.eval_metadata[ied.WORKER_LOST_KEY] is True
        assert regrade.eval_metadata["trigger"] == ied.SWEEP_TRIGGER
        assert regrade.eval_metadata[ied.LANE_KEY] == ied.LANE_SLOW
        assert regrade.status == "completed"

        # The broker hands the lost grading's message out again once the
        # worker is gone: its run has finished, so it grades nothing.
        graded_before = len(server.bodies)
        redelivered = tasks.run_single_sample_evaluation_slow.run(
            evaluation_record_id=lost,
            project_id=project.id,
            task_id=task.id,
            annotation_id=annotation.id,
            evaluation_configs=[_config(model.id)],
            annotation_results={"loesung": "Sie ist zulässig."},
            task_data=task.data,
            organization_id=None,
            user_id=student.id,
        )
    assert redelivered["status"] == "skipped"
    assert len(server.bodies) == graded_before
    assert _rows(db_conn, lost) == []
    assert _runs(db_conn, project.id)[0].status == "failed"
