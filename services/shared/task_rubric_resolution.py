"""Which Bewertungsbogen grades a task, and which sheet judges have none (sync).

One lookup for every reader that needs to know whether a task can be graded
with its grading sheet: the judge cells of the bulk run and the immediate
grading in the workers (``evaluation.cell_evaluator`` re-exports
:func:`resolve_grading_rubric` as ``_resolve_task_rubric``), and the shared
immediate dispatch (``immediate_eval_dispatch``), which holds a sheet judge
that would only produce an error row. Generic row lookup only: what a sheet
means, how it is checked and when it becomes active belong to the overlay
that writes ``task_rubrics``.

Selection (:func:`pick_grading_rubric`, the one rule for every reader):

- default: the task's single ``status='active'`` sheet (unique per task,
  ``ux_task_rubrics_one_active``);
- ``metric_parameters.rubric_selector.slot: 2``: the task's second active
  sheet (``status='second_active'``, unique per task,
  ``ux_task_rubrics_one_second_active``), for the second of two practice
  grades per submission; no fallback, a task without one has no sheet.
  ``slot: 1`` is the default path;
- ``metric_parameters.rubric_selector.graph_revisions``, a map
  ``{task_id: {"rubric_id": ..., "revision_id": ...}}``: that sheet of the
  task, whatever its status (an archived sheet still grades what it
  graded), when its current solution graph (``task_rubric_graphs``) is
  that immutable revision, so a pinned campaign or a replay grades with
  exactly the content it names, the sheet's own key included (a sheet
  that graded answers never changes its key in place: a key change clones
  it, so the sheet and revision a grading names keep its key, module doc
  of ``task_rubric_graphs``).
  The key a grading applies may be the exam's, which can change after it;
  a pin entry marked ``"replay": true`` is a replay of a grading and must
  carry its ``grade_scale_used`` (the ``details.grade_scale_used`` the
  grading recorded): it grades with that table instead
  (:func:`replay_grade_scale`), and a replay entry without a valid table
  pins nothing, so the grading fails as ``rubric_missing`` instead of
  grading with another key. An entry without the marker is a plain pinned
  campaign and grades with today's key. A sheet
  that does not carry the revision as its current graph grades nothing. A
  bare revision id instead of the object pins the one sheet of the task
  whose current graph it is; when several sheets carry it, the pin is
  ambiguous and grades nothing, it never guesses. On a project with
  ``rubric_review_required`` a rejected sheet never grades. A task the map
  does not name, or whose pin no sheet matches, has no sheet (its judge is
  held as ``rubric_missing``): a pinned grading never falls back to other
  content. The map wins over ``generator_model_id`` and ``slot``;
- ``metric_parameters.rubric_selector.generator_model_id``: that generator's
  newest non-archived sheet, the lever for crossed rubric-source x judge
  designs. It may be the task's second active sheet: the selector names
  the sheet by its generator, so it grades there as named. On a project with ``rubric_review_required`` a sheet a person
  confirmed (``review_state == 'confirmed'``) comes first there. The default
  path takes the active sheet as it is: while the flag is on, a sheet is
  activated only once confirmed (``task_rubric_service.activate_task_rubric``),
  but switching the flag on leaves a sheet that was already active in place,
  and it keeps grading.
- unchecked fallback: on a project with ``rubric_review_required`` the check
  must not keep an answer from its grade. When neither rule above finds a
  usable sheet (no active one, or none a person confirmed), the task's
  newest usable sheet nobody reviewed yet (``review_state`` None) grades
  instead (of the selector's generator on the selector path); a confirmed
  sheet still comes before it. The second active sheet never grades the
  default path, so the fallback leaves it out. A sheet a reviewer rejected (any other
  ``review_state``, e.g. ``unusable``) never grades through the fallback, so
  a task whose only sheets were rejected has no sheet: its judge is held
  and graders get ``rubric_missing``. The grade records the sheet it used
  (``details.rubric_id``), and a sheet edited in the check later is a new
  row, so such a grade shows up as resting on an older sheet instead of
  being re-graded silently. On the default path a project without the
  check keeps the strict rule: there a sheet that is not active was left
  inactive on purpose. The selector path, with or without the check, skips
  sheets without a scored step and takes the newest usable sheet of the
  generator.

Every reader that sizes or runs a sheet judge goes through
:func:`resolve_grading_rubric`, the cost estimate included, so estimate and
execution use the same sheet.

A sheet whose ``criteria`` carry no ``max_score`` cannot drive the
multi-dimension grading and counts as missing.

Sheet judges: the Bewertungsbogen judge (``llm_judge_rubric``) always grades
along the task's sheet; a config of a metric an extension registered as able
to read the sheet (``register_sheet_judge_metric``) does when its
``metric_parameters`` say ``use_task_rubric: true`` (an overlay judge that
can grade either along a per-task sheet or along a scheme of its own). No
other config is a sheet judge. Both kinds share every rule here: they are
held while the task has no usable sheet, and the waiting gradings start once
one becomes usable.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Set, Tuple

#: The metric that grades against the task's Bewertungsbogen.
RUBRIC_JUDGE_METRIC = "llm_judge_rubric"

#: ``metric_parameters`` key that makes any other config a sheet judge.
USE_TASK_RUBRIC_PARAM = "use_task_rubric"

#: Machine-readable reason of a grading that has no usable sheet: the code of
#: the worker's error row (``metrics[<metric>].error_code``), the reason of a
#: held immediate grading (``eval_metadata.billing_block.reason``) and of a
#: held config (``eval_metadata.held_configs[].reason``).
RUBRIC_MISSING = "rubric_missing"

#: ``status`` of a task's second active sheet (``task_rubric_service``).
STATUS_SECOND_ACTIVE = "second_active"

#: ``review_state`` of a sheet a person checked and confirmed. Same value as
#: ``task_rubric_service.REVIEW_STATE_CONFIRMED`` (that module is async-only
#: and imports more than the workers need).
REVIEW_STATE_CONFIRMED = "confirmed"

NO_RUBRIC_ERROR = (
    "No usable Bewertungsbogen for task {task_id}: this evaluation grades "
    "against a per-task rubric (status='active' in task_rubrics), and none "
    "was found. Generate and activate one, or set "
    "metric_parameters.rubric_selector."
)


class NoUsableRubricError(RuntimeError):
    """A sheet judge was asked to grade a task without a usable sheet.

    ``code`` is :data:`RUBRIC_MISSING`; the message stays the developer text
    of :data:`NO_RUBRIC_ERROR` (teachers read it in their own run
    diagnostics), while participant-facing readers show a text of their own
    for the code.
    """

    code = RUBRIC_MISSING

    def __init__(self, task_id: Any):
        super().__init__(NO_RUBRIC_ERROR.format(task_id=task_id))
        self.task_id = task_id


def _project_requires_review(db, task) -> bool:
    """``projects.rubric_review_required`` of the task's project."""
    return _project_id_requires_review(db, getattr(task, "project_id", None))


def _project_id_requires_review(db, project_id) -> bool:
    from project_models import Project

    if not project_id:
        return False
    value = db.query(Project.rubric_review_required).filter(Project.id == project_id).scalar()
    return value is True


def _has_scored_step(row) -> bool:
    criteria = getattr(row, "criteria", None)
    if not isinstance(criteria, dict):
        return False
    return any(isinstance(d, dict) and d.get("max_score") is not None for d in criteria.values())


def _is_confirmed(row) -> bool:
    return getattr(row, "review_state", None) == REVIEW_STATE_CONFIRMED


def _is_unreviewed(row) -> bool:
    return getattr(row, "review_state", None) is None


def _checked_or_unreviewed(newest):
    """The newest confirmed sheet of ``newest``, else its newest sheet nobody
    reviewed yet; a sheet a reviewer rejected never grades here."""
    return next((r for r in newest if _is_confirmed(r)), None) or next(
        (r for r in newest if _is_unreviewed(r)), None
    )


def _newest_first(rows) -> list:
    # created_at can be None on a row that was never flushed (tests); such a
    # row sorts as the oldest.
    return sorted(
        rows,
        key=lambda r: (
            getattr(r, "created_at", None) is not None,
            getattr(r, "created_at", None) or 0,
        ),
        reverse=True,
    )


def _pick_by_revision(rows, revision, rubric_id, review_required):
    found = [
        r
        for r in rows or ()
        if revision
        and getattr(r, "graph_revision_id", None) == revision
        and (rubric_id is None or getattr(r, "id", None) == rubric_id)
    ]
    if len(found) != 1 or not _has_scored_step(found[0]):
        return None
    row = found[0]
    if review_required and not (_is_confirmed(row) or _is_unreviewed(row)):
        return None
    return row


def pick_grading_rubric(
    rows: Iterable[Any],
    *,
    generator: Optional[str] = None,
    review_required: bool = False,
    slot: int = 1,
    revision: Optional[str] = None,
    rubric_id: Optional[str] = None,
    pinned: bool = False,
):
    """The sheet a sheet judge grades one task with, picked from ``rows``
    (that task's ``task_rubrics`` rows, any status), else None. Pure: the
    selection rule of the module doc. ``generator`` is the selector's
    ``generator_model_id``; ``review_required`` the project's
    ``rubric_review_required``; ``slot`` the selector's ``slot``.
    ``pinned`` says the selector carries a ``graph_revisions`` map, and
    ``revision`` and ``rubric_id`` are what it names for this task
    (revision None: nothing; rubric_id None: a bare revision id), matched
    against each row's ``graph_revision_id`` and ``id``."""
    if pinned:
        return _pick_by_revision(rows, revision, rubric_id, review_required)
    usable = [
        r for r in rows or () if getattr(r, "status", None) != "archived" and _has_scored_step(r)
    ]
    if generator:
        own = _newest_first(
            r for r in usable if getattr(r, "generator_model_id", None) == generator
        )
        if not review_required:
            return own[0] if own else None
        return _checked_or_unreviewed(own)
    if slot == 2:
        return next((r for r in usable if r.status == STATUS_SECOND_ACTIVE), None)
    active = next((r for r in usable if r.status == "active"), None)
    if active is not None:
        return active
    if not review_required:
        return None
    return _checked_or_unreviewed(
        _newest_first(r for r in usable if r.status != STATUS_SECOND_ACTIVE)
    )


def is_unchecked_fallback(row, *, review_required: bool) -> bool:
    """Whether ``row``, picked by :func:`pick_grading_rubric`, grades on a
    project that requires the check without anybody having reviewed it."""
    return bool(review_required) and row is not None and _is_unreviewed(row)


def _selector(metric_parameters) -> dict:
    selector = (metric_parameters or {}).get("rubric_selector") if isinstance(
        metric_parameters, dict
    ) else None
    return selector if isinstance(selector, dict) else {}


def _selector_generator(metric_parameters) -> Optional[str]:
    generator = _selector(metric_parameters).get("generator_model_id")
    return generator if generator else None


def selector_slot(metric_parameters) -> int:
    """The active slot the selector asks for: 2 for ``slot: 2``, else 1."""
    slot = _selector(metric_parameters).get("slot")
    return 2 if slot == 2 and not isinstance(slot, bool) else 1


def _pin(value) -> Optional[Tuple[Optional[str], str]]:
    if isinstance(value, str):
        return (None, value) if value else None
    if not isinstance(value, dict):
        return None
    rubric_id, revision = value.get("rubric_id"), value.get("revision_id")
    if not (isinstance(rubric_id, str) and rubric_id and isinstance(revision, str) and revision):
        return None
    if value.get("replay") is True:
        from rubric_structure import is_applied_grade_scale

        if not is_applied_grade_scale(value.get("grade_scale_used")):
            return None
    return rubric_id, revision


def selector_revisions(metric_parameters) -> Optional[dict]:
    """The selector's ``graph_revisions`` map as ``{task_id: (rubric_id,
    revision_id)}`` (rubric_id None for a bare revision id), else None. A
    map that is no object counts as an empty one, and a broken entry pins
    nothing, so a broken pin grades nothing instead of grading something
    else."""
    selector = _selector(metric_parameters)
    if "graph_revisions" not in selector:
        return None
    revisions = selector.get("graph_revisions")
    if not isinstance(revisions, dict):
        return {}
    pins = {str(t): _pin(v) for t, v in revisions.items()}
    return {t: pin for t, pin in pins.items() if pin is not None}


def replay_grade_scale(metric_parameters, task_id) -> Optional[dict]:
    """The key table a replay pin of ``task_id`` grades with: the
    ``grade_scale_used`` of a ``graph_revisions`` entry marked
    ``"replay": true`` (one without a valid table pins nothing, see
    :func:`selector_revisions`), else None."""
    revisions = selector_revisions(metric_parameters)
    if revisions is None or str(task_id) not in revisions:
        return None
    entry = _selector(metric_parameters)["graph_revisions"].get(str(task_id))
    if isinstance(entry, dict) and entry.get("replay") is True:
        return entry["grade_scale_used"]
    return None


def _strict_pick_found(rows, generator, slot=1) -> bool:
    """Whether the rule without the unchecked fallback finds a sheet, which
    then needs no review flag to be read."""
    if generator:
        return False
    if slot == 2:
        return True
    return any(getattr(r, "status", None) == "active" and _has_scored_step(r) for r in rows)


def resolve_grading_rubric(db, task, metric_parameters, *, review_required: Optional[bool] = None):
    """The ``task_rubrics`` row a sheet judge grades ``task`` with, else None
    (:func:`pick_grading_rubric` over the task's non-archived rows).

    ``review_required`` is the project's ``rubric_review_required`` when the
    caller already knows it; otherwise it is read when the answer depends on
    it (the selector path, and a task without a usable active sheet).
    """
    from project_models import TaskRubric

    revisions = selector_revisions(metric_parameters)
    if revisions is not None:
        pin = revisions.get(str(task.id))
        if pin is None:
            return None
        rubric_id, revision = pin
        rows = (
            db.query(TaskRubric)
            .filter(TaskRubric.task_id == task.id, TaskRubric.graph_revision_id == revision)
            .all()
        )
        if review_required is None:
            review_required = _project_requires_review(db, task)
        return pick_grading_rubric(
            rows,
            review_required=bool(review_required),
            pinned=True,
            revision=revision,
            rubric_id=rubric_id,
        )
    generator = _selector_generator(metric_parameters)
    slot = selector_slot(metric_parameters)
    query = db.query(TaskRubric).filter(
        TaskRubric.task_id == task.id, TaskRubric.status != "archived"
    )
    if generator:
        query = query.filter(TaskRubric.generator_model_id == generator)
    rows = query.all()
    if review_required is None and not _strict_pick_found(rows, generator, slot):
        review_required = _project_requires_review(db, task)
    return pick_grading_rubric(
        rows, generator=generator, review_required=bool(review_required), slot=slot
    )


_TASK_ID_CHUNK = 1000


def resolve_grading_rubric_ids(
    db, task_ids: Iterable[str], metric_parameters, *, review_required: Optional[bool] = None
) -> dict:
    """``{task_id: rubric_id}`` of the sheet :func:`resolve_grading_rubric`
    picks for each of ``task_ids`` (tasks of one project), in one query per
    chunk of task ids instead of one per task. Tasks without a usable sheet
    are left out."""
    from project_models import Task, TaskRubric

    wanted = [str(t) for t in task_ids or () if t]
    revisions = selector_revisions(metric_parameters)
    if revisions is not None:
        wanted = [t for t in wanted if revisions.get(t)]
    if not wanted:
        return {}
    generator = _selector_generator(metric_parameters)
    slot = selector_slot(metric_parameters)
    if review_required is None:
        project_id = db.query(Task.project_id).filter(Task.id == wanted[0]).scalar()
        review_required = _project_id_requires_review(db, project_id)

    query = db.query(TaskRubric)
    if revisions is None:
        query = query.filter(TaskRubric.status != "archived")
        if generator:
            query = query.filter(TaskRubric.generator_model_id == generator)
    else:
        query = query.filter(TaskRubric.graph_revision_id.isnot(None))

    by_task: dict = {}
    for i in range(0, len(wanted), _TASK_ID_CHUNK):
        for row in query.filter(TaskRubric.task_id.in_(wanted[i : i + _TASK_ID_CHUNK])).all():
            by_task.setdefault(str(row.task_id), []).append(row)

    picked: dict = {}
    for task_id, rows in by_task.items():
        if revisions is not None:
            rubric_id, revision = revisions[task_id]
            row = pick_grading_rubric(
                rows,
                review_required=bool(review_required),
                pinned=True,
                revision=revision,
                rubric_id=rubric_id,
            )
        else:
            row = pick_grading_rubric(
                rows, generator=generator, review_required=bool(review_required), slot=slot
            )
        if row is not None:
            picked[task_id] = row.id
    return picked


#: Metrics whose judge reads the task's sheet when a config sets
#: ``use_task_rubric: true``. The package that ships such a judge registers it
#: at import time, in the api and the workers process; the platform names
#: none (``llm_judge_rubric`` is a sheet judge on its own).
_SHEET_JUDGE_METRICS: Set[str] = set()


def register_sheet_judge_metric(metric: str) -> None:
    """Declare that ``metric`` can grade along the task's sheet. Registering
    twice is a no-op (reload-safe in dev)."""
    _SHEET_JUDGE_METRICS.add(metric)


def unregister_sheet_judge_metric(metric: str) -> None:
    _SHEET_JUDGE_METRICS.discard(metric)


def metric_reads_task_sheet(metric: Optional[str]) -> bool:
    """Whether ``metric`` is registered as able to grade along the sheet."""
    return bool(metric) and metric in _SHEET_JUDGE_METRICS


def is_rubric_judge(config) -> bool:
    """Whether ``config`` grades along the task's sheet (a sheet judge, see
    the module doc)."""
    if not isinstance(config, dict):
        return False
    metric = config.get("metric")
    if metric == RUBRIC_JUDGE_METRIC:
        return True
    params = config.get("metric_parameters")
    return (
        isinstance(metric, str)
        and metric_reads_task_sheet(metric)
        and isinstance(params, dict)
        and params.get(USE_TASK_RUBRIC_PARAM) is True
    )


def split_held_rubric_judges(
    db, task, configs: Iterable[dict], *, review_required: Optional[bool] = None
) -> Tuple[List[dict], List[dict]]:
    """``(kept, held)``: the configs that can run on ``task`` now, and the
    sheet judges that have no usable sheet for it.

    Order is preserved in both lists. Configs of any other metric are always
    kept. Each sheet judge costs one lookup (configs differ only in their
    selector), so callers pass the configs of one grading, not of a project.
    """
    kept: List[dict] = []
    held: List[dict] = []
    for config in configs or []:
        if is_rubric_judge(config) and (
            resolve_grading_rubric(
                db,
                task,
                config.get("metric_parameters"),
                review_required=review_required,
            )
            is None
        ):
            held.append(config)
        else:
            kept.append(config)
    return kept, held


__all__ = [
    "NO_RUBRIC_ERROR",
    "NoUsableRubricError",
    "REVIEW_STATE_CONFIRMED",
    "RUBRIC_JUDGE_METRIC",
    "RUBRIC_MISSING",
    "STATUS_SECOND_ACTIVE",
    "USE_TASK_RUBRIC_PARAM",
    "is_rubric_judge",
    "is_unchecked_fallback",
    "metric_reads_task_sheet",
    "pick_grading_rubric",
    "register_sheet_judge_metric",
    "resolve_grading_rubric",
    "resolve_grading_rubric_ids",
    "replay_grade_scale",
    "selector_revisions",
    "selector_slot",
    "split_held_rubric_judges",
    "unregister_sheet_judge_metric",
]
