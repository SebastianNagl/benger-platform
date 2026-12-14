"""Gradings on submit whose judge has no API key, against the real test Postgres.

Prod regression (project "HK 754 (Zivilrecht)", a group without an OpenAI
key): the only submission's grading failed with "all judge_runs failed: No
API key found for judge model 'gpt-6-luna'". The hourly sweep retried it six
times, one hour apart, stopped at ``SWEEP_MAX_ATTEMPTS`` and nobody was told.

Now a grading that fails because no key resolves for its judge:

* is marked ``judge_key_missing`` on its run;
* tells the project owner once per project and judge (one in-app notice,
  not one per submission, sweep or retrigger);
* is not retried by the sweep (retrying cannot succeed until someone adds a
  key), while a grading that also failed for another reason keeps its
  retries; a manual retrigger still dispatches.

The sweep's Celery send runs the real worker task inline. The judges are
faked at the point where they would resolve their key; the notification
service is captured.
"""

import sys
import types
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import OperationalError

import immediate_eval_dispatch as ied
import tasks
from evaluation import orchestration
import mailer.notification_service as notification_service
from mailer.notification_service import NotificationService
from models import EvaluationRun, Notification, NotificationType, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]

JUDGE = "gpt-6-luna"
# What the extended edition's judges raise when no key resolves.
EXTENDED_NO_KEY = f"No API key found for judge model {JUDGE!r}"


def _install_extended(monkeypatch):
    """An extension package without hooks, so an installed one stays out."""
    pkg = types.ModuleType("benger_extended")
    workers = types.ModuleType("benger_extended.workers")
    pkg.workers = workers
    monkeypatch.setitem(sys.modules, "benger_extended", pkg)
    monkeypatch.setitem(sys.modules, "benger_extended.workers", workers)


def _judge_config(cid, metric="llm_judge_custom"):
    return {
        "id": cid,
        "metric": metric,
        "display_name": cid,
        "enabled": True,
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.expected"],
        "metric_parameters": {"judge_model": JUDGE},
    }


class _FailingInlineJudge:
    """An overlay judge that fails like the extended one without a key, or
    with ``other`` for the second config of a project."""

    def __init__(self, errors):
        self.errors = errors

    def evaluate_single(self, **kwargs):
        raise RuntimeError(self.errors[kwargs["evaluation_config_id"]])


def _submit(db_conn, make_user, make_task, make_annotation, project, owner):
    student = make_user()
    task = make_task(project.id, {"expected": "ja"}, created_by=owner.id)
    annotation = make_annotation(
        project.id,
        task.id,
        completed_by=student.id,
        result=[
            {
                "from_name": "loesung",
                "to_name": "text",
                "type": "textarea",
                "value": {"text": ["Der Anspruch besteht."]},
            }
        ],
    )
    annotation.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
    db_conn.commit()
    return task, annotation


def _setup(db_conn, make_user, make_project, make_task, make_annotation, configs, n=2):
    owner = make_user()
    project = make_project(created_by=owner.id)
    project.title = "HK 754 (Zivilrecht)"
    project.immediate_evaluation_enabled = True
    project.evaluation_config = {"evaluation_configs": configs}
    db_conn.commit()
    submissions = [
        _submit(db_conn, make_user, make_task, make_annotation, project, owner)
        for _ in range(n)
    ]
    return owner, project, submissions


@pytest.fixture
def harness(db_conn, cleanup, monkeypatch):
    """Inline worker dispatch, captured notices, tracked runs."""
    _install_extended(monkeypatch)
    sent, notices = [], []
    real_create = NotificationService.create_notification

    def _dispatch(name, kwargs, queue):
        sent.append(kwargs)
        cleanup.evaluation_run_ids.append(kwargs["evaluation_record_id"])
        tasks.run_single_sample_evaluation.run(**kwargs)

    def _notify(**kwargs):
        notices.append(kwargs)
        return [kwargs]

    monkeypatch.setattr(ied, "_dispatch_task", _dispatch)
    monkeypatch.setattr(NotificationService, "create_notification", _notify)
    return types.SimpleNamespace(sent=sent, notices=notices, real_create=real_create)


def _runs(db_conn, project_id):
    db_conn.expire_all()
    return (
        db_conn.query(EvaluationRun)
        .filter(EvaluationRun.project_id == project_id)
        .order_by(EvaluationRun.created_at)
        .all()
    )


def _sweep_hours(n):
    results = []
    for _ in range(n):
        result = tasks.sweep_missing_immediate_evals.run()
        assert result["status"] == "success"
        results.append(result)
    return results


def test_missing_judge_key_notifies_owner_once_and_is_not_retried(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    monkeypatch.setattr(
        orchestration,
        "resolve_inline_judge",
        lambda metric: _FailingInlineJudge({"cfg-judge": EXTENDED_NO_KEY}),
    )
    owner, project, submissions = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")],
    )

    results = _sweep_hours(ied.SWEEP_MAX_ATTEMPTS + 2)

    ours = [k for k in harness.sent if k["project_id"] == project.id]
    # Before: each submission was dispatched SWEEP_MAX_ATTEMPTS times.
    assert sorted(k["annotation_id"] for k in ours) == sorted(
        a.id for _, a in submissions
    )
    # Before: nobody was told.
    assert len(harness.notices) == 1
    notice = harness.notices[0]
    assert notice["user_ids"] == [owner.id]
    assert notice["notification_type"] == NotificationType.MODEL_API_KEY_INVALID
    assert notice["data"]["text_key"] == "judge_key_missing"
    assert notice["data"]["judge_model"] == JUDGE
    assert notice["data"]["project_id"] == project.id
    assert notice["data"]["project_title"] == "HK 754 (Zivilrecht)"

    runs = _runs(db_conn, project.id)
    assert len(runs) == 2
    for run in runs:
        assert run.status == "failed"
        assert EXTENDED_NO_KEY in (run.error_message or "")
        marker = run.eval_metadata["judge_key_missing"]
        assert marker["judge_models"] == [JUDGE]
        assert marker["only_cause"] is True
    assert sorted(len(r.eval_metadata["judge_key_missing"]["notified"]) for r in runs) == [0, 1]
    # Every later sweep counts both submissions as waiting for a key.
    assert results[-1]["key_missing"] >= 2

    task, annotation = submissions[0]
    state = ied.grading_retry_state(db_conn, project, annotation)
    assert state["state"] == ied.RETRY_NONE
    assert state["reason"] == ied.JUDGE_KEY_MISSING

    # A manual retrigger still dispatches; it fails the same way and tells
    # nobody again.
    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation, trigger="manual_retrigger"
    )
    assert outcome.status == ied.OUTCOME_DISPATCHED
    assert len(harness.notices) == 1
    _sweep_hours(1)
    assert len([k for k in harness.sent if k["project_id"] == project.id]) == 3


def test_platform_judge_without_key_is_recognized(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    """The platform's own LLM judge says it differently ("No AI service
    available for LLM judge (openai)"); the judge model comes from the config."""
    import ml_evaluation.llm_judge_evaluator as llm_judge_evaluator

    monkeypatch.setattr(
        llm_judge_evaluator,
        "create_llm_judge_for_user",
        lambda **kwargs: types.SimpleNamespace(ai_service=None),
    )
    owner, project, submissions = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")], n=1,
    )

    _sweep_hours(3)

    assert len([k for k in harness.sent if k["project_id"] == project.id]) == 1
    assert [n["data"]["judge_model"] for n in harness.notices] == [JUDGE]
    (run,) = _runs(db_conn, project.id)
    assert run.status == "failed"
    assert run.eval_metadata["judge_key_missing"]["only_cause"] is True


def test_other_failures_keep_their_retries(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    """One judge has no key, the other failed for a transient reason: the
    owner is told once, and the sweep keeps retrying up to its cap because
    the second judge may still grade."""
    monkeypatch.setattr(
        orchestration,
        "resolve_inline_judge",
        lambda metric: _FailingInlineJudge(
            {"cfg-judge": EXTENDED_NO_KEY, "cfg-other": "provider error 503"}
        ),
    )
    owner, project, submissions = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge"), _judge_config("cfg-other")], n=1,
    )

    results = _sweep_hours(ied.SWEEP_MAX_ATTEMPTS + 1)

    assert (
        len([k for k in harness.sent if k["project_id"] == project.id])
        == ied.SWEEP_MAX_ATTEMPTS
    )
    assert results[-1]["capped"] >= 1
    assert len(harness.notices) == 1
    runs = _runs(db_conn, project.id)
    assert all(r.eval_metadata["judge_key_missing"]["only_cause"] is False for r in runs)
    _, annotation = submissions[0]
    assert ied.grading_retry_state(db_conn, project, annotation)["state"] == ied.RETRY_EXHAUSTED


def test_owner_is_told_per_judge_and_per_project(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    monkeypatch.setattr(
        orchestration,
        "resolve_inline_judge",
        lambda metric: _FailingInlineJudge({"cfg-judge": EXTENDED_NO_KEY}),
    )
    first = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")], n=1,
    )[1]
    second = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")], n=1,
    )[1]

    _sweep_hours(2)

    told = sorted(
        n["data"]["project_id"]
        for n in harness.notices
        if n["data"]["project_id"] in {first.id, second.id}
    )
    assert told == sorted([first.id, second.id])


def test_record_missing_judge_key_reports_each_judge_once(db_conn, cleanup, make_user, make_project):
    owner = make_user()
    project = make_project(created_by=owner.id)
    run_ids = []
    for _ in range(3):
        run_id = str(uuid.uuid4())
        cleanup.evaluation_run_ids.append(run_id)
        db_conn.add(
            EvaluationRun(
                id=run_id,
                project_id=project.id,
                model_id="immediate",
                evaluation_type_ids=["llm_judge_custom"],
                status="failed",
                created_by=owner.id,
                eval_metadata={"evaluation_type": "immediate"},
                metrics={},
            )
        )
        run_ids.append(run_id)
    db_conn.commit()

    assert ied.record_missing_judge_key(db_conn, run_ids[0], [JUDGE], only_cause=True) == [JUDGE]
    assert ied.record_missing_judge_key(db_conn, run_ids[1], [JUDGE], only_cause=True) == []
    assert ied.record_missing_judge_key(
        db_conn, run_ids[2], [JUDGE, "claude-x"], only_cause=False
    ) == ["claude-x"]


def _owner_notices(db_conn, owner_id):
    db_conn.expire_all()
    return (
        db_conn.query(Notification)
        .filter(
            Notification.user_id == owner_id,
            Notification.type == NotificationType.MODEL_API_KEY_INVALID.value,
        )
        .all()
    )


@pytest.mark.real_notifications
def test_failed_notice_is_reported_again_later(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    """When the owner's notice is not stored (the notification service
    swallows its failed commit and returns nothing), the judge is not left
    marked as reported and the sweep keeps retrying the answer, so the next
    sweep hour tells the owner; after that the sweep leaves it alone."""
    monkeypatch.setattr(
        orchestration,
        "resolve_inline_judge",
        lambda metric: _FailingInlineJudge({"cfg-judge": EXTENDED_NO_KEY}),
    )
    monkeypatch.setattr(notification_service, "get_celery_app", lambda: types.SimpleNamespace(
        send_task=lambda *a, **k: None
    ))
    owner, project, submissions = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")], n=1,
    )

    def _commit_fails(**kwargs):
        db = kwargs["db"]

        def _boom():
            raise OperationalError("INSERT INTO notifications", {}, Exception("disk full"))

        db.commit = _boom
        try:
            return harness.real_create(**kwargs)
        finally:
            del db.commit

    monkeypatch.setattr(NotificationService, "create_notification", _commit_fails)
    _sweep_hours(1)

    assert _owner_notices(db_conn, owner.id) == []
    (run,) = _runs(db_conn, project.id)
    assert run.eval_metadata["judge_key_missing"]["notified"] == []
    _, annotation = submissions[0]
    assert ied.judge_key_missing_annotations(db_conn, project.id, [annotation.id]) == set()
    assert ied.grading_retry_state(db_conn, project, annotation)["state"] == ied.RETRY_SWEEP

    monkeypatch.setattr(NotificationService, "create_notification", harness.real_create)
    _sweep_hours(1)

    (notice,) = _owner_notices(db_conn, owner.id)
    assert notice.data["judge_model"] == JUDGE
    assert ied.judge_key_missing_annotations(db_conn, project.id, [annotation.id]) == {
        annotation.id
    }
    _sweep_hours(1)
    assert len([k for k in harness.sent if k["project_id"] == project.id]) == 2
    assert len(_owner_notices(db_conn, owner.id)) == 1
    assert notice.data["project_id"] == project.id


class _SwitchableJudge:
    """An overlay judge whose key comes and goes: without it, it fails like
    the extended judge; with it, it stores a grading."""

    def __init__(self):
        self.has_key = False

    def evaluate_single(self, *, db, record_id, immediate_eval_id, task_id,
                        annotation_id, field_name, prediction, judge_run_id,
                        evaluation_config_id, metric, **_kwargs):
        if not self.has_key:
            raise RuntimeError(EXTENDED_NO_KEY)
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
                metrics={metric: {"value": 0.8, "method": metric, "details": {}}},
                passed=True,
            )
        )
        db.commit()
        return {"status": "completed", "record_id": record_id, "metric": metric}


def test_a_second_outage_is_reported_again(
    db_conn, make_user, make_project, make_task, make_annotation, harness, monkeypatch
):
    """Notice, key added, a grading succeeds, key removed: the next failing
    submission tells the owner again instead of being skipped silently."""
    judge = _SwitchableJudge()
    monkeypatch.setattr(orchestration, "resolve_inline_judge", lambda metric: judge)
    owner, project, submissions = _setup(
        db_conn, make_user, make_project, make_task, make_annotation,
        [_judge_config("cfg-judge")], n=1,
    )

    def key_notices():
        return [
            n for n in harness.notices
            if n["notification_type"] == NotificationType.MODEL_API_KEY_INVALID
        ]

    _sweep_hours(1)
    assert len(key_notices()) == 1

    judge.has_key = True
    task, annotation = submissions[0]
    outcome = ied.ensure_immediate_evaluation_outcome(
        db_conn, project, task, annotation, trigger="manual_retrigger"
    )
    assert outcome.status == ied.OUTCOME_DISPATCHED
    assert _runs(db_conn, project.id)[-1].status == "completed"

    judge.has_key = False
    _, second = _submit(db_conn, make_user, make_task, make_annotation, project, owner)
    _sweep_hours(2)

    first, again = key_notices()
    assert again["data"]["judge_model"] == JUDGE
    assert again["user_ids"] == [owner.id]
    assert again["data"]["task_id"] != first["data"]["task_id"]
    assert ied.judge_key_missing_annotations(db_conn, project.id, [second.id]) == {second.id}
    assert len([k for k in harness.sent if k["annotation_id"] == second.id]) == 1
