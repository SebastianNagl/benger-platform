"""Short summaries of a task's grading sheets (Bewertungsbögen), read only.

A task can carry several sheets: the active one, which the platform mirrors
into ``task.data["bewertungsbogen"]`` as a prompt variable
(``rubric_structure.mirror_rubric_into_task_data``), and candidates, for
example the sheet of a grading method that grades on its own generator's
sheet without replacing the active one. Lists that show a task's data
(the project data table, the flat CSV/TSV export) show every sheet that is
not archived from here, so a candidate is never missing there.

Each summary names the sheet's role (``status``: ``active``,
``second_active`` (the task's second active sheet) or ``candidate``), its check state (``review_state``: ``None`` while unchecked,
``confirmed``, ``unusable``), how it was made (``source``) and the display
name of the model that generated it (``generator_model_name``, ``None`` when
the model has no catalog row). Active first, then the second active sheet,
then the newest candidate.
Sheets are solution content: callers return them only to readers of every
task's content (``can_read_all_task_content``).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

ARCHIVED = "archived"
#: The order of the roles in a task's list of sheets.
_ROLE_ORDER = {"active": 0, "second_active": 1}


def _get(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    return getattr(row, key, None)


def _created(row: Any) -> str:
    created = _get(row, "created_at")
    return created.isoformat() if hasattr(created, "isoformat") else str(created or "")


def summaries(rows: Iterable[Any], names: Optional[Mapping[str, str]] = None) -> List[dict]:
    """The summaries of ``rows`` (``TaskRubric`` rows or their export dicts)
    that are not archived, active first, then the second active one, then
    newest first. ``names`` maps
    model ids to display names (:func:`model_names_sync` /
    :func:`model_names_async`)."""
    names = names or {}
    kept = sorted(
        (row for row in rows if _get(row, "status") != ARCHIVED), key=_created, reverse=True
    )
    kept.sort(key=lambda row: _ROLE_ORDER.get(_get(row, "status"), len(_ROLE_ORDER)))
    return [
        {
            "id": _get(row, "id"),
            "title": _get(row, "title"),
            "status": _get(row, "status"),
            "review_state": _get(row, "review_state"),
            "source": _get(row, "source"),
            "generator_model_id": _get(row, "generator_model_id"),
            "generator_model_name": names.get(_get(row, "generator_model_id") or ""),
            "total_points": _get(row, "total_points"),
        }
        for row in kept
    ]


def _wanted(model_ids: Iterable[Optional[str]]) -> List[str]:
    return sorted({str(model_id) for model_id in model_ids if model_id})


def model_names_sync(db: Session, model_ids: Iterable[Optional[str]]) -> Dict[str, str]:
    """``{model id: display name}`` of the given ids that have a catalog row
    (official and custom models alike)."""
    from models import LLMModel

    wanted = _wanted(model_ids)
    if not wanted:
        return {}
    rows = db.execute(select(LLMModel.id, LLMModel.name).where(LLMModel.id.in_(wanted))).all()
    return {model_id: name for model_id, name in rows if name}


async def model_names_async(
    db: AsyncSession, model_ids: Iterable[Optional[str]]
) -> Dict[str, str]:
    """Async twin of :func:`model_names_sync`."""
    from models import LLMModel

    wanted = _wanted(model_ids)
    if not wanted:
        return {}
    rows = (
        await db.execute(select(LLMModel.id, LLMModel.name).where(LLMModel.id.in_(wanted)))
    ).all()
    return {model_id: name for model_id, name in rows if name}


async def task_rubric_summaries_async(
    db: AsyncSession, task_ids: Iterable[str]
) -> Dict[str, List[dict]]:
    """``{task id: summaries}`` for ``task_ids`` (two queries). Tasks without
    a sheet that is not archived are absent."""
    from project_models import TaskRubric

    ids = list({str(task_id) for task_id in task_ids if task_id})
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(TaskRubric).where(
                TaskRubric.task_id.in_(ids), TaskRubric.status != ARCHIVED
            )
        )
    ).scalars().all()
    names = await model_names_async(db, (row.generator_model_id for row in rows))
    by_task: Dict[str, List[Any]] = {}
    for row in rows:
        by_task.setdefault(row.task_id, []).append(row)
    return {task_id: summaries(task_rows, names) for task_id, task_rows in by_task.items()}
