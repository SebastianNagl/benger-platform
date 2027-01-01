"""Streaming, memory-bounded project-import drivers (issue #158).

Single source of truth for parsing and inserting both project-import payload
formats. Lives under /shared so BOTH the API import endpoints and the Celery
import worker call the exact same code, the way export_stream is shared for the
export side.

It deliberately avoids any FastAPI / Pydantic import: the workers container
carries sqlalchemy + ijson + boto3 only (no fastapi, no pydantic), so a /shared
module that pulled those in would fail to import there. Client-correctable
problems are raised as ``ImportValidationError`` (carrying the HTTP status the
endpoints used to raise); the API layer rebuilds the matching ``HTTPException``,
and the worker records the message on the job row.

Four drivers:

- ``run_nested_import(db, project_id, fileobj, user_id)`` — the nested
  Label-Studio payload imported into an *existing* project
  (``POST /{project_id}/imports``).
- ``run_full_project_import(db, fileobj, user_id)`` — the flat comprehensive
  payload that *creates* a new project (``POST /project-imports``).
- ``run_merge_import(db, project_id, fileobj, user_id)`` — a comprehensive
  payload of the project (or of a copy of it) whose new generation and
  evaluation results are merged into the existing project's tasks
  (``POST /{project_id}/imports`` with ``mode: "merge"``).
- ``run_tabular_import(db, project_id, fileobj, user_id, fmt)`` — plain
  CSV/TSV/TXT rows imported as tasks into an *existing* project (the cloud
  import flow's tabular arm).

Variant designs (CORE 2.59) travel with the files that can carry them: the
``variant_designs`` array of the nested and the comprehensive format and the
``variant_design`` records of NDJSON. They are created before the tasks (as
drafts) and frozen again before the commit when the file says they were
frozen, which re-runs the checks and must reproduce the recorded content
hash. Each task's ``meta.benger_variant`` is checked by the flush guard
(``variant_design_guard``); its refusals, and those of the database's own
variant guards, reach the caller as ``ImportValidationError``. A flat row (a
CSV column, or a row without ``data``) may carry ``meta.benger_variant`` as JSON text
in a column of that name.

All take a seekable binary file object already filled with the upload body
(``SpooledTemporaryFile`` / ``io.BytesIO``); the caller streams the request body
or downloads the storage object into one first. Memory stays O(batch): only a
whitelist of small top-level fields is materialized; every big array is streamed
one element at a time and the session identity map is flushed + expunged every
``_IMPORT_BATCH`` rows.

That expunge detaches every ORM object in the session, the caller's included,
so a caller must not hold an ORM row across a driver call. Each driver commits
once and accepts ``before_commit(result)``: called with the driver's final
result after the last row is written and just before that commit, it lets the
caller record its own bookkeeping (the worker marks its ``ImportJob``
completed there) in the same transaction as the imported rows, so the two can
never disagree. The one exception are placeholder accounts for exported
users this deployment does not know: they are committed on their own, right
when they are created, so concurrent imports sharing an author do not block
each other (``_placeholder_users_connection``).
"""

import copy
import csv
import functools
import gzip
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

import ijson
from ijson.common import ObjectBuilder
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import joinedload

# models must be imported before project_models so the User mapper is registered
# when project_models' relationships resolve (see benger-platform CLAUDE.md).
from models import (
    GRADING_REVIEW_PERSON_COLUMNS,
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
    LtiResourceLink,
    Organization,
    PreferenceRanking,
    ResponseGeneration,
    TaskEvaluation,
    User,
    split_diff_people,
    split_review_people,
)
from project_models import (
    Annotation,
    GradingFeedback,
    KorrekturComment,
    ProjectQuestionnaire,
    ProjectQuestionnaireVersion,
    QuestionnaireResponse,
    Project,
    ProjectOrganization,
    Task,
    TaskAssignment,
    TASK_RUBRIC_GRAPH_CHANGES,
    TaskRubric,
    TaskRubricGraph,
    TaskRubricReviewEvent,
)
import seb
from evaluation_run_models import (
    MULTI_MODEL_RUN_LABEL,
    PSEUDO_RUN_MODEL_IDS,
    RELABEL_HISTORY_KEY,
    run_label_aliases,
)
from exam_tools import portable_exam_tools
from human_graded_metrics import is_human_graded_metric, run_metric
from legacy_result_import import relabel_legacy_imports
from metric_filters import move_legacy_selection
from questionnaires import (
    AFTER_SUBMIT,
    ALLOWED_FREQUENCIES,
    DEFAULT_REQUIRED,
    QUESTIONNAIRE_TRIGGERS,
    config_hash as questionnaire_config_hash,
    default_frequency,
)
from serializers import (
    CALL_TELEMETRY_FIELDS,
    GRADING_REVIEW_EVENT_FIELDS,
    TASK_RUBRIC_REVIEW_EVENT_FIELDS,
    _parse_iso,
)

# Shared batch helper extracted alongside the export side. See
# stream_io/__init__.py for why the package is named stream_io and not io.
from stream_io.batch_utils import flush_every, stream_array_rows
from rubric_penalties import normalize_penalties, validate_penalties
from project_window import import_task_schedule
from task_labels import import_task_title
from task_rubric_graphs import (
    CHANGE_RECORDED,
    is_revision_id,
    sha256_of,
    validate_graph_document,
)
from task_rubric_service import REVIEW_STATE_CONFIRMED
from user_display import masked_name
import variant_designs as _vd
from variant_design_guard import (
    VariantDesignError,
    error_from_db,
    freeze_design,
    lift_flat_meta,
    load_design,
    new_design_row,
)

logger = logging.getLogger(__name__)

# Spool incoming import bodies in RAM up to this size; spill to disk above it.
# Keeps small imports allocation-free while bounding peak heap on multi-MB
# imports — the API-side mirror of the proxy's response-streaming fix (GH #68).
_IMPORT_SPOOL_THRESHOLD = 4 * 1024 * 1024

# Flush + expunge inserted rows every N tasks so the SQLAlchemy identity map
# (and thus peak heap) stays O(batch) instead of O(file) during a large import.
_IMPORT_BATCH = 200

#: Hook a driver calls with its final result just before its single commit
#: (see the module docstring).
BeforeCommit = Optional[Callable[[dict], None]]


def _relabel_stats(relabelled: dict) -> dict:
    """The import result's entry for :func:`relabel_legacy_imports`: the
    task results moved per metric, only when any was moved."""
    return {"relabelled_legacy_results": relabelled} if relabelled else {}


def _commit(db, result: dict, before_commit: BeforeCommit) -> dict:
    """Run the caller's ``before_commit`` hook, then commit the import."""
    if before_commit is not None:
        before_commit(result)
    db.commit()
    return result

def _variant_error_text(exc: VariantDesignError) -> str:
    """A refused variant write as one line for an import job's error."""
    parts = []
    for problem in exc.problems[:5]:
        if "path" in problem:
            parts.append(f"{problem['path']}: {problem['message']}")
        elif problem.get("errors"):
            first = problem["errors"][0]
            parts.append(
                f"task {problem.get('inner_id') or problem.get('task_id')}: "
                f"{first.get('path')}: {first.get('message')}"
            )
    if exc.problems[5:]:
        parts.append(f"and {len(exc.problems) - 5} more")
    report = exc.extra.get("report")
    if isinstance(report, dict):
        for section in ("assignments", "balance", "invariance"):
            part = report.get(section) or {}
            if part.get("problem_count"):
                first = (part.get("problems") or [{}])[0]
                parts.append(
                    f"{section}: {part['problem_count']} problem(s), first "
                    + ", ".join(
                        f"{k}={first[k]}"
                        for k in ("unit", "kind", "path", "task_id")
                        if first.get(k) is not None
                    )
                )
    return exc.message + (" " + "; ".join(parts) if parts else "")


def _variant_errors_as_import_errors(driver):
    """Report the variant guards' refusals (the flush guard, the frozen-design
    trigger, one task per cell, the design key) as ``ImportValidationError``
    with their status, like every other client-correctable problem."""

    @functools.wraps(driver)
    def _driver(*args, **kwargs):
        try:
            return driver(*args, **kwargs)
        except VariantDesignError as exc:
            raise ImportValidationError(exc.status_code, _variant_error_text(exc), code=exc.code)
        except DBAPIError as exc:
            mapped = error_from_db(exc)
            if mapped is None:
                raise
            raise ImportValidationError(mapped.status_code, mapped.message, code=mapped.code)

    return _driver


class _ImportDesigns:
    """The variant designs an import file carries, for one target project.

    ``add`` creates each as a draft before the tasks arrive (a design the
    target project already has with the same spec is reused; a different
    spec is a 409). ``finalize`` freezes, before the commit, the designs the
    file marks as frozen: the checks run again and the tasks must hash to
    the recorded ``content_hash``.
    """

    def __init__(self, db, project_id: str, user_id: str, *, reuse_existing: bool):
        self.db = db
        self.project_id = project_id
        self.user_id = user_id
        self.reuse_existing = reuse_existing
        self.keys: Set[str] = set()
        self.created = 0
        self.frozen = 0
        self.to_freeze: List[Tuple[str, Optional[str], Optional[datetime]]] = []

    def add_all(self, docs) -> None:
        if docs is None:
            return
        if not isinstance(docs, list):
            raise ImportValidationError(422, "Field 'variant_designs' must be a list")
        for doc in docs:
            self.add(doc)

    def add(self, doc) -> None:
        if not isinstance(doc, dict):
            raise ImportValidationError(422, "Each variant design must be an object")
        key, spec = doc.get("key"), doc.get("spec")
        if isinstance(key, str) and key in self.keys:
            raise ImportValidationError(
                422, f"The file lists the variant design {key!r} twice"
            )
        if self.reuse_existing and isinstance(key, str):
            existing = load_design(self.db, self.project_id, key)
            if existing is not None:
                if _vd.canonical_json(existing.spec) != _vd.canonical_json(spec):
                    raise ImportValidationError(
                        409,
                        f"The project already has a variant design {key!r} with a "
                        "different spec; nothing was imported.",
                        code="variant_design_conflict",
                    )
                self.keys.add(key)
                return
        version = doc.get("version")
        row = new_design_row(
            self.project_id,
            key,
            spec,
            created_by=self.user_id,
            provenance=doc.get("provenance"),
            version=version if isinstance(version, int) and version >= 1 else 1,
        )
        self.db.add(row)
        self.db.flush()
        self.keys.add(key)
        self.created += 1
        if doc.get("status") == _vd.STATUS_FROZEN:
            recorded = doc.get("content_hash")
            self.to_freeze.append(
                (
                    key,
                    recorded if isinstance(recorded, str) else None,
                    _parse_iso(doc.get("frozen_at")),
                )
            )

    def finalize(self) -> None:
        self.db.flush()
        for key, recorded, frozen_at in self.to_freeze:
            freeze_design(
                self.db,
                self.project_id,
                key,
                self.user_id,
                expected_hash=recorded,
                frozen_at=frozen_at,
            )
            self.frozen += 1

    def stats(self) -> Dict[str, int]:
        if not (self.created or self.frozen):
            return {}
        return {
            "created_variant_designs": self.created,
            "frozen_variant_designs": self.frozen,
        }


# Small top-level keys of the nested (Label-Studio) import payload that are safe
# to fully materialize. The big `data` array is streamed separately via
# iter_array, never built into RAM. Mirrors the optional fields the endpoint's
# ProjectImportData schema used to validate.
_NESTED_SMALL_KEYS = frozenset({
    "meta",
    "evaluation_runs",
    "human_evaluation_configs",
    "human_evaluation_sessions",
    "human_evaluation_results",
    "preference_rankings",
    "likert_scale_evaluations",
    "korrektur_comments",
    "grading_feedback",
    "variant_designs",
})

# Accepted ``grading_feedback.grading_source`` values, mirroring the table's
# ck_grading_feedback_source CHECK (migration 099). A payload carrying anything
# else is skipped row-by-row instead of failing the whole import on a constraint
# violation — an export from a newer deployment may know sources this one does not.
_GRADING_FEEDBACK_SOURCES = frozenset({"llm", "human", "general"})

# Opening ijson events that begin a JSON value, used to classify each top-level
# key (so callers can assert e.g. ``data`` is an array → 422 otherwise).
_VALUE_OPENING_EVENTS = frozenset(
    {"start_map", "start_array", "null", "boolean", "number", "string"}
)

def imported_seb_config(value: Any) -> Optional[dict]:
    """The Safe Exam Browser settings an imported copy starts with.

    Only the organizer's choices carry over (see
    :func:`seb.portable_seb_config`); re-enabling the gate rebuilds the
    host-bound rest for this deployment.
    """
    return seb.portable_seb_config(value)


def _add_catchall_judge_run(db, evaluation_id: str) -> str:
    """Add one synthetic catch-all judge run for an evaluation run, return its id.

    Single source for the synthetic judge-run row shape (migration 043's
    backfill): legacy exports and any task_evaluation whose judge_run_id didn't
    resolve attach to this. Both the nested-clone path and the get-or-create
    catch-all helper build the identical row.
    """
    jr_id = str(uuid.uuid4())
    db.add(EvaluationJudgeRun(
        id=jr_id,
        evaluation_id=evaluation_id,
        judge_model_id=None,
        run_index=0,
        status="completed",
    ))
    return jr_id


def _deduplicate_project_title(db, original_title: str) -> str:
    """Return ``original_title`` or the first ``"<title> (N)"`` not already taken.

    Both import entry points (single-pass NDJSON and multi-pass nested) avoid a
    title clash with the same incrementing-suffix probe.
    """
    new_title = original_title
    counter = 1
    while db.query(Project).filter(Project.title == new_title).first():
        new_title = f"{original_title} ({counter})"
        counter += 1
    return new_title


# An LMS activity grades either the whole exam (``lti_resource_links.
# grade_scope = 'exam'``), one task of it (``'task'``) or the whole
# Klausurensammlung with one gradebook column per task (``'collection'``).
# Only a whole-exam link needs the exam to hold exactly one task (owner
# decision D12, narrowed by issue #122): it sends one grade for the exam. So
# an import may not add a second task to an exam with at least one
# whole-exam link. Task and collection links accept imports: a task link
# keeps receiving only its own task's grade, and a collection link gives a
# new task its own column on the next transfer. The API checks this before
# it accepts an import; the drivers check it again before their commit, with
# the real task count.
LINKED_EXAM_MAX_TASKS = 1
MULTI_TASK_UNSUPPORTED = "multi_task_unsupported"
MULTI_TASK_MESSAGE = (
    "This exam is linked as a whole to a learning platform activity, so it "
    "holds exactly one task. Bind the activity to the exam's task first, then "
    "you can import further tasks."
)


def linked_exam_stmt(project_id: str):
    """Selects the id of ``project_id`` when it is an exam with at least one
    whole-exam LMS link (``grade_scope = 'exam'``), i.e. an exam that must
    keep exactly one task (sync and async sessions). Task and collection
    links do not count."""
    return select(Project.id).where(
        Project.id == project_id,
        Project.kind == "exam",
        exists().where(
            LtiResourceLink.project_id == project_id,
            LtiResourceLink.grade_scope == "exam",
        ),
    )


def task_count_stmt(project_id: str):
    return select(func.count(Task.id)).where(Task.project_id == project_id)


def _enforce_linked_exam_task_limit(db, project_id: str) -> None:
    """Refuse the import (422) when it leaves an exam with a whole-exam LMS
    link with more than one task. Runs before the drivers' single commit."""
    if db.execute(linked_exam_stmt(project_id)).first() is None:
        return
    db.flush()
    if (db.execute(task_count_stmt(project_id)).scalar() or 0) > LINKED_EXAM_MAX_TASKS:
        raise ImportValidationError(
            422, f"{MULTI_TASK_MESSAGE} ({MULTI_TASK_UNSUPPORTED})"
        )


class ImportValidationError(Exception):
    """A client-correctable import problem (maps to an HTTP 4xx).

    Carries the HTTP status + detail so the API endpoints can rebuild the exact
    ``HTTPException`` they used to raise, while keeping this /shared module free
    of any FastAPI dependency (the workers container has no fastapi installed).
    The worker records ``detail`` on the failed job row instead.

    ``code`` is an optional stable token for errors a client maps to its own
    translated message. It is also prefixed to ``detail`` (``"<code>: ..."``)
    because the job row only stores the message text.
    """

    def __init__(self, status_code: int, detail: str, code: Optional[str] = None):
        if code:
            detail = f"{code}: {detail}"
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.code = code


#: A Projektdaten task export (``stream_export_json``) given to the create-new
#: project import. Mapped to a translated message by the frontend.
TASK_EXPORT_NOT_PROJECT = "task_export_not_project"

#: Compressed import data that inflates past ``max_decompressed_bytes()``.
IMPORT_TOO_LARGE = "import_too_large"

# Per-task keys only the nested task export carries (the comprehensive export
# keeps these as flat top-level blocks).
_NESTED_TASK_EXPORT_KEYS = ("annotations", "evaluations", "generations")


def _is_nested_task_export(fileobj, top_obj: Dict[str, Any], kinds: Dict[str, str]) -> bool:
    """Whether a single-object JSON body is a task export, not a project export.

    The task export (Projektdaten page) has a ``project`` header and a
    ``tasks`` array like the comprehensive export, but no ``format_version``,
    a top-level ``evaluation_runs`` block and annotations / evaluations nested
    in each task. The comprehensive export always writes ``format_version`` and
    a flat top-level ``annotations`` block, so either one rules a task export
    out. Reads at most the first task and then seeks back to 0 (later passes
    re-seek on their own).
    """
    if "format_version" in top_obj or "annotations" in kinds:
        return False
    if "evaluation_runs" in kinds:
        return True
    if kinds.get("tasks") != "start_array":
        return False
    fileobj.seek(0)
    try:
        for task in ijson.items(fileobj, "tasks.item", use_float=True):
            return isinstance(task, dict) and any(
                key in task for key in _NESTED_TASK_EXPORT_KEYS
            )
        return False
    finally:
        fileobj.seek(0)


def read_top_object(
    fileobj, include_keys: Set[str]
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Stream a top-level JSON object once, building only ``include_keys``.

    Returns ``(values, kinds)``:
      - ``values[k]`` is the fully-built Python value for each ``k`` in
        ``include_keys`` that is present in the document.
      - ``kinds[k]`` is the opening ijson event (``"start_array"``,
        ``"start_map"``, ``"string"``, ``"number"``, ``"boolean"``, ``"null"``)
        for *every* top-level key, including ones not in ``include_keys``. This
        lets callers validate structure (e.g. that ``data`` is an array)
        without materializing it.

    Keys outside ``include_keys`` are parsed-through and discarded, so memory
    stays bounded by the size of the included (small) values, not the file.

    Raises ``ijson.JSONError`` (incl. ``IncompleteJSONError``) on malformed
    JSON. A non-object top level (e.g. a bare array) yields empty results — the
    caller can treat a missing required key as the error.
    """
    fileobj.seek(0)
    values: Dict[str, Any] = {}
    kinds: Dict[str, str] = {}
    current_key = None
    builder = None
    awaiting_open = False

    def _flush_current():
        nonlocal current_key, builder
        if current_key is not None and builder is not None:
            values[current_key] = getattr(builder, "value", None)
        current_key = None
        builder = None

    # use_float=True parses JSON numbers as float, matching json.load. Without
    # it ijson yields decimal.Decimal, which psycopg2 cannot serialize into a
    # JSON/JSONB column ("Object of type Decimal is not JSON serializable").
    for prefix, event, value in ijson.parse(fileobj, use_float=True):
        if prefix == "" and event == "map_key":
            # New top-level key: close out the previous one.
            _flush_current()
            current_key = value
            awaiting_open = True
            builder = ObjectBuilder() if value in include_keys else None
            continue
        if prefix == "" and event in ("start_map", "end_map"):
            # The outer object's own braces. end_map closes the last key.
            if event == "end_map":
                _flush_current()
            continue
        # Any other event belongs to the current top-level key's value.
        if awaiting_open and current_key is not None and event in _VALUE_OPENING_EVENTS:
            kinds[current_key] = event
            awaiting_open = False
        if builder is not None:
            builder.event(event, value)

    return values, kinds


def iter_array(fileobj, path: str) -> Iterator[Any]:
    """Yield elements of a top-level array one at a time.

    ``path`` is an ijson item path such as ``"data.item"`` or ``"tasks.item"``.
    Re-seeks to the start so the same spooled file can be streamed in multiple
    independent passes (e.g. a user-id pre-pass then the main insert pass).
    """
    fileobj.seek(0)
    # use_float=True: see read_top_object — keep float semantics so values land
    # in JSON columns without a Decimal serialization error.
    yield from ijson.items(fileobj, path, use_float=True)


def _stream_rows(db, spooled, path: str, batch: int = _IMPORT_BATCH):
    """Yield each element of a top-level array in the spooled JSON one at a time.

    Thin wrapper over the shared ``stream_io.batch_utils.stream_array_rows``: the
    flush+expunge-every-``batch`` memory bound (and the load-bearing
    flush-before-expunge ordering) lives there now, shared with the export side.
    ``iter_array`` is passed in as the array reader so the ijson dependency stays
    local to this module.
    """
    yield from stream_array_rows(db, iter_array, spooled, path, batch)


def convert_from_label_studio_format(results: list) -> list:
    """
    Convert Label Studio format to BenGER internal format for import.
    Consolidates span annotations: multiple results -> one result with spans array.

    Label Studio format:
    [{"id": "span-1", "from_name": "label", "type": "labels", "value": {"start": 0, "end": 10, ...}}]

    BenGER format:
    {"from_name": "label", "type": "labels", "value": {"spans": [...]}}
    """
    if not results or not isinstance(results, list):
        return results

    output = []
    span_groups: Dict[str, Dict[str, Any]] = {}

    for result in results:
        # Check if this is a Label Studio span annotation (labels type with value.start)
        if (
            result.get("type") == "labels"
            and isinstance(result.get("value"), dict)
            and result["value"].get("start") is not None
            and result["value"].get("end") is not None
        ):
            # Group by from_name + to_name
            from_name = result.get("from_name", "")
            to_name = result.get("to_name", "")
            key = f"{from_name}:{to_name}"

            if key not in span_groups:
                span_groups[key] = {
                    "from_name": from_name,
                    "to_name": to_name,
                    "type": "labels",
                    "value": {"spans": []},
                }

            span_groups[key]["value"]["spans"].append(
                {
                    "id": result.get("id", str(uuid.uuid4())),
                    "start": result["value"].get("start"),
                    "end": result["value"].get("end"),
                    "text": result["value"].get("text", ""),
                    "labels": result["value"].get("labels", []),
                }
            )
        elif result.get("type") == "labels" and isinstance(result.get("value"), dict):
            # Check if already in BenGER format (has spans array)
            if "spans" in result.get("value", {}):
                output.append(result)
            else:
                # Other labels format, pass through
                output.append(result)
        else:
            # Non-span annotations pass through unchanged
            output.append(result)

    # Add consolidated span groups to output
    for group in span_groups.values():
        output.append(group)

    return output


class _NestedTopFields:
    """Type-checked view of the nested import payload's small top-level fields.

    The pure-python replacement for the endpoint's ``ProjectImportData`` Pydantic
    model (which can't be imported in the workers container). Validates the same
    field types the schema did — ``meta`` an object, the side-arrays lists — and
    raises ``ImportValidationError(422)`` on a mismatch, matching the old 422.
    The big ``data`` array is never passed here; it is streamed separately.
    """

    _OPTIONAL_LIST_KEYS = (
        "evaluation_runs",
        "human_evaluation_configs",
        "human_evaluation_sessions",
        "human_evaluation_results",
        "preference_rankings",
        "likert_scale_evaluations",
        "korrektur_comments",
        "grading_feedback",
        "variant_designs",
    )

    def __init__(self, top_obj: Dict[str, Any]):
        meta = top_obj.get("meta")
        if meta is not None and not isinstance(meta, dict):
            raise ImportValidationError(422, "Field 'meta' must be an object")
        self.meta = meta
        for key in self._OPTIONAL_LIST_KEYS:
            value = top_obj.get(key)
            if value is not None and not isinstance(value, list):
                raise ImportValidationError(422, f"Field '{key}' must be a list")
            setattr(self, key, value)


def _grading_origin(te_data: Any) -> Optional[str]:
    """The ``grading_origin`` of an exported task evaluation, when it is a
    known one (``grading_basis.ORIGINS``); else None, so a row from an
    export before core 2.101 ranks as before."""
    from grading_basis import ORIGINS

    value = te_data.get("grading_origin") if isinstance(te_data, dict) else None
    return value if value in ORIGINS else None


def _remap_rubric_ids(metrics, rubric_id_mapping):
    """Point imported gradings at the IMPORTED Bewertungsbogen rows.

    A rubric grading records the sheet it was scored against at
    ``metrics[<key>]["details"]["rubric_id"]``. Import mints fresh rubric ids,
    so without this every imported grading keeps pointing at a row of the
    SOURCE deployment. That id is joined on, not merely recorded:

    - clone-on-edit detection (``task_rubric_service.rubric_referenced_by_gradings``)
      would treat the imported sheet as unreferenced and let an edit rewrite it
      in place, under gradings that were scored against it;
    - Notenschlüssel recompute (``grade_scale_recompute``) would not find the
      sheet and would drop its own grade scale for the project's or the default;
    - both result views would fail to render the filled sheet.

    Only ids present in the mapping are rewritten; an id whose rubric did not
    travel stays as recorded. ``judge_prompts_used.task_rubric_id`` is
    provenance, never joined on, and is deliberately left alone - the same
    treatment ``serialize_grading_feedback`` documents for its context ids.

    Returns ``metrics`` itself when nothing changes, otherwise a shallow copy
    with only the affected blobs replaced.
    """
    if not isinstance(metrics, dict) or not rubric_id_mapping:
        return metrics
    out = None
    for key, blob in metrics.items():
        if not isinstance(blob, dict):
            continue
        details = blob.get("details")
        if not isinstance(details, dict):
            continue
        old_id = details.get("rubric_id")
        new_id = rubric_id_mapping.get(old_id) if isinstance(old_id, str) else None
        if not new_id or new_id == old_id:
            continue
        if out is None:
            out = dict(metrics)
        out[key] = {**blob, "details": {**details, "rubric_id": new_id}}
    return metrics if out is None else out


_RUBRIC_LINK_KEYS = ("cloned_from", "superseded_by")


def _remap_rubric_links(metadata, rubric_id_mapping):
    """``generation_metadata`` of an imported sheet with the sheets it names
    (``cloned_from``, ``superseded_by``) pointed at the imported sheets; a
    link to a sheet that did not come along is dropped, so no id of the
    source project stays behind. Returns ``metadata`` itself when it has no
    link, otherwise a copy."""
    if not isinstance(metadata, dict) or not any(k in metadata for k in _RUBRIC_LINK_KEYS):
        return metadata
    out = dict(metadata)
    for key in _RUBRIC_LINK_KEYS:
        if key not in out:
            continue
        old_id = out.pop(key)
        new_id = rubric_id_mapping.get(old_id) if isinstance(old_id, str) else None
        if new_id:
            out[key] = new_id
    return out


def _remap_imported_rubric_links(db, rubric_ids, rubric_id_mapping) -> None:
    """Apply :func:`_remap_rubric_links` to the sheets an import inserted,
    once every sheet of the import has its new id (a sheet can name a later
    one). Before the commit, so the version trigger reads the new links."""
    if not rubric_ids:
        return
    db.flush()
    linked = (
        db.query(TaskRubric)
        .filter(TaskRubric.id.in_(list(rubric_ids)))
        .filter(or_(*(TaskRubric.generation_metadata.has_key(k) for k in _RUBRIC_LINK_KEYS)))
    )
    for sheet in linked:
        sheet.generation_metadata = _remap_rubric_links(
            sheet.generation_metadata, rubric_id_mapping
        )
    db.flush()


def _project_organization_id(db, project_id: str) -> Optional[str]:
    """The org imported generation jobs of ``project_id`` are attributed to:
    the first org the project is attached to, None for a private project."""
    return (
        db.query(ProjectOrganization.organization_id)
        .filter(ProjectOrganization.project_id == project_id)
        .order_by(ProjectOrganization.created_at.asc(), ProjectOrganization.id)
        .limit(1)
        .scalar()
    )


@_variant_errors_as_import_errors
def run_nested_import(
    db, project_id: str, fileobj, user_id: str, before_commit: BeforeCommit = None
) -> dict:
    """Import a nested Label-Studio payload into an existing project.

    Streams ``fileobj`` (a seekable spool already filled with the body) and
    inserts tasks/annotations/generations/evaluations into ``project_id``,
    committing once at the end. Does NOT roll back on failure — the caller owns
    transaction cleanup (the endpoint rolls back + maps exceptions to HTTP; the
    worker rolls back + marks the job failed). Raises ``ImportValidationError``
    for malformed / mistyped payloads (HTTP 422 equivalent). ``before_commit``:
    see the module docstring.

    A gzip-compressed upload is inflated transparently before parsing so a
    gzipped Label-Studio body imports like a plain one.
    """
    fileobj = _maybe_decompress(fileobj)
    job_organization_id = _project_organization_id(db, project_id)
    rubric_review_required = bool(
        db.query(Project.rubric_review_required)
        .filter(Project.id == project_id)
        .scalar()
    )

    created_tasks = 0
    created_annotations = 0
    created_generations = 0
    created_questionnaire_responses = 0
    created_rubrics = 0
    created_rubric_review_events = 0
    created_evaluation_runs = 0
    created_task_evaluations = 0
    total_items = 0
    skipped_task_schedules: List[dict] = []
    task_id_mapping: Dict[str, str] = {}
    rubric_id_mapping: Dict[str, str] = {}  # old task_rubric id -> new task_rubric id
    imported_rubric_ids: List[str] = []
    generation_id_mapping: Dict[str, str] = {}  # old generation id -> new generation id
    annotation_id_mapping: Dict[str, str] = {}  # old annotation id -> new annotation id

    # Build the small top-level fields (meta, evaluation_runs, the human-eval
    # arrays, korrektur_comments); the big `data` array is parsed-through and
    # discarded here, then streamed below. Malformed JSON → 422 (matches the
    # old json.load behaviour); `data` missing / not a list → 422 (matches the
    # old Pydantic List[...] requirement).
    try:
        top_obj, kinds = read_top_object(fileobj, _NESTED_SMALL_KEYS)
    except ijson.JSONError as exc:
        raise ImportValidationError(422, f"Invalid JSON body: {exc}")
    if kinds.get("data") != "start_array":
        raise ImportValidationError(
            422, "Field 'data' is required and must be a list"
        )
    # Validate the small fields' types exactly as ProjectImportData did
    # (the streamed `data` items are dict-checked per row below).
    data = _NestedTopFields(top_obj)
    designs = _ImportDesigns(db, project_id, user_id, reuse_existing=True)
    designs.add_all(data.variant_designs)

    # Import evaluation runs first so task evaluations can reference them
    evaluation_run_id_mapping: Dict[str, str] = {}  # old er id -> new er id
    # Migration 043: TaskEvaluation.judge_run_id is NOT NULL. Legacy exports
    # pre-date the column; create one synthetic catch-all judge_run per imported
    # EvaluationRun (mirroring 043's backfill) so TaskEvaluations without an
    # explicit judge_run_id can attach.
    evaluation_run_judge_run: Dict[str, str] = {}  # new er id -> jr id
    # Recreated-judge-run bookkeeping (see _ensure_judge_run below):
    # uq_evaluation_judge_runs_eval_model_index pins (evaluation_id,
    # judge_model_id, run_index), so multi-pass judges (e.g. 3× gpt-5-mini on
    # one run) need incrementing run_index values, and the catch-all row
    # occupies (er, None, 0).
    _seen_judge_run_ids: set = set()
    _jr_index_counter: Dict[tuple, int] = {}
    if data.evaluation_runs:
        for er_data in data.evaluation_runs:
            old_er_id = er_data.get("id")
            new_er_id = str(uuid.uuid4())
            er = EvaluationRun(
                id=new_er_id,
                project_id=project_id,
                task_id=None,  # Not tied to a single task in data import
                model_id=er_data.get("model_id", "unknown"),
                evaluation_type_ids=er_data.get("evaluation_type_ids"),
                metrics=er_data.get("metrics"),
                eval_metadata=er_data.get("eval_metadata"),
                status=er_data.get("status", "completed"),
                error_message=er_data.get("error_message"),
                samples_evaluated=er_data.get("samples_evaluated"),
                created_by=er_data.get("created_by", user_id),
            )
            db.add(er)
            jr_id = _add_catchall_judge_run(db, new_er_id)
            evaluation_run_judge_run[new_er_id] = jr_id
            # The catch-all occupies (new_er_id, None, 0); recreated
            # judge runs without a judge_model must start at index 1.
            _jr_index_counter[(new_er_id, None)] = 1
            created_evaluation_runs += 1
            if old_er_id:
                evaluation_run_id_mapping[old_er_id] = new_er_id

    # Exports serialize each row's judge_run_id (and its judge_model via the
    # export-side lookup) but never the evaluation_judge_runs rows themselves.
    # Importing into a database that doesn't already hold those runs (a fresh
    # instance, a cross-instance clone) used to FK-fail on
    # task_evaluations.judge_run_id. Recreate each referenced judge run on
    # first sight — preserving the ORIGINAL id and the serialized judge model,
    # so multi-judge structure and per-judge analysis survive the import.
    def _ensure_judge_run(jr_id, evaluation_id, judge_model):
        if not jr_id:
            return None
        if jr_id not in _seen_judge_run_ids:
            exists = (
                db.query(EvaluationJudgeRun.id)
                .filter(EvaluationJudgeRun.id == jr_id)
                .first()
                is not None
            )
            if not exists:
                key = (evaluation_id, judge_model)
                run_index = _jr_index_counter.get(key, 0)
                _jr_index_counter[key] = run_index + 1
                db.add(
                    EvaluationJudgeRun(
                        id=jr_id,
                        evaluation_id=evaluation_id,
                        judge_model_id=judge_model,
                        run_index=run_index,
                        status="completed",
                    )
                )
            _seen_judge_run_ids.add(jr_id)
        return jr_id

    # Create stub users for any referenced user IDs that don't exist locally.
    # This preserves original annotator IDs from the export. Cheap streaming
    # pre-pass over `data` reading only annotator ids (one task at a time).
    import_user_ids = set()
    for item in iter_array(fileobj, "data.item"):
        if isinstance(item, dict):
            for ann in item.get("annotations", []):
                if ann.get("completed_by"):
                    import_user_ids.add(ann["completed_by"])
                if ann.get("reviewed_by"):
                    import_user_ids.add(ann["reviewed_by"])
                if ann.get("withdrawn_by"):
                    import_user_ids.add(ann["withdrawn_by"])
            # Grader identity on human-graded evaluation rows (korrektur):
            # created_by is FK'd to users and is part of the per-cell unique
            # key — dropping it collapses multi-rater grades of the same
            # target into constraint violations.
            for ev in item.get("evaluations", []) or []:
                if isinstance(ev, dict) and ev.get("created_by"):
                    import_user_ids.add(ev["created_by"])
            # Who checked a sheet and who edited or checked it in its log:
            # kept as the person they were, like grading feedback authors.
            for rub in item.get("rubrics", []) or []:
                if isinstance(rub, dict) and rub.get("reviewed_by"):
                    import_user_ids.add(rub["reviewed_by"])
            for rev in item.get("rubric_review_events", []) or []:
                if isinstance(rev, dict) and rev.get("actor_id"):
                    import_user_ids.add(rev["actor_id"])
            for gen in item.get("generations", []) or []:
                if not isinstance(gen, dict):
                    continue
                for ev in gen.get("evaluations", []) or []:
                    if isinstance(ev, dict) and ev.get("created_by"):
                        import_user_ids.add(ev["created_by"])
    # Korrektur comment authors/resolvers and human-eval evaluators are
    # user FKs too; they live in the small top-level blocks.
    for c in data.korrektur_comments or []:
        if isinstance(c, dict):
            for field in ("created_by", "resolved_by"):
                if c.get(field):
                    import_user_ids.add(c[field])
    for fb in data.grading_feedback or []:
        if isinstance(fb, dict) and fb.get("user_id"):
            import_user_ids.add(fb["user_id"])
    for session in data.human_evaluation_sessions or []:
        if isinstance(session, dict) and session.get("evaluator_id"):
            import_user_ids.add(session["evaluator_id"])
    for he_result in data.human_evaluation_results or []:
        if isinstance(he_result, dict) and he_result.get("evaluator_id"):
            import_user_ids.add(he_result["evaluator_id"])
    if import_user_ids:
        created = _create_nested_stub_users(db, import_user_ids)
        if created:
            logger.info(f"Created {created} stub users for imported annotations")

    for item in iter_array(fileobj, "data.item"):
        # The old Pydantic List[Dict] rejected non-dict items with a 422;
        # preserve that now that items are validated one-at-a-time.
        if not isinstance(item, dict):
            raise ImportValidationError(
                422, "Each entry in 'data' must be an object"
            )
        total_items += 1
        # Handle Label Studio format
        task_data = item
        task_meta = data.meta or {}
        annotations_to_import = []
        generations_to_import = []
        task_level_evaluations = []
        rubrics_to_import = []
        review_events_to_import = []
        original_task_id = None
        task_title = None
        task_schedule = import_task_schedule(None)

        # If item has 'data' field, it's Label Studio format
        if isinstance(item, dict) and "data" in item:
            task_data = item["data"]
            original_task_id = item.get("id")  # Store original ID for mapping
            # The task's name sits next to "data", never inside it: a
            # dataset's own "title" field stays data (task_labels).
            task_title = import_task_title(item.get("title"))
            # The task's own schedule, also next to "data".
            task_schedule = _imported_schedule(item, skipped_task_schedules)

            # Merge item meta with global meta, item meta takes precedence
            if "meta" in item and item["meta"]:
                task_meta = {**task_meta, **item["meta"]}

            # Extract annotations if present
            if "annotations" in item and isinstance(item["annotations"], list):
                annotations_to_import = item["annotations"]

            # Extract generations if present (BenGER extension)
            if "generations" in item and isinstance(item["generations"], list):
                generations_to_import = item["generations"]

            # Extract task-level evaluations if present
            if "evaluations" in item and isinstance(item["evaluations"], list):
                task_level_evaluations = item["evaluations"]

            # Extract per-task rubrics (Bewertungsbogen) if present
            if "rubrics" in item and isinstance(item["rubrics"], list):
                rubrics_to_import = item["rubrics"]

            # And their edit and check log
            if isinstance(item.get("rubric_review_events"), list):
                review_events_to_import = item["rubric_review_events"]
        else:
            # A flat row (a parsed CSV line) may carry its variant assignment
            # as JSON text in a "meta.benger_variant" column.
            task_data, flat_meta = lift_flat_meta(item) if _experiments_on() else (item, None)
            if flat_meta:
                task_meta = {**task_meta, **flat_meta}

        # No longer add generation prompts - using generation structure instead (Issue #519)
        # The prompts are now configured at project level via generation_config.prompt_structures

        # Create task with flexible data structure
        task_id = str(uuid.uuid4())

        # Handle inner_id - must be integer, extract from string if possible
        inner_id_value = created_tasks + 1  # Default to sequential numbering
        if original_task_id and isinstance(original_task_id, str):
            # Try to extract numeric part from strings like "task-001"
            numeric_match = re.search(r'\d+', original_task_id)
            if numeric_match:
                try:
                    inner_id_value = int(numeric_match.group())
                except ValueError:
                    pass
        elif isinstance(original_task_id, int):
            inner_id_value = original_task_id

        task = Task(
            id=task_id,
            project_id=project_id,
            data=task_data,
            meta=task_meta,
            inner_id=inner_id_value,  # Integer value for database
            title=task_title,
            **task_schedule,
            source_task_id=_source_task_id(
                item.get("source_task_id"), original_task_id
            ),
        )
        db.add(task)
        created_tasks += 1

        # Store ID mapping for cross-references
        if original_task_id:
            task_id_mapping[original_task_id] = task_id

        # Import per-task rubrics (Bewertungsbogen). Fresh ids; the exported
        # status round-trips (at most one 'active' and one 'second_active'
        # per task can exist in a valid export, matching the partial unique
        # indexes).
        active_rubric_seen: Set[str] = set()
        for rub_data in rubrics_to_import:
            if not isinstance(rub_data, dict) or not isinstance(
                rub_data.get("criteria"), dict
            ):
                continue
            new_rubric_id = str(uuid.uuid4())
            old_rubric_id = rub_data.get("id")
            if isinstance(old_rubric_id, str) and old_rubric_id:
                rubric_id_mapping[old_rubric_id] = new_rubric_id
            rubric_status = _imported_sheet_status(
                rub_data,
                seen=active_rubric_seen,
                review_required=rubric_review_required,
                log_prefix=f"[import {project_id}] task {task_id}",
            )
            # structure / grade_scale round-trip as exported (dict or None);
            # no validation or regeneration on import. total_points is a
            # float since migration 100 (half BE); fall back to 100.0.
            try:
                imported_total = float(rub_data.get("total_points") or 100.0)
            except (TypeError, ValueError):
                imported_total = 100.0
            db.add(
                TaskRubric(
                    id=new_rubric_id,
                    task_id=task_id,
                    project_id=project_id,
                    title=rub_data.get("title"),
                    criteria=rub_data["criteria"],
                    total_points=imported_total,
                    structure=(
                        rub_data.get("structure")
                        if isinstance(rub_data.get("structure"), dict)
                        else None
                    ),
                    grade_scale=(
                        rub_data.get("grade_scale")
                        if isinstance(rub_data.get("grade_scale"), dict)
                        else None
                    ),
                    penalties=_imported_penalties(rub_data, f"[import {project_id}]"),
                    source=rub_data.get("source") or "llm",
                    generator_model_id=rub_data.get("generator_model_id"),
                    prompt_key=rub_data.get("prompt_key"),
                    prompt_version=rub_data.get("prompt_version"),
                    generation_metadata=rub_data.get("generation_metadata"),
                    status=rubric_status,
                    **_review_fields(rub_data, rub_data.get("reviewed_by")),
                    created_by=user_id,
                )
            )
            imported_rubric_ids.append(new_rubric_id)
            created_rubrics += 1

        # The sheets' edit and check log. The person keeps their id (the
        # stub-user pass above created the ones this deployment lacks).
        for rev_data in review_events_to_import:
            review_event = _task_rubric_review_event(
                rev_data,
                project_id=project_id,
                task_id=task_id,
                rubric_id_mapping=rubric_id_mapping,
                actor_id=rev_data.get("actor_id") if isinstance(rev_data, dict) else None,
            )
            if review_event is not None:
                db.add(review_event)
                created_rubric_review_events += 1

        # Import annotations for this task
        for ann_data in annotations_to_import:
            # Issue #964: Convert Label Studio span annotations to BenGER format
            imported_result = convert_from_label_studio_format(ann_data.get("result", []))
            annotation_id = str(uuid.uuid4())
            original_annotation_id = ann_data.get("id")
            if original_annotation_id:
                annotation_id_mapping[original_annotation_id] = annotation_id
            annotation = Annotation(
                id=annotation_id,
                task_id=task_id,
                project_id=project_id,
                result=imported_result,
                completed_by=ann_data.get("completed_by", user_id),
                was_cancelled=ann_data.get("was_cancelled", False),
                ground_truth=ann_data.get("ground_truth", False),
                lead_time=ann_data.get("lead_time"),
                draft=ann_data.get("draft"),
                prediction_scores=ann_data.get("prediction"),
                # Alternating-instruction + AI-assist provenance.
                instruction_variant=ann_data.get("instruction_variant"),
                auto_submitted=ann_data.get("auto_submitted", False),
                submitted_late=bool(ann_data.get("submitted_late", False)),
                ai_assisted=ann_data.get("ai_assisted", False),
                # Review trail.
                reviewed_by=ann_data.get("reviewed_by"),
                reviewed_at=_parse_iso(ann_data.get("reviewed_at")),
                review_result=ann_data.get("review_result"),
                review_annotation=ann_data.get("review_annotation"),
                review_comment=ann_data.get("review_comment"),
                original_result=ann_data.get("original_result"),
                # Withdrawal record (who took the submission back, when, why).
                withdrawn_at=_parse_iso(ann_data.get("withdrawn_at")),
                withdrawn_by=ann_data.get("withdrawn_by"),
                withdrawal_reason=ann_data.get("withdrawal_reason"),
                # Enhanced timing (Issue #1208).
                active_duration_ms=ann_data.get("active_duration_ms"),
                focused_duration_ms=ann_data.get("focused_duration_ms"),
                tab_switches=ann_data.get("tab_switches", 0),
            )
            db.add(annotation)
            created_annotations += 1

            # Import questionnaire response if present (the after_submit answer)
            qr_data = ann_data.get("questionnaire_response")
            if qr_data and isinstance(qr_data, dict) and qr_data.get("result"):
                after_submit = _after_submit_questionnaire(db, project_id)
                db.add(
                    QuestionnaireResponse(
                        id=str(uuid.uuid4()),
                        project_id=project_id,
                        questionnaire_id=after_submit.id,
                        trigger=AFTER_SUBMIT,
                        questionnaire_version=None,
                        config_hash=qr_data.get("config_hash"),
                        user_id=ann_data.get("completed_by", user_id),
                        task_id=task_id,
                        annotation_id=annotation_id,
                        subject_key=f"annotation:{annotation_id}",
                        skipped=False,
                        result=qr_data["result"],
                        **_timestamps(qr_data, "created_at"),
                    )
                )
                created_questionnaire_responses += 1

        # Flush so the new annotation rows land before TaskEvaluation rows
        # FK-reference them (SQLAlchemy's auto-ordering doesn't catch this
        # because there's no ORM relationship declared between the two).
        if annotations_to_import:
            db.flush()

        # Import generations for this task (BenGER extension)
        if generations_to_import:
            # The task row must exist before its generation jobs reference it
            # (migration 140); without a relationship() the flush does not
            # order the two tables by their foreign key.
            db.flush()
            # Create ResponseGeneration records first, one per model and
            # prompt structure, so each imported row keeps the job (and the
            # structure_key) it was generated under.
            model_response_generations: dict = {}
            # Lossless generation import belongs to variant_experiments
            # (core 2.75): off, the rows import as before (one job per
            # model, run indexes renumbered, no telemetry or request record).
            lossless = _experiments_on()

            def _job_key(gen_data: dict) -> tuple:
                structure_key = gen_data.get("structure_key") if lossless else None
                return (
                    gen_data.get("model_id", "unknown"),
                    structure_key if isinstance(structure_key, str) and structure_key else None,
                )

            runs_per_job: dict = {}
            for gen_data in generations_to_import:
                runs_per_job[_job_key(gen_data)] = runs_per_job.get(_job_key(gen_data), 0) + 1

            for gen_data in generations_to_import:
                job_key = _job_key(gen_data)
                if job_key not in model_response_generations:
                    response_gen_id = str(uuid.uuid4())
                    response_generation = ResponseGeneration(
                        id=response_gen_id,
                        task_id=task_id,
                        project_id=project_id,
                        model_id=job_key[0],
                        organization_id=job_organization_id,
                        config_id="import-default",  # Default config for imported data
                        structure_key=job_key[1],
                        status="completed",  # Imported generations are completed
                        responses_generated=runs_per_job[job_key] if lossless else 1,
                        **(
                            {
                                "runs_requested": runs_per_job[job_key],
                                "runs_completed": runs_per_job[job_key],
                            }
                            if lossless
                            else {}
                        ),
                        created_by=user_id,
                        completed_at=datetime.utcnow(),
                    )
                    db.add(response_generation)
                    model_response_generations[job_key] = response_gen_id

            # Now create Generation records with proper generation_id
            # references. Migration 041 made (generation_id, run_index)
            # unique: a row keeps the run_index it carries unless its job
            # already holds it here (then, and for rows without one, it takes
            # the lowest free index).
            run_indexes_per_parent: dict[str, set] = {}

            def _claim(parent_id: str, wanted) -> int:
                taken = run_indexes_per_parent.setdefault(parent_id, set())
                valid = isinstance(wanted, int) and not isinstance(wanted, bool) and wanted >= 0
                if valid and wanted not in taken:
                    index = wanted
                else:
                    index = 0
                    while index in taken:
                        index += 1
                taken.add(index)
                return index

            # Rows that carry a run_index claim theirs first, so a row
            # without one cannot take an index a later row names.
            ordered = (
                sorted(
                    enumerate(generations_to_import),
                    key=lambda item: not isinstance(item[1].get("run_index"), int),
                )
                if lossless
                else list(enumerate(generations_to_import))
            )
            claimed_run_index: dict = {}
            for position, gen_data in ordered:
                parent_id = model_response_generations[_job_key(gen_data)]
                claimed_run_index[position] = _claim(
                    parent_id, gen_data.get("run_index") if lossless else None
                )

            for position, gen_data in enumerate(generations_to_import):
                model_id = gen_data.get("model_id", "unknown")
                response_gen_id = model_response_generations[_job_key(gen_data)]

                new_gen_id = str(uuid.uuid4())
                original_gen_id = gen_data.get("id")
                generation = Generation(
                    id=new_gen_id,
                    generation_id=response_gen_id,  # Link to ResponseGeneration
                    run_index=claimed_run_index[position],
                    task_id=task_id,
                    model_id=model_id,
                    response_content=gen_data.get("response_content", ""),
                    reasoning=gen_data.get("reasoning"),
                    # prompt_id removed in issue #759 - prompts now in project.generation_config (issue #817)
                    case_data=gen_data.get("case_data", json.dumps(task_data)),
                    response_metadata=gen_data.get("response_metadata"),
                    status=gen_data.get("status", "completed"),
                    usage_stats=gen_data.get("usage_stats"),
                    error_message=gen_data.get("error_message"),
                    # Parse provenance + label-config snapshot for full re-import.
                    parse_status=gen_data.get("parse_status", "pending"),
                    parse_error=gen_data.get("parse_error"),
                    parsed_annotation=gen_data.get("parsed_annotation"),
                    parse_metadata=gen_data.get("parse_metadata"),
                    label_config_version=gen_data.get("label_config_version"),
                    label_config_snapshot=gen_data.get("label_config_snapshot"),
                    # Per-call telemetry (seed, finish reason, refusal,
                    # truncation, latency, tokens), the request record and
                    # the format-retry trail, as exported.
                    **(
                        {
                            **_call_telemetry_kwargs(gen_data),
                            **_request_kwargs(gen_data),
                            **_timestamps(gen_data, "created_at"),
                        }
                        if lossless
                        else {}
                    ),
                )
                db.add(generation)
                created_generations += 1

                # Track ID mapping for evaluation import
                if original_gen_id:
                    generation_id_mapping[original_gen_id] = new_gen_id

                # Import generation-nested evaluations. Flush so the new
                # Generation row is in the DB before the FK from
                # TaskEvaluation.generation_id is checked at commit time.
                if gen_data.get("evaluations"):
                    db.flush()
                for eval_data in gen_data.get("evaluations", []):
                    te_id = str(uuid.uuid4())
                    eval_run_id = eval_data.get("evaluation_run_id") or eval_data.get("evaluation_id")
                    new_er_id = evaluation_run_id_mapping.get(eval_run_id, eval_run_id)
                    te = TaskEvaluation(
                        id=te_id,
                        evaluation_id=new_er_id,
                        task_id=task_id,
                        generation_id=new_gen_id,
                        annotation_id=annotation_id_mapping.get(eval_data.get("annotation_id")),
                        field_name=eval_data.get("field_name"),
                        answer_type=eval_data.get("answer_type"),
                        ground_truth=eval_data.get("ground_truth"),
                        prediction=eval_data.get("prediction"),
                        metrics=_remap_rubric_ids(eval_data.get("metrics"), rubric_id_mapping),
                        passed=eval_data.get("passed"),
                        confidence_score=eval_data.get("confidence_score"),
                        error_message=eval_data.get("error_message"),
                        processing_time_ms=eval_data.get("processing_time_ms"),
                        judge_prompts_used=eval_data.get("judge_prompts_used"),
                        raw_reasoning=eval_data.get("raw_reasoning"),
                        raw_output=eval_data.get("raw_output"),
                        **_call_telemetry_kwargs(eval_data),
                        # Grader identity (human korrektur rows); part of the
                        # per-cell unique key. Stub users were pre-created.
                        created_by=eval_data.get("created_by"),
                        # Per-config linkage — config ids are stable strings
                        # (not remapped), so pass through verbatim.
                        evaluation_config_id=eval_data.get("evaluation_config_id"),
                        # Migration 042: forward judge_run_id when the export
                        # carries it (recreating the judge-run row when it
                        # doesn't exist locally). Older exports pre-date the
                        # field; fall back to the synthetic catch-all judge_run
                        # created above (mirrors migration 043's backfill).
                        judge_run_id=_ensure_judge_run(
                            eval_data.get("judge_run_id"),
                            new_er_id,
                            eval_data.get("judge_model"),
                        )
                            or evaluation_run_judge_run.get(new_er_id),  # noqa: E131
                    )
                    db.add(te)
                    created_task_evaluations += 1

        # Import task-level evaluations (annotation/ground-truth evals without
        # generation). Flush so any pending Annotation rows from earlier in this
        # iteration are visible when the TaskEvaluation FK to annotations is
        # validated at commit.
        if task_level_evaluations:
            db.flush()
        for eval_data in task_level_evaluations:
            te_id = str(uuid.uuid4())
            eval_run_id = eval_data.get("evaluation_run_id") or eval_data.get("evaluation_id")
            new_er_id = evaluation_run_id_mapping.get(eval_run_id, eval_run_id)
            te = TaskEvaluation(
                id=te_id,
                evaluation_id=new_er_id,
                task_id=task_id,
                generation_id=None,
                # Map annotation_id through the mapping built during annotation
                # creation; falls back to None if the annotation is not in the
                # payload (the row will then be invisible to per-annotator
                # aggregation but stays attached to the evaluation_run).
                annotation_id=annotation_id_mapping.get(eval_data.get("annotation_id")),
                field_name=eval_data.get("field_name"),
                answer_type=eval_data.get("answer_type"),
                ground_truth=eval_data.get("ground_truth"),
                prediction=eval_data.get("prediction"),
                metrics=_remap_rubric_ids(eval_data.get("metrics"), rubric_id_mapping),
                passed=eval_data.get("passed"),
                confidence_score=eval_data.get("confidence_score"),
                error_message=eval_data.get("error_message"),
                processing_time_ms=eval_data.get("processing_time_ms"),
                judge_prompts_used=eval_data.get("judge_prompts_used"),
                raw_reasoning=eval_data.get("raw_reasoning"),
                raw_output=eval_data.get("raw_output"),
                **_call_telemetry_kwargs(eval_data),
                grading_origin=_grading_origin(eval_data),
                # Grader identity (human korrektur rows); see comment above.
                created_by=eval_data.get("created_by"),
                # Per-config linkage — pass through verbatim (stable strings).
                evaluation_config_id=eval_data.get("evaluation_config_id"),
                # Migration 042: see comment on the generation-attached path above.
                judge_run_id=_ensure_judge_run(
                    eval_data.get("judge_run_id"),
                    new_er_id,
                    eval_data.get("judge_model"),
                )
                    or evaluation_run_judge_run.get(new_er_id),  # noqa: E131
            )
            db.add(te)
            created_task_evaluations += 1

        # Bound peak heap to O(batch): flush each batch of tasks to the DB then
        # detach them from the identity map (downstream cross-references travel
        # via string id maps, not ORM objects — see flush_every).
        flush_every(db, created_tasks, _IMPORT_BATCH)

    # Top-level human-evaluation import (mirrors clone path). Skip silently if
    # the payload doesn't carry any of these arrays — backward-compatible with
    # older exports.
    human_eval_config_id_mapping: Dict[str, str] = {}
    human_eval_session_id_mapping: Dict[str, str] = {}
    for cfg in (data.human_evaluation_configs or []):
        new_cfg_id = str(uuid.uuid4())
        old_cfg_id = cfg.get("id")
        if old_cfg_id:
            human_eval_config_id_mapping[old_cfg_id] = new_cfg_id
        db.add(HumanEvaluationConfig(
            id=new_cfg_id,
            task_id=task_id_mapping.get(cfg.get("task_id"), cfg.get("task_id")),
            evaluation_project_id=cfg.get("evaluation_project_id"),
            evaluator_count=cfg.get("evaluator_count", 3),
            randomization_seed=cfg.get("randomization_seed"),
            blinding_enabled=cfg.get("blinding_enabled", True),
            include_human_responses=cfg.get("include_human_responses", False),
            status=cfg.get("status", "pending"),
        ))

    for session in (data.human_evaluation_sessions or []):
        new_session_id = str(uuid.uuid4())
        old_session_id = session.get("id")
        if old_session_id:
            human_eval_session_id_mapping[old_session_id] = new_session_id
        db.add(HumanEvaluationSession(
            id=new_session_id,
            project_id=project_id,
            evaluator_id=session.get("evaluator_id", user_id),
            session_type=session.get("session_type", "likert"),
            items_evaluated=session.get("items_evaluated", 0),
            total_items=session.get("total_items"),
            status=session.get("status", "active"),
            session_config=session.get("session_config"),
        ))

    for result in (data.human_evaluation_results or []):
        cfg_id = human_eval_config_id_mapping.get(result.get("config_id"))
        if not cfg_id:
            continue  # orphan result without a mapped config
        db.add(HumanEvaluationResult(
            id=str(uuid.uuid4()),
            config_id=cfg_id,
            task_id=task_id_mapping.get(result.get("task_id"), result.get("task_id")),
            response_id=result.get("response_id"),
            evaluator_id=result.get("evaluator_id"),
            correctness_score=result.get("correctness_score", 0),
            completeness_score=result.get("completeness_score", 0),
            style_score=result.get("style_score", 0),
            usability_score=result.get("usability_score", 0),
            comments=result.get("comments"),
            evaluation_time_seconds=result.get("evaluation_time_seconds"),
        ))

    for ranking in (data.preference_rankings or []):
        session_id = human_eval_session_id_mapping.get(ranking.get("session_id"))
        if not session_id:
            continue
        db.add(PreferenceRanking(
            id=str(uuid.uuid4()),
            session_id=session_id,
            task_id=task_id_mapping.get(ranking.get("task_id"), ranking.get("task_id")),
            response_a_id=ranking.get("response_a_id"),
            response_b_id=ranking.get("response_b_id"),
            winner=ranking.get("winner", "tie"),
            confidence=ranking.get("confidence"),
            reasoning=ranking.get("reasoning"),
            time_spent_seconds=ranking.get("time_spent_seconds"),
        ))

    for likert in (data.likert_scale_evaluations or []):
        session_id = human_eval_session_id_mapping.get(likert.get("session_id"))
        if not session_id:
            continue
        db.add(LikertScaleEvaluation(
            id=str(uuid.uuid4()),
            session_id=session_id,
            task_id=task_id_mapping.get(likert.get("task_id"), likert.get("task_id")),
            response_id=likert.get("response_id"),
            dimension=likert.get("dimension"),
            rating=likert.get("rating", 0),
            comment=likert.get("comment"),
            time_spent_seconds=likert.get("time_spent_seconds"),
        ))

    # Korrektur threaded comments (parents first, then replies, so parent_id can
    # be remapped without forward references).
    comment_id_mapping: Dict[str, str] = {}
    comments_payload = list(data.korrektur_comments or [])
    comments_payload.sort(key=lambda c: 1 if c.get("parent_id") else 0)
    for c in comments_payload:
        target_type = c.get("target_type")
        old_target_id = c.get("target_id")
        new_target_id: Any = old_target_id
        if target_type == "annotation":
            new_target_id = annotation_id_mapping.get(old_target_id, old_target_id)
        elif target_type == "generation":
            new_target_id = generation_id_mapping.get(old_target_id, old_target_id)
        elif target_type == "evaluation":
            # We don't track per-row TaskEvaluation id mapping (rows get fresh
            # UUIDs); leave as-is so the user can re-link manually if needed.
            # Most korrektur comments target annotations.
            new_target_id = old_target_id
        new_id = str(uuid.uuid4())
        old_id = c.get("id")
        if old_id:
            comment_id_mapping[old_id] = new_id
        db.add(KorrekturComment(
            id=new_id,
            project_id=project_id,
            task_id=task_id_mapping.get(c.get("task_id"), c.get("task_id")),
            target_type=target_type,
            target_id=new_target_id,
            parent_id=comment_id_mapping.get(c.get("parent_id")),
            text=c.get("text", ""),
            highlight_start=c.get("highlight_start"),
            highlight_end=c.get("highlight_end"),
            highlight_text=c.get("highlight_text"),
            highlight_label=c.get("highlight_label"),
            highlight_field=c.get("highlight_field"),
            is_resolved=c.get("is_resolved", False),
            resolved_at=_parse_iso(c.get("resolved_at")),
            resolved_by=c.get("resolved_by"),
            edited_at=_parse_iso(c.get("edited_at")),
            created_by=c.get("created_by", user_id),
        ))

    # Grading feedback (a solver's thumbs/comment ON a grading). Unlike every
    # other FK here the author is NEVER replaced by the importing user: this is
    # an opinion bound to an identity, and the stub-user pass above materializes
    # authors this deployment doesn't know, so the row keeps its own author.
    # A row whose submission didn't come along is dropped rather than dangled.
    created_grading_feedback = 0
    seen_feedback: set = set()
    for fb in data.grading_feedback or []:
        if not isinstance(fb, dict):
            continue
        author_id = fb.get("user_id")
        new_task_id = task_id_mapping.get(fb.get("task_id"))
        new_annotation_id = annotation_id_mapping.get(fb.get("annotation_id"))
        source = fb.get("grading_source")
        if not author_id or not new_task_id or not new_annotation_id:
            continue
        if source not in _GRADING_FEEDBACK_SOURCES:
            continue
        # Whitespace-only text is empty, the same normalization the write path
        # applies; a row with neither a rating nor text carries no opinion.
        comment = (fb.get("comment") or "").strip() or None
        if fb.get("rating") is None and comment is None:
            continue  # ck_grading_feedback_not_empty
        key = (author_id, new_annotation_id, source)
        if key in seen_feedback:
            continue  # uq_grading_feedback_user_annotation_source
        seen_feedback.add(key)
        db.add(GradingFeedback(
            id=str(uuid.uuid4()),
            project_id=project_id,
            task_id=new_task_id,
            annotation_id=new_annotation_id,
            user_id=author_id,
            grading_source=source,
            evaluation_run_id=evaluation_run_id_mapping.get(
                fb.get("evaluation_run_id")
            ),
            judge_model_id=fb.get("judge_model_id"),
            grade_points=fb.get("grade_points"),
            passed=fb.get("passed"),
            rating=fb.get("rating"),
            comment=comment,
            context=fb.get("context"),
        ))
        created_grading_feedback += 1

    _remap_imported_rubric_links(db, imported_rubric_ids, rubric_id_mapping)
    _enforce_linked_exam_task_limit(db, project_id)
    designs.finalize()
    relabelled = relabel_legacy_imports(db, project_id)

    # Commit everything atomically
    result = _commit(db, {
        **designs.stats(),
        **_relabel_stats(relabelled),
        "created_tasks": created_tasks,
        "created_annotations": created_annotations,
        "created_generations": created_generations,
        "created_questionnaire_responses": created_questionnaire_responses,
        "created_rubrics": created_rubrics,
        "created_rubric_review_events": created_rubric_review_events,
        "created_evaluation_runs": created_evaluation_runs,
        "created_task_evaluations": created_task_evaluations,
        "created_grading_feedback": created_grading_feedback,
        "total_items": total_items,
        "skipped_task_schedules": skipped_task_schedules,
        "project_id": project_id,
        "task_id_mapping": task_id_mapping,  # Return mapping for debugging/reference
    }, before_commit)

    # Update report data section after task import (Issue #770). Best-effort:
    # lazy-import so a worker that can't import report_service still finishes.
    try:
        from report_service import update_report_data_section

        update_report_data_section(db, project_id)
        logger.info(f"✅ Updated report data section for project {project_id}")
    except Exception as e:
        logger.error(f"Failed to update report data section: {e}")
        # Don't fail the import operation

    return result


# Delimiters for the tabular import formats. ``txt`` is handled separately
# (one task per non-blank line, no header row).
_TABULAR_DELIMITERS = {"csv": ",", "tsv": "\t"}


@_variant_errors_as_import_errors
def run_tabular_import(
    db,
    project_id: str,
    fileobj,
    user_id: str,
    fmt: str,
    progress_cb=None,
    before_commit: BeforeCommit = None,
) -> dict:
    """Import a plain tabular file (csv/tsv/txt) as tasks into an existing project.

    The cloud-import flow's tabular arm: each data row becomes one ``Task``
    whose ``data`` maps the trimmed header names to the row's cell values
    (missing cells → ``""``); for ``txt`` every non-blank line becomes
    ``{"text": <line>}``. Same conventions as ``run_nested_import``: uuid4 task
    ids, sequential ``inner_id``, ``_IMPORT_BATCH`` flush/expunge batching, and
    a single commit at the end (the caller owns rollback on failure). A
    gzip-compressed body is inflated transparently; a UTF-8 BOM is consumed
    (``utf-8-sig``). ``progress_cb(created_tasks)``, when given, fires once per
    flushed batch. ``before_commit``: see the module docstring.

    Raises ``ImportValidationError(422)`` for an empty file, a header row with
    no usable column names, an unknown ``fmt``, or a body that isn't valid
    UTF-8.
    """
    if fmt not in ("csv", "tsv", "txt"):
        raise ImportValidationError(422, f"Unsupported tabular format '{fmt}'")

    fileobj = _maybe_decompress(fileobj)

    # utf-8-sig eats a leading BOM (Excel CSVs); newline="" is the csv-module
    # contract for correct quoted-newline handling.
    text_stream = io.TextIOWrapper(fileobj, encoding="utf-8-sig", newline="")

    created_tasks = 0
    total_rows = 0
    try:
        if fmt == "txt":
            for line in text_stream:
                if not line.strip():
                    continue
                total_rows += 1
                db.add(
                    Task(
                        id=str(uuid.uuid4()),
                        project_id=project_id,
                        data={"text": line.rstrip("\r\n")},
                        meta={},
                        inner_id=created_tasks + 1,
                    )
                )
                created_tasks += 1
                flush_every(db, created_tasks, _IMPORT_BATCH)
                if progress_cb is not None and created_tasks % _IMPORT_BATCH == 0:
                    progress_cb(created_tasks)
            if created_tasks == 0:
                raise ImportValidationError(422, "File contains no non-blank lines")
        else:
            reader = csv.reader(text_stream, delimiter=_TABULAR_DELIMITERS[fmt])
            headers = None
            for row in reader:
                if headers is None:
                    headers = [h.strip() for h in row]
                    if not any(headers):
                        raise ImportValidationError(
                            422, "Header row contains no column names"
                        )
                    continue
                if not row or not any(cell.strip() for cell in row):
                    continue  # skip fully-blank rows
                total_rows += 1
                data = {
                    header: (row[idx] if idx < len(row) else "")
                    for idx, header in enumerate(headers)
                    if header
                }
                # A "meta.benger_variant" column holds the row's variant assignment.
                data, flat_meta = lift_flat_meta(data) if _experiments_on() else (data, None)
                db.add(
                    Task(
                        id=str(uuid.uuid4()),
                        project_id=project_id,
                        data=data,
                        meta=flat_meta or {},
                        inner_id=created_tasks + 1,
                    )
                )
                created_tasks += 1
                flush_every(db, created_tasks, _IMPORT_BATCH)
                if progress_cb is not None and created_tasks % _IMPORT_BATCH == 0:
                    progress_cb(created_tasks)
            if headers is None:
                raise ImportValidationError(422, "File is empty")
    except UnicodeDecodeError:
        raise ImportValidationError(422, "File is not valid UTF-8")
    finally:
        # Detach so the wrapper's GC never closes the caller-owned spool.
        text_stream.detach()

    _enforce_linked_exam_task_limit(db, project_id)

    # Commit everything atomically (single end commit, like run_nested_import).
    result = _commit(db, {
        "created_tasks": created_tasks,
        "total_items": total_rows,
        "project_id": project_id,
        "format": fmt,
    }, before_commit)
    if progress_cb is not None:
        progress_cb(created_tasks)

    # Update report data section after task import (Issue #770). Best-effort,
    # mirroring run_nested_import.
    try:
        from report_service import update_report_data_section

        update_report_data_section(db, project_id)
    except Exception as e:
        logger.error(f"Failed to update report data section: {e}")

    return result


class _FullImportContext:
    """Mutable shared state threaded through the per-entity insert helpers.

    The comprehensive importer remaps every FK from the export's old ids to the
    freshly-minted ids of the imported project. ``id_mappings`` holds those
    old→new dicts; ``task_counter``/``te_seen``/``comment_id_mapping`` are the
    running counters/lookup the passes mutate. Extracted so the legacy multi-pass
    importer (``run_full_project_import``) and the single-pass NDJSON importer
    (``run_ndjson_import``) drive the *same* insert logic — multi-pass calls a
    helper once per array element, single-pass calls it once per typed line.
    """

    __slots__ = (
        "db",
        "user_id",
        "new_project_id",
        "id_mappings",
        "user_email_to_id",
        "task_counter",
        "te_seen",
        "comment_id_mapping",
        "catchall_judge_runs",
        "matched_user_ids",
        "grading_feedback_seen",
        "questionnaire_by_trigger",
        "questionnaire_subjects_seen",
        "active_rubric_tasks",
        "second_active_rubric_tasks",
        "imported_rubric_ids",
        "rubric_graph_sheets",
        "rubric_flush_pending",
        "rubric_graphs",
        "rubric_review_required",
        "rubric_review_events",
        "grading_review_events",
        "active_annotation_keys",
        "skipped_annotations",
        "skipped_task_schedules",
        "stub_users_created",
        "assignment_keys",
        "model_id_map",
        "run_indexes",
        "organization_id",
        "variant_designs",
    )

    def __init__(self, db, user_id: str, model_id_map: Optional[Dict[str, str]] = None):
        self.db = db
        self.user_id = user_id
        # Source-deployment model id -> model id on this deployment (see
        # _map_model). Custom models get a random id per deployment, so a
        # benchmark run only lands under the right model through this map.
        self.model_id_map: Dict[str, str] = dict(model_id_map or {})
        # New generation-job id -> run indexes its imported children hold
        # (uq_generations_parent_run_index), see _claim_run_index.
        self.run_indexes: Dict[str, Set[int]] = {}
        self.new_project_id: Optional[str] = None
        # The file's variant designs (_ImportDesigns), once the target
        # project is known.
        self.variant_designs: Optional["_ImportDesigns"] = None
        # Organization of the project the rows land in (the org a create-new
        # import names, the target project's org for a merge; None for a
        # private project): the org imported generation jobs are attributed to.
        self.organization_id: Optional[str] = None
        self.id_mappings: Dict[str, Dict] = {
            "projects": {},
            "tasks": {},
            "users": {},
            "annotations": {},
            "predictions": {},
            "generations": {},
            "response_generations": {},
            "prompts": {},
            "task_assignments": {},
            "evaluations": {},
            "judge_runs": {},
            "evaluation_metrics": {},
            "human_evaluation_configs": {},
            "human_evaluation_sessions": {},
            "human_evaluation_results": {},
            "preference_rankings": {},
            "likert_scale_evaluations": {},
            "post_annotation_responses": {},
            # Questionnaires (old id -> new) and their answers (old id -> new).
            "questionnaires": {},
            "questionnaire_responses": {},
            # old task_evaluation id -> new, for the Korrektur answers' links.
            "task_evaluations": {},
            # old task_rubric id -> new. Filled before any grading is imported
            # so `_insert_task_evaluation` can repoint `details.rubric_id`.
            "task_rubrics": {},
        }
        # New task ids that already received an active Bewertungsbogen,
        # and a second active one.
        self.active_rubric_tasks: Set[str] = set()
        self.second_active_rubric_tasks: Set[str] = set()
        # The sheets this import inserted (_remap_imported_rubric_links).
        self.imported_rubric_ids: List[str] = []
        # Per sheet this import inserted (new id): its task, the current
        # graph revision its export names and what the import has stored of
        # its graph so far (_insert_task_rubric_graph).
        self.rubric_graph_sheets: Dict[str, dict] = {}
        # Sheets added since the last flush: a graph row needs its sheet in
        # the database (the trigger that sets graph_revision_id updates it).
        self.rubric_flush_pending = False
        # Imported task_rubric_graphs rows.
        self.rubric_graphs = 0
        # The target project requires a confirmed check before a sheet is
        # active (set by the imports into an existing project).
        self.rubric_review_required = False
        # Imported task_rubric_review_events rows.
        self.rubric_review_events = 0
        # Imported grading_review_events rows.
        self.grading_review_events = 0
        self.user_email_to_id: Dict[str, str] = {}
        # Old->new user ids that matched a REAL user of this deployment by
        # email. `id_mappings["users"]` cannot answer that question: its
        # fallback points unknown authors at the importing user, which is fine
        # for authorship of a comment but would silently re-attribute an
        # opinion (see _insert_grading_feedback).
        self.matched_user_ids: Dict[str, str] = {}
        self.grading_feedback_seen: set = set()
        # Questionnaire trigger -> new questionnaire id, and the
        # (questionnaire, user, subject) keys already imported (unique).
        self.questionnaire_by_trigger: Dict[str, str] = {}
        self.questionnaire_subjects_seen: Set[tuple] = set()
        # (new task id, new user id) of imported active annotations. Several
        # exported accounts can map to the same user (the importer fallback),
        # and the table allows one such row per pair
        # (uq_annotations_active_task_user); a second one would fail the
        # import.
        self.active_annotation_keys: Set[tuple] = set()
        # Answers dropped because their author collapsed onto a user who
        # already holds the task's active annotation. Reported in the stats.
        self.skipped_annotations = 0
        # Imported tasks whose own schedule was left out (_imported_schedule).
        self.skipped_task_schedules: List[dict] = []
        # Placeholder accounts created for exported users unknown here.
        self.stub_users_created = 0
        # (new task id, new user id, target type, new target id) of imported
        # task assignments, task-level and item-level alike, for the same
        # reason: the partial unique indexes on task_assignments allow one row
        # per key.
        self.assignment_keys: Set[tuple] = set()
        self.task_counter = 1
        self.te_seen = 0
        self.comment_id_mapping: Dict[str, str] = {}
        # evaluation_run new-id -> synthetic catch-all judge-run id. Lazily
        # populated when a task_evaluation references no (or an unmapped)
        # judge_run_id, mirroring migration 043's NOT NULL backfill.
        self.catchall_judge_runs: Dict[str, str] = {}


# Placeholder accounts for exported users this deployment does not know.
# `.invalid` is reserved (RFC 2606) and never resolves, so the address can
# never receive mail; the mail client refuses it as well. The local part is
# the SOURCE user id, which makes the placeholder deterministic (a second
# import of the same export reuses it) and lets you look the person up on the
# deployment the export came from.
STUB_EMAIL_DOMAIN = "imported.invalid"
# Not a bcrypt hash, so no password ever verifies against it.
_STUB_PASSWORD_HASH = "!imported-placeholder"
_STUB_ID_SAFE = re.compile(r"[^a-z0-9-]")


def is_stub_email(email: Optional[str]) -> bool:
    """True for the address of a placeholder account created by an import."""
    return bool(email) and email.strip().lower().endswith("@" + STUB_EMAIL_DOMAIN)


def _exported_alias(user_data: dict) -> Optional[str]:
    """The pseudonym an exported user record carries, if any.

    A masked record predating the explicit ``pseudonym`` key holds it in
    ``name``. An unmasked ``name`` is the person's real name and is never used.
    """
    if "pseudonym" in user_data:
        alias = user_data.get("pseudonym")
    elif user_data.get("masked") is True:
        alias = user_data.get("name")
        # The neutral label of an account without a pseudonym is no alias.
        if isinstance(alias, str) and alias == masked_name(user_id=user_data.get("id")):
            alias = None
    else:
        alias = None
    alias = alias.strip() if isinstance(alias, str) else ""
    return alias[:100] or None


@contextmanager
def _placeholder_users_connection(db):
    """A connection that writes placeholder accounts in a short transaction
    of their own, committed when the block ends.

    An import runs in one long transaction and commits at its very end. A
    placeholder inserted inside it would hold its unique index entries
    (username, email, id) uncommitted for the whole import, and a second
    import of an export sharing that author would wait on them until the
    worker's ``lock_timeout`` cancels it with ``LockNotAvailable`` (Kolibri-1
    benchmark, K4). Committed on its own, the placeholder is visible to every
    import at once; a concurrent insert of the same one waits only for this
    short transaction and then finds it (``ON CONFLICT DO NOTHING``).

    So a placeholder outlives an import that fails afterwards. It is inert (no
    password that verifies, no organization), and the next import of the same
    export reuses it, because its identity is derived from the source user id.

    A session bound to a Connection instead of an Engine (the API test
    fixtures run each test in one outer transaction) cannot open a second
    transaction; there the rows go into a savepoint of the caller's own.
    """
    bind = db.get_bind()
    if isinstance(bind, Engine):
        with bind.begin() as conn:
            yield conn
    else:
        with db.begin_nested():
            yield db.connection()


def _create_nested_stub_users(db, user_ids: Set[str]) -> int:
    """Create the stub accounts a nested (task) import references by id and
    this deployment lacks; returns how many this call created.

    Written through :func:`_placeholder_users_connection`, in id order so two
    imports creating overlapping sets wait for each other in one direction
    only and cannot deadlock.
    """
    users = User.__table__
    created = 0
    with _placeholder_users_connection(db) as conn:
        existing = set(
            conn.execute(select(users.c.id).where(users.c.id.in_(user_ids))).scalars()
        )
        for uid in sorted(user_ids - existing):
            for label in (uid[:8], _STUB_ID_SAFE.sub("-", uid.lower())[:64]):
                inserted = conn.execute(
                    pg_insert(users)
                    .values(
                        id=uid,
                        username=f"imported-{label}",
                        email=f"imported-{label}@import.local",
                        name=f"Imported User {uid[:8]}",
                        email_verified=True,
                    )
                    .on_conflict_do_nothing()
                    .returning(users.c.id)
                ).first()
                if inserted is not None:
                    created += 1
                    break
                if conn.execute(select(users.c.id).where(users.c.id == uid)).first():
                    break  # a concurrent import created it
                # Another account holds the short label (ids sharing their
                # first 8 characters); the full id is unique.
    return created


def _get_or_create_stub_user(ctx: _FullImportContext, user_data: dict) -> str:
    """Placeholder for an exported user that exists nowhere on this deployment.

    Pseudonymous on purpose: the export carries the person's name and email,
    and neither belongs on a deployment they never signed up to. The
    placeholder shows the pseudonym the person already has where the export
    came from (the label other users see there anyway), or a neutral label
    when the export carries none. The account cannot log in, is in no
    organization, and stays active so the imported work still shows up
    wherever users are listed (leaderboards, Korrektur).

    Written in its own short transaction (:func:`_placeholder_users_connection`)
    so concurrent imports sharing the author do not block each other.
    """
    old_user_id = user_data.get("id")
    key = _STUB_ID_SAFE.sub("-", str(old_user_id).strip().lower())[:64]
    email = f"{key}@{STUB_EMAIL_DOMAIN}"
    alias = _exported_alias(user_data)
    users = User.__table__
    by_email = select(users.c.id, users.c.pseudonym).where(
        func.lower(users.c.email) == email
    )

    with _placeholder_users_connection(ctx.db) as conn:
        # `users.pseudonym` is unique: a local account may hold the same one.
        # The label still shows through `name`; only the column stays empty.
        alias_is_free = bool(alias) and (
            conn.execute(
                select(users.c.id)
                .where(users.c.pseudonym == alias, func.lower(users.c.email) != email)
                .limit(1)
            ).first()
            is None
        )

        stub = conn.execute(by_email).first()
        if stub is None:
            # The second attempt drops the pseudonym, for the case that a
            # concurrent import gave it to another placeholder meanwhile.
            for pseudonym in dict.fromkeys([alias if alias_is_free else None, None]):
                inserted = conn.execute(
                    pg_insert(users)
                    .values(
                        id=str(uuid.uuid4()),
                        username=f"imported_{key}",
                        email=email,
                        name=alias or masked_name(user_id=key),
                        pseudonym=pseudonym,
                        use_pseudonym=True,
                        hashed_password=_STUB_PASSWORD_HASH,
                        is_active=True,
                        is_superadmin=False,
                        email_verified=False,
                    )
                    .on_conflict_do_nothing()
                    .returning(users.c.id)
                ).first()
                if inserted is not None:
                    ctx.stub_users_created += 1
                    return inserted.id
                stub = conn.execute(by_email).first()
                if stub is not None:
                    break  # a concurrent import created it
            if stub is None:
                raise RuntimeError(
                    f"placeholder account {email} conflicts with an existing account"
                )

        # An earlier import (an export without pseudonyms) left a neutral
        # label; take the pseudonym over now that one is on offer.
        if alias and not stub.pseudonym:
            take_over = update(users).where(users.c.id == stub.id)
            try:
                with conn.begin_nested():
                    if alias_is_free:
                        conn.execute(
                            select(users.c.id)
                            .where(users.c.id == stub.id)
                            .with_for_update(nowait=True)
                        )
                    conn.execute(
                        take_over.values(
                            name=alias, pseudonym=alias if alias_is_free else None
                        )
                    )
            except (IntegrityError, OperationalError) as exc:
                if isinstance(exc, OperationalError) and (
                    getattr(exc.orig, "pgcode", None) != "55P03"
                ):
                    raise
                # Taken by another account meanwhile, or the placeholder is in
                # use by an open import; keep the label only (a no-key update).
                conn.execute(take_over.values(name=alias))
        return stub.id


def _insert_user(ctx: _FullImportContext, user_data: dict) -> None:
    """Map an exported user onto exactly one user of this deployment.

    The mapping is 1:1 by construction, which is what keeps authorship intact:
    two exported authors collapsing onto one account lose all but one answer
    per task (one active annotation per task and user) and merge their grades.

    1. Same id: the same account. The id is the primary key and never changes,
       whereas an email can, so this is what makes an export re-import onto
       the right people on the deployment it came from. A foreign id is a
       random UUID and simply is not found elsewhere.
    2. Same email: the same person with an account on both deployments.
    3. Neither: a placeholder under the person's exported pseudonym
       (``_get_or_create_stub_user``).
    """
    old_user_id = user_data.get("id", str(uuid.uuid4()))
    email = user_data.get("email")

    matched_id = None
    if isinstance(old_user_id, str) and old_user_id:
        matched_id = ctx.db.query(User.id).filter(User.id == old_user_id).scalar()
    if matched_id is None and email:
        matched_id = (
            ctx.db.query(User.id)
            .filter(func.lower(User.email) == email.strip().lower())
            .scalar()
        )
    if matched_id is None:
        matched_id = _get_or_create_stub_user(ctx, {**user_data, "id": old_user_id})

    ctx.id_mappings["users"][old_user_id] = matched_id
    # Identity is preserved either way (a real account or its own
    # placeholder), never re-attributed to the importer.
    ctx.matched_user_ids[old_user_id] = matched_id
    if email:
        ctx.user_email_to_id[email] = matched_id


def _source_task_id(exported_source, exported_id) -> Optional[str]:
    """What an imported task records as its origin: the origin the export
    already carried (so repeated imports keep pointing at the first task),
    else the exported task's own id. Label Studio's integer ids name no
    BenGER task and are not kept."""
    for candidate in (exported_source, exported_id):
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def _map_model(ctx: _FullImportContext, model_id):
    """``model_id`` translated through the import's ``model_id_map``; ids the
    map does not name pass through unchanged."""
    if isinstance(model_id, str):
        return ctx.model_id_map.get(model_id, model_id)
    return model_id


def _map_eval_metadata_models(ctx: _FullImportContext, eval_metadata):
    """A run's ``eval_metadata`` with the model ids it records (the models
    in scope and graded) translated through ``model_id_map``, so a merged
    run names this instance's models like its rows do."""
    if not ctx.model_id_map or not isinstance(eval_metadata, dict):
        return eval_metadata
    mapped = dict(eval_metadata)
    for key in ("model_ids", "planned_model_ids", "evaluated_model_ids"):
        if isinstance(mapped.get(key), list):
            mapped[key] = [_map_model(ctx, m) for m in mapped[key]]
    if "evaluated_model_id" in mapped:
        mapped["evaluated_model_id"] = _map_model(ctx, mapped["evaluated_model_id"])
    if isinstance(mapped.get(RELABEL_HISTORY_KEY), list):
        mapped[RELABEL_HISTORY_KEY] = [
            _map_relabel_entry(ctx, entry) for entry in mapped[RELABEL_HISTORY_KEY]
        ]
    return mapped


def _map_relabel_entry(ctx: _FullImportContext, entry):
    """A ``relabel_history`` entry with its labels translated, so a revert
    on this instance restores this instance's model ids."""
    if not isinstance(entry, dict):
        return entry
    mapped = dict(entry)
    superseded = mapped.get("superseded")
    if isinstance(superseded, dict):
        mapped["superseded"] = {
            **superseded,
            "model_id": _map_model(ctx, superseded.get("model_id")),
            "eval_metadata": _map_eval_metadata_models(
                ctx, superseded.get("eval_metadata")
            ),
        }
    applied = mapped.get("applied")
    if isinstance(applied, dict):
        applied = dict(applied)
        for key in ("model_id", "evaluated_model_id"):
            if key in applied:
                applied[key] = _map_model(ctx, applied[key])
        if isinstance(applied.get("evaluated_model_ids"), list):
            applied["evaluated_model_ids"] = [
                _map_model(ctx, m) for m in applied["evaluated_model_ids"]
            ]
        mapped["applied"] = applied
    return mapped


def _timestamps(data: dict, *names: str) -> dict:
    """The exported timestamps ``names`` that parse, as constructor kwargs.

    Absent or unparsable values are left out rather than passed as None, so
    a NOT NULL column keeps its server default (an older export carries no
    timestamp, or only some of them)."""
    out = {}
    for name in names:
        value = _parse_iso(data.get(name))
        if value is not None:
            out[name] = value
    return out


# Per-LLM-call flag columns (migration 040), NOT NULL with a server default of
# false: an absent or null value keeps the default.
_CALL_TELEMETRY_FLAGS = ("truncated", "refusal")


def _call_telemetry_kwargs(data: dict) -> dict:
    out = {}
    for name in CALL_TELEMETRY_FIELDS:
        value = data.get(name)
        if value is None and name in _CALL_TELEMETRY_FLAGS:
            continue
        out[name] = value
    return out


_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _schedules_on() -> bool:
    """Whether the import runs with the task_schedules flag: the job opens a
    ``feature_flags.scope`` with the requester's answer, other callers fall
    back to their request or task context."""
    from feature_flags.registry import TASK_SCHEDULES
    from feature_flags.scope import scoped_flag

    return scoped_flag(TASK_SCHEDULES)


def _imported_schedule(item, skipped: List[dict]) -> Dict[str, Any]:
    """The schedule columns of an imported task. While task_schedules is off
    the task inherits the project's window and limit, so the extension
    packages that only read the project's values never disagree with it;
    a schedule left out that way is listed in ``skipped``."""
    schedule = import_task_schedule(item)
    if _schedules_on() or (
        schedule["window_mode"] is None and schedule["time_limit_mode"] is None
    ):
        return schedule
    skipped.append({"source_task_id": item.get("id"), "title": item.get("title")})
    return import_task_schedule(None)


def _experiments_on() -> bool:
    """Whether the import runs with the variant_experiments flag (core
    2.69): the job opens a ``feature_flags.scope`` with the requester's
    answer, other callers fall back to their request or task context. Off,
    the CSV ``meta.benger_variant`` column stays a data column, the merge
    does not compare variant assignments and generations import as before
    lossless generation import existed. Variant designs import either way:
    only files from projects that have them carry them, and their tasks'
    assignments need them."""
    from feature_flags.registry import VARIANT_EXPERIMENTS
    from feature_flags.scope import scoped_flag

    return scoped_flag(VARIANT_EXPERIMENTS)


def _request_kwargs(data: dict) -> dict:
    """The request record and format-retry columns (migration 143) of an
    exported generation, as constructor kwargs.

    The hash is recomputed from an imported record, so a stored hash always
    belongs to the stored record; without a record only a well-formed hash
    is kept. Absent flags keep the column default.
    """
    from ai_services.request_capture import request_sha256

    out: dict = {}
    record = data.get("request_record")
    if isinstance(record, dict):
        out["request_record"] = record
        out["request_sha256"] = request_sha256(record)
    else:
        sha = data.get("request_sha256")
        if isinstance(sha, str) and _SHA256_HEX.match(sha):
            out["request_sha256"] = sha
    first = data.get("first_response_content")
    if isinstance(first, str):
        out["first_response_content"] = first
    retried = data.get("retried")
    if isinstance(retried, bool):
        out["retried"] = retried
    return out


def _insert_variant_design(ctx: _FullImportContext, doc: dict) -> None:
    doc = {k: v for k, v in doc.items() if k != "_type"}
    ctx.variant_designs.add(doc)


def _insert_task(ctx: _FullImportContext, task_data: dict) -> None:
    old_task_id = task_data.get("id", str(uuid.uuid4()))
    new_task_id = str(uuid.uuid4())
    ctx.id_mappings["tasks"][old_task_id] = new_task_id

    created_by = ctx.id_mappings["users"].get(task_data.get("created_by"), ctx.user_id)
    updated_by = ctx.id_mappings["users"].get(task_data.get("updated_by"))

    new_task = Task(
        id=new_task_id,
        project_id=ctx.new_project_id,
        source_task_id=_source_task_id(task_data.get("source_task_id"), task_data.get("id")),
        inner_id=ctx.task_counter,  # Recalculate inner IDs
        title=import_task_title(task_data.get("title")),
        **_imported_schedule(task_data, ctx.skipped_task_schedules),
        data=task_data.get("data", {}),
        meta=task_data.get("meta"),
        created_by=created_by,
        updated_by=updated_by,
        is_labeled=task_data.get("is_labeled", False),
        total_annotations=task_data.get("total_annotations", 0),
        cancelled_annotations=task_data.get("cancelled_annotations", 0),
        comment_count=task_data.get("comment_count", 0),
        unresolved_comment_count=task_data.get("unresolved_comment_count", 0),
        comment_authors=task_data.get("comment_authors"),
        file_upload_id=task_data.get("file_upload_id"),
        **_timestamps(task_data, "created_at", "updated_at", "last_comment_updated_at"),
    )

    ctx.db.add(new_task)
    ctx.task_counter += 1


def _insert_task_rubric(ctx: _FullImportContext, rubric_data: dict) -> None:
    """Import one Bewertungsbogen row of the comprehensive or NDJSON format.

    Those formats carry rubrics as flat records keyed by ``task_id`` (the
    per-task nested format nests them under their task instead). Until these
    helpers existed neither format carried rubrics at all, so a full project
    export lost every Bewertungsbogen and orphaned every grading scored
    against one.

    Fresh id, remembered in ``id_mappings["task_rubrics"]`` so gradings
    imported after it are pointed at this row, not at the source deployment's.
    """
    task_id = ctx.id_mappings["tasks"].get(rubric_data.get("task_id"))
    if not task_id or not isinstance(rubric_data.get("criteria"), dict):
        return

    new_id = str(uuid.uuid4())
    old_id = rubric_data.get("id")
    if isinstance(old_id, str) and old_id:
        ctx.id_mappings["task_rubrics"][old_id] = new_id

    # total_points is a float since migration 100 (half BE); fall back to 100.
    try:
        total = float(rubric_data.get("total_points") or 100.0)
    except (TypeError, ValueError):
        total = 100.0

    seen = {
        status
        for status, tasks in (
            ("active", ctx.active_rubric_tasks),
            ("second_active", ctx.second_active_rubric_tasks),
        )
        if task_id in tasks
    }
    status = _imported_sheet_status(
        rubric_data,
        seen=seen,
        review_required=ctx.rubric_review_required,
        log_prefix=f"[import {ctx.new_project_id}] task {task_id}",
    )
    if status == "active":
        ctx.active_rubric_tasks.add(task_id)
    elif status == "second_active":
        ctx.second_active_rubric_tasks.add(task_id)

    ctx.db.add(
        TaskRubric(
            id=new_id,
            task_id=task_id,
            project_id=ctx.new_project_id,
            title=rubric_data.get("title"),
            criteria=rubric_data["criteria"],
            total_points=total,
            structure=(
                rubric_data.get("structure")
                if isinstance(rubric_data.get("structure"), dict)
                else None
            ),
            grade_scale=(
                rubric_data.get("grade_scale")
                if isinstance(rubric_data.get("grade_scale"), dict)
                else None
            ),
            penalties=_imported_penalties(rubric_data, f"[import {ctx.new_project_id}]"),
            source=rubric_data.get("source") or "llm",
            generator_model_id=rubric_data.get("generator_model_id"),
            prompt_key=rubric_data.get("prompt_key"),
            prompt_version=rubric_data.get("prompt_version"),
            generation_metadata=rubric_data.get("generation_metadata"),
            status=status,
            # Who checked it follows the person (or NULL), never the importer.
            **_review_fields(
                rubric_data, ctx.matched_user_ids.get(rubric_data.get("reviewed_by"))
            ),
            created_by=ctx.id_mappings["users"].get(
                rubric_data.get("created_by"), ctx.user_id
            ),
            **_timestamps(rubric_data, "created_at", "updated_at"),
        )
    )
    ctx.imported_rubric_ids.append(new_id)
    exported_head = rubric_data.get("graph_revision_id")
    ctx.rubric_graph_sheets[new_id] = {
        "old_id": old_id,
        "task_id": task_id,
        "exported_head": exported_head if is_revision_id(exported_head) else None,
        "version": 0,
        "head": None,
    }
    ctx.rubric_flush_pending = True


def _imported_penalties(rubric_data: dict, where: str) -> Optional[dict]:
    """The penalty lines of an exported sheet in their stored form.

    Unlike the outline, which is imported as exported, the lines are
    validated: the graders apply them and the grade is computed from them,
    so a document that breaks the contract (a hand-edited export) is left
    out, with a warning, rather than stored. An anchor must name a step of
    the sheet's own outline (a sheet without one takes no anchors). ``None``
    when the sheet has none (every export before the column existed).
    """
    penalties = rubric_data.get("penalties")
    if penalties is None:
        return None
    structure = rubric_data.get("structure")
    if not isinstance(structure, dict):
        structure = {}
    errors = validate_penalties(penalties, structure)
    if errors:
        logger.warning(
            f"{where} sheet {rubric_data.get('id')!r}: dropping its penalty lines, "
            f"which break the contract: {'; '.join(errors)}"
        )
        return None
    return normalize_penalties(penalties, structure)


def _activation_needs_check(review_required: bool, rubric_data: dict) -> bool:
    """True when an exported active sheet may not stay active in the target
    project, which requires a confirmed check the sheet does not have."""
    return review_required and rubric_data.get("review_state") != REVIEW_STATE_CONFIRMED


#: The statuses of which a task has at most one sheet (the partial unique
#: indexes ux_task_rubrics_one_active and ux_task_rubrics_one_second_active).
_ACTIVE_SHEET_STATUSES = ("active", "second_active")


def _imported_sheet_status(
    rubric_data: dict, *, seen: Set[str], review_required: bool, log_prefix: str
) -> str:
    """The status an exported sheet is imported with.

    A valid export has at most one active and one second active sheet per
    task. A malformed one must not abort the whole import on those indexes:
    the first of each status is kept and the rest become candidates, as
    does an unchecked active sheet in a project that requires the check.
    ``seen`` holds the active statuses the task already received and is
    updated."""
    status = rubric_data.get("status") or "candidate"
    if status not in _ACTIVE_SHEET_STATUSES:
        return status
    old_id = rubric_data.get("id")
    if _activation_needs_check(review_required, rubric_data):
        logger.warning(
            f"{log_prefix}: the project requires a confirmed check; importing "
            f"unchecked {old_id!r} as candidate"
        )
        return "candidate"
    if status in seen:
        logger.warning(
            f"{log_prefix} carries more than one {status} Bewertungsbogen; "
            f"importing {old_id!r} as candidate"
        )
        return "candidate"
    seen.add(status)
    return status


def _review_fields(rubric_data: dict, reviewed_by: Optional[str]) -> dict:
    """The check-step columns of an imported sheet (absent in older exports)."""
    review_state = rubric_data.get("review_state")
    return {
        "review_state": review_state if isinstance(review_state, str) else None,
        "reviewed_at": _parse_iso(rubric_data.get("reviewed_at")),
        "reviewed_by": reviewed_by,
    }


def _task_rubric_review_event(
    data: Any,
    *,
    project_id: str,
    task_id: Optional[str],
    rubric_id_mapping: Dict[str, str],
    actor_id: Optional[str],
) -> Optional[TaskRubricReviewEvent]:
    """One imported ``task_rubric_review_events`` row, or None to skip it.

    Fresh id; ``rubric_id`` is pointed at the imported sheet (NULL when that
    sheet did not come along, as after its deletion). A row without its task
    or without an event name is dropped. The JSON columns round-trip as
    exported.
    """
    if not isinstance(data, dict) or not task_id:
        return None
    event = data.get("event")
    if not isinstance(event, str) or not event:
        return None
    values = {field: data.get(field) for field in TASK_RUBRIC_REVIEW_EVENT_FIELDS}
    if not isinstance(values["duration_seconds"], int) or isinstance(
        values["duration_seconds"], bool
    ):
        values["duration_seconds"] = None
    return TaskRubricReviewEvent(
        **values,
        id=str(uuid.uuid4()),
        project_id=project_id,
        task_id=task_id,
        rubric_id=rubric_id_mapping.get(data.get("rubric_id")),
        actor_id=actor_id,
        **_timestamps(data, "created_at"),
    )


def _insert_task_rubric_review_event(ctx: _FullImportContext, data: dict) -> None:
    """Import one entry of the sheets' edit and check log (comprehensive or
    NDJSON format; after the sheets, whose id mapping it reads). The person
    follows ``matched_user_ids`` (the same account, the same person by email,
    or their own placeholder), else NULL: a check is never attributed to
    whoever runs the import."""
    if not isinstance(data, dict):
        return
    review_event = _task_rubric_review_event(
        data,
        project_id=ctx.new_project_id,
        task_id=ctx.id_mappings["tasks"].get(data.get("task_id")),
        rubric_id_mapping=ctx.id_mappings["task_rubrics"],
        actor_id=ctx.matched_user_ids.get(data.get("actor_id")),
    )
    if review_event is not None:
        ctx.db.add(review_event)
        ctx.rubric_review_events += 1


def _imported_graph_values(data: dict, last_version: int) -> Tuple[Optional[dict], Optional[str]]:
    """The columns of an exported ``task_rubric_graphs`` row as the import
    stores it, else ``(None, why not)``.

    The document must be a valid envelope (``validate_graph_document``: its
    revision id is recomputed, so a hand-edited graph is not stored under
    the id of another content) and the row must follow the sheet's last
    imported row (``version`` greater than ``last_version``): the rows are
    inserted in file order and the database takes the last one as the
    sheet's current graph. The envelope columns and ``document_sha256`` are
    taken from the document again, never from the exported columns.
    """
    document = data.get("document")
    errors = validate_graph_document(document)
    if errors:
        return None, "; ".join(errors)
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version <= last_version:
        return None, f"version {version!r} does not follow version {last_version}"
    change = data.get("change") or CHANGE_RECORDED
    if change not in TASK_RUBRIC_GRAPH_CHANGES:
        return None, f"unknown change {change!r}"
    grade_scale = data.get("grade_scale")
    revision = document["revision"]
    return {
        "version": version,
        "change": change,
        "contract": document["contract"],
        "scoring_version": document["scoring_version"],
        "revision_id": revision["revision_id"],
        "parent_revision": revision.get("parent_revision"),
        "document_sha256": sha256_of(document),
        "document": document,
        "grade_scale": grade_scale if isinstance(grade_scale, dict) else None,
    }, None


def _insert_task_rubric_graph(ctx: _FullImportContext, data: dict) -> None:
    """Import one solution graph revision of a sheet (comprehensive or
    NDJSON format; after the sheets, whose id mapping it reads).

    Only the rows of a sheet this import inserted are stored: a row whose
    sheet did not come along (a deleted candidate) is left out, and so is a
    row of a sheet a merge matched to one the project already has, which
    keeps its own history. The rows keep their number, how they came to be,
    their key and when they were written; the person follows
    ``matched_user_ids``, else NULL. A row that is not a valid envelope or
    does not follow the sheet's previous row is left out with a warning.
    """
    if not isinstance(data, dict):
        return
    rubric_id = ctx.id_mappings["task_rubrics"].get(data.get("rubric_id"))
    sheet = ctx.rubric_graph_sheets.get(rubric_id) if rubric_id else None
    if sheet is None:
        return
    values, problem = _imported_graph_values(data, sheet["version"])
    if values is None:
        logger.warning(
            f"[import {ctx.new_project_id}] sheet {sheet['old_id']!r}: dropping its "
            f"graph revision {data.get('version')!r}: {problem}"
        )
        return
    if ctx.rubric_flush_pending:
        ctx.db.flush()
        ctx.rubric_flush_pending = False
    row = TaskRubricGraph(
        rubric_id=rubric_id,
        task_id=sheet["task_id"],
        project_id=ctx.new_project_id,
        actor_id=ctx.matched_user_ids.get(data.get("actor_id")),
        **values,
        **_timestamps(data, "created_at"),
    )
    ctx.db.add(row)
    # One row per INSERT, in file order: the trigger that keeps the sheet's
    # graph_revision_id takes the last inserted row as its current graph.
    ctx.db.flush()
    ctx.db.expunge(row)
    sheet["version"] = values["version"]
    sheet["head"] = values["revision_id"]
    ctx.rubric_graphs += 1


def _warn_missing_graph_heads(ctx: _FullImportContext) -> None:
    """Log each imported sheet whose stored current graph is not the one its
    export names (``graph_revision_id``): its revisions were left out, or
    the export predates them. The sheet keeps the outline it was exported
    with."""
    for sheet in ctx.rubric_graph_sheets.values():
        if sheet["exported_head"] and sheet["head"] != sheet["exported_head"]:
            logger.warning(
                f"[import {ctx.new_project_id}] sheet {sheet['old_id']!r} is graded on "
                f"graph revision {sheet['exported_head']}, but the import stored "
                f"{sheet['head'] or 'no graph'} as its current revision"
            )


def _insert_grading_review_event(ctx: _FullImportContext, data: dict) -> None:
    """Import one entry of the gradings' review history (comprehensive or
    NDJSON format; after the gradings, whose id mapping it reads). Fresh id;
    the task must have come along, the grading and the submission are
    pointed at their imported rows (NULL when they did not come along, as
    after their deletion). The person follows ``matched_user_ids`` (the same
    account, the same person by email, or their own placeholder), else
    NULL: a review is never attributed to whoever runs the import. The same
    holds for the people its review snapshots name (the person columns,
    core 2.97); an export from before 2.97 still has them inside
    ``review_before`` / ``review_after`` or ``diff``, and they move to their
    columns the same way. The JSON columns otherwise round-trip as exported."""
    if not isinstance(data, dict):
        return
    task_id = ctx.id_mappings["tasks"].get(data.get("task_id"))
    event = data.get("event")
    if not task_id or not isinstance(event, str) or not event:
        return
    values = {field: data.get(field) for field in GRADING_REVIEW_EVENT_FIELDS}
    people = {
        column: ctx.matched_user_ids.get(data.get(column))
        for column in GRADING_REVIEW_PERSON_FIELDS
    }
    for json_column in ("review_before", "review_after", "context"):
        values[json_column], named = split_review_people(values[json_column])
        for key, source_id in named.items():
            column = GRADING_REVIEW_PERSON_COLUMNS.get((json_column, key))
            if column and people[column] is None:
                people[column] = ctx.matched_user_ids.get(source_id)
    values["diff"], named = split_diff_people(values["diff"])
    for column, source_id in named.items():
        if people[column] is None:
            people[column] = ctx.matched_user_ids.get(source_id)
    ctx.db.add(
        GradingReviewEvent(
            **values,
            **people,
            id=str(uuid.uuid4()),
            project_id=ctx.new_project_id,
            task_id=task_id,
            task_evaluation_id=ctx.id_mappings["task_evaluations"].get(
                data.get("task_evaluation_id")
            ),
            annotation_id=ctx.id_mappings["annotations"].get(data.get("annotation_id")),
            actor_id=ctx.matched_user_ids.get(data.get("actor_id")),
            **_timestamps(data, "created_at"),
        )
    )
    ctx.grading_review_events += 1


def _insert_annotation(ctx: _FullImportContext, annotation_data: dict) -> None:
    old_annotation_id = annotation_data.get("id", str(uuid.uuid4()))
    new_annotation_id = str(uuid.uuid4())
    ctx.id_mappings["annotations"][old_annotation_id] = new_annotation_id

    task_id = ctx.id_mappings["tasks"].get(annotation_data.get("task_id"))
    completed_by = ctx.id_mappings["users"].get(
        annotation_data.get("completed_by"), ctx.user_id
    )
    if task_id and not annotation_data.get("was_cancelled", False):
        key = (task_id, completed_by)
        if key in ctx.active_annotation_keys:
            # Two exported authors collapsed onto one user (the importer
            # fallback). Keep the first answer; the rest cannot be stored
            # under the same user, and rows pointing at them lose the link.
            logger.warning(
                f"[import {ctx.new_project_id}] skipping annotation "
                f"{old_annotation_id!r}: user {completed_by} already has an "
                f"active annotation on task {task_id}"
            )
            del ctx.id_mappings["annotations"][old_annotation_id]
            ctx.skipped_annotations += 1
            return
        ctx.active_annotation_keys.add(key)
    if task_id:  # Only import if task exists
        # Issue #964: Convert Label Studio span annotations to BenGER format
        imported_result = convert_from_label_studio_format(
            annotation_data.get("result", [])
        )
        new_annotation = Annotation(
            id=new_annotation_id,
            task_id=task_id,
            project_id=ctx.new_project_id,
            result=imported_result,
            draft=annotation_data.get("draft"),
            was_cancelled=annotation_data.get("was_cancelled", False),
            lead_time=annotation_data.get("lead_time"),
            completed_by=completed_by,
            ground_truth=annotation_data.get("ground_truth", False),
            prediction_scores=annotation_data.get("prediction_scores"),
            # Enhanced timing (Issue #1208)
            active_duration_ms=annotation_data.get("active_duration_ms"),
            focused_duration_ms=annotation_data.get("focused_duration_ms"),
            tab_switches=annotation_data.get("tab_switches", 0),
            # Alternating-instruction + AI-assist provenance.
            instruction_variant=annotation_data.get("instruction_variant"),
            auto_submitted=annotation_data.get("auto_submitted", False),
            submitted_late=bool(annotation_data.get("submitted_late", False)),
            ai_assisted=annotation_data.get("ai_assisted", False),
            # Review trail.
            reviewed_by=ctx.id_mappings["users"].get(
                annotation_data.get("reviewed_by"),
                annotation_data.get("reviewed_by"),
            ),
            reviewed_at=_parse_iso(annotation_data.get("reviewed_at")),
            review_result=annotation_data.get("review_result"),
            review_annotation=annotation_data.get("review_annotation"),
            review_comment=annotation_data.get("review_comment"),
            original_result=annotation_data.get("original_result"),
            # Withdrawal record (who took the submission back, when, why).
            withdrawn_at=_parse_iso(annotation_data.get("withdrawn_at")),
            withdrawn_by=ctx.id_mappings["users"].get(
                annotation_data.get("withdrawn_by"),
                annotation_data.get("withdrawn_by"),
            ),
            withdrawal_reason=annotation_data.get("withdrawal_reason"),
            **_timestamps(annotation_data, "created_at", "updated_at"),
        )

        ctx.db.add(new_annotation)


def _insert_response_generation(ctx: _FullImportContext, resp_gen_data: dict) -> None:
    old_resp_gen_id = resp_gen_data.get("id", str(uuid.uuid4()))
    new_resp_gen_id = str(uuid.uuid4())
    ctx.id_mappings["response_generations"][old_resp_gen_id] = new_resp_gen_id

    task_id = ctx.id_mappings["tasks"].get(resp_gen_data.get("task_id"))
    created_by = ctx.id_mappings["users"].get(resp_gen_data.get("created_by"), ctx.user_id)

    if task_id:  # Only import if task exists
        new_resp_gen = ResponseGeneration(
            id=new_resp_gen_id,
            # The generation grid, the job list, evaluation scoping and the
            # project summaries all find a job by its project.
            project_id=ctx.new_project_id,
            task_id=task_id,
            model_id=_map_model(ctx, resp_gen_data.get("model_id")),
            # Attributed to the org of the project the job lands in, never to
            # the org the file names.
            organization_id=ctx.organization_id,
            config_id=resp_gen_data.get("config_id"),
            structure_key=resp_gen_data.get("structure_key"),
            status=resp_gen_data.get("status", "completed"),
            responses_generated=resp_gen_data.get("responses_generated", 0),
            # Older exports lack the run counters: one run per job.
            runs_requested=_setting(resp_gen_data, "runs_requested", 1),
            runs_completed=_setting(resp_gen_data, "runs_completed", 0),
            runs_failed=_setting(resp_gen_data, "runs_failed", 0),
            error_message=resp_gen_data.get("error_message"),
            failure_details=resp_gen_data.get("failure_details"),
            failure_reasoning=resp_gen_data.get("failure_reasoning"),
            failed_attempts=resp_gen_data.get("failed_attempts"),
            result=resp_gen_data.get("result"),
            prompt_used=resp_gen_data.get("prompt_used"),
            parameters=resp_gen_data.get("parameters"),
            generation_metadata=resp_gen_data.get("generation_metadata"),
            created_by=created_by,
            **_timestamps(resp_gen_data, "created_at", "started_at", "completed_at"),
        )

        ctx.db.add(new_resp_gen)


def _claim_run_index(ctx: _FullImportContext, parent_id: str, wanted) -> int:
    """The exported run index of a generation, unless its job already holds
    it here; then (and for exports that predate the field, which carry none)
    the lowest free one. Two children of one job on the same index would fail
    the whole import on uq_generations_parent_run_index."""
    taken = ctx.run_indexes.setdefault(parent_id, set())
    valid = isinstance(wanted, int) and not isinstance(wanted, bool) and wanted >= 0
    if valid and wanted not in taken:
        index = wanted
    else:
        index = 0
        while index in taken:
            index += 1
    taken.add(index)
    return index


def _insert_generation(ctx: _FullImportContext, generation_data: dict) -> None:
    old_generation_id = generation_data.get("id", str(uuid.uuid4()))
    new_generation_id = str(uuid.uuid4())
    ctx.id_mappings["generations"][old_generation_id] = new_generation_id

    task_id = ctx.id_mappings["tasks"].get(generation_data.get("task_id"))
    generation_id = ctx.id_mappings["response_generations"].get(
        generation_data.get("generation_id")
    )
    # prompt_id removed in issue #759 - prompts now in project.generation_config (issue #817)

    if task_id and generation_id:  # Only import if required relations exist
        new_generation = Generation(
            id=new_generation_id,
            generation_id=generation_id,
            task_id=task_id,
            model_id=_map_model(ctx, generation_data.get("model_id")),
            # prompt_id removed in issue #759 - prompts now in project.generation_config (issue #817)
            case_data=generation_data.get("case_data"),
            response_content=generation_data.get("response_content"),
            reasoning=generation_data.get("reasoning"),
            usage_stats=generation_data.get("usage_stats"),
            response_metadata=generation_data.get("response_metadata"),
            status=generation_data.get("status", "completed"),
            error_message=generation_data.get("error_message"),
            # Parse provenance + label-config snapshot.
            parse_status=generation_data.get("parse_status", "pending"),
            parse_error=generation_data.get("parse_error"),
            parsed_annotation=generation_data.get("parsed_annotation"),
            parse_metadata=generation_data.get("parse_metadata"),
            label_config_version=generation_data.get("label_config_version"),
            label_config_snapshot=generation_data.get("label_config_snapshot"),
            run_index=_claim_run_index(
                ctx, generation_id, generation_data.get("run_index")
            ),
            **_call_telemetry_kwargs(generation_data),
            **(_request_kwargs(generation_data) if _experiments_on() else {}),
            **_timestamps(generation_data, "created_at"),
        )

        ctx.db.add(new_generation)


def _insert_evaluation(ctx: _FullImportContext, evaluation_data: dict) -> None:
    old_evaluation_id = evaluation_data.get("id", str(uuid.uuid4()))
    new_evaluation_id = str(uuid.uuid4())
    ctx.id_mappings["evaluations"][old_evaluation_id] = new_evaluation_id

    created_by = ctx.id_mappings["users"].get(
        evaluation_data.get("created_by"), ctx.user_id
    )

    new_evaluation = EvaluationRun(
        id=new_evaluation_id,
        project_id=ctx.new_project_id,
        task_id=ctx.id_mappings["tasks"].get(evaluation_data.get("task_id")),
        model_id=_map_model(ctx, evaluation_data.get("model_id")),
        evaluation_type_ids=evaluation_data.get("evaluation_type_ids", []),
        metrics=evaluation_data.get("metrics", {}),
        eval_metadata=_map_eval_metadata_models(ctx, evaluation_data.get("eval_metadata")),
        status=evaluation_data.get("status", "completed"),
        error_message=evaluation_data.get("error_message"),
        samples_evaluated=evaluation_data.get("samples_evaluated"),
        # Without it the evaluation detail page never loads the samples.
        has_sample_results=_setting(evaluation_data, "has_sample_results", False),
        created_by=created_by,
        # The leaderboard's period filters read created_at and its
        # "last evaluated" reads completed_at.
        **_timestamps(evaluation_data, "created_at", "completed_at"),
    )

    ctx.db.add(new_evaluation)


def _insert_evaluation_metric(ctx: _FullImportContext, metric_data: dict) -> None:
    old_metric_id = metric_data.get("id", str(uuid.uuid4()))
    new_metric_id = str(uuid.uuid4())
    ctx.id_mappings["evaluation_metrics"][old_metric_id] = new_metric_id

    evaluation_id = ctx.id_mappings["evaluations"].get(metric_data.get("evaluation_id"))

    if evaluation_id:  # Only import if evaluation exists
        new_metric = EvaluationRunMetric(
            id=new_metric_id,
            evaluation_id=evaluation_id,
            evaluation_type_id=metric_data.get("evaluation_type_id"),
            value=metric_data.get("value", 0.0),
            **_timestamps(metric_data, "created_at"),
        )

        ctx.db.add(new_metric)


def _insert_evaluation_judge_run(ctx: _FullImportContext, jr_data: dict) -> None:
    # Recreate the per-judge-run child (migration 042) so TaskEvaluation.judge_run_id
    # (NOT NULL since 043) can be remapped to a real row in the imported project.
    evaluation_id = ctx.id_mappings["evaluations"].get(jr_data.get("evaluation_id"))
    if not evaluation_id:  # parent evaluation run wasn't imported; skip
        return
    old_jr_id = jr_data.get("id", str(uuid.uuid4()))
    new_jr_id = str(uuid.uuid4())
    ctx.id_mappings["judge_runs"][old_jr_id] = new_jr_id
    ctx.db.add(EvaluationJudgeRun(
        id=new_jr_id,
        evaluation_id=evaluation_id,
        judge_model_id=_map_model(ctx, jr_data.get("judge_model_id")),
        run_index=jr_data.get("run_index", 0),
        status=jr_data.get("status", "completed"),
        samples_evaluated=jr_data.get("samples_evaluated"),
        error_message=jr_data.get("error_message"),
        metric_parameters_snapshot=jr_data.get("metric_parameters_snapshot"),
        **_timestamps(jr_data, "started_at", "completed_at"),
    ))


def _get_or_create_catchall_judge_run(
    ctx: _FullImportContext, evaluation_id: str
) -> str:
    # Legacy exports (and any task_evaluation whose judge_run_id didn't resolve)
    # have no judge-run row to attach to. Mirror migration 043's backfill: one
    # synthetic catch-all judge run per evaluation run, created on first need.
    existing = ctx.catchall_judge_runs.get(evaluation_id)
    if existing:
        return existing
    jr_id = _add_catchall_judge_run(ctx.db, evaluation_id)
    ctx.catchall_judge_runs[evaluation_id] = jr_id
    return jr_id


def _map_grader(ctx: _FullImportContext, old_user_id: Optional[str]) -> Optional[str]:
    """Remap the grader of a human-graded evaluation row.

    ``created_by`` is FK'd to users, so the exported id only exists on the
    deployment it came from; written as-is, importing anywhere else failed the
    whole job on the FK. NULL stays NULL: it marks an automated (LLM judge)
    row, and turning it into a user would make the row read as a human grade.
    """
    if not old_user_id:
        return None
    return ctx.id_mappings["users"].get(old_user_id, ctx.user_id)


def _insert_task_evaluation(ctx: _FullImportContext, te_data: dict) -> None:
    # te_seen counts every row in the payload (imported or skipped) to reproduce
    # the old len(import_data["task_evaluations"]) stat without holding the array.
    ctx.te_seen += 1
    new_te_id = str(uuid.uuid4())
    if te_data.get("id"):
        ctx.id_mappings["task_evaluations"][te_data["id"]] = new_te_id

    evaluation_id = ctx.id_mappings["evaluations"].get(te_data.get("evaluation_id"))
    task_id = ctx.id_mappings["tasks"].get(te_data.get("task_id"))
    generation_id = ctx.id_mappings["generations"].get(te_data.get("generation_id"))

    if evaluation_id and task_id:
        # Resolve judge_run_id (NOT NULL since migration 043). Prefer the
        # remapped real judge run exported alongside the task_evaluation; fall
        # back to a synthetic catch-all when the payload carried no judge_run_id
        # or referenced one that wasn't imported (legacy exports).
        judge_run_id = (
            ctx.id_mappings["judge_runs"].get(te_data.get("judge_run_id"))
            if te_data.get("judge_run_id") else None
        )
        if judge_run_id is None:
            judge_run_id = _get_or_create_catchall_judge_run(ctx, evaluation_id)

        new_te = TaskEvaluation(
            id=new_te_id,
            evaluation_id=evaluation_id,
            task_id=task_id,
            generation_id=generation_id,
            annotation_id=ctx.id_mappings["annotations"].get(
                te_data.get("annotation_id")
            ),
            field_name=te_data.get("field_name"),
            answer_type=te_data.get("answer_type"),
            ground_truth=te_data.get("ground_truth"),
            prediction=te_data.get("prediction"),
            metrics=_remap_rubric_ids(te_data.get("metrics"), ctx.id_mappings["task_rubrics"]),
            passed=te_data.get("passed"),
            confidence_score=te_data.get("confidence_score"),
            error_message=te_data.get("error_message"),
            processing_time_ms=te_data.get("processing_time_ms"),
            judge_prompts_used=te_data.get("judge_prompts_used"),
            raw_reasoning=te_data.get("raw_reasoning"),
            grading_origin=_grading_origin(te_data),
            judge_run_id=judge_run_id,
            # Per-config linkage — config ids are stable strings, not remapped.
            evaluation_config_id=te_data.get("evaluation_config_id"),
            created_by=_map_grader(ctx, te_data.get("created_by")),
            # The judge's raw answer and the call telemetry of this row.
            raw_output=te_data.get("raw_output"),
            **_call_telemetry_kwargs(te_data),
            **_timestamps(te_data, "created_at", "updated_at"),
        )

        ctx.db.add(new_te)


def _insert_human_evaluation_config(ctx: _FullImportContext, config_data: dict) -> None:
    old_config_id = config_data.get("id", str(uuid.uuid4()))
    new_config_id = str(uuid.uuid4())
    ctx.id_mappings["human_evaluation_configs"][old_config_id] = new_config_id

    task_id = ctx.id_mappings["tasks"].get(config_data.get("task_id"))

    if task_id:  # Only import if task exists
        new_config = HumanEvaluationConfig(
            id=new_config_id,
            task_id=task_id,
            evaluation_project_id=config_data.get("evaluation_project_id"),
            evaluator_count=config_data.get("evaluator_count", 3),
            randomization_seed=config_data.get("randomization_seed"),
            blinding_enabled=config_data.get("blinding_enabled", True),
            include_human_responses=config_data.get("include_human_responses", False),
            status=config_data.get("status", "pending"),
            **_timestamps(config_data, "created_at", "updated_at"),
        )

        ctx.db.add(new_config)


def _insert_human_evaluation_session(ctx: _FullImportContext, session_data: dict) -> None:
    old_session_id = session_data.get("id", str(uuid.uuid4()))
    new_session_id = str(uuid.uuid4())
    ctx.id_mappings["human_evaluation_sessions"][old_session_id] = new_session_id

    evaluator_id = ctx.id_mappings["users"].get(
        session_data.get("evaluator_id"), ctx.user_id
    )

    new_session = HumanEvaluationSession(
        id=new_session_id,
        project_id=ctx.new_project_id,
        evaluator_id=evaluator_id,
        session_type=session_data.get("session_type", "likert"),
        items_evaluated=session_data.get("items_evaluated", 0),
        total_items=session_data.get("total_items"),
        status=session_data.get("status", "active"),
        session_config=session_data.get("session_config"),
        **_timestamps(session_data, "created_at", "updated_at", "completed_at"),
    )

    ctx.db.add(new_session)


def _insert_human_evaluation_result(ctx: _FullImportContext, result_data: dict) -> None:
    old_result_id = result_data.get("id", str(uuid.uuid4()))
    new_result_id = str(uuid.uuid4())
    ctx.id_mappings["human_evaluation_results"][old_result_id] = new_result_id

    config_id = ctx.id_mappings["human_evaluation_configs"].get(result_data.get("config_id"))
    task_id = ctx.id_mappings["tasks"].get(result_data.get("task_id"))

    if config_id:  # Only import if config exists
        new_result = HumanEvaluationResult(
            id=new_result_id,
            config_id=config_id,
            task_id=task_id,
            response_id=result_data.get("response_id"),
            evaluator_id=result_data.get("evaluator_id"),
            correctness_score=result_data.get("correctness_score", 3),
            completeness_score=result_data.get("completeness_score", 3),
            style_score=result_data.get("style_score", 3),
            usability_score=result_data.get("usability_score", 3),
            comments=result_data.get("comments"),
            evaluation_time_seconds=result_data.get("evaluation_time_seconds"),
            **_timestamps(result_data, "created_at"),
        )

        ctx.db.add(new_result)


def _insert_preference_ranking(ctx: _FullImportContext, ranking_data: dict) -> None:
    old_ranking_id = ranking_data.get("id", str(uuid.uuid4()))
    new_ranking_id = str(uuid.uuid4())
    ctx.id_mappings["preference_rankings"][old_ranking_id] = new_ranking_id

    session_id = ctx.id_mappings["human_evaluation_sessions"].get(
        ranking_data.get("session_id")
    )
    task_id = ctx.id_mappings["tasks"].get(ranking_data.get("task_id"))

    if session_id and task_id:  # Only import if both exist
        new_ranking = PreferenceRanking(
            id=new_ranking_id,
            session_id=session_id,
            task_id=task_id,
            response_a_id=ranking_data.get("response_a_id"),
            response_b_id=ranking_data.get("response_b_id"),
            winner=ranking_data.get("winner", "tie"),
            confidence=ranking_data.get("confidence"),
            reasoning=ranking_data.get("reasoning"),
            time_spent_seconds=ranking_data.get("time_spent_seconds"),
            **_timestamps(ranking_data, "created_at"),
        )

        ctx.db.add(new_ranking)


def _insert_likert_scale_evaluation(ctx: _FullImportContext, likert_data: dict) -> None:
    old_likert_id = likert_data.get("id", str(uuid.uuid4()))
    new_likert_id = str(uuid.uuid4())
    ctx.id_mappings["likert_scale_evaluations"][old_likert_id] = new_likert_id

    session_id = ctx.id_mappings["human_evaluation_sessions"].get(likert_data.get("session_id"))
    task_id = ctx.id_mappings["tasks"].get(likert_data.get("task_id"))

    if session_id and task_id:  # Only import if both exist
        new_likert = LikertScaleEvaluation(
            id=new_likert_id,
            session_id=session_id,
            task_id=task_id,
            response_id=likert_data.get("response_id"),
            dimension=likert_data.get("dimension", "overall"),
            rating=likert_data.get("rating", 3),
            comment=likert_data.get("comment"),
            time_spent_seconds=likert_data.get("time_spent_seconds"),
            **_timestamps(likert_data, "created_at"),
        )

        ctx.db.add(new_likert)


def _insert_korrektur_comment(ctx: _FullImportContext, c: dict) -> None:
    """Insert one Korrektur comment. Relies on parents being inserted before
    replies (the caller streams roots first, then replies) so ``parent_id`` can
    be remapped via ``comment_id_mapping`` without a forward reference.
    """
    target_type = c.get("target_type")
    old_target_id = c.get("target_id")
    new_target_id: Any = old_target_id
    if target_type == "annotation":
        new_target_id = ctx.id_mappings["annotations"].get(old_target_id, old_target_id)
    elif target_type == "generation":
        new_target_id = ctx.id_mappings["generations"].get(old_target_id, old_target_id)
    elif target_type == "evaluation":
        # Per-row TaskEvaluation mapping isn't tracked; leave as-is.
        new_target_id = old_target_id
    new_id = str(uuid.uuid4())
    old_id = c.get("id")
    if old_id:
        ctx.comment_id_mapping[old_id] = new_id
    new_task_id = ctx.id_mappings["tasks"].get(c.get("task_id"))
    if not new_task_id:
        return
    ctx.db.add(KorrekturComment(
        id=new_id,
        project_id=ctx.new_project_id,
        task_id=new_task_id,
        target_type=target_type,
        target_id=new_target_id,
        parent_id=ctx.comment_id_mapping.get(c.get("parent_id")),
        text=c.get("text", ""),
        highlight_start=c.get("highlight_start"),
        highlight_end=c.get("highlight_end"),
        highlight_text=c.get("highlight_text"),
        highlight_label=c.get("highlight_label"),
        highlight_field=c.get("highlight_field"),
        is_resolved=c.get("is_resolved", False),
        resolved_at=_parse_iso(c.get("resolved_at")),
        resolved_by=ctx.id_mappings["users"].get(
            c.get("resolved_by"), c.get("resolved_by")
        ),
        edited_at=_parse_iso(c.get("edited_at")),
        created_by=ctx.id_mappings["users"].get(
            c.get("created_by"), ctx.user_id
        ),
        **_timestamps(c, "created_at", "updated_at"),
    ))


def _insert_grading_feedback(ctx: _FullImportContext, fb: dict) -> None:
    """Insert one grading-feedback row — or skip it.

    Feedback is an OPINION bound to an identity, so the author is the one FK
    here that is never remapped to the importing user: the row follows its own
    author (``matched_user_ids``: the same account, the same person by email,
    or that author's own placeholder). A thumbs-down silently re-attributed to
    whoever ran the import would poison the very analysis the table exists
    for - and an anonymous row is not an option either (``user_id`` is NOT
    NULL, and one row per (user, annotation, source) is what the unique index
    expects). An author missing from the export's users block is dropped.

    Skips rows whose submission didn't come along, whose source this deployment
    doesn't know, or that would violate the table's CHECK/unique constraints.
    """
    author_id = ctx.matched_user_ids.get(fb.get("user_id"))
    new_task_id = ctx.id_mappings["tasks"].get(fb.get("task_id"))
    new_annotation_id = ctx.id_mappings["annotations"].get(fb.get("annotation_id"))
    source = fb.get("grading_source")
    if not author_id or not new_task_id or not new_annotation_id:
        return
    if source not in _GRADING_FEEDBACK_SOURCES:
        return
    # Whitespace-only text is empty, the same normalization the write path
    # applies; a row with neither a rating nor text carries no opinion.
    comment = (fb.get("comment") or "").strip() or None
    if fb.get("rating") is None and comment is None:
        return  # ck_grading_feedback_not_empty
    key = (author_id, new_annotation_id, source)
    if key in ctx.grading_feedback_seen:
        return  # uq_grading_feedback_user_annotation_source
    ctx.grading_feedback_seen.add(key)
    ctx.db.add(GradingFeedback(
        id=str(uuid.uuid4()),
        project_id=ctx.new_project_id,
        task_id=new_task_id,
        annotation_id=new_annotation_id,
        user_id=author_id,
        grading_source=source,
        # The rated run, when it came along; NULL keeps the opinion (a
        # comment-only human correction has no run either).
        evaluation_run_id=ctx.id_mappings["evaluations"].get(
            fb.get("evaluation_run_id")
        ),
        judge_model_id=fb.get("judge_model_id"),
        grade_points=fb.get("grade_points"),
        passed=fb.get("passed"),
        rating=fb.get("rating"),
        comment=comment,
        context=fb.get("context"),
        **_timestamps(fb, "created_at", "updated_at"),
    ))


def _insert_task_assignment(ctx: _FullImportContext, assignment_data: dict) -> None:
    task_id = ctx.id_mappings["tasks"].get(assignment_data.get("task_id"))
    assignment_user_id = ctx.id_mappings["users"].get(assignment_data.get("user_id"))
    assigned_by = ctx.id_mappings["users"].get(
        assignment_data.get("assigned_by"), ctx.user_id
    )
    if not (task_id and assignment_user_id):  # Only import if both mappings exist
        return

    # A row assigns the whole task (target_type "task", exports before
    # target_type was written carry only these) or one item of it that
    # Korrektur hands out: an annotation or a generation, whose id is
    # remapped to the imported copy. An item whose row did not come along
    # has nothing to point at and is dropped.
    target_type = assignment_data.get("target_type") or "task"
    target_id = None
    if target_type != "task":
        mapping = {
            "annotation": ctx.id_mappings["annotations"],
            "generation": ctx.id_mappings["generations"],
        }.get(target_type)
        target_id = mapping.get(assignment_data.get("target_id")) if mapping else None
        if not target_id:
            return

    # At most one row per (task, user, target) may exist (the partial unique
    # indexes on task_assignments); users collapsed onto one account by the
    # import would repeat the key.
    key = (task_id, assignment_user_id, target_type, target_id)
    if key in ctx.assignment_keys:
        return
    ctx.assignment_keys.add(key)

    old_assignment_id = assignment_data.get("id") or str(uuid.uuid4())
    new_assignment_id = str(uuid.uuid4())
    ctx.id_mappings["task_assignments"][old_assignment_id] = new_assignment_id
    # TaskAssignment has no project column (the task carries it); passing
    # one made every import of a project with assignments fail.
    ctx.db.add(
        TaskAssignment(
            id=new_assignment_id,
            task_id=task_id,
            user_id=assignment_user_id,
            assigned_by=assigned_by,
            target_type=target_type,
            target_id=target_id,
            status=assignment_data.get("status", "assigned"),
            priority=_setting(assignment_data, "priority", 0),
            notes=assignment_data.get("notes"),
            **_timestamps(
                assignment_data, "due_date", "assigned_at", "started_at", "completed_at"
            ),
        )
    )


def _after_submit_questionnaire(db, project_id: str) -> ProjectQuestionnaire:
    """The project's after_submit questionnaire, created (switched off, no
    config) when an imported answer needs one to belong to."""
    row = (
        db.query(ProjectQuestionnaire)
        .filter(
            ProjectQuestionnaire.project_id == project_id,
            ProjectQuestionnaire.trigger == AFTER_SUBMIT,
        )
        .first()
    )
    if row is None:
        row = ProjectQuestionnaire(
            id=str(uuid.uuid4()),
            project_id=project_id,
            trigger=AFTER_SUBMIT,
            enabled=False,
            config=None,
            required=DEFAULT_REQUIRED[AFTER_SUBMIT],
            frequency=default_frequency(AFTER_SUBMIT),
            version=0,
        )
        db.add(row)
        db.flush()
    return row


def _import_questionnaires(ctx: _FullImportContext, project_data: dict) -> None:
    """Recreate the exported questionnaires with every version.

    Exports from before the questionnaire store carry only the project's
    ``questionnaire_enabled`` / ``questionnaire_config``: that becomes the
    after_submit questionnaire (version 1), as the migration did."""
    exported = project_data.get("questionnaires")
    if not isinstance(exported, list):
        config = project_data.get("questionnaire_config")
        enabled = bool(project_data.get("questionnaire_enabled"))
        if not enabled and not (config or "").strip():
            return
        exported = [
            {
                "trigger": AFTER_SUBMIT,
                "enabled": enabled,
                "config": config,
                "required": True,
                "frequency": default_frequency(AFTER_SUBMIT),
                "version": 1 if (config or "").strip() else 0,
                "versions": (
                    [{"version": 1, "config": config}] if (config or "").strip() else []
                ),
            }
        ]
    for q in exported:
        trigger = q.get("trigger") if isinstance(q, dict) else None
        if trigger not in QUESTIONNAIRE_TRIGGERS:
            continue
        if trigger in ctx.questionnaire_by_trigger:
            continue
        frequency = q.get("frequency")
        if frequency not in ALLOWED_FREQUENCIES[trigger]:
            frequency = default_frequency(trigger)
        new_id = str(uuid.uuid4())
        row = ProjectQuestionnaire(
            id=new_id,
            project_id=ctx.new_project_id,
            trigger=trigger,
            enabled=bool(q.get("enabled")) and bool((q.get("config") or "").strip()),
            config=q.get("config") or None,
            required=bool(q.get("required", DEFAULT_REQUIRED[trigger])),
            frequency=frequency,
            version=int(q.get("version") or 0),
            updated_by=ctx.user_id,
        )
        ctx.db.add(row)
        for v in q.get("versions") or []:
            if not isinstance(v, dict) or not v.get("config") or v.get("version") is None:
                continue
            ctx.db.add(
                ProjectQuestionnaireVersion(
                    id=str(uuid.uuid4()),
                    questionnaire_id=new_id,
                    version=int(v["version"]),
                    config=v["config"],
                    config_hash=v.get("config_hash") or questionnaire_config_hash(v["config"]),
                    created_by=ctx.user_id,
                    **_timestamps(v, "created_at"),
                )
            )
        if q.get("id"):
            ctx.id_mappings["questionnaires"][q["id"]] = new_id
        ctx.questionnaire_by_trigger[trigger] = new_id
    ctx.db.flush()


def _questionnaire_for(ctx: _FullImportContext, trigger: str, old_id: Optional[str]) -> Optional[str]:
    new_id = ctx.id_mappings["questionnaires"].get(old_id) if old_id else None
    if new_id:
        return new_id
    new_id = ctx.questionnaire_by_trigger.get(trigger)
    if new_id:
        return new_id
    if trigger == AFTER_SUBMIT:
        new_id = _after_submit_questionnaire(ctx.db, ctx.new_project_id).id
        ctx.questionnaire_by_trigger[AFTER_SUBMIT] = new_id
        return new_id
    return None


def _remap_subject_key(ctx: _FullImportContext, key: Optional[str]) -> Optional[str]:
    """The exported subject key with its ids moved to the new rows."""
    if not key:
        return None
    base, sep, dup = key.partition("#")
    kind, _, old = base.partition(":")
    table = {
        "task": "tasks",
        "annotation": "annotations",
        "generation": "generations",
        "evaluation": "task_evaluations",
    }.get(kind)
    if kind == "project":
        new_base = "project"
    elif table and old:
        new = ctx.id_mappings[table].get(old)
        if not new:
            return None
        new_base = f"{kind}:{new}"
    else:
        return None
    return new_base + (f"#{uuid.uuid4()}" if sep else "")


def _insert_questionnaire_response(ctx: _FullImportContext, data: dict) -> None:
    """One exported answer (any moment). Answers whose subject did not
    come along (a task or submission not imported) are left out."""
    old_id = data.get("id")
    if old_id and old_id in ctx.id_mappings["questionnaire_responses"]:
        return
    trigger = data.get("trigger")
    if trigger not in QUESTIONNAIRE_TRIGGERS:
        return
    questionnaire_id = _questionnaire_for(ctx, trigger, data.get("questionnaire_id"))
    key = _remap_subject_key(ctx, data.get("subject_key"))
    if not questionnaire_id or not key:
        return
    task_id = ctx.id_mappings["tasks"].get(data.get("task_id")) if data.get("task_id") else None
    annotation_id = (
        ctx.id_mappings["annotations"].get(data.get("annotation_id"))
        if data.get("annotation_id")
        else None
    )
    if (data.get("task_id") and not task_id) or (data.get("annotation_id") and not annotation_id):
        return
    user_id = ctx.id_mappings["users"].get(data.get("user_id"), ctx.user_id)
    seen = (questionnaire_id, user_id, key)
    if seen in ctx.questionnaire_subjects_seen:
        return  # two exported authors collapsed onto one user
    ctx.questionnaire_subjects_seen.add(seen)
    new_id = str(uuid.uuid4())
    if old_id:
        ctx.id_mappings["questionnaire_responses"][old_id] = new_id
    ctx.db.add(
        QuestionnaireResponse(
            id=new_id,
            project_id=ctx.new_project_id,
            questionnaire_id=questionnaire_id,
            trigger=trigger,
            questionnaire_version=data.get("questionnaire_version"),
            config_hash=data.get("config_hash"),
            user_id=user_id,
            task_id=task_id,
            annotation_id=annotation_id,
            task_evaluation_id=(
                ctx.id_mappings["task_evaluations"].get(data.get("task_evaluation_id"))
                if data.get("task_evaluation_id")
                else None
            ),
            subject_key=key,
            skipped=bool(data.get("skipped")),
            result=data.get("result") or [],
            **_timestamps(data, "created_at"),
        )
    )


def _insert_post_annotation_response(ctx: _FullImportContext, par_data: dict) -> None:
    """An answer in the #1208 shape, from exports made before the
    questionnaire store (exports from the release after it carry a copy,
    skipped here when the ``questionnaire_responses`` section already
    brought it)."""
    old_par_id = par_data.get("id")
    if old_par_id and old_par_id in ctx.id_mappings["questionnaire_responses"]:
        return
    annotation_id = ctx.id_mappings["annotations"].get(par_data.get("annotation_id"))
    task_id = ctx.id_mappings["tasks"].get(par_data.get("task_id"))
    if not (annotation_id and task_id):
        return
    questionnaire_id = _questionnaire_for(ctx, AFTER_SUBMIT, None)
    par_user_id = ctx.id_mappings["users"].get(par_data.get("user_id"), ctx.user_id)
    key = f"annotation:{annotation_id}"
    if (questionnaire_id, par_user_id, key) in ctx.questionnaire_subjects_seen:
        return
    ctx.questionnaire_subjects_seen.add((questionnaire_id, par_user_id, key))
    new_par_id = str(uuid.uuid4())
    ctx.id_mappings["post_annotation_responses"][old_par_id or new_par_id] = new_par_id
    if old_par_id:
        ctx.id_mappings["questionnaire_responses"][old_par_id] = new_par_id
    ctx.db.add(
        QuestionnaireResponse(
            id=new_par_id,
            project_id=ctx.new_project_id,
            questionnaire_id=questionnaire_id,
            trigger=AFTER_SUBMIT,
            questionnaire_version=None,
            config_hash=par_data.get("config_hash"),
            user_id=par_user_id,
            task_id=task_id,
            annotation_id=annotation_id,
            subject_key=key,
            skipped=False,
            result=par_data.get("result", []),
            **_timestamps(par_data, "created_at"),
        )
    )


def _exports_enabled_questionnaire(project_data: dict) -> bool:
    """Whether an export carries a switched-on questionnaire (also the
    single after_submit questionnaire of exports before the store)."""
    exported = project_data.get("questionnaires")
    if isinstance(exported, list):
        return any(isinstance(q, dict) and q.get("enabled") for q in exported)
    return bool(project_data.get("questionnaire_enabled"))


def _setting(project_data: dict, key: str, default):
    """``project_data[key]`` unless absent or null, then the column default.

    For NOT NULL project settings: exports older than the key omit it, and a
    stray explicit null must not fail the insert."""
    value = project_data.get(key)
    return default if value is None else value


def _split_accessible_model_ids(ctx: "_FullImportContext", models, importing_user):
    """Partition exported model ids into ``(kept, dropped)`` for this instance.

    Kept: ids that exist here and are official, or custom (BYOM) rows the
    importing user can access (superadmin, public, their own, or shared with
    one of their active orgs). Everything else is dropped. Order is preserved.
    Raises on DB errors; callers decide how to degrade.
    """
    # Lazy import: LLMModel/ModelOrganization aren't needed anywhere else
    # in this module.
    from models import LLMModel, ModelOrganization

    candidate_ids = [m for m in models if isinstance(m, str)]
    rows = (
        ctx.db.query(LLMModel).filter(LLMModel.id.in_(candidate_ids)).all()
        if candidate_ids
        else []
    )
    rows_by_id = {r.id: r for r in rows}

    is_superadmin = bool(getattr(importing_user, "is_superadmin", False))
    active_org_ids = {
        m.organization_id
        for m in (importing_user.organization_memberships or [])
        if m.is_active
    }
    custom_ids = [r.id for r in rows if not r.is_official]
    org_shared_ids: Set[str] = set()
    if custom_ids and active_org_ids and not is_superadmin:
        org_shared_ids = {
            mo.model_id
            for mo in ctx.db.query(ModelOrganization)
            .filter(
                ModelOrganization.model_id.in_(custom_ids),
                ModelOrganization.organization_id.in_(active_org_ids),
            )
            .all()
        }

    kept, dropped = [], []
    for model_id in models:
        row = rows_by_id.get(model_id) if isinstance(model_id, str) else None
        if row is None:
            dropped.append(model_id)
        elif row.is_official:
            kept.append(model_id)
        elif (
            is_superadmin
            or row.is_public
            or (row.created_by is not None and str(row.created_by) == str(ctx.user_id))
            or row.id in org_shared_ids
        ):
            kept.append(model_id)
        else:
            dropped.append(model_id)
    return kept, dropped


def mappable_models(db, user_id: str) -> List[dict]:
    """The active models of this deployment the user may map an import's
    model ids to (the same access rule as the model selection), by name."""
    from models import LLMModel

    rows = (
        db.query(LLMModel.id, LLMModel.name, LLMModel.is_official)
        .filter(LLMModel.is_active.is_(True))
        .order_by(LLMModel.name, LLMModel.id)
        .all()
    )
    user = (
        db.query(User)
        .options(joinedload(User.organization_memberships))
        .filter(User.id == user_id)
        .first()
    )
    if user is None:
        return []

    class _Ctx:
        pass

    ctx = _Ctx()
    ctx.db, ctx.user_id = db, user_id
    kept, _dropped = _split_accessible_model_ids(ctx, [r.id for r in rows], user)
    allowed = set(kept)
    return [
        {"id": r.id, "name": r.name, "is_custom": not r.is_official}
        for r in rows
        if r.id in allowed
    ]


# A benchmark import names a handful of models; this only bounds a bad request.
_MODEL_ID_MAP_MAX = 200


def normalize_model_id_map(model_id_map) -> Dict[str, str]:
    """Validate an import's ``model_id_map`` (source model id -> model id on
    this deployment). ``None`` means no mapping. Raises
    ``ImportValidationError(400)`` unless it is an object of non-empty strings.
    """
    if model_id_map is None:
        return {}
    if not isinstance(model_id_map, dict):
        raise ImportValidationError(
            400, "model_id_map must be an object of source model id -> model id"
        )
    if len(model_id_map) > _MODEL_ID_MAP_MAX:
        raise ImportValidationError(
            400, f"model_id_map may name at most {_MODEL_ID_MAP_MAX} models"
        )
    for source, target in model_id_map.items():
        if not (isinstance(source, str) and source and isinstance(target, str) and target):
            raise ImportValidationError(
                400, "model_id_map keys and values must be non-empty strings"
            )
    return dict(model_id_map)


def _remap_project_model_ids(ctx: "_FullImportContext", project_data: dict) -> None:
    """Apply ``model_id_map`` to the project's model selections in place,
    before they are reconciled against this deployment's catalog (which
    would otherwise drop every source-only custom id)."""
    if not ctx.model_id_map:
        return
    llm_model_ids = project_data.get("llm_model_ids")
    if isinstance(llm_model_ids, list):
        project_data["llm_model_ids"] = [_map_model(ctx, m) for m in llm_model_ids]
    generation_config = project_data.get("generation_config")
    selected = (
        generation_config.get("selected_configuration")
        if isinstance(generation_config, dict)
        else None
    )
    if not isinstance(selected, dict):
        return
    if isinstance(selected.get("models"), list):
        selected["models"] = [_map_model(ctx, m) for m in selected["models"]]
    model_configs = selected.get("model_configs")
    if isinstance(model_configs, dict):
        selected["model_configs"] = {
            _map_model(ctx, k): v for k, v in model_configs.items()
        }


def _reconcile_llm_model_ids(ctx: "_FullImportContext", llm_model_ids, importing_user):
    """Same catalog/access reconciliation as generation_config, for the
    project-level ``llm_model_ids`` selection. Best-effort: any failure keeps
    the exported list untouched."""
    if not isinstance(llm_model_ids, list) or not llm_model_ids:
        return llm_model_ids
    try:
        kept, dropped = _split_accessible_model_ids(ctx, llm_model_ids, importing_user)
    except Exception as e:  # noqa: BLE001 - a stale model list must never fail an import
        logger.warning(
            f"Import: could not reconcile llm_model_ids, keeping the exported "
            f"list as-is: {e}"
        )
        return llm_model_ids
    if dropped:
        logger.warning(
            "Import: dropped %d model id(s) from llm_model_ids (unknown on this "
            "instance or not accessible to the importing user): %s",
            len(dropped),
            dropped,
        )
    return kept


def _reconcile_generation_config_models(
    ctx: "_FullImportContext", generation_config, importing_user
):
    """Drop unusable model ids from ``generation_config.selected_configuration.models``.

    An exported project may reference model ids that don't exist on this
    instance, or custom (BYOM) rows the IMPORTING user cannot access
    (private to someone else / shared with an org the importer isn't in).
    Keeping them would make the next generation trigger 400/403 on the
    guard in generation_task_list. Officials that exist are always kept.

    Deliberately best-effort and non-fatal: any failure here keeps the
    original config untouched — a stale model list must never fail an
    import. Dropped ids are reported via logger.warning (there is no
    structured warnings channel on the import job; the log line is the
    established mechanism in this module).
    """
    if not isinstance(generation_config, dict):
        return generation_config
    selected = generation_config.get("selected_configuration")
    if not isinstance(selected, dict):
        return generation_config
    models = selected.get("models")
    if not isinstance(models, list) or not models:
        return generation_config

    try:
        kept, dropped = _split_accessible_model_ids(ctx, models, importing_user)
        if dropped:
            logger.warning(
                "Import: dropped %d model id(s) from generation_config."
                "selected_configuration.models (unknown on this instance or "
                "not accessible to the importing user): %s",
                len(dropped),
                dropped,
            )
            selected["models"] = kept
    except Exception as e:
        logger.warning(
            f"Import: could not reconcile generation_config models, keeping "
            f"the exported list as-is: {e}"
        )
    return generation_config


def _resolve_owning_organization_id(
    ctx: _FullImportContext,
    user_with_memberships,
    organization_id: Optional[str],
    organization_group_id: Optional[str] = None,
) -> Optional[str]:
    """The org that will own the imported project, or None for a private one.

    ``organization_id`` (and optionally ``organization_group_id``) is the
    target named in the import request (stored on the job by
    ``POST /project-imports``). It is re-validated here because memberships
    and groups can change between enqueue and run: the group must still be
    an active group of the org (400), and the importer must still hold an
    active membership whose role on the attachment
    (``org_groups.attachment_role``: the org role without a group, the group
    role with one) is ORG_ADMIN or CONTRIBUTOR, or be a superadmin and the
    org must still exist. Without a target the project is the importer's
    private one.
    """
    if not organization_id:
        if organization_group_id:
            raise ImportValidationError(400, "Target group without an organization")
        return None
    if user_with_memberships is None:
        raise ImportValidationError(403, "Importing user not found")
    if organization_group_id:
        from models import OrganizationGroup

        group = (
            ctx.db.query(OrganizationGroup)
            .filter(OrganizationGroup.id == organization_group_id)
            .first()
        )
        if (
            group is None
            or str(group.organization_id) != str(organization_id)
            or not group.is_active
        ):
            raise ImportValidationError(400, "Target group not found or not active")
    membership = next(
        (
            m
            for m in (user_with_memberships.organization_memberships or [])
            if m.is_active and m.organization_id == organization_id
        ),
        None,
    )
    if membership is not None:
        from org_groups import attachment_role, get_user_group_context, role_at_least

        user_groups = (
            get_user_group_context(ctx.db, str(user_with_memberships.id))
            if organization_group_id
            else None
        )
        if role_at_least(
            attachment_role(organization_group_id or None, membership.role, user_groups),
            "CONTRIBUTOR",
        ):
            return organization_id
    if getattr(user_with_memberships, "is_superadmin", False):
        org = (
            ctx.db.query(Organization.id)
            .filter(
                Organization.id == organization_id,
                Organization.is_active == True,  # noqa: E712
            )
            .first()
        )
        if org is not None:
            return organization_id
        raise ImportValidationError(404, "Target organization not found")
    raise ImportValidationError(
        403,
        "You are not an active ORG_ADMIN or CONTRIBUTOR of the target organization",
    )


def _create_imported_project(
    ctx: _FullImportContext,
    project_data: dict,
    new_title: str,
    organization_id: Optional[str] = None,
    organization_group_id: Optional[str] = None,
):
    """Create the new Project row (+ ProjectOrganization) from project_data.

    Shared by the multi-pass and NDJSON importers. Sets ``ctx.new_project_id``
    and records the old→new project id mapping. The owning org is
    ``organization_id`` when given (validated, 403/404 otherwise), attached
    through ``organization_group_id`` when given; without an org the copy is
    the importer's private project.
    """
    user_with_memberships = (
        ctx.db.query(User)
        .options(joinedload(User.organization_memberships))
        .filter(User.id == ctx.user_id)
        .first()
    )
    owning_organization_id = _resolve_owning_organization_id(
        ctx, user_with_memberships, organization_id, organization_group_id
    )
    _remap_project_model_ids(ctx, project_data)

    new_project_id = str(uuid.uuid4())
    # Only add to mappings if the original project had an ID
    original_project_id = project_data.get("id")
    if original_project_id:
        ctx.id_mappings["projects"][original_project_id] = new_project_id

    new_project = Project(
        id=new_project_id,
        title=new_title,
        description=project_data.get("description"),
        label_config=project_data.get("label_config"),
        # Note: generation_structure removed in Issue #762 - now in generation_config.prompt_structures
        expert_instruction=project_data.get("expert_instruction"),
        show_instruction=project_data.get("show_instruction", True),
        show_skip_button=project_data.get("show_skip_button", True),
        enable_empty_annotation=project_data.get("enable_empty_annotation", True),
        created_by=ctx.user_id,  # Current user is creator of imported project
        # organization_id removed - now handled via ProjectOrganization table
        min_annotations_per_task=project_data.get("min_annotations_per_task", 1),
        # Issue #817: Add missing fields for full roundtrip capability.
        # BYOM: reconcile the selected model list against this instance's
        # catalog + the importer's custom-model access before persisting.
        generation_config=_reconcile_generation_config_models(
            ctx, project_data.get("generation_config"), user_with_memberships
        ),
        evaluation_config=move_legacy_selection(
            project_data.get("evaluation_config")
        ),
        label_config_version=project_data.get("label_config_version"),
        label_config_history=project_data.get("label_config_history"),
        maximum_annotations=project_data.get("maximum_annotations", 1),
        assignment_mode=project_data.get("assignment_mode", "open"),
        show_submit_button=project_data.get("show_submit_button", True),
        require_comment_on_skip=project_data.get("require_comment_on_skip", False),
        require_confirm_before_submit=project_data.get("require_confirm_before_submit", False),
        is_archived=False,  # Always import as active project
        randomize_task_order=project_data.get("randomize_task_order", False),
        # Alternating-instruction feature.
        instructions_always_visible=project_data.get(
            "instructions_always_visible", False
        ),
        conditional_instructions=project_data.get("conditional_instructions"),
        # Review workflow.
        review_enabled=project_data.get("review_enabled", False),
        review_mode=project_data.get("review_mode", "in_place"),
        allow_self_review=project_data.get("allow_self_review", False),
        # Korrektur (human-correction) feature.
        korrektur_enabled=project_data.get("korrektur_enabled", False),
        korrektur_config=project_data.get("korrektur_config"),
        # Timed access window — persist across export/import (unlike is_archived,
        # which resets, a window is intrinsic project config worth carrying over).
        window_start_at=_parse_iso(project_data.get("window_start_at")),
        window_end_at=_parse_iso(project_data.get("window_end_at")),
        # Safe Exam Browser: keep the settings but start with the gate off.
        # The accepted Config Key is computed over a .seb file whose URLs name
        # the source host, so a re-enable (which regenerates it) is required.
        seb_required=False,
        seb_config=imported_seb_config(project_data.get("seb_config")),
        exam_tools=portable_exam_tools(project_data.get("exam_tools")),
        # Kind + per-project settings. Older exports lack these keys, so every
        # read falls back to the column default (also for an explicit null on
        # a NOT NULL column).
        kind=project_data.get("kind"),
        icon=project_data.get("icon"),
        annotator_full_visibility_after_submit=_setting(
            project_data, "annotator_full_visibility_after_submit", False
        ),
        # Nullable: an absent key (older export) keeps "follow the reference
        # switch", which is what those projects did.
        annotator_step_detail_after_submit=project_data.get(
            "annotator_step_detail_after_submit"
        ),
        # Absent (an older export) or unknown: NULL, the copy follows its
        # configs as its source did (grading_basis.project_release_mode).
        grading_release_mode=(
            project_data.get("grading_release_mode")
            if project_data.get("grading_release_mode") in ("immediate", "review")
            else None
        ),
        # Absent (an older export) or unknown: NULL, i.e. immediate, which
        # is what every project did before the setting existed.
        human_grade_release_mode=(
            project_data.get("human_grade_release_mode")
            if project_data.get("human_grade_release_mode") in ("immediate", "review")
            else None
        ),
        immediate_evaluation_enabled=_setting(
            project_data, "immediate_evaluation_enabled", False
        ),
        annotation_time_limit_enabled=_setting(
            project_data, "annotation_time_limit_enabled", False
        ),
        annotation_time_limit_seconds=project_data.get("annotation_time_limit_seconds"),
        strict_timer_enabled=_setting(project_data, "strict_timer_enabled", False),
        allow_external_paste=_setting(project_data, "allow_external_paste", True),
        allow_solution_upload=_setting(project_data, "allow_solution_upload", True),
        handwriting_ocr_enabled=_setting(project_data, "handwriting_ocr_enabled", True),
        handwriting_ocr_model=project_data.get("handwriting_ocr_model"),
        rubric_review_required=_setting(project_data, "rubric_review_required", False),
        peer_review_enabled=_setting(project_data, "peer_review_enabled", False),
        restorable_checkpoints_enabled=_setting(
            project_data, "restorable_checkpoints_enabled", True
        ),
        checkpoint_interval_seconds=_setting(
            project_data, "checkpoint_interval_seconds", 300
        ),
        skip_queue=_setting(project_data, "skip_queue", "requeue_for_others"),
        llm_model_ids=_reconcile_llm_model_ids(
            ctx, project_data.get("llm_model_ids"), user_with_memberships
        ),
        enable_annotation=_setting(project_data, "enable_annotation", True),
        enable_generation=_setting(project_data, "enable_generation", True),
        enable_evaluation=_setting(project_data, "enable_evaluation", True),
        enable_prompts=_setting(project_data, "enable_prompts", True),
        # Exports older than the switch: shown when the export carries a
        # switched-on questionnaire (as migration 195 decided), else hidden.
        enable_questionnaires=_setting(
            project_data,
            "enable_questionnaires",
            _exports_enabled_questionnaire(project_data),
        ),
        # Deliberately NOT imported: is_private / is_public / public_role /
        # origin. Visibility is reset on import (the importer decides who sees
        # the copy: private unless an org owns it), and origin marks how the
        # SOURCE project came to exist.
        is_private=owning_organization_id is None,
    )

    ctx.db.add(new_project)
    ctx.db.flush()  # Flush so FK references to project work
    ctx.new_project_id = new_project_id
    _import_questionnaires(ctx, project_data)

    if owning_organization_id is not None:
        ctx.db.add(
            ProjectOrganization(
                id=str(uuid.uuid4()),
                project_id=new_project_id,
                organization_id=owning_organization_id,
                group_id=organization_group_id or None,
                assigned_by=ctx.user_id,
            )
        )

    ctx.new_project_id = new_project_id
    ctx.organization_id = owning_organization_id


def _default_imported_grade_scale(ctx: "_FullImportContext") -> None:
    """Mark an imported project as a project created from 2.109 on
    (``rubric_structure.with_sheet_default_marker``) and, when it grades on a
    grading sheet, give it the 40 % key, as a project created in the app
    gets it (``rubric_structure.with_sheet_default_grade_scale``).

    The marker is server-owned, so an exported one is never taken over. A
    copy that brings gradings (``task_evaluations``) is a copy of an exam
    that already grades and stays unmarked: its grades were computed on the
    key it had, so it keeps grading the way the original does. A copy that
    stores a key or a key history keeps it, and a sheet with a key of its
    own keeps grading on it (``resolve_grade_scale``).
    The sheets' task-data mirrors show a new key in the same transaction.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from grade_scale_history import apply_grade_scale_write
    from rubric_structure import (
        SHEET_DEFAULT_MARKER_KEY,
        with_sheet_default_grade_scale,
        with_sheet_default_marker,
    )
    from task_rubric_service import remirror_project_rubrics_sync, rubric_mirrors_changed

    db = ctx.db
    db.flush()
    project = db.get(Project, ctx.new_project_id)
    if project is None:
        return
    config = project.evaluation_config
    if isinstance(config, dict) and SHEET_DEFAULT_MARKER_KEY in config:
        config = {k: v for k, v in config.items() if k != SHEET_DEFAULT_MARKER_KEY}
        project.evaluation_config = config
        flag_modified(project, "evaluation_config")
    if ctx.te_seen:
        return
    written = with_sheet_default_grade_scale(None, with_sheet_default_marker(config))
    project.evaluation_config = apply_grade_scale_write(
        config, written, actor_id=ctx.user_id
    )
    flag_modified(project, "evaluation_config")
    if rubric_mirrors_changed(config, project.evaluation_config):
        remirror_project_rubrics_sync(db, project.id, project.evaluation_config)


def _notify_project_imported(ctx: "_FullImportContext", new_title: str) -> None:
    """Best-effort 'project created' notification for a freshly-imported project.

    Lazy-imports notification_service so a worker that can't import it still
    finishes the import, and swallows every error so a notification failure can
    never fail an otherwise-successful import. A private import has no owning
    organization and no org to notify. Resolves the creator name and the
    owning organization to satisfy the
    notify_project_created(db, project_id, title, creator_name, org_id) signature
    — the previous 2-arg call raised TypeError and silently dropped the notice.
    """
    try:
        from notification_service import notify_project_created

        creator = ctx.db.query(User).filter(User.id == ctx.user_id).first()
        project_org = (
            ctx.db.query(ProjectOrganization)
            .filter(ProjectOrganization.project_id == ctx.new_project_id)
            .first()
        )
        if project_org is None:
            return
        notify_project_created(
            db=ctx.db,
            project_id=ctx.new_project_id,
            project_title=new_title,
            creator_name=creator.name if creator else "",
            organization_id=project_org.organization_id,
            creator_id=ctx.user_id,
        )
    except Exception as e:
        logger.warning(f"Failed to send project import notification: {e}")


def _build_full_import_stats(
    ctx: _FullImportContext,
    *,
    original_project_id,
    original_title: str,
    new_title: str,
) -> dict:
    """Assemble the import-statistics summary from the context's id_mappings."""
    return {
        "project_created": True,
        "original_project_id": original_project_id,
        "new_project_id": ctx.new_project_id,
        "original_title": original_title,
        "new_title": new_title,
        "imported_counts": {
            "tasks": len(ctx.id_mappings["tasks"]),
            "annotations": len(ctx.id_mappings["annotations"]),
            "predictions": len(ctx.id_mappings["predictions"]),
            "generations": len(ctx.id_mappings["generations"]),
            "response_generations": len(ctx.id_mappings["response_generations"]),
            "evaluations": len(ctx.id_mappings["evaluations"]),
            "evaluation_metrics": len(ctx.id_mappings["evaluation_metrics"]),
            "task_evaluations": ctx.te_seen,
            "human_evaluation_configs": len(ctx.id_mappings["human_evaluation_configs"]),
            "human_evaluation_sessions": len(ctx.id_mappings["human_evaluation_sessions"]),
            "human_evaluation_results": len(ctx.id_mappings["human_evaluation_results"]),
            "preference_rankings": len(ctx.id_mappings["preference_rankings"]),
            "likert_scale_evaluations": len(ctx.id_mappings["likert_scale_evaluations"]),
            "prompts": len(ctx.id_mappings["prompts"]),
            # project_members was retired (migration 108). Older exports may
            # still carry the rows; they are skipped, and the key stays for
            # result-shape stability.
            "project_members": 0,
            "task_assignments": len(ctx.id_mappings["task_assignments"]),
            "post_annotation_responses": len(ctx.id_mappings["post_annotation_responses"]),
            "questionnaire_responses": len(ctx.id_mappings["questionnaire_responses"]),
            "grading_feedback": len(ctx.grading_feedback_seen),
            "task_rubrics": len(ctx.id_mappings["task_rubrics"]),
            "task_rubric_review_events": ctx.rubric_review_events,
            "task_rubric_graphs": ctx.rubric_graphs,
            "grading_review_events": ctx.grading_review_events,
        },
        # Rows the payload carried that could NOT be stored. The job still
        # completes, so the client has to say so: a project imported on a
        # deployment that knows none of its authors keeps one answer per task.
        "skipped_counts": {
            "annotations": ctx.skipped_annotations,
        },
        # Tasks whose own schedule was not applied because task_schedules is
        # off for the importer: they inherit the project's window and limit.
        "skipped_task_schedules": list(ctx.skipped_task_schedules),
        # Exported users unknown on this deployment, kept 1:1 as pseudonymous
        # placeholder accounts instead of being merged into the importer.
        "placeholder_users_created": ctx.stub_users_created,
        # The model ids this import translated (source -> this deployment).
        "model_id_map": dict(ctx.model_id_map),
    }


def _full_import_result(ctx, project_data: dict, original_title: str, new_title: str) -> dict:
    """The result a create-new import (multi-pass or NDJSON) returns."""
    return {
        "message": "Project imported successfully",
        "project_id": ctx.new_project_id,
        "project_title": new_title,
        "project_url": f"/projects/{ctx.new_project_id}",
        "statistics": _build_full_import_stats(
            ctx,
            original_project_id=project_data.get("id"),
            original_title=original_title,
            new_title=new_title,
        ),
    }


# Maps an NDJSON record's ``_type`` to the per-entity insert helper. ``meta`` and
# ``end`` are framing records handled inline (project creation / completeness
# check), not entity inserts, so they are deliberately absent here.
_NDJSON_INSERT_DISPATCH = {
    "user": _insert_user,
    "variant_design": _insert_variant_design,
    "task": _insert_task,
    "task_rubric": _insert_task_rubric,
    "task_rubric_review_event": _insert_task_rubric_review_event,
    "task_rubric_graph": _insert_task_rubric_graph,
    "annotation": _insert_annotation,
    "response_generation": _insert_response_generation,
    "generation": _insert_generation,
    "evaluation": _insert_evaluation,
    "evaluation_metric": _insert_evaluation_metric,
    "evaluation_judge_run": _insert_evaluation_judge_run,
    "task_evaluation": _insert_task_evaluation,
    "grading_review_event": _insert_grading_review_event,
    "human_evaluation_config": _insert_human_evaluation_config,
    "human_evaluation_session": _insert_human_evaluation_session,
    "human_evaluation_result": _insert_human_evaluation_result,
    "preference_ranking": _insert_preference_ranking,
    "likert_scale_evaluation": _insert_likert_scale_evaluation,
    "korrektur_comment": _insert_korrektur_comment,
    "grading_feedback": _insert_grading_feedback,
    "task_assignment": _insert_task_assignment,
    "questionnaire_response": _insert_questionnaire_response,
    "post_annotation_response": _insert_post_annotation_response,
}

# Bound how far first-line detection reads so a huge legacy compact-JSON file
# (whose first "line" is the whole document) can't be slurped into RAM just to
# decide the format. A real NDJSON meta record terminates well within this.
_NDJSON_DETECT_MAX = 1024 * 1024


def _iter_ndjson_records(fileobj) -> Iterator[Any]:
    """Yield one parsed JSON value per non-empty line of ``fileobj``.

    Re-seeks to the start, then streams line by line so peak heap stays bounded
    by the largest single record, never the whole file. Decodes bytes lines as
    UTF-8. ``json.loads`` errors (a corrupt / truncated line) propagate to the
    caller, which maps them to ``ImportValidationError``.
    """
    fileobj.seek(0)
    for raw in fileobj:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        line = raw.strip()
        if not line:
            continue
        yield json.loads(line)


# gzip member magic. A gzipped export (format "ndjson_gz") is stored as an
# opaque .gz blob, so the importer must inflate it before sniffing the format.
_GZIP_MAGIC = b"\x1f\x8b"
# Match the endpoint/worker spool threshold so a decompressed body spills to
# disk past 4MB instead of ballooning resident memory.
_DECOMPRESS_SPOOL_THRESHOLD = 4 * 1024 * 1024

# Default cap on what a compressed upload may inflate to: a gzip at the upload
# cap made of compressible data could otherwise inflate about a thousandfold
# and fill the worker's temp disk. Fixed rather than tied to the upload cap, so
# raising the upload cap does not raise the temp disk an import may use.
_DEFAULT_MAX_DECOMPRESSED_BYTES = 40 * 1024**3
_COPY_CHUNK = 1024 * 1024


def max_decompressed_bytes() -> int:
    """The decompressed-size cap of an import, from
    ``IMPORT_MAX_DECOMPRESSED_BYTES`` (bytes; default 40 GiB). Read per
    call so a deployment change needs no code change."""
    raw = os.environ.get("IMPORT_MAX_DECOMPRESSED_BYTES")
    try:
        value = int(raw) if raw else 0
    except ValueError:
        value = 0
    return value if value > 0 else _DEFAULT_MAX_DECOMPRESSED_BYTES


def _too_large(limit: int) -> ImportValidationError:
    return ImportValidationError(
        413,
        f"The import file inflates to more than {limit} bytes, the limit for "
        "decompressed import data",
        code=IMPORT_TOO_LARGE,
    )


def _copy_capped(src, out, limit: int) -> None:
    """``shutil.copyfileobj`` that stops with a 413 once more than ``limit``
    bytes came out of ``src``."""
    written = 0
    while True:
        chunk = src.read(_COPY_CHUNK)
        if not chunk:
            return
        written += len(chunk)
        if written > limit:
            raise _too_large(limit)
        out.write(chunk)


def _maybe_decompress(fileobj):
    """Return a seekable plain-bytes stream, inflating gzip transparently.

    Detects a gzip member by its 2-byte magic and, when present, stream-inflates
    the whole body into a fresh ``SpooledTemporaryFile`` (spills to disk past the
    threshold) so the downstream multi-pass importer can re-seek repeatedly
    without re-inflating from the top each pass. Non-gzip input is returned
    untouched (seeked to 0). Used so a ``ndjson_gz`` export round-trips through
    the same import code as the uncompressed formats.
    """
    fileobj.seek(0)
    magic = fileobj.read(2)
    fileobj.seek(0)
    if magic != _GZIP_MAGIC:
        return fileobj
    out = tempfile.SpooledTemporaryFile(
        max_size=_DECOMPRESS_SPOOL_THRESHOLD, mode="w+b"
    )
    try:
        with gzip.GzipFile(fileobj=fileobj, mode="rb") as gz:
            _copy_capped(gz, out, max_decompressed_bytes())
    except BaseException:
        out.close()
        raise
    out.seek(0)
    return out


# Local-file-header magic of a zip archive. The projects list exports a
# selection as a .zip with one JSON per project (`bulk-export-full`).
_ZIP_MAGIC = b"PK\x03\x04"


def _maybe_unzip(fileobj):
    """Return the single project export inside a zip, or ``fileobj`` untouched.

    The projects list hands out its full export as a ``.zip`` and its import
    accepts ``.zip``, so the archive has to round-trip. Extracts the JSON
    member into a fresh ``SpooledTemporaryFile`` (same spill threshold as the
    gzip path) for the multi-pass importer. An archive holding several
    project exports is refused: importing just the first would silently drop
    the rest.
    """
    fileobj.seek(0)
    magic = fileobj.read(4)
    fileobj.seek(0)
    if magic != _ZIP_MAGIC:
        return fileobj
    try:
        archive = zipfile.ZipFile(fileobj, "r")
    except zipfile.BadZipFile:
        raise ImportValidationError(400, "Invalid ZIP file")
    with archive:
        members = [
            info
            for info in archive.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".json")
        ]
        if not members:
            raise ImportValidationError(400, "No JSON file found in ZIP archive")
        if len(members) > 1:
            raise ImportValidationError(
                400,
                f"This ZIP archive holds {len(members)} project exports. "
                "Extract it and import the project files one at a time.",
            )
        limit = max_decompressed_bytes()
        if members[0].file_size > limit:
            raise _too_large(limit)
        out = tempfile.SpooledTemporaryFile(
            max_size=_DECOMPRESS_SPOOL_THRESHOLD, mode="w+b"
        )
        try:
            # The declared size above is the archive's claim; the capped copy
            # holds the line against a header that lies.
            with archive.open(members[0]) as inner:
                _copy_capped(inner, out, limit)
        except zipfile.BadZipFile:
            out.close()
            raise ImportValidationError(400, "Invalid ZIP file")
        except BaseException:
            out.close()
            raise
    out.seek(0)
    return out


def _is_ndjson_stream(fileobj) -> bool:
    """Return True if ``fileobj`` looks like our NDJSON typed-record export.

    Reads at most the first line (capped at ``_NDJSON_DETECT_MAX`` bytes so a
    newline-free legacy JSON body isn't fully read) and treats it as NDJSON only
    when it parses to a JSON object carrying a truthy ``_type``. Always seeks
    back to 0 so the chosen importer starts from the top. A legacy single-object
    JSON either fails to parse within the cap (pretty-printed → first line is
    ``{``) or parses without ``_type`` (compact) — both fall through to False.
    """
    fileobj.seek(0)
    first = fileobj.readline(_NDJSON_DETECT_MAX)
    fileobj.seek(0)
    if not first:
        return False
    if isinstance(first, bytes):
        try:
            first = first.decode("utf-8")
        except UnicodeDecodeError:
            return False
    first = first.strip()
    if not first:
        return False
    try:
        obj = json.loads(first)
    except ValueError:
        return False
    return isinstance(obj, dict) and bool(obj.get("_type"))


@_variant_errors_as_import_errors
def run_ndjson_import(
    db,
    fileobj,
    user_id: str,
    organization_id: Optional[str] = None,
    organization_group_id: Optional[str] = None,
    model_id_map: Optional[Dict[str, str]] = None,
    before_commit: BeforeCommit = None,
) -> dict:
    """Import an NDJSON typed-record comprehensive payload in a single pass.

    The NDJSON format frames the same comprehensive data as
    ``run_full_project_import`` but as one JSON object per line: a leading
    ``{"_type":"meta",...,"project":{...}}`` record, then flat entity records
    emitted in FK-dependency order (users → tasks → annotations → …), then a
    trailing ``{"_type":"end","statistics":{...},"export_complete":true}``
    record. Because records arrive in dependency order, a single forward pass
    suffices: each entity record is dispatched to the same ``_insert_<entity>``
    helper the multi-pass importer uses, so insert behaviour is identical.

    The trailing ``end`` record is the structural completeness check that
    replaces the legacy byte-tail sentinel — a stream that ends without it is
    treated as truncated and raises ``ImportValidationError(400)`` before the
    commit, so a partial import never lands. Does NOT roll back on failure — the
    caller owns transaction cleanup, matching ``run_full_project_import``.
    ``before_commit``: see the module docstring.
    """
    records = _iter_ndjson_records(fileobj)

    # First record must be the meta header carrying the project + version.
    try:
        meta = next(records)
    except StopIteration:
        raise ImportValidationError(400, "Empty NDJSON export")
    except ValueError as exc:
        raise ImportValidationError(400, f"Invalid JSON format: {exc}")

    if not isinstance(meta, dict) or meta.get("_type") != "meta":
        raise ImportValidationError(
            400, "NDJSON export must start with a meta record"
        )

    format_version = meta.get("format_version", "1.0.0")
    if not str(format_version).startswith("1."):
        raise ImportValidationError(400, "Unsupported export format version")

    project_data = meta.get("project") or {}
    if not project_data:
        raise ImportValidationError(400, "No project data found in export")

    # Handle project name conflicts (same rename loop as the multi-pass path).
    original_title = project_data.get("title", "Imported Project")
    new_title = _deduplicate_project_title(db, original_title)

    ctx = _FullImportContext(db, user_id, normalize_model_id_map(model_id_map))
    # Create the project (+ ProjectOrganization). Raises 400 if the importing
    # user has no active organization. Sets ctx.new_project_id.
    _create_imported_project(
        ctx, project_data, new_title, organization_id, organization_group_id
    )
    ctx.variant_designs = _ImportDesigns(
        db, ctx.new_project_id, user_id, reuse_existing=False
    )

    saw_end = False
    inserted = 0
    previous_type = None
    try:
        for record in records:
            if not isinstance(record, dict):
                raise ImportValidationError(
                    400, "Each NDJSON record must be an object"
                )
            rtype = record.get("_type")
            if rtype == "end":
                saw_end = True
                break
            if rtype == "meta":
                raise ImportValidationError(
                    400, "Unexpected second meta record in NDJSON export"
                )
            handler = _NDJSON_INSERT_DISPATCH.get(rtype)
            if handler is None:
                # Unknown record types are skipped for forward compatibility,
                # the way an unrecognized top-level array key simply isn't
                # streamed by the multi-pass importer.
                continue
            if rtype != previous_type:
                # Records come grouped by type in FK order; flushing at each
                # boundary puts the parents in the DB before their children
                # (the unit of work orders tables only along relationship()s).
                db.flush()
                previous_type = rtype
            handler(ctx, record)
            inserted += 1
            # Bound heap O(batch): flush rows to the DB then detach them from the
            # identity map (cross-references travel via ctx string id maps, not
            # live ORM objects — see flush_every).
            flush_every(db, inserted, _IMPORT_BATCH)
    except ValueError as exc:
        # A corrupt / truncated line mid-stream → treat as a malformed export.
        raise ImportValidationError(400, f"Invalid JSON in NDJSON record: {exc}")

    if not saw_end:
        raise ImportValidationError(
            400, "Truncated NDJSON export: missing end record"
        )
    _remap_imported_rubric_links(
        db, ctx.imported_rubric_ids, ctx.id_mappings["task_rubrics"]
    )
    _warn_missing_graph_heads(ctx)
    ctx.variant_designs.finalize()
    _default_imported_grade_scale(ctx)
    # Results of earlier metric implementations in an older export get their
    # legacy ids, as migrations 184 and 185 gave them to stored ones.
    relabelled = relabel_legacy_imports(db, ctx.new_project_id)

    result = _commit(
        db,
        {
            **_full_import_result(ctx, project_data, original_title, new_title),
            **ctx.variant_designs.stats(),
            **_relabel_stats(relabelled),
        },
        before_commit,
    )

    _notify_project_imported(ctx, new_title)

    return result


@_variant_errors_as_import_errors
def run_full_project_import(
    db,
    fileobj,
    user_id: str,
    organization_id: Optional[str] = None,
    organization_group_id: Optional[str] = None,
    model_id_map: Optional[Dict[str, str]] = None,
    before_commit: BeforeCommit = None,
) -> dict:
    """Import a flat comprehensive payload, creating a NEW project.

    Streams ``fileobj`` (a seekable spool holding the upload as-is; a ``.zip``
    from the projects list export is unpacked here) in FK-dependency order and
    commits once. Does NOT roll back on failure — the caller owns transaction
    cleanup. Raises ``ImportValidationError`` (HTTP 400 equivalent) for an
    unsupported version, missing project data, malformed JSON, or a user with no
    organization to own the imported project.

    Detects the serialization first: an NDJSON typed-record body (first line is a
    JSON object with a ``_type``) is handed to the single-pass
    ``run_ndjson_import``; everything else is treated as the legacy single-object
    JSON and streamed with the ijson multi-pass below. Legacy readers are kept
    indefinitely so users can always re-import older exports.

    A gzip-compressed body (the "ndjson_gz" export) is inflated transparently to
    a seekable spool before format detection, so .gz, NDJSON, and legacy JSON all
    funnel through this one entry point. ``before_commit``: see the module
    docstring.
    """
    model_id_map = normalize_model_id_map(model_id_map)
    fileobj = _maybe_decompress(_maybe_unzip(fileobj))

    if _is_ndjson_stream(fileobj):
        return run_ndjson_import(
            db, fileobj, user_id, organization_id, organization_group_id,
            model_id_map, before_commit=before_commit,
        )

    # One streaming pass builds only the small top-level fields; malformed JSON
    # surfaces here (read_top_object parses through the whole document) and maps
    # to the same 400 the old json.load raised.
    try:
        top_obj, kinds = read_top_object(fileobj, {"format_version", "project"})
    except ijson.JSONError:
        raise ImportValidationError(400, "Invalid JSON format")

    # A task export would otherwise pass as a comprehensive export (missing
    # format_version defaults to 1.0.0) and create a project with only its
    # tasks, silently dropping the nested annotations and evaluations.
    if _is_nested_task_export(fileobj, top_obj, kinds):
        raise ImportValidationError(
            400,
            "This file is a task export from the Project data page, not a "
            "project export. Import it on the Project data page of an "
            "existing project, or export the whole project from the project "
            "list and import that file here.",
            code=TASK_EXPORT_NOT_PROJECT,
        )

    # Validate format version
    format_version = top_obj.get("format_version", "1.0.0")
    if not format_version.startswith("1."):
        raise ImportValidationError(400, "Unsupported export format version")

    # Extract project data
    project_data = top_obj.get("project", {})
    if not project_data:
        raise ImportValidationError(400, "No project data found in export")

    # Handle project name conflicts
    original_title = project_data.get("title", "Imported Project")
    new_title = _deduplicate_project_title(db, original_title)

    # Stream the per-entity passes through the shared insert helpers so this
    # multi-pass importer and the single-pass NDJSON importer drive identical
    # insert logic. ctx carries the old→new id maps + running counters across
    # passes; every pass re-seeks the spool and streams one element at a time,
    # flushing + expunging every _IMPORT_BATCH rows to keep heap O(batch).
    ctx = _FullImportContext(db, user_id, model_id_map)

    # Map users to existing users (by email) or the importing user. No user rows
    # are inserted — imported projects reuse the importing org's users.
    for user_data in _stream_rows(db, fileobj, "users.item"):
        _insert_user(ctx, user_data)

    # Create the new project (+ ProjectOrganization). Raises 400 if the importing
    # user has no active organization. Sets ctx.new_project_id.
    _create_imported_project(
        ctx, project_data, new_title, organization_id, organization_group_id
    )

    # Variant designs before their tasks (as drafts; frozen again below).
    ctx.variant_designs = _ImportDesigns(
        db, ctx.new_project_id, user_id, reuse_existing=False
    )
    for design_doc in _stream_rows(db, fileobj, "variant_designs.item"):
        _insert_variant_design(ctx, design_doc)

    # FK-dependency-ordered passes. Each pass flushes its tail before the
    # next one starts, so the children always find their parents in the DB
    # (the unit of work orders tables only along relationship()s).
    for task_data in _stream_rows(db, fileobj, "tasks.item"):
        _insert_task(ctx, task_data)
    db.flush()

    # Bewertungsbogen rows: after their tasks (FK) and before task_evaluations,
    # whose `details.rubric_id` is repointed through the mapping these fill.
    # Absent from exports that predate them; `_stream_rows` then yields nothing.
    for rubric_data in _stream_rows(db, fileobj, "task_rubrics.item"):
        _insert_task_rubric(ctx, rubric_data)
    # Their edit and check log, after them (rubric_id goes through the map).
    for review_data in _stream_rows(db, fileobj, "task_rubric_review_events.item"):
        _insert_task_rubric_review_event(ctx, review_data)
    # Their solution graph revisions, after them (rubric_id goes through the
    # map). Absent from exports before format 1.1.0.
    for graph_data in _stream_rows(db, fileobj, "task_rubric_graphs.item"):
        _insert_task_rubric_graph(ctx, graph_data)

    for annotation_data in _stream_rows(db, fileobj, "annotations.item"):
        _insert_annotation(ctx, annotation_data)
    db.flush()

    # Note: Predictions import removed - predictions table dropped in migration 411540fa6c40
    # Prompts import removed - prompts table dropped in issue #759

    for resp_gen_data in _stream_rows(db, fileobj, "response_generations.item"):
        _insert_response_generation(ctx, resp_gen_data)
    db.flush()

    for generation_data in _stream_rows(db, fileobj, "generations.item"):
        _insert_generation(ctx, generation_data)
    db.flush()

    for evaluation_data in _stream_rows(db, fileobj, "evaluations.item"):
        _insert_evaluation(ctx, evaluation_data)

    for metric_data in _stream_rows(db, fileobj, "evaluation_metrics.item"):
        _insert_evaluation_metric(ctx, metric_data)

    # Judge runs before task_evaluations: the latter FK-reference them and the
    # column is NOT NULL (migration 043).
    for jr_data in _stream_rows(db, fileobj, "evaluation_judge_runs.item"):
        _insert_evaluation_judge_run(ctx, jr_data)

    for te_data in _stream_rows(db, fileobj, "task_evaluations.item"):
        _insert_task_evaluation(ctx, te_data)
    # The gradings' review history, after them: it has no relationship()
    # for the unit of work to order by, so their rows are flushed first.
    db.flush()
    for review_data in _stream_rows(db, fileobj, "grading_review_events.item"):
        _insert_grading_review_event(ctx, review_data)

    for config_data in _stream_rows(db, fileobj, "human_evaluation_configs.item"):
        _insert_human_evaluation_config(ctx, config_data)

    for session_data in _stream_rows(db, fileobj, "human_evaluation_sessions.item"):
        _insert_human_evaluation_session(ctx, session_data)

    for result_data in _stream_rows(db, fileobj, "human_evaluation_results.item"):
        _insert_human_evaluation_result(ctx, result_data)

    for ranking_data in _stream_rows(db, fileobj, "preference_rankings.item"):
        _insert_preference_ranking(ctx, ranking_data)

    for likert_data in _stream_rows(db, fileobj, "likert_scale_evaluations.item"):
        _insert_likert_scale_evaluation(ctx, likert_data)

    # Korrektur threaded comments: parents first, then replies, so parent_id can
    # be remapped without a forward reference. Two streaming passes (roots, then
    # replies) replace the old in-memory list+sort, which couldn't scale to a
    # huge comment array.
    def _korrektur_parents_then_replies():
        for c in _stream_rows(db, fileobj, "korrektur_comments.item"):
            if not c.get("parent_id"):
                yield c
        for c in _stream_rows(db, fileobj, "korrektur_comments.item"):
            if c.get("parent_id"):
                yield c

    for c in _korrektur_parents_then_replies():
        _insert_korrektur_comment(ctx, c)

    # Grading feedback after annotations + evaluation runs (its FKs) and after
    # the users pass (its author gate).
    for fb_data in _stream_rows(db, fileobj, "grading_feedback.item"):
        _insert_grading_feedback(ctx, fb_data)

    # Older exports may still carry a "project_members" array (table retired
    # in migration 108). It is simply not read.

    for assignment_data in _stream_rows(db, fileobj, "task_assignments.item"):
        _insert_task_assignment(ctx, assignment_data)

    for qr_data in _stream_rows(db, fileobj, "questionnaire_responses.item"):
        _insert_questionnaire_response(ctx, qr_data)
    for par_data in _stream_rows(db, fileobj, "post_annotation_responses.item"):
        _insert_post_annotation_response(ctx, par_data)
    _remap_imported_rubric_links(
        db, ctx.imported_rubric_ids, ctx.id_mappings["task_rubrics"]
    )
    _warn_missing_graph_heads(ctx)
    ctx.variant_designs.finalize()
    _default_imported_grade_scale(ctx)
    # Results of earlier metric implementations in an older export get their
    # legacy ids, as migrations 184 and 185 gave them to stored ones.
    relabelled = relabel_legacy_imports(db, ctx.new_project_id)

    # Commit all changes
    result = _commit(
        db,
        {
            **_full_import_result(ctx, project_data, original_title, new_title),
            **ctx.variant_designs.stats(),
            **_relabel_stats(relabelled),
        },
        before_commit,
    )

    _notify_project_imported(ctx, new_title)

    return result


# ---------------------------------------------------------------------------
# Merge import: results of an exported copy back into the original project
# ---------------------------------------------------------------------------
#
# The workflow it serves: a project is exported from one deployment, imported
# on another (each task remembers the id it came from, ``source_task_id``),
# a new model is generated and evaluated there, and the copy is exported
# again. Merging that export into the original project adds the new model's
# generation jobs, generations and evaluation runs (with their metrics, judge
# runs and judged rows) next to the results the project already has, and
# skips every result it already holds, so re-running the same merge changes
# nothing. Tasks are never created: every exported task has to be one of the
# project's tasks, or nothing is imported.
#
# What counts as "already present":
# - a task: the project task the exported one came from or was copied to
#   (``source_task_id`` in either direction, or a shared origin), else the
#   one task with identical data;
# - a generation job: same task, model and creation time;
# - a generation: same task, model, run index and response text;
# - an evaluation run: same model and creation time (a run that is present
#   brings nothing: its metrics, judge runs and rows are present too);
# - a Bewertungsbogen: the sheet of the matched task with the same title,
#   criteria, structure and total. Merged gradings are pointed at it; a sheet
#   the project lacks is added (as a candidate when the task already has an
#   active one), so the gradings scored against it stay joinable.
#
# Annotations, comments, feedback, assignments and human-evaluation data
# are not merged, and neither are evaluation rows that grade an
# annotation rather than a generation.

MERGE_TASK_MISMATCH = "merge_task_mismatch"
#: A merge whose rows would land under model ids this deployment does not know.
MERGE_UNKNOWN_MODELS = "merge_unknown_models"

# Model ids of evaluation runs that name no model: legacy or multi-model runs
# ("unknown"), the human grading singletons and the immediate-eval runs.
_PSEUDO_MODEL_IDS = PSEUDO_RUN_MODEL_IDS
# Labels of runs that never grade model generations, so never a relabel.
_NON_MODEL_RUN_LABELS = _PSEUDO_MODEL_IDS - {MULTI_MODEL_RUN_LABEL}


def _is_pseudo_model(model_id) -> bool:
    return not isinstance(model_id, str) or not model_id or (
        model_id in _PSEUDO_MODEL_IDS or model_id.startswith("annotator:")
    )

# Entity types a merge consumes, in FK-dependency order, with the array key of
# the comprehensive JSON format.
_MERGE_STREAMS = (
    ("variant_design", "variant_designs"),
    ("user", "users"),
    ("task", "tasks"),
    ("task_rubric", "task_rubrics"),
    ("task_rubric_graph", "task_rubric_graphs"),
    ("response_generation", "response_generations"),
    ("generation", "generations"),
    ("evaluation", "evaluations"),
    ("evaluation_metric", "evaluation_metrics"),
    ("evaluation_judge_run", "evaluation_judge_runs"),
    ("task_evaluation", "task_evaluations"),
)
_MERGE_TYPES = {rtype for rtype, _ in _MERGE_STREAMS}


def _utc_key(value) -> Optional[str]:
    """A timestamp as a comparable key (naive values are taken as UTC)."""
    dt = _parse_iso(value)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _digest(value) -> str:
    if not isinstance(value, str):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class _MergeState:
    """What the target project already holds, plus the merge's bookkeeping."""

    def __init__(self, db, project_id: str):
        self.tasks_by_id: Set[str] = set()
        self.tasks_by_source: Dict[str, List[str]] = {}
        self.tasks_by_data: Dict[str, List[str]] = {}
        # Canonical meta.benger_variant per task holding one: a merged task must sit
        # in the same cell of the same design as the task it lands on.
        self.variants: Dict[str, str] = {}
        self.variant_mismatch: List[str] = []
        for task_id, source_id, data, meta in (
            db.query(Task.id, Task.source_task_id, Task.data, Task.meta)
            .filter(Task.project_id == project_id)
            .yield_per(_IMPORT_BATCH)
        ):
            variant = _merge_variant_key(meta)
            if variant is not None:
                self.variants[task_id] = variant
            self.tasks_by_id.add(task_id)
            if source_id:
                self.tasks_by_source.setdefault(source_id, []).append(task_id)
            self.tasks_by_data.setdefault(_digest(data), []).append(task_id)
        self.claimed: Dict[str, str] = {}  # target task id -> exported task id
        self.tasks_seen = 0
        self.unmatched: List[str] = []
        self.ambiguous: List[str] = []
        self.tasks_checked = False

        task_ids = list(self.tasks_by_id)
        self.rubrics: Dict[tuple, str] = {}
        self.active_rubric_tasks: Set[str] = set()
        self.second_active_rubric_tasks: Set[str] = set()
        if task_ids:
            for rubric in (
                db.query(TaskRubric)
                .filter(TaskRubric.task_id.in_(task_ids))
                .yield_per(_IMPORT_BATCH)
            ):
                shape = {
                    "title": rubric.title,
                    "criteria": rubric.criteria,
                    "structure": rubric.structure,
                    "total_points": rubric.total_points,
                }
                self.rubrics[(rubric.task_id, _rubric_digest(shape))] = rubric.id
                if rubric.status == "active":
                    self.active_rubric_tasks.add(rubric.task_id)
                elif rubric.status == "second_active":
                    self.second_active_rubric_tasks.add(rubric.task_id)
        self.jobs: Dict[tuple, str] = {}
        self.generations: Dict[tuple, str] = {}
        # Models with generation jobs here before the merge, oldest first.
        first_job: Dict[str, Any] = {}
        if task_ids:
            for rg_id, task_id, model_id, created_at in (
                db.query(
                    ResponseGeneration.id,
                    ResponseGeneration.task_id,
                    ResponseGeneration.model_id,
                    ResponseGeneration.created_at,
                )
                .filter(ResponseGeneration.task_id.in_(task_ids))
                .yield_per(_IMPORT_BATCH)
            ):
                self.jobs[(task_id, model_id, _utc_key(created_at))] = rg_id
                if isinstance(model_id, str):
                    seen = first_job.get(model_id)
                    if model_id not in first_job or (
                        created_at and (seen is None or created_at < seen)
                    ):
                        first_job[model_id] = created_at
            for gen_id, task_id, model_id, run_index, content in (
                db.query(
                    Generation.id,
                    Generation.task_id,
                    Generation.model_id,
                    Generation.run_index,
                    Generation.response_content,
                )
                .filter(Generation.task_id.in_(task_ids))
                .yield_per(_IMPORT_BATCH)
            ):
                self.generations[
                    (task_id, model_id, run_index or 0, _digest(content or ""))
                ] = gen_id
        self.runs: Dict[tuple, str] = {}
        # created_at -> [(model_id, run_id)], for _present_run's relabel match.
        self.runs_by_created: Dict[Any, List[tuple]] = {}
        # Human-graded method -> the project's singleton run of it.
        self.human_runs: Dict[str, str] = {}
        # (label a relabel superseded, created_at) -> run, so a run exported
        # before a relabel of stored runs still finds its relabelled copy.
        superseded_labels: Dict[tuple, str] = {}
        for run_id, model_id, created_at, meta in db.query(
            EvaluationRun.id,
            EvaluationRun.model_id,
            EvaluationRun.created_at,
            EvaluationRun.eval_metadata,
        ).filter(EvaluationRun.project_id == project_id):
            self.runs[(model_id, _utc_key(created_at))] = run_id
            self.runs_by_created.setdefault(_utc_key(created_at), []).append(
                (model_id, run_id)
            )
            for label in run_label_aliases(model_id, meta)[1:]:
                superseded_labels.setdefault((label, _utc_key(created_at)), run_id)
            human_metric = _human_run_metric(model_id, meta)
            if human_metric:
                self.human_runs[human_metric] = run_id
        # A run's own label wins over a label another run once had.
        for key, run_id in superseded_labels.items():
            self.runs.setdefault(key, run_id)

        # Generation jobs whose rows are held back until a generation needs
        # them, so a job whose every generation is present adds nothing.
        self.pending_jobs: Dict[str, dict] = {}
        self.existing_jobs_loaded: Set[str] = set()
        self.added_models: List[str] = []
        self.models_present = sorted(
            first_job,
            key=lambda m: (
                first_job[m] is None,
                first_job[m].timestamp() if first_job[m] else 0,
                m,
            ),
        )
        # Model id in the file -> its rows (generations, runs, judge runs)
        # the merge adds and finds present, for the unknown-model check and
        # the dry-run preview.
        self.file_models: Dict[str, Dict[str, int]] = {}
        self.added = {
            "task_rubrics": 0,
            "task_rubric_graphs": 0,
            "response_generations": 0,
            "generations": 0,
            "evaluations": 0,
            "evaluation_metrics": 0,
            "evaluation_judge_runs": 0,
            "task_evaluations": 0,
        }
        self.skipped = {
            "response_generations": 0,
            "generations": 0,
            "evaluations": 0,
            "task_evaluations": 0,
        }


def _merge_variant_key(meta) -> Optional[str]:
    if isinstance(meta, dict) and meta.get(_vd.META_KEY) is not None:
        return _vd.canonical_json(meta[_vd.META_KEY])
    return None


def _merge_variant_design(state: "_MergeState", db, project_id: str, doc: dict) -> None:
    """A design in the merged file must equal the project's design of that
    key; one the project lacks only matters through its tasks (each must
    carry the target task's assignment, see ``_merge_task``)."""
    if not _experiments_on():
        # The variant check belongs to variant_experiments (core 2.75).
        return
    key = doc.get("key")
    if not isinstance(key, str):
        raise ImportValidationError(422, "A variant design in the file has no key")
    existing = load_design(db, project_id, key)
    if existing is not None and _vd.canonical_json(existing.spec) != _vd.canonical_json(
        doc.get("spec")
    ):
        raise ImportValidationError(
            409,
            f"The variant design {key!r} of the file differs from the project's; "
            "a merge only adds results to the same experiment, so nothing was "
            "imported.",
            code=MERGE_TASK_MISMATCH,
        )


def _rubric_digest(row: dict) -> str:
    try:
        total = float(row.get("total_points") or 100.0)
    except (TypeError, ValueError):
        total = 100.0
    return _digest(
        [row.get("title"), row.get("criteria"), row.get("structure"), total]
    )


def _merge_revision_key_conflict(db, task_id: str, rec: dict) -> Optional[str]:
    """The id of a sheet of the target task that is not archived and carries
    the graph revision the exported sheet ``rec`` is graded on under another
    key, else None. Among a task's sheets that are not archived a revision
    names one key (``task_rubric_graphs``), so such a sheet is added
    archived."""
    revision = rec.get("graph_revision_id")
    if not is_revision_id(revision) or rec.get("status") == "archived":
        return None
    scale = rec.get("grade_scale") if isinstance(rec.get("grade_scale"), dict) else None
    for other_id, other_scale in (
        db.query(TaskRubric.id, TaskRubric.grade_scale)
        .filter(
            TaskRubric.task_id == task_id,
            TaskRubric.graph_revision_id == revision,
            TaskRubric.status != "archived",
        )
        .order_by(TaskRubric.id)
    ):
        if other_scale != scale:
            return other_id
    return None


def _merge_task_rubric(ctx, state: "_MergeState", rec: dict) -> None:
    task_id = ctx.id_mappings["tasks"].get(rec.get("task_id"))
    old_id = rec.get("id")
    if not task_id or not isinstance(old_id, str) or not old_id:
        return
    key = (task_id, _rubric_digest(rec))
    existing = state.rubrics.get(key)
    if existing:
        ctx.id_mappings["task_rubrics"][old_id] = existing
        return
    other_id = _merge_revision_key_conflict(ctx.db, task_id, rec)
    if other_id is not None:
        logger.warning(
            f"[merge {ctx.new_project_id}] sheet {old_id!r} is graded on graph revision "
            f"{rec.get('graph_revision_id')}, which sheet {other_id} of the task carries "
            "under another key; adding it archived"
        )
        rec = {**rec, "status": "archived"}
    _insert_task_rubric(ctx, rec)
    new_id = ctx.id_mappings["task_rubrics"].get(old_id)
    if new_id:
        state.rubrics[key] = new_id
        state.added["task_rubrics"] += 1


def _merge_task_rubric_graph(ctx, state: "_MergeState", rec: dict) -> None:
    """A graph revision of a sheet the merge added (the rows of a sheet it
    matched to one of the project's are left out, see
    ``_insert_task_rubric_graph``)."""
    before = ctx.rubric_graphs
    _insert_task_rubric_graph(ctx, rec)
    state.added["task_rubric_graphs"] += ctx.rubric_graphs - before


def _human_run_metric(model_id, eval_metadata) -> Optional[str]:
    """The human-graded method of a project's singleton run (one per method,
    each behind its own partial unique index), or None for any other run."""
    if model_id != "human":
        return None
    metric = run_metric(eval_metadata)
    return metric if is_human_graded_metric(metric) else None


def _merge_user(ctx: _FullImportContext, user_data: dict) -> None:
    """Map an exported user onto an existing account (same id, else same
    email). A merge creates no placeholder accounts: rows of an unknown
    author fall back to the importing user, as every create-new import does
    for job and run creators."""
    old_user_id = user_data.get("id")
    if not isinstance(old_user_id, str) or not old_user_id:
        return
    matched_id = ctx.db.query(User.id).filter(User.id == old_user_id).scalar()
    email = user_data.get("email")
    if matched_id is None and email:
        matched_id = (
            ctx.db.query(User.id)
            .filter(func.lower(User.email) == email.strip().lower())
            .scalar()
        )
    if matched_id is not None:
        ctx.id_mappings["users"][old_user_id] = matched_id
        ctx.matched_user_ids[old_user_id] = matched_id


def _merge_task(ctx: _FullImportContext, state: _MergeState, task_data: dict) -> None:
    state.tasks_seen += 1
    old_id = task_data.get("id")
    source_id = task_data.get("source_task_id")
    label = str(old_id or f"#{state.tasks_seen}")

    def _free(ids):
        return [t for t in ids if t not in state.claimed]

    # Strongest evidence first: the project task this one was copied from,
    # this very task (an export of the project itself), a copy of it, a
    # sibling copy of the same origin, and only then identical data.
    candidates: List[str] = []
    for ids in (
        [source_id] if source_id in state.tasks_by_id else [],
        [old_id] if old_id in state.tasks_by_id else [],
        state.tasks_by_source.get(old_id, []) if old_id else [],
        state.tasks_by_source.get(source_id, []) if source_id else [],
    ):
        free = _free(ids)
        if len(free) == 1:
            candidates = free
            break
        if len(free) > 1:
            state.ambiguous.append(label)
            return
    if not candidates:
        free = _free(state.tasks_by_data.get(_digest(task_data.get("data", {})), []))
        if len(free) > 1:
            state.ambiguous.append(label)
            return
        candidates = free
    if not candidates:
        state.unmatched.append(label)
        return
    target = candidates[0]
    state.claimed[target] = label
    # The variant check belongs to variant_experiments (core 2.75).
    if _experiments_on() and _merge_variant_key(task_data.get("meta")) != state.variants.get(
        target
    ):
        state.variant_mismatch.append(label)
    if old_id:
        ctx.id_mappings["tasks"][old_id] = target


def _merge_check_tasks(state: _MergeState) -> None:
    """Refuse the whole merge (nothing written yet) unless every exported
    task found exactly one task of this project."""
    if state.tasks_checked:
        return
    state.tasks_checked = True
    if state.tasks_seen == 0:
        raise ImportValidationError(
            400, "The export holds no tasks to merge", code=MERGE_TASK_MISMATCH
        )
    problems = []
    if state.unmatched:
        problems.append(
            f"{len(state.unmatched)} match no task of this project "
            f"(e.g. {', '.join(state.unmatched[:3])})"
        )
    if state.ambiguous:
        problems.append(
            f"{len(state.ambiguous)} match more than one "
            f"(e.g. {', '.join(state.ambiguous[:3])})"
        )
    if state.variant_mismatch:
        problems.append(
            f"{len(state.variant_mismatch)} sit in a different cell of a variant "
            f"design than the task they match "
            f"(e.g. {', '.join(state.variant_mismatch[:3])})"
        )
    if problems:
        raise ImportValidationError(
            409,
            f"Of the {state.tasks_seen} tasks in the export, "
            + " and ".join(problems)
            + ". A merge only adds results to the tasks this project already "
            "has, so nothing was imported. Import the file as a new project "
            "instead, or merge it into the project it was exported from.",
            code=MERGE_TASK_MISMATCH,
        )


def _merge_response_generation(ctx, state: _MergeState, rec: dict) -> None:
    old_id = rec.get("id")
    task_id = ctx.id_mappings["tasks"].get(rec.get("task_id"))
    if not old_id or not task_id:
        return
    key = (task_id, _map_model(ctx, rec.get("model_id")), _utc_key(rec.get("created_at")))
    existing = state.jobs.get(key) if key[2] else None
    if existing:
        ctx.id_mappings["response_generations"][old_id] = existing
        state.skipped["response_generations"] += 1
    else:
        state.pending_jobs[old_id] = rec


def _merge_generation(ctx, state: _MergeState, rec: dict) -> None:
    old_id = rec.get("id")
    task_id = ctx.id_mappings["tasks"].get(rec.get("task_id"))
    if not old_id or not task_id:
        return
    model_id = _map_model(ctx, rec.get("model_id"))
    key = (
        task_id,
        model_id,
        rec.get("run_index") or 0,
        _digest(rec.get("response_content") or ""),
    )
    existing = state.generations.get(key)
    if existing:
        ctx.id_mappings["generations"][old_id] = existing
        state.skipped["generations"] += 1
        _tally_model(state, rec.get("model_id"), added=False)
        return
    old_job_id = rec.get("generation_id")
    pending = state.pending_jobs.pop(old_job_id, None)
    if pending is not None:
        _insert_response_generation(ctx, pending)
        state.added["response_generations"] += 1
        _note_model(state, _map_model(ctx, pending.get("model_id")))
        # A job created by this merge holds no runs yet.
        state.existing_jobs_loaded.add(
            ctx.id_mappings["response_generations"].get(old_job_id)
        )
    job_id = ctx.id_mappings["response_generations"].get(old_job_id)
    if not job_id:
        return
    if job_id not in state.existing_jobs_loaded:
        # A job already on this project: its runs keep their indexes.
        state.existing_jobs_loaded.add(job_id)
        taken = ctx.run_indexes.setdefault(job_id, set())
        taken.update(
            r for (r,) in ctx.db.query(Generation.run_index).filter(
                Generation.generation_id == job_id
            )
        )
    _insert_generation(ctx, rec)
    state.generations[key] = ctx.id_mappings["generations"][old_id]
    state.added["generations"] += 1
    _tally_model(state, rec.get("model_id"), added=True)
    _note_model(state, model_id)


def _present_run(state: _MergeState, model_id, created) -> Optional[str]:
    """The run here that a file's run (``model_id``, ``created``) is a copy of.

    Matched by label and creation time. A run's label can change after it
    was copied: a run over several models (or one exported before the
    finalization labelled runs from their rows) says "unknown" on one side
    and names its model on the other. So a run labelled "unknown" on either
    side also matches the one run created at the same instant, as long as
    that instant names exactly one candidate. A run relabelled through
    ``/api/admin/evaluation-runs/relabel`` is also indexed under the labels
    it carried before (``eval_metadata["relabel_history"]``).
    """
    if not created:
        return None
    exact = state.runs.get((model_id, created))
    if exact:
        return exact
    if model_id in _NON_MODEL_RUN_LABELS:
        return None
    candidates = [
        run_id
        for existing_model, run_id in state.runs_by_created.get(created, ())
        if MULTI_MODEL_RUN_LABEL in (model_id, existing_model)
        and existing_model not in _NON_MODEL_RUN_LABELS
    ]
    return candidates[0] if len(candidates) == 1 else None


def _merge_evaluation(ctx, state: _MergeState, rec: dict) -> None:
    old_id = rec.get("id")
    if not old_id:
        return
    model_id = _map_model(ctx, rec.get("model_id"))
    created = _utc_key(rec.get("created_at"))
    # The file's run may itself have been relabelled after the copy here
    # was made: its superseded labels name the copy too.
    labels = [model_id] + [
        _map_model(ctx, label)
        for label in run_label_aliases(
            rec.get("model_id"), rec.get("eval_metadata")
        )[1:]
    ]
    present = next(
        (run for label in labels if (run := _present_run(state, label, created))), None
    ) or state.human_runs.get(_human_run_metric(model_id, rec.get("eval_metadata")))
    if present:
        # Not mapped on purpose: its metrics, judge runs and rows are skipped.
        state.skipped["evaluations"] += 1
        _tally_model(state, rec.get("model_id"), added=False)
        return
    _insert_evaluation(ctx, rec)
    new_id = ctx.id_mappings["evaluations"][old_id]
    state.runs[(model_id, created)] = new_id
    for label in labels[1:]:
        state.runs.setdefault((label, created), new_id)
    if created:
        state.runs_by_created.setdefault(created, []).append((model_id, new_id))
    human_metric = _human_run_metric(model_id, rec.get("eval_metadata"))
    if human_metric:
        state.human_runs[human_metric] = new_id
    state.added["evaluations"] += 1
    _tally_model(state, rec.get("model_id"), added=True)
    # A run's label is not a model whose results the grid should show: only
    # the models of merged generations join the model selection.


def _merge_evaluation_metric(ctx, state: _MergeState, rec: dict) -> None:
    if ctx.id_mappings["evaluations"].get(rec.get("evaluation_id")):
        _insert_evaluation_metric(ctx, rec)
        state.added["evaluation_metrics"] += 1


def _merge_evaluation_judge_run(ctx, state: _MergeState, rec: dict) -> None:
    if ctx.id_mappings["evaluations"].get(rec.get("evaluation_id")):
        _insert_evaluation_judge_run(ctx, rec)
        state.added["evaluation_judge_runs"] += 1
        _tally_model(state, rec.get("judge_model_id"), added=True)


def _merge_task_evaluation(ctx, state: _MergeState, rec: dict) -> None:
    if not ctx.id_mappings["evaluations"].get(rec.get("evaluation_id")):
        state.skipped["task_evaluations"] += 1
        return
    # A row grading an annotation needs that annotation, which a merge does
    # not bring along.
    if rec.get("annotation_id") and not rec.get("generation_id"):
        state.skipped["task_evaluations"] += 1
        return
    if rec.get("generation_id") and not ctx.id_mappings["generations"].get(
        rec.get("generation_id")
    ):
        state.skipped["task_evaluations"] += 1
        return
    if not ctx.id_mappings["tasks"].get(rec.get("task_id")):
        state.skipped["task_evaluations"] += 1
        return
    _insert_task_evaluation(ctx, rec)
    state.added["task_evaluations"] += 1


def _tally_model(state: _MergeState, source_model_id, *, added: bool) -> None:
    """Count a merged row under the model id the file gives it."""
    if _is_pseudo_model(source_model_id):
        return
    row = state.file_models.setdefault(source_model_id, {"added": 0, "present": 0})
    row["added" if added else "present"] += 1


def _merge_model_report(ctx, state: _MergeState) -> List[dict]:
    """Every model id the file's results name, what it maps to here and
    whether that model exists on this deployment, with the rows it adds and
    the rows found present."""
    from models import LLMModel  # lazy, as in _split_accessible_model_ids

    targets = {src: _map_model(ctx, src) for src in state.file_models}
    names = dict(
        ctx.db.query(LLMModel.id, LLMModel.name)
        .filter(LLMModel.id.in_(set(targets.values())))
        .all()
    ) if targets else {}
    return [
        {
            "source_model_id": src,
            "model_id": targets[src],
            "mapped": src in ctx.model_id_map,
            "known": targets[src] in names,
            "name": names.get(targets[src]),
            "rows_added": counts["added"],
            "rows_present": counts["present"],
        }
        for src, counts in sorted(state.file_models.items())
    ]


def _merge_check_models(report: List[dict]) -> None:
    """Refuse the merge (the caller rolls back) when rows would land under a
    model id this deployment does not know. Custom models get a new id on
    every deployment, so such rows are orphans the grid never shows, and the
    corrective merge with the right map would add them a second time."""
    unknown = [r for r in report if not r["known"] and r["rows_added"]]
    if not unknown:
        return
    listed = ", ".join(
        r["source_model_id"]
        + ("" if r["model_id"] == r["source_model_id"] else f" -> {r['model_id']}")
        for r in unknown[:10]
    )
    raise ImportValidationError(
        409,
        f"{len(unknown)} model id(s) of the export do not exist on this "
        f"deployment: {listed}. Map each of them to a model here with "
        "model_id_map (every custom model, also one that was mapped on the "
        "way into the copy) and merge again. Nothing was imported.",
        code=MERGE_UNKNOWN_MODELS,
    )


def _note_model(state: _MergeState, model_id) -> None:
    if (
        isinstance(model_id, str)
        and model_id not in ("unknown", "human")
        and model_id not in state.added_models
    ):
        state.added_models.append(model_id)


_MERGE_DISPATCH = {
    "task_rubric_graph": _merge_task_rubric_graph,
    "response_generation": _merge_response_generation,
    "generation": _merge_generation,
    "evaluation": _merge_evaluation,
    "evaluation_metric": _merge_evaluation_metric,
    "evaluation_judge_run": _merge_evaluation_judge_run,
    "task_evaluation": _merge_task_evaluation,
}


def _iter_merge_records(db, fileobj):
    """``(project_data, records)`` of a comprehensive JSON or NDJSON export,
    where ``records`` yields ``(type, record)`` in FK-dependency order."""
    if _is_ndjson_stream(fileobj):
        records = _iter_ndjson_records(fileobj)
        try:
            meta = next(records)
        except StopIteration:
            raise ImportValidationError(400, "Empty NDJSON export")
        except ValueError as exc:
            raise ImportValidationError(400, f"Invalid JSON format: {exc}")
        if not isinstance(meta, dict) or meta.get("_type") != "meta":
            raise ImportValidationError(400, "NDJSON export must start with a meta record")
        if not str(meta.get("format_version", "1.0.0")).startswith("1."):
            raise ImportValidationError(400, "Unsupported export format version")

        def _ndjson():
            saw_end = False
            try:
                for record in records:
                    if not isinstance(record, dict):
                        raise ImportValidationError(400, "Each NDJSON record must be an object")
                    rtype = record.get("_type")
                    if rtype == "end":
                        saw_end = True
                        break
                    if rtype in _MERGE_TYPES:
                        yield rtype, record
            except ValueError as exc:
                raise ImportValidationError(400, f"Invalid JSON in NDJSON record: {exc}")
            if not saw_end:
                raise ImportValidationError(400, "Truncated NDJSON export: missing end record")

        return meta.get("project") or {}, _ndjson()

    try:
        top_obj, kinds = read_top_object(fileobj, {"format_version", "project"})
    except ijson.JSONError:
        raise ImportValidationError(400, "Invalid JSON format")
    if _is_nested_task_export(fileobj, top_obj, kinds):
        raise ImportValidationError(
            400,
            "This file is a task export from the Project data page. A merge "
            "needs a full project export (comprehensive JSON or NDJSON).",
            code=TASK_EXPORT_NOT_PROJECT,
        )
    if not str(top_obj.get("format_version", "1.0.0")).startswith("1."):
        raise ImportValidationError(400, "Unsupported export format version")

    def _json():
        for rtype, key in _MERGE_STREAMS:
            for record in _stream_rows(db, fileobj, f"{key}.item"):
                yield rtype, record

    return top_obj.get("project") or {}, _json()


def _add_merged_models_to_project(ctx, state: _MergeState, project, project_data) -> List[str]:
    """Put the models the merge brought in on the project's model selection,
    so the generation grid shows them next to the others. Only models this
    deployment knows and the importer may use; returns the ids added.

    The grid shows exactly the selection. An empty one (a project generated
    through the API, or a copy of one) is first seeded with the models that
    already have generations here, or the merge would leave only the merged
    models visible."""
    selected_now = ((project.generation_config or {}).get("selected_configuration") or {})
    current = list(selected_now.get("models") or [])
    merged = [m for m in state.added_models if m not in current]
    if not merged:
        return []
    seeds = [] if current else [m for m in state.models_present if m not in merged]
    candidates = seeds + merged
    importing_user = (
        ctx.db.query(User)
        .options(joinedload(User.organization_memberships))
        .filter(User.id == ctx.user_id)
        .first()
    )
    try:
        kept, dropped = _split_accessible_model_ids(ctx, candidates, importing_user)
    except Exception as e:  # noqa: BLE001 - the results are in; the selection is a convenience
        logger.warning(f"Merge: could not check the merged models, selection unchanged: {e}")
        return []
    if dropped:
        logger.warning(
            "Merge: %d merged model id(s) are unknown here or not usable by the "
            "importing user and were not added to the model selection: %s",
            len(dropped),
            dropped,
        )
    added = [m for m in kept if m in merged]
    if not added:
        return []
    exported_configs = (
        ((project_data.get("generation_config") or {}).get("selected_configuration") or {})
        .get("model_configs")
        or {}
    )
    exported_configs = {_map_model(ctx, k): v for k, v in exported_configs.items()}
    config = copy.deepcopy(project.generation_config or {})
    selected = config.setdefault("selected_configuration", {})
    selected["models"] = current + kept
    model_configs = selected.get("model_configs")
    for model_id in added:
        if model_id in exported_configs:
            if not isinstance(model_configs, dict):
                model_configs = {}
            model_configs.setdefault(model_id, exported_configs[model_id])
    if isinstance(model_configs, dict):
        selected["model_configs"] = model_configs
    project.generation_config = config
    if isinstance(project.llm_model_ids, list):
        project.llm_model_ids = list(project.llm_model_ids) + [
            m for m in kept if m not in project.llm_model_ids
        ]
    return added


@_variant_errors_as_import_errors
def run_merge_import(
    db,
    project_id: str,
    fileobj,
    user_id: str,
    model_id_map: Optional[Dict[str, str]] = None,
    before_commit: BeforeCommit = None,
    dry_run: bool = False,
) -> dict:
    """Merge the results of a full project export into an existing project.

    See the section comment above for what is added and what counts as
    present. Accepts the comprehensive JSON and the NDJSON format (plain,
    gzipped or the projects list's single-project zip). Refuses with
    ``ImportValidationError(409, code=MERGE_TASK_MISMATCH)`` before writing
    anything when an exported task is not one of the project's, and with
    ``ImportValidationError(409, code=MERGE_UNKNOWN_MODELS)`` before
    committing when rows would land under a model id this deployment does
    not know. Commits once; the caller owns rollback on failure.
    ``before_commit``: see the module docstring.

    ``dry_run`` runs the same merge and rolls it back (``before_commit`` is
    not called): the result holds what the merge would add and skip and
    every model id of the file with what it maps to and whether it exists
    here (``statistics.models``), the source ids a merge would refuse until
    they are mapped (``statistics.unknown_models``) instead of refusing, and
    the models the user may map them to (``statistics.available_models``).
    """
    model_id_map = normalize_model_id_map(model_id_map)
    project = db.query(Project).filter(Project.id == project_id).first()
    if project is None:
        raise ImportValidationError(404, "Project not found")
    fileobj = _maybe_decompress(_maybe_unzip(fileobj))
    project_data, records = _iter_merge_records(db, fileobj)

    ctx = _FullImportContext(db, user_id, model_id_map)
    ctx.new_project_id = project_id
    ctx.organization_id = _project_organization_id(db, project_id)
    ctx.rubric_review_required = bool(project.rubric_review_required)
    state = _MergeState(db, project_id)
    # One active Bewertungsbogen per task: an added sheet becomes a candidate
    # where the task already has one (see _insert_task_rubric).
    ctx.active_rubric_tasks = set(state.active_rubric_tasks)
    ctx.second_active_rubric_tasks = set(state.second_active_rubric_tasks)

    handled = 0
    for rtype, record in records:
        if rtype == "variant_design":
            _merge_variant_design(state, db, project_id, record)
            continue
        if rtype == "user":
            _merge_user(ctx, record)
            continue
        if rtype == "task":
            _merge_task(ctx, state, record)
            continue
        _merge_check_tasks(state)
        if rtype == "task_rubric":
            _merge_task_rubric(ctx, state, record)
            continue
        _MERGE_DISPATCH[rtype](ctx, state, record)
        handled += 1
        flush_every(db, handled, _IMPORT_BATCH)
    _merge_check_tasks(state)
    _remap_imported_rubric_links(
        db, ctx.imported_rubric_ids, ctx.id_mappings["task_rubrics"]
    )
    _warn_missing_graph_heads(ctx)
    model_report = _merge_model_report(ctx, state)
    if not dry_run:
        _merge_check_models(model_report)

    project = db.query(Project).filter(Project.id == project_id).one()
    models_added = _add_merged_models_to_project(ctx, state, project, project_data)

    result = {
        "message": (
            "Preview only, nothing was imported"
            if dry_run
            else "Results merged into the project"
        ),
        "project_id": project_id,
        "project_url": f"/projects/{project_id}",
        "statistics": {
            "merged": True,
            "matched_tasks": len(state.claimed),
            "added_counts": dict(state.added),
            "skipped_present_counts": dict(state.skipped),
            "models_added_to_project": models_added,
            "model_id_map": dict(ctx.model_id_map),
            "models": model_report,
            "dry_run": dry_run,
        },
    }
    if dry_run:
        db.rollback()
        result["statistics"]["unknown_models"] = [
            m["source_model_id"] for m in model_report if not m["known"] and m["rows_added"]
        ]
        result["statistics"]["available_models"] = mappable_models(db, user_id)
        return result
    result.update(_relabel_stats(relabel_legacy_imports(db, project_id)))
    return _commit(db, result, before_commit)
