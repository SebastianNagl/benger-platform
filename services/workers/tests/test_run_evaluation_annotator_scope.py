"""Worker-side tests for the annotator-scope filter (issue #69).

Two layers of coverage, both DB-free:

1. Signature contract: `run_evaluation` accepts `annotator_user_ids` as a
   keyword argument with a None default. The kwarg name matches what the
   API dispatch threads in via
   `celery_app.send_task(..., kwargs={'annotator_user_ids': ...})`.

2. The shared planner composes a
   `.filter(Annotation.completed_by.in_(annotator_user_ids))` when the kwarg
   is set and classifies fields with the shared classifier from
   `services/shared/eval_field_classification.py`, and `run_evaluation`
   logs the active scope filters at its start.
"""

import inspect
import re


# ---------------------------------------------------------------------------
# Layer 1: signature contract
# ---------------------------------------------------------------------------


def test_run_evaluation_accepts_annotator_user_ids():
    """Celery dispatch passes `annotator_user_ids` by keyword (D1 migrated
    to kwargs). The worker function must accept that keyword with a None
    default for backward-compat with non-scoped dispatches."""
    from tasks import run_evaluation

    fn = getattr(
        run_evaluation,
        "__wrapped__",
        run_evaluation.run if hasattr(run_evaluation, "run") else run_evaluation,
    )
    params = inspect.signature(fn).parameters
    assert "annotator_user_ids" in params, f"signature: {list(params.keys())}"
    assert params["annotator_user_ids"].default == None
    annot = params["annotator_user_ids"].annotation
    annot_str = str(annot)
    assert "None" in annot_str or "Optional" in annot_str, (
        f"expected Optional/None-aware annotation, got: {annot_str}"
    )


def test_run_evaluation_accepts_existing_scope_kwargs():
    """Sanity check that my new param sits alongside the existing scope
    kwargs, all with None defaults. Catches an accidental positional-arg
    change that would break the API's keyword dispatch."""
    from tasks import run_evaluation

    fn = getattr(
        run_evaluation,
        "__wrapped__",
        run_evaluation.run if hasattr(run_evaluation, "run") else run_evaluation,
    )
    params = inspect.signature(fn).parameters
    for kw in ("task_ids", "model_ids", "annotator_user_ids"):
        assert kw in params, f"missing {kw}"
        assert params[kw].default == None, f"{kw} default should be None"


# ---------------------------------------------------------------------------
# Layer 2: the planner's filters and the run's scope log
# ---------------------------------------------------------------------------


def test_worker_imports_shared_classifier():
    """Field classification is delegated to the shared module (B1+B2), via
    the shared planner the worker and the cost estimate both enumerate with.
    If the planner inlines its own classifier again, the two drift apart.
    That the worker plans through it is checked on a real run in
    ``tests/integration/test_orchestration_branches_e2e.py``."""
    import evaluation_planning

    assert "from eval_field_classification import classify_pred_fields" in (
        inspect.getsource(evaluation_planning)
    ), "the planner must import classify_pred_fields from the shared module"


def test_worker_filters_annotations_by_completed_by():
    """The annotation enumeration must filter by
    `Annotation.completed_by.in_(annotator_user_ids)` when the kwarg is
    set. Pin the filter call shape — a typo'd column would silently
    return all annotations and the bug would only surface in production."""
    import evaluation_planning

    src = inspect.getsource(evaluation_planning)
    assert "if annotator_user_ids:" in src, (
        "planner must guard the annotator filter with an if-check"
    )
    assert re.search(
        r"\.filter\(\s*Annotation\.completed_by\.in_\(\s*annotator_user_ids\s*\)\s*\)",
        src,
    ), "planner must apply the Annotation.completed_by filter"


def _run_evaluation_logs(monkeypatch, caplog, **scope):
    """The log records ``run_evaluation`` writes for a run that does not
    exist (the session finds no row), with the given scope kwargs."""
    import logging
    from unittest.mock import MagicMock

    import tasks

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(tasks, "SessionLocal", lambda: db)
    with caplog.at_level(logging.INFO, logger=tasks.logger.name):
        result = tasks.run_evaluation.run(
            evaluation_id="eval-1", project_id="proj-1", evaluation_configs=[], **scope,
        )
    assert result["status"] == "error"
    return [r.getMessage() for r in caplog.records if r.name == tasks.logger.name]


def test_worker_logs_scope_filters_at_run_start(monkeypatch, caplog):
    """E3 observability: scope-filter activity is logged once at function
    entry, naming the run and the size of each scope filter, so 'why did
    this run only grade N cells' is answerable from the log alone."""
    messages = _run_evaluation_logs(
        monkeypatch, caplog,
        task_ids=["t1", "t2"], model_ids=["m1"], annotator_user_ids=["u1", "u2", "u3"],
    )
    assert [m for m in messages if "scope filters active" in m] == [
        "[evaluation eval-1] scope filters active: task_ids=2, model_ids=1, "
        "annotator_user_ids=3, structure_keys=0"
    ]


def test_worker_logs_no_scope_line_for_an_unscoped_run(monkeypatch, caplog):
    messages = _run_evaluation_logs(monkeypatch, caplog)
    assert not [m for m in messages if "scope filters active" in m]
