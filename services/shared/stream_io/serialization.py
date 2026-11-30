"""Row -> dict serializers shared by the comprehensive export drivers.

``export_stream.py`` had two comprehensive generators —
``stream_comprehensive_project_data_json`` (one nested JSON document) and
``stream_export_ndjson`` (one typed record per line) — that emitted the *same*
per-row dict shapes via copy-pasted inline literals. Every helper here is one of
those literals, extracted verbatim so the two generators (and any importer that
round-trips them) keep byte-identical field names, ordering, and defaults.

Scope note (what is and isn't here):

- The entity types with a real serializer in ``serializers.py``
  (``serialize_task`` / ``serialize_annotation`` / ``serialize_generation`` /
  ``serialize_task_evaluation`` / ``serialize_evaluation_run`` /
  ``serialize_korrektur_comment``) are NOT duplicated here — both generators
  already call those shared functions. This module only covers the rows that
  were still being hand-built inline in BOTH generators.
- The DICT -> ORM *decode* side (the importer's ``_insert_<entity>`` helpers)
  is deliberately NOT merged in. The encode dicts here and the decode helpers in
  ``import_stream.py`` are not symmetric: the importer remaps every FK through
  old->new id maps, applies different per-field defaults (e.g. likert ``rating``
  defaults to 0 on the nested path but 3 on the full path), and skips rows whose
  parents weren't imported. Folding encode+decode into one round-trip helper
  would have to encode those import-only policies, so the decode side stays put.
- The Label-Studio export object and the per-task JSON/CSV export object are
  built in their own generators and were NOT duplicated, so they stay in
  ``export_stream.py``.
- The ``users`` block is pseudonymous for everyone: id and pseudonym, never
  name, email or username (``serialize_user_row``).
"""

import seb
from exam_tools import portable_exam_tools
from user_display import masked_name


def _iso(dt):
    """``datetime -> isoformat`` or ``None`` — the exact inline idiom the
    generators used (``x.isoformat() if x else None``)."""
    return dt.isoformat() if dt else None


# Zero-initialized statistics counter, identical in both comprehensive
# generators. A fresh dict is returned per call so callers can mutate freely.
def empty_export_stats() -> dict:
    return {
        "total_tasks": 0,
        "total_task_rubrics": 0,
        "total_annotations": 0,
        "total_generations": 0,
        "total_evaluations": 0,
        "total_evaluation_metrics": 0,
        "total_evaluation_judge_runs": 0,
        "total_task_evaluations": 0,
        "total_human_evaluation_configs": 0,
        "total_human_evaluation_sessions": 0,
        "total_human_evaluation_results": 0,
        "total_preference_rankings": 0,
        "total_likert_scale_evaluations": 0,
        "total_members": 0,
        "total_assignments": 0,
        "total_post_annotation_responses": 0,
        "total_questionnaire_responses": 0,
        "total_grading_feedback": 0,
    }


def build_project_export_data(project, organization_id) -> dict:
    """The top-level ``project`` payload, identical in both comprehensive
    generators. ``organization_id`` is resolved by the caller from
    ``ProjectOrganization`` (left to the caller because the lookup query differs
    in trivial ways and is cheap)."""
    return {
        "id": project.id,
        "title": project.title,
        "description": project.description,
        "label_config": project.label_config,
        "expert_instruction": project.expert_instruction,
        "show_instruction": project.show_instruction,
        "show_skip_button": project.show_skip_button,
        "enable_empty_annotation": project.enable_empty_annotation,
        "created_by": project.created_by,
        "organization_id": organization_id,
        "min_annotations_per_task": project.min_annotations_per_task,
        "created_at": _iso(project.created_at),
        "updated_at": _iso(project.updated_at),
        "generation_config": project.generation_config,
        "evaluation_config": project.evaluation_config,
        "label_config_version": project.label_config_version,
        "label_config_history": project.label_config_history,
        "maximum_annotations": project.maximum_annotations,
        "assignment_mode": project.assignment_mode,
        "show_submit_button": project.show_submit_button,
        "require_comment_on_skip": project.require_comment_on_skip,
        "require_confirm_before_submit": project.require_confirm_before_submit,
        "is_archived": project.is_archived,
        "questionnaire_enabled": project.questionnaire_enabled,
        "questionnaire_config": project.questionnaire_config,
        "randomize_task_order": project.randomize_task_order,
        "instructions_always_visible": project.instructions_always_visible,
        "conditional_instructions": project.conditional_instructions,
        "review_enabled": project.review_enabled,
        "review_mode": project.review_mode,
        "allow_self_review": project.allow_self_review,
        "korrektur_enabled": project.korrektur_enabled,
        "korrektur_config": project.korrektur_config,
        # Timed access window (nullable timestamps) — survive export/import.
        "window_start_at": _iso(project.window_start_at),
        "window_end_at": _iso(project.window_end_at),
        # Safe Exam Browser: the organizer's choices travel with the exam,
        # the host-bound rest (download token, generated settings and their
        # Config Key, encrypted file password) stays here. The import leaves
        # the gate off (see import_stream).
        "seb_required": project.seb_required,
        "seb_config": seb.portable_seb_config(project.seb_config),
        # Exam tools travel without their deployment-bound connection ids.
        "exam_tools": portable_exam_tools(project.exam_tools),
        # Project kind + per-project settings. Without these a re-imported
        # exam came back as a plain project (kind NULL drops it from student
        # discovery) with its timer / checkpoint / feature toggles reset.
        # Visibility (is_private / is_public / public_role) and `origin` are
        # exported by neither generator and never imported: an imported
        # project starts with fresh visibility by design.
        "kind": project.kind,
        "icon": project.icon,
        "annotator_full_visibility_after_submit": (
            project.annotator_full_visibility_after_submit
        ),
        "annotator_step_detail_after_submit": (
            project.annotator_step_detail_after_submit
        ),
        "grading_release_mode": getattr(project, "grading_release_mode", None),
        "immediate_evaluation_enabled": project.immediate_evaluation_enabled,
        "annotation_time_limit_enabled": project.annotation_time_limit_enabled,
        "annotation_time_limit_seconds": project.annotation_time_limit_seconds,
        "strict_timer_enabled": project.strict_timer_enabled,
        "allow_external_paste": project.allow_external_paste,
        "allow_solution_upload": project.allow_solution_upload,
        "handwriting_ocr_enabled": project.handwriting_ocr_enabled,
        "handwriting_ocr_model": project.handwriting_ocr_model,
        "rubric_review_required": project.rubric_review_required,
        "peer_review_enabled": project.peer_review_enabled,
        "restorable_checkpoints_enabled": project.restorable_checkpoints_enabled,
        "checkpoint_interval_seconds": project.checkpoint_interval_seconds,
        "skip_queue": project.skip_queue,
        "llm_model_ids": project.llm_model_ids,
        "enable_annotation": project.enable_annotation,
        "enable_generation": project.enable_generation,
        "enable_evaluation": project.enable_evaluation,
        "enable_prompts": project.enable_prompts,
    }


def serialize_response_generation_row(rg) -> dict:
    """One generation job. ``project_id`` is informational (the importer sets
    the new project). ``organization_id`` is informational too: it names the
    org whose API key the job ran on, and the importer ignores it and
    attributes the job to the org of the project it lands in."""
    return {
        "id": rg.id,
        "project_id": rg.project_id,
        "organization_id": rg.organization_id,
        "task_id": rg.task_id,
        "model_id": rg.model_id,
        "config_id": rg.config_id,
        "structure_key": rg.structure_key,
        "status": rg.status,
        "responses_generated": rg.responses_generated,
        "runs_requested": rg.runs_requested,
        "runs_completed": rg.runs_completed,
        "runs_failed": rg.runs_failed,
        "error_message": rg.error_message,
        "result": rg.result,
        "prompt_used": rg.prompt_used,
        "parameters": rg.parameters,
        "generation_metadata": rg.generation_metadata,
        "created_by": rg.created_by,
        "created_at": _iso(rg.created_at),
        "started_at": _iso(rg.started_at),
        "completed_at": _iso(rg.completed_at),
    }


def serialize_task_assignment_row(a) -> dict:
    return {
        "id": a.id,
        "task_id": a.task_id,
        "user_id": a.user_id,
        "assigned_by": a.assigned_by,
        # What the row assigns: the whole task ("task", no target_id) or one
        # item of it that Korrektur hands out ("annotation" / "generation"
        # with that row's id). One (task, user) pair holds one row per target.
        "target_type": a.target_type,
        "target_id": a.target_id,
        "status": a.status,
        "priority": a.priority,
        "due_date": _iso(a.due_date),
        "notes": a.notes,
        "assigned_at": _iso(a.assigned_at),
        "started_at": _iso(a.started_at),
        "completed_at": _iso(a.completed_at),
    }


def serialize_evaluation_metric_row(m) -> dict:
    return {
        "id": m.id,
        "evaluation_id": m.evaluation_id,
        "evaluation_type_id": m.evaluation_type_id,
        "value": m.value,
        "created_at": _iso(m.created_at),
    }


def serialize_evaluation_judge_run_row(jr) -> dict:
    return {
        "id": jr.id,
        "evaluation_id": jr.evaluation_id,
        "judge_model_id": jr.judge_model_id,
        "run_index": jr.run_index,
        "status": jr.status,
        "samples_evaluated": jr.samples_evaluated,
        "error_message": jr.error_message,
        "metric_parameters_snapshot": jr.metric_parameters_snapshot,
        "started_at": _iso(jr.started_at),
        "completed_at": _iso(jr.completed_at),
    }


def serialize_human_evaluation_config_row(c) -> dict:
    return {
        "id": c.id,
        "task_id": c.task_id,
        "evaluation_project_id": c.evaluation_project_id,
        "evaluator_count": c.evaluator_count,
        "randomization_seed": c.randomization_seed,
        "blinding_enabled": c.blinding_enabled,
        "include_human_responses": c.include_human_responses,
        "status": c.status,
        "created_at": _iso(c.created_at),
        "updated_at": _iso(c.updated_at),
    }


def serialize_human_evaluation_session_row(s) -> dict:
    return {
        "id": s.id,
        "project_id": s.project_id,
        "evaluator_id": s.evaluator_id,
        "session_type": s.session_type,
        "items_evaluated": s.items_evaluated,
        "total_items": s.total_items,
        "status": s.status,
        "session_config": s.session_config,
        "created_at": _iso(s.created_at),
        "updated_at": _iso(s.updated_at),
        "completed_at": _iso(s.completed_at),
    }


def serialize_human_evaluation_result_row(r) -> dict:
    return {
        "id": r.id,
        "config_id": r.config_id,
        "task_id": r.task_id,
        "response_id": r.response_id,
        "evaluator_id": r.evaluator_id,
        "correctness_score": r.correctness_score,
        "completeness_score": r.completeness_score,
        "style_score": r.style_score,
        "usability_score": r.usability_score,
        "comments": r.comments,
        "evaluation_time_seconds": r.evaluation_time_seconds,
        "created_at": _iso(r.created_at),
    }


def serialize_preference_ranking_row(p) -> dict:
    return {
        "id": p.id,
        "session_id": p.session_id,
        "task_id": p.task_id,
        "response_a_id": p.response_a_id,
        "response_b_id": p.response_b_id,
        "winner": p.winner,
        "confidence": p.confidence,
        "reasoning": p.reasoning,
        "time_spent_seconds": p.time_spent_seconds,
        "created_at": _iso(p.created_at),
    }


def serialize_likert_scale_evaluation_row(lk) -> dict:
    return {
        "id": lk.id,
        "session_id": lk.session_id,
        "task_id": lk.task_id,
        "response_id": lk.response_id,
        "dimension": lk.dimension,
        "rating": lk.rating,
        "comment": lk.comment,
        "time_spent_seconds": lk.time_spent_seconds,
        "created_at": _iso(lk.created_at),
    }


def serialize_project_questionnaires(db, project_id) -> list:
    """The project's questionnaires (every moment) with all their versions.

    Rides in the exported ``project`` payload as ``questionnaires``; the
    import recreates them, so the answers keep pointing at the version text
    they answered."""
    from project_models import ProjectQuestionnaire

    rows = (
        db.query(ProjectQuestionnaire)
        .filter(ProjectQuestionnaire.project_id == project_id)
        .order_by(ProjectQuestionnaire.trigger)
        .all()
    )
    return [
        {
            "id": q.id,
            "trigger": q.trigger,
            "enabled": bool(q.enabled),
            "config": q.config,
            "required": bool(q.required),
            "frequency": q.frequency,
            "version": q.version,
            "created_at": _iso(q.created_at),
            "updated_at": _iso(q.updated_at),
            "versions": [
                {
                    "version": v.version,
                    "config": v.config,
                    "config_hash": v.config_hash,
                    "created_at": _iso(v.created_at),
                }
                for v in q.versions
            ],
        }
        for q in rows
    ]


def serialize_questionnaire_response_row(r) -> dict:
    """One ``questionnaire_responses`` row (any moment)."""
    return {
        "id": r.id,
        "questionnaire_id": r.questionnaire_id,
        "trigger": r.trigger,
        "questionnaire_version": r.questionnaire_version,
        "config_hash": r.config_hash,
        "project_id": r.project_id,
        "user_id": r.user_id,
        "task_id": r.task_id,
        "annotation_id": r.annotation_id,
        "task_evaluation_id": r.task_evaluation_id,
        "subject_key": r.subject_key,
        "skipped": bool(r.skipped),
        "result": r.result,
        "created_at": _iso(r.created_at),
    }


def serialize_post_annotation_response_row(r) -> dict:
    """An after_submit answer in the #1208 ``post_annotation_responses``
    shape, which exports keep carrying for one release."""
    return {
        "id": r.id,
        "annotation_id": r.annotation_id,
        "task_id": r.task_id,
        "project_id": r.project_id,
        "user_id": r.user_id,
        "result": r.result,
        "config_hash": r.config_hash,
        "created_at": _iso(r.created_at),
    }


def serialize_user_row(u) -> dict:
    """One ``users`` record: who a person IS never leaves the deployment.

    An export is a file that gets downloaded, mailed and imported elsewhere,
    so it identifies people only by the account id and the pseudonym they
    already show to other users. Name, email and username are left out for
    everyone, not just for LMS users the exporter may not see; until
    2026-09 an unmasked record carried all three in clear text.

    The importer maps a record by id when that account exists on the
    importing deployment (a copy on the same deployment keeps who wrote
    what), else to a placeholder under the same pseudonym. The id reveals
    nothing new: the same file carries it in every ``completed_by``.
    ``"masked": true`` and the ``None`` fields keep the record readable for
    importers that predate this shape.
    """
    return {
        "id": u.id,
        "email": None,
        "username": None,
        "name": masked_name(u),
        "pseudonym": getattr(u, "pseudonym", None),
        "is_active": u.is_active,
        "is_superadmin": u.is_superadmin,
        "masked": True,
    }


def serialize_user_rows(db, users, *, project_id, viewer=None, name_visibility=None):
    """The ``users`` records of a project export.

    Every record is pseudonymous (:func:`serialize_user_row`), whoever the
    export is for, so the name-visibility arguments no longer change the
    result. They stay in the signature for the callers that pass them.
    """
    return [serialize_user_row(u) for u in users if u is not None]
