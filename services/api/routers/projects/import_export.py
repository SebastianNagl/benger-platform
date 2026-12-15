"""Project import and export endpoints."""

import asyncio
import csv
import io
import json
import logging
import os
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.responses import (  # noqa: E402
    JSONResponse,
    RedirectResponse,
    Response,
)
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from auth_module import require_user  # noqa: E402
from auth_module.models import User as AuthUser  # noqa: E402
from celery_client import send_task_safe  # noqa: E402
from database import get_async_db, get_db  # noqa: E402
from feature_flags.deps import flag_on  # noqa: E402
from feature_flags.registry import VARIANT_EXPERIMENTS  # noqa: E402
from object_storage import is_import_key_of, object_storage  # noqa: E402
from routers.projects._export_stream import (  # noqa: E402,F401
    EXPORT_FORMAT_MEDIA_TYPES,
    convert_to_label_studio_format,  # re-exported: tests import it from here
    stream_comprehensive_project_data_json,
)
from routers.projects._import_stream import (  # noqa: E402,F401
    _IMPORT_BATCH,  # re-exported for tests/integration/test_import_streaming_batch.py
    LINKED_EXAM_MAX_TASKS,
    MULTI_TASK_MESSAGE,
    MULTI_TASK_UNSUPPORTED,
    ImportValidationError,
    convert_from_label_studio_format,  # re-exported: shared driver used by tests
    linked_exam_stmt,
    normalize_model_id_map,
    run_full_project_import,  # re-exported: shared driver used by tests
    run_nested_import,  # re-exported: shared driver used by tests
    task_count_stmt,
)
from models import (  # noqa: E402
    ExportJob,
    ImportJob,
    JobStatus,
    LLMModel,
    Organization,
    OrganizationGroup,
    OrganizationMembership,
    OrgStorageConnection,
)
from org_groups import (  # noqa: E402
    attachment_role,
    get_user_group_context_async,
    role_at_least,
)
from project_models import (  # noqa: E402
    Annotation,
    Project,
    Task,
)
from routers.evaluations.results.method_selection import (  # noqa: E402
    load_method_answer,
    method_answer_sync,
)
from routers.projects.helpers import require_org_key_own_organization  # noqa: E402
from services.project_access import (  # noqa: E402
    check_project_accessible,
    check_project_accessible_async,
    check_user_can_edit_project_async,
    can_read_all_task_content,
    can_read_all_task_content_async,
    enforce_tasks_all_readable,
    enforce_tasks_all_readable_async,
)

from import_provenance import validate_declared_manifest  # noqa: E402
from services.usage_limits import enforce_upload_url_limit  # noqa: E402
from storage.upload_policy import IMPORT_UPLOAD_MAX_BYTES, import_content_type  # noqa: E402
from schemas.import_schemas import (  # noqa: E402
    IMPORT_ERROR_RESPONSES,
    FullImportJobRequest,
    ImportJobAccepted,
    ImportJobStatus,
    ProjectImportJobRequest,
    split_job_error,
)

router = APIRouter()


def _may_bulk_export(db: Session, current_user: AuthUser, project: Project) -> bool:
    """Whether a multi-project export may include ``project``.

    The gates of the single export (``enqueue_export_job``): read access,
    the full-data role (whole-project exports carry task data and other
    people's annotations, so plain members would bypass blinding, access
    windows and the SEB gate) and the timed read window (a non-editor gets
    nothing before the window opens). The bulk exports skip a project that
    fails any of them instead of failing the whole request.
    """
    if not check_project_accessible(db, current_user, project.id):
        return False
    if not can_read_all_task_content(db, current_user, project):
        return False
    try:
        enforce_tasks_all_readable(db, current_user, project)
    except HTTPException:
        return False
    return True


class Coded400Route(APIRoute):
    """A route whose malformed body answers 400 with a readable message, like
    the semantic checks of the same endpoint, instead of FastAPI's 422."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def _handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                problems = "; ".join(
                    ".".join(str(part) for part in err.get("loc", ()) if part != "body")
                    + f": {err.get('msg')}"
                    for err in exc.errors()
                )
                raise HTTPException(
                    status_code=400, detail=f"Invalid request body: {problems}"
                )

        return _handler


_CODED_400_MARK = "x-benger-coded-400"


def strip_coded_400_validation(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Remove FastAPI's automatic 422 (and the internal mark) from the
    OpenAPI entries of every :class:`Coded400Route`, which answers a
    malformed body with 400 instead. Idempotent; returns ``schema``."""
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict) and operation.pop(_CODED_400_MARK, False):
                operation.get("responses", {}).pop("422", None)
    return schema


def drop_unreturned_validation_responses(app) -> None:
    """Apply :func:`strip_coded_400_validation` to the app's own spec."""
    build = app.openapi
    app.openapi = lambda: strip_coded_400_validation(build())


def _post(path: str, **kwargs):
    """``@router.post`` with :class:`Coded400Route`."""

    def _register(endpoint):
        router.add_api_route(
            path,
            endpoint,
            methods=["POST"],
            route_class_override=Coded400Route,
            openapi_extra={_CODED_400_MARK: True},
            **kwargs,
        )
        return endpoint

    return _register


# ─────────────────────────────────────────────────────────────────────────────
# Async export jobs (issue #158)
#
# Object storage is the only export path. POST enqueues a worker that streams
# the export into object storage; the client polls GET .../{job_id} and then
# downloads via a short-lived presigned URL (GET .../{job_id}/download), so the
# bulk bytes never transit the API request thread or a browser-RAM Blob. The
# synchronous GET /export this replaced OOMKilled the pod on the Benchathon
# export.
# ─────────────────────────────────────────────────────────────────────────────


# What a job that never reached the queue reports. The broker error itself
# (host, port, credentials in a URL) is logged, never stored on the job: the
# status endpoints return error_message verbatim.
_ENQUEUE_FAILED_IMPORT = (
    "503: queue_unavailable: The import could not be queued. Start it again."
)
_ENQUEUE_FAILED_EXPORT = (
    "503: queue_unavailable: The export could not be queued. Start it again."
)


def _serialize_export_job(job: ExportJob) -> dict:
    return {
        "job_id": job.id,
        "project_id": job.project_id,
        "format": job.format,
        "status": job.status,
        "progress": job.progress,
        "byte_size": job.byte_size,
        "error_message": job.error_message,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
    }


async def _load_export_job_for_read(
    db: AsyncSession, request: Request, current_user: AuthUser, project_id: str, job_id: str
) -> ExportJob:
    """Fetch an ExportJob enforcing scope + authz, or raise the right HTTP error.

    A job is readable by its requester or by anyone who may export the
    project themselves (so an admin can see a colleague's export; on a Safe
    Exam Browser exam that is its editors only, like creating one). 404 (not
    403) when the job belongs to a different project so we don't leak job-id
    existence across projects.
    """
    job = (
        await db.execute(select(ExportJob).where(ExportJob.id == job_id))
    ).scalar_one_or_none()
    if job is None or job.project_id != project_id:
        raise HTTPException(status_code=404, detail="Export job not found")
    # Soft-deleted project (093): finished exports of it stop being
    # downloadable for non-superadmins — the requester-match arm below would
    # otherwise bypass the write-access gate's deleted check.
    if not current_user.is_superadmin:
        deleted = (
            await db.execute(
                select(Project.deleted_at).where(Project.id == project_id)
            )
        ).scalar_one_or_none()
        if deleted is not None:
            raise HTTPException(status_code=404, detail="Export job not found")
    if str(job.requested_by) != str(current_user.id):
        project = (
            await db.execute(select(Project).where(Project.id == project_id))
        ).scalar_one_or_none()
        if not await can_read_all_task_content_async(db, current_user, project):
            raise HTTPException(status_code=403, detail="Access denied")
    return job


async def enqueue_export_job(
    db: AsyncSession,
    current_user: AuthUser,
    project: Project,
    format: str,
    task_ids: Any = None,
) -> ExportJob:
    """Create an ExportJob for ``project`` and enqueue the worker.

    Shared by ``POST /api/projects/{id}/exports`` and the public
    ``POST /api/v1/projects/{id}/exports``. The caller has already loaded the
    project and checked that ``current_user`` may read it; this enforces the
    full-data role, the read window and the ``task_ids`` contract, and
    raises 503 when the queue is unavailable.
    """
    # The export worker streams raw ``task.data`` with NO annotator blinding
    # (reference solutions included), so exporting is reserved for the roles
    # that see the full payload anyway: effective ORG_ADMIN / CONTRIBUTOR
    # (the blinding module's full-data roles; public CONTRIBUTOR visitors
    # keep it per the public_role contract, public ANNOTATOR visitors and org
    # annotators do not). A Safe Exam Browser exam narrows this to its editors.
    if not await can_read_all_task_content_async(db, current_user, project):
        raise HTTPException(
            status_code=403,
            detail="Only contributors or admins can export this project",
        )

    if task_ids is not None:
        if not isinstance(task_ids, list) or not all(
            isinstance(t, str) for t in task_ids
        ):
            raise HTTPException(
                status_code=422, detail="task_ids must be a list of strings"
            )
        if not task_ids:
            task_ids = None  # empty subset == whole project

    # Timed access window: an export dumps all task data, so a non-editor who
    # passed the write gate (public CONTRIBUTOR visitor) can't export before
    # the window opens (editors exempt). Reads stay open once open/closed, so
    # post-window export/review still works. With per-task windows, not while
    # a task the export covers is still hidden.
    await enforce_tasks_all_readable_async(db, current_user, project, task_ids)
    if task_ids and format != "json":
        raise HTTPException(
            status_code=422,
            detail="Subset export (task_ids) is only supported for the json format",
        )

    job = ExportJob(
        id=str(uuid.uuid4()),
        project_id=project.id,
        requested_by=current_user.id,
        format=format,
        task_ids=task_ids,
        status=JobStatus.PENDING.value,
        progress=0,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    # The comprehensive formats mark the score each method shows
    # (``is_method_current``); the extension hook that decides it runs here,
    # not in the worker, so its answer travels with the task. Sent only when
    # there is one, so a worker that does not know the keyword yet still
    # runs every other export.
    send_kwargs: dict = {}
    if format in ("comprehensive", "ndjson", "ndjson_gz"):
        method_answer = await load_method_answer(db, project)
        if method_answer is not None:
            send_kwargs["kwargs"] = {"method_answer": method_answer}
    try:
        result = send_task_safe("tasks.export_project", args=[job.id], **send_kwargs)
        job.celery_task_id = getattr(result, "id", None)
        await db.commit()
    except Exception as exc:
        # Enqueue failed even after the client's reconnect retry — mark the job
        # failed so it isn't left pending forever, and surface 503.
        logger.error("Failed to enqueue export job %s: %s", job.id, exc)
        job.status = JobStatus.FAILED.value
        job.error_message = _ENQUEUE_FAILED_EXPORT
        await db.commit()
        raise HTTPException(
            status_code=503, detail="Export queue unavailable, please retry"
        )

    return job


@router.post("/{project_id}/exports", status_code=202)
async def create_export_job(
    project_id: str,
    format: str = Query(
        "json",
        pattern="^(json|csv|tsv|txt|label_studio|comprehensive|ndjson|ndjson_gz|anki_csv|anki_apkg)$",
    ),
    data: Optional[dict] = Body(default=None),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create an async export job and enqueue the worker that streams it.

    Write access to the project (effective ORG_ADMIN / CONTRIBUTOR — the
    roles that see unblinded task data) is required. Returns 202 with the job
    id; the client polls GET .../{job_id} for status.

    Optional body ``{"task_ids": [...]}`` restricts the export to a task subset
    (selected/filtered export). Subset export is json-only — a non-empty
    ``task_ids`` with any other format is rejected (422).
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not await check_project_accessible_async(
        db, current_user, project_id, project=project
    ):
        raise HTTPException(status_code=403, detail="Access denied")
    job = await enqueue_export_job(
        db, current_user, project, format, (data or {}).get("task_ids")
    )

    return JSONResponse(
        status_code=202,
        content={"job_id": job.id, "status": job.status},
    )


@router.get("/{project_id}/exports/{job_id}")
async def get_export_job(
    project_id: str,
    job_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the status of an export job (poll target for the client)."""
    job = await _load_export_job_for_read(db, request, current_user, project_id, job_id)
    return _serialize_export_job(job)


EXPORT_DOWNLOAD_URL_TTL = 300


async def export_download_url(db: AsyncSession, job: ExportJob) -> str:
    """Short-lived presigned URL of a finished export (404 until the job is
    completed, 410 once its artifact expired). The object key comes from the
    DB row, never from the client. Shared with ``/api/v1/exports``."""
    if job.status != JobStatus.COMPLETED.value or not job.object_key:
        raise HTTPException(status_code=404, detail="Export not ready")
    if job.expires_at is not None and job.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=410, detail="Export has expired; re-export")

    _media_type, ext = EXPORT_FORMAT_MEDIA_TYPES.get(
        job.format or "json", ("application/octet-stream", "dat")
    )
    project = (
        await db.execute(select(Project).where(Project.id == job.project_id))
    ).scalar_one_or_none()
    safe_title = ((project.title if project else None) or "project").replace(" ", "_")
    filename = f"{safe_title}_export.{ext}"

    return object_storage.get_download_url(
        job.object_key,
        expires_in=EXPORT_DOWNLOAD_URL_TTL,
        response_content_type=_media_type,
        response_content_disposition=f'attachment; filename="{filename}"',
    )


@router.get("/{project_id}/exports/{job_id}/download")
async def download_export_job(
    project_id: str,
    job_id: str,
    request: Request,
    json: bool = Query(False),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Redirect to a short-lived presigned download URL for a finished export.

    The object key is read from the DB row, never from the client. Responds 404
    until the job is completed, 410 once the stored artifact has expired. With
    ``?json=1`` the presigned URL is returned in the body instead of a 302 (lets
    the frontend trigger an anchor download without following the redirect).
    """
    job = await _load_export_job_for_read(db, request, current_user, project_id, job_id)
    url = await export_download_url(db, job)

    if json:
        return {"url": url, "expires_in": 300}
    return RedirectResponse(url=url, status_code=302)


# ─────────────────────────────────────────────────────────────────────────────
# Async import jobs (issue #158)
#
# The inverse of the async export flow and the only import path: the client
# first gets a presigned upload URL (POST .../imports/upload-url) and PUTs the
# file straight to object storage, then POST .../imports creates an ImportJob and
# enqueues a worker that downloads + stream-imports it. The client polls
# GET .../imports/{job_id}. Object storage is mandatory (no local fallback).
#
# Two surfaces: the project-scoped routes below (/{project_id}/imports*) add
# tasks to an EXISTING project (nested label-studio format); the non-project
# routes (/project-imports*) further down create a NEW project from a
# comprehensive-format file (ImportJob.project_id is NULL until the worker
# creates the project and back-fills it).
# ─────────────────────────────────────────────────────────────────────────────

# Cap presigned import uploads so a client can't push an unbounded object into
# storage (see upload_policy.IMPORT_UPLOAD_MAX_BYTES).
_IMPORT_UPLOAD_MAX_BYTES = IMPORT_UPLOAD_MAX_BYTES


async def _import_queue(object_key: str) -> str:
    """Queue for an import of ``object_key``: small uploads (the wizard's data
    step, "Daten importieren") run on `interactive` so they don't wait behind
    a generation or evaluation run; see ``celery_queues.import_queue_for_size``.
    An unreadable size keeps the job on `bulk`."""
    # /shared, imported lazily like celery_client does.
    import celery_queues

    info = await asyncio.to_thread(object_storage.get_file_info, object_key)
    return celery_queues.import_queue_for_size((info or {}).get("size"))


def _serialize_import_job(job: ImportJob) -> dict:
    error_status, error_code = split_job_error(job.error_message)
    return {
        "job_id": job.id,
        "project_id": job.project_id,
        "format": job.format,
        "status": job.status,
        "progress": job.progress,
        "byte_size": job.byte_size,
        "error_message": job.error_message,
        "error_status": error_status,
        "error_code": error_code,
        "result": job.result,
        "payload_sha256": job.payload_sha256,
        "source_manifest": job.source_manifest,
        "duplicate_of_job_id": job.duplicate_of_job_id,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
    }


async def _load_import_job_for_read(
    db: AsyncSession, current_user: AuthUser, project_id: str, job_id: str
) -> ImportJob:
    """Fetch an ImportJob enforcing scope + authz, or raise the right HTTP error.

    Mirrors ``_load_export_job_for_read``: readable by its requester or by
    anyone who may import into the project (``check_user_can_edit_project``).
    404 (not 403) when the job belongs to a different project so job-id
    existence doesn't leak across projects.
    """
    job = (
        await db.execute(select(ImportJob).where(ImportJob.id == job_id))
    ).scalar_one_or_none()
    if job is None or job.project_id != project_id:
        raise HTTPException(status_code=404, detail="Import job not found")
    if str(job.requested_by) != str(current_user.id) and not await check_user_can_edit_project_async(
        db, current_user, project_id
    ):
        raise HTTPException(status_code=403, detail="Access denied")
    return job


async def _reject_import_into_linked_exam(db: AsyncSession, project: Project) -> None:
    """422 ``multi_task_unsupported`` for an import into an exam with a
    whole-exam LMS link (``grade_scope = 'exam'``) that already holds its one
    task (owner decision D12, narrowed by issue #122).

    Any import adds at least one task. An empty exam with a whole-exam link
    may still take one; the import worker refuses a file that would add more.
    Exams whose links are all task or collection links accept any import.
    """
    if getattr(project, "kind", None) != "exam":
        return
    if (await db.execute(linked_exam_stmt(project.id))).first() is None:
        return
    tasks = (await db.execute(task_count_stmt(project.id))).scalar() or 0
    if tasks >= LINKED_EXAM_MAX_TASKS:
        raise HTTPException(
            status_code=422,
            detail={"code": MULTI_TASK_UNSUPPORTED, "message": MULTI_TASK_MESSAGE},
        )


async def _check_model_id_map_targets(db: AsyncSession, model_id_map: Dict[str, str]) -> None:
    """400 ``unknown_model_id_map_target`` unless every target of the map is a
    model of this deployment: an unknown target would only move the results
    from one orphan id to another."""
    targets = set(model_id_map.values())
    if not targets:
        return
    known = set(
        (
            await db.execute(select(LLMModel.id).where(LLMModel.id.in_(targets)))
        ).scalars()
    )
    _raise_on_unknown_targets(model_id_map, known)


def _raise_on_unknown_targets(model_id_map: Dict[str, str], known) -> None:
    missing = sorted(set(model_id_map.values()) - set(known))
    if missing:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_model_id_map_target",
                "message": (
                    "model_id_map names model id(s) that do not exist on this "
                    f"deployment: {', '.join(missing[:10])}"
                ),
                "model_ids": missing,
            },
        )


def _validated_model_id_map(raw) -> Dict[str, str]:
    try:
        return normalize_model_id_map(raw)
    except ImportValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


def _declared_manifest(raw) -> Optional[Dict[str, Any]]:
    """The job's initial ``source_manifest`` holding the caller's declared
    manifest (the worker adds the rest), or None; 400 for an invalid one."""
    try:
        declared = validate_declared_manifest(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_source_manifest", "message": str(exc)},
        )
    return None if declared is None else {"declared": declared}


@router.post("/{project_id}/imports/upload-url")
async def create_import_upload_url(
    project_id: str,
    request: Request,
    filename: str = Query("import.json"),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Hand the client a presigned URL to upload a nested-import artifact.

    Edit rights on the project are required (``check_user_can_edit_project``:
    creator, superadmin, or a CONTRIBUTOR or higher of an attached org).
    Imports of every mode add to or rewrite the project as a whole, so a
    public project's ``public_role=CONTRIBUTOR`` visitors, who may read and
    export it and add their own annotations and generations, may not import
    into it. The key is scoped to
    ``imports/.../{project_id}/`` so the later POST .../imports can verify the
    uploaded object belongs to this project.
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not await check_user_can_edit_project_async(db, current_user, project_id):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only members of the project's organizations (contributors or "
                "admins), its creator or a superadmin can import into this project"
            ),
        )
    await _reject_import_into_linked_exam(db, project)
    await enforce_upload_url_limit(current_user)

    upload = object_storage.get_upload_url(
        filename=filename,
        file_type="imports",
        user_id=current_user.id,
        key_scope=project_id,
        content_type=import_content_type(filename),
        max_size=_IMPORT_UPLOAD_MAX_BYTES,
    )
    return upload


@_post(
    "/{project_id}/imports",
    status_code=202,
    response_model=ImportJobAccepted,
    responses=IMPORT_ERROR_RESPONSES,
)
async def create_import_job(
    project_id: str,
    data: ProjectImportJobRequest,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create an async import job for an already-uploaded artifact and enqueue it.

    Body: ``{"object_key": "imports/.../{project_id}/...", "mode": optional,
    "model_id_map": optional}``. The key must live
    under the import prefix AND be scoped to this project — both are checked
    here so a client can't point the worker at an arbitrary object. Returns 202
    with the job id.

    ``mode`` is ``"nested"`` (default: the Project data page's task export,
    imported as new tasks) or ``"merge"``: the file is a full project export
    (comprehensive JSON or NDJSON) of this project or of a copy of it, and
    only its generation and evaluation results that this project does not
    hold yet are added to the matching tasks (see ``run_merge_import``). A
    merge whose tasks are not this project's fails the job and imports
    nothing. ``model_id_map`` (merge only) translates model ids as on
    ``POST /project-imports``. ``dry_run`` (merge only) previews the merge:
    the worker runs it and rolls it back, and the job completes with format
    ``merge_preview`` and the preview in ``result.statistics`` (what the
    merge would add and skip, every model id of the file and whether it
    exists here, the unknown ones and the models the caller may map to).
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not await check_user_can_edit_project_async(db, current_user, project_id):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only members of the project's organizations (contributors or "
                "admins), its creator or a superadmin can import into this project"
            ),
        )
    await _reject_import_into_linked_exam(db, project)

    object_key = _checked_project_object_key(data.object_key, project_id)
    mode = data.mode
    if data.model_id_map is not None and mode != "merge":
        raise HTTPException(
            status_code=400, detail="model_id_map is only supported with mode 'merge'"
        )
    if data.dry_run and mode != "merge":
        raise HTTPException(
            status_code=400, detail="dry_run is only supported with mode 'merge'"
        )
    model_id_map = _validated_model_id_map(data.model_id_map)
    await _check_model_id_map_targets(db, model_id_map)
    # Import provenance belongs to variant_experiments (core 2.75): off, the
    # manifest and reimport are ignored as before and every import imports.
    provenance = await flag_on(db, current_user, VARIANT_EXPERIMENTS, request)
    source_manifest = _declared_manifest(data.source_manifest) if provenance else None
    task_kwargs = {}
    if mode == "merge":
        task_kwargs["mode"] = "merge"
        if model_id_map:
            task_kwargs["model_id_map"] = model_id_map
        if data.dry_run:
            task_kwargs["dry_run"] = True
    if data.reimport and provenance:
        task_kwargs["reimport"] = True

    job = ImportJob(
        id=str(uuid.uuid4()),
        project_id=project_id,
        requested_by=current_user.id,
        object_key=object_key,
        source_manifest=source_manifest,
        status=JobStatus.PENDING.value,
        progress=0,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    try:
        result = send_task_safe(
            "tasks.import_project",
            args=[job.id],
            **({"kwargs": task_kwargs} if task_kwargs else {}),
            queue=await _import_queue(object_key),
        )
        job.celery_task_id = getattr(result, "id", None)
        await db.commit()
    except Exception as exc:
        logger.error("Failed to enqueue import job %s: %s", job.id, exc)
        job.status = JobStatus.FAILED.value
        job.error_message = _ENQUEUE_FAILED_IMPORT
        await db.commit()
        raise HTTPException(
            status_code=503, detail="Import queue unavailable, please retry"
        )

    return JSONResponse(
        status_code=202,
        content={"job_id": job.id, "status": job.status},
    )


def _checked_project_object_key(object_key: str, project_id: str) -> str:
    if not object_key:
        raise HTTPException(status_code=400, detail="object_key is required")
    # The key was minted by create_import_upload_url for THIS project. Only
    # that exact layout passes, so a client can't redirect the worker at
    # someone else's upload (another owner's prefix, a ``..`` segment).
    if not is_import_key_of(object_key, project_id):
        raise HTTPException(status_code=400, detail="Invalid object_key")
    return object_key


@router.get("/{project_id}/imports/{job_id}", response_model=ImportJobStatus)
async def get_import_job(
    project_id: str,
    job_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the status of an import job (poll target for the client)."""
    job = await _load_import_job_for_read(db, current_user, project_id, job_id)
    return _serialize_import_job(job)


# ─────────────────────────────────────────────────────────────────────────────
# Cloud imports (org storage connections)
#
# The third import surface: instead of the client uploading a file to OUR
# object storage, the worker pulls files directly from a customer bucket
# registered as an OrgStorageConnection (routers/org_storage_connections.py).
# One ImportJob per selected key, with `source_connection_id` set so the worker
# downloads via the connection's read-only client; the jobs then run through the
# exact same import pipeline (same task, same polling endpoints). Tabular files
# (.csv/.tsv/.txt) dispatch to the tabular driver in the worker.
# ─────────────────────────────────────────────────────────────────────────────

# Allowed source-file extensions for a cloud import, mapped to the format hint
# stored on the job (the worker re-derives dispatch from the key's extension).
_CLOUD_IMPORT_EXTENSIONS = (
    (".json.gz", "json_gz"),
    (".ndjson", "ndjson"),
    (".json", "json"),
    (".csv", "csv"),
    (".tsv", "tsv"),
    (".txt", "txt"),
)

# Cap keys per request so one call can't fan out unbounded worker jobs.
_CLOUD_IMPORT_MAX_KEYS = 20


def _cloud_import_format(object_key: str) -> Optional[str]:
    """Format hint for an allowed extension; None for a disallowed one."""
    lowered = object_key.lower()
    for suffix, fmt in _CLOUD_IMPORT_EXTENSIONS:
        if lowered.endswith(suffix):
            return fmt
    return None


async def _require_connection_org_membership(
    db: AsyncSession, current_user: AuthUser, conn: OrgStorageConnection
) -> None:
    """403 unless the requester holds an ACTIVE membership in the connection's
    org (superadmin bypass). Project write access alone must not unlock another
    org's bucket credentials."""
    if current_user.is_superadmin:
        return
    membership = (
        await db.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.user_id == current_user.id,
                OrganizationMembership.organization_id == conn.organization_id,
                OrganizationMembership.is_active == True,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(
            status_code=403,
            detail="You are not a member of the storage connection's organization",
        )


@router.post("/{project_id}/cloud-imports", status_code=202)
async def create_cloud_import_jobs(
    project_id: str,
    data: dict,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create one import job per selected object in an org storage connection.

    Body: ``{"connection_id": "...", "object_keys": ["...", ...],
    "reimport": optional}``. A file whose payload this project already
    imported completes as a no-op unless ``reimport`` is true. Gates:
    write access to the project AND active membership in the connection's org.
    Every key must live under the connection's configured prefix (the same jail
    the browse endpoint enforces) and carry an allowed data-file extension.
    Returns 202 with one job descriptor per key; each job is polled via the
    regular GET .../imports/{job_id}.
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not await check_user_can_edit_project_async(db, current_user, project_id):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only members of the project's organizations (contributors or "
                "admins), its creator or a superadmin can import into this project"
            ),
        )
    await _reject_import_into_linked_exam(db, project)

    data = data or {}
    connection_id = data.get("connection_id")
    if not isinstance(connection_id, str) or not connection_id:
        raise HTTPException(status_code=400, detail="connection_id is required")
    conn = (
        await db.execute(
            select(OrgStorageConnection).where(OrgStorageConnection.id == connection_id)
        )
    ).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=404, detail="Storage connection not found")

    await _require_connection_org_membership(db, current_user, conn)

    object_keys = data.get("object_keys")
    if (
        not isinstance(object_keys, list)
        or not object_keys
        or not all(isinstance(k, str) and k for k in object_keys)
    ):
        raise HTTPException(
            status_code=400,
            detail="object_keys must be a non-empty list of strings",
        )
    if len(object_keys) > _CLOUD_IMPORT_MAX_KEYS:
        raise HTTPException(
            status_code=400,
            detail=f"At most {_CLOUD_IMPORT_MAX_KEYS} files per cloud import",
        )

    # reimport belongs to import provenance (variant_experiments, core 2.75).
    reimport = False
    if await flag_on(db, current_user, VARIANT_EXPERIMENTS, request):
        reimport = data.get("reimport", False)
        if not isinstance(reimport, bool):
            raise HTTPException(status_code=400, detail="reimport must be a boolean")

    jail = conn.prefix or ""
    formats: Dict[str, str] = {}
    for key in object_keys:
        if not key.startswith(jail):
            raise HTTPException(
                status_code=400,
                detail="object_keys must be inside the connection's configured prefix",
            )
        fmt = _cloud_import_format(key)
        if fmt is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Unsupported file type; allowed: "
                    + ", ".join(suffix for suffix, _ in _CLOUD_IMPORT_EXTENSIONS)
                ),
            )
        formats[key] = fmt

    jobs = []
    for key in object_keys:
        job = ImportJob(
            id=str(uuid.uuid4()),
            project_id=project_id,
            requested_by=current_user.id,
            object_key=key,
            source_connection_id=conn.id,
            format=formats[key],
            status=JobStatus.PENDING.value,
            progress=0,
        )
        db.add(job)
        jobs.append(job)
    await db.commit()

    try:
        for job in jobs:
            # Stays on `bulk`: the object lives in the org's own bucket, so its
            # size would cost a round-trip with that connection's credentials.
            result = send_task_safe(
                "tasks.import_project",
                args=[job.id],
                **({"kwargs": {"reimport": True}} if reimport else {}),
            )
            job.celery_task_id = getattr(result, "id", None)
        await db.commit()
    except Exception as exc:
        # Queue down mid-fanout: mark every not-yet-enqueued job failed so none
        # is left pending forever, keep the already-enqueued ones running, and
        # surface 503 (same contract as the single-job import endpoints).
        logger.error(
            "Failed to enqueue cloud import jobs for project %s: %s", project_id, exc
        )
        for job in jobs:
            if job.celery_task_id is None:
                job.status = JobStatus.FAILED.value
                job.error_message = _ENQUEUE_FAILED_IMPORT
        await db.commit()
        raise HTTPException(
            status_code=503, detail="Import queue unavailable, please retry"
        )

    return JSONResponse(
        status_code=202,
        content={
            "jobs": [
                {"job_id": job.id, "object_key": job.object_key, "status": job.status}
                for job in jobs
            ]
        },
    )


@router.get("/{project_id}/cloud-imports")
async def list_cloud_import_jobs(
    project_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Cloud-import history for a project (newest first), with connection names.

    Only jobs sourced from a storage connection appear here (upload-based
    imports keep their own flow). NOTE: the FK is ON DELETE SET NULL, so a job
    whose connection is deleted BEFORE the worker ran fails with "storage
    connection removed" but drops out of this filtered listing once the column
    is nulled — an accepted trade-off for keeping the job rows alive.
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not await check_user_can_edit_project_async(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")

    rows = (
        await db.execute(
            select(ImportJob, OrgStorageConnection.name)
            .outerjoin(
                OrgStorageConnection,
                OrgStorageConnection.id == ImportJob.source_connection_id,
            )
            .where(
                ImportJob.project_id == project_id,
                ImportJob.source_connection_id.isnot(None),
            )
            .order_by(ImportJob.created_at.desc())
        )
    ).all()

    return [
        {
            **_serialize_import_job(job),
            "object_key": job.object_key,
            "connection_name": connection_name,
        }
        for job, connection_name in rows
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Async full-project import (non-project-scoped)
#
# Creates a NEW project from a comprehensive-format export. There is no
# project_id yet, so these routes live under the literal /project-imports prefix
# (the worker creates the project and back-fills ImportJob.project_id). The key
# is scoped to the requesting user instead of a project.
# ─────────────────────────────────────────────────────────────────────────────


async def _load_full_import_job_for_read(
    db: AsyncSession, current_user: AuthUser, job_id: str
) -> ImportJob:
    """Fetch a full-project ImportJob (project-creating) enforcing requester authz.

    Until the worker creates the project there's no project to scope access to,
    so a full-project import job is readable only by the user who requested it.
    """
    job = (
        await db.execute(select(ImportJob).where(ImportJob.id == job_id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Import job not found")
    if str(job.requested_by) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    return job


async def _resolve_import_target_org(
    db: AsyncSession,
    current_user: AuthUser,
    organization_id: Optional[str],
    organization_group_id: Optional[str] = None,
) -> "tuple[Optional[str], Optional[str]]":
    """The ``(org, group)`` a create-new import should land in, as named in
    the request body.

    ``None`` imports a private project owned by the importer (a group without
    an org is a 400). A named org follows the create-project rule
    (``org_groups.attachment_role``): an ACTIVE membership whose role on the
    attachment is CONTRIBUTOR or ORG_ADMIN - the org role without a group,
    the group role with one (403 otherwise). The group must be an active
    group of the org (400 otherwise). A superadmin may target any active org
    (404 when it doesn't exist). The worker re-checks at project creation
    time.
    """
    if organization_group_id is not None and (
        not isinstance(organization_group_id, str) or not organization_group_id
    ):
        raise HTTPException(
            status_code=400, detail="organization_group_id must be a string"
        )
    if organization_id is None:
        if organization_group_id:
            raise HTTPException(
                status_code=400,
                detail="organization_group_id requires organization_id",
            )
        return None, None
    if not isinstance(organization_id, str) or not organization_id:
        raise HTTPException(status_code=400, detail="organization_id must be a string")
    if organization_group_id:
        group = (
            await db.execute(
                select(OrganizationGroup).where(
                    OrganizationGroup.id == organization_group_id
                )
            )
        ).scalar_one_or_none()
        if group is None or str(group.organization_id) != organization_id:
            raise HTTPException(
                status_code=400,
                detail="Group does not belong to the target organization",
            )
        if not group.is_active:
            raise HTTPException(status_code=400, detail="Group is not active")
    if current_user.is_superadmin:
        org = (
            await db.execute(
                select(Organization.id).where(
                    Organization.id == organization_id,
                    Organization.is_active == True,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if org is None:
            raise HTTPException(status_code=404, detail="Organization not found")
        return organization_id, organization_group_id or None
    role = (
        await db.execute(
            select(OrganizationMembership.role).where(
                OrganizationMembership.user_id == current_user.id,
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.is_active == True,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if role is None:
        raise HTTPException(
            status_code=403,
            detail="You are not a member of the organization to import into",
        )
    user_groups = (
        await get_user_group_context_async(db, str(current_user.id))
        if organization_group_id
        else None
    )
    if not role_at_least(
        attachment_role(organization_group_id or None, role, user_groups),
        "CONTRIBUTOR",
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only ORG_ADMIN and CONTRIBUTOR members may import into this "
                "organization"
                + (" group" if organization_group_id else "")
            ),
        )
    return organization_id, organization_group_id or None


@router.post("/project-imports/upload-url")
async def create_full_import_upload_url(
    request: Request,
    filename: str = Query("import.json"),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Hand the client a presigned URL to upload a full-project import artifact.

    Any authenticated user may import a project (same gate as the create-project
    flow). The key is scoped to ``imports/.../{user_id}/`` so the later
    POST /project-imports can verify the uploaded object belongs to this user.
    Both upload-url routes share the per-user ``UPLOAD_URLS_PER_DAY`` ceiling
    (``services/usage_limits.py``).
    """
    await enforce_upload_url_limit(current_user)
    upload = object_storage.get_upload_url(
        filename=filename,
        file_type="imports",
        user_id=current_user.id,
        content_type=import_content_type(filename),
        max_size=_IMPORT_UPLOAD_MAX_BYTES,
    )
    return upload


@_post(
    "/project-imports",
    status_code=202,
    response_model=ImportJobAccepted,
    responses=IMPORT_ERROR_RESPONSES,
)
async def create_full_import_job(
    data: FullImportJobRequest,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a full-project (create-new) import job and enqueue it.

    Body: ``{"object_key": "imports/.../{user_id}/...", "organization_id":
    optional, "organization_group_id": optional, "model_id_map": optional}``.
    The key must live under the import prefix AND be scoped to
    this user — both checked here so a client can't point the worker at
    someone else's upload. ``organization_id`` names the org that will own the
    new project (``organization_group_id``: attached through that group of
    it); without it the project is the importer's private project. An
    organization access key must name its own organization (400
    ``organization_required`` otherwise), so the project never ends up as
    the private project of the key's service account.

    ``model_id_map`` (``{"<model id in the export>": "<model id here>"}``)
    translates model ids before the import stores them: the model of every
    generation job, generation, evaluation run and judge run, the project's
    ``llm_model_ids`` and its ``generation_config`` model selection. Custom
    models get a new id on every deployment, so moving a benchmark run from
    one deployment to another needs it. The target model must already exist
    here; the import does not create models, and a target the importer cannot
    use is dropped from the project's model selection like any other.
    The job's ``project_id`` is NULL until the worker creates the project.
    Returns 202.
    """
    object_key = data.object_key
    if not object_key:
        raise HTTPException(status_code=400, detail="object_key is required")
    if not is_import_key_of(object_key, current_user.id):
        raise HTTPException(status_code=400, detail="Invalid object_key")

    model_id_map = _validated_model_id_map(data.model_id_map)
    await _check_model_id_map_targets(db, model_id_map)
    # Import provenance belongs to variant_experiments (core 2.75).
    provenance = await flag_on(db, current_user, VARIANT_EXPERIMENTS, request)
    source_manifest = _declared_manifest(data.source_manifest) if provenance else None

    require_org_key_own_organization(request, data.organization_id)
    organization_id, organization_group_id = await _resolve_import_target_org(
        db,
        current_user,
        data.organization_id,
        data.organization_group_id,
    )

    job = ImportJob(
        id=str(uuid.uuid4()),
        project_id=None,
        requested_by=current_user.id,
        object_key=object_key,
        organization_id=organization_id,
        organization_group_id=organization_group_id,
        source_manifest=source_manifest,
        status=JobStatus.PENDING.value,
        progress=0,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    task_kwargs = {}
    if model_id_map:
        task_kwargs["model_id_map"] = model_id_map
    if data.reimport and provenance:
        task_kwargs["reimport"] = True
    try:
        # The options travel with the task message (a redelivery keeps them),
        # so the job table needs no column for these one-off import options.
        result = send_task_safe(
            "tasks.import_project",
            args=[job.id],
            **({"kwargs": task_kwargs} if task_kwargs else {}),
            queue=await _import_queue(object_key),
        )
        job.celery_task_id = getattr(result, "id", None)
        await db.commit()
    except Exception as exc:
        logger.error("Failed to enqueue full-project import job %s: %s", job.id, exc)
        job.status = JobStatus.FAILED.value
        job.error_message = _ENQUEUE_FAILED_IMPORT
        await db.commit()
        raise HTTPException(
            status_code=503, detail="Import queue unavailable, please retry"
        )

    return JSONResponse(
        status_code=202,
        content={"job_id": job.id, "status": job.status},
    )


@router.get("/project-imports/{job_id}", response_model=ImportJobStatus)
async def get_full_import_job(
    job_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the status of a full-project import job (poll target)."""
    job = await _load_full_import_job_for_read(db, current_user, job_id)
    return _serialize_import_job(job)


# Task batch for the bulk-export JSON spool below; matches the import side's
# flush cadence (_IMPORT_BATCH) rather than export_stream's eval-aware batching
# because this endpoint serializes tasks only.
_BULK_EXPORT_TASK_BATCH = 200


@router.post("/bulk-export")
def bulk_export_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Bulk export multiple projects (multi-project admin export).

    NOTE (async migration): this handler stays on the SYNC DB lane
    (``Depends(get_db)`` + sync ``check_project_accessible``). Its memory-bound
    design streams tasks with ``db.query(...).yield_per(...)`` + ``db.expunge``,
    a server-side-cursor pattern that the asyncpg ``AsyncSession`` does not
    support cleanly. Per the migration playbook (rule 5) it is left fully sync
    rather than half-migrated.

    Stays synchronous by design (see CLAUDE.md "Object storage"), but must not
    hold the selection in RAM: the JSON body is spooled to a tempfile with each
    project's tasks streamed straight into it via yield_per + expunge, so peak
    memory scales with one task batch, not with N projects' tasks. The legacy
    builder loaded every task of every selected project and json.dumps-ed the
    whole thing — the same O(dataset) shape that OOMKilled the pod on the
    bulk-export-full path on 2026-05-31.
    """
    project_ids = data.get("project_ids", [])
    format = data.get("format", "json")
    include_data = data.get("include_data", True)

    if format not in ("json", "csv"):
        raise HTTPException(status_code=400, detail=f"Unsupported format: {format}")

    # Light per-project metadata only; tasks never enter this list.
    project_metas = []
    for project_id in project_ids:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            continue

        if not _may_bulk_export(db, current_user, project):
            continue

        task_count = db.query(Task).filter(Task.project_id == project.id).count()
        annotation_count = (
            db.query(Annotation)
            .filter(Annotation.project_id == project.id, Annotation.was_cancelled == False)  # noqa: E712
            .count()
        )

        project_metas.append(
            {
                "id": project.id,
                "title": project.title,
                "description": project.description,
                "created_at": (project.created_at.isoformat() if project.created_at else None),
                "created_by": project.created_by,
                "task_count": task_count,
                "annotation_count": annotation_count,
                "label_config": project.label_config,
                "expert_instruction": project.expert_instruction,
            }
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    if format == "csv":
        # CSV is metadata-only rows — O(#projects), no spooling needed.
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "project_id",
                "project_title",
                "description",
                "task_count",
                "annotation_count",
                "created_at",
            ]
        )
        for meta in project_metas:
            writer.writerow(
                [
                    meta["id"],
                    meta["title"],
                    meta.get("description", ""),
                    meta["task_count"],
                    meta["annotation_count"],
                    meta["created_at"],
                ]
            )
        return Response(
            content=output.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename="
                f"projects_bulk_export_{timestamp}.csv"
            },
        )

    filename = f"projects_bulk_export_{timestamp}.json"
    spool = tempfile.NamedTemporaryFile(
        prefix="benger-bulk-export-", suffix=".json", delete=False
    )
    spool_path = spool.name
    spool.close()  # FileResponse opens it; we just needed the path.

    try:
        with open(spool_path, "w", encoding="utf-8") as out:
            out.write('{"projects": [')
            for idx, meta in enumerate(project_metas):
                if idx:
                    out.write(", ")
                head = json.dumps(meta, ensure_ascii=False)
                if not include_data:
                    out.write(head)
                    continue
                # json.dumps of a non-empty dict always ends in '}'; strip it
                # to splice the streamed `tasks` array into the same object.
                out.write(head[:-1] + ', "tasks": [')
                first = True
                task_q = db.query(Task).filter(Task.project_id == meta["id"])
                for task in task_q.yield_per(_BULK_EXPORT_TASK_BATCH):
                    if not first:
                        out.write(", ")
                    out.write(
                        json.dumps(
                            {
                                "id": task.id,
                                "data": task.data,
                                "meta": task.meta,
                                "is_labeled": task.is_labeled,
                                "created_at": (
                                    task.created_at.isoformat() if task.created_at else None
                                ),
                                # Annotation export was never implemented on
                                # this endpoint (the legacy builder hardcoded
                                # an empty list); the key stays so the response
                                # shape is unchanged.
                                "annotations": [],
                            },
                            ensure_ascii=False,
                        )
                    )
                    first = False
                    db.expunge(task)
                out.write("]}")
            out.write(
                '], "exported_at": '
                + json.dumps(datetime.now().isoformat())
                + ', "format": '
                + json.dumps(format)
                + "}"
            )
    except BaseException:
        # If anything blows up mid-build, don't leak the tempfile.
        try:
            os.unlink(spool_path)
        except OSError:
            pass
        raise

    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask

    return FileResponse(
        path=spool_path,
        media_type="application/json",
        filename=filename,
        background=BackgroundTask(os.unlink, spool_path),
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.post("/bulk-export-full")
def bulk_export_full_projects(
    data: dict,
    current_user: AuthUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Export complete projects as individual JSON files in a ZIP archive.

    NOTE (async migration): stays on the SYNC DB lane (``Depends(get_db)``). It
    calls ``stream_comprehensive_project_data_json``, a sync-only ``yield_per``
    streaming generator in /shared with no async twin (and which I may not
    modify). Per the migration playbook (rule 5) it is left fully sync rather
    than half-migrated.

    This endpoint provides full project migration capabilities by exporting
    all project data including tasks, annotations, generations, evaluations,
    and user assignments.

    Request body:
    {
        "project_ids": ["project-1", "project-2", ...]
    }

    Returns: ZIP file containing individual project JSON files
    """
    project_ids = data.get("project_ids", [])
    if not project_ids:
        raise HTTPException(status_code=400, detail="No project IDs provided")

    logger.info(
        "bulk-export-full: %d project(s) requested by user %s",
        len(project_ids),
        current_user.id,
    )

    # Write the ZIP to a tempfile on disk and stream each project's JSON
    # directly into its zip entry via `json.dump`, which writes chunks as it
    # walks the object tree. Previous revisions held the full zip in a
    # BytesIO AND `json.dumps()`-d each project's dict into a giant string
    # before adding it — for a Benchathon-sized project that's ~3× the
    # row-set's RAM and OOMKilled the API pod on 2026-05-31. With the
    # on-disk zip + incremental writer, peak memory now scales with one
    # project's Python dict, not with N projects' serialized output.
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    zip_filename = f"benger_projects_export_{timestamp}.zip"
    zip_fd = tempfile.NamedTemporaryFile(
        prefix="benger-bulk-export-full-", suffix=".zip", delete=False
    )
    zip_path = zip_fd.name
    zip_fd.close()  # FileResponse opens it; we just needed the path.

    exported_count = 0
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for project_id in project_ids:
                try:
                    project = db.query(Project).filter(Project.id == project_id).first()
                    if not project:
                        logger.warning(
                            "bulk-export-full: project %s not found, skipping",
                            project_id,
                        )
                        continue

                    if not _may_bulk_export(db, current_user, project):
                        logger.warning(
                            "bulk-export-full: access denied for project %s, skipping",
                            project_id,
                        )
                        continue

                    safe_title = "".join(
                        c for c in project.title if c.isalnum() or c in (' ', '-', '_')
                    ).rstrip()
                    safe_title = safe_title[:50]
                    entry_name = f"{safe_title}_{project_id[:8]}.json"

                    # Stream each project's JSON straight into its zip entry
                    # via `stream_comprehensive_project_data_json` — the helper
                    # yields chunks with `yield_per` so the full clone payload
                    # (tasks + annotations + generations + task_evaluations
                    # in mode="full") never lives in RAM as one dict. zip.open(
                    # ..., 'w') returns a binary writer; we encode each text
                    # chunk to UTF-8 and write directly so we don't stack a
                    # TextIOWrapper buffer on top of zip's deflate stream.
                    with zip_file.open(entry_name, 'w') as raw_entry:
                        for chunk in stream_comprehensive_project_data_json(
                            db,
                            project_id,
                            viewer=current_user,
                            method_answer=method_answer_sync(db, project),
                        ):
                            raw_entry.write(chunk.encode("utf-8"))

                    exported_count += 1

                except Exception as e:
                    logger.error(
                        "bulk-export-full: error exporting project %s: %s",
                        project_id,
                        e,
                        exc_info=True,
                    )
                    continue
    except BaseException:
        # If anything blows up mid-build, don't leak the tempfile.
        try:
            os.unlink(zip_path)
        except OSError:
            pass
        raise

    if exported_count == 0:
        try:
            os.unlink(zip_path)
        except OSError:
            pass
        raise HTTPException(status_code=404, detail="No projects could be exported")

    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask

    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=zip_filename,
        background=BackgroundTask(os.unlink, zip_path),
        headers={"Content-Disposition": f"attachment; filename={zip_filename}"},
    )
