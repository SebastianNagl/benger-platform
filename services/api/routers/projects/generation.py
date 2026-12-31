"""LLM generation endpoints for projects."""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.authorization import auth_service
from auth_module import require_user
from auth_module.models import User as AuthUser
from database import get_async_db
from models import ResponseGeneration as DBResponseGeneration
from feature_flags.deps import flag_on
from feature_flags.registry import VARIANT_EXPERIMENTS
from generation_fidelity import max_runs_per_task
from project_models import Project
from services.project_access import check_project_accessible_async

router = APIRouter()


@router.get("/{project_id}/generation-config", response_model=dict)
async def get_generation_config(
    project_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: AuthUser = Depends(require_user),
):
    """Get generation configuration for a project"""
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Check view permissions
    from app.core.authorization import Permission

    if not await auth_service.check_project_access_async(
        current_user, project, Permission.PROJECT_VIEW, db,
    ):
        raise HTTPException(
            status_code=403,
            detail="You don't have permission to view this project's generation config",
        )

    # Return config with available options. The models a project can use
    # come from the catalog (GET /api/llm_models/public/models), not from
    # here: a list in this response went stale with the first retirement.
    if not project.generation_config:
        return {
            "available_options": {
                "presentation_modes": ["label_config", "template", "raw_json", "auto"],
            },
        }

    return {
        "available_options": {
            "presentation_modes": ["label_config", "template", "raw_json", "auto"],
        },
        "selected_configuration": project.generation_config.get("selected_configuration"),
    }


@router.put("/{project_id}/generation-config", response_model=dict)
async def update_generation_config(
    project_id: str,
    config: Dict[str, Any],
    db: AsyncSession = Depends(get_async_db),
    current_user: AuthUser = Depends(require_user),
):
    """Update the generation configuration of a project.

    Deep-merges into the stored document like ``PATCH /projects/{id}`` and
    the evaluation-config PUT (``utils.json_merge``: nested dicts merge,
    lists replace, an explicit null deletes a key), so a body that names
    only ``selected_configuration`` keeps the prompt structures.

    The project row is loaded FOR UPDATE: the merge is a read-merge-write in
    Python, so without the lock a concurrent ``PATCH /projects/{id}`` that
    commits between this read and the commit below would lose its keys
    (issue #291)."""
    result = await db.execute(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Check permissions
    from app.core.authorization import Permission

    if not await auth_service.check_project_access_async(
        current_user, project, Permission.PROJECT_EDIT, db,
    ):
        raise HTTPException(
            status_code=403, detail="You don't have permission to edit this project"
        )

    # Validate runs_per_task — bounded so a fat-finger entry can't queue
    # thousands of trial jobs by accident.
    if "runs_per_task" in config:
        # Above 25 only with variant_experiments (core 2.75).
        runs_cap = max_runs_per_task(await flag_on(db, current_user, VARIANT_EXPERIMENTS))
        runs_per_task = config["runs_per_task"]
        if (
            not isinstance(runs_per_task, int)
            or isinstance(runs_per_task, bool)
            or runs_per_task < 1
            or runs_per_task > runs_cap
        ):
            raise HTTPException(
                status_code=422,
                detail=f"runs_per_task must be an integer between 1 and {runs_cap}",
            )

    from utils.json_merge import deep_merge_dicts

    merged = deep_merge_dicts(project.generation_config or {}, config)
    project.generation_config = merged
    flag_modified(project, "generation_config")
    await db.commit()

    return {"message": "Generation configuration updated successfully", "config": merged}


@router.delete("/{project_id}/generation-config", status_code=204)
async def clear_generation_config(
    project_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: AuthUser = Depends(require_user),
):
    """Clear generation configuration for a project.

    FOR UPDATE like the PUT, so the clear is ordered against a concurrent
    config writer instead of interleaving with its read-merge-write."""
    result = await db.execute(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Check permissions
    from app.core.authorization import Permission

    if not await auth_service.check_project_access_async(
        current_user, project, Permission.PROJECT_EDIT, db,
    ):
        raise HTTPException(
            status_code=403, detail="You don't have permission to edit this project"
        )

    project.generation_config = None
    flag_modified(project, "generation_config")
    await db.commit()
    return Response(status_code=204)


@router.get("/{project_id}/generation-status", response_model=dict)
async def get_project_generation_status(
    project_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: AuthUser = Depends(require_user),
):
    """Get all generations for a project"""
    # Check project exists
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Check access
    if not await check_project_accessible_async(db, current_user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")

    gen_result = await db.execute(
        select(DBResponseGeneration)
        .where(DBResponseGeneration.project_id == project_id)
        .order_by(DBResponseGeneration.started_at.desc())
    )
    generations = gen_result.scalars().all()

    if not generations:
        return {"generations": [], "is_running": False, "latest_status": None}

    is_running = any(g.status in ["pending", "running"] for g in generations)

    return {
        "generations": [
            {
                "id": g.id,
                "model_id": g.model_id,
                "status": g.status,
                "started_at": g.started_at.isoformat() if g.started_at else None,
                "completed_at": g.completed_at.isoformat() if g.completed_at else None,
                "error_message": g.error_message,
            }
            for g in generations
        ],
        "is_running": is_running,
        "latest_status": generations[0].status if generations else None,
    }
