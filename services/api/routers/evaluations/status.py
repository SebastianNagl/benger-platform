"""
Evaluation status and SSE streaming endpoints.
"""

import json
import logging
from typing import List, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse, ServerSentEvent

from auth_module import User, require_user
from database import get_async_db, get_db, release_db_sessions
from evaluation_run_models import without_moverscore_corpora
from models import EvaluationRun as DBEvaluationRun
from models import EvaluationType as DBEvaluationType
from routers.evaluations.helpers import (
    EvaluationResult,
    EvaluationStatus,
    EvaluationTypeResponse,
    get_evaluation_types_for_task_type,
    run_cells_completed,
    run_progress,
)
from services import server_shutdown
from services.project_access import (
    check_project_accessible,
    check_project_accessible_async,
    get_accessible_project_ids,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/evaluation/status/{evaluation_id}", response_model=EvaluationStatus)
async def get_evaluation_status(
    evaluation_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get the status of a specific evaluation.
    """
    result = await db.execute(
        select(DBEvaluationRun).where(DBEvaluationRun.id == evaluation_id)
    )
    evaluation = result.scalar_one_or_none()

    if not evaluation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evaluation '{evaluation_id}' not found",
        )

    # Check project access
    if not await check_project_accessible_async(db, current_user, evaluation.project_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this evaluation's project",
        )

    return EvaluationStatus(
        id=evaluation.id,
        status=evaluation.status,
        message=evaluation.error_message or "Evaluation status",
        progress=run_progress(
            evaluation, await run_cells_completed(db, evaluation)
        ),
    )


@router.get("/stream/{evaluation_id}")
async def stream_evaluation_status(
    evaluation_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Stream evaluation status updates via Server-Sent Events.

    Provides real-time status updates for an evaluation, including:
    - status: pending, running, completed, failed
    - samples_evaluated: number of samples processed
    - error_message: any error that occurred

    Events:
    - 'status': Sent when status changes
    - 'done': Sent when evaluation completes or fails, then stream closes
    - 'error': Sent if there's an error fetching status

    Authentication:
    - Uses cookie-based authentication (withCredentials: true from EventSource)

    Session lifecycle: the request's ``AsyncSession`` (the one
    ``require_user`` used) is released after the access check and after each
    poll, so no connection is held across `await`. Holding it for the SSE
    lifetime would leave the connection IDLE IN TRANSACTION between polls
    and drain the pool — see 2026-05-18 postmortem.
    """
    evaluation = (
        await db.execute(select(DBEvaluationRun).where(DBEvaluationRun.id == evaluation_id))
    ).scalar_one_or_none()
    if evaluation and not await check_project_accessible_async(
        db, current_user, evaluation.project_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this evaluation's project",
        )
    await release_db_sessions(db)

    logger.info(f"SSE stream started for evaluation {evaluation_id} by user {current_user.id}")

    async def _snapshot() -> Optional[dict]:
        """The current status dict (or None if the evaluation has been
        deleted); the session is released again before returning."""
        try:
            ev = (
                await db.execute(
                    select(DBEvaluationRun).where(DBEvaluationRun.id == evaluation_id)
                )
            ).scalar_one_or_none()
            if not ev:
                return None
            return {
                "status": ev.status,
                "samples_evaluated": ev.samples_evaluated or 0,
                "error_message": ev.error_message,
            }
        finally:
            await release_db_sessions(db)

    # Set by sse-starlette when the server shuts down; the generator then has
    # shutdown_grace_period seconds to send its retry hint and return before
    # it is cancelled.
    shutdown = anyio.Event()

    async def event_generator():
        last_status = None
        last_samples = None
        max_iterations = 600  # Maximum 10 minutes of streaming (600 x 1 second)
        iteration = 0

        while iteration < max_iterations:
            iteration += 1

            # The pod is being replaced: tell the browser to reconnect (to a
            # live pod) and end the stream instead of holding the pod open.
            if shutdown.is_set() or server_shutdown.is_shutting_down():
                yield ServerSentEvent(
                    retry=server_shutdown.RETRY_MS, comment="server restarting, reconnect"
                )
                break

            try:
                snapshot = await _snapshot()
                if snapshot is None:
                    yield {"event": "error", "data": json.dumps({"error": "Evaluation not found"})}
                    break

                current_status = snapshot["status"]
                current_samples = snapshot["samples_evaluated"]

                if current_status != last_status or current_samples != last_samples:
                    yield {"event": "status", "data": json.dumps(snapshot)}
                    last_status = current_status
                    last_samples = current_samples

                # 'cancelled' is terminal too — without it the stream kept
                # polling a cancelled run until the 10-minute cap (#198).
                # 'paused' deliberately keeps streaming: the run may resume
                # within the stream's lifetime and the status events let the
                # UI reflect the pause live.
                if current_status in ["completed", "failed", "cancelled"]:
                    yield {"event": "done", "data": json.dumps(snapshot)}
                    break

                with anyio.move_on_after(1):
                    await shutdown.wait()

            except Exception as e:
                logger.error(f"Error streaming evaluation status: {str(e)}")
                yield {"event": "error", "data": json.dumps({"error": str(e)})}
                break

    return EventSourceResponse(
        event_generator(), shutdown_event=shutdown, shutdown_grace_period=2
    )


def _metrics_as_dict(metrics) -> dict:
    """``EvaluationRun.metrics`` as the dict ``EvaluationResult`` declares.

    Runs from before the per-metric result rows (dev rows of 2026-08-25) store
    the list of metric names they were asked for, ``["bertscore",
    "moverscore"]``, with no scores: one such row made the whole list answer
    500. A list becomes those names without values, anything else not a dict
    an empty dict.
    """
    if isinstance(metrics, dict):
        return metrics
    if isinstance(metrics, list):
        return {str(name): None for name in metrics if isinstance(name, str)}
    return {}


@router.get("/", response_model=List[EvaluationResult])
def get_evaluations(
    request: Request,
    project_id: Optional[str] = None,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Get the evaluation runs of the projects the user may reach through any of
    their organizations (superadmin: everything), newest first. ``project_id``
    narrows the list to that one project (403 when the user cannot reach it).
    """
    query = db.query(DBEvaluationRun).order_by(DBEvaluationRun.created_at.desc())

    if project_id is not None:
        if not check_project_accessible(db, current_user, project_id):
            raise HTTPException(status_code=403, detail="Access denied")
        query = query.filter(DBEvaluationRun.project_id == project_id)
    else:
        accessible_ids = get_accessible_project_ids(
            db, current_user, include_all_private=True
        )
        if accessible_ids is not None:
            if not accessible_ids:
                return []
            query = query.filter(DBEvaluationRun.project_id.in_(accessible_ids))

    return [
        EvaluationResult(
            id=run.id,
            project_id=run.project_id,
            model_id=run.model_id,
            metrics=_metrics_as_dict(run.metrics),
            created_at=run.created_at,
            status=run.status,
            metadata=without_moverscore_corpora(run.eval_metadata),
            samples_evaluated=run.samples_evaluated,
        )
        for run in query.all()
    ]


@router.get("/evaluation-types", response_model=List[EvaluationTypeResponse])
def get_evaluation_types(
    task_type_id: Optional[str] = None,
    category: Optional[str] = None,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Get all available evaluation types from the database.
    Optionally filter by task type or category.
    """
    try:
        query = db.query(DBEvaluationType).filter(DBEvaluationType.is_active.is_(True))

        # Filter by task type if specified
        if task_type_id:
            # Use database-agnostic filtering
            task_type_evaluation_types = get_evaluation_types_for_task_type(db, task_type_id)
            task_type_ids = [et.id for et in task_type_evaluation_types]
            query = query.filter(DBEvaluationType.id.in_(task_type_ids))

        # Filter by category if specified
        if category:
            query = query.filter(DBEvaluationType.category == category)

        evaluation_types = query.all()

        result = []
        for eval_type in evaluation_types:
            result.append(
                EvaluationTypeResponse(
                    id=eval_type.id,
                    name=eval_type.name,
                    description=eval_type.description,
                    category=eval_type.category,
                    higher_is_better=eval_type.higher_is_better,
                    value_range=eval_type.value_range,
                    applicable_project_types=eval_type.applicable_project_types,
                    is_active=eval_type.is_active,
                )
            )

        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error retrieving evaluation types: {str(e)}",
        )


@router.get(
    "/evaluation-types/{evaluation_type_id}",
    response_model=EvaluationTypeResponse,
)
async def get_evaluation_type(
    evaluation_type_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get a specific evaluation type by ID
    """
    try:
        result = await db.execute(
            select(DBEvaluationType).where(
                DBEvaluationType.id == evaluation_type_id,
                DBEvaluationType.is_active.is_(True),
            )
        )
        eval_type = result.scalar_one_or_none()

        if not eval_type:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Evaluation type '{evaluation_type_id}' not found",
            )

        return EvaluationTypeResponse(
            id=eval_type.id,
            name=eval_type.name,
            description=eval_type.description,
            category=eval_type.category,
            higher_is_better=eval_type.higher_is_better,
            value_range=eval_type.value_range,
            applicable_project_types=eval_type.applicable_project_types,
            is_active=eval_type.is_active,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error retrieving evaluation type: {str(e)}",
        )


@router.get("/supported-metrics")
async def get_supported_metrics(
    current_user: User = Depends(require_user),
):
    """
    Get all supported evaluation metrics.
    Returns a comprehensive list of all available automated and human evaluation metrics.
    """
    from services.evaluation.config import AnswerType, get_metrics_for_answer_type

    # Get all unique metrics across all answer types (core + extended)
    all_metrics = set()
    for answer_type in AnswerType:
        metrics = get_metrics_for_answer_type(answer_type)
        all_metrics.update(metrics)

    # Sort and return
    sorted_metrics = sorted(list(all_metrics))

    return {
        "supported_metrics": sorted_metrics,
        "metrics": sorted_metrics,  # Alias for compatibility
        "count": len(sorted_metrics),
    }
