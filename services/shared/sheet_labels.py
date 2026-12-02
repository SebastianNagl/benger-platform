"""Which grading sheet (Bewertungsbogen) a result rests on.

A sheet-graded row (an ``llm_judge_rubric`` judge, a human ``korrektur_custom``
grade) records the sheet it was scored on as ``details.rubric_id`` (or the flat
sibling ``<metric>_details.rubric_id``). Sheets are per task, so the ids of two
results of the same method differ from task to task; what tells two methods'
sheets apart is the sheet's generator (``task_rubrics.generator_model_id``, or
the sheet's ``source`` when a person wrote or uploaded it). Two results rest on
"the same sheet" for a comparison when they were graded along sheets of the
same generator.

With two sheet-grading methods in one project (for example two judge models
that each generate their own sheet), the human grade and the AI result can
rest on different sheets, and a comparison between them (a correlation, a
mean next to a mean) says less than it looks like. The statistics endpoint and
the report snapshot name the sheet of every result and flag such a comparison
with the helpers here.

Open-core boundary: the label is read from the platform's own ``task_rubrics``
and ``llm_models`` tables; nothing here imports the extended edition. A sheet
whose generator has no catalog name is shown by its generator id (or, for a
sheet a person wrote, by its source), never hidden.

Sync and async code share it: the SQL expressions are SQLAlchemy core and the
rest is plain Python.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

RUBRIC_ID_KEY = "rubric_id"

#: Metric families that can carry a sheet stamp: the LLM judges and the human
#: grading methods. A deterministic metric (accuracy, bleu, ...) never does,
#: so its rows are not asked for a sheet.
_SHEET_METRIC_PREFIXES = ("llm_judge_", "korrektur_")


def may_carry_sheet(metric: Any) -> bool:
    return isinstance(metric, str) and metric.startswith(_SHEET_METRIC_PREFIXES)


def sheet_key(generator_model_id: Optional[str], source: Optional[str]) -> str:
    """The identity of a sheet kind: its generator, else where it came from."""
    if generator_model_id:
        return str(generator_model_id)
    return f"source:{source or 'unknown'}"


def private_sheet_key(key: str) -> str:
    """A stand-in key for a generator the reader may not see: distinct
    generators stay distinct, the model id does not leave the server."""
    return "private:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def sheet_ref(
    key: str,
    n: int,
    *,
    label: Optional[str] = None,
    generator_model_id: Optional[str] = None,
    source: Optional[str] = None,
) -> Dict[str, Any]:
    """One sheet kind in a response: ``key`` (identity), the generator model
    id and name when it is one, the source when a person wrote it, and the
    number of results that rest on it."""
    return {
        "key": key,
        "generator_model_id": generator_model_id,
        "source": source,
        "label": label,
        "n": int(n),
    }


def is_cross_sheet(keys_a: Iterable[str], keys_b: Iterable[str]) -> Optional[bool]:
    """Whether two groups of results rest on different sheets.

    ``None`` when either side records no sheet (a deterministic metric, or
    rows from before sheets were stamped): there is nothing to compare."""
    a: Set[str] = set(keys_a)
    b: Set[str] = set(keys_b)
    if not a or not b:
        return None
    return a != b


def sheet_key_expression(metric: str):
    """SQLAlchemy expression over ``TaskEvaluation``: the sheet key of the row's
    ``metric`` result (generator id, else ``source:<source>``), NULL when the
    row records no sheet or the sheet no longer exists."""
    from sqlalchemy import func, select
    from sqlalchemy.sql import literal

    from models import TaskEvaluation
    from project_models import TaskRubric

    nested = TaskEvaluation.metrics[metric]["details"][RUBRIC_ID_KEY].astext
    flat = TaskEvaluation.metrics[f"{metric}_details"][RUBRIC_ID_KEY].astext
    rubric_id = func.coalesce(nested, flat)
    return (
        select(
            func.coalesce(
                TaskRubric.generator_model_id,
                literal("source:") + func.coalesce(TaskRubric.source, literal("unknown")),
            )
        )
        .where(TaskRubric.id == rubric_id)
        .scalar_subquery()
    )


def merge_counts(into: Dict[str, int], key: Optional[str], n: int = 1) -> None:
    if key:
        into[key] = into.get(key, 0) + n


def sheet_refs(
    counts: Mapping[str, int],
    names: Mapping[str, str],
    *,
    hidden: Iterable[str] = (),
) -> List[Dict[str, Any]]:
    """``counts`` (sheet key -> results) as sorted sheet refs.

    ``names`` maps a generator model id to its catalog name. A key in
    ``hidden`` (a generator the reader may not see) is replaced by a
    stand-in key and carries no name or id."""
    hidden_keys = set(hidden)
    refs: List[Dict[str, Any]] = []
    for key, n in counts.items():
        if key in hidden_keys:
            refs.append(sheet_ref(private_sheet_key(key), n))
            continue
        if key.startswith("source:"):
            refs.append(sheet_ref(key, n, source=key[len("source:"):]))
        else:
            refs.append(sheet_ref(key, n, label=names.get(key), generator_model_id=key))
    refs.sort(key=lambda r: (-r["n"], r["key"]))
    return refs
