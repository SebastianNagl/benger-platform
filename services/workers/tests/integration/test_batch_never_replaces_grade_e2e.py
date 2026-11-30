"""A plain batch run never replaces a student's grade (core 2.101), end to end.

In an immediate project, the first student's answer was graded on submit;
the second student's was not (the grading on submit is missing, as for an
answer submitted before the config existed). A forced plain batch run
("Evaluation starten" with a rerun) then grades both answers. Its row of the
first answer is written (``grading_origin`` batch) but ranks below the
grading on submit, so the current grading, what the mirror readers pick and
the notice stay as they were, and the run takes the judge's write-time
release back from it when it finishes; its row of the second
answer fills the gap, becomes that student's grade and is announced to that
student only. An explicit re-grade after a scheme change replaces both
grades and is announced. The judge runs in its built-in E2E mock (no
network); assertions are on the persisted rows and the shared current-grade
rule over both the full rows and the mirror.
"""

import uuid

import pytest
from sqlalchemy.orm.attributes import flag_modified

import current_scores
import tasks
from grading_basis import apply_release_mode
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
from models import TaskEvaluationMetricKeys as MK

pytestmark = [pytest.mark.integration, pytest.mark.database]

METRIC = "llm_judge_correctness"


@pytest.fixture()
def mock_judge_mode(monkeypatch):
    monkeypatch.setenv("E2E_TEST_MODE", "true")
    monkeypatch.setattr(
        tasks.user_aware_ai_service, "get_ai_service_for_user", lambda *a, **k: None
    )


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    def _record(db, user_ids, notification_type, title, message, data=None,
                organization_id=None):
        if getattr(notification_type, "value", notification_type) == "evaluation_received_batch":
            calls.append(sorted(user_ids))
        return []

    monkeypatch.setattr(
        tasks.NotificationService, "create_notification", staticmethod(_record)
    )
    return calls


def _config(template):
    return {
        "id": "judge",
        "metric": METRIC,
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {
            "judges": [{"judge_model_id": "gpt-4o", "runs": 1}],
            "score_scale": "0-1",
            "custom_prompt_template": template,
        },
        "enabled": True,
    }


def _answer(make_annotation, project, task, user, text):
    return make_annotation(
        project.id, task.id, completed_by=user.id,
        result=[{"from_name": "loesung", "type": "textarea", "value": {"text": [text]}}],
    )


def _set_config(db, project, config):
    project.evaluation_config = {"evaluation_configs": [config]}
    flag_modified(project, "evaluation_config")
    db.commit()


@pytest.fixture()
def exam(
    mock_judge_mode, db_conn, make_user, make_project, make_task, make_annotation,
    make_evaluation_run,
):
    teacher = make_user(name="Teacher")
    graded, ungraded = make_user(name="Graded Student"), make_user(name="Ungraded Student")
    project = make_project(created_by=teacher.id)
    project.grading_release_mode = "immediate"
    task = make_task(project.id, {"musterloesung": "M"}, created_by=teacher.id)
    ann_graded = _answer(make_annotation, project, task, graded, "Antwort eins")
    ann_ungraded = _answer(make_annotation, project, task, ungraded, "Antwort zwei")
    config = _config("Prüfe die Subsumtion.\n{ground_truth}\n{prediction}")
    _set_config(db_conn, project, config)

    # The grading on submit of the first answer, as the immediate worker
    # writes it: a bare field name, then the final pass stamps its basis and
    # its origin (tasks._stamp_immediate_grading_basis).
    submit_run = make_evaluation_run(project.id, graded.id, model_id="immediate",
                                     status="completed")
    judge_run = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=submit_run.id,
                                   status="completed")
    db_conn.add(judge_run)
    db_conn.commit()
    submit_row = TaskEvaluation(
        id=str(uuid.uuid4()), evaluation_id=submit_run.id, judge_run_id=judge_run.id,
        task_id=task.id, annotation_id=ann_graded.id, field_name="loesung",
        evaluation_config_id="judge", answer_type="text", ground_truth="M",
        prediction="Antwort eins", metrics={METRIC: 0.9}, passed=True,
    )
    db_conn.add(submit_row)
    db_conn.flush()
    tasks._stamp_immediate_grading_basis(
        [submit_row], apply_release_mode([config], "immediate")
    )
    db_conn.commit()
    return {
        "teacher": teacher,
        "graded": graded,
        "ungraded": ungraded,
        "project": project,
        "ann_graded": ann_graded,
        "ann_ungraded": ann_ungraded,
        "config": config,
        "submit_row": submit_row,
    }


def _batch(db, make_evaluation_run, exam, config, *, regrade=False):
    meta = {"triggered_by": exam["teacher"].id}
    if regrade:
        meta.update(outdated_only=True, regrade=True)
    run = make_evaluation_run(exam["project"].id, exam["teacher"].id, status="pending",
                              eval_metadata=meta)
    kwargs = (
        {"evaluate_missing_only": True, "outdated_only": True}
        if regrade
        else {"evaluate_missing_only": False}
    )
    tasks.run_evaluation(
        evaluation_id=run.id, project_id=exam["project"].id, evaluation_configs=[config],
        **kwargs,
    )
    db.expire_all()
    rows = db.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run.id).all()
    return db.get(EvaluationRun, run.id), {r.annotation_id: r for r in rows}


def _current(db, exam):
    """The current grading of each answer, from the full rows and from the
    mirror the grids and exports read; both must agree."""
    configs = current_scores.configs_by_id(exam["project"].evaluation_config)
    answers = [exam["ann_graded"].id, exam["ann_ungraded"].id]
    full = current_scores.pick_current(
        db.query(TaskEvaluation).filter(TaskEvaluation.annotation_id.in_(answers)).all(),
        configs,
    )
    lite = current_scores.pick_current(
        db.query(
            MK.task_evaluation_id.label("id"), MK.task_id, MK.annotation_id, MK.generation_id,
            MK.field_name, MK.evaluation_config_id, MK.metrics_lite.label("metrics"),
            MK.created_at, MK.review_status, MK.has_result, MK.gap_fill_only, MK.grading_origin,
        ).filter(MK.annotation_id.in_(answers)).all(),
        configs,
    )
    by_answer = {key[1]: str(current_scores.row_id(row)) for key, row in full.items()}
    assert by_answer == {key[1]: str(current_scores.row_id(row)) for key, row in lite.items()}
    return by_answer


def test_a_plain_batch_run_only_fills_gaps(db_conn, exam, make_evaluation_run, recorded):
    submit_row = exam["submit_row"]
    assert submit_row.grading_origin == "submit"
    assert _current(db_conn, exam) == {exam["ann_graded"].id: submit_row.id}

    run, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])

    graded_row, gap_row = rows[exam["ann_graded"].id], rows[exam["ann_ungraded"].id]
    for row in (graded_row, gap_row):
        assert row.grading_origin == "batch"
        assert current_scores.row_has_result(row)
    # Only the gap-filling row keeps the judge's release; the run takes it
    # back from the row over the graded answer when it finishes.
    assert gap_row.metrics[f"{METRIC}_details"]["review"] == {
        "status": "released", "released_by": "judge", "reason": "batch",
    }
    assert current_scores.row_review_status(gap_row) == "released"
    assert "review" not in graded_row.metrics[f"{METRIC}_details"]
    assert current_scores.row_review_status(graded_row) is None
    mirror_status = dict(
        db_conn.query(MK.task_evaluation_id, MK.review_status)
        .filter(MK.task_evaluation_id.in_([graded_row.id, gap_row.id]))
        .all()
    )
    assert mirror_status == {graded_row.id: None, gap_row.id: "released"}
    # The graded student's grade stays the grading on submit; the batch row
    # fills the other student's gap.
    assert _current(db_conn, exam) == {
        exam["ann_graded"].id: submit_row.id,
        exam["ann_ungraded"].id: gap_row.id,
    }
    # Only the student whose grade the run gave hears about it.
    assert recorded == [[exam["ungraded"].id]]
    assert run.eval_metadata.get("annotators_notified") is True


def test_a_forced_batch_never_replaces_the_grading_on_submit(
    db_conn, exam, make_evaluation_run, recorded
):
    first, _rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])
    recorded.clear()
    current_before = _current(db_conn, exam)

    second, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])

    assert {r.grading_origin for r in rows.values()} == {"batch"}
    # A newer batch row replaces an older batch row in the gap it filled,
    # never the grading on submit.
    assert _current(db_conn, exam) == {
        exam["ann_graded"].id: exam["submit_row"].id,
        exam["ann_ungraded"].id: rows[exam["ann_ungraded"].id].id,
    }
    assert current_before[exam["ann_graded"].id] == exam["submit_row"].id
    assert recorded == [[exam["ungraded"].id]]
    assert first.id != second.id


def test_a_regrade_replaces_the_grades_and_is_announced(
    db_conn, exam, make_evaluation_run, recorded
):
    _batch(db_conn, make_evaluation_run, exam, exam["config"])
    recorded.clear()
    new = _config("Prüfe Subsumtion und Gutachtenstil.\n{ground_truth}\n{prediction}")
    _set_config(db_conn, exam["project"], new)

    run, rows = _batch(db_conn, make_evaluation_run, exam, new, regrade=True)

    assert set(rows) == {exam["ann_graded"].id, exam["ann_ungraded"].id}
    for row in rows.values():
        assert row.grading_origin == "regrade"
        assert row.metrics[f"{METRIC}_details"]["review"]["reason"] == "regrade"
    assert _current(db_conn, exam) == {ann: row.id for ann, row in rows.items()}
    assert recorded == [sorted([exam["graded"].id, exam["ungraded"].id])]
    assert run.eval_metadata.get("annotators_notified") is True
