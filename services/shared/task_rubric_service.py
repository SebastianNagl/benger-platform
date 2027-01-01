"""Write-side invariants for per-task rubrics (Bewertungsbogen), async.

One implementation of "how a rubric row changes" shared by the platform
router (``routers/task_rubrics.py``) and the extended overlay (the
Bewertungsbogen PATCH endpoint, the Vertretbar exam create/content PUT):

- ``create_task_rubric``: validate → normalize → derive ``criteria`` and
  ``total_points`` from the structure → row (optionally activated). The
  optional penalty lines (``rubric_penalties``) are validated and stored in
  their own column.
- ``edit_task_rubric``: a rubric that already scored gradings is never
  rewritten in place — its ``details.rubric_id`` references must keep
  resolving to the instrument the grade was computed against. Such a rubric
  is CLONED (new row carries the edit, old row archived with
  ``superseded_by``); an unreferenced rubric is edited in place. A change of
  the outline, the Notenschlüssel or the penalty lines is a content change;
  the clone keeps whatever the edit does not change, penalties included.
- ``activate_task_rubric`` / ``archive_task_rubric``: the one-active-per-task
  invariant (``ux_task_rubrics_one_active`` is non-deferred, so demotion is
  flushed before promotion) plus the ``task.data["bewertungsbogen"]`` mirror.
  ``slot=2`` makes a sheet the task's second active sheet instead
  (``status = "second_active"``, one per task by
  ``ux_task_rubrics_one_second_active``): it grades only where a judge
  config asks for it and is never mirrored; the caller checks the flag
  ``solution_graphs`` for the person who asks.
  On a project with ``rubric_review_required`` a sheet is activated only
  when a person confirmed it (``review_state == "confirmed"``), else
  ``RubricReviewRequired`` is raised before any write. Every activation path
  (create with ``status="active"``, the clone of an edited active sheet, the
  platform routes and the overlay's own writes) goes through this rule.
- ``remirror_project_rubrics`` (async) / ``remirror_project_rubrics_sync``:
  the mirror shows the exam's Notenschlüssel, so every writer of
  ``evaluation_config.grade_scale`` re-renders the mirrors of the project
  after a key change. Two entry points over one SQL builder: the extended
  exam router and the project PATCH run on the async lane, the eval-config
  PUT on the sync one.
- Solution graphs (``task_rubric_graphs``): ``create_task_rubric`` and
  ``edit_task_rubric`` take the sheet's graph (``graph=``) together with its
  projection and record it as the sheet's new graph revision; the clone
  made for an edit of a graded sheet records the edit's graph. On an edit
  a new revision must come with its whole projection, ``structure`` and
  ``penalties`` (``None`` for none), in the same call, else
  ``RubricValidationError`` (``GRAPH_PROJECTION_MISSING``; a create takes
  ``structure`` anyway and an omitted ``penalties`` stores none): the platform
  cannot compute the projection of a contract it does not own, so it
  enforces that the writer that owns it passes it, and no write leaves the
  outline or penalty lines of an earlier revision in place. A sheet that
  carries a graph refuses an outline or penalty edit that does not come
  with a new graph revision (``GRAPH_BACKED_EDIT``); a title edit stays
  allowed. A key (Notenschlüssel) change needs no new revision: it records
  the current revision again under the new key (``rekeyed``), in place on
  a sheet that graded nothing and on the clone of a graded one, so every
  grading keeps the sheet and key it was graded with. ``graph_change=
  "reimported"`` records a new base without a parent after the outline
  changed outside the graph (``edit_task_rubric`` only). A revision names
  one key among the task's sheets that are not archived: a write (create,
  edit in place, the clone) whose revision another such sheet carries
  under another ``grade_scale`` raises ``RubricValidationError``, and so
  does the activation of an archived sheet whose revision a live sheet
  carries under another key (naming both sheets). A graph or key edit of a sheet that
  earlier edits replaced, or a graph written against a stale base, raises
  ``GraphRevisionConflict`` (naming the last sheet of the ``superseded_by``
  chain).
- ``set_rubric_actor`` / ``set_rubric_actor_sync``: name the person behind
  the sheet writes of a transaction, for the versions the database records
  at commit (``task_rubric_versions``). The write functions above call it
  with their ``actor_id``.

Callers own the transaction (``await db.commit()``); every function flushes
so ids and the unique index are settled when it returns.
"""

from __future__ import annotations

import json
import logging
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import and_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from grade_scale_history import GRADE_SCALE_KEY, grade_scale_changed
from project_models import RUBRIC_ACTOR_SETTING, Project, Task, TaskRubric
from rubric_penalties import (
    normalize_penalties,
    penalties_equal,
    reanchor_penalties,
    validate_penalties,
)
from task_rubric_graphs import (
    CHANGE_RECORDED,
    WRITER_CHANGES,
    GraphDocumentError,
    change_errors,
    check_graph_base,
    revision_key_conflict,
    revision_key_conflict_message,
    current_graph,
    record_graph_revision,
    validate_graph_document,
)
from rubric_structure import (
    criteria_from_structure,
    grade_scale_applies,
    mirror_rubric_into_task_data,
    normalize_grade_scale,
    normalize_structure,
    rubric_mirror_text,
    total_points_from_structure,
    validate_grade_scale,
    validate_structure,
)

logger = logging.getLogger(__name__)


class _Unset:
    """Sentinel for "field not supplied" (distinct from an explicit ``None``)."""

    _instance: Optional["_Unset"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET: Any = _Unset()


#: ``review_state`` of a sheet a person checked and confirmed (the value the
#: activation rule reads; every other value, NULL included, is "not confirmed").
REVIEW_STATE_CONFIRMED = "confirmed"

#: Largest ``origin`` (JSON) ``create_task_rubric`` stores.
MAX_ORIGIN_BYTES = 4096

#: ``status`` of a task's active sheet and of its second active sheet.
STATUS_ACTIVE = "active"
STATUS_SECOND_ACTIVE = "second_active"
#: The status each active slot gives a sheet (slot 1 is "the" active sheet).
ACTIVE_SLOT_STATUS = {1: STATUS_ACTIVE, 2: STATUS_SECOND_ACTIVE}
ACTIVE_STATUSES = (STATUS_ACTIVE, STATUS_SECOND_ACTIVE)

#: The message of an outline or penalty edit of a sheet that carries a
#: graph, without a new graph revision.
GRAPH_BACKED_EDIT = (
    "Dieser Bogen trägt einen Lösungsgraphen: Gliederung und Abzüge sind "
    "seine Projektion und ändern sich nur mit einer neuen Graph-Revision."
)

#: The message of a new graph revision written without its projection.
GRAPH_PROJECTION_MISSING = (
    "Eine neue Graph-Revision kommt mit ihrer Projektion: Gliederung "
    "(structure) und Abzüge (penalties, null für keine) gehören in denselben "
    "Aufruf."
)


def active_slot(status: Optional[str]) -> Optional[int]:
    """The active slot a sheet of ``status`` holds (1, 2), else None."""
    for slot, value in ACTIVE_SLOT_STATUS.items():
        if status == value:
            return slot
    return None


class RubricReviewRequired(Exception):
    """Activation refused: the project requires a confirmed check first."""

    code = "rubric_review_required"

    def __init__(self, rubric_id: str):
        super().__init__(rubric_id)
        self.rubric_id = rubric_id


class RubricValidationError(ValueError):
    """Contract violations of the submitted structure / grade scale.

    ``errors`` is the list of human-readable violations; ``str(exc)`` joins
    them so a router can map the error to ``422 "Invalid Bewertungsbogen: …"``.
    """

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__(self.errors)

    def __str__(self) -> str:
        return "; ".join(self.errors)


# Rows whose LLM or human grading snapshot references the rubric. ``metrics``
# is native JSONB (migration 087); the subquery filters to objects before the
# lateral jsonb_each so scalar blobs never reach the function.
_REFERENCED_SQL = text(
    """
    SELECT 1
    FROM (
        SELECT metrics
        FROM task_evaluations
        WHERE task_id = :task_id AND jsonb_typeof(metrics) = 'object'
    ) te, jsonb_each(te.metrics) j
    WHERE jsonb_typeof(j.value) = 'object'
      AND j.value->'details'->>'rubric_id' = :rubric_id
    LIMIT 1
    """
)


async def _project_evaluation_config(db: AsyncSession, project_id: Optional[str]) -> Any:
    """The project's ``evaluation_config`` (it holds the exam's Notenschlüssel
    that the task-data mirror renders)."""
    if not project_id:
        return None
    result = await db.execute(select(Project.evaluation_config).where(Project.id == project_id))
    return result.scalar_one_or_none()


async def _review_required(db: AsyncSession, project_id: Optional[str]) -> bool:
    """``projects.rubric_review_required`` of ``project_id`` (False when unknown)."""
    if not project_id:
        return False
    result = await db.execute(
        select(Project.rubric_review_required).where(Project.id == project_id)
    )
    return bool(result.scalar_one_or_none())


async def ensure_activation_allowed(
    db: AsyncSession, *, rubric_id: str, project_id: Optional[str], review_state: Optional[str]
) -> None:
    """Raise ``RubricReviewRequired`` when the project requires a confirmed
    check and the sheet has none. Writes nothing, so callers run it before
    their first write."""
    if review_state == REVIEW_STATE_CONFIRMED:
        return
    if await _review_required(db, project_id):
        raise RubricReviewRequired(rubric_id)


_SET_ACTOR_SQL = text("SELECT set_config(:name, :actor, true)")


def _set_actor_statement(dialect_name: str, actor_id: Optional[str]):
    if not actor_id or dialect_name != "postgresql":
        return None
    return _SET_ACTOR_SQL.bindparams(name=RUBRIC_ACTOR_SETTING, actor=str(actor_id))


async def set_rubric_actor(db: AsyncSession, actor_id: Optional[str]) -> None:
    """Name ``actor_id`` as the person behind the sheet writes of the current
    transaction, for the versions the database records at commit
    (``task_rubric_versions.actor_id``; see ``TaskRubricVersion``).

    Transaction-local (``set_config(..., true)``), so a pooled connection
    never carries it into another request; a caller that commits and then
    writes again sets it again. ``None`` leaves the setting as it is. The
    write functions of this module call it themselves; a writer that changes
    ``task_rubrics`` rows by other means calls it before its writes.
    """
    connection = await db.connection()
    statement = _set_actor_statement(connection.dialect.name, actor_id)
    if statement is not None:
        await db.execute(statement)


def set_rubric_actor_sync(db: Session, actor_id: Optional[str]) -> None:
    """:func:`set_rubric_actor` for a sync session."""
    connection = db.connection()
    statement = _set_actor_statement(connection.dialect.name, actor_id)
    if statement is not None:
        db.execute(statement)


def _validated_origin(origin: Any) -> Dict[str, Any]:
    if not isinstance(origin, dict):
        raise RubricValidationError(["origin must be an object"])
    try:
        size = len(json.dumps(origin, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise RubricValidationError(["origin must be JSON"]) from None
    if size > MAX_ORIGIN_BYTES:
        raise RubricValidationError(
            [f"origin is {size} bytes, at most {MAX_ORIGIN_BYTES} are stored"]
        )
    return origin


async def rubric_referenced_by_gradings(db: AsyncSession, rubric_id: str, task_id: str) -> bool:
    """True when any task_evaluations row of ``task_id`` was scored against ``rubric_id``."""
    result = await db.execute(_REFERENCED_SQL, {"task_id": task_id, "rubric_id": rubric_id})
    return result.first() is not None


def _node_signature(node: Dict[str, Any]) -> tuple:
    return (
        node.get("level"),
        node.get("kind"),
        node.get("label") or "",
        node.get("title") or "",
        node.get("note"),
        node.get("key"),
        node.get("max_score"),
        node.get("emphasis"),
        tuple(node.get("hints") or []),
        tuple(
            (r.get("text"), r.get("points"), r.get("standard"), r.get("element"))
            for r in node.get("requirements") or []
        ),
    )


def structure_equal(a: Any, b: Any) -> bool:
    """Content equality of two structures after normalization (ids ignored)."""
    if a is None or b is None:
        return a is None and b is None
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    norm_a, norm_b = normalize_structure(a), normalize_structure(b)
    if norm_a.get("placement") != norm_b.get("placement"):
        return False
    na = norm_a["nodes"]
    nb = norm_b["nodes"]
    if len(na) != len(nb):
        return False
    return all(_node_signature(x) == _node_signature(y) for x, y in zip(na, nb))


def _clean_title(title: Any) -> Optional[str]:
    if title is None:
        return None
    return str(title).strip() or None


def _validated_penalties(penalties: Any, structure: Any, errors: List[str]) -> Any:
    """The stored form of ``penalties`` (``None`` for none) on a sheet with
    the outline ``structure``, or ``UNSET`` when not supplied; violations
    are appended to ``errors``.

    Anchors are re-pointed to the outline's steps by their titles first
    (``rubric_penalties.reanchor_penalties``), so an anchor survives an
    outline edit that changes its step's key; one whose step is gone is
    refused. ``structure`` is ``None`` when the outline itself is invalid
    (its errors are already reported) and ``{}`` for a sheet without one,
    which refuses every anchor.
    """
    if penalties is UNSET:
        return UNSET
    if structure is not None:
        penalties = reanchor_penalties(penalties, structure)
    penalty_errors = validate_penalties(penalties, structure)
    errors.extend(penalty_errors)
    return None if penalty_errors else normalize_penalties(penalties, structure)


def _validated(structure: Any, grade_scale: Any, *, total_fallback: Any = None):
    """``(normalized_structure|None, normalized_scale|None|UNSET, errors)``."""
    errors: List[str] = []
    normalized = None
    if structure is not UNSET:
        if structure is None:
            errors.append("structure cannot be null")
        else:
            structure_errors = validate_structure(structure)
            errors.extend(structure_errors)
            if not structure_errors:
                normalized = normalize_structure(structure)
    total = total_points_from_structure(normalized) if normalized is not None else total_fallback
    scale: Any = UNSET
    if grade_scale is not UNSET:
        if grade_scale is None:
            scale = None
        else:
            scale_errors = validate_grade_scale(grade_scale, total)
            errors.extend(scale_errors)
            if not scale_errors:
                scale = normalize_grade_scale(grade_scale)
    return normalized, scale, errors


async def create_task_rubric(
    db: AsyncSession,
    *,
    task,
    project_id: str,
    actor_id: Optional[str],
    structure: Dict[str, Any],
    grade_scale: Optional[Dict[str, Any]],
    title: Optional[str],
    source: str = "human",
    status: str = "candidate",
    generation_metadata: Optional[Dict[str, Any]] = None,
    origin: Optional[Dict[str, Any]] = None,
    penalties: Optional[Dict[str, Any]] = None,
    graph: Optional[Dict[str, Any]] = None,
) -> TaskRubric:
    """Persist a new rubric row from a structure (raises RubricValidationError).

    ``graph`` is the sheet's solution graph (``task_rubric_graphs``), of
    which ``structure`` and ``penalties`` are the projection; it is recorded
    as the sheet's first graph revision. ``status`` is ``"candidate"``,
    ``"active"``, ``"second_active"`` or ``"archived"``.

    ``penalties`` is the sheet's optional penalty document
    (``rubric_penalties``); ``None`` or one without lines stores none.

    ``origin`` (where the sheet came from, e.g. ``{"kind": "upload",
    "file_name": ..., "file_sha256": ..., "parser": "table"}`` or
    ``{"kind": "manual"}``; a JSON object of at most 4 KB) is stored as
    ``generation_metadata["origin"]``. A new row has no check recorded, so
    ``status="active"`` on a project that requires the check raises
    ``RubricReviewRequired`` before the row is added.
    """
    normalized, scale, errors = _validated(structure, grade_scale)
    if graph is not None:
        errors.extend(validate_graph_document(graph))
    stored_penalties = _validated_penalties(penalties, normalized, errors)
    if errors:
        raise RubricValidationError(errors)
    assert normalized is not None
    if origin is not None:
        generation_metadata = {**(generation_metadata or {}), "origin": _validated_origin(origin)}
    rubric_id = str(uuid.uuid4())
    slot = active_slot(status)
    if slot is not None:
        await ensure_activation_allowed(
            db, rubric_id=rubric_id, project_id=project_id, review_state=None
        )
    await set_rubric_actor(db, actor_id)
    rubric = TaskRubric(
        id=rubric_id,
        task_id=task.id,
        project_id=project_id,
        title=_clean_title(title),
        criteria=criteria_from_structure(normalized),
        total_points=float(total_points_from_structure(normalized)),
        structure=normalized,
        grade_scale=None if scale is UNSET else scale,
        penalties=stored_penalties,
        source=source,
        status="candidate",
        generation_metadata=generation_metadata,
        created_by=actor_id,
    )
    db.add(rubric)
    await db.flush()
    if graph is not None:
        await _record_graph(db, rubric, graph, actor_id=actor_id)
    if slot is not None:
        await activate_task_rubric(db, rubric, task, actor_id=actor_id, slot=slot)
    elif status == "archived":
        rubric.status = "archived"
        await db.flush()
    return rubric


async def edit_task_rubric(
    db: AsyncSession,
    rubric: TaskRubric,
    task,
    *,
    structure: Any = UNSET,
    grade_scale: Any = UNSET,
    title: Any = UNSET,
    penalties: Any = UNSET,
    graph: Any = UNSET,
    graph_change: str = CHANGE_RECORDED,
    actor_id: Optional[str],
) -> TaskRubric:
    """Apply an edit; returns the row that now carries it (a clone when the
    rubric already scored gradings — callers re-point to ``result.id``).

    ``graph`` is the sheet's new solution graph. A graph whose revision
    differs from the sheet's current one (or the first graph of a sheet) is
    a content change and must come with its projection, ``structure`` and
    ``penalties`` (``None`` for none), else ``RubricValidationError``
    (``GRAPH_PROJECTION_MISSING``); a document of the current revision
    (a new ``revision`` record: approvals, header defaults) needs none.
    ``graph_change="reimported"`` records the graph as a new base that
    names no parent, also after the first revision (the outline changed
    outside the graph and the overlay imported it again); the default
    ``"recorded"`` applies the base rule of ``task_rubric_graphs``.

    On a sheet that carries a graph an outline or penalty change without a
    new graph revision is refused (``RubricValidationError``,
    ``GRAPH_BACKED_EDIT``). A Notenschlüssel change needs none: the sheet
    records its current revision again under the new key (``rekeyed``);
    since it is a content change, a sheet that graded answers is cloned and
    the clone carries the revision with the new key, while the graded sheet
    keeps the key its gradings used. A ``graph`` or key whose revision
    another sheet of the task that is not archived carries under another
    key is refused, so the live sheets agree on a revision's key;
    ``GraphRevisionConflict`` is raised when ``graph`` was written against
    another revision than the sheet's current one, or when the sheet was
    already replaced by an edit (``successor_id`` names the last sheet of
    the chain, which carries the edits since).

    Omitted fields (``UNSET``) are left alone; ``grade_scale=None`` clears
    the scale (default table applies); ``title=None`` clears the title;
    ``penalties=None`` removes every penalty line. A no-op edit (same
    structure, scale and penalties) never clones. The penalty lines (the
    given ones, else the stored ones when the outline is edited) are
    checked against the outline the sheet will have: their anchors are
    re-pointed by step title, and an anchor whose step the edit removes
    refuses the edit.
    """
    projection_given = structure is not UNSET and penalties is not UNSET
    normalized, scale, errors = _validated(
        structure, grade_scale, total_fallback=rubric.total_points
    )
    if structure is UNSET:
        outline = rubric.structure if isinstance(rubric.structure, dict) else {}
    else:
        outline = normalized
    if penalties is UNSET and normalized is not None and rubric.penalties is not None:
        penalties = rubric.penalties
    new_penalties = _validated_penalties(penalties, outline, errors)
    if graph is not UNSET:
        if graph is None:
            errors.append("graph cannot be null")
        else:
            errors.extend(validate_graph_document(graph))
    _check_graph_change(graph_change, None if graph is UNSET else graph, errors)
    if errors:
        raise RubricValidationError(errors)
    await set_rubric_actor(db, actor_id)

    structure_changed = normalized is not None and not structure_equal(normalized, rubric.structure)
    current_scale = normalize_grade_scale(rubric.grade_scale) if isinstance(rubric.grade_scale, dict) else None
    scale_changed = scale is not UNSET and scale != current_scale
    sheet_scale = scale if scale_changed else rubric.grade_scale
    title_changed = title is not UNSET and _clean_title(title) != rubric.title
    penalties_changed = new_penalties is not UNSET and not penalties_equal(
        new_penalties, rubric.penalties
    )
    if graph is not UNSET:
        written_graph, change = graph, graph_change
    else:
        stored_graph = await current_graph(db, rubric.id)
        # A key change of a sheet that carries a graph records its current
        # revision again, under the new key.
        written_graph = (
            stored_graph.document if stored_graph is not None and scale_changed else UNSET
        )
        change = CHANGE_RECORDED
    if written_graph is not UNSET:
        try:
            stored_graph = await check_graph_base(
                db, rubric, written_graph, grade_scale=sheet_scale, change=change
            )
        except GraphDocumentError as exc:
            raise RubricValidationError(exc.errors) from exc
    graph_changed = graph is not UNSET and (
        stored_graph is None or graph["revision"]["revision_id"] != stored_graph.revision_id
    )
    if graph_changed and not projection_given:
        raise RubricValidationError([GRAPH_PROJECTION_MISSING])
    if (
        stored_graph is not None
        and not graph_changed
        and (structure_changed or penalties_changed)
    ):
        raise RubricValidationError([GRAPH_BACKED_EDIT])
    content_changed = structure_changed or scale_changed or penalties_changed or graph_changed

    if content_changed and await rubric_referenced_by_gradings(db, rubric.id, task.id):
        return await _clone_for_edit(
            db,
            rubric,
            task,
            structure=normalized if structure_changed else UNSET,
            grade_scale=scale if scale_changed else UNSET,
            penalties=new_penalties if penalties_changed else UNSET,
            graph=written_graph,
            graph_change=change,
            title=title,
            actor_id=actor_id,
        )
    if written_graph is not UNSET:
        # Also an unchanged revision id: the revision record (approvals,
        # header defaults) or the key may differ, which records a new row.
        await _record_graph(
            db,
            rubric,
            written_graph,
            actor_id=actor_id,
            grade_scale=sheet_scale,
            change=change,
        )

    if structure_changed:
        rubric.structure = normalized
        rubric.criteria = criteria_from_structure(normalized)
        rubric.total_points = float(total_points_from_structure(normalized))
        # The pre-rendered document text and the scoring data written with
        # it now disagree with the edited outline. Drop them, so the judge
        # renders the structure and grades by the requirements the outline
        # itself lists (the full generator document stays as provenance).
        metadata = dict(rubric.generation_metadata or {})
        dropped = [
            metadata.pop(key, None)
            for key in ("rendered_text", "rendered_text_replace", "checklist_spec")
        ]
        if any(value is not None for value in dropped):
            metadata["rendered_text_invalidated_by_edit"] = True
            rubric.generation_metadata = metadata
    if scale_changed:
        rubric.grade_scale = scale
    if penalties_changed:
        rubric.penalties = new_penalties
    if content_changed and rubric.source == "llm":
        rubric.source = "llm_edited"
    if title_changed:
        rubric.title = _clean_title(title)
    if (content_changed or title_changed) and rubric.status == STATUS_ACTIVE and task is not None:
        mirror_rubric_into_task_data(
            task, rubric, await _project_evaluation_config(db, rubric.project_id)
        )
    await db.flush()
    return rubric


async def _clone_for_edit(
    db: AsyncSession,
    old: TaskRubric,
    task,
    *,
    structure: Any,
    grade_scale: Any,
    title: Any,
    actor_id: Optional[str],
    penalties: Any = UNSET,
    graph: Any = UNSET,
    graph_change: str = CHANGE_RECORDED,
) -> TaskRubric:
    old_meta = dict(old.generation_metadata or {})
    clone_meta: Dict[str, Any] = {"cloned_from": old.id}
    # The contract version, and the review notes of a generated sheet with
    # the record of who confirmed them: an overlay asks for the confirmation
    # before a sheet with open notes is activated, and an edit must neither
    # lose the notes nor the confirmation (the edit in place keeps both).
    # Where the sheet came from (``origin``: the uploaded file, the total it
    # states) stays true of the clone as well.
    for key in ("contract_version", "review", "origin"):
        if key in old_meta:
            clone_meta[key] = old_meta[key]
    if structure is UNSET:
        # Only the Notenschlüssel or the penalty lines changed: the rendered
        # texts and the scoring data written for the outline still describe
        # the clone, as they do after the same edit in place. Without them
        # the clone would lose the sheet's alternative solution paths.
        for key in ("rendered_text", "rendered_text_replace", "checklist_spec"):
            if key in old_meta:
                clone_meta[key] = old_meta[key]

    if structure is not UNSET:
        clone_structure = structure
        clone_criteria = criteria_from_structure(structure)
        clone_total = float(total_points_from_structure(structure))
    else:
        clone_structure = old.structure
        clone_criteria = old.criteria
        clone_total = float(old.total_points or 100.0)

    clone_id = str(uuid.uuid4())
    slot = active_slot(old.status)
    if slot is not None:
        # The clone takes over the check of the old row (copied below), so
        # it passes exactly when the old row would; refuse before writing,
        # naming the sheet the caller edited (the clone never exists).
        await ensure_activation_allowed(
            db, rubric_id=old.id, project_id=old.project_id, review_state=old.review_state
        )
    clone = TaskRubric(
        id=clone_id,
        task_id=old.task_id,
        project_id=old.project_id,
        title=old.title if title is UNSET else _clean_title(title),
        criteria=clone_criteria,
        total_points=clone_total,
        structure=clone_structure,
        grade_scale=old.grade_scale if grade_scale is UNSET else grade_scale,
        penalties=old.penalties if penalties is UNSET else penalties,
        source="human" if old.source == "human" else "llm_edited",
        generator_model_id=old.generator_model_id,
        prompt_key=old.prompt_key,
        prompt_version=old.prompt_version,
        generation_metadata=clone_meta,
        status="candidate",
        # An edit of a checked sheet keeps it checked, as the edit in place
        # does; the overlay's review workflow decides whether an edit
        # reopens the check.
        review_state=old.review_state,
        reviewed_at=old.reviewed_at,
        reviewed_by=old.reviewed_by,
        created_by=actor_id,
    )
    old.status = "archived"
    old.generation_metadata = {**old_meta, "superseded_by": clone.id}
    db.add(clone)
    # The demotion must hit the DB before the promotion (non-deferred
    # partial unique index).
    await db.flush()
    if graph is not UNSET:
        # The clone carries the edit's graph, or for a key change the
        # graded sheet's current revision under the new key (``rekeyed``).
        await _record_graph(db, clone, graph, actor_id=actor_id, change=graph_change)
    if slot is not None:
        await activate_task_rubric(db, clone, task, actor_id=actor_id, slot=slot)
    return clone


def _check_graph_change(change: Any, graph: Any, errors: List[str]) -> None:
    """Append why ``change`` is no ``graph_change`` for ``graph`` (None: no
    graph is written) to ``errors``."""
    if change not in WRITER_CHANGES:
        errors.append(f"graph_change must be one of {', '.join(WRITER_CHANGES)}")
    elif graph is None:
        if change != CHANGE_RECORDED:
            errors.append("graph_change needs a graph")
    else:
        errors.extend(change_errors(graph, change))


async def _record_graph(
    db: AsyncSession,
    rubric: TaskRubric,
    graph: Any,
    *,
    actor_id,
    grade_scale: Any = UNSET,
    change: str = CHANGE_RECORDED,
) -> None:
    """:func:`task_rubric_graphs.record_graph_revision`, its envelope errors
    as ``RubricValidationError`` (a ``GraphRevisionConflict`` passes).
    ``grade_scale`` is the key the sheet has with the graph (default: its
    stored one)."""
    if grade_scale is UNSET:
        grade_scale = rubric.grade_scale
    try:
        await record_graph_revision(
            db, rubric, graph, actor_id=actor_id, grade_scale=grade_scale, change=change
        )
    except GraphDocumentError as exc:
        raise RubricValidationError(exc.errors) from exc


def reactivation_key_conflict_message(rubric_id: str, other_id: str, revision_id: str) -> str:
    """Why the archived sheet ``rubric_id`` cannot be made live again while
    the live sheet ``other_id`` carries its revision under another key (the
    key of a graded sheet is fixed, so the other sheet has to give way)."""
    return f"Bogen {rubric_id} lässt sich nicht wieder aktivieren: " + (
        revision_key_conflict_message(rubric_id, other_id, revision_id)
    )


async def activate_task_rubric(
    db: AsyncSession,
    rubric: TaskRubric,
    task,
    *,
    demote_to: str = "candidate",
    actor_id: Optional[str] = None,
    slot: int = 1,
) -> None:
    """Make ``rubric`` the task's active rubric (others → ``demote_to``) and mirror it.

    ``slot=2`` makes it the task's second active sheet instead
    (``status = "second_active"``; the previous one → ``demote_to``), which
    is not mirrored; moving the active sheet there removes the mirror.
    Raises ``RubricReviewRequired`` before any write when the rubric's
    project requires a confirmed check and the rubric has none. ``actor_id``
    names who activates it (:func:`set_rubric_actor`).

    An archived sheet that carries a graph is made live again only when no
    live sheet of the task carries its revision under another key: else
    ``RubricValidationError`` (:func:`reactivation_key_conflict_message`:
    which live sheet carries the revision, and that archiving it or
    matching its key resolves it), raised before any write.
    """
    if slot not in ACTIVE_SLOT_STATUS:
        raise ValueError(f"slot must be one of {sorted(ACTIVE_SLOT_STATUS)}, not {slot!r}")
    target = ACTIVE_SLOT_STATUS[slot]
    await ensure_activation_allowed(
        db, rubric_id=rubric.id, project_id=rubric.project_id, review_state=rubric.review_state
    )
    if rubric.status == "archived" and rubric.graph_revision_id is not None:
        other_id = await revision_key_conflict(
            db, rubric, rubric.graph_revision_id, rubric.grade_scale
        )
        if other_id is not None:
            message = reactivation_key_conflict_message(
                rubric.id, other_id, rubric.graph_revision_id
            )
            raise RubricValidationError([message])
    await set_rubric_actor(db, actor_id)
    was_mirrored = rubric.status == STATUS_ACTIVE
    others = await db.execute(
        select(TaskRubric).where(
            TaskRubric.task_id == rubric.task_id,
            TaskRubric.status == target,
            TaskRubric.id != rubric.id,
        )
    )
    for row in others.scalars().all():
        row.status = demote_to
    await db.flush()
    rubric.status = target
    await db.flush()
    if task is None:
        return
    if slot == 1:
        mirror_rubric_into_task_data(
            task, rubric, await _project_evaluation_config(db, rubric.project_id)
        )
    elif was_mirrored:
        mirror_rubric_into_task_data(task, None)


async def archive_task_rubric(
    db: AsyncSession, rubric: TaskRubric, task, *, actor_id: Optional[str] = None
) -> None:
    """Archive ``rubric``; when it was active the task-data mirror is removed.
    ``actor_id`` names who archives it (:func:`set_rubric_actor`)."""
    await set_rubric_actor(db, actor_id)
    was_active = rubric.status == STATUS_ACTIVE
    rubric.status = "archived"
    await db.flush()
    if was_active and task is not None:
        mirror_rubric_into_task_data(task, None)


# ---------------------------------------------------------------------------
# Re-mirroring after the exam's Notenschlüssel changed
# ---------------------------------------------------------------------------


def _select_active_rubrics_of_project(project_id: str):
    """Every task of the project that has an ACTIVE rubric, with that rubric.

    One round trip for the whole project, however many tasks it has. The
    task comes back as the ORM row (its ``data`` is rewritten; a task the
    session already holds is the same object). The rubric comes back as the
    columns the rendering reads, and of ``generation_metadata`` only
    ``rendered_text``: the metadata of a generated sheet also carries the
    full generator documents, which a re-render never needs. At most one
    rubric per task is active (``ux_task_rubrics_one_active``).
    """
    return (
        select(
            Task,
            TaskRubric.title,
            TaskRubric.structure,
            TaskRubric.criteria,
            TaskRubric.total_points,
            TaskRubric.grade_scale,
            TaskRubric.generation_metadata["rendered_text"].label("rendered_text"),
        )
        .join(
            TaskRubric,
            and_(TaskRubric.task_id == Task.id, TaskRubric.status == "active"),
        )
        .where(Task.project_id == project_id)
    )


def _remirror_rows(rows: Sequence[Any], project_config: Any) -> int:
    """Re-render the mirror of each ``(task, rubric columns…)`` row.

    Only a task whose mirror text actually differs is written, so a project
    whose mirrors already show the key costs no UPDATE. Returns the number
    of tasks rewritten.
    """
    # An explicit document, never None: None would let the mirror fall back
    # to a project the session may hold with the OLD config.
    config = project_config if isinstance(project_config, dict) else {}
    changed = 0
    for row in rows:
        task = row[0]
        sheet = SimpleNamespace(
            title=row.title,
            structure=row.structure,
            criteria=row.criteria,
            total_points=row.total_points,
            grade_scale=row.grade_scale,
            generation_metadata={"rendered_text": row.rendered_text},
        )
        rendered = rubric_mirror_text(sheet, config)
        if (task.data or {}).get("bewertungsbogen") == rendered:
            continue
        mirror_rubric_into_task_data(task, sheet, config)
        changed += 1
    return changed


async def remirror_project_rubrics(
    db: AsyncSession, project_id: str, project_config: Any
) -> int:
    """Re-render every active rubric's task-data mirror of ``project_id``.

    Call it after the project's Notenschlüssel changed, with the project's
    NEW ``evaluation_config``: the mirror shows the key that grades the exam
    (``rubric_structure.resolve_grade_scale``: the exam's key, else the
    sheet's own, else the standard key), and it is otherwise refreshed only
    when a sheet is activated or edited. Returns the number of tasks whose
    mirror changed. Flushes; the caller commits.
    """
    rows = (await db.execute(_select_active_rubrics_of_project(project_id))).all()
    changed = _remirror_rows(rows, project_config)
    if changed:
        await db.flush()
        logger.info(
            "Notenschlüssel change: re-mirrored %s of %s sheets of project %s",
            changed,
            len(rows),
            project_id,
        )
    return changed


def rubric_mirrors_changed(old_config: Any, new_config: Any) -> bool:
    """Whether saving ``new_config`` over ``old_config`` (a project's
    ``evaluation_config``) changes what the sheets' task-data mirrors show:
    the key that grades the exam, or whether a key is shown at all
    (``grade_scale_applies``). Every writer of the config re-mirrors on it."""
    old = old_config if isinstance(old_config, dict) else {}
    new = new_config if isinstance(new_config, dict) else {}
    return grade_scale_changed(
        old.get(GRADE_SCALE_KEY), new.get(GRADE_SCALE_KEY)
    ) or grade_scale_applies(old) != grade_scale_applies(new)


def remirror_project_rubrics_sync(db: Session, project_id: str, project_config: Any) -> int:
    """Sync twin of :func:`remirror_project_rubrics` (psycopg2 lane)."""
    rows = db.execute(_select_active_rubrics_of_project(project_id)).all()
    changed = _remirror_rows(rows, project_config)
    if changed:
        db.flush()
        logger.info(
            "Notenschlüssel change: re-mirrored %s of %s sheets of project %s",
            changed,
            len(rows),
            project_id,
        )
    return changed


def _select_key_gradings(project_id: str):
    """Whether any stored grading of ``project_id`` comes from a method that
    gives Notenpunkte off the project's key besides the grading-sheet ones
    (``rubric_structure.key_grading_metrics``, Falllösung and its human
    Korrektur): one EXISTS over the trigger-kept metric keys
    (``models.TaskEvaluationMetricKeys``, never the metrics blobs) of the
    project's evaluation runs, both reached through their indexes."""
    from sqlalchemy import exists, or_

    from models import EvaluationRun
    from models import TaskEvaluationMetricKeys as MK
    from rubric_structure import key_grading_metrics

    metrics = sorted(key_grading_metrics())
    return select(
        exists().where(
            MK.evaluation_id == EvaluationRun.id,
            EvaluationRun.project_id == project_id,
            or_(*[MK.metric_keys.has_key(metric) for metric in metrics]),
        )
    )


async def project_has_key_gradings(db: AsyncSession, project_id: str) -> bool:
    """Whether a method that grades off the key already graded ``project_id``."""
    return bool((await db.execute(_select_key_gradings(project_id))).scalar())


def project_has_key_gradings_sync(db: Session, project_id: str) -> bool:
    """Sync twin of :func:`project_has_key_gradings`."""
    return bool(db.execute(_select_key_gradings(project_id)).scalar())


async def sheet_default_grade_scale(
    db: AsyncSession, project_id: str, stored_config: Any, written_config: Any, body: Any = None
) -> Any:
    """``rubric_structure.with_sheet_default_grade_scale`` for a write to the
    stored project ``project_id``: a marked project whose Falllösung method
    has not graded anything yet still gets the 40 % key with its first
    grading-sheet method, since no stored grade can move. Asks the database
    only when that decides it (``_key_graded_decides``)."""
    from rubric_structure import with_sheet_default_grade_scale

    candidate = with_sheet_default_grade_scale(
        stored_config, written_config, body, key_graded=False
    )
    if _key_graded_decides(stored_config, written_config, candidate) and (
        await project_has_key_gradings(db, project_id)
    ):
        return written_config
    return candidate


def sheet_default_grade_scale_sync(
    db: Session, project_id: str, stored_config: Any, written_config: Any, body: Any = None
) -> Any:
    """Sync twin of :func:`sheet_default_grade_scale`."""
    from rubric_structure import with_sheet_default_grade_scale

    candidate = with_sheet_default_grade_scale(
        stored_config, written_config, body, key_graded=False
    )
    if _key_graded_decides(stored_config, written_config, candidate) and (
        project_has_key_gradings_sync(db, project_id)
    ):
        return written_config
    return candidate


def _key_graded_decides(stored_config: Any, written_config: Any, candidate: Any) -> bool:
    """Whether a stored key grading would keep the key ``candidate`` (the
    write as if nothing was graded yet) adds: only when it adds one and an
    enabled stored method reads the key (``rubric_structure.reads_grade_scale``)."""
    from rubric_structure import reads_grade_scale

    return candidate is not written_config and reads_grade_scale(stored_config)
