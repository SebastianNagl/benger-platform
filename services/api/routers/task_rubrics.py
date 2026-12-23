"""Per-task grading rubrics (Bewertungsbogen): reads, stateless parse, writes.

Platform owns the ``task_rubrics`` persistence, the structure contract
(``services/shared/rubric_structure.py``), the write-side invariants
(``services/shared/task_rubric_service.py``) and these generic endpoints:

- ``GET  /api/projects/{id}/task-rubrics[?task_id=&status=]`` / ``GET …/{rubric_id}``
- ``POST /api/task-rubrics/parse`` — stateless file → structure (XLSX/DOCX);
  no project needed because the exam create modal and the wizard upload
  before a project exists. Nothing is persisted.
- ``POST /api/projects/{id}/task-rubrics`` — create from a structure
  (``source="human"``) and optional penalty lines, optionally activated.
- ``PUT  …/{rubric_id}`` — edit; a rubric that already scored gradings is
  cloned (response carries ``replaced_rubric_id``).
- ``POST …/{rubric_id}/activate`` / ``…/archive``.

On a project with ``rubric_review_required`` a sheet is activated only after
a person confirmed it (``review_state = "confirmed"``, written by the
overlay's review workflow). Every activation (create with ``activate``, an
edit that clones the active sheet, ``/activate``) is refused with
``422 {"code": "rubric_review_required", "rubric_id", "message"}`` otherwise,
and a refused create leaves no row.

Reads need the project-view gate, and a rubric is solution content: it is
served to those who may see every task's content (editors and contributors,
on a Safe Exam Browser exam editors only) and, on projects that reveal the
solution after submitting, to a member for the tasks they have submitted
(on projects that reveal only the grading steps, without the step hints,
section notes and the penalty lines' hints and boundaries).
Writes use the editor gate (creator / superadmin / org ADMIN+CONTRIBUTOR).
The AI generation workflow and the Vertretbar exam flows live in
benger_extended and call the same shared service.
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.authorization import Permission, auth_service
from auth_module import User, require_user
from database import get_async_db
from project_models import Project, Task, TaskRubric, project_is_deleted
from services.project_access import (
    can_read_all_task_content_async,
    check_user_can_administer_project_async,
)
from routers.projects.tasks.blinding import (
    revealed_task_ids_async,
    step_detail_task_ids_async,
)
from rubric_penalties import penalties_without_guidance
from rubric_structure import (
    criteria_without_guidance,
    render_structure_text,
    structure_without_guidance,
)
from services.rubric_import import MAX_RUBRIC_FILE_BYTES, RubricImportError, parse_rubric_file
from task_rubric_service import (
    UNSET,
    RubricReviewRequired,
    RubricValidationError,
    activate_task_rubric,
    archive_task_rubric,
    create_task_rubric,
    edit_task_rubric,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/projects/{project_id}/task-rubrics",
    tags=["task-rubrics"],
)
parse_router = APIRouter(prefix="/api/task-rubrics", tags=["task-rubrics"])


class TaskRubricResponse(BaseModel):
    id: str
    task_id: str
    project_id: str
    title: Optional[str] = None
    criteria: Dict[str, Any]
    total_points: float
    structure: Optional[Dict[str, Any]] = None
    grade_scale: Optional[Dict[str, Any]] = None
    # Optional penalty lines (``rubric_penalties``); null = none.
    penalties: Optional[Dict[str, Any]] = None
    source: str
    generator_model_id: Optional[str] = None
    prompt_key: Optional[str] = None
    prompt_version: Optional[str] = None
    generation_metadata: Optional[Dict[str, Any]] = None
    status: str
    # Check step: NULL = no check recorded, else "confirmed" / "unusable".
    review_state: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    reviewed_by: Optional[str] = None
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class TaskRubricWriteResponse(TaskRubricResponse):
    """Edit response: ``replaced_rubric_id`` is set when the edit produced a clone."""

    replaced_rubric_id: Optional[str] = None


class ParsedRubricResponse(BaseModel):
    title: Optional[str] = None
    structure: Dict[str, Any]
    criteria: Dict[str, Any]
    total_points: float
    grade_scale: Optional[Dict[str, Any]] = None
    # The same key in PERCENT of the sheet total — what the client offers as
    # the EXAM's Notenschlüssel. ``None`` when the file carried
    # no readable key.
    grade_scale_percent: Optional[Dict[str, Any]] = None
    # The total the file itself states (its final total row); ``None`` when
    # it states none. Clients check the sheet against it.
    declared_total: Optional[float] = None
    warnings: List[Dict[str, Any]] = []
    source_format: str
    rendered_text: str


class TaskRubricCreate(BaseModel):
    task_id: str
    title: Optional[str] = None
    structure: Dict[str, Any]
    grade_scale: Optional[Dict[str, Any]] = None
    # Optional penalty lines: {"version": 1, "lines": [{"text", "points",
    # "mode", "knockout", "boundary", "hints", "anchor"}]}; see
    # rubric_penalties.
    penalties: Optional[Dict[str, Any]] = None
    activate: bool = False
    # Where the sheet came from, stored as generation_metadata["origin"]
    # (a JSON object of at most 4 KB), e.g. {"kind": "upload", "file_name",
    # "file_sha256", "parser": "table" | "ai_structuring"} or {"kind": "manual"}.
    origin: Optional[Dict[str, Any]] = None


class TaskRubricUpdate(BaseModel):
    """Omitted fields are left alone; ``grade_scale: null`` clears the scale,
    ``penalties: null`` removes every penalty line."""

    title: Optional[str] = None
    structure: Optional[Dict[str, Any]] = None
    grade_scale: Optional[Dict[str, Any]] = None
    penalties: Optional[Dict[str, Any]] = None


class RubricStatusResponse(BaseModel):
    id: str
    task_id: str
    status: str
    source: str
    title: Optional[str] = None


async def _get_viewable_project(
    project_id: str, current_user: User, db: AsyncSession
) -> Project:
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )
    if not await auth_service.check_project_access_async(
        current_user, project, Permission.PROJECT_VIEW, db
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to view this project",
        )
    return project


async def _get_editable_project(project_id: str, current_user: User, db: AsyncSession) -> Project:
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project or project_is_deleted(project):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )
    # The grading sheets are evaluation setup: project admins only.
    if not await check_user_can_administer_project_async(db, current_user, project_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to edit this project",
        )
    return project


async def _get_project_task(db: AsyncSession, project_id: str, task_id: str) -> Task:
    result = await db.execute(
        select(Task).where(Task.id == task_id, Task.project_id == project_id)
    )
    task = result.scalar_one_or_none()
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found in project {project_id}",
        )
    return task


async def _get_project_rubric(db: AsyncSession, project_id: str, rubric_id: str) -> TaskRubric:
    result = await db.execute(
        select(TaskRubric).where(
            TaskRubric.id == rubric_id, TaskRubric.project_id == project_id
        )
    )
    rubric = result.scalar_one_or_none()
    if rubric is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rubric {rubric_id} not found",
        )
    return rubric


async def _readable_rubric_task_ids(
    db: AsyncSession, user: User, project: Project, task_ids
) -> Optional[Dict[str, bool]]:
    """Which of ``task_ids`` the caller may read rubrics for, ``None`` = all.

    A rubric's guidance (step hints, section notes) spells out the expected
    solution, so a plain member or exam participant gets a sheet only for a
    task they submitted, and then:

    - with the guidance (``True``) when the project reveals the solution
      after submitting, the same rule as the unblinded task data;
    - as a bare outline (``False``: titles, budgets, structure) when the
      project reveals only the grading steps
      (``solution_reveal.step_detail_revealed``).

    Either way they see the sheet in force (see :func:`_revealed_view`), not
    the drafts.
    """
    if await can_read_all_task_content_async(db, user, project):
        return None
    ids = list(task_ids)
    full = await revealed_task_ids_async(db, user, project, ids)
    steps = await step_detail_task_ids_async(db, user, project, ids)
    readable = {task_id: False for task_id in steps}
    readable.update({task_id: True for task_id in full})
    return readable


def _revealed_view(
    rubric: TaskRubric, *, with_guidance: bool = True
) -> Optional[TaskRubricResponse]:
    """What a member sees of a revealed task's rubric: the active sheet,
    without how it was made (generator, prompt, author), and without its
    guidance text unless ``with_guidance``. ``None`` for candidates and
    archived versions, which are the editors' drafts."""
    if rubric.status != "active":
        return None
    update: Dict[str, Any] = {
        "generator_model_id": None,
        "prompt_key": None,
        "prompt_version": None,
        "generation_metadata": None,
        "created_by": None,
        "reviewed_by": None,
    }
    if not with_guidance:
        update["structure"] = structure_without_guidance(rubric.structure)
        update["criteria"] = criteria_without_guidance(rubric.criteria)
        update["penalties"] = penalties_without_guidance(rubric.penalties)
    return TaskRubricResponse.model_validate(rubric).model_copy(update=update)


def _review_required_error(exc: RubricReviewRequired) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "code": exc.code,
            "rubric_id": exc.rubric_id,
            "message": (
                "This project requires a confirmed check of the grading sheet "
                "before it becomes active."
            ),
        },
    )


def _status_response(rubric: TaskRubric) -> RubricStatusResponse:
    return RubricStatusResponse(
        id=rubric.id,
        task_id=rubric.task_id,
        status=rubric.status,
        source=rubric.source,
        title=rubric.title,
    )


# ---------------------------------------------------------------------------
# Stateless parse
# ---------------------------------------------------------------------------


@parse_router.post("/parse", response_model=ParsedRubricResponse)
async def parse_task_rubric_file(
    file: UploadFile = File(...),
    current_user: User = Depends(require_user),
):
    """Turn an uploaded Korrekturbogen (XLSX/DOCX) into a rubric structure.

    Deterministic heuristics (no LLM); the response includes the reviewer
    warnings and the judge-facing rendering so the outline editor can show
    exactly what the judge will read. Nothing is persisted.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")
    data = await file.read()
    if len(data) > MAX_RUBRIC_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Document exceeds the {MAX_RUBRIC_FILE_BYTES // (1024 * 1024)} MB limit.",
        )
    try:
        result = await run_in_threadpool(parse_rubric_file, file.filename, data)
    except RubricImportError as exc:
        raise HTTPException(status_code=422, detail=exc.to_detail())
    except Exception:
        logger.exception("Rubric import failed for %s", file.filename)
        raise HTTPException(
            status_code=422,
            detail={
                "code": "parse_failed",
                "message": "Die Datei konnte nicht als Korrekturbogen gelesen werden.",
                "warnings": [],
            },
        )
    rendered = render_structure_text(
        result["structure"],
        result["total_points"],
        result["grade_scale"],
        title=result["title"],
        include_grade_scale=True,
    )
    return {**result, "rendered_text": rendered}


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@router.get("", response_model=List[TaskRubricResponse])
async def list_task_rubrics(
    project_id: str,
    task_id: Optional[str] = Query(None, description="Limit to one task"),
    rubric_status: Optional[str] = Query(
        None, alias="status", description="Filter: candidate | active | archived"
    ),
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List rubrics for a project, newest first.

    ``?task_id=`` scopes to one task; ``?status=active`` yields at most one
    row per task (partial unique index). Callers who may not see every
    task's content get the rubrics of their revealed tasks only.
    """
    project = await _get_viewable_project(project_id, current_user, db)

    stmt = select(TaskRubric).where(TaskRubric.project_id == project_id)
    if task_id:
        stmt = stmt.where(TaskRubric.task_id == task_id)
    if rubric_status:
        stmt = stmt.where(TaskRubric.status == rubric_status)
    stmt = stmt.order_by(TaskRubric.created_at.desc())

    result = await db.execute(stmt)
    rubrics = list(result.scalars().all())
    readable = await _readable_rubric_task_ids(
        db, current_user, project, {r.task_id for r in rubrics}
    )
    if readable is None:
        return rubrics
    views = (
        _revealed_view(r, with_guidance=readable[r.task_id])
        for r in rubrics
        if r.task_id in readable
    )
    return [view for view in views if view is not None]


@router.get("/{rubric_id}", response_model=TaskRubricResponse)
async def get_task_rubric(
    project_id: str,
    rubric_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    project = await _get_viewable_project(project_id, current_user, db)
    rubric = await _get_project_rubric(db, project_id, rubric_id)
    readable = await _readable_rubric_task_ids(
        db, current_user, project, [rubric.task_id]
    )
    if readable is None:
        return rubric
    view = (
        _revealed_view(rubric, with_guidance=readable[rubric.task_id])
        if rubric.task_id in readable
        else None
    )
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to view this rubric",
        )
    return view


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


@router.post("", response_model=TaskRubricResponse, status_code=status.HTTP_201_CREATED)
async def create_task_rubric_endpoint(
    project_id: str,
    body: TaskRubricCreate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a hand-written / imported rubric (``source="human"``) for a task."""
    await _get_editable_project(project_id, current_user, db)
    task = await _get_project_task(db, project_id, body.task_id)
    try:
        rubric = await create_task_rubric(
            db,
            task=task,
            project_id=project_id,
            actor_id=str(current_user.id),
            structure=body.structure,
            grade_scale=body.grade_scale,
            title=body.title,
            source="human",
            status="active" if body.activate else "candidate",
            origin=body.origin,
            penalties=body.penalties,
        )
    except RubricValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid Bewertungsbogen: {exc}")
    except RubricReviewRequired as exc:
        raise _review_required_error(exc)
    await db.commit()
    # Server-generated columns (updated_at on UPDATE) are expired after the
    # flush; refresh explicitly so response serialization does no lazy IO.
    await db.refresh(rubric)
    return rubric


@router.put("/{rubric_id}", response_model=TaskRubricWriteResponse)
async def update_task_rubric_endpoint(
    project_id: str,
    rubric_id: str,
    body: TaskRubricUpdate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Edit title / structure / grade scale / penalty lines.

    Graded rubrics are cloned instead of rewritten: the response is the row
    that now carries the edit and ``replaced_rubric_id`` names the archived
    original (clients re-point to ``id``).
    """
    await _get_editable_project(project_id, current_user, db)
    rubric = await _get_project_rubric(db, project_id, rubric_id)
    task = await _get_project_task(db, project_id, rubric.task_id)
    fields = body.model_fields_set
    if "structure" in fields and body.structure is None:
        raise HTTPException(
            status_code=422, detail="Invalid Bewertungsbogen: structure cannot be null"
        )
    try:
        result = await edit_task_rubric(
            db,
            rubric,
            task,
            structure=body.structure if "structure" in fields else UNSET,
            grade_scale=body.grade_scale if "grade_scale" in fields else UNSET,
            title=body.title if "title" in fields else UNSET,
            penalties=body.penalties if "penalties" in fields else UNSET,
            actor_id=str(current_user.id),
        )
    except RubricValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid Bewertungsbogen: {exc}")
    except RubricReviewRequired as exc:
        raise _review_required_error(exc)
    await db.commit()
    await db.refresh(result)
    payload = TaskRubricResponse.model_validate(result).model_dump()
    return TaskRubricWriteResponse(
        **payload, replaced_rubric_id=rubric.id if result.id != rubric.id else None
    )


@router.post("/{rubric_id}/activate", response_model=RubricStatusResponse)
async def activate_task_rubric_endpoint(
    project_id: str,
    rubric_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Make this rubric the task's active one (the previous active → candidate)."""
    await _get_editable_project(project_id, current_user, db)
    rubric = await _get_project_rubric(db, project_id, rubric_id)
    task = await _get_project_task(db, project_id, rubric.task_id)
    try:
        await activate_task_rubric(db, rubric, task, actor_id=str(current_user.id))
    except RubricReviewRequired as exc:
        raise _review_required_error(exc)
    await db.commit()
    await db.refresh(rubric)
    return _status_response(rubric)


@router.post("/{rubric_id}/archive", response_model=RubricStatusResponse)
async def archive_task_rubric_endpoint(
    project_id: str,
    rubric_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Archive this rubric (removes the task-data mirror when it was active)."""
    await _get_editable_project(project_id, current_user, db)
    rubric = await _get_project_rubric(db, project_id, rubric_id)
    task = await _get_project_task(db, project_id, rubric.task_id)
    await archive_task_rubric(db, rubric, task, actor_id=str(current_user.id))
    await db.commit()
    await db.refresh(rubric)
    return _status_response(rubric)
