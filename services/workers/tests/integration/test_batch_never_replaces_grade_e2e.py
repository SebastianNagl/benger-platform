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
student only; a later batch run replaces neither. A feedback-only judge's
batch row over the graded answer is a batch result, never a waiting draft.
A cancelled run and a crashed finalize take the release back too. An
explicit re-grade after a scheme change replaces both grades and is
announced. The judge runs in its built-in E2E mock (no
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

    def _record(
        db, user_ids, notification_type, title, message, data=None, organization_id=None
    ):
        if (
            getattr(notification_type, "value", notification_type)
            == "evaluation_received_batch"
        ):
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
        project.id,
        task.id,
        completed_by=user.id,
        result=[
            {"from_name": "loesung", "type": "textarea", "value": {"text": [text]}}
        ],
    )


def _set_config(db, project, config):
    project.evaluation_config = {"evaluation_configs": [config]}
    flag_modified(project, "evaluation_config")
    db.commit()


@pytest.fixture()
def exam(
    mock_judge_mode,
    db_conn,
    make_user,
    make_project,
    make_task,
    make_annotation,
    make_evaluation_run,
):
    teacher = make_user(name="Teacher")
    graded, ungraded = make_user(name="Graded Student"), make_user(
        name="Ungraded Student"
    )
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
    submit_run = make_evaluation_run(
        project.id, graded.id, model_id="immediate", status="completed"
    )
    judge_run = EvaluationJudgeRun(
        id=str(uuid.uuid4()), evaluation_id=submit_run.id, status="completed"
    )
    db_conn.add(judge_run)
    db_conn.commit()
    submit_row = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=submit_run.id,
        judge_run_id=judge_run.id,
        task_id=task.id,
        annotation_id=ann_graded.id,
        field_name="loesung",
        evaluation_config_id="judge",
        answer_type="text",
        ground_truth="M",
        prediction="Antwort eins",
        metrics={METRIC: 0.9},
        passed=True,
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
    run = make_evaluation_run(
        exam["project"].id, exam["teacher"].id, status="pending", eval_metadata=meta
    )
    kwargs = (
        {"evaluate_missing_only": True, "outdated_only": True}
        if regrade
        else {"evaluate_missing_only": False}
    )
    tasks.run_evaluation(
        evaluation_id=run.id,
        project_id=exam["project"].id,
        evaluation_configs=[config],
        **kwargs,
    )
    db.expire_all()
    rows = db.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run.id).all()
    return db.get(EvaluationRun, run.id), {r.annotation_id: r for r in rows}


def _current(db, exam, answers=None):
    """The current grading of each answer, from the full rows and from the
    mirror the grids and exports read; both must agree."""
    configs = current_scores.configs_by_id(exam["project"].evaluation_config)
    if answers is None:
        answers = [exam["ann_graded"].id, exam["ann_ungraded"].id]
    full = current_scores.pick_current(
        db.query(TaskEvaluation)
        .filter(TaskEvaluation.annotation_id.in_(answers))
        .all(),
        configs,
    )
    lite = current_scores.pick_current(
        db.query(
            MK.task_evaluation_id.label("id"),
            MK.task_id,
            MK.annotation_id,
            MK.generation_id,
            MK.field_name,
            MK.evaluation_config_id,
            MK.metrics_lite.label("metrics"),
            MK.created_at,
            MK.review_status,
            MK.has_result,
            MK.gap_fill_only,
            MK.grading_origin,
        )
        .filter(MK.annotation_id.in_(answers))
        .all(),
        configs,
    )
    by_answer = {key[1]: str(current_scores.row_id(row)) for key, row in full.items()}
    assert by_answer == {
        key[1]: str(current_scores.row_id(row)) for key, row in lite.items()
    }
    return by_answer


def _drafts(db, exam, answers):
    """The waiting draft of each answer, from the full rows and from the
    mirror; both must agree."""
    configs = current_scores.configs_by_id(exam["project"].evaluation_config)
    full = current_scores.pick_cells(
        db.query(TaskEvaluation)
        .filter(TaskEvaluation.annotation_id.in_(answers))
        .all(),
        configs,
    )
    lite = current_scores.pick_cells(
        db.query(
            MK.task_evaluation_id.label("id"),
            MK.task_id,
            MK.annotation_id,
            MK.generation_id,
            MK.field_name,
            MK.evaluation_config_id,
            MK.metrics_lite.label("metrics"),
            MK.created_at,
            MK.review_status,
            MK.has_result,
            MK.gap_fill_only,
            MK.grading_origin,
        )
        .filter(MK.annotation_id.in_(answers))
        .all(),
        configs,
    )
    by_answer = {
        key[1]: str(current_scores.row_id(pick.draft))
        for key, pick in full.items()
        if pick.draft is not None
    }
    assert by_answer == {
        key[1]: str(current_scores.row_id(pick.draft))
        for key, pick in lite.items()
        if pick.draft is not None
    }
    return by_answer


def test_a_plain_batch_run_only_fills_gaps(
    db_conn, exam, make_evaluation_run, recorded
):
    submit_row = exam["submit_row"]
    assert submit_row.grading_origin == "submit"
    assert _current(db_conn, exam) == {exam["ann_graded"].id: submit_row.id}

    run, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])

    graded_row, gap_row = rows[exam["ann_graded"].id], rows[exam["ann_ungraded"].id]
    for row in (graded_row, gap_row):
        assert current_scores.row_has_result(row)
    # The run decided once which row filled a gap and stored it.
    assert (graded_row.grading_origin, gap_row.grading_origin) == ("batch", "gap_fill")
    # Only the gap-filling row keeps the judge's release; the run takes it
    # back from the row over the graded answer when it finishes.
    assert gap_row.metrics[f"{METRIC}_details"]["review"] == {
        "status": "released",
        "released_by": "judge",
        "reason": "batch",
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
    first, first_rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])
    recorded.clear()
    current_before = _current(db_conn, exam)

    second, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])

    assert {r.grading_origin for r in rows.values()} == {"batch"}
    # A later batch row replaces neither the grading on submit nor the
    # first batch row that filled the gap, keeps no release and tells nobody.
    assert (
        _current(db_conn, exam)
        == current_before
        == {
            exam["ann_graded"].id: exam["submit_row"].id,
            exam["ann_ungraded"].id: first_rows[exam["ann_ungraded"].id].id,
        }
    )
    for row in rows.values():
        assert "review" not in row.metrics[f"{METRIC}_details"]
    assert recorded == []
    assert second.eval_metadata.get("annotators_notified") is not True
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


def _restore_batch_release(db, row):
    """``row`` as a run leaves it that never reached its normal finish: the
    judge's write-time release still on it."""
    details = dict(row.metrics[f"{METRIC}_details"])
    details["review"] = {
        "status": "released",
        "released_by": "judge",
        "reason": "batch",
    }
    row.metrics = {**row.metrics, f"{METRIC}_details": details}
    flag_modified(row, "metrics")
    db.commit()


def test_a_cancelled_run_takes_the_release_back(
    db_conn, exam, make_evaluation_run, recorded
):
    run, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])
    graded_row, gap_row = rows[exam["ann_graded"].id], rows[exam["ann_ungraded"].id]
    _restore_batch_release(db_conn, graded_row)
    gap_row.grading_origin = "batch"
    run.status = "cancelled"
    db_conn.commit()

    tasks.finalize_evaluation_run(None, run.id)

    db_conn.expire_all()
    assert (
        "review"
        not in db_conn.get(TaskEvaluation, graded_row.id).metrics[f"{METRIC}_details"]
    )
    assert (
        db_conn.get(TaskEvaluation, gap_row.id).metrics[f"{METRIC}_details"]["review"][
            "reason"
        ]
        == "batch"
    )
    assert db_conn.get(TaskEvaluation, gap_row.id).grading_origin == "gap_fill"
    assert db_conn.get(EvaluationRun, run.id).status == "cancelled"


def test_a_crashed_finalize_takes_the_release_back(
    db_conn, exam, make_evaluation_run, recorded, monkeypatch
):
    run, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])
    graded_row = rows[exam["ann_graded"].id]
    _restore_batch_release(db_conn, graded_row)
    run.status = "running"
    db_conn.commit()

    def _crash(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(tasks, "_finalize_judge_runs_by_rows", _crash)
    tasks.finalize_evaluation_run(None, run.id)

    db_conn.expire_all()
    assert db_conn.get(EvaluationRun, run.id).status == "failed"
    assert (
        "review"
        not in db_conn.get(TaskEvaluation, graded_row.id).metrics[f"{METRIC}_details"]
    )


FEEDBACK = "llm_judge_feedback"


class _FeedbackJudge:
    """A feedback judge (the French judge of the extension): written
    feedback and no score, no review of its own."""

    @staticmethod
    def compute(**kwargs):
        return {"feedback_markdown": f"Retour : {kwargs['prediction']}"}

    @staticmethod
    def build_row(*, result, error_message):
        return {
            "metrics": {
                FEEDBACK: {
                    "value": None,
                    "method": FEEDBACK,
                    "details": {"feedback_only": True, **(result or {})},
                    "error": error_message,
                }
            },
            "passed": not error_message,
        }


@pytest.fixture()
def feedback_exam(exam, db_conn, make_evaluation_run, monkeypatch):
    """The exam with a feedback-only config instead of the scored judge; the
    first answer's grading on submit is a feedback the judge released."""
    import evaluation.cell_evaluator as cell_evaluator

    monkeypatch.setattr(
        cell_evaluator,
        "resolve_inline_judge",
        lambda metric: _FeedbackJudge if metric == FEEDBACK else None,
    )
    config = {
        "id": "fb",
        "metric": FEEDBACK,
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {"judges": [{"judge_model_id": "gpt-4o", "runs": 1}]},
        "enabled": True,
    }
    _set_config(db_conn, exam["project"], config)
    submit_run = make_evaluation_run(
        exam["project"].id, exam["graded"].id, model_id="immediate", status="completed"
    )
    judge_run = EvaluationJudgeRun(
        id=str(uuid.uuid4()), evaluation_id=submit_run.id, status="completed"
    )
    db_conn.add(judge_run)
    db_conn.commit()
    submit_row = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=submit_run.id,
        judge_run_id=judge_run.id,
        task_id=exam["ann_graded"].task_id,
        annotation_id=exam["ann_graded"].id,
        field_name="loesung",
        evaluation_config_id="fb",
        answer_type="text",
        ground_truth="M",
        prediction="Antwort eins",
        passed=True,
        metrics={
            FEEDBACK: {
                "value": None,
                "details": {
                    "feedback_only": True,
                    "feedback_markdown": "Bien.",
                    "review": {"status": "released", "released_by": "judge"},
                },
            }
        },
    )
    db_conn.add(submit_row)
    db_conn.flush()
    tasks._stamp_immediate_grading_basis(
        [submit_row], apply_release_mode([config], "immediate")
    )
    db_conn.commit()
    return {**exam, "config": config, "submit_row": submit_row}


def test_a_feedback_batch_row_over_a_graded_answer_is_a_batch_result_not_a_draft(
    db_conn, feedback_exam, make_evaluation_run, recorded
):
    exam = feedback_exam
    run, rows = _batch(db_conn, make_evaluation_run, exam, exam["config"])

    over, gap = rows[exam["ann_graded"].id], rows[exam["ann_ungraded"].id]
    assert (over.grading_origin, gap.grading_origin) == ("batch", "gap_fill")
    assert (
        over.metrics[FEEDBACK]["value"] is None
        and over.metrics[FEEDBACK]["details"]["feedback_only"]
    )
    # Its write-time release is taken back; the gap fill keeps it.
    assert "review" not in over.metrics[FEEDBACK]["details"]
    assert gap.metrics[FEEDBACK]["details"]["review"] == {
        "status": "released",
        "released_by": "judge",
        "reason": "batch",
    }
    configs = current_scores.configs_by_id(exam["project"].evaluation_config)
    answers = [exam["ann_graded"].id, exam["ann_ungraded"].id]
    picks = current_scores.pick_cells(
        db_conn.query(TaskEvaluation)
        .filter(
            TaskEvaluation.annotation_id.in_(answers),
            TaskEvaluation.evaluation_config_id == "fb",
        )
        .all(),
        configs,
    )
    by_answer = {key[1]: pick for key, pick in picks.items()}
    assert len(by_answer) == len(picks) == 2
    graded_pick = by_answer[exam["ann_graded"].id]
    assert graded_pick.current.id == exam["submit_row"].id
    assert graded_pick.draft is None
    assert by_answer[exam["ann_ungraded"].id].current.id == gap.id
    current_ids = {p.current.id for p in picks.values() if p.current is not None}
    assert current_scores.is_batch_result(over, current_ids, set())
    assert not current_scores.is_batch_result(gap, current_ids, set())
    # The mirror readers pick the same.
    mirror = current_scores.pick_cells(
        db_conn.query(
            MK.task_evaluation_id.label("id"),
            MK.task_id,
            MK.annotation_id,
            MK.generation_id,
            MK.field_name,
            MK.evaluation_config_id,
            MK.metrics_lite.label("metrics"),
            MK.created_at,
            MK.review_status,
            MK.has_result,
            MK.gap_fill_only,
            MK.grading_origin,
        )
        .filter(MK.annotation_id.in_(answers), MK.evaluation_config_id == "fb")
        .all(),
        configs,
    )
    assert {
        key[1]: (current_scores.row_id(p.current), p.draft) for key, p in mirror.items()
    } == {
        exam["ann_graded"].id: (exam["submit_row"].id, None),
        exam["ann_ungraded"].id: (gap.id, None),
    }
    assert recorded == [[exam["ungraded"].id]]


TIER_ANSWER = {
    "groups": {"tier": {"config_ids": ["free", "paid"]}},
    "official": {"tier": "free"},
    "research_only": ["research"],
}


def test_other_tiers_and_research_configs_fill_no_gap(
    db_conn, exam, make_evaluation_run, recorded
):
    """Two tier configs of one method group (``free`` official, ``paid``) and
    a research config, as the extension's method selection names them. The
    graded answer was graded on submit by ``free`` (config ``judge`` stands
    in for it there); a plain batch run grades every config. Only ``free``
    fills the ungraded answer's gap; ``paid`` and ``research`` rows fill no
    gap, keep no release and tell nobody."""
    configs = [{**exam["config"], "id": cid} for cid in ("free", "paid", "research")]
    exam["project"].evaluation_config = {"evaluation_configs": configs}
    flag_modified(exam["project"], "evaluation_config")
    exam["submit_row"].evaluation_config_id = "free"
    db_conn.commit()

    run = make_evaluation_run(
        exam["project"].id,
        exam["teacher"].id,
        status="pending",
        eval_metadata={
            "triggered_by": exam["teacher"].id,
            "method_answer": TIER_ANSWER,
        },
    )
    tasks.run_evaluation(
        evaluation_id=run.id,
        project_id=exam["project"].id,
        evaluation_configs=configs,
        evaluate_missing_only=False,
    )
    db_conn.expire_all()
    rows = {
        (r.annotation_id, r.evaluation_config_id): r
        for r in db_conn.query(TaskEvaluation).filter(
            TaskEvaluation.evaluation_id == run.id
        )
    }
    assert len(rows) == 6

    def released(row):
        return "review" in row.metrics[f"{METRIC}_details"]

    kept = {key for key, row in rows.items() if released(row)}
    assert kept == {(exam["ann_ungraded"].id, "free")}
    assert recorded == [[exam["ungraded"].id]]
    marked = {key for key, row in rows.items() if row.grading_origin == "gap_fill"}
    assert marked == kept

    # The student's tier changes to paid: a later batch run decides nothing
    # anew, the stored gap fill stays the grade and nobody is told.
    recorded.clear()
    paid = {**TIER_ANSWER, "official": {"tier": "paid"}}
    later = make_evaluation_run(
        exam["project"].id,
        exam["teacher"].id,
        status="pending",
        eval_metadata={"triggered_by": exam["teacher"].id, "method_answer": paid},
    )
    tasks.run_evaluation(
        evaluation_id=later.id,
        project_id=exam["project"].id,
        evaluation_configs=configs,
        evaluate_missing_only=False,
    )
    db_conn.expire_all()
    later_rows = (
        db_conn.query(TaskEvaluation)
        .filter(TaskEvaluation.evaluation_id == later.id)
        .all()
    )
    assert {r.grading_origin for r in later_rows} == {"batch"}
    assert not any(released(r) for r in later_rows)
    assert (
        db_conn.get(
            TaskEvaluation, rows[(exam["ann_ungraded"].id, "free")].id
        ).grading_origin
        == "gap_fill"
    )
    assert recorded == []


@pytest.mark.parametrize("mode", ["immediate", "review"])
def test_without_immediate_evaluation_the_batch_run_gives_the_grades(
    mock_judge_mode,
    db_conn,
    make_user,
    make_project,
    make_task,
    make_annotation,
    make_evaluation_run,
    recorded,
    mode,
):
    """A project with immediate evaluation off grades nobody on submit; the
    teacher's later "Evaluation starten" run is how its students get a grade.
    Every answer has a gap and the run follows the release mode. In an
    immediate project each row fills its gap (``grading_origin``
    ``gap_fill``), is released, becomes the current grading and is announced
    to every student. In a review project each row fills its gap too but
    stays a held draft (core 2.103): it is nobody's grade yet and tells
    nobody, it is its cell's waiting draft (what the teacher's release views
    list), a later batch run fills no gap again, and the row becomes the
    grade once the teacher releases it."""
    teacher = make_user(name="Teacher")
    students = [make_user(name=f"Student {i}") for i in (1, 2)]
    project = make_project(created_by=teacher.id)
    assert project.immediate_evaluation_enabled is False
    project.grading_release_mode = mode
    task = make_task(project.id, {"musterloesung": "M"}, created_by=teacher.id)
    answers = [
        _answer(make_annotation, project, task, s, f"Antwort {i}")
        for i, s in enumerate(students)
    ]
    config = _config("Prüfe die Subsumtion.\n{ground_truth}\n{prediction}")
    _set_config(db_conn, project, config)
    exam = {"teacher": teacher, "project": project}

    run, rows = _batch(db_conn, make_evaluation_run, exam, config)

    ids = [a.id for a in answers]
    assert set(rows) == set(ids)
    assert {r.grading_origin for r in rows.values()} == {"gap_fill"}

    if mode == "immediate":
        for row in rows.values():
            assert current_scores.row_review_status(row) == "released"
        assert _current(db_conn, exam, ids) == {a.id: rows[a.id].id for a in answers}
        assert recorded == [sorted(s.id for s in students)]
        return

    # Review project: the rows wait for the teacher, are nobody's grade yet
    # and nobody hears about them, but each is its cell's waiting draft.
    for row in rows.values():
        assert current_scores.row_review_status(row) == "draft"
    assert _current(db_conn, exam, ids) == {}
    assert _drafts(db_conn, exam, ids) == {a.id: rows[a.id].id for a in answers}
    assert recorded == []

    # A later batch run finds the gaps filled: its rows stay batch results.
    later, later_rows = _batch(db_conn, make_evaluation_run, exam, config)
    assert {r.grading_origin for r in later_rows.values()} == {"batch"}
    assert _drafts(db_conn, exam, ids) == {a.id: rows[a.id].id for a in answers}
    assert recorded == []

    # The teacher releases the first student's draft: it becomes that
    # student's grade. The platform has no release path of its own (the
    # release views of an extension write this review), so the test writes
    # the review a teacher's release stores.
    released = rows[answers[0].id]
    details = dict(released.metrics[f"{METRIC}_details"])
    details["review"] = {"status": "released", "released_by": "teacher"}
    released.metrics = {**released.metrics, f"{METRIC}_details": details}
    flag_modified(released, "metrics")
    db_conn.commit()
    assert _current(db_conn, exam, ids) == {answers[0].id: released.id}
    assert _drafts(db_conn, exam, ids) == {answers[1].id: rows[answers[1].id].id}


def test_a_later_semantic_run_gives_the_students_its_score(
    db_conn, exam, make_evaluation_run, recorded, monkeypatch
):
    """A semantic metric (``bertscore``) never runs on submit
    (``metric_filters.is_immediate_eligible``), so a teacher's later batch
    run is how its score reaches the students. It is its own method, and no
    answer has a grading of it yet: the run fills that gap for both
    students, also for the one whose judge cell was graded on submit, keeps
    the release in this immediate project, makes the rows the current
    grading of their cells and tells both students. The judge cell keeps
    its grading on submit. Only the model call is stubbed (no transformer
    load in the test); everything after it runs as in production."""
    from ml_evaluation.sample_evaluator import SampleEvaluator

    def _bertscore(self, gt, pred, parameters):
        return {
            "value": 0.8,
            "method": "bertscore",
            "details": {"lang": "de"},
            "error": None,
        }

    monkeypatch.setattr(SampleEvaluator, "_bertscore_with_details", _bertscore)
    semantic = {
        "id": "sem",
        "metric": "bertscore",
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.musterloesung"],
        "metric_parameters": {},
        "enabled": True,
    }
    exam["project"].evaluation_config = {
        "evaluation_configs": [exam["config"], semantic]
    }
    flag_modified(exam["project"], "evaluation_config")
    db_conn.commit()

    run, rows = _batch(db_conn, make_evaluation_run, exam, semantic)

    answers = [exam["ann_graded"].id, exam["ann_ungraded"].id]
    assert set(rows) == set(answers)
    for row in rows.values():
        assert row.evaluation_config_id == "sem"
        assert row.metrics["bertscore"]["value"] == 0.8
        assert row.grading_origin == "gap_fill"
        assert current_scores.row_review_status(row) == "released"
    assert recorded == [sorted([exam["graded"].id, exam["ungraded"].id])]

    # The current grading per cell, from the full rows and from the mirror.
    configs = current_scores.configs_by_id(exam["project"].evaluation_config)
    full = current_scores.pick_current(
        db_conn.query(TaskEvaluation)
        .filter(TaskEvaluation.annotation_id.in_(answers))
        .all(),
        configs,
    )
    lite = current_scores.pick_current(
        db_conn.query(
            MK.task_evaluation_id.label("id"),
            MK.task_id,
            MK.annotation_id,
            MK.generation_id,
            MK.field_name,
            MK.evaluation_config_id,
            MK.metrics_lite.label("metrics"),
            MK.created_at,
            MK.review_status,
            MK.has_result,
            MK.gap_fill_only,
            MK.grading_origin,
        )
        .filter(MK.annotation_id.in_(answers))
        .all(),
        configs,
    )
    current = {str(current_scores.row_id(row)) for row in full.values()}
    assert current == {str(current_scores.row_id(row)) for row in lite.values()}
    assert current == {exam["submit_row"].id, *(row.id for row in rows.values())}
