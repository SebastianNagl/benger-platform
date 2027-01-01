"""Solution graphs on grading sheets: the immutable revisions a sheet carries.

A grading sheet (``task_rubrics`` row) may carry a solution graph, a JSON
document of a graph contract: today ``routes-v1``, the rubric overlay's
Lösungsgraph (its specification is the overlay's ``docs/routes-v1.md``). The
platform stores the graph and its history and knows only its envelope; what
the nodes mean, how the graph is validated, apportioned, scored and
projected to ``criteria``, ``structure`` and ``penalties`` is the overlay's.

Storage (``task_rubric_graphs``, migrations 212 and 214,
:class:`TaskRubricGraph`): one append-only row per revision of a sheet's
graph, numbered per sheet (``version``); the newest is the sheet's current
graph, whose revision id the database copies to
``task_rubrics.graph_revision_id``. Each row also records the sheet's own
Notenschlüssel with it (``grade_scale``, NULL for none). A sheet's
``criteria``, ``structure`` and ``penalties`` are that graph's projection,
written by the same writer in the same transaction
(``task_rubric_service.create_task_rubric`` / ``edit_task_rubric`` with
``graph=``; an edit refuses a new revision without its projection).

How a row came to be (``change``,
``project_models.TASK_RUBRIC_GRAPH_CHANGES``):

- ``recorded``: a writer stored a revision (the default);
- ``reimported``: a writer stored a new base, a document that names no
  parent, after the sheet's outline changed outside the graph (the
  overlay imports the outline again). It is the one way to record a null
  parent after a sheet's first revision, so the history keeps the earlier
  revisions and says that the line starts again;
- ``rekeyed``: the same revision under another sheet key. The platform
  sets it when the revision equals the previous one of the sheet's line
  (its current revision, or for a sheet without one the current revision
  of the sheet it was cloned from, ``generation_metadata.cloned_from``)
  and the key differs, so a key change of a sheet that carries a graph
  needs no new revision and stays visible in the graph's history.

The envelope (:func:`validate_graph_document`):

- ``contract`` is one of :data:`GRAPH_CONTRACTS`; ``scoring_version`` a
  positive integer; ``root`` a string; ``nodes`` and ``edges`` lists;
- ``revision.revision_id`` is the sha256 of the canonical JSON (sorted
  keys, no spaces, UTF-8 kept: :func:`canonical_json`) of everything but
  the ``revision`` record. The platform recomputes it and refuses a
  document whose id does not match, so a revision id names one content for
  good and a selector by revision (``task_rubric_resolution``) can never
  grade with other content than the one named;
- ``revision.parent_revision`` is null or a revision id;
- the canonical document is at most :data:`MAX_DOCUMENT_BYTES`.

Writing a revision (:func:`record_graph_revision`) checks the base: a
sheet's first graph names no parent, or a revision already recorded for
the same task (a revised copy of another sheet's graph); every later one
names the sheet's current revision as its parent (a stale base, for
example a concurrent save, raises :class:`GraphRevisionConflict`), unless
it is a re-import, which names none. The check locks the sheet row first,
so concurrent writers of one sheet take turns, and a sheet an edit of a
graded sheet replaced (archived, ``superseded_by``) takes no new revision:
the conflict names the sheet at the end of its ``superseded_by`` chain and
that sheet's current revision.

The key: a sheet that graded answers never changes in place (an edit
clones it, ``task_rubric_service``), so the pair of sheet and revision a
grading records (``details.rubric_id``, ``details.graph_revision_id``)
names one sheet key for good, also after a key change made the clone carry
the same revision under another key. Among the task's sheets that are not
archived a revision names one key: a sheet takes a revision that another
such sheet carries as its current graph only with the same ``grade_scale``
(another key needs a new revision, or that sheet archived first), and
an archived sheet is made live again only under the same condition
(``task_rubric_service.activate_task_rubric``), so the task's live sheets
never disagree on what a revision grades with. The
key a grading applies can still be the exam's own; the grading records the
table it used (``details.grade_scale_used``), which a pinned replay grades
with (``task_rubric_resolution``).

A document whose revision id equals the current one changes only its
``revision`` record (approvals, header defaults) or the key: it is recorded
as a new row with the same revision id, and an identical document under
the same key records nothing.

``document_sha256`` hashes the whole document, ``revision`` record
included, so two rows of the same revision id are told apart where their
records differ.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm.attributes import set_committed_value

from project_models import TaskRubric, TaskRubricGraph

if TYPE_CHECKING:  # the workers read through sync sessions only
    from sqlalchemy.ext.asyncio import AsyncSession

#: The graph contracts a sheet may carry.
GRAPH_CONTRACTS = ("routes-v1",)

#: Upper bound of a graph document, as canonical UTF-8 JSON. A graph of the
#: overlay's pilot limits (160 nodes besides requirements) stays far below.
MAX_DOCUMENT_BYTES = 2_000_000

#: ``task_rubric_graphs.change``: how a row came to be (module doc).
CHANGE_RECORDED = "recorded"
CHANGE_REIMPORTED = "reimported"
CHANGE_REKEYED = "rekeyed"
#: The changes a writer asks for; ``rekeyed`` is the platform's to set.
WRITER_CHANGES = (CHANGE_RECORDED, CHANGE_REIMPORTED)

_SHEET_SCALE: Any = object()

_REVISION_ID = re.compile(r"^[0-9a-f]{64}$")


class GraphDocumentError(ValueError):
    """A graph document that is not a valid envelope (``errors`` lists why)."""

    code = "graph_invalid"

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class GraphRevisionConflict(Exception):
    """A graph revision written against a base that is not the sheet's
    current revision (a stale editor or a concurrent save)."""

    code = "graph_revision_conflict"

    def __init__(
        self,
        rubric_id: str,
        current: Optional[str],
        parent: Optional[str],
        successor_id: Optional[str] = None,
    ):
        self.rubric_id = rubric_id
        self.current_revision = current
        self.parent_revision = parent
        self.successor_id = successor_id
        where = f"sheet {successor_id}, which replaced it," if successor_id else "the sheet"
        super().__init__(
            f"graph revision of sheet {rubric_id} names parent {parent!r}, "
            f"but the current revision of {where} is {current!r}"
        )


# ---------------------------------------------------------------------------
# Hashing (the same canonical JSON as the overlay's routes/schema.py)
# ---------------------------------------------------------------------------


def canonical_json(value: Any) -> str:
    """The canonical JSON of ``value``: sorted keys, no spaces, UTF-8 kept."""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def sha256_of(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def revision_id_of(document: Mapping[str, Any]) -> str:
    """sha256 over everything of ``document`` but its ``revision`` record."""
    return sha256_of({k: v for k, v in document.items() if k != "revision"})


def is_revision_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_REVISION_ID.match(value))


# ---------------------------------------------------------------------------
# The envelope
# ---------------------------------------------------------------------------


def validate_graph_document(document: Any) -> List[str]:
    """Why ``document`` is not a valid graph envelope (empty: it is)."""
    if not isinstance(document, dict):
        return ["Der Lösungsgraph muss ein JSON-Objekt sein."]
    errors: List[str] = []
    contract = document.get("contract")
    if contract not in GRAPH_CONTRACTS:
        errors.append(
            f"Unbekannter Graph-Vertrag {contract!r}; erlaubt: {', '.join(GRAPH_CONTRACTS)}."
        )
    scoring = document.get("scoring_version")
    if not isinstance(scoring, int) or isinstance(scoring, bool) or scoring < 1:
        errors.append("scoring_version muss eine positive ganze Zahl sein.")
    if not isinstance(document.get("root"), str) or not document.get("root"):
        errors.append("root muss die id des Wurzelknotens nennen.")
    for key in ("nodes", "edges"):
        if not isinstance(document.get(key), list):
            errors.append(f"{key} muss eine Liste sein.")
    try:
        size = len(canonical_json(document).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        return errors + [f"Der Lösungsgraph ist kein gültiges JSON: {exc}"]
    if size > MAX_DOCUMENT_BYTES:
        errors.append(
            f"Der Lösungsgraph ist {size} Bytes groß; höchstens {MAX_DOCUMENT_BYTES} sind erlaubt."
        )
    revision = document.get("revision")
    if not isinstance(revision, dict):
        return errors + ["revision muss ein JSON-Objekt sein."]
    stated = revision.get("revision_id")
    actual = revision_id_of(document)
    if stated != actual:
        errors.append(
            f"revision.revision_id {stated!r} stimmt nicht mit dem Inhalt überein "
            f"(sha256 {actual})."
        )
    parent = revision.get("parent_revision")
    if parent is not None and not is_revision_id(parent):
        errors.append("revision.parent_revision muss null oder eine Revisions-id sein.")
    return errors


def _checked(document: Any) -> Dict[str, Any]:
    errors = validate_graph_document(document)
    if errors:
        raise GraphDocumentError(errors)
    return document


def graph_summary(row: Optional[TaskRubricGraph]) -> Optional[Dict[str, Any]]:
    """The envelope fields of a stored revision (no document), or None."""
    if row is None:
        return None
    return {
        "version": row.version,
        "change": row.change,
        "contract": row.contract,
        "scoring_version": row.scoring_version,
        "revision_id": row.revision_id,
        "parent_revision": row.parent_revision,
        "document_sha256": row.document_sha256,
        "grade_scale": row.grade_scale,
        "actor_id": row.actor_id,
        "created_at": row.created_at,
    }


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def _current_query(rubric_id: str):
    return (
        select(TaskRubricGraph)
        .where(TaskRubricGraph.rubric_id == rubric_id)
        .order_by(TaskRubricGraph.version.desc())
        .limit(1)
    )


async def current_graph(db: AsyncSession, rubric_id: str) -> Optional[TaskRubricGraph]:
    """The sheet's current graph revision (its newest), else None."""
    return (await db.execute(_current_query(rubric_id))).scalar_one_or_none()


def current_graph_sync(db, rubric_id: str) -> Optional[TaskRubricGraph]:
    """:func:`current_graph` on a sync session (the workers)."""
    return db.execute(_current_query(rubric_id)).scalar_one_or_none()


async def graph_history(db: AsyncSession, rubric_id: str) -> List[TaskRubricGraph]:
    """Every graph revision of the sheet, oldest first."""
    rows = await db.execute(
        select(TaskRubricGraph)
        .where(TaskRubricGraph.rubric_id == rubric_id)
        .order_by(TaskRubricGraph.version)
    )
    return list(rows.scalars().all())


async def _revision_known_for_task(db: AsyncSession, task_id: str, revision_id: str) -> bool:
    found = await db.execute(
        select(TaskRubricGraph.id)
        .where(TaskRubricGraph.task_id == task_id, TaskRubricGraph.revision_id == revision_id)
        .limit(1)
    )
    return found.first() is not None


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _row(
    rubric: TaskRubric,
    document: Dict[str, Any],
    *,
    version: int,
    change: str,
    actor_id: Optional[str],
    grade_scale: Any,
) -> TaskRubricGraph:
    revision = document["revision"]
    return TaskRubricGraph(
        rubric_id=rubric.id,
        task_id=rubric.task_id,
        project_id=rubric.project_id,
        version=version,
        change=change,
        contract=document["contract"],
        scoring_version=document["scoring_version"],
        revision_id=revision["revision_id"],
        parent_revision=revision.get("parent_revision"),
        document_sha256=sha256_of(document),
        document=document,
        grade_scale=grade_scale,
        actor_id=actor_id,
    )


async def _lock_sheet(db: AsyncSession, rubric: TaskRubric) -> None:
    """Serialize graph writers of one sheet (row lock until commit) and
    reload the sheet's status, which a writer that held the lock may have
    changed (an edit of a graded sheet archives it)."""
    if (await db.connection()).dialect.name == "postgresql":
        await db.execute(
            select(TaskRubric.id).where(TaskRubric.id == rubric.id).with_for_update()
        )
    await db.refresh(rubric, attribute_names=["status", "generation_metadata"])


def _successor_of(row) -> Optional[str]:
    if getattr(row, "status", None) != "archived":
        return None
    successor = (getattr(row, "generation_metadata", None) or {}).get("superseded_by")
    return successor if isinstance(successor, str) and successor else None


async def _last_successor(db: AsyncSession, rubric: TaskRubric) -> Optional[str]:
    """The sheet at the end of ``rubric``'s ``superseded_by`` chain (the
    first one that is not archived or names no successor), else None when
    ``rubric`` was not replaced."""
    successor = _successor_of(rubric)
    seen = {rubric.id}
    last = None
    while successor and successor not in seen:
        seen.add(successor)
        last = successor
        row = (
            await db.execute(select(TaskRubric).where(TaskRubric.id == successor))
        ).scalar_one_or_none()
        successor = _successor_of(row)
    return last


async def _line_base(
    db: AsyncSession, rubric: TaskRubric, current: Optional[TaskRubricGraph]
) -> Optional[TaskRubricGraph]:
    """The previous revision of the sheet's line: its current one, else
    (a sheet without a graph yet) the current one of the sheet of the same
    task it was cloned from (``generation_metadata.cloned_from``)."""
    if current is not None:
        return current
    origin = (rubric.generation_metadata or {}).get("cloned_from")
    if not isinstance(origin, str) or not origin:
        return None
    base = await current_graph(db, origin)
    return base if base is not None and base.task_id == rubric.task_id else None


async def revision_key_conflict(
    db: AsyncSession, rubric: TaskRubric, revision_id: str, grade_scale: Any
) -> Optional[str]:
    """The id of another sheet of the task that is not archived and carries
    ``revision_id`` as its current graph under another key than
    ``grade_scale`` (the key ``rubric`` has with it), else None; writes
    nothing."""
    others = await db.execute(
        select(TaskRubric.id, TaskRubric.grade_scale)
        .where(
            TaskRubric.task_id == rubric.task_id,
            TaskRubric.graph_revision_id == revision_id,
            TaskRubric.id != rubric.id,
            TaskRubric.status != "archived",
        )
        .order_by(TaskRubric.id)
    )
    for other_id, other_scale in others.all():
        if other_scale != grade_scale:
            return other_id
    return None


def _revision_key_conflict_reason(rubric_id: str, other_id: str, revision_id: str) -> str:
    return (
        f"Bogen {other_id} trägt die Graph-Revision {revision_id} schon mit einem "
        f"anderen Notenschlüssel als Bogen {rubric_id}, und die nicht archivierten "
        "Bögen einer Aufgabe bewerten eine Revision mit demselben Notenschlüssel. "
    )


def revision_key_conflict_message(rubric_id: str, other_id: str, revision_id: str) -> str:
    """Why sheet ``rubric_id`` may not carry ``revision_id`` under its key
    while the live sheet ``other_id`` carries it under another, and what
    resolves it: archiving the other sheet, or a new graph revision for
    ``rubric_id`` (a key change of the other sheet is refused the same way
    while ``rubric_id`` is live)."""
    return _revision_key_conflict_reason(rubric_id, other_id, revision_id) + (
        f"Zuerst Bogen {other_id} archivieren oder für Bogen {rubric_id} "
        "eine neue Graph-Revision aufzeichnen."
    )


def reactivation_key_conflict_message(rubric_id: str, other_id: str, revision_id: str) -> str:
    """Why the archived sheet ``rubric_id`` cannot be made live again while
    the live sheet ``other_id`` carries its revision under another key (the
    key of a graded sheet is fixed, so the other sheet has to give way:
    archived, or under the key of ``rubric_id``, which the archived sheet
    does not block)."""
    return (
        f"Bogen {rubric_id} lässt sich nicht wieder aktivieren: "
        + _revision_key_conflict_reason(rubric_id, other_id, revision_id)
        + f"Zuerst Bogen {other_id} archivieren oder seinen Notenschlüssel angleichen."
    )


async def check_revision_key(
    db: AsyncSession, rubric: TaskRubric, revision_id: str, grade_scale: Any
) -> None:
    """Raise :class:`GraphDocumentError` when another sheet of the task that
    is not archived carries ``revision_id`` under another key than
    ``grade_scale`` (:func:`revision_key_conflict`), naming both sheets and
    what resolves it; writes nothing."""
    other_id = await revision_key_conflict(db, rubric, revision_id, grade_scale)
    if other_id is not None:
        raise GraphDocumentError(
            [revision_key_conflict_message(rubric.id, other_id, revision_id)]
        )


def change_errors(document: Any, change: str) -> List[str]:
    """Why a writer may not record the envelope ``document`` as ``change``
    (one of :data:`WRITER_CHANGES`; empty: it may): a re-import names no
    parent."""
    revision = document.get("revision") if isinstance(document, dict) else None
    parent = revision.get("parent_revision") if isinstance(revision, dict) else None
    if change == CHANGE_REIMPORTED and parent is not None:
        return [
            "Ein erneuter Import beginnt eine neue Linie: "
            "revision.parent_revision muss null sein."
        ]
    return []


def _check_change(document: Mapping[str, Any], change: str) -> None:
    if change not in WRITER_CHANGES:
        raise ValueError(f"change must be one of {WRITER_CHANGES}, not {change!r}")
    errors = change_errors(document, change)
    if errors:
        raise GraphDocumentError(errors)


async def check_graph_base(
    db: AsyncSession,
    rubric: TaskRubric,
    document: Mapping[str, Any],
    *,
    grade_scale: Any,
    change: str = CHANGE_RECORDED,
) -> Optional[TaskRubricGraph]:
    """Check that the valid envelope ``document`` may become the sheet's
    next graph revision (the base rule of the module doc) and return the
    sheet's current revision (None: it has none). ``grade_scale`` is the
    key the sheet will have with it; another sheet of the task that is not
    archived and carries the revision under another key refuses it
    (:class:`GraphDocumentError`). ``change`` is what the writer records:
    ``recorded``, or ``reimported`` for a new base that names no parent
    (allowed after the first revision too; a re-import that names a parent
    is refused). Locks the sheet until commit and writes nothing, so a
    caller runs it before its first write. A sheet an edit replaced
    (archived, ``superseded_by``) takes no new revision: the edit goes to
    the last sheet of the chain, so a stale editor gets a
    :class:`GraphRevisionConflict` naming that sheet and its current
    revision."""
    _check_change(document, change)
    await _lock_sheet(db, rubric)
    parent = document["revision"].get("parent_revision")
    successor = await _last_successor(db, rubric)
    if successor:
        replaced_by = await current_graph(db, successor)
        raise GraphRevisionConflict(
            rubric.id, replaced_by.revision_id if replaced_by else None, parent, successor
        )
    current = await current_graph(db, rubric.id)
    revision_id = document["revision"]["revision_id"]
    await check_revision_key(db, rubric, revision_id, grade_scale)
    if change == CHANGE_REIMPORTED:
        return current
    if current is None:
        if parent is not None and not await _revision_known_for_task(db, rubric.task_id, parent):
            raise GraphDocumentError(
                [
                    f"revision.parent_revision {parent} ist für diese Aufgabe nicht "
                    "gespeichert."
                ]
            )
    elif revision_id != current.revision_id and parent != current.revision_id:
        raise GraphRevisionConflict(rubric.id, current.revision_id, parent)
    return current


async def record_graph_revision(
    db: AsyncSession,
    rubric: TaskRubric,
    document: Any,
    *,
    actor_id: Optional[str],
    grade_scale: Any = _SHEET_SCALE,
    change: str = CHANGE_RECORDED,
) -> TaskRubricGraph:
    """Record ``document`` as the sheet's new current graph revision under
    the key ``grade_scale`` (the key the sheet has with it; default: its
    stored ``grade_scale``) and return its row (the current row when the
    document is already the current one under the same key). ``change`` is
    ``recorded`` or ``reimported`` (:func:`check_graph_base`); the row is
    ``rekeyed`` instead when the revision is the previous one of the
    sheet's line under another key (module doc).

    Raises :class:`GraphDocumentError` on an invalid envelope, an unknown
    parent, a re-import that names a parent, or when another sheet of the
    task that is not archived carries the revision under another key;
    :class:`GraphRevisionConflict` on a stale base. The caller writes the
    sheet's projection (and a changed key) in the same transaction and
    owns the commit; this function flushes."""
    document = _checked(document)
    if grade_scale is _SHEET_SCALE:
        grade_scale = rubric.grade_scale
    current = await check_graph_base(
        db, rubric, document, grade_scale=grade_scale, change=change
    )
    revision_id = document["revision"]["revision_id"]
    if (
        current is not None
        and revision_id == current.revision_id
        and sha256_of(document) == current.document_sha256
        and current.grade_scale == grade_scale
    ):
        return current
    base = await _line_base(db, rubric, current)
    if (
        change == CHANGE_RECORDED
        and base is not None
        and base.revision_id == revision_id
        and base.grade_scale != grade_scale
    ):
        change = CHANGE_REKEYED
    row = _row(
        rubric,
        document,
        version=1 if current is None else current.version + 1,
        change=change,
        actor_id=actor_id,
        grade_scale=grade_scale,
    )
    await _add(db, rubric, row)
    return row


async def _add(db: AsyncSession, rubric: TaskRubric, row: TaskRubricGraph) -> None:
    """Insert ``row``; the database sets the sheet's ``graph_revision_id``
    (``trg_task_rubric_graphs_current``), mirrored on the loaded ``rubric``
    without another UPDATE."""
    db.add(row)
    await db.flush()
    set_committed_value(rubric, "graph_revision_id", row.revision_id)


__all__ = [
    "CHANGE_RECORDED",
    "CHANGE_REIMPORTED",
    "CHANGE_REKEYED",
    "GRAPH_CONTRACTS",
    "GraphDocumentError",
    "GraphRevisionConflict",
    "MAX_DOCUMENT_BYTES",
    "WRITER_CHANGES",
    "canonical_json",
    "change_errors",
    "check_graph_base",
    "check_revision_key",
    "revision_key_conflict",
    "revision_key_conflict_message",
    "reactivation_key_conflict_message",
    "current_graph",
    "current_graph_sync",
    "graph_history",
    "graph_summary",
    "is_revision_id",
    "record_graph_revision",
    "revision_id_of",
    "sha256_of",
    "validate_graph_document",
]
