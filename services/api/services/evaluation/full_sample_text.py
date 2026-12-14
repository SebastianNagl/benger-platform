"""The full answer and reference of a stored evaluation row.

Until this change the evaluation worker stored a row's ``prediction`` and
``ground_truth`` cut to their first 1,000 characters
(``str(value)[:1000]``) while the score was computed on the full text, so a
long answer looked cut off next to its score. New rows keep the full text;
for the rows written before, :func:`restore_full_texts` reads the text again
from where the worker took it: the prediction from the graded generation
(the field the row's ``field_name`` names in its parsed answer, else the raw
``response_content``) or the graded annotation, and the reference from the
task data (the row's reference field, then the config's other reference
fields). A source value replaces the stored copy only when it starts with
it, so a generation or task edited since the grading never shows a text
that was not graded; otherwise the stored copy stays.

Only string values of exactly :data:`STORED_CUT_LENGTH` characters can be
cut copies (structured answers were stored as dicts and never cut).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from annotation_utils import extract_field_value
from metric_filters import task_data_value
from models import Generation
from project_models import Annotation, Task

# The length the worker cut stored texts to before it kept them whole.
STORED_CUT_LENGTH = 1000


def _maybe_cut(value: Any) -> bool:
    return isinstance(value, str) and len(value) == STORED_CUT_LENGTH


def _field_parts(field_name: Optional[str]) -> Tuple[str, str]:
    """``(prediction field, reference field)`` of a ``config|pred|ref`` key."""
    parts = (field_name or "").split("|")
    if len(parts) == 3:
        return parts[1], parts[2]
    return "", ""


def _completion(stored: str, candidates: Iterable[Any]) -> Optional[str]:
    """The first candidate whose text continues ``stored``."""
    for candidate in candidates:
        if candidate is None or candidate == "":
            continue
        text = str(candidate)
        if len(text) > len(stored) and text.startswith(stored):
            return text
    return None


def _prediction_candidates(row, generation, annotation) -> List[Any]:
    pred_field, _ = _field_parts(row.field_name)
    if generation is not None:
        base = pred_field[6:] if pred_field.startswith("model:") else pred_field
        out: List[Any] = []
        if base and base != "__all_model__":
            out.append(extract_field_value(generation.parsed_annotation or [], base))
        out.append(generation.response_content)
        return out
    if annotation is not None:
        base = pred_field[6:] if pred_field.startswith("human:") else pred_field
        if base and base != "__all_human__":
            return [extract_field_value(annotation.result or [], base)]
    return []


def _reference_candidates(row, task, configs_by_id) -> List[Any]:
    if task is None:
        return []
    _, ref_field = _field_parts(row.field_name)
    refs = [ref_field] if ref_field else []
    config = configs_by_id.get(row.evaluation_config_id or "") or {}
    refs += [r for r in config.get("reference_fields") or [] if isinstance(r, str) and r]
    return [task_data_value(task.data, ref) for ref in dict.fromkeys(refs)]


async def restore_full_texts(
    db: AsyncSession,
    rows: Iterable[Any],
    configs_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, str]]:
    """``{row id: {"prediction"?: full text, "ground_truth"?: full text}}``
    for the rows whose stored copy is a cut of a longer source text."""
    configs_by_id = configs_by_id or {}
    cut = [r for r in rows if _maybe_cut(r.prediction) or _maybe_cut(r.ground_truth)]
    if not cut:
        return {}

    generation_ids = {r.generation_id for r in cut if r.generation_id and _maybe_cut(r.prediction)}
    annotation_ids = {
        r.annotation_id
        for r in cut
        if not r.generation_id and getattr(r, "annotation_id", None) and _maybe_cut(r.prediction)
    }
    task_ids = {r.task_id for r in cut if r.task_id and _maybe_cut(r.ground_truth)}

    generations = (
        {
            g.id: g
            for g in (
                await db.execute(select(Generation).where(Generation.id.in_(generation_ids)))
            ).scalars()
        }
        if generation_ids
        else {}
    )
    annotations = (
        {
            a.id: a
            for a in (
                await db.execute(select(Annotation).where(Annotation.id.in_(annotation_ids)))
            ).scalars()
        }
        if annotation_ids
        else {}
    )
    tasks = (
        {
            t.id: t
            for t in (await db.execute(select(Task).where(Task.id.in_(task_ids)))).scalars()
        }
        if task_ids
        else {}
    )

    out: Dict[str, Dict[str, str]] = {}
    for row in cut:
        full: Dict[str, str] = {}
        if _maybe_cut(row.prediction):
            text = _completion(
                row.prediction,
                _prediction_candidates(
                    row,
                    generations.get(row.generation_id),
                    annotations.get(getattr(row, "annotation_id", None)),
                ),
            )
            if text is not None:
                full["prediction"] = text
        if _maybe_cut(row.ground_truth):
            text = _completion(
                row.ground_truth,
                _reference_candidates(row, tasks.get(row.task_id), configs_by_id),
            )
            if text is not None:
                full["ground_truth"] = text
        if full:
            out[str(row.id)] = full
    return out
