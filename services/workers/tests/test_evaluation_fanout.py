"""Worker-side tests for the per-cell evaluation fan-out refactor.

DB-free, fast checks of the fan-out contracts:
- The sub-task signatures, so the orchestrator's `chord(...)` dispatch
  keyword arguments stay in lockstep with what the sub-tasks accept. A
  drift here silently breaks dispatch at runtime.
- The cell sub-tasks and the finalizer route to the `evaluation` queue and
  ack late, so a killed worker's cell is redelivered and the chord completes.
- The bulk-upsert helper groups rows per keyset (its conflict handling
  against `uq_task_evaluations_cell` is tested against the real index in
  `tests/integration/test_orchestration_branches_e2e.py`).
- Sub-tasks never call `_create_judge_run` — that race-prone helper
  remains orchestrator-only.

The orchestrator, the counter bump and the finalizer run against the real
Postgres and chord in `tests/integration/test_evaluation_chord_e2e.py` and
`tests/integration/test_orchestration_branches_e2e.py`.
"""

import inspect


# ---------------------------------------------------------------------------
# Layer 1: signature contracts
#
# `chord(group(sub_sigs))(finalize_sig)` passes kwargs by name through
# Celery — a positional-arg shuffle in any of these three functions
# breaks dispatch silently. The asserts below catch that.
# ---------------------------------------------------------------------------


def _unwrap(task):
    """Get the plain Python callable behind an `@app.task` decorator."""
    return getattr(task, "__wrapped__", task.run if hasattr(task, "run") else task)


def test_evaluate_generation_cell_signature():
    from tasks import evaluate_generation_cell

    fn = _unwrap(evaluate_generation_cell)
    params = inspect.signature(fn).parameters
    expected = {
        "evaluation_id",
        "task_id",
        "generation_id",
        "project_id",
        "configs_for_cell",
        "judge_run_ids_by_config",
        "default_judge_run_id",
        "organization_id",
        "triggered_by_user_id",
        "label_config_version",
    }
    missing = expected - set(params.keys())
    assert not missing, f"evaluate_generation_cell missing kwargs: {missing}"


def test_evaluate_annotation_cell_signature():
    from tasks import evaluate_annotation_cell

    fn = _unwrap(evaluate_annotation_cell)
    params = inspect.signature(fn).parameters
    expected = {
        "evaluation_id",
        "task_id",
        "annotation_id",
        "project_id",
        "configs_for_cell",
        "judge_run_ids_by_config",
        "default_judge_run_id",
        "organization_id",
        "triggered_by_user_id",
    }
    missing = expected - set(params.keys())
    assert not missing, f"evaluate_annotation_cell missing kwargs: {missing}"


def test_finalize_evaluation_run_signature():
    """Celery chord callback convention: header sub-task return values are
    injected as the first positional arg. Pin that the first parameter is
    `_sub_task_results` (consumed only as a chord-protocol placeholder —
    finalizer reads state from DB) and `evaluation_id` is the keyword arg
    the orchestrator passes."""
    from tasks import finalize_evaluation_run

    fn = _unwrap(finalize_evaluation_run)
    params = list(inspect.signature(fn).parameters.items())
    # First param is `self` (bind=True) or `_sub_task_results` (bind=False).
    # Celery's bind=True prepends `self` so the chord-injected list lands
    # at index 1; without bind it lands at index 0. Accept either to keep
    # this test independent of whether we toggle `bind=`.
    names = [n for n, _ in params]
    assert (
        names[0] in ("self", "_sub_task_results")
        and "_sub_task_results" in names
        and "evaluation_id" in names
    ), f"finalize_evaluation_run param order looks wrong: {names}"


# ---------------------------------------------------------------------------
# Layer 2: how the registered tasks are routed and acknowledged
# ---------------------------------------------------------------------------


def _cell_source() -> str:
    """Source of the cell-evaluation bodies in ``evaluation/cell_evaluator.py``
    (the ``*_impl`` functions the cell tasks delegate to)."""
    from evaluation import cell_evaluator
    return inspect.getsource(cell_evaluator)


def test_sub_tasks_dispatch_to_evaluation_queue():
    """Both cell sub-tasks and the finalizer must land on the dedicated
    `evaluation` queue so they don't compete with generation, and -- since the
    worker-pool split -- so they can never occupy an interactive slot.

    The routing table decides where these messages go. That the orchestrator's
    real signatures resolve to it (no queue pinned at the call site) is checked
    on the dispatched chord in
    ``tests/integration/test_orchestration_branches_e2e.py``.
    """
    import celery_queues

    for name in (
        "tasks.evaluate_generation_cell",
        "tasks.evaluate_annotation_cell",
        "tasks.finalize_evaluation_run",
    ):
        assert celery_queues.queue_for(name) == celery_queues.EVALUATION, (
            f"{name} must be routed to the dedicated evaluation queue"
        )


def test_sub_tasks_use_acks_late_for_chord_completeness():
    """Cell sub-tasks must have `acks_late=True` + `reject_on_worker_lost=True`.

    Without `acks_late`, a worker SIGKILL/OOM mid-cell loses the
    message; the chord barrier never sees that header's result, and
    the chord callback (`finalize_evaluation_run`) never fires. The
    parent EvaluationRun then sits in `running` forever. At ~6940 cells
    per real eval, lost cells are essentially guaranteed.

    `reject_on_worker_lost=True` ensures the message goes back to the
    broker when the worker dies, instead of disappearing. Read from the
    tasks the worker app registers, which is what Celery acts on."""
    import tasks  # noqa: F401  -- importing registers the tasks

    from worker_celery import app

    for name in (
        "tasks.evaluate_generation_cell",
        "tasks.evaluate_annotation_cell",
        "tasks.finalize_evaluation_run",
    ):
        task = app.tasks[name]
        assert task.acks_late is True, (
            f"{name} must set acks_late=True so worker death triggers redelivery"
        )
        assert task.reject_on_worker_lost is True, (
            f"{name} must set reject_on_worker_lost=True for redelivery on SIGKILL"
        )


def test_cell_sub_tasks_short_circuit_on_parent_cancel():
    """Once chord dispatches ~6940 sub-tasks, cancelling the parent run
    only marks status='cancelled'; the sub-tasks themselves keep
    running and burn LLM quota unless they re-check parent status.

    Pin: both cell sub-tasks must read parent status at entry and skip
    when it's terminal. Cheap (one indexed SELECT)."""
    src = _cell_source()
    import ast
    tree = ast.parse(src)
    # The cell bodies are the `*_impl` functions in cell_evaluator.py (thin
    # wrappers in tasks.py just delegate).
    for fn_name in ("evaluate_generation_cell_impl", "evaluate_annotation_cell_impl"):
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == fn_name:
                body_src = ast.get_source_segment(src, node) or ""
                assert "parent_status" in body_src and (
                    '"cancelled"' in body_src or "'cancelled'" in body_src
                ), (
                    f"{fn_name} must read EvaluationRun.status at entry and "
                    "short-circuit on cancelled/terminal to avoid burning "
                    "LLM quota on already-cancelled evals"
                )
                break
        else:
            raise AssertionError(f"function {fn_name} not found in cell_evaluator.py")


def test_bulk_upsert_groups_mixed_row_shapes_per_keyset(monkeypatch):
    """The cell sub-task's `sample_results` mixes rows from
    `SampleEvaluator.evaluate_sample()` (full payloads with
    `confidence_score`, `processing_time_ms`) with hand-built error
    dicts that omit those keys. Two Postgres failure modes if we pass
    mixed shapes to one multi-row INSERT:
      1. SQLAlchemy uses the first row's keyset and rejects later
         rows that drop columns ("explicitly rendered as a bound
         parameter" error).
      2. If we union-fill missing keys with None to satisfy (1), we
         override Postgres' server defaults on NOT NULL columns
         (`truncated`/`refusal` have `server_default=false`) and the
         insert fails the NOT NULL constraint.

    Pin: helper must group by keyset and emit one INSERT per group,
    so each group has a consistent column list AND server defaults
    still apply to columns NO row in the group provides.

    Both failure modes hit on prod ZJS Fälle (2026-05-15):
      - First retrigger (PR #94 worker): mode 1, ~70% of cells errored
      - Second retrigger (post-hotfix #97 union-fill): mode 2, ~100%
        of LLM-judge cells errored on `truncated`/`refusal` NOT NULL
    """
    from unittest.mock import MagicMock

    import content_blobs
    from tasks import _bulk_upsert_task_evaluations

    # The texts go to content_blobs first (content_blobs.store, on the
    # session's connection); the INSERTs carry their references.
    stored = {}
    monkeypatch.setattr(content_blobs, "store", lambda _conn, bodies: stored.update(bodies))
    executed_stmts = []

    def fake_execute(stmt):
        executed_stmts.append(stmt)
        r = MagicMock()
        r.fetchall.return_value = []
        return r

    fake_db = MagicMock()
    fake_db.execute.side_effect = fake_execute

    rows = [
        # Success-shape row (SampleEvaluator output): has `confidence_score`.
        {
            "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "evaluation_id": "22222222-2222-2222-2222-222222222222",
            "judge_run_id": "33333333-3333-3333-3333-333333333333",
            "task_id": "44444444-4444-4444-4444-444444444444",
            "generation_id": "55555555-5555-5555-5555-555555555555",
            "field_name": "rouge|p|r",
            "answer_type": "text",
            "ground_truth": "x", "prediction": "y",
            "metrics": {"rouge": 0.5},
            "passed": True,
            "confidence_score": 0.8,
            "processing_time_ms": 42,
        },
        # Another success-shape row, same keyset (should batch with row 1).
        {
            "id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "evaluation_id": "22222222-2222-2222-2222-222222222222",
            "judge_run_id": "33333333-3333-3333-3333-333333333333",
            "task_id": "44444444-4444-4444-4444-444444444444",
            "generation_id": "55555555-5555-5555-5555-555555555555",
            "field_name": "meteor|p|r",
            "answer_type": "text",
            "ground_truth": "x", "prediction": "y",
            "metrics": {"meteor": 0.3},
            "passed": False,
            "confidence_score": 0.4,
            "processing_time_ms": 7,
        },
        # Error-shape row: missing `confidence_score`/`processing_time_ms`,
        # has `error_message` instead.
        {
            "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
            "evaluation_id": "22222222-2222-2222-2222-222222222222",
            "judge_run_id": "33333333-3333-3333-3333-333333333333",
            "task_id": "44444444-4444-4444-4444-444444444444",
            "generation_id": "55555555-5555-5555-5555-555555555555",
            "field_name": "bleu|p|r",
            "answer_type": "text",
            "ground_truth": "x", "prediction": "y",
            "metrics": {},
            "passed": False,
            "error_message": "boom",
        },
    ]
    _bulk_upsert_task_evaluations(fake_db, rows)

    # Should produce exactly 2 INSERT statements, one per distinct
    # keyset (2 success-shape rows in one, 1 error-shape row in the other).
    assert len(executed_stmts) == 2, (
        f"expected 2 INSERTs (one per keyset); got {len(executed_stmts)}"
    )
    assert sorted(stored.values()) == ['"x"', '"y"']
    for stmt in executed_stmts:
        columns = set(stmt.compile().params)
        assert not {"ground_truth", "prediction"} & {c.rsplit("_m", 1)[0] for c in columns}
        assert any(c.startswith("ground_truth_sha256") for c in columns)


def test_bulk_upsert_does_not_null_fill_to_preserve_server_defaults():
    """Critical sub-property of the per-keyset grouping fix: each
    group's INSERT must only include columns the rows in that group
    have, so columns no row provides (e.g. `truncated`/`refusal` on
    a row that's not from the LLM-judge path) fall back to Postgres'
    server defaults. Union-filling with None overrides those defaults
    and fails the NOT NULL constraint."""
    import inspect
    from tasks import _bulk_upsert_task_evaluations

    src = inspect.getsource(_bulk_upsert_task_evaluations)
    # The helper must NOT carry the union-fill pattern that overrides
    # server defaults. Search for the broken pattern explicitly.
    assert "set().union(*(r.keys()" not in src, (
        "helper must not union-fill missing keys with None — that "
        "overrides server defaults on NOT NULL columns like "
        "truncated/refusal and fails the insert"
    )
    # Positive: must group by keyset.
    assert "defaultdict" in src, "helper must group rows by keyset via defaultdict"
    assert "sorted(r.keys())" in src or "tuple(sorted" in src, (
        "helper must key the per-keyset grouping on a stable tuple "
        "(sorted column names)"
    )


def test_classify_cell_failure_is_whitelisted():
    """Unknown exception classes must NOT leak their class name into
    `failures_by_reason` keys — that would let a misbehaving SDK
    emitting one new exception per call grow the JSON object
    unboundedly inside the parent's `eval_metadata`."""
    from tasks import _FAILURE_REASON_BUCKETS, _classify_cell_failure

    class WeirdSDKException(Exception):
        pass

    # An exception class the classifier doesn't recognise must bucket
    # into the whitelist's catch-all, not leak the class name.
    assert _classify_cell_failure(WeirdSDKException("boom")) == "other"
    assert "WeirdSDKException" not in _FAILURE_REASON_BUCKETS


def test_classify_cell_failure_no_substring_false_positives():
    """The pre-fix classifier used `"rate" in exc.__class__.__name__.lower()`
    which incorrectly bucketed `EnumerateError`, `AggregateError`,
    `MigrateError` into `rate_limit`. Pin the fix: only classes whose
    name actually ends in the canonical suffix get bucketed."""
    from tasks import _classify_cell_failure

    class EnumerateError(Exception): pass
    class AggregateError(Exception): pass
    class MigrateError(Exception): pass
    class RateLimitError(Exception): pass

    assert _classify_cell_failure(EnumerateError("...")) == "other"
    assert _classify_cell_failure(AggregateError("...")) == "other"
    assert _classify_cell_failure(MigrateError("...")) == "other"
    # Real rate-limit class is still classified correctly.
    assert _classify_cell_failure(RateLimitError("...")) == "rate_limit"


def test_sub_tasks_do_not_create_judge_runs():
    """`_create_judge_run` does a non-atomic SELECT-then-INSERT against
    the `uq_evaluation_judge_runs_eval_model_index` unique constraint.
    Under fan-out, concurrent sub-tasks would race here. The
    orchestrator must own judge_run creation; sub-tasks only consume IDs
    the orchestrator pre-populated."""
    # The sub-task BODIES are the `*_impl` functions in cell_evaluator (the
    # tasks.py wrappers just delegate — walking those would be vacuous since a
    # 2-line wrapper can never contain `_create_judge_run`).
    src = _cell_source()
    import ast
    tree = ast.parse(src)
    sub_task_names = {"evaluate_generation_cell_impl", "evaluate_annotation_cell_impl"}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in sub_task_names:
            seen.add(node.name)
            body_src = ast.get_source_segment(src, node) or ""
            assert "_create_judge_run" not in body_src, (
                f"{node.name} must not call _create_judge_run — orchestrator "
                "pre-creates all judge_runs to avoid UQ races"
            )
    assert seen == sub_task_names, (
        f"could not locate cell-body impls in cell_evaluator.py: missing "
        f"{sub_task_names - seen}"
    )

