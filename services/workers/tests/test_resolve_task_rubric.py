"""``_resolve_task_rubric`` — Bewertungsbogen row selection for judge cells.

Selection semantics under test (they guard the study design): the default
is the task's single ``status='active'`` rubric; a
``metric_parameters.rubric_selector.generator_model_id`` overrides to that
generator's NEWEST non-archived candidate (the crossed rubric-source ×
judge lever, RQ4); rows whose criteria carry no ``max_score`` anywhere are
unusable for multi-dim grading and resolve to None.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from evaluation.cell_evaluator import _resolve_task_rubric

TASK = SimpleNamespace(id="task-1", project_id=None)

GOOD_CRITERIA = {"s01_x": {"name": "X", "rubric": "r", "max_score": 100}}
SCORELESS_CRITERIA = {"s01_x": {"name": "X", "rubric": "r"}}
T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _db_returning(*rows, via_selector):
    """Mock the sync query chain of ``resolve_grading_rubric``: the task's
    non-archived rows, narrowed to one generator on the selector path, read
    with ``.all()``; the pick among them happens in Python."""
    db = MagicMock()
    q = db.query.return_value.filter.return_value
    if via_selector:
        q.filter.return_value.all.return_value = list(rows)
    else:
        q.all.return_value = list(rows)
    return db


def _row(criteria=GOOD_CRITERIA, status="active", **kw):
    return SimpleNamespace(criteria=criteria, status=status, **kw)


def test_default_resolves_active_rubric():
    row = _row()
    db = _db_returning(_row(status="candidate"), row, via_selector=False)
    assert _resolve_task_rubric(db, TASK, {}) is row


def test_none_metric_parameters_treated_as_default():
    row = _row()
    db = _db_returning(row, via_selector=False)
    assert _resolve_task_rubric(db, TASK, None) is row


def test_generator_selector_takes_its_newest_sheet():
    older = _row(status="candidate", generator_model_id="gpt-5.4", created_at=T0)
    newest = _row(
        status="candidate", generator_model_id="gpt-5.4", created_at=T0 + timedelta(days=1)
    )
    db = _db_returning(older, newest, via_selector=True)
    result = _resolve_task_rubric(
        db, TASK, {"rubric_selector": {"generator_model_id": "gpt-5.4"}}
    )
    assert result is newest
    # The selector narrowed the query to that generator.
    assert db.query.return_value.filter.return_value.filter.called


def test_no_active_rubric_resolves_none():
    db = _db_returning(via_selector=False)
    assert _resolve_task_rubric(db, TASK, {}) is None


def test_non_dict_criteria_resolves_none():
    db = _db_returning(_row(criteria=None), via_selector=False)
    assert _resolve_task_rubric(db, TASK, {}) is None


def test_scoreless_criteria_resolves_none():
    # A rubric without any max_score cannot drive multi-dim mode.
    db = _db_returning(_row(criteria=SCORELESS_CRITERIA), via_selector=False)
    assert _resolve_task_rubric(db, TASK, {}) is None


def test_empty_selector_dict_uses_active_path():
    row = _row()
    db = _db_returning(row, via_selector=False)
    assert _resolve_task_rubric(db, TASK, {"rubric_selector": {}}) is row
