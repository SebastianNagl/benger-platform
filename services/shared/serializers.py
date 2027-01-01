"""
Shared serialization functions for export paths.

Both the data export (GET /export, POST /tasks/bulk-export) and the full project
export (POST /bulk-export-full) use these functions to serialize ORM objects to dicts.

The `mode` parameter controls which fields are included:
- "data": Denormalized convenience fields for analysis (evaluated_model, judge_model,
  nested questionnaire_response). Used by data export endpoints.
- "full": Raw FK columns for flat re-import (task_id, project_id, generation_id,
  evaluation_id). Used by full project export/import.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from evaluation_run_models import MULTI_MODEL_RUN_LABEL
from models import GRADING_REVIEW_PERSON_FIELDS


def _isoformat(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def _parse_iso(value: Any) -> Optional[datetime]:
    """Best-effort ISO-8601 parse for re-import. Returns None on falsy/invalid input."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            # Python's fromisoformat handles "...+00:00"; trim trailing "Z" first.
            return datetime.fromisoformat(value.rstrip("Z"))
        except ValueError:
            return None
    return None


def serialize_task(task, *, mode: str = "data", total_generations: int = 0) -> dict:
    d = {
        "id": task.id,
        "inner_id": task.inner_id,
        # The task's name (NULL when it has none); an import carries it on.
        "title": task.title,
        "data": task.data,
        "meta": task.meta,
        "is_labeled": task.is_labeled,
        # The task this one was imported from (NULL when created here). An
        # import carries it on, so a merge import can find the original.
        "source_task_id": task.source_task_id,
        # The task's own schedule (NULL modes inherit the project's window
        # and time limit); an import carries it on.
        "window_mode": task.window_mode,
        "window_start_at": _isoformat(task.window_start_at),
        "window_end_at": _isoformat(task.window_end_at),
        "time_limit_mode": task.time_limit_mode,
        "time_limit_seconds": task.time_limit_seconds,
        "created_at": _isoformat(task.created_at),
        "updated_at": _isoformat(task.updated_at),
    }
    if mode == "full":
        d.update({
            "project_id": task.project_id,
            "created_by": task.created_by,
            "updated_by": task.updated_by,
            "total_annotations": task.total_annotations,
            "cancelled_annotations": task.cancelled_annotations,
            "total_generations": total_generations,
            "comment_count": task.comment_count,
            "unresolved_comment_count": task.unresolved_comment_count,
            "last_comment_updated_at": _isoformat(task.last_comment_updated_at),
            "comment_authors": task.comment_authors,
            "file_upload_id": task.file_upload_id,
        })
    return d


def serialize_task_rubric(rubric) -> dict:
    """Export shape for a task_rubrics row (per-task Bewertungsbogen).

    ``structure`` / ``grade_scale`` (migration 100) and ``penalties``
    (migration 192) round-trip as stored — ``None`` for legacy rows;
    ``total_points`` is a float (half BE allowed). ``graph_revision_id``
    names the sheet's current solution graph revision (``None`` without a
    graph); the full project exports carry the revisions themselves
    (:func:`serialize_task_rubric_graph`), and an import takes the sheet's
    current revision from them, never from this field.
    """
    return {
        "id": rubric.id,
        "title": rubric.title,
        "criteria": rubric.criteria,
        "total_points": rubric.total_points,
        "structure": rubric.structure,
        "grade_scale": rubric.grade_scale,
        "penalties": rubric.penalties,
        "source": rubric.source,
        "generator_model_id": rubric.generator_model_id,
        "prompt_key": rubric.prompt_key,
        "prompt_version": rubric.prompt_version,
        "generation_metadata": rubric.generation_metadata,
        "status": rubric.status,
        "graph_revision_id": rubric.graph_revision_id,
        "review_state": rubric.review_state,
        "reviewed_at": _isoformat(rubric.reviewed_at),
        "reviewed_by": rubric.reviewed_by,
        "created_by": rubric.created_by,
        "created_at": _isoformat(rubric.created_at),
        "updated_at": _isoformat(rubric.updated_at),
    }


#: Columns of a ``task_rubric_graphs`` row that an export carries as stored
#: (the row id, the sheet, the task and the person are handled by the caller
#: and the importer).
TASK_RUBRIC_GRAPH_FIELDS = (
    "version",
    "change",
    "contract",
    "scoring_version",
    "revision_id",
    "parent_revision",
    "document_sha256",
    "document",
    "grade_scale",
)


def serialize_task_rubric_graph(row) -> dict:
    """Export shape for a ``task_rubric_graphs`` row (one revision of the
    solution graph a grading sheet carries). ``id``, ``rubric_id``,
    ``task_id`` and ``actor_id`` are the source ids, which the importer
    remaps; it takes the envelope columns from ``document`` again."""
    return {
        "id": row.id,
        "rubric_id": row.rubric_id,
        "task_id": row.task_id,
        "actor_id": row.actor_id,
        "created_at": _isoformat(row.created_at),
        **{field: getattr(row, field) for field in TASK_RUBRIC_GRAPH_FIELDS},
    }


#: Columns of a ``task_rubric_review_events`` row that an export carries as
#: stored (the ids and the timestamp are handled by the caller and importer).
TASK_RUBRIC_REVIEW_EVENT_FIELDS = (
    "event",
    "provenance",
    "diff",
    "checklist",
    "verdict",
    "notes",
    "structure_before",
    "structure_after",
    "duration_seconds",
    "app_version",
    "context",
)


def serialize_task_rubric_review_event(event) -> dict:
    """Export shape for a ``task_rubric_review_events`` row (the edit and
    check log of a task's grading sheets). ``task_id``, ``rubric_id`` and
    ``actor_id`` are the source ids; the importer remaps them."""
    return {
        "id": event.id,
        "task_id": event.task_id,
        "rubric_id": event.rubric_id,
        "actor_id": event.actor_id,
        "created_at": _isoformat(event.created_at),
        **{field: getattr(event, field) for field in TASK_RUBRIC_REVIEW_EVENT_FIELDS},
    }


#: Columns of a ``grading_review_events`` row that an export carries as
#: stored (the ids and the timestamp are handled by the caller and importer).
GRADING_REVIEW_EVENT_FIELDS = (
    "evaluation_config_id",
    "metric",
    "event",
    "review_before",
    "review_after",
    "diff",
    "app_version",
    "context",
)


def serialize_grading_review_event(event) -> dict:
    """Export shape for a ``grading_review_events`` row (the review history
    of a grading). ``task_id``, ``task_evaluation_id``, ``annotation_id``,
    ``actor_id`` and the person columns are the source ids; the importer
    remaps them."""
    return {
        "id": event.id,
        "task_id": event.task_id,
        "task_evaluation_id": event.task_evaluation_id,
        "annotation_id": event.annotation_id,
        "actor_id": event.actor_id,
        **{field: getattr(event, field) for field in GRADING_REVIEW_PERSON_FIELDS},
        "created_at": _isoformat(event.created_at),
        **{field: getattr(event, field) for field in GRADING_REVIEW_EVENT_FIELDS},
    }


def serialize_annotation(
    ann, *, mode: str = "data", questionnaire_response=None
) -> dict:
    d = {
        "id": ann.id,
        "result": ann.result,
        "completed_by": ann.completed_by,
        "created_at": _isoformat(ann.created_at),
        "updated_at": _isoformat(ann.updated_at),
        "was_cancelled": ann.was_cancelled,
        "ground_truth": ann.ground_truth,
        "lead_time": ann.lead_time,
        "active_duration_ms": ann.active_duration_ms,
        "focused_duration_ms": ann.focused_duration_ms,
        "tab_switches": ann.tab_switches,
        "auto_submitted": ann.auto_submitted,
        "submitted_late": bool(getattr(ann, "submitted_late", False)),
        "instruction_variant": ann.instruction_variant,
        "ai_assisted": ann.ai_assisted,
        "reviewed_by": ann.reviewed_by,
        "reviewed_at": _isoformat(ann.reviewed_at),
        "review_result": ann.review_result,
        "review_annotation": ann.review_annotation,
        "review_comment": ann.review_comment,
        "original_result": ann.original_result,
        "withdrawn_at": _isoformat(ann.withdrawn_at),
        "withdrawn_by": ann.withdrawn_by,
        "withdrawal_reason": ann.withdrawal_reason,
    }
    if mode == "data":
        qr = questionnaire_response
        d["questionnaire_response"] = {
            "result": qr.result,
            "config_hash": qr.config_hash,
            "created_at": _isoformat(qr.created_at),
        } if qr else None
    elif mode == "full":
        d.update({
            "task_id": ann.task_id,
            "project_id": ann.project_id,
            "draft": ann.draft,
            "prediction_scores": ann.prediction_scores,
        })
    return d


def serialize_generation(
    gen,
    *,
    mode: str = "data",
    evaluations: Optional[List[dict]] = None,
    structure_key: Optional[str] = None,
) -> dict:
    """One generation row for an export.

    Both modes carry every research column of the row (run, telemetry,
    parse, request record), so the task-level import of a "data" export
    restores the row as it was. ``structure_key`` is the prompt structure of
    the row's job; the "data" mode names it because the import regroups the
    rows into jobs by model and structure.

    Lossless export belongs to the variant_experiments flag (core 2.75):
    with it off for the job or caller (``feature_flags.scope``) the row has
    the fields it had before, :func:`_serialize_generation_classic`.
    """
    from feature_flags.registry import VARIANT_EXPERIMENTS
    from feature_flags.scope import scoped_flag

    if not scoped_flag(VARIANT_EXPERIMENTS):
        return _serialize_generation_classic(gen, mode=mode, evaluations=evaluations)
    d = {
        "id": gen.id,
        "model_id": gen.model_id,
        "response_content": gen.response_content,
        # Reasoning the model returned beside the answer (None when none).
        "reasoning": gen.reasoning,
        "case_data": gen.case_data,
        "created_at": _isoformat(gen.created_at),
        "response_metadata": gen.response_metadata,
        "usage_stats": gen.usage_stats,
        "status": gen.status,
        "error_message": gen.error_message,
        "parse_status": gen.parse_status,
        "parse_error": gen.parse_error,
        "parsed_annotation": gen.parsed_annotation,
        "parse_metadata": gen.parse_metadata,
        "label_config_version": gen.label_config_version,
        "label_config_snapshot": gen.label_config_snapshot,
        # Trial number within the parent job. Without it every child of a
        # multi-run job re-imported as run 0 and collided on
        # uq_generations_parent_run_index, failing the whole import.
        "run_index": gen.run_index,
        **_call_telemetry(gen),
        **_request_fields(gen),
    }
    if mode == "data":
        d["structure_key"] = structure_key
        d["evaluations"] = evaluations if evaluations is not None else []
    elif mode == "full":
        d.update({
            "generation_id": gen.generation_id,
            "task_id": gen.task_id,
        })
    return d


def _serialize_generation_classic(
    gen, *, mode: str = "data", evaluations: Optional[List[dict]] = None
) -> dict:
    """A generation row as exports carried it before lossless export (the
    variant_experiments flag off): the data mode without the research
    columns, the full mode without the request record."""
    d = {
        "id": gen.id,
        "model_id": gen.model_id,
        "response_content": gen.response_content,
        # Reasoning the model returned beside the answer (None when none).
        "reasoning": gen.reasoning,
        "case_data": gen.case_data,
        "created_at": _isoformat(gen.created_at),
        "response_metadata": gen.response_metadata,
    }
    if mode == "data":
        d["evaluations"] = evaluations if evaluations is not None else []
    elif mode == "full":
        d.update({
            "generation_id": gen.generation_id,
            "task_id": gen.task_id,
            "usage_stats": gen.usage_stats,
            "status": gen.status,
            "error_message": gen.error_message,
            "parse_status": gen.parse_status,
            "parse_error": gen.parse_error,
            "parsed_annotation": gen.parsed_annotation,
            "parse_metadata": gen.parse_metadata,
            "label_config_version": gen.label_config_version,
            "label_config_snapshot": gen.label_config_snapshot,
            # Trial number within the parent job. Without it every child of a
            # multi-run job re-imported as run 0 and collided on
            # uq_generations_parent_run_index, failing the whole import.
            "run_index": gen.run_index,
            **_call_telemetry(gen),
        })
    return d


# What the provider client sent and the format-retry trail (migration 143).
REQUEST_FIELDS = ("request_record", "request_sha256", "first_response_content", "retried")


def _request_fields(row) -> dict:
    return {f: getattr(row, f, None) for f in REQUEST_FIELDS}


# Per-LLM-call columns (migration 040) shared by generations and judged
# evaluation rows. The worker writes them as columns only; on evaluation rows
# nothing else keeps them, so a full export has to carry them.
CALL_TELEMETRY_FIELDS = (
    "seed",
    "finish_reason",
    "truncated",
    "refusal",
    "error_type",
    "latency_ms",
    "input_tokens",
    "output_tokens",
)


def _call_telemetry(row) -> dict:
    return {f: getattr(row, f) for f in CALL_TELEMETRY_FIELDS}


def serialize_task_evaluation(
    te,
    *,
    mode: str = "data",
    eval_run=None,
    judge_model_lookup: Optional[dict] = None,
    generation=None,
) -> dict:
    d = {
        "id": te.id,
        "annotation_id": te.annotation_id,
        "field_name": te.field_name,
        "answer_type": te.answer_type,
        "ground_truth": te.ground_truth,
        "prediction": te.prediction,
        "metrics": te.metrics,
        "passed": te.passed,
        "confidence_score": te.confidence_score,
        "error_message": te.error_message,
        "processing_time_ms": te.processing_time_ms,
        "judge_prompts_used": te.judge_prompts_used,
        # The judge's raw answer and the call telemetry exist only as
        # columns of this row.
        "raw_output": te.raw_output,
        **_call_telemetry(te),
        # Reasoning the judge model returned beside its output (None when none).
        "raw_reasoning": te.raw_reasoning,
        # judge_run_id is the per-row link to EvaluationJudgeRun; needed so
        # multi-judge configs (where one EvaluationRun spawns N EvaluationJudgeRuns,
        # one per judge model) remain distinguishable in the export.
        "judge_run_id": te.judge_run_id,
        # Discrete per-config linkage (issue #111 / migration 057). Without it
        # a re-import into another instance loses per-config selectability in
        # the data view (readers would have to re-parse field_name prefixes).
        "evaluation_config_id": te.evaluation_config_id,
        # Grader user_id. Populated on rows written by a human (korrektur
        # grades, manual rubric edits) and on LLM-judge rows (the dispatcher).
        # Downstream analysis joins this to users.id when grader identity is
        # needed — IRR, creator-vs-blind, judge-vs-human comparisons.
        "created_by": te.created_by,
        # How a submitted answer's grading came about (submit / regrade /
        # batch / gap_fill, core 2.101); None for a model generation's row, a
        # human grading and rows written before 2.101 (but re-grades and
        # teacher-released batch rows, migration 187).
        "grading_origin": getattr(te, "grading_origin", None),
        "created_at": _isoformat(te.created_at),
    }
    if mode == "data":
        d.update({
            "evaluation_run_id": te.evaluation_id,
            # The model of the graded generation; a row over an answer
            # carries the run's label unless that names no model.
            "evaluated_model": (
                generation.model_id
                if generation is not None
                else eval_run.model_id
                if eval_run and eval_run.model_id != MULTI_MODEL_RUN_LABEL
                else None
            ),
            # Look up per-row by judge_run_id. The lookup dict is now
            # {judge_run_id: judge_model_id}, sourced from evaluation_judge_runs
            # directly (see build_judge_model_lookup below). Previous impl keyed
            # on (evaluation_id, config_id) and collapsed multi-judge configs.
            "judge_model": (
                judge_model_lookup.get(te.judge_run_id)
                if judge_model_lookup and te.judge_run_id
                else None
            ),
        })
    elif mode == "full":
        d.update({
            "evaluation_id": te.evaluation_id,
            "task_id": te.task_id,
            "generation_id": te.generation_id,
            "updated_at": _isoformat(te.updated_at),
        })
    return d


def serialize_evaluation_run(er, *, mode: str = "data") -> dict:
    d = {
        "id": er.id,
        "model_id": er.model_id,
        "evaluation_type_ids": er.evaluation_type_ids,
        "metrics": er.metrics,
        "status": er.status,
        "samples_evaluated": er.samples_evaluated,
        "created_at": _isoformat(er.created_at),
        "completed_at": _isoformat(er.completed_at),
    }
    if mode == "data":
        d.update({
            "eval_metadata": er.eval_metadata,
            "error_message": er.error_message,
            "has_sample_results": er.has_sample_results,
            "created_by": er.created_by,
        })
    elif mode == "full":
        d.update({
            "project_id": er.project_id,
            "task_id": er.task_id,
            "eval_metadata": er.eval_metadata,
            "error_message": er.error_message,
            "has_sample_results": er.has_sample_results,
            "created_by": er.created_by,
        })
    return d


def build_judge_model_lookup(evaluation_runs, db) -> Dict[str, str]:
    """Build lookup: judge_run_id -> judge_model_id.

    Canonical source is the `evaluation_judge_runs` table (each row carries the
    judge model that produced a given set of TaskEvaluation rows). Previous
    implementation keyed on (evaluation_run_id, config_id) and read
    `eval_metadata.judge_models` or `metric_parameters.judge_model` (singular),
    which silently collapsed multi-judge configs to a single value — any project
    using `metric_parameters.judges` (plural list, the canonical multi-judge
    shape) saw every exported row as `judge_model=None`. Reading directly from
    evaluation_judge_runs guarantees per-row resolution for legacy single-judge,
    same-model k-pass, and multi-judge configs alike.

    Non-LLM-judge metrics (bleu/rouge/etc.) have EvaluationJudgeRun rows with
    `judge_model_id=None` per migration 042/043 backfill, which round-trips to
    the caller as `judge_model=None` — correct degradation.
    """
    from models import EvaluationJudgeRun  # local import to avoid cycles
    eval_ids = [er.id for er in evaluation_runs]
    if not eval_ids:
        return {}
    rows = db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id.in_(eval_ids)
    ).all()
    return {ejr.id: ejr.judge_model_id for ejr in rows}


def build_evaluation_indexes(
    task_evaluations,
) -> Tuple[Dict[str, list], Dict[str, list]]:
    """Build lookup dicts for evaluation nesting.

    Returns (te_by_task, te_by_generation) where:
    - te_by_task: task_id -> list of TaskEvaluation records
    - te_by_generation: generation_id -> list of TaskEvaluation records (only those with generation_id)
    """
    te_by_task: Dict[str, list] = {}
    te_by_generation: Dict[str, list] = {}
    for te in task_evaluations:
        te_by_task.setdefault(te.task_id, []).append(te)
        if te.generation_id != None:  # noqa: E711
            te_by_generation.setdefault(te.generation_id, []).append(te)
    return te_by_task, te_by_generation


def serialize_korrektur_comment(comment) -> dict:
    """Full export shape for KorrekturComment — used by both export sites."""
    return {
        "id": comment.id,
        "project_id": comment.project_id,
        "task_id": comment.task_id,
        "target_type": comment.target_type,
        "target_id": comment.target_id,
        "parent_id": comment.parent_id,
        "text": comment.text,
        "highlight_start": comment.highlight_start,
        "highlight_end": comment.highlight_end,
        "highlight_text": comment.highlight_text,
        "highlight_label": comment.highlight_label,
        "highlight_field": comment.highlight_field,
        "is_resolved": comment.is_resolved,
        "resolved_at": _isoformat(comment.resolved_at),
        "resolved_by": comment.resolved_by,
        "edited_at": _isoformat(comment.edited_at),
        "created_by": comment.created_by,
        "created_at": _isoformat(comment.created_at),
        "updated_at": _isoformat(comment.updated_at),
    }


def serialize_grading_feedback(fb) -> dict:
    """Full export shape for GradingFeedback — used by all three export sites.

    ``context`` travels verbatim. It is a provenance snapshot of what the solver
    saw (metric keys, judge/grader ids, the ids of the rated task_evaluation
    rows); those inner ids belong to the SOURCE deployment and are deliberately
    not remapped on import — they document the original grading, they are never
    joined on (the same treatment a korrektur comment targeting an evaluation
    row gets).
    """
    return {
        "id": fb.id,
        "project_id": fb.project_id,
        "task_id": fb.task_id,
        "annotation_id": fb.annotation_id,
        "user_id": fb.user_id,
        "grading_source": fb.grading_source,
        "evaluation_run_id": fb.evaluation_run_id,
        "judge_model_id": fb.judge_model_id,
        "grade_points": fb.grade_points,
        "passed": fb.passed,
        "rating": fb.rating,
        "comment": fb.comment,
        "context": fb.context,
        "created_at": _isoformat(fb.created_at),
        "updated_at": _isoformat(fb.updated_at),
    }


def serialize_human_evaluation_data(db, project_id: str, task_ids: List[str]) -> Dict[str, list]:
    """Bundle of human-evaluation tables for a project.

    Returns dict with keys: human_evaluation_configs, human_evaluation_sessions,
    human_evaluation_results, preference_rankings, likert_scale_evaluations.

    Used by the export stream's data path and
    `stream_comprehensive_project_data_json` (clone path).
    """
    from models import (
        HumanEvaluationConfig,
        HumanEvaluationResult,
        HumanEvaluationSession,
        LikertScaleEvaluation,
        PreferenceRanking,
    )

    configs_data: List[dict] = []
    if task_ids:
        configs = (
            db.query(HumanEvaluationConfig)
            .filter(HumanEvaluationConfig.task_id.in_(task_ids))
            .all()
        )
        for c in configs:
            configs_data.append({
                "id": c.id,
                "task_id": c.task_id,
                "evaluation_project_id": c.evaluation_project_id,
                "evaluator_count": c.evaluator_count,
                "randomization_seed": c.randomization_seed,
                "blinding_enabled": c.blinding_enabled,
                "include_human_responses": c.include_human_responses,
                "status": c.status,
                "created_at": _isoformat(c.created_at),
                "updated_at": _isoformat(c.updated_at),
            })

    sessions = (
        db.query(HumanEvaluationSession)
        .filter(HumanEvaluationSession.project_id == project_id)
        .all()
    )
    sessions_data = [{
        "id": s.id,
        "project_id": s.project_id,
        "evaluator_id": s.evaluator_id,
        "session_type": s.session_type,
        "items_evaluated": s.items_evaluated,
        "total_items": s.total_items,
        "status": s.status,
        "session_config": s.session_config,
        "created_at": _isoformat(s.created_at),
        "updated_at": _isoformat(s.updated_at),
        "completed_at": _isoformat(s.completed_at),
    } for s in sessions]

    config_ids = [c["id"] for c in configs_data]
    results_data: List[dict] = []
    if config_ids:
        results = (
            db.query(HumanEvaluationResult)
            .filter(HumanEvaluationResult.config_id.in_(config_ids))
            .all()
        )
        for r in results:
            results_data.append({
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
                "created_at": _isoformat(r.created_at),
            })

    session_ids = [s["id"] for s in sessions_data]
    rankings_data: List[dict] = []
    likert_data: List[dict] = []
    if session_ids:
        rankings = (
            db.query(PreferenceRanking)
            .filter(PreferenceRanking.session_id.in_(session_ids))
            .all()
        )
        for r in rankings:
            rankings_data.append({
                "id": r.id,
                "session_id": r.session_id,
                "task_id": r.task_id,
                "response_a_id": r.response_a_id,
                "response_b_id": r.response_b_id,
                "winner": r.winner,
                "confidence": r.confidence,
                "reasoning": r.reasoning,
                "time_spent_seconds": r.time_spent_seconds,
                "created_at": _isoformat(r.created_at),
            })

        likerts = (
            db.query(LikertScaleEvaluation)
            .filter(LikertScaleEvaluation.session_id.in_(session_ids))
            .all()
        )
        for l in likerts:  # noqa: E741
            likert_data.append({
                "id": l.id,
                "session_id": l.session_id,
                "task_id": l.task_id,
                "response_id": l.response_id,
                "dimension": l.dimension,
                "rating": l.rating,
                "comment": l.comment,
                "time_spent_seconds": l.time_spent_seconds,
                "created_at": _isoformat(l.created_at),
            })

    return {
        "human_evaluation_configs": configs_data,
        "human_evaluation_sessions": sessions_data,
        "human_evaluation_results": results_data,
        "preference_rankings": rankings_data,
        "likert_scale_evaluations": likert_data,
    }
