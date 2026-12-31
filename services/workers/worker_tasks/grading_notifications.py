"""Notifications and batch-row settlement around gradings: who is told when a grading is received, failed or released.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import List, Optional

import tasks


def _notify_immediate_grading_received(
    db, evaluation_run_id: str, project_id: str, task_id: str, annotation_id: Optional[str]
) -> None:
    """Tell the annotator their immediate AI grading is ready (opt-in type).

    Called only for a successful grading, and only when the run wrote at
    least one TaskEvaluation row the annotator can see: a run that graded
    nothing has nothing to show, and a feedback-only result held back for
    the teacher (``metric_filters.row_awaits_release``) is announced by its
    release, not here. Never raises.
    """
    if not annotation_id:
        return
    try:
        from metric_filters import row_awaits_release
        from models import TaskEvaluation
        from notification_service import (
            annotator_ids_for_annotations,
            notify_evaluation_received,
        )

        rows = (
            db.query(TaskEvaluation.metrics)
            .filter(TaskEvaluation.evaluation_id == evaluation_run_id)
            .all()
        )
        if not any(not row_awaits_release(metrics) for (metrics,) in rows):
            return
        notify_evaluation_received(
            db,
            source="immediate",
            project_id=project_id,
            recipient_ids=annotator_ids_for_annotations(db, [annotation_id]),
            task_id=task_id,
            evaluation_id=evaluation_run_id,
        )
    except Exception as notif_err:  # defensive: notifications must not kill evals
        tasks.logger.error(
            f"[SingleSampleEval] grading notification failed for "
            f"{evaluation_run_id}: {notif_err}"
        )


def _notify_evaluation_failed(db, evaluation, error_message: Optional[str] = None) -> None:
    """Tell the user who started a batch evaluation run that it failed.

    Called at every place a batch run turns ``failed``, after the status is
    committed. ``data`` carries the variables of the localized
    ``notifications.content.evaluation_failed`` texts (project_name,
    error_message); the frontend shows the notification as an error toast.
    Immediate (per-submission) gradings have their own
    surface and never come here. Never raises.
    """
    try:
        meta = evaluation.eval_metadata or {}
        recipient = meta.get("triggered_by") or getattr(evaluation, "created_by", None)
        if not recipient or not tasks.HAS_NOTIFICATION_SERVICE:
            return
        from project_models import Project

        project = db.query(Project).filter(Project.id == evaluation.project_id).first()
        error = (error_message or evaluation.error_message or "").strip() or "unknown error"
        project_title = project.title if project else str(evaluation.project_id)
        tasks.NotificationService.create_notification(
            db=db,
            user_ids=[recipient],
            notification_type=tasks.NotificationType.EVALUATION_FAILED,
            title="Evaluation Failed",
            message=f"Evaluation failed for {project_title}: {error[:200]}",
            data={
                "project_id": evaluation.project_id,
                "evaluation_id": evaluation.id,
                "error": error,
                "error_message": error[:300],
                "project_name": project_title,
            },
        )
        tasks.logger.info(f"📬 Created failure notification for user {recipient}")
    except Exception as notif_err:
        tasks.logger.error(f"Failed to create failure notification: {notif_err}")


def _notify_batch_grading_received(db, evaluation) -> None:
    """Tell the annotators a completed batch run graded their annotations.

    One notification per annotator per run (opt-in type). The user who
    started the run (``triggered_by``, else the run's ``created_by``) already
    gets EVALUATION_COMPLETED and is left out. When anyone is left, the
    ``annotators_notified`` marker is committed before sending, so a
    redelivered or re-finalized run cannot notify twice; a run with nobody to
    tell (generation-only benchmarks) stays unmarked. A row that waits for a
    release (``metric_filters.details_await_release``: a score-less feedback
    row, ``details.feedback_only``, core 2.41, or any row whose review has a
    status, such as a re-graded row's draft, core 2.84; in a metric blob or a flat
    ``<metric>_details`` sibling) counts only when the judge released it at
    write time (``details.review.status = "released"`` and
    ``details.review.released_by = "judge"``). Any other such row, a draft
    or a row a teacher released later, tells nobody here: the overlay's
    release path announces a teacher's release, so a run resumed after one
    cannot notify a second time.

    A re-grade (``eval_metadata.regrade``, whose rows an immediate project
    releases at write time, ``grading_basis.regrade_release_review``) and a
    grading on submit (``evaluation_type = "immediate"``) follow that row
    rule. A plain batch run ("start evaluation", research runs) tells only
    the annotators whose grade it gave: the rows of the run its finalize
    marked ``grading_origin = "gap_fill"`` that do not wait for a teacher
    (a review project's gap fill is announced by its release;
    :func:`_settle_batch_rows`: a
    plain batch row never replaces another grade, and a research or other
    tier config fills nothing; :func:`_gap_fill_recipient_rows`, core
    2.101). Never raises.
    """
    try:
        meta = evaluation.eval_metadata or {}
        if meta.get("annotators_notified"):
            return

        from sqlalchemy.orm.attributes import flag_modified

        from notification_service import notify_evaluation_received

        if meta.get("regrade") or meta.get("evaluation_type") == "immediate":
            rows = _released_recipient_rows(db, evaluation)
        else:
            rows = tasks._gap_fill_recipient_rows(db, evaluation)
        started_by = meta.get("triggered_by") or evaluation.created_by
        recipients = sorted(
            {str(row[0]) for row in rows} - ({str(started_by)} if started_by else set())
        )
        if not recipients:
            return

        evaluation.eval_metadata = {**meta, "annotators_notified": True}
        flag_modified(evaluation, "eval_metadata")
        db.commit()

        notify_evaluation_received(
            db,
            source="batch",
            project_id=evaluation.project_id,
            recipient_ids=recipients,
            evaluation_id=evaluation.id,
        )
    except Exception as notif_err:  # defensive: notifications must not fail the run
        tasks.logger.error(
            f"finalize_evaluation_run: annotator notification failed for "
            f"{getattr(evaluation, 'id', None)}: {notif_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass


def _released_recipient_rows(db, evaluation) -> List[tuple]:
    """``(completed_by,)`` of every annotation the run graded with a row its
    student may see by the row rule of :func:`_notify_batch_grading_received`."""
    from sqlalchemy import text as _text

    return db.execute(
        _text(
            """
            SELECT DISTINCT a.completed_by
            FROM task_evaluations te
            JOIN annotations a ON a.id = te.annotation_id
            WHERE te.evaluation_id = :eid AND a.completed_by IS NOT NULL
              AND NOT COALESCE(
                CASE WHEN jsonb_typeof(te.metrics) = 'object' THEN EXISTS (
                  SELECT 1
                  FROM jsonb_each(te.metrics) m,
                  LATERAL (
                    SELECT CASE
                      WHEN jsonb_typeof(m.value) <> 'object' THEN NULL
                      WHEN right(m.key, 8) = '_details' THEN m.value
                      ELSE m.value -> 'details'
                    END AS d
                  ) x
                  WHERE jsonb_typeof(x.d) = 'object'
                    AND (
                      x.d ->> 'feedback_only' = 'true'
                      OR x.d -> 'review' ->> 'status' IS NOT NULL
                    )
                    AND NOT COALESCE(
                      x.d -> 'review' ->> 'status' = 'released'
                      AND x.d -> 'review' ->> 'released_by' = 'judge',
                      false
                    )
                ) END,
                false
              )
            """
        ),
        {"eid": evaluation.id},
    ).all()


def _gap_filling_run_rows(db, evaluation) -> tuple:
    """``(run_ids, gap_ids)`` of a plain batch run: the ids of its rows of a
    submitted answer, and those of them that fill a gap
    (``evaluation_methods.gap_filling_row_ids`` over every row of their
    answers, with the method selection the API stored at dispatch,
    ``eval_metadata.method_answer``, and the tier selection of now). Only
    :func:`_settle_batch_rows` asks this."""
    from evaluation_methods import gap_filling_row_ids
    from models import TaskEvaluationMetricKeys as MK
    from project_models import Annotation, Project

    run_rows = (
        db.query(MK.task_evaluation_id, MK.annotation_id)
        .filter(
            MK.evaluation_id == evaluation.id,
            MK.annotation_id.isnot(None),
            MK.generation_id.is_(None),
        )
        .all()
    )
    if not run_rows:
        return set(), set()
    run_ids = {str(row_id) for row_id, _ in run_rows}
    annotation_ids = sorted({str(annotation_id) for _, annotation_id in run_rows})
    project = db.query(Project).filter(Project.id == evaluation.project_id).first()
    method_answer = (evaluation.eval_metadata or {}).get("method_answer")
    gap_ids: set = set()
    for i in range(0, len(annotation_ids), 1000):
        cell_rows = (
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
                Annotation.completed_by,
            )
            .join(Annotation, Annotation.id == MK.annotation_id)
            .filter(
                MK.annotation_id.in_(annotation_ids[i : i + 1000]),
                MK.generation_id.is_(None),
            )
            .all()
        )
        gap_ids |= gap_filling_row_ids(db, project, cell_rows, run_ids, method_answer)
    return run_ids, gap_ids


def _gap_fill_recipient_rows(db, evaluation) -> List[tuple]:
    """``(completed_by,)`` of every annotation a plain batch run gave its
    grade by filling a gap: its rows :func:`_settle_batch_rows` marked
    ``grading_origin = "gap_fill"`` that do not wait for a teacher. A held
    gap fill of a review project is nobody's grade until the teacher
    releases it, and that release announces it (core 2.103)."""
    from sqlalchemy import not_

    from current_scores import sql_awaits_release
    from grading_basis import ORIGIN_GAP_FILL
    from models import TaskEvaluationMetricKeys as MK
    from project_models import Annotation

    return (
        db.query(Annotation.completed_by)
        .join(MK, MK.annotation_id == Annotation.id)
        .filter(
            MK.evaluation_id == evaluation.id,
            MK.grading_origin == ORIGIN_GAP_FILL,
            not_(sql_awaits_release(MK.review_status, MK.metrics_lite)),
            Annotation.completed_by.isnot(None),
        )
        .distinct()
        .all()
    )


def _settle_batch_rows(db, evaluation) -> None:
    """Decide once which answer rows of a plain batch run filled a gap
    (:func:`_gap_filling_run_rows`) and store it: such a row gets
    ``grading_origin = "gap_fill"`` and is the student's grade from then on;
    every other ``batch`` row of the run loses the judge's write-time release
    (``grading_basis.batch_release_review``), so it is never released,
    announced or shown to a student (core 2.101). In a review project the
    gap-filling row stays a held draft: it is its cell's waiting draft, and
    the teacher's release makes it the grade (core 2.103). A re-grade run and a
    grading on submit are left alone, so is a row whose review is anything
    else (a writer's own review, a held draft, a teacher's release). Runs in
    the caller's transaction, holding a per-project advisory lock until it
    ends, so two runs of one project settle one after the other and the
    second sees the first one's ``gap_fill`` rows."""
    meta = evaluation.eval_metadata or {}
    if meta.get("regrade") or meta.get("evaluation_type") == "immediate":
        return
    from sqlalchemy import text as _text
    from sqlalchemy.orm.attributes import flag_modified

    from grading_basis import ORIGIN_BATCH, ORIGIN_GAP_FILL, withdraw_batch_release
    from models import TaskEvaluation

    db.execute(
        _text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"settle_batch_rows:{evaluation.project_id}"},
    )
    run_ids, gap_ids = _gap_filling_run_rows(db, evaluation)
    ids = sorted(run_ids)
    for i in range(0, len(ids), 1000):
        rows = (
            db.query(TaskEvaluation)
            .filter(
                TaskEvaluation.id.in_(ids[i : i + 1000]),
                TaskEvaluation.grading_origin == ORIGIN_BATCH,
            )
            .all()
        )
        for row in rows:
            if str(row.id) in gap_ids:
                row.grading_origin = ORIGIN_GAP_FILL
                continue
            withdrawn = withdraw_batch_release(row.metrics)
            if withdrawn is not row.metrics:
                row.metrics = withdrawn
                flag_modified(row, "metrics")


def _settle_batch_rows_of_ended_run(db, evaluation_id: str) -> None:
    """:func:`_settle_batch_rows` for a run that ended
    without its normal completion (cancelled, or a finalize that crashed),
    committed. Never raises."""
    try:
        from models import EvaluationRun

        evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
        if evaluation is not None:
            _settle_batch_rows(db, evaluation)
            db.commit()
    except Exception as withdraw_err:
        tasks.logger.error(
            f"batch rows of run {evaluation_id} not settled: {withdraw_err}"
        )
        db.rollback()
