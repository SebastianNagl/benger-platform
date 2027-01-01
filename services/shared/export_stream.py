"""Shared streaming helpers for project JSON exports.

Used by both `GET /api/projects/{project_id}/export?format=json` and
`POST /api/projects/{project_id}/tasks/bulk-export?format=json`. Past
revisions of the GET handler loaded the entire project (tasks, annotations,
generations, task_evaluations, korrektur_comments, human-eval blocks) into
one nested Python dict and then `json.dumps(..., indent=2)`-ed it — that
peaked at ~3x the row-set's RAM and OOMKilled the API pod on 2026-05-31
when the Benchathon project (~8k task_evaluations / 400 MB of JSON) was
exported.

The generators below stream the same JSON tree out chunk-by-chunk. Peak
memory is bounded by one task batch regardless of project size, and
`iter_bounded_batches` caps a batch by tasks, evaluations and payload bytes so
one batch stays small however heavy the tasks are. Within that,
`yield_per` bounds how many rows the DBAPI cursor buffers, and an explicit
`Session.expunge` of each batch's ORM rows keeps the Session identity map
from growing. The expunge is the load-bearing half — `yield_per` alone does
NOT release rows: every Task / Annotation / Generation / TaskEvaluation
object stays strongly referenced by the identity map for the life of the
Session, so without detaching them peak memory scales with the whole
project, not BATCH_SIZE. That gap OOMKilled the API pod again on the
581-task ZJS export (2026-05-31) even though this path "already streamed".

The existing POST /tasks/bulk-export uses the same `build_batch_objs`
helper (commits 7c61a79, 0ae2be0); this module extracts it so the
single-project GET can share the row-fetching, batching, detaching, and
JSON-splicing logic without duplication.
"""
from __future__ import annotations

import csv
import io
import json
import operator
import uuid
from datetime import datetime
from functools import reduce
from itertools import chain
from typing import Any, Callable, Iterable, Iterator, List, Optional

from sqlalchemy import JSON, String, select
from sqlalchemy.orm import Session, undefer

import content_blobs
import current_scores
import evaluation_methods
from grading_basis import ORIGIN_BATCH
from models import (
    GRADING_REVIEW_PERSON_FIELDS,
    EvaluationJudgeRun,
    EvaluationRun,
    EvaluationRunMetric,
    Generation,
    GradingReviewEvent,
    HumanEvaluationConfig,
    HumanEvaluationResult,
    HumanEvaluationSession,
    LikertScaleEvaluation,
    PreferenceRanking,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import (
    Annotation,
    GradingFeedback,
    KorrekturComment,
    Project,
    ProjectOrganization,
    QuestionnaireResponse,
    Task,
    TaskAssignment,
    TaskRubric,
    TaskRubricGraph,
    TaskRubricReviewEvent,
)
from label_config_repeater import control_targets, expand_repeaters, repeater_blocks

# serializers relocated to /shared alongside this module (issue #158) so the
# worker can import it; /shared is first on sys.path in both containers.
from serializers import (
    CALL_TELEMETRY_FIELDS,
    build_evaluation_indexes,
    build_judge_model_lookup,
    serialize_annotation,
    serialize_evaluation_run,
    serialize_generation,
    serialize_grading_feedback,
    serialize_grading_review_event,
    serialize_human_evaluation_data,
    serialize_korrektur_comment,
    serialize_task,
    serialize_task_evaluation,
    serialize_task_rubric,
    serialize_task_rubric_graph,
    serialize_task_rubric_review_event,
)
from sqlalchemy import func as sa_func
from task_rubric_summaries import model_names_sync as rubric_model_names
from task_rubric_summaries import summaries as task_rubric_summaries

# Shared, behavior-preserving extract of the row->dict serializers, batch
# helpers, and query builders this module previously duplicated inline (and
# across its two comprehensive generators). See stream_io/__init__.py for why
# the package is named stream_io and not io.
from stream_io.batch_utils import drain_expunge, fetch_batch_children
from stream_io.query_builders import (
    build_eval_run_ids,
    build_gen_counts,
    build_task_id_subquery,
)
from stream_io.serialization import (
    build_project_export_data,
    empty_export_stats,
    serialize_evaluation_judge_run_row,
    serialize_evaluation_metric_row,
    serialize_human_evaluation_config_row,
    serialize_human_evaluation_result_row,
    serialize_human_evaluation_session_row,
    serialize_likert_scale_evaluation_row,
    serialize_preference_ranking_row,
    serialize_project_questionnaires,
    serialize_questionnaire_response_row,
    serialize_response_generation_row,
    serialize_task_assignment_row,
    serialize_user_rows,
)

BATCH_SIZE = 50

#: ``format_version`` of the full project exports (comprehensive JSON and
#: NDJSON). 1.1.0 added the sheets' solution graph revisions
#: (``task_rubric_graphs``) and each sheet's ``graph_revision_id``; a 1.0.0
#: export carries neither. The importers read every 1.x version.
EXPORT_FORMAT_VERSION = "1.1.0"

#: Rows per cursor batch of ``task_rubric_graphs``: a graph document may be
#: up to ``task_rubric_graphs.MAX_DOCUMENT_BYTES`` (2 MB), so a smaller batch
#: than ``BATCH_SIZE`` keeps one batch's documents small.
GRAPH_BATCH_SIZE = 10

# Cap a batch by how many task_evaluations it pulls, not just how many tasks.
# `build_batch_objs` loads a batch's entire task_evaluation set as ORM rows AND
# materializes their serialized dicts at the same time, so peak RAM scales with
# evals-per-batch, not task count. On eval-dense projects (the Benchathon export
# is 15 tasks but ~10.5k task_evaluations — ~700/task — each carrying large
# legal-text metrics JSON) a 50-task batch is a single batch that peaks ~1.7 GB
# and OOMKills the 3Gi API pod mid-stream, severing the download (surfaced to
# the client as TruncatedExportError). Bounding by eval volume keeps the peak
# flat regardless of how evals are distributed across tasks. ~1000 evals/batch
# measured at ~0.5 GB peak; eval-light projects still form full BATCH_SIZE
# batches, preserving the batched-IN-query round-trip savings.
MAX_BATCH_TASK_EVALS = 1000

# Cap a batch by the payload bytes it pulls into memory as well. Counting tasks
# and evaluations missed the generations: a 50-task batch of a project with
# many long generations per task (a dozen models, 100k-char reasoning traces,
# the prompt repeated in case_data and request_record) is hundreds of MB of
# ORM rows plus their serialized dicts, and the POST /tasks/bulk-export of
# such a project OOMKilled both 3Gi API pods (4 workers each) on 2026-12-13.
# With 32 MB one export measured 75-110 MB of peak RSS above the worker's
# baseline on 50-task projects of 4-8.5 MB per task (450-910 MB before), and
# that no longer grows with the project; a single task above the budget forms
# its own batch, so the bound is the budget or the largest task.
MAX_BATCH_PAYLOAD_BYTES = 32 * 1024 * 1024


def _payload_size(model):
    """SQL expression: the payload of one ``model`` row in bytes.

    Text columns count their length and JSON columns their stored size. Both
    read only the value's header, never the detoasted value, so the prepass
    over a project's generations costs milliseconds even when they hold GBs.
    The stored size of a compressed JSON value understates its in-memory
    size; ``MAX_BATCH_TASK_EVALS`` still caps the JSON-heavy evaluation rows.
    Derived from the model's columns so a new column is counted as well. A
    reference to a stored text (content_blobs) counts the text's length, as
    the export serializes it once per row.
    """
    terms = []
    for column in model.__table__.columns:
        if any(fk.column.table.name == content_blobs.TABLE for fk in column.foreign_keys):
            body = (
                select(sa_func.octet_length(content_blobs.blobs.c.body))
                .where(content_blobs.blobs.c.sha256 == column)
                .scalar_subquery()
            )
            terms.append(sa_func.coalesce(body, 0))
        if isinstance(column.type, String):
            terms.append(sa_func.coalesce(sa_func.octet_length(column), 0))
        elif isinstance(column.type, JSON):
            terms.append(sa_func.coalesce(sa_func.pg_column_size(column), 0))
    return reduce(operator.add, terms)


class CurrentMarkers:
    """The currency markers of a project's task evaluations.

    ``current_ids``: the current score of every cell (shared/current_scores.py),
    one per (subject, evaluation config, prediction field, reference field),
    the newest released or never-held row with a result. ``method_current``:
    ``{row id: stands in for}`` of the rows the teacher views show as the
    current score of their method (``evaluation_methods.teacher_current_rows``),
    given the extension's method answer. ``draft_ids``: the waiting draft of
    every cell that has one (a grading waiting for a teacher's release,
    newer than the current row). ``review_status``: ``{row id: release
    state}`` of every row that records one (``released`` or the waiting
    status; rows never held are absent). ``batch_ids``: the plain batch
    rows that are neither current nor a waiting draft
    (``current_scores.is_batch_result``).
    """

    def __init__(
        self,
        current_ids: set,
        method_current: dict,
        draft_ids: Optional[set] = None,
        review_status: Optional[dict] = None,
        batch_ids: Optional[set] = None,
    ):
        self.current_ids = current_ids
        self.method_current = method_current
        self.draft_ids = draft_ids or set()
        self.review_status = review_status or {}
        self.batch_ids = batch_ids or set()


def current_task_evaluation_markers(
    db: Session, project, eval_run_ids, method_answer: Any = None
) -> CurrentMarkers:
    """The :class:`CurrentMarkers` of the task evaluations of ``eval_run_ids``.

    ``method_answer`` is the ``evaluation_method_selection`` hook's answer for
    the project (shared/evaluation_methods.py), which the API resolves and
    hands over because the hook runs there; without it every config is its
    own method. Read from the narrow ``task_evaluation_metric_keys`` mirror,
    so the metrics blobs are not read twice."""
    from models import TaskEvaluationMetricKeys as MK

    if not eval_run_ids:
        return CurrentMarkers(set(), {})
    rows = (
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
        .filter(MK.evaluation_id.in_(eval_run_ids))
        .yield_per(5000)
    )
    configs_lookup = current_scores.configs_by_id(getattr(project, "evaluation_config", None))
    review_status: dict = {}
    batch_row_ids: set = set()

    def _noting_review(source):
        for row in source:
            if row.review_status is not None:
                review_status[current_scores.row_id(row)] = row.review_status
            if row.grading_origin == ORIGIN_BATCH:
                batch_row_ids.add(current_scores.row_id(row))
            yield row

    picks = list(current_scores.pick_cells(_noting_review(rows), configs_lookup).values())
    current = [pick.current for pick in picks if pick.current is not None]
    selection = evaluation_methods.build_method_selection(
        evaluation_methods.project_configs(project), method_answer
    )
    submitter_of: dict = {}
    if selection.official_by_user:
        annotation_ids = list({r.annotation_id for r in current if r.annotation_id})
        for start in range(0, len(annotation_ids), 5000):
            chunk = annotation_ids[start:start + 5000]
            submitter_of.update(
                db.query(Annotation.id, Annotation.completed_by).filter(Annotation.id.in_(chunk))
            )
    current_ids = {current_scores.row_id(r) for r in current}
    draft_ids = {current_scores.row_id(pick.draft) for pick in picks if pick.draft is not None}
    return CurrentMarkers(
        current_ids,
        evaluation_methods.teacher_current_rows(selection, current, submitter_of, configs_lookup),
        draft_ids,
        review_status,
        batch_row_ids - current_ids - draft_ids,
    )


def _with_current_marker(row: dict, markers: CurrentMarkers) -> dict:
    """``row`` with ``is_current``: True for the current score of its cell,
    False for a superseded (history) row or a draft; ``is_method_current``:
    True for the score the teacher views show for its method and subject;
    ``stands_in_for_config_id``: the official config whose missing score this
    row replaces (else None); ``review_status``: the row's release state
    (None for a row never held, ``released``, else the waiting status);
    ``is_waiting_draft``: True for the draft of its cell that waits for a
    teacher's release (shown next to the current score, never instead of
    it); ``is_batch_result``: True for a plain batch row that is not the
    student's grade (``current_scores.is_batch_result``, core 2.101).
    Additive: the importer ignores the keys and recomputes currency from the
    rows themselves (``grading_origin`` travels with the row)."""
    key = str(row["id"]) if row.get("id") is not None else None
    row["is_current"] = key in markers.current_ids
    row["is_method_current"] = key in markers.method_current
    row["stands_in_for_config_id"] = markers.method_current.get(key)
    row["review_status"] = markers.review_status.get(key)
    row["is_waiting_draft"] = key in markers.draft_ids
    row["is_batch_result"] = key in markers.batch_ids
    return row


def variant_design_docs(db: Session, project_id: str, *, subset: bool = False) -> list:
    """The project's variant designs as export documents (key order).

    A subset export (``task_ids``) is not the frozen experiment, so its
    designs travel as drafts: the importer could never freeze them again.
    """
    from project_models import VariantDesign
    from variant_design_guard import export_document

    docs = [
        export_document(row)
        for row in db.query(VariantDesign)
        .filter(VariantDesign.project_id == project_id)
        .order_by(VariantDesign.key)
    ]
    if subset:
        for doc in docs:
            doc.update(status="draft", content_hash=None, frozen_at=None)
    return docs


def _tasks_in_order(db: Session, project_id: str):
    """A project's tasks in task-number order. The importer numbers tasks in
    file order, so an export in heap order would renumber them on every
    round trip ("task #3" would name another task in the copy)."""
    return (
        db.query(Task)
        .filter(Task.project_id == project_id)
        .order_by(Task.inner_id.asc(), Task.created_at.asc(), Task.id.asc())
    )


def _review_events_query(db: Session, project_id: str):
    """The project's ``task_rubric_review_events`` in log order."""
    return (
        db.query(TaskRubricReviewEvent)
        .filter(TaskRubricReviewEvent.project_id == project_id)
        .order_by(TaskRubricReviewEvent.created_at, TaskRubricReviewEvent.id)
    )


def _rubric_graphs_query(db: Session, project_id: str):
    """The project's ``task_rubric_graphs`` rows in the order they were
    written, so each sheet's revisions come in version order (the importer
    inserts them in file order and the database takes the last one as the
    sheet's current graph). The rows of every sheet travel, the sheets an
    edit of a graded sheet replaced included: a sheet's history is the
    history of its lineage (``generation_metadata.cloned_from``)."""
    return (
        db.query(TaskRubricGraph)
        .filter(TaskRubricGraph.project_id == project_id)
        .order_by(TaskRubricGraph.id)
    )


def _has_rubric_graphs(db: Session, project_id: str) -> bool:
    """Whether the project has ``task_rubric_graphs`` rows (reads no
    document)."""
    return (
        db.query(TaskRubricGraph.id)
        .filter(TaskRubricGraph.project_id == project_id)
        .first()
        is not None
    )


_GRADING_REVIEW_PERSON_COLUMNS = tuple(
    getattr(GradingReviewEvent, field)
    for field in ("actor_id", *GRADING_REVIEW_PERSON_FIELDS)
)


def _grading_review_event_people(review_event) -> set:
    """The user ids a ``grading_review_events`` row names (its columns; the
    JSON holds none)."""
    return {
        uid
        for uid in (
            review_event.actor_id,
            *(getattr(review_event, f) for f in GRADING_REVIEW_PERSON_FIELDS),
        )
        if uid
    }


def _grading_review_events_query(db: Session, project_id: str):
    """The project's ``grading_review_events`` in history order."""
    return (
        db.query(GradingReviewEvent)
        .filter(GradingReviewEvent.project_id == project_id)
        .order_by(GradingReviewEvent.created_at, GradingReviewEvent.id)
    )


def iter_bounded_batches(
    db: Session,
    task_q,
    eval_run_ids,
) -> Iterator[list]:
    """Yield task batches bounded by BATCH_SIZE tasks, MAX_BATCH_TASK_EVALS
    task_evaluations and MAX_BATCH_PAYLOAD_BYTES of payload.

    Cheap GROUP BY prepasses size each task before any heavy row is read:
    its evaluation count (over the same ``evaluation_id IN (...)`` filter
    ``build_batch_objs`` applies) and the payload of everything
    ``build_batch_objs`` loads for it (the task row, its annotations,
    generations and those evaluations). Tasks are then accumulated until a
    cap would be exceeded. A single task already over a cap still gets its own
    batch so the stream always makes progress. Batching never changes the
    output, only how many tasks are in memory at once.
    """
    eval_counts: dict = {}
    payload: dict = {}

    def _add_payload(rows):
        for tid, size in rows:
            payload[tid] = payload.get(tid, 0) + int(size or 0)

    _add_payload(task_q.with_entities(Task.id, _payload_size(Task)).order_by(None))
    task_ids = task_q.with_entities(Task.id).order_by(None).subquery()
    for model in (Annotation, Generation):
        _add_payload(
            db.query(model.task_id, sa_func.sum(_payload_size(model)))
            .filter(model.task_id.in_(select(task_ids.c.id)))
            .group_by(model.task_id)
        )
    if eval_run_ids:
        for tid, n, size in (
            db.query(
                TaskEvaluation.task_id,
                sa_func.count(TaskEvaluation.id),
                sa_func.sum(_payload_size(TaskEvaluation)),
            )
            .filter(TaskEvaluation.evaluation_id.in_(eval_run_ids))
            .group_by(TaskEvaluation.task_id)
        ):
            eval_counts[tid] = n
            payload[tid] = payload.get(tid, 0) + int(size or 0)

    batch: list = []
    batch_evals = 0
    batch_bytes = 0
    for task in task_q.yield_per(BATCH_SIZE):
        t_evals = eval_counts.get(task.id, 0)
        t_bytes = payload.get(task.id, 0)
        if batch and (
            len(batch) >= BATCH_SIZE
            or batch_evals + t_evals > MAX_BATCH_TASK_EVALS
            or batch_bytes + t_bytes > MAX_BATCH_PAYLOAD_BYTES
        ):
            yield batch
            batch = []
            batch_evals = 0
            batch_bytes = 0
        batch.append(task)
        batch_evals += t_evals
        batch_bytes += t_bytes
    if batch:
        yield batch


def build_batch_objs(
    db: Session,
    batch: list,
    eval_run_by_id: dict,
    judge_model_lookup: dict,
) -> list[dict]:
    """Build per-task export dicts for a batch with 4 batched IN-queries
    (annotations, questionnaire responses, generations, task_evaluations)
    instead of 4 queries per task. For a 581-task project this collapses
    ~2,300 round-trips to ~48.
    """
    if not batch:
        return []
    batch_ids = [t.id for t in batch]

    (
        anns_all, qrs_all, gens_all, te_all,
        anns_by_task, qr_by_annotation, gens_by_task,
    ) = fetch_batch_children(
        db, batch_ids, list(eval_run_by_id.keys()) if eval_run_by_id else []
    )
    te_by_task_id, te_by_gen_id = build_evaluation_indexes(te_all)
    # The prompt structure of each generation's job (one batched IN-query),
    # so the task-level import can regroup the rows by model and structure.
    parent_ids = {g.generation_id for g in gens_all if g.generation_id}
    structure_key_by_parent = (
        dict(
            db.query(ResponseGeneration.id, ResponseGeneration.structure_key)
            .filter(ResponseGeneration.id.in_(parent_ids))
            .all()
        )
        if parent_ids
        else {}
    )

    # Per-task Bewertungsbogen rows (one extra batched IN-query; kept out of
    # fetch_batch_children so its 7-tuple contract stays untouched).
    rubrics_all = (
        db.query(TaskRubric)
        .filter(TaskRubric.task_id.in_(batch_ids))
        .order_by(TaskRubric.created_at)
        .all()
    )
    rubrics_by_task: dict = {}
    for rubric in rubrics_all:
        rubrics_by_task.setdefault(rubric.task_id, []).append(rubric)
    # The edit and check log of those sheets (one more batched IN-query).
    review_events_all = (
        db.query(TaskRubricReviewEvent)
        .filter(TaskRubricReviewEvent.task_id.in_(batch_ids))
        .order_by(TaskRubricReviewEvent.created_at, TaskRubricReviewEvent.id)
        .all()
    )
    review_events_by_task: dict = {}
    for review_event in review_events_all:
        review_events_by_task.setdefault(review_event.task_id, []).append(review_event)

    out = []
    for task in batch:
        task_data = serialize_task(task, mode="data")
        task_data["annotations"] = [
            serialize_annotation(
                ann, mode="data", questionnaire_response=qr_by_annotation.get(ann.id)
            )
            for ann in anns_by_task.get(task.id, [])
        ]
        task_data["generations"] = []
        for gen in gens_by_task.get(task.id, []):
            gen_evals = te_by_gen_id.get(gen.id, [])
            eval_dicts = [
                serialize_task_evaluation(
                    te, mode="data",
                    eval_run=eval_run_by_id.get(te.evaluation_id),
                    judge_model_lookup=judge_model_lookup,
                    generation=gen,
                )
                for te in gen_evals
            ]
            task_data["generations"].append(
                serialize_generation(
                    gen,
                    mode="data",
                    evaluations=eval_dicts,
                    structure_key=structure_key_by_parent.get(gen.generation_id),
                )
            )

        task_data["evaluations"] = []
        for te in te_by_task_id.get(task.id, []):
            if te.generation_id is not None:
                continue
            task_data["evaluations"].append(
                serialize_task_evaluation(
                    te, mode="data",
                    eval_run=eval_run_by_id.get(te.evaluation_id),
                    judge_model_lookup=judge_model_lookup,
                )
            )

        # Only emit the key when rubrics exist — keeps exports byte-stable
        # for the (vast) majority of projects without Bewertungsbogen rows.
        rubric_rows = rubrics_by_task.get(task.id, [])
        if rubric_rows:
            task_data["rubrics"] = [serialize_task_rubric(r) for r in rubric_rows]
        # Same rule for the log: the key only appears when rows exist.
        review_rows = review_events_by_task.get(task.id, [])
        if review_rows:
            task_data["rubric_review_events"] = [
                serialize_task_rubric_review_event(e) for e in review_rows
            ]
        out.append(task_data)

    # Detach every ORM row this batch pulled in so the Session identity map
    # doesn't grow across batches — `out` holds only plain dicts now, so the
    # rows are dead weight. Without this, peak RAM scales with the whole
    # project (the TaskEvaluation rows carry large legal-text metrics JSON)
    # rather than BATCH_SIZE, which OOMKilled the API pod on large exports.
    # The caller's eval_run / judge_model_lookup objects are intentionally
    # left attached — they're reused on every batch.
    for obj in chain(
        batch, anns_all, qrs_all, gens_all, te_all, rubrics_all, review_events_all
    ):
        db.expunge(obj)
    return out


def stream_export_json(
    db: Session,
    project_id: str,
    task_ids: Optional[Iterable[str]],
    header_fields: dict,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Iterator[str]:
    """Yield a complete JSON export as string chunks.

    `header_fields` becomes the top-level keys preceding the streamed
    blocks. The bulk-export endpoint passes a flat
    {project_id, project_title, exported_at} dict; the single-project GET
    passes the richer {"project": {...metadata...}} shape its existing
    consumers expect — both round-trip because we splice via string
    surgery (`json.dumps(header)[:-1]` drops the closing `}` so we can
    append more keys).

    Passing `task_ids=None` exports every task in the project; otherwise
    only the specified subset is included. The eval_runs / korrektur
    blocks are always project-wide; human-eval is filtered to the same
    task set we end up streaming.

    `progress_cb`, when supplied, is called once per streamed task batch with
    `(tasks_streamed_so_far, total_tasks)` so the async worker can persist
    incremental progress. It is best-effort: any exception it raises is
    swallowed so a progress hiccup can never sever the export stream. The
    tasks block dominates the export, so task count is a faithful progress
    signal; the trailing korrektur/human-eval blocks finish near 100%.
    """
    eval_runs = db.query(EvaluationRun).filter(
        EvaluationRun.project_id == project_id
    ).all()
    eval_run_by_id = {er.id: er for er in eval_runs}
    judge_model_lookup = build_judge_model_lookup(eval_runs, db)

    header = dict(header_fields)
    header["evaluation_runs"] = [
        serialize_evaluation_run(er, mode="data") for er in eval_runs
    ]
    # Variant designs (CORE 2.59): only when the project has any, so other
    # exports keep their exact shape. The tasks carry their meta.benger_variant.
    designs = variant_design_docs(db, project_id, subset=task_ids is not None)
    if designs:
        header["variant_designs"] = designs
    yield json.dumps(header)[:-1] + ', "tasks": ['

    first = True
    task_q = _tasks_in_order(db, project_id)
    if task_ids is not None:
        task_q = task_q.filter(Task.id.in_(list(task_ids)))

    # Only pay for the count when a caller actually wants progress. `.count()`
    # issues its own statement and is fully drained before the streaming
    # cursor opens, so it doesn't disturb the `yield_per` iteration below.
    total_tasks = task_q.count() if progress_cb is not None else 0

    streamed_task_ids: list = []
    eval_run_ids = list(eval_run_by_id.keys())
    for batch in iter_bounded_batches(db, task_q, eval_run_ids):
        streamed_task_ids.extend(t.id for t in batch)
        for obj in build_batch_objs(db, batch, eval_run_by_id, judge_model_lookup):
            yield ("" if first else ",") + json.dumps(obj)
            first = False
        if progress_cb is not None:
            try:
                progress_cb(len(streamed_task_ids), total_tasks)
            except Exception:
                # Progress is best-effort; never let it break the export.
                pass

    yield "], "

    human_eval = serialize_human_evaluation_data(db, project_id, streamed_task_ids) or {}
    items = list(human_eval.items())
    for idx, (k, v) in enumerate(items):
        yield json.dumps(k) + ":" + json.dumps(v)
        if idx < len(items) - 1:
            yield ","
    if items:
        yield ","

    yield '"korrektur_comments": ['
    first = True
    kc_q = db.query(KorrekturComment).filter(KorrekturComment.project_id == project_id)
    for kc in kc_q.yield_per(100):
        yield ("" if first else ",") + json.dumps(serialize_korrektur_comment(kc))
        first = False
        db.expunge(kc)

    yield '], "grading_feedback": ['
    first = True
    gf_q = db.query(GradingFeedback).filter(GradingFeedback.project_id == project_id)
    for fb in gf_q.yield_per(100):
        yield ("" if first else ",") + json.dumps(serialize_grading_feedback(fb))
        first = False
        db.expunge(fb)
    # `export_complete` is a completeness sentinel, not data. A multi-GB export
    # that gets cut mid-stream by a proxy/connection drop can be saved by the
    # browser as a "successful" but truncated file whose tail (a task object's
    # `"evaluations": []}`) is indistinguishable from a clean end (`]}`). The
    # download client only treats a file as complete when this trailing marker
    # is present, so a severed stream is surfaced as an error instead of a
    # silently-corrupt download. Keep it the LAST thing emitted.
    yield '], "export_complete": true}'


# Per-row column layout used by GET /{project_id}/export?format=csv|tsv.
# Each task fans out to max(annotations, generations, evaluations, 1) rows,
# matching the legacy in-memory CSV builder's shape so existing test
# assertions (`task_id`, `annotation_id`, `generation_id` in header) and any
# downstream parsers keep working.
EXPORT_FLAT_CSV_COLUMNS: list[str] = [
    "task_id",
    "task_data",
    "annotation_id",
    "annotation_result",
    "annotation_completed_by",
    "annotation_created_at",
    "questionnaire_response",
    "generation_id",
    "generation_model",
    "generation_content",
    "generation_created_at",
    "evaluation_field",
    "evaluation_metrics",
    "evaluation_passed",
    # Every grading sheet of the task that is not archived, as JSON
    # (``task_rubric_summaries.summaries``): ``task_data`` carries only the
    # active one, mirrored into ``bewertungsbogen``.
    "task_rubrics",
    # The task's name (empty when it has none). Appended last so the earlier
    # columns keep their positions.
    "task_title",
]


def stream_export_flat_csv(
    db: Session,
    project_id: str,
    delimiter: str,
) -> Iterator[str]:
    """Yield a flat per-row CSV/TSV export as string chunks.

    Mirrors the legacy `GET /{project_id}/export?format=csv|tsv` shape:
    one header row, then max(N_anns, N_gens, N_evals, 1) rows per task,
    columns lined up positionally so each row carries at most one of each
    sub-entity. Uses the same batched IN-queries and bounded batching
    (`iter_bounded_batches`) as the JSON stream so peak memory stays
    bounded regardless of project size, eval density or generation volume.
    """
    eval_runs = db.query(EvaluationRun).filter(
        EvaluationRun.project_id == project_id
    ).all()
    eval_run_by_id = {er.id: er for er in eval_runs}
    judge_model_lookup = build_judge_model_lookup(eval_runs, db)

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(EXPORT_FLAT_CSV_COLUMNS)
    yield buf.getvalue()
    buf.seek(0); buf.truncate()

    def _emit_rows(task_obj: dict, model_names: dict) -> str:
        anns = task_obj.get("annotations") or []
        gens = task_obj.get("generations") or []
        evals = task_obj.get("evaluations") or []
        sheets = task_rubric_summaries(task_obj.get("rubrics") or [], model_names)
        sheets_cell = json.dumps(sheets) if sheets else ""
        max_items = max(len(anns), len(gens), len(evals), 1)
        for i in range(max_items):
            ann = anns[i] if i < len(anns) else None
            gen = gens[i] if i < len(gens) else None
            ev = evals[i] if i < len(evals) else None
            writer.writerow([
                task_obj["id"],
                json.dumps(task_obj.get("data")),
                ann["id"] if ann else "",
                json.dumps(ann["result"]) if ann else "",
                ann["completed_by"] if ann else "",
                ann["created_at"] if ann else "",
                (
                    json.dumps(ann["questionnaire_response"])
                    if ann and ann.get("questionnaire_response")
                    else ""
                ),
                gen["id"] if gen else "",
                gen.get("model_id") if gen else "",
                gen.get("response_content") if gen else "",
                gen.get("created_at") if gen else "",
                ev["field_name"] if ev else "",
                json.dumps(ev["metrics"]) if ev else "",
                ev["passed"] if ev else "",
                sheets_cell,
                task_obj.get("title") or "",
            ])
        chunk = buf.getvalue()
        buf.seek(0); buf.truncate()
        return chunk

    task_q = _tasks_in_order(db, project_id)
    eval_run_ids = list(eval_run_by_id.keys())
    for batch in iter_bounded_batches(db, task_q, eval_run_ids):
        objs = build_batch_objs(db, batch, eval_run_by_id, judge_model_lookup)
        model_names = rubric_model_names(
            db,
            (sheet.get("generator_model_id") for obj in objs for sheet in obj.get("rubrics") or []),
        )
        for obj in objs:
            yield _emit_rows(obj, model_names)


# Issue #964: span annotation format conversion for the Label Studio export.
# Lives here (not in the API router) because the export worker runs
# stream_export_label_studio and has no routers package.
def convert_to_label_studio_format(
    results: list[dict[str, Any]],
    targets: Optional[tuple] = None,
) -> list[dict[str, Any]]:
    """
    Convert BenGER annotation format to Label Studio format for export.
    Flattens span annotations: one result with spans array -> multiple results.

    ``targets`` is ``label_config_repeater.control_targets`` of the task's
    (expanded) label config. With it, a result whose ``to_name`` is missing
    or names no object of the config gets its control's ``toName``: Label
    Studio attaches a result to its object through ``to_name`` and does not
    render one without a valid target. The stored results are not changed.

    BenGER format:
    {"from_name": "label", "type": "labels", "value": {"spans": [...]}}

    Label Studio format:
    [{"id": "span-1", "from_name": "label", "type": "labels", "value": {"start": 0, "end": 10, ...}}]
    """
    if not results or not isinstance(results, list):
        return results

    output = []
    for result in results:
        # Handle span/labels type with nested spans array
        if result.get("type") == "labels" and isinstance(result.get("value"), dict):
            spans = result["value"].get("spans", [])
            if spans and isinstance(spans, list):
                # Flatten: create one result per span
                for span in spans:
                    output.append(
                        {
                            "id": span.get("id", str(uuid.uuid4())),
                            "from_name": result.get("from_name"),
                            "to_name": result.get("to_name"),
                            "type": "labels",
                            "value": {
                                "start": span.get("start"),
                                "end": span.get("end"),
                                "text": span.get("text", ""),
                                "labels": span.get("labels", []),
                            },
                        }
                    )
            else:
                # No spans array, pass through as-is
                output.append(result)
        else:
            # Non-span annotations pass through unchanged
            output.append(result)

    if targets:
        control_to, object_names = targets
        fixed = []
        for item in output:
            target = control_to.get(item.get("from_name")) if isinstance(item, dict) else None
            if target and item.get("to_name") not in object_names:
                item = {**item, "to_name": target}  # a copy: never touch the stored row
            fixed.append(item)
        output = fixed

    return output


def stream_export_label_studio(
    db: Session,
    project_id: str,
) -> Iterator[str]:
    """Yield a Label Studio JSON array as string chunks, one task per element.

    Schema matches what the legacy in-memory branch emitted: Label Studio's
    task object (id, data, annotations[], predictions[], meta, created/updated,
    is_labeled, project) plus BenGER extensions `generations` and
    `evaluations`. Span-typed annotation results go through
    `convert_to_label_studio_format` so the spans round-trip back into
    Label Studio's UI.

    Uses a smaller `LS_BATCH_SIZE` than the JSON/CSV paths because each LS
    batch's IN-query against TaskEvaluation pulls every eval for every task
    in the batch, with no opportunity to filter further (legacy callers
    expect both task-level and gen-level evals on the LS task object). For
    Benchathon-sized projects, a 50-task batch would yank ~40k eval rows in
    one shot and OOMKilled the API pod; 5-task batches keep peak well under
    the container limit.
    """
    LS_BATCH_SIZE = 5

    # Result targets of the project's config. A <Repeater> config has its own
    # indexed control names per task, so its targets are computed per task
    # (cached per item-count shape, the only thing its expansion depends on).
    label_config = (
        db.query(Project.label_config).filter(Project.id == project_id).scalar()
    )
    blocks = repeater_blocks(label_config)
    static_targets = None if blocks else control_targets(label_config)
    targets_by_shape: dict = {}

    def _targets_for(task_data):
        if not blocks:
            return static_targets
        shape = tuple(block.item_count(task_data) for block in blocks)
        if shape not in targets_by_shape:
            targets_by_shape[shape] = control_targets(
                expand_repeaters(label_config, task_data)
            )
        return targets_by_shape[shape]

    eval_runs = db.query(EvaluationRun).filter(
        EvaluationRun.project_id == project_id
    ).all()
    eval_run_by_id = {er.id: er for er in eval_runs}

    yield "["
    first = True

    task_q = _tasks_in_order(db, project_id)
    batch: list = []

    def _build_ls_objs(task_batch: list) -> list[str]:
        if not task_batch:
            return []
        batch_ids = [t.id for t in task_batch]
        (
            anns_all, qrs_all, gens_all, te_all,
            anns_by_task, qr_by_annotation, gens_by_task,
        ) = fetch_batch_children(
            db, batch_ids, list(eval_run_by_id.keys()) if eval_run_by_id else []
        )
        # Legacy LS export emits every task_evaluation (both task- and
        # gen-level) into the task's `evaluations` array; mirror that here.
        te_by_task: dict = {}
        for te in te_all:
            te_by_task.setdefault(te.task_id, []).append(te)

        out: list[str] = []
        for task in task_batch:
            ls_task = {
                "id": task.inner_id or task.id,
                "data": task.data,
                "annotations": [],
                "predictions": [],
                "meta": task.meta or {},
                "created_at": task.created_at.isoformat() if task.created_at else None,
                "updated_at": task.updated_at.isoformat() if task.updated_at else None,
                "is_labeled": task.is_labeled,
                "project": project_id,
            }
            for ann in anns_by_task.get(task.id, []):
                converted_result = convert_to_label_studio_format(
                    ann.result, _targets_for(task.data)
                )
                ls_ann = {
                    "id": ann.id,
                    "completed_by": ann.completed_by,
                    "result": converted_result,
                    "was_cancelled": ann.was_cancelled,
                    "ground_truth": ann.ground_truth,
                    "created_at": ann.created_at.isoformat() if ann.created_at else None,
                    "updated_at": ann.updated_at.isoformat() if ann.updated_at else None,
                    "lead_time": ann.lead_time,
                    "task": task.inner_id or task.id,
                    "project": project_id,
                }
                if ann.draft:
                    ls_ann["draft"] = ann.draft
                if ann.prediction_scores:
                    ls_ann["prediction"] = ann.prediction_scores
                qr = qr_by_annotation.get(ann.id)
                if qr:
                    ls_ann["questionnaire_response"] = {
                        "result": qr.result,
                        "config_hash": qr.config_hash,
                        "created_at": qr.created_at.isoformat() if qr.created_at else None,
                    }
                ls_task["annotations"].append(ls_ann)

            task_gens = gens_by_task.get(task.id, [])
            if task_gens:
                ls_task["generations"] = [
                    {
                        "id": gen.id,
                        "model_id": gen.model_id,
                        "response_content": gen.response_content,
                        "reasoning": gen.reasoning,
                        "case_data": gen.case_data,
                        "created_at": (
                            gen.created_at.isoformat() if gen.created_at else None
                        ),
                        "response_metadata": gen.response_metadata,
                    }
                    for gen in task_gens
                ]
            task_evals_list = te_by_task.get(task.id, [])
            if task_evals_list:
                ls_task["evaluations"] = [
                    {
                        "id": te.id,
                        "evaluation_id": te.evaluation_id,
                        "generation_id": te.generation_id,
                        "field_name": te.field_name,
                        "answer_type": te.answer_type,
                        "ground_truth": te.ground_truth,
                        "prediction": te.prediction,
                        "metrics": te.metrics,
                        "passed": te.passed,
                        "confidence_score": te.confidence_score,
                        "raw_output": te.raw_output,
                        **{f: getattr(te, f) for f in CALL_TELEMETRY_FIELDS},
                        "created_at": (
                            te.created_at.isoformat() if te.created_at else None
                        ),
                    }
                    for te in task_evals_list
                ]
            out.append(json.dumps(ls_task, ensure_ascii=False))

        # Detach this batch's rows — `out` is plain JSON strings now, so the
        # ORM rows would otherwise pile up in the identity map and defeat the
        # small-batch memory bound this exporter relies on.
        for obj in chain(task_batch, anns_all, qrs_all, gens_all, te_all):
            db.expunge(obj)
        return out

    for task in task_q.yield_per(LS_BATCH_SIZE):
        batch.append(task)
        if len(batch) >= LS_BATCH_SIZE:
            for chunk in _build_ls_objs(batch):
                yield ("" if first else ",") + chunk
                first = False
            batch = []
    for chunk in _build_ls_objs(batch):
        yield ("" if first else ",") + chunk
        first = False

    yield "]"


def stream_export_txt(
    db: Session,
    project_id: str,
    project_title: str,
    project_description: Optional[str],
) -> Iterator[str]:
    """Yield the legacy plain-text export summary as string chunks.

    Header carries project metadata and totals; each task contributes a
    short section listing its data dict, annotations (with optional
    questionnaire result), and evaluations. The totals match what
    `.count()` reports, not what the per-batch stream sees — those are
    identical for the project-wide export but kept explicit so the txt
    summary doesn't drift if the helper later gains a task subset.
    """
    eval_runs = db.query(EvaluationRun).filter(
        EvaluationRun.project_id == project_id
    ).all()
    eval_run_by_id = {er.id: er for er in eval_runs}
    judge_model_lookup = build_judge_model_lookup(eval_runs, db)

    task_count = db.query(Task).filter(Task.project_id == project_id).count()
    annotation_count = (
        db.query(Annotation).filter(Annotation.project_id == project_id).count()
    )

    yield f"Project: {project_title}\n"
    yield f"Description: {project_description or 'None'}\n"
    yield f"Total Tasks: {task_count}\n"
    yield f"Total Annotations: {annotation_count}\n"
    yield "-" * 50 + "\n"

    task_q = _tasks_in_order(db, project_id)
    eval_run_ids = list(eval_run_by_id.keys())
    for batch in iter_bounded_batches(db, task_q, eval_run_ids):
        for obj in build_batch_objs(db, batch, eval_run_by_id, judge_model_lookup):
            yield _format_task_txt(obj)


def stream_comprehensive_project_data_json(
    db: Session,
    project_id: str,
    viewer=None,
    method_answer: Any = None,
) -> Iterator[str]:
    """Stream the comprehensive (clone-format) project export as JSON chunks.

    Yields the same JSON shape the old dict-building
    `get_comprehensive_project_data` helper returned (removed in issue #106;
    this generator is the only producer now) — same top-level keys, same
    per-row field structure — but in chunks, so the full clone payload never
    lives in RAM simultaneously. Used by POST /bulk-export-full to keep the
    per-project peak bounded — Benchathon-sized projects (~11k task_evaluations
    in `mode='full'`) would otherwise OOMKill the API pod the moment the
    helper finished building its dict.

    Heavy sections (tasks / annotations / generations / task_evaluations) are
    iterated through `_drain`, which pairs `yield_per` (bounds the cursor
    buffer) with a per-row `Session.expunge` (bounds the identity map). Both
    halves are required: `yield_per` alone keeps every row alive in the
    identity map, so peak RAM would scale with the set, not one row. Small
    sections (configs, sessions, members, etc.) load with `.all()` and
    serialize once — they're tiny in practice. `users` is computed at the end
    from refs collected during the stream, and `statistics` is the running
    counters.

    ``viewer`` is the user the export is for: LMS users whose real names they
    may not see appear by pseudonym, without email (None masks all of them).
    """
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise ValueError(f"Project {project_id!r} not found")

    org_row = (
        db.query(ProjectOrganization.organization_id)
        .filter(ProjectOrganization.project_id == project.id)
        .first()
    )
    project_data = build_project_export_data(
        project, org_row[0] if org_row else None
    )
    project_data["questionnaires"] = serialize_project_questionnaires(db, project.id)

    user_ids: set[str] = set()
    if project.created_by:
        user_ids.add(project.created_by)
    stats: dict[str, int] = empty_export_stats()

    # Per-task generation counts for serialize_task(mode="full", total_generations=...).
    # task_id_subq is a SELECT used inside IN() filters across this function.
    task_id_subq = build_task_id_subquery(project_id)
    gen_counts: dict[str, int] = build_gen_counts(db, task_id_subq)

    def _drain(query, batch_size: int = BATCH_SIZE):
        return drain_expunge(db, query, batch_size)

    yield '{"format_version": ' + json.dumps(EXPORT_FORMAT_VERSION) + ','
    yield '"exported_at": ' + json.dumps(datetime.utcnow().isoformat()) + ','
    yield '"exported_by": ' + json.dumps(project.created_by) + ','
    yield '"project": ' + json.dumps(project_data, ensure_ascii=False) + ','

    # --- variant designs (before their tasks; only when there are any) ---
    designs = variant_design_docs(db, project_id)
    if designs:
        yield '"variant_designs": ' + json.dumps(designs, ensure_ascii=False) + ','

    # --- tasks (heavy) ---
    yield '"tasks": ['
    first = True
    task_q = _tasks_in_order(db, project_id)
    for task in _drain(task_q):
        if task.created_by:
            user_ids.add(task.created_by)
        if task.updated_by:
            user_ids.add(task.updated_by)
        td = serialize_task(
            task, mode="full", total_generations=gen_counts.get(task.id, 0),
        )
        yield ("" if first else ",") + json.dumps(td, ensure_ascii=False)
        first = False
        stats["total_tasks"] += 1
    yield "],"

    # --- task_rubrics (light) ---
    # Until this block the full project export carried no Bewertungsbogen at
    # all: a restored project lost every sheet and every grading kept a
    # dangling `details.rubric_id`. Flat records keyed by task_id, since this
    # format does not nest under tasks.
    yield '"task_rubrics": ['
    first = True
    rubric_q = (
        db.query(TaskRubric)
        .filter(TaskRubric.project_id == project_id)
        .order_by(TaskRubric.created_at)
    )
    for rubric in _drain(rubric_q):
        if rubric.created_by:
            user_ids.add(rubric.created_by)
        if rubric.reviewed_by:
            user_ids.add(rubric.reviewed_by)
        yield ("" if first else ",") + json.dumps(
            {**serialize_task_rubric(rubric), "task_id": rubric.task_id},
            ensure_ascii=False,
        )
        first = False
        stats["total_task_rubrics"] = stats.get("total_task_rubrics", 0) + 1
    yield "],"

    # --- task_rubric_review_events (light) ---
    # The edit and check log of the sheets above, after them (the importer
    # remaps rubric_id through their mapping). The key only appears when the
    # project has rows, so exports of every other project stay byte-stable.
    review_q = _review_events_query(db, project_id)
    if review_q.first() is not None:
        yield '"task_rubric_review_events": ['
        first = True
        for review_event in _drain(review_q):
            if review_event.actor_id:
                user_ids.add(review_event.actor_id)
            yield ("" if first else ",") + json.dumps(
                serialize_task_rubric_review_event(review_event), ensure_ascii=False
            )
            first = False
            stats["total_task_rubric_review_events"] = (
                stats.get("total_task_rubric_review_events", 0) + 1
            )
        yield "],"

    # --- task_rubric_graphs (medium: a graph document per row) ---
    # The solution graph revisions of the sheets above, after them (the
    # importer remaps rubric_id through their mapping). The key only appears
    # when the project has rows, so exports of every other project stay
    # byte-stable.
    if _has_rubric_graphs(db, project_id):
        yield '"task_rubric_graphs": ['
        first = True
        for graph_row in _drain(_rubric_graphs_query(db, project_id), GRAPH_BATCH_SIZE):
            if graph_row.actor_id:
                user_ids.add(graph_row.actor_id)
            yield ("" if first else ",") + json.dumps(
                serialize_task_rubric_graph(graph_row), ensure_ascii=False
            )
            first = False
            stats["total_task_rubric_graphs"] = stats.get("total_task_rubric_graphs", 0) + 1
        yield "],"

    # --- annotations (heavy) ---
    yield '"annotations": ['
    first = True
    ann_q = db.query(Annotation).filter(Annotation.project_id == project_id)
    for ann in _drain(ann_q):
        if ann.completed_by:
            user_ids.add(ann.completed_by)
        yield ("" if first else ",") + json.dumps(
            serialize_annotation(ann, mode="full"), ensure_ascii=False
        )
        first = False
        stats["total_annotations"] += 1
    yield "],"

    # --- predictions (deprecated table; always empty) ---
    yield '"predictions": [],'

    # --- generations (very heavy: response_content) ---
    yield '"generations": ['
    first = True
    gen_q = (
        db.query(Generation)
        .options(*content_blobs.undefer_texts(Generation))
        .filter(Generation.task_id.in_(task_id_subq))
    )
    for gen in _drain(gen_q):
        yield ("" if first else ",") + json.dumps(
            serialize_generation(gen, mode="full"), ensure_ascii=False
        )
        first = False
        stats["total_generations"] += 1
    yield "],"

    # --- response_generations (medium) ---
    yield '"response_generations": ['
    first = True
    rg_q = (
        db.query(ResponseGeneration)
        .options(undefer(ResponseGeneration.failure_reasoning))
        .filter(ResponseGeneration.task_id.in_(task_id_subq))
    )
    for rg in _drain(rg_q):
        yield ("" if first else ",") + json.dumps(
            serialize_response_generation_row(rg), ensure_ascii=False
        )
        first = False
    yield "],"

    # --- task_assignments (medium; join through Task) ---
    assignments = (
        db.query(TaskAssignment).join(Task).filter(Task.project_id == project_id).all()
    )
    yield '"task_assignments": ['
    first = True
    for a in assignments:
        if a.user_id:
            user_ids.add(a.user_id)
        if a.assigned_by:
            user_ids.add(a.assigned_by)
        yield ("" if first else ",") + json.dumps(
            serialize_task_assignment_row(a), ensure_ascii=False
        )
        first = False
        stats["total_assignments"] += 1
    yield "],"

    # --- evaluations (small: eval_runs themselves) ---
    eval_runs, eval_run_ids = build_eval_run_ids(db, project_id)
    yield '"evaluations": ['
    first = True
    for er in eval_runs:
        yield ("" if first else ",") + json.dumps(
            serialize_evaluation_run(er, mode="full"), ensure_ascii=False
        )
        first = False
        stats["total_evaluations"] += 1
    yield "],"

    # --- evaluation_metrics (medium) ---
    yield '"evaluation_metrics": ['
    first = True
    if eval_run_ids:
        em_q = db.query(EvaluationRunMetric).filter(
            EvaluationRunMetric.evaluation_id.in_(eval_run_ids)
        )
        for m in _drain(em_q):
            yield ("" if first else ",") + json.dumps(
                serialize_evaluation_metric_row(m), ensure_ascii=False
            )
            first = False
            stats["total_evaluation_metrics"] += 1
    yield "],"

    # --- evaluation_judge_runs (small: one per judge model x run_index) ---
    # Must precede task_evaluations: TaskEvaluation.judge_run_id is NOT NULL
    # (migration 043) and FK-references these rows, so the importer needs the
    # old->new judge-run id map built before it inserts task_evaluations.
    yield '"evaluation_judge_runs": ['
    first = True
    if eval_run_ids:
        jr_q = db.query(EvaluationJudgeRun).filter(
            EvaluationJudgeRun.evaluation_id.in_(eval_run_ids)
        )
        for jr in _drain(jr_q):
            yield ("" if first else ",") + json.dumps(
                serialize_evaluation_judge_run_row(jr), ensure_ascii=False
            )
            first = False
            stats["total_evaluation_judge_runs"] += 1
    yield "],"

    # --- task_evaluations (very heavy: thousands of rows) ---
    yield '"task_evaluations": ['
    first = True
    if eval_run_ids:
        # Ordered so two exports of the same project are identical: without
        # it the heap order of the IN-query may differ between runs.
        te_q = (
            db.query(TaskEvaluation)
            .options(*content_blobs.undefer_texts(TaskEvaluation))
            .filter(TaskEvaluation.evaluation_id.in_(eval_run_ids))
            .order_by(TaskEvaluation.id)
        )
        markers = current_task_evaluation_markers(db, project, eval_run_ids, method_answer)
        for te in _drain(te_q):
            yield ("" if first else ",") + json.dumps(
                _with_current_marker(serialize_task_evaluation(te, mode="full"), markers),
                ensure_ascii=False,
            )
            first = False
            stats["total_task_evaluations"] += 1
    yield "],"

    # --- grading_review_events (light) ---
    # The review history of the gradings above, after them (the importer
    # remaps task_evaluation_id through their mapping). The key only appears
    # when the project has rows, so exports of every other project stay
    # byte-stable.
    grading_review_q = _grading_review_events_query(db, project_id)
    if grading_review_q.first() is not None:
        yield '"grading_review_events": ['
        first = True
        for review_event in _drain(grading_review_q):
            user_ids.update(_grading_review_event_people(review_event))
            yield ("" if first else ",") + json.dumps(
                serialize_grading_review_event(review_event), ensure_ascii=False
            )
            first = False
            stats["total_grading_review_events"] = (
                stats.get("total_grading_review_events", 0) + 1
            )
        yield "],"

    # --- human_evaluation_configs (small) ---
    hec_ids: list[str] = []
    yield '"human_evaluation_configs": ['
    first = True
    hec_q = db.query(HumanEvaluationConfig).filter(
        HumanEvaluationConfig.task_id.in_(task_id_subq)
    )
    for c in _drain(hec_q):
        hec_ids.append(c.id)
        yield ("" if first else ",") + json.dumps(
            serialize_human_evaluation_config_row(c), ensure_ascii=False
        )
        first = False
        stats["total_human_evaluation_configs"] += 1
    yield "],"

    # --- human_evaluation_sessions (small) ---
    hes_ids: list[str] = []
    yield '"human_evaluation_sessions": ['
    first = True
    hes_q = db.query(HumanEvaluationSession).filter(
        HumanEvaluationSession.project_id == project_id
    )
    for s in _drain(hes_q):
        hes_ids.append(s.id)
        yield ("" if first else ",") + json.dumps(
            serialize_human_evaluation_session_row(s), ensure_ascii=False
        )
        first = False
        stats["total_human_evaluation_sessions"] += 1
    yield "],"

    # --- human_evaluation_results (medium) ---
    yield '"human_evaluation_results": ['
    first = True
    if hec_ids:
        her_q = db.query(HumanEvaluationResult).filter(
            HumanEvaluationResult.config_id.in_(hec_ids)
        )
        for r in _drain(her_q):
            yield ("" if first else ",") + json.dumps(
                serialize_human_evaluation_result_row(r), ensure_ascii=False
            )
            first = False
            stats["total_human_evaluation_results"] += 1
    yield "],"

    # --- preference_rankings (medium) ---
    yield '"preference_rankings": ['
    first = True
    if hes_ids:
        pr_q = db.query(PreferenceRanking).filter(
            PreferenceRanking.session_id.in_(hes_ids)
        )
        for p in _drain(pr_q):
            yield ("" if first else ",") + json.dumps(
                serialize_preference_ranking_row(p), ensure_ascii=False
            )
            first = False
            stats["total_preference_rankings"] += 1
    yield "],"

    # --- likert_scale_evaluations (medium) ---
    yield '"likert_scale_evaluations": ['
    first = True
    if hes_ids:
        ls_q = db.query(LikertScaleEvaluation).filter(
            LikertScaleEvaluation.session_id.in_(hes_ids)
        )
        for lk in _drain(ls_q):
            yield ("" if first else ",") + json.dumps(
                serialize_likert_scale_evaluation_row(lk), ensure_ascii=False
            )
            first = False
            stats["total_likert_scale_evaluations"] += 1
    yield "],"

    # --- korrektur_comments (medium) ---
    yield '"korrektur_comments": ['
    first = True
    kc_q = db.query(KorrekturComment).filter(KorrekturComment.project_id == project_id)
    for kc in _drain(kc_q):
        yield ("" if first else ",") + json.dumps(
            serialize_korrektur_comment(kc), ensure_ascii=False
        )
        first = False
    yield "],"

    # --- grading_feedback (medium) ---
    # The author id is collected into `user_ids` so the trailing `users` block
    # carries the solver behind every opinion — the comprehensive importer maps
    # authors through that block, and a feedback row whose author is missing
    # from it is dropped rather than re-attributed.
    yield '"grading_feedback": ['
    first = True
    gf_q = db.query(GradingFeedback).filter(GradingFeedback.project_id == project_id)
    for fb in _drain(gf_q):
        if fb.user_id:
            user_ids.add(fb.user_id)
        yield ("" if first else ",") + json.dumps(
            serialize_grading_feedback(fb), ensure_ascii=False
        )
        first = False
        stats["total_grading_feedback"] += 1
    yield "],"

    # --- questionnaire_responses (medium): every moment's answers ---
    yield '"questionnaire_responses": ['
    first = True
    qr_q = db.query(QuestionnaireResponse).filter(
        QuestionnaireResponse.project_id == project_id
    ).order_by(QuestionnaireResponse.created_at, QuestionnaireResponse.id)
    for r in _drain(qr_q):
        if r.user_id:
            user_ids.add(r.user_id)
        yield ("" if first else ",") + json.dumps(
            serialize_questionnaire_response_row(r), ensure_ascii=False
        )
        first = False
        stats["total_questionnaire_responses"] += 1
    yield "],"

    # --- users (computed at end from refs collected during the stream) ---
    yield '"users": ['
    first = True
    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        for row in serialize_user_rows(
            db, users, project_id=project_id, viewer=viewer
        ):
            yield ("" if first else ",") + json.dumps(row, ensure_ascii=False)
            first = False
    yield "],"

    yield '"statistics": ' + json.dumps(stats) + "}"


def stream_export_ndjson(
    db: Session,
    project_id: str,
    viewer=None,
    method_answer: Any = None,
) -> Iterator[str]:
    """Yield an NDJSON typed-record comprehensive export, one JSON object per line.

    Frames the SAME comprehensive data as ``stream_comprehensive_project_data_json``
    but as newline-delimited typed records consumable by ``run_ndjson_import`` in
    a single forward pass: a leading ``{"_type":"meta",...,"project":{...}}``
    record, then flat entity records in FK-dependency order (users → tasks →
    annotations → … → questionnaire_responses), then a trailing
    ``{"_type":"end","statistics":{...},"export_complete":true}`` record. That
    ``end`` record is the structural completeness marker that replaces the legacy
    byte-tail ``export_complete`` sentinel.

    Two deliberate ordering differences from the comprehensive generator make the
    stream single-pass-importable:

    - ``users`` lead the stream (the comprehensive JSON emits them last, computed
      from refs). The importer builds its old→new user map from these records
      before any FK-bearing row arrives, so they must come first. The same user
      set is gathered up front via cheap column-only queries.
    - ``korrektur_comments`` are emitted roots-first, then replies, so a reply's
      ``parent_id`` always remaps against an already-seen parent.

    Per-entity record bodies mirror ``stream_comprehensive_project_data_json``
    exactly (same ``serialize_*`` calls / inline shapes) so the dicts the
    importer's ``_insert_<entity>`` helpers consume are identical whether they
    arrive as a JSON array element (legacy multi-pass) or an NDJSON line. Heavy
    sections stream through ``_drain`` (``yield_per`` + per-row ``expunge``) so
    peak memory stays O(batch) regardless of project size.

    ``viewer`` masks the ``user`` records like the comprehensive generator.
    """
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise ValueError(f"Project {project_id!r} not found")

    org_row = (
        db.query(ProjectOrganization.organization_id)
        .filter(ProjectOrganization.project_id == project.id)
        .first()
    )
    project_data = build_project_export_data(
        project, org_row[0] if org_row else None
    )
    project_data["questionnaires"] = serialize_project_questionnaires(db, project.id)

    stats: dict[str, int] = empty_export_stats()

    def _emit(record_type: str, payload: dict) -> str:
        return json.dumps({"_type": record_type, **payload}, ensure_ascii=False) + "\n"

    def _drain(query, batch_size: int = BATCH_SIZE):
        return drain_expunge(db, query, batch_size)

    # Per-task generation counts for serialize_task(mode="full", total_generations=...).
    task_id_subq = build_task_id_subquery(project_id)
    gen_counts: dict[str, int] = build_gen_counts(db, task_id_subq)

    # --- meta (project header + version) ---
    yield _emit("meta", {
        "format_version": EXPORT_FORMAT_VERSION,
        "exported_at": datetime.utcnow().isoformat(),
        "exported_by": project.created_by,
        "project": project_data,
    })

    # --- users (lead the stream; same id set the comprehensive generator
    # collects as a side effect, gathered here up front via column-only queries
    # so the importer has the user map before FK-bearing rows arrive) ---
    user_ids: set[str] = set()
    if project.created_by:
        user_ids.add(project.created_by)
    for cb, ub in (
        db.query(Task.created_by, Task.updated_by)
        .filter(Task.project_id == project_id)
    ):
        if cb:
            user_ids.add(cb)
        if ub:
            user_ids.add(ub)
    for (cb,) in (
        db.query(Annotation.completed_by)
        .filter(Annotation.project_id == project_id)
    ):
        if cb:
            user_ids.add(cb)
    for uid, ab in (
        db.query(TaskAssignment.user_id, TaskAssignment.assigned_by)
        .join(Task)
        .filter(Task.project_id == project_id)
    ):
        if uid:
            user_ids.add(uid)
        if ab:
            user_ids.add(ab)
    for (uid,) in (
        db.query(QuestionnaireResponse.user_id)
        .filter(QuestionnaireResponse.project_id == project_id)
    ):
        if uid:
            user_ids.add(uid)
    # Feedback authors too: the importer keeps an opinion only when its author
    # resolves through the `user` records, which lead this stream.
    for (uid,) in (
        db.query(GradingFeedback.user_id)
        .filter(GradingFeedback.project_id == project_id)
    ):
        if uid:
            user_ids.add(uid)
    # Bewertungsbogen authors, so the importer resolves them instead of
    # attributing every sheet to whoever runs the import.
    for created_by, reviewed_by in (
        db.query(TaskRubric.created_by, TaskRubric.reviewed_by)
        .filter(TaskRubric.project_id == project_id)
    ):
        user_ids.update(uid for uid in (created_by, reviewed_by) if uid)
    # Who edited and checked the sheets: the log keeps that person only
    # when the importer resolves them through these records.
    for (uid,) in (
        db.query(TaskRubricReviewEvent.actor_id)
        .filter(TaskRubricReviewEvent.project_id == project_id)
    ):
        if uid:
            user_ids.add(uid)
    # And who wrote each solution graph revision, for the same reason.
    for (uid,) in (
        db.query(TaskRubricGraph.actor_id)
        .filter(TaskRubricGraph.project_id == project_id)
    ):
        if uid:
            user_ids.add(uid)
    # Likewise who reviewed the gradings, and the people their reviews name.
    for people in (
        db.query(*_GRADING_REVIEW_PERSON_COLUMNS)
        .filter(GradingReviewEvent.project_id == project_id)
    ):
        user_ids.update(uid for uid in people if uid)

    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        for row in serialize_user_rows(
            db, users, project_id=project_id, viewer=viewer
        ):
            yield _emit("user", row)

    # --- variant designs (before their tasks) ---
    for doc in variant_design_docs(db, project_id):
        yield _emit("variant_design", doc)

    # --- tasks (heavy) ---
    for task in _drain(_tasks_in_order(db, project_id)):
        yield _emit("task", serialize_task(
            task, mode="full", total_generations=gen_counts.get(task.id, 0),
        ))
        stats["total_tasks"] += 1

    # --- task_rubrics (light) ---
    # After their tasks (FK) and before any task_evaluation, so the importer's
    # single forward pass knows the new rubric id when a grading names the old.
    for rubric in _drain(
        db.query(TaskRubric)
        .filter(TaskRubric.project_id == project_id)
        .order_by(TaskRubric.created_at)
    ):
        yield _emit(
            "task_rubric", {**serialize_task_rubric(rubric), "task_id": rubric.task_id}
        )
        stats["total_task_rubrics"] = stats.get("total_task_rubrics", 0) + 1

    # --- task_rubric_review_events (light; after their sheets) ---
    for review_event in _drain(_review_events_query(db, project_id)):
        yield _emit(
            "task_rubric_review_event", serialize_task_rubric_review_event(review_event)
        )
        stats["total_task_rubric_review_events"] = (
            stats.get("total_task_rubric_review_events", 0) + 1
        )

    # --- task_rubric_graphs (after their sheets, in the order written) ---
    for graph_row in _drain(_rubric_graphs_query(db, project_id), GRAPH_BATCH_SIZE):
        yield _emit("task_rubric_graph", serialize_task_rubric_graph(graph_row))
        stats["total_task_rubric_graphs"] = stats.get("total_task_rubric_graphs", 0) + 1

    # --- annotations (heavy) ---
    for ann in _drain(db.query(Annotation).filter(Annotation.project_id == project_id)):
        yield _emit("annotation", serialize_annotation(ann, mode="full"))
        stats["total_annotations"] += 1

    # --- response_generations (medium) ---
    for rg in _drain(
        db.query(ResponseGeneration)
        .options(undefer(ResponseGeneration.failure_reasoning))
        .filter(ResponseGeneration.task_id.in_(task_id_subq))
    ):
        yield _emit("response_generation", serialize_response_generation_row(rg))

    # --- generations (very heavy: response_content) ---
    for gen in _drain(
        db.query(Generation)
        .options(*content_blobs.undefer_texts(Generation))
        .filter(Generation.task_id.in_(task_id_subq))
    ):
        yield _emit("generation", serialize_generation(gen, mode="full"))
        stats["total_generations"] += 1

    # --- evaluations (small: eval_runs themselves) ---
    eval_runs, eval_run_ids = build_eval_run_ids(db, project_id)
    for er in eval_runs:
        yield _emit("evaluation", serialize_evaluation_run(er, mode="full"))
        stats["total_evaluations"] += 1

    # --- evaluation_metrics (medium) ---
    if eval_run_ids:
        for m in _drain(
            db.query(EvaluationRunMetric).filter(
                EvaluationRunMetric.evaluation_id.in_(eval_run_ids)
            )
        ):
            yield _emit("evaluation_metric", serialize_evaluation_metric_row(m))
            stats["total_evaluation_metrics"] += 1

    # --- evaluation_judge_runs (small) ---
    # Emitted before task_evaluations so the single-pass importer has the
    # old->new judge-run id map ready when it inserts task_evaluations
    # (TaskEvaluation.judge_run_id is NOT NULL, migration 043).
    if eval_run_ids:
        for jr in _drain(
            db.query(EvaluationJudgeRun).filter(
                EvaluationJudgeRun.evaluation_id.in_(eval_run_ids)
            )
        ):
            yield _emit("evaluation_judge_run", serialize_evaluation_judge_run_row(jr))
            stats["total_evaluation_judge_runs"] += 1

    # --- task_evaluations (very heavy: thousands of rows) ---
    if eval_run_ids:
        markers = current_task_evaluation_markers(db, project, eval_run_ids, method_answer)
        for te in _drain(
            db.query(TaskEvaluation)
            .options(*content_blobs.undefer_texts(TaskEvaluation))
            .filter(TaskEvaluation.evaluation_id.in_(eval_run_ids))
            .order_by(TaskEvaluation.id)
        ):
            yield _emit(
                "task_evaluation",
                _with_current_marker(serialize_task_evaluation(te, mode="full"), markers),
            )
            stats["total_task_evaluations"] += 1

    # --- grading_review_events (light; after their gradings) ---
    for review_event in _drain(_grading_review_events_query(db, project_id)):
        yield _emit("grading_review_event", serialize_grading_review_event(review_event))
        stats["total_grading_review_events"] = (
            stats.get("total_grading_review_events", 0) + 1
        )

    # --- human_evaluation_configs (small) ---
    hec_ids: list[str] = []
    for c in _drain(
        db.query(HumanEvaluationConfig).filter(
            HumanEvaluationConfig.task_id.in_(task_id_subq)
        )
    ):
        hec_ids.append(c.id)
        yield _emit("human_evaluation_config", serialize_human_evaluation_config_row(c))
        stats["total_human_evaluation_configs"] += 1

    # --- human_evaluation_sessions (small) ---
    hes_ids: list[str] = []
    for s in _drain(
        db.query(HumanEvaluationSession).filter(
            HumanEvaluationSession.project_id == project_id
        )
    ):
        hes_ids.append(s.id)
        yield _emit("human_evaluation_session", serialize_human_evaluation_session_row(s))
        stats["total_human_evaluation_sessions"] += 1

    # --- human_evaluation_results (medium) ---
    if hec_ids:
        for r in _drain(
            db.query(HumanEvaluationResult).filter(
                HumanEvaluationResult.config_id.in_(hec_ids)
            )
        ):
            yield _emit("human_evaluation_result", serialize_human_evaluation_result_row(r))
            stats["total_human_evaluation_results"] += 1

    # --- preference_rankings (medium) ---
    if hes_ids:
        for p in _drain(
            db.query(PreferenceRanking).filter(
                PreferenceRanking.session_id.in_(hes_ids)
            )
        ):
            yield _emit("preference_ranking", serialize_preference_ranking_row(p))
            stats["total_preference_rankings"] += 1

    # --- likert_scale_evaluations (medium) ---
    if hes_ids:
        for lk in _drain(
            db.query(LikertScaleEvaluation).filter(
                LikertScaleEvaluation.session_id.in_(hes_ids)
            )
        ):
            yield _emit("likert_scale_evaluation", serialize_likert_scale_evaluation_row(lk))
            stats["total_likert_scale_evaluations"] += 1

    # --- korrektur_comments (roots first, then replies, for single-pass import) ---
    kc_base = db.query(KorrekturComment).filter(
        KorrekturComment.project_id == project_id
    )
    for kc in _drain(kc_base.filter(KorrekturComment.parent_id.is_(None))):
        yield _emit("korrektur_comment", serialize_korrektur_comment(kc))
    for kc in _drain(kc_base.filter(KorrekturComment.parent_id.isnot(None))):
        yield _emit("korrektur_comment", serialize_korrektur_comment(kc))

    # --- grading_feedback (medium; after annotations + evaluation runs, whose
    # ids it references) ---
    for fb in _drain(
        db.query(GradingFeedback).filter(GradingFeedback.project_id == project_id)
    ):
        yield _emit("grading_feedback", serialize_grading_feedback(fb))
        stats["total_grading_feedback"] += 1

    # --- task_assignments (medium; join through Task) ---
    for a in (
        db.query(TaskAssignment).join(Task).filter(Task.project_id == project_id).all()
    ):
        yield _emit("task_assignment", serialize_task_assignment_row(a))
        stats["total_assignments"] += 1

    # --- questionnaire_responses (medium; after annotations and evaluation
    # runs, whose ids they reference) ---
    for r in _drain(
        db.query(QuestionnaireResponse).filter(
            QuestionnaireResponse.project_id == project_id
        ).order_by(QuestionnaireResponse.created_at, QuestionnaireResponse.id)
    ):
        yield _emit("questionnaire_response", serialize_questionnaire_response_row(r))
        stats["total_questionnaire_responses"] += 1

    # --- end (structural completeness marker; replaces the byte-tail sentinel) ---
    yield _emit("end", {"statistics": stats, "export_complete": True})


def _format_task_txt(task_obj: dict) -> str:
    lines: list[str] = []
    lines.append(f"\nTask {task_obj['id']}:")
    if task_obj.get("title"):
        lines.append(f"Title: {task_obj['title']}")
    lines.append(f"Data: {json.dumps(task_obj.get('data'))}")
    anns = task_obj.get("annotations") or []
    if anns:
        lines.append(f"Annotations ({len(anns)}):")
        for ann in anns:
            lines.append(f"  - {ann['id']}: {json.dumps(ann['result'])}")
            qr = ann.get("questionnaire_response")
            if qr:
                lines.append(f"    Questionnaire: {json.dumps(qr['result'])}")
    else:
        lines.append("No annotations")
    evals = task_obj.get("evaluations") or []
    if evals:
        lines.append(f"Evaluations ({len(evals)}):")
        for ev in evals:
            lines.append(
                f"  - {ev['field_name']}: passed={ev['passed']} metrics={json.dumps(ev['metrics'])}"
            )
    return "\n".join(lines) + "\n"


# Maps an export format to (media_type, file_extension). The async download
# endpoint reads this to set Content-Type / Content-Disposition; the worker
# stores the blob opaquely, so it only needs the format string itself.
EXPORT_FORMAT_MEDIA_TYPES: dict[str, tuple[str, str]] = {
    "json": ("application/json", "json"),
    "csv": ("text/csv", "csv"),
    "tsv": ("text/tab-separated-values", "tsv"),
    "label_studio": ("application/json", "json"),
    "txt": ("text/plain", "txt"),
    "comprehensive": ("application/json", "json"),
    "ndjson": ("application/x-ndjson", "ndjson"),
    # gzip-compressed NDJSON. Stored as an opaque .gz blob (NOT served with
    # Content-Encoding: gzip — see plan Phase 3b) so the byte stream the client
    # downloads is exactly what the importer's gzip-magic detection decompresses.
    "ndjson_gz": ("application/gzip", "ndjson.gz"),
    # Anki flashcard-deck exports (issue #35). anki_csv is a 3-column
    # front/back/tags CSV; anki_apkg is a legacy collection.anki21 package.
    "anki_csv": ("text/csv", "csv"),
    "anki_apkg": ("application/zip", "apkg"),
}

# Formats whose generator emits plain text that the worker must gzip-compress
# before storing. The generator itself stays format-agnostic (it yields the same
# NDJSON for "ndjson" and "ndjson_gz"); compression is a transport concern owned
# by the worker's multipart upload loop.
GZIPPED_EXPORT_FORMATS: frozenset[str] = frozenset({"ndjson_gz"})


def export_format_is_gzipped(fmt: str) -> bool:
    """True when the worker should gzip the generator output for ``fmt``."""
    return fmt in GZIPPED_EXPORT_FORMATS


def build_json_export_header_fields(db: Session, project) -> dict:
    """Build the top-level ``{"project": {...}}`` header for a JSON export.

    Extracted from ``GET /{project_id}/export?format=json`` so the worker's
    async export task produces a byte-identical header. The count queries pass
    whole-model classes (not column attributes) so they stay mockable in unit
    tests and issue cheap ``COUNT(*)`` round-trips; Task / EvaluationRun rows
    are loaded because their IDs feed the ``in_()`` filters.
    """
    project_id = project.id
    project_tasks_for_counts = (
        db.query(Task).filter(Task.project_id == project_id).all()
    )
    task_id_list = [t.id for t in project_tasks_for_counts]
    evaluation_runs_for_counts = (
        db.query(EvaluationRun)
        .filter(EvaluationRun.project_id == project_id)
        .all()
    )
    eval_run_ids_for_counts = [er.id for er in evaluation_runs_for_counts]

    task_count = len(project_tasks_for_counts)
    annotation_count = (
        db.query(Annotation).filter(Annotation.project_id == project_id).count()
    )
    generation_count = (
        db.query(Generation).filter(Generation.task_id.in_(task_id_list)).count()
        if task_id_list
        else 0
    )
    task_evaluation_count = (
        db.query(TaskEvaluation)
        .filter(TaskEvaluation.evaluation_id.in_(eval_run_ids_for_counts))
        .count()
        if eval_run_ids_for_counts
        else 0
    )

    return {
        "project": {
            "id": project.id,
            "title": project.title,
            "description": project.description,
            "created_at": (
                project.created_at.isoformat() if project.created_at else None
            ),
            "task_count": task_count,
            "annotation_count": annotation_count,
            "generation_count": generation_count,
            "evaluation_run_count": len(eval_run_ids_for_counts),
            "task_evaluation_count": task_evaluation_count,
            "label_config": project.label_config,
        },
    }


def select_export_generator(
    db: Session,
    project,
    fmt: str,
    task_ids: Optional[List[str]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    viewer=None,
    method_answer: Any = None,
) -> Iterator[str]:
    """Return the chunk-yielding generator for ``fmt`` against ``project``.

    Single dispatch point shared by the async worker task so a given format
    always emits the same bytes. ``project`` is a loaded ``Project`` row (the
    json/txt generators read its title / description / metadata).

    ``task_ids`` restricts the export to a task subset (selected/filtered
    export). It is only supported for the ``json`` format — the other formats
    have no subset path — so a non-empty ``task_ids`` with any other format
    raises ``ValueError``. Raises ``ValueError`` for an unknown format too.

    ``progress_cb`` is only wired into the ``json`` generator (the path the UI
    Download uses); other formats stream without a progress signal, so their
    callers keep an indeterminate bar.

    ``viewer`` (the requesting user) decides which LMS users' real names the
    comprehensive formats may carry; the other formats carry no user block.
    ``method_answer`` (the ``evaluation_method_selection`` hook's answer, see
    shared/evaluation_methods.py) decides the comprehensive formats'
    ``is_method_current`` markers.
    """
    project_id = project.id
    if task_ids and fmt != "json":
        raise ValueError(
            f"Subset export (task_ids) is only supported for the json format, not {fmt!r}"
        )
    if fmt == "json":
        header_fields = build_json_export_header_fields(db, project)
        return stream_export_json(
            db,
            project_id,
            task_ids=task_ids,
            header_fields=header_fields,
            progress_cb=progress_cb,
        )
    if fmt in ("csv", "tsv"):
        delimiter = "," if fmt == "csv" else "\t"
        return stream_export_flat_csv(db, project_id, delimiter=delimiter)
    if fmt == "label_studio":
        return stream_export_label_studio(db, project_id)
    if fmt == "txt":
        return stream_export_txt(db, project_id, project.title, project.description)
    if fmt == "comprehensive":
        return stream_comprehensive_project_data_json(
            db, project_id, viewer=viewer, method_answer=method_answer
        )
    if fmt in ("ndjson", "ndjson_gz"):
        # Same text stream for both; the worker compresses when fmt is gzipped.
        return stream_export_ndjson(db, project_id, viewer=viewer, method_answer=method_answer)
    if fmt in ("anki_csv", "anki_apkg"):
        return stream_export_anki(db, project_id, project.title, fmt)
    raise ValueError(f"Unsupported export format: {fmt!r}")


def _task_to_anki_card(task, deck_name):
    """Map a flashcard-deck task (a "card") to a neutral AnkiCard.

    The deck card convention persisted in ``task.data`` is ``{"front", "back",
    "tags"}`` (legacy/alternate German keys ``Vorderseite``/``Rückseite`` are
    accepted on read for robustness). This is the single place that knows the
    card task shape; the ``anki`` IR package stays storage-agnostic.
    """
    from anki import AnkiCard

    data = task.data or {}

    def _pick(*keys):
        for k in keys:
            v = data.get(k)
            if v:
                return v
        return ""

    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = tags.split()
    # A collection (project) can hold many decks (Anki "Stapel"): each card
    # carries its hierarchical deck path in task.data["deck"] (e.g.
    # "Jura::BGB::AT"). Fall back to the project title for a flat collection so
    # the export still round-trips.
    return AnkiCard(
        front=str(_pick("front", "Vorderseite", "frage", "Frage")),
        back=str(_pick("back", "Rückseite", "Rueckseite", "antwort", "Antwort")),
        tags=[str(t) for t in tags],
        deck_name=str(data.get("deck") or deck_name),
    )


def stream_export_anki(db: Session, project_id: str, project_title: str, fmt: str):
    """Yield an Anki export of a flashcard deck (issue #35).

    A deck is a project and each card is a task. Builds the neutral IR from the
    deck's tasks, then emits CSV (``anki_csv``) or a legacy ``.apkg`` package
    (``anki_apkg``). The whole deck is materialized in memory — decks are small
    (hundreds of cards), unlike the streaming JSON export path.
    """
    from anki import AnkiDeck, cards_to_csv, deck_to_apkg

    deck_name = project_title or "Deck"
    tasks = (
        db.query(Task)
        .filter(Task.project_id == project_id)
        .order_by(Task.inner_id.asc())
        .all()
    )
    cards = [_task_to_anki_card(t, deck_name) for t in tasks]

    if fmt == "anki_csv":
        yield cards_to_csv(cards)
    else:  # anki_apkg
        yield deck_to_apkg(AnkiDeck(name=deck_name, cards=cards))
