"""Grading notifications from the worker triggers, against the real DB.

``_notify_batch_grading_received`` finds its recipients with SQL over
task_evaluations and annotations and stores a marker on the run;
``_notify_immediate_grading_received`` checks that the run wrote rows. Both
hand their recipients to the platform helper, which ends in
``NotificationService.create_notification``. A recorder stands in for that
last call (as the conftest stub does for the other db_conn tests), so these
tests assert who would be notified without writing Notification rows the
cleanup does not track.
"""

import uuid

import pytest

import tasks
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

pytestmark = [pytest.mark.integration, pytest.mark.database]


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    def _record(db, user_ids, notification_type, title, message, data=None,
                organization_id=None):
        calls.append(
            {
                "user_ids": list(user_ids),
                "type": getattr(notification_type, "value", notification_type),
                "data": data,
            }
        )
        return []

    monkeypatch.setattr(
        tasks.NotificationService, "create_notification", staticmethod(_record)
    )
    return calls


def _judge_run(db, run):
    judge_run = (
        db.query(EvaluationJudgeRun).filter(EvaluationJudgeRun.evaluation_id == run.id).first()
    )
    if judge_run is None:
        judge_run = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id,
                                       status="completed")
        db.add(judge_run)
        db.commit()
    return judge_run


def _grade(db, run, task_id, annotation_id=None, generation_id=None, metrics=None,
           grading_origin=None, evaluation_config_id=None):
    row = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=run.id,
        judge_run_id=_judge_run(db, run).id,
        task_id=task_id,
        annotation_id=annotation_id,
        generation_id=generation_id,
        field_name="answer",
        answer_type="text",
        ground_truth={"value": "Ja"},
        prediction={"value": "Ja"},
        metrics=metrics or {"exact_match": 1.0},
        passed=True,
        grading_origin=grading_origin,
        evaluation_config_id=evaluation_config_id,
    )
    db.add(row)
    db.commit()
    return row


def _feedback(released, released_by=None):
    """A score-less feedback judge row (core 2.41), held back or released
    (``released_by`` is "judge" or "teacher", absent on legacy rows)."""
    details = {"feedback_only": True}
    if released:
        details["review"] = {"status": "released"}
        if released_by:
            details["review"]["released_by"] = released_by
    return {
        "llm_judge_feedback": {
            "value": 0.6 if released else None,
            "method": "llm_judge_feedback",
            "details": details,
            "error": None,
        }
    }


def _regrade(started_by):
    """The metadata of a re-grade run, the batch run that notifies (a plain
    batch run tells nobody, see TestPlainBatchRun)."""
    return {"triggered_by": started_by, "regrade": True}


def _stored_metadata(db, run_id):
    db.expire_all()
    return db.query(EvaluationRun).filter(EvaluationRun.id == run_id).one().eval_metadata


class TestBatchTrigger:
    def test_notifies_every_annotator_once_and_marks_the_run(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run, make_llm_model, make_generation,
    ):
        starter, alice, bob = make_user("Starter"), make_user("Alice"), make_user("Bob")
        project = make_project(created_by=starter.id, title="Klausur Zivilrecht")
        first = make_task(project.id, {"text": "Fall 1"})
        second = make_task(project.id, {"text": "Fall 2"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )

        for task, user in ((first, alice), (second, alice), (first, bob), (first, starter)):
            annotation = make_annotation(project.id, task.id, user.id, result=[])
            _grade(db_conn, run, task.id, annotation_id=annotation.id)
        model = make_llm_model()
        _, generation = make_generation(project.id, first.id, model.id, starter.id, "Antwort")
        _grade(db_conn, run, first.id, generation_id=generation.id)

        tasks._notify_batch_grading_received(db_conn, run)

        assert len(recorded) == 1
        assert recorded[0]["user_ids"] == sorted([alice.id, bob.id])
        assert recorded[0]["type"] == "evaluation_received_batch"
        assert recorded[0]["data"]["evaluation_id"] == run.id
        assert recorded[0]["data"]["project_title"] == "Klausur Zivilrecht"

        stored = _stored_metadata(db_conn, run.id)
        assert stored["annotators_notified"] is True
        assert stored["triggered_by"] == starter.id

        # A re-finalized run reads the stored marker and stays silent.
        tasks._notify_batch_grading_received(
            db_conn, db_conn.query(EvaluationRun).filter(EvaluationRun.id == run.id).one()
        )
        assert len(recorded) == 1

    def test_run_that_only_graded_its_starter_stays_unmarked(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        starter = make_user("Starter")
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Fall"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )
        annotation = make_annotation(project.id, task.id, starter.id, result=[])
        _grade(db_conn, run, task.id, annotation_id=annotation.id)

        tasks._notify_batch_grading_received(db_conn, run)

        assert recorded == []
        assert "annotators_notified" not in _stored_metadata(db_conn, run.id)

    def test_run_creator_is_left_out_when_triggered_by_is_missing(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        owner, student = make_user("Owner"), make_user("Student")
        project = make_project(created_by=owner.id)
        task = make_task(project.id, {"text": "Fall"})
        run = make_evaluation_run(
            project.id, owner.id, status="completed", eval_metadata={"regrade": True}
        )
        for user in (owner, student):
            annotation = make_annotation(project.id, task.id, user.id, result=[])
            _grade(db_conn, run, task.id, annotation_id=annotation.id)

        tasks._notify_batch_grading_received(db_conn, run)

        assert [call["user_ids"] for call in recorded] == [[student.id]]


class TestBatchFeedbackDrafts:
    def test_score_less_feedback_rows_notify_nobody(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        """A feedback-only judge row (core 2.41) is the teacher's draft: the
        student hears about it when it is released, not when the run ends."""
        starter = make_user("Teacher")
        draft_owner = make_user("Draft")
        graded = make_user("Graded")
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Cas"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )
        feedback = {
            "llm_judge_feedback": {
                "value": None,
                "method": "llm_judge_feedback",
                "details": {"feedback_only": True},
                "error": None,
            }
        }
        draft_ann = make_annotation(project.id, task.id, draft_owner.id, result=[])
        _grade(db_conn, run, task.id, annotation_id=draft_ann.id, metrics=feedback)
        graded_ann = make_annotation(project.id, task.id, graded.id, result=[])
        _grade(db_conn, run, task.id, annotation_id=graded_ann.id)

        tasks._notify_batch_grading_received(db_conn, run)

        assert [call["user_ids"] for call in recorded] == [[graded.id]]

    def test_a_run_of_only_feedback_stays_unmarked(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        starter = make_user("Teacher")
        student = make_user("Student")
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Cas"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )
        annotation = make_annotation(project.id, task.id, student.id, result=[])
        _grade(
            db_conn, run, task.id, annotation_id=annotation.id,
            metrics={"llm_judge_feedback": {"value": None, "details": {"feedback_only": True}}},
        )

        tasks._notify_batch_grading_received(db_conn, run)

        assert recorded == []
        assert not (_stored_metadata(db_conn, run.id) or {}).get("annotators_notified")

    def test_only_a_row_the_judge_released_notifies(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        """A row the judge released at write time is visible to the student,
        so the batch notice goes out (opt-in). A draft, a row a teacher
        released (the overlay's release announced it) and a legacy released
        row without ``released_by`` tell nobody here."""
        starter = make_user("Teacher")
        owners = {
            "judge": (make_user("Judge"), _feedback(True, "judge")),
            "teacher": (make_user("TeacherReleased"), _feedback(True, "teacher")),
            "legacy": (make_user("Legacy"), _feedback(True)),
            "draft": (make_user("Draft"), _feedback(False)),
        }
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Cas"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )
        for owner, metrics in owners.values():
            annotation = make_annotation(project.id, task.id, owner.id, result=[])
            _grade(db_conn, run, task.id, annotation_id=annotation.id, metrics=metrics)

        tasks._notify_batch_grading_received(db_conn, run)

        assert [call["user_ids"] for call in recorded] == [[owners["judge"][0].id]]

    def test_regraded_score_drafts_notify_nobody(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        """A re-grade writes every answer's new row as a draft (core 2.83),
        for score judges too: in a metric blob or the flat ``<metric>_details``
        sibling. A row with only a fingerprint, or an empty review, is a
        plain grading and still notifies."""
        draft = {"status": "draft", "reason": "regrade"}
        starter = make_user("Teacher")
        owners = {
            "unified": (make_user("Unified"), {"llm_judge_rubric": {
                "value": 0.6, "details": {"review": draft}, "error": None}}),
            "flat": (make_user("Flat"), {"llm_judge_custom": 0.6,
                                         "llm_judge_custom_details": {"review": draft}}),
            "stamped": (make_user("Stamped"), {"llm_judge_custom": 0.6,
                                               "llm_judge_custom_details": {
                                                   "scheme_fingerprint": "x", "review": {}}}),
        }
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Cas"})
        run = make_evaluation_run(
            project.id, starter.id, status="completed", eval_metadata=_regrade(starter.id)
        )
        for owner, metrics in owners.values():
            annotation = make_annotation(project.id, task.id, owner.id, result=[])
            _grade(db_conn, run, task.id, annotation_id=annotation.id, metrics=metrics)

        tasks._notify_batch_grading_received(db_conn, run)

        assert [call["user_ids"] for call in recorded] == [[owners["stamped"][0].id]]

    def test_a_run_resumed_after_a_teacher_release_notifies_nobody_again(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        """Pause, teacher release, resume: the paused run wrote drafts and was
        never finalized, the teacher released some of them (announced by the
        overlay), and the resumed run's finalize must not announce them a
        second time."""
        starter = make_user("Teacher")
        released_student = make_user("Released")
        draft_student = make_user("Draft")
        project = make_project(created_by=starter.id)
        task = make_task(project.id, {"text": "Cas"})
        run = make_evaluation_run(
            project.id, starter.id, status="paused", eval_metadata=_regrade(starter.id)
        )
        rows = {}
        for student in (released_student, draft_student):
            annotation = make_annotation(project.id, task.id, student.id, result=[])
            rows[student.id] = _grade(
                db_conn, run, task.id, annotation_id=annotation.id, metrics=_feedback(False)
            )
        assert not (_stored_metadata(db_conn, run.id) or {}).get("annotators_notified")

        released = rows[released_student.id]
        released.metrics = _feedback(True, "teacher")
        run.status = "completed"
        db_conn.commit()

        tasks._notify_batch_grading_received(db_conn, run)

        assert recorded == []
        assert not (_stored_metadata(db_conn, run.id) or {}).get("annotators_notified")


class TestReleaseModeOfBatchRuns:
    """What a batch run's rows release and whom its notice tells, per
    project release mode (core 2.101): the worker stamps the bulk rows
    (``grading_basis.stamp_rows``) with the configs resolved for the project
    (``apply_release_mode``), then finalize runs the batch notice. A plain
    batch row only fills a gap (``current_scores``): it tells its student only
    when it became the current grading."""

    def _run(self, db, make, mode, regrade, graded_on_submit=False):
        from grading_basis import apply_release_mode, stamp_rows

        starter = make["user"]("Teacher")
        score_student, feedback_student = make["user"]("Score"), make["user"]("Feedback")
        project = make["project"](created_by=starter.id)
        task = make["task"](project.id, {"text": "Cas"})
        meta = {"triggered_by": starter.id, **({"regrade": True} if regrade else {})}
        run = make["run"](project.id, starter.id, status="completed", eval_metadata=meta)
        configs = apply_release_mode(
            [
                {"id": "c1", "metric": "llm_judge_custom", "metric_parameters": {}},
                {"id": "c2", "metric": "llm_judge_feedback", "metric_parameters": {}},
            ],
            mode,
        )
        # The grading on submit would run these configs: only they fill gaps.
        project.evaluation_config = {"evaluation_configs": configs}
        db.commit()
        if graded_on_submit:
            submit_run = make["run"](project.id, starter.id, model_id="immediate",
                                     status="completed")
        written = []
        for student, config_id, metrics in (
            (score_student, "c1", {"llm_judge_custom": {"value": 0.7, "details": {}}}),
            (feedback_student, "c2", {"llm_judge_feedback": {
                "value": None, "details": {"feedback_only": True}}}),
        ):
            annotation = make["annotation"](project.id, task.id, student.id, result=[])
            if graded_on_submit:
                _grade(db, submit_run, task.id, annotation_id=annotation.id,
                       metrics={"llm_judge_custom": {"value": 0.9}}, grading_origin="submit",
                       evaluation_config_id=config_id)
            row = {"evaluation_config_id": config_id, "annotation_id": annotation.id,
                   "metrics": metrics}
            stamp_rows([row], configs, regrade=regrade)
            written.append(_grade(db, run, task.id, annotation_id=annotation.id,
                                  metrics=row["metrics"],
                                  grading_origin=row["grading_origin"],
                                  evaluation_config_id=config_id))

        # The run's finalize settles its batch rows before the notice.
        tasks._settle_batch_rows(db, run)
        db.commit()
        tasks._notify_batch_grading_received(db, run)

        reviews = [
            next(iter(r.metrics.values()))["details"].get("review") for r in written
        ]
        return reviews, (score_student, feedback_student)

    @pytest.fixture
    def make(self, make_user, make_project, make_task, make_annotation, make_evaluation_run):
        return {"user": make_user, "project": make_project, "task": make_task,
                "annotation": make_annotation, "run": make_evaluation_run}

    def test_a_regrade_in_an_immediate_project_is_released_and_notifies(
        self, db_conn, recorded, make
    ):
        reviews, students = self._run(db_conn, make, "immediate", regrade=True)
        released = {"status": "released", "released_by": "judge", "reason": "regrade"}
        assert reviews == [released, released]
        assert [call["user_ids"] for call in recorded] == [sorted(s.id for s in students)]

    def test_a_plain_batch_run_over_graded_answers_notifies_nobody(
        self, db_conn, recorded, make
    ):
        """Its rows never replace the grading on submit, so they are no
        student's grade: the run takes their release back and tells nobody."""
        reviews, _ = self._run(db_conn, make, "immediate", regrade=False, graded_on_submit=True)
        assert reviews == [None, None]
        assert recorded == []

    def test_a_plain_batch_run_that_fills_gaps_notifies_those_students(
        self, db_conn, recorded, make
    ):
        """Answers without any other grading: the batch rows become the
        students' first grades (the feedback note too, released at once in
        an immediate project) and are announced."""
        reviews, students = self._run(db_conn, make, "immediate", regrade=False)
        released = {"status": "released", "released_by": "judge", "reason": "batch"}
        assert reviews == [released, released]
        assert [call["user_ids"] for call in recorded] == [sorted(s.id for s in students)]

    @pytest.mark.parametrize("regrade", [True, False])
    @pytest.mark.parametrize("graded_on_submit", [True, False])
    def test_a_review_project_writes_drafts_and_notifies_nobody(
        self, db_conn, recorded, make, regrade, graded_on_submit
    ):
        reviews, _ = self._run(
            db_conn, make, "review", regrade=regrade, graded_on_submit=graded_on_submit
        )
        reason = "regrade" if regrade else "held"
        assert reviews == [{"status": "draft", "reason": reason}] * 2
        assert recorded == []


class TestImmediateTrigger:
    def test_run_with_rows_notifies_the_annotator(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        student = make_user("Student")
        project = make_project()
        task = make_task(project.id, {"text": "Fall"})
        annotation = make_annotation(project.id, task.id, student.id, result=[])
        run = make_evaluation_run(project.id, student.id, model_id="immediate", status="completed")
        _grade(db_conn, run, task.id, annotation_id=annotation.id)

        tasks._notify_immediate_grading_received(
            db_conn, run.id, project.id, task.id, annotation.id
        )

        assert [call["user_ids"] for call in recorded] == [[student.id]]
        assert recorded[0]["type"] == "evaluation_received_immediate"
        assert recorded[0]["data"]["task_id"] == task.id

    def test_run_without_rows_notifies_nobody(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        student = make_user("Student")
        project = make_project()
        task = make_task(project.id, {"text": "Fall"})
        annotation = make_annotation(project.id, task.id, student.id, result=[])
        run = make_evaluation_run(project.id, student.id, model_id="immediate", status="completed")

        tasks._notify_immediate_grading_received(
            db_conn, run.id, project.id, task.id, annotation.id
        )

        assert recorded == []

    def test_a_feedback_draft_notifies_nobody(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        """A feedback judge that holds its result back for the teacher wrote a
        row, but the student cannot see anything yet: no "AI grading ready"
        notice (the teacher's release notifies later)."""
        student = make_user("Student")
        project = make_project()
        task = make_task(project.id, {"text": "Cas"})
        annotation = make_annotation(project.id, task.id, student.id, result=[])
        run = make_evaluation_run(project.id, student.id, model_id="immediate", status="completed")
        _grade(db_conn, run, task.id, annotation_id=annotation.id, metrics=_feedback(False))

        tasks._notify_immediate_grading_received(
            db_conn, run.id, project.id, task.id, annotation.id
        )

        assert recorded == []

    def test_a_feedback_released_on_writing_notifies(
        self, db_conn, recorded, make_user, make_project, make_task,
        make_annotation, make_evaluation_run,
    ):
        student = make_user("Student")
        project = make_project()
        task = make_task(project.id, {"text": "Cas"})
        annotation = make_annotation(project.id, task.id, student.id, result=[])
        run = make_evaluation_run(project.id, student.id, model_id="immediate", status="completed")
        _grade(
            db_conn, run, task.id, annotation_id=annotation.id,
            metrics=_feedback(True, "judge"),
        )

        tasks._notify_immediate_grading_received(
            db_conn, run.id, project.id, task.id, annotation.id
        )

        assert [call["user_ids"] for call in recorded] == [[student.id]]
        assert recorded[0]["type"] == "evaluation_received_immediate"


class TestImmediateStamp:
    def test_immediate_rows_record_the_scheme_of_their_config(self):
        """The immediate lane stamps its rows once every config job wrote
        them (``tasks._stamp_immediate_grading_basis``)."""
        from types import SimpleNamespace

        from grading_basis import metric_details, scheme_fingerprint

        config = {"id": "c1", "metric": "llm_judge_custom",
                  "metric_parameters": {"custom_prompt_template": "t"}}
        judged = SimpleNamespace(evaluation_config_id="c1", metrics={"llm_judge_custom": 0.5})
        other = SimpleNamespace(evaluation_config_id="gone", metrics={"bleu": {"value": 0.2}})
        untouched = other.metrics

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("sqlalchemy.orm.attributes.flag_modified", lambda *a, **k: None)
            tasks._stamp_immediate_grading_basis([judged, other], [config])

        assert metric_details(judged.metrics, "llm_judge_custom") == {
            "scheme_fingerprint": scheme_fingerprint(config)
        }
        assert "review" not in judged.metrics["llm_judge_custom_details"]
        assert other.metrics is untouched


def test_two_runs_settling_at_once_fill_a_gap_only_once(
    db_conn, recorded, make_user, make_project, make_task, make_annotation,
    make_evaluation_run,
):
    """Two plain batch runs over the same answer without a grading finalize
    at overlapping moments. The first to settle holds the project's lock
    until it commits; the second waits, then sees the first run's gap_fill
    row and fills nothing. One gap fill, one notice."""
    import threading

    from sqlalchemy.orm import sessionmaker

    from grading_basis import apply_release_mode, stamp_rows

    teacher, student = make_user("Teacher"), make_user("Student")
    project = make_project(created_by=teacher.id)
    configs = apply_release_mode(
        [{"id": "c1", "metric": "llm_judge_custom", "metric_parameters": {}}], "immediate"
    )
    project.evaluation_config = {"evaluation_configs": configs}
    db_conn.commit()
    task = make_task(project.id, {"text": "Cas"})
    annotation = make_annotation(project.id, task.id, student.id, result=[])
    runs, rows = [], []
    for _ in range(2):
        run = make_evaluation_run(project.id, teacher.id, status="completed",
                                  eval_metadata={"triggered_by": teacher.id})
        row = {"evaluation_config_id": "c1", "annotation_id": annotation.id,
               "metrics": {"llm_judge_custom": {"value": 0.7, "details": {}}}}
        stamp_rows([row], configs)
        rows.append(_grade(db_conn, run, task.id, annotation_id=annotation.id,
                           metrics=row["metrics"], grading_origin=row["grading_origin"],
                           evaluation_config_id="c1"))
        runs.append(run)

    tasks._settle_batch_rows(db_conn, runs[0])

    other = sessionmaker(bind=db_conn.get_bind(), expire_on_commit=False)()
    settled = threading.Event()

    def _second():
        try:
            second = other.get(EvaluationRun, runs[1].id)
            tasks._settle_batch_rows(other, second)
            other.commit()
        finally:
            settled.set()

    thread = threading.Thread(target=_second)
    thread.start()
    # The second settle waits on the first one's lock.
    assert not settled.wait(1.0)
    db_conn.commit()
    thread.join(10)
    other.close()
    assert settled.is_set()

    db_conn.expire_all()
    origins = [db_conn.get(TaskEvaluation, r.id).grading_origin for r in rows]
    assert origins == ["gap_fill", "batch"]
    for run in runs:
        tasks._notify_batch_grading_received(db_conn, db_conn.get(EvaluationRun, run.id))
    assert [call["user_ids"] for call in recorded] == [[student.id]]
