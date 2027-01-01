"""Per-cell evaluation: the cell tasks, attempt and failure bookkeeping, bulk upsert, counters and timeout retries.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import os
from typing import Any, Dict, List, Optional, Tuple

import tasks
from judge_output import strip_control_chars as _strip_control_chars
from worker_celery import app


# =============================================================================
# Per-cell evaluation fan-out (Phase 4 of the eval-parallelization refactor)
#
# `tasks.run_evaluation` is an ORCHESTRATOR. It does the heavy setup
# (status flip, project load, judge_run pre-creation, sample_evaluator
# preparation), enumerates the work units (one per task×generation and
# one per task×annotation), and dispatches each as a per-cell Celery
# sub-task via `chord(group(...))(finalize_evaluation_run)`. Cell
# sub-tasks run in parallel across the worker pool. The chord callback
# `finalize_evaluation_run` aggregates child judge-run statuses, recomputes
# the metrics dict from `TaskEvaluation` rows, and sets the parent's
# terminal status — exactly once when every header sub-task has finished.
#
# Concurrency hazards and their mitigations:
#   * `EvaluationJudgeRun` UQ races → orchestrator pre-creates all
#     judge_run rows before dispatch; sub-tasks never call _create_judge_run.
#   * Evaluator cache thrashing → each sub-task instantiates its own
#     `LLMJudgeEvaluator` per process; `SampleEvaluator` global model
#     caches in `ml_evaluation/sample_evaluator.py` are process-local
#     so the first cell per worker pays the load cost and the rest are free.
#   * `evaluate_missing_only` double-eval → orchestrator pre-filters
#     `configs_for_cell` against the existing-evaluations set; the partial
#     unique index from migration 049 plus `_bulk_upsert_task_evaluations`
#     (which only replaces a retryable error row) at insert time is the
#     defense-in-depth against concurrent triggers.
#   * `samples_evaluated` lost updates → SQL `UPDATE ... SET col = col + :n`
#     from each sub-task; Postgres serializes on the row.
#   * Parent status finalization race → Celery chord callback fires
#     exactly once after every sub-task terminates (success or failure).
# =============================================================================


def _reconstruct_judge_evaluators_for_cell(
    *,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    triggered_by_user_id: str,
    organization_id: Optional[str],
    db,
    project_id: Optional[str] = None,
) -> tuple:
    """Per-sub-task reconstruction of LLMJudgeEvaluator instances.

    Mirrors the orchestrator's judge-evaluator init block (formerly at
    `tasks.py` ~lines 2641-2661) but operates with judge_run_ids the
    orchestrator already created (no `_create_judge_run` calls — those
    happen exactly once in the orchestrator). Each call constructs fresh
    instances in the sub-task's process; safe to call from multiple
    workers concurrently because there's no shared state.

    Returns (judge_runs_by_config, llm_judge_evaluators) where:
      - judge_runs_by_config[cid] = list of {judge_model_id, run_index,
        judge_run_id, evaluator, init_error} dicts (evaluator may be None if
        init failed for that judge; init_error then says why)
      - llm_judge_evaluators[cid] = the FIRST initialized evaluator for
        the config (for the legacy guard branches that still consult it
        in scalar form)
    """
    from ml_evaluation.llm_judge_evaluator import create_llm_judge_for_user

    judge_runs_by_config: Dict[str, List[Dict[str, Any]]] = {}
    llm_judge_evaluators: Dict[str, Any] = {}
    billing_authorized = None  # derived once, on the first judge

    for config in configs_for_cell:
        metric = config.get("metric", "")
        if not metric.startswith("llm_judge_"):
            continue
        config_id = config.get("id", "unknown")
        entries = judge_run_ids_by_config.get(config_id, []) or []
        judge_runs_by_config.setdefault(config_id, [])

        for entry in entries:
            judge_model_id = entry["judge_model_id"]
            run_index = entry["run_index"]
            judge_run_id = entry["judge_run_id"]
            # The orchestrator stashed the fully-resolved construction
            # kwargs at trigger time (`_resolve_judge` chain, temperature
            # clamp, seed perturbation). Sub-tasks just unpack them; we
            # never recompute or re-resolve here so a divergence between
            # orchestrator + sub-task param logic is impossible.
            construct_kwargs = entry.get("judge_evaluator_kwargs") or {}
            if billing_authorized is None:
                billing_authorized = tasks._batch_cell_billing_authorized(
                    db,
                    project_id=project_id,
                    user_id=triggered_by_user_id,
                    organization_id=organization_id,
                    configs=configs_for_cell,
                )

            init_error = None
            try:
                evaluator = create_llm_judge_for_user(
                    db=db,
                    user_id=triggered_by_user_id,
                    organization_id=organization_id,
                    project_id=project_id,
                    org_billing_authorized=billing_authorized,
                    **construct_kwargs,
                )
                # The factory returns a service-less evaluator instead of
                # raising when the user has no key or access (the orchestrator
                # applies the same rule); its calls would only fail with a
                # generic message, so the cell's error row says why instead.
                if not (
                    evaluator.ai_service
                    or os.environ.get("E2E_TEST_MODE") == "true"
                ):
                    raise RuntimeError(
                        f"no AI service available for judge {judge_model_id}: "
                        "the triggering user or organization has no access to it "
                        "or no API key stored for it"
                    )
            except Exception as init_err:
                tasks.logger.warning(
                    f"Sub-task: failed to init judge {judge_model_id} run {run_index} "
                    f"for config {config_id}: {init_err}"
                )
                evaluator = None
                # The error row of the cell says why, not just that the judge
                # is "not initialized".
                init_error = str(init_err)[:300] or type(init_err).__name__

            judge_runs_by_config[config_id].append({
                "judge_model_id": judge_model_id,
                "run_index": run_index,
                "judge_run_id": judge_run_id,
                "evaluator": evaluator,
                "init_error": init_error,
            })
            if evaluator is not None and config_id not in llm_judge_evaluators:
                llm_judge_evaluators[config_id] = evaluator

    return judge_runs_by_config, llm_judge_evaluators


def _build_sample_evaluator_for_cell(
    evaluation_id: str,
    configs_for_cell: List[Dict[str, Any]],
):
    """Per-sub-task SampleEvaluator construction.

    Lifted from the orchestrator's `field_configs` / `metric_parameters`
    build at `tasks.py` ~lines 2796-2812. Each sub-task builds its own
    instance, but the underlying transformer model caches in
    `sample_evaluator.py` are module-level, so only the first sub-task
    per worker process actually loads BERTScore/MoverScore/etc. weights.
    """
    from metric_filters import graded_reference_fields
    from ml_evaluation.sample_evaluator import SampleEvaluator

    field_configs: Dict[str, Dict[str, str]] = {}
    metric_parameters: Dict[str, Dict[str, Any]] = {}
    for config in configs_for_cell:
        config_id = config.get("id", "unknown")
        metric = config.get("metric", "")
        params = config.get("metric_parameters") or {}
        for pred_field in config.get("prediction_fields", []):
            for ref_field in graded_reference_fields(config):
                field_key = f"{config_id}|{pred_field}|{ref_field}"
                field_configs[field_key] = {"type": "text"}
                if params:
                    metric_parameters[field_key] = {metric: params}
    return SampleEvaluator(evaluation_id, field_configs, metric_parameters)


# 7-day TTL covers even pathologically slow evals (concurrency=1 with
# 90s LLM judge timeouts compounding); a 1-day TTL would expire mid-run
# and let a poison cell reset to "first attempt" exactly when it should
# be bailed.
_CELL_ATTEMPT_TTL_SECS = 7 * 86400
_CELL_ATTEMPT_LIMIT = 3


def _record_cell_attempt(evaluation_id: str, cell_key: str) -> int:
    """Per-cell attempt counter in Redis, used as a poison-cell guard.

    With `acks_late=True` + `reject_on_worker_lost=True` on the cell
    sub-tasks, a cell that deterministically crashes the worker (e.g.
    deterministic OOM on a 50KB generation with all embedding metrics)
    would be redelivered indefinitely — `max_retries` only counts
    explicit `self.retry()` calls, not broker-level redeliveries. This
    counter caps that loop: after `_CELL_ATTEMPT_LIMIT` redeliveries
    the sub-task records the failure reason and short-circuits, the
    chord still completes, and the parent run finalizes without
    burning unbounded LLM/judge quota.

    Falls back to "first attempt" on Redis error rather than blocking
    the eval; a Redis outage shouldn't fail-open into burning quota
    long-term, but during the outage we'd rather process normally.
    """
    try:
        client = tasks.redis.from_url(tasks.app.conf.broker_url)
        key = f"benger:cell_attempts:{evaluation_id}:{cell_key}"
        n = client.incr(key)
        client.expire(key, _CELL_ATTEMPT_TTL_SECS)
        return int(n)
    except Exception as ex:
        tasks.logger.warning(f"_record_cell_attempt redis error: {ex}; treating as first attempt")
        return 1


def _record_cell_failure_reason(
    db, evaluation_id: str, reason: str, detail: Optional[str] = None
) -> None:
    """Increment `eval_metadata.failures_by_reason[reason]` so the UI
    can surface *why* cells silently failed (rate-limit, judge timeout,
    poison cell, etc.) instead of just `samples_failed=N` with no
    breakdown.

    Two nested `jsonb_set` calls are required, NOT one: Postgres'
    `create_missing=true` only creates the *leaf* key — it cannot create a
    missing intermediate parent. A single `jsonb_set(.., {failures_by_reason,
    <reason>}, .., true)` against an eval_metadata that has no
    `failures_by_reason` key is a SILENT NO-OP (it returns the input
    unchanged), so the FIRST failure of any kind was never recorded. The
    inner `jsonb_set` seeds the parent object (`failures_by_reason` ←
    COALESCE(existing, '{}')) so the outer one can then set the leaf.

    ``detail`` is the concrete message behind the bucket (the exception
    text); it is kept with `_record_cell_failure_detail`.

    Skips entirely when the parent is already terminal, mirroring the
    `_bump_evaluation_counters` guard."""
    from sqlalchemy import text as _text

    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = (
                 jsonb_set(
                   -- Ensure the failures_by_reason parent object exists first;
                   -- jsonb_set can't auto-create a missing intermediate path.
                   jsonb_set(
                     COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                     ARRAY['failures_by_reason'],
                     COALESCE(eval_metadata::jsonb->'failures_by_reason', '{}'::jsonb),
                     true
                   ),
                   ARRAY['failures_by_reason', :reason],
                   to_jsonb(
                     COALESCE(
                       (eval_metadata::jsonb->'failures_by_reason'->>:reason)::int,
                       0
                     ) + 1
                   ),
                   true
                 )
               )::json
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {"evaluation_id": evaluation_id, "reason": reason},
    )
    if detail:
        _record_cell_failure_detail(db, evaluation_id, detail)


def _record_gradings_without_facts(db, evaluation_id: str, count: int) -> None:
    """Add ``count`` to ``eval_metadata.gradings_without_facts``: gradings
    whose judge saw no case facts although the task carried a facts-like
    field (``case_facts.missing_facts_fields``). The run view shows it so a
    judge graded blind is noticed (the ZJS Fälle failure). Not limited to
    open runs: a grading on submit writes into a run that stays completed."""
    from sqlalchemy import text as _text

    from case_facts import GRADINGS_WITHOUT_FACTS_KEY

    if count <= 0:
        return
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = jsonb_set(
                 COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                 ARRAY[:key],
                 to_jsonb(COALESCE((eval_metadata::jsonb->>:key)::int, 0) + :n)
               )::json
             WHERE id = :evaluation_id
            """
        ),
        {"evaluation_id": evaluation_id, "key": GRADINGS_WITHOUT_FACTS_KEY, "n": count},
    )


# How many distinct cell messages a run keeps, and how long each may be.
_CELL_FAILURE_DETAIL_CAP = 5
_CELL_FAILURE_DETAIL_MAX_LEN = 300


def _record_cell_failure_detail(db, evaluation_id: str, detail: str) -> None:
    """Keep the message of a cell that failed or graded nothing in
    `eval_metadata.failure_details` (a bounded list of distinct strings).

    `failures_by_reason` only counts buckets; the finalizer needs the words
    to tell the user why a judge run ended with no rows. Bounded like that
    column so a run with thousands of failing cells cannot grow the JSON.
    Skips a terminal parent like `_record_cell_failure_reason`."""
    from sqlalchemy import text as _text

    text = _strip_control_chars(" ".join(str(detail).split()))[:_CELL_FAILURE_DETAIL_MAX_LEN]
    if not text:
        return
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = jsonb_set(
                 COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                 ARRAY['failure_details'],
                 CASE
                   WHEN jsonb_array_length(
                          COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                        ) < :cap
                    AND NOT (
                          COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                          @> to_jsonb(CAST(:detail AS text))
                        )
                   THEN COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                        || to_jsonb(CAST(:detail AS text))
                   ELSE COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                 END,
                 true
               )::json
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {
            "evaluation_id": evaluation_id,
            "detail": text,
            "cap": _CELL_FAILURE_DETAIL_CAP,
        },
    )


def _classify_cell_failure(exc: BaseException) -> str:
    """Bucket a cell exception into one of `_FAILURE_REASON_BUCKETS`.

    Whitelist-only — unknown exception types map to `"other"` rather
    than leak their class name into `eval_metadata.failures_by_reason`,
    which would let a misbehaving SDK grow the JSON object unboundedly.

    Exception-name match is anchored on substring (`endswith` /
    suffix) so `EnumerateError` doesn't false-positive into
    `rate_limit` just because "rate" appears inside "enumerate".
    """
    cls_name = type(exc).__name__
    cls_lower = cls_name.lower()
    msg = str(exc).lower()
    # Known LLM-provider error class names typically end with the
    # canonical suffix (RateLimitError, TimeoutError, ContentPolicyViolationError).
    if (
        cls_lower.endswith("ratelimiterror")
        or cls_lower.endswith("ratelimit")
        or "rate limit" in msg
        or "rate_limit" in msg
        or "429" in msg
    ):
        return "rate_limit"
    if cls_lower.endswith("timeouterror") or cls_lower.endswith("timeout"):
        return "timeout"
    if "content" in msg and ("policy" in msg or "filter" in msg):
        return "content_policy"
    if "quota" in msg and ("exceeded" in msg or "limit" in msg):
        return "quota_exceeded"
    return "other"


def _bulk_upsert_task_evaluations(
    db, rows: List[Dict[str, Any]]
) -> Tuple[int, int, int, int]:
    """Insert TaskEvaluation rows against the partial unique index
    `uq_task_evaluations_cell` (migration 049). On a conflict the new row
    replaces the existing one only when that row is a failed, unscored
    error row: a retry or resume regrades into the same run and judge run,
    so its rows carry the key of the attempt that hit a rate limit or a
    timeout. Any other conflict is dropped.

    Returns `(rows_added, passed, failed, rows_written)`. The first three
    are the parent counter deltas, derived from `RETURNING` so the caller
    bumps by what really landed, not by what it requested. A replaced row
    was counted once already as a failed sample, so it adds no row and
    moves its count from failed to passed when the regrade passed.
    `rows_written` counts inserted plus replaced rows: a replaced row that
    failed again changes no counter but is still new work to report. On a
    Celery message redelivery, all rows hit conflict and `(0, 0, 0, 0)` is
    returned: the redelivered task contributes nothing to
    `samples_evaluated` / `samples_passed` / `samples_failed`, eliminating
    the double-bump race that an unconditional `samples_evaluated += N`
    would have on retry.

    UUID PKs are generated fresh per insert so PK collisions are
    statistically impossible.
    """
    if not rows:
        return (0, 0, 0, 0)
    from collections import defaultdict
    from sqlalchemy import and_, func, literal_column, not_
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    import content_blobs
    from evaluation_planning import _SCORED_METRICS_SQL, _TERMINAL_ERROR_SQL
    from models import TaskEvaluation

    # The texts go to content_blobs; the rows carry their references.
    rows = content_blobs.externalize_rows(
        db.connection(), rows, content_blobs.TASK_EVALUATION_FIELDS
    )

    table = TaskEvaluation.__table__
    sentinel = literal_column("'00000000-0000-0000-0000-000000000000'")
    cell_key = [
        table.c.evaluation_id,
        table.c.judge_run_id,
        func.coalesce(table.c.generation_id, sentinel),
        func.coalesce(table.c.annotation_id, sentinel),
        table.c.field_name,
        func.coalesce(table.c.created_by, sentinel),
    ]
    replaceable = and_(
        table.c.error_message.isnot(None),
        not_(func.coalesce(table.c.passed, False)),
        not_(literal_column(_SCORED_METRICS_SQL)),
        not_(literal_column(_TERMINAL_ERROR_SQL)),
    )

    # The cell sub-task's `sample_results` mixes rows from
    # `SampleEvaluator.evaluate_sample()` (which return full payloads
    # incl. `confidence_score`/`processing_time_ms`) with hand-built
    # error/judge dicts that omit those keys. Two Postgres failure
    # modes if we pass mixed shapes to one multi-row INSERT:
    #
    #   1. SQLAlchemy uses the FIRST row's key set as the column
    #      list and rejects later rows that drop a column with:
    #        "INSERT value for column X is explicitly rendered as a
    #         bound parameter in the VALUES clause; a Python-side
    #         value or SQL expression is required"
    #
    #   2. If we union-fill missing keys with None to satisfy (1),
    #      we override Postgres' server defaults for NOT NULL columns
    #      like `truncated` (server_default=false) and `refusal`
    #      (server_default=false). The explicit NULL fails the
    #      NOT NULL constraint.
    #
    # Fix: group rows by their column keyset, then one multi-row
    # INSERT per group. Each group has a consistent column list,
    # server defaults still apply to columns NO row in the group
    # provides, and the conflict handling + `RETURNING` work per-group.
    groups = defaultdict(list)
    seen_keys = set()
    for r in rows:
        key = tuple(
            r.get(c)
            for c in (
                "evaluation_id", "judge_run_id", "generation_id",
                "annotation_id", "field_name", "created_by",
            )
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        groups[tuple(sorted(r.keys()))].append(r)

    n_added = n_passed = n_failed = n_written = 0
    for _, group_rows in groups.items():
        stmt = pg_insert(table).values(group_rows)
        stmt = (
            stmt.on_conflict_do_update(
                index_elements=cell_key,
                index_where=table.c.evaluation_id.isnot(None),
                set_={
                    **{
                        c.name: stmt.excluded[c.name]
                        for c in table.columns
                        if c.name not in ("id", "created_at")
                    },
                    "created_at": func.now(),
                },
                where=replaceable,
            )
            .returning(table.c.passed, literal_column("(xmax = 0)").label("inserted"))
        )
        for r in db.execute(stmt).fetchall():
            n_written += 1
            if not r.inserted:
                # The replaced row was a failed error row.
                n_failed -= 1
            else:
                n_added += 1
            n_passed += 1 if r.passed is True else 0
            n_failed += 1 if r.passed is False else 0
    return (n_added, n_passed, n_failed, n_written)


def _run_accepts_rows(db, evaluation_id: str) -> bool:
    """Whether a cell may still write its rows into run ``evaluation_id``:
    not once the run was cancelled.

    A cell checks its run's status when it starts, but its judge calls take
    minutes, and a run cancelled meanwhile kept getting rows (prod: rows
    written 8 and 17 minutes after the cancel, one of which became the
    student's grade). Called right before the cell's rows are written, it
    locks the run row until the cell commits, so a cancel either lands
    before the check (no rows) or waits for the cell (its rows were written
    before the cancel and are kept, as the cancel promises). The counter
    bump that follows locks the same row in the same transaction, so this
    adds no other lock. A paused run still takes rows: a resume skips the
    work they already did.
    """
    from models import EvaluationRun

    status = (
        db.query(EvaluationRun.status)
        .filter(EvaluationRun.id == evaluation_id)
        .with_for_update()
        .scalar()
    )
    return status != "cancelled"


def _bump_evaluation_counters(
    db,
    *,
    evaluation_id: str,
    samples_evaluated: int,
    samples_passed: int,
    samples_failed: int,
) -> None:
    """Atomic SQL UPDATE that bumps the parent EvaluationRun's counters.

    Postgres serializes row-level UPDATEs on `id = :evaluation_id`, so
    concurrent sub-task bumps don't lose updates. `samples_passed` and
    `samples_failed` live inside the `eval_metadata` blob; bump them
    with `jsonb_set` + `coalesce` so a missing key starts from 0. The
    column is typed `json` (legacy), and Postgres 18 with FIPS-enforced
    OpenSSL refuses implicit `json`↔`jsonb` coercion — so cast
    explicitly: `eval_metadata::jsonb` for the read side, then
    `(... )::json` to write back.
    """
    from sqlalchemy import text as _text

    if samples_evaluated == 0 and samples_passed == 0 and samples_failed == 0:
        return
    # The `status NOT IN ('completed','failed','cancelled')` filter is
    # the TOCTOU guard for finalize: once the chord callback marks the
    # parent terminal, any late sub-task bump (e.g. from a Celery
    # message redelivery after the chord backend's barrier released)
    # becomes a no-op (rowcount=0) instead of clobbering the finalized
    # counters or resurrecting `eval_metadata`. Also covers the
    # admin-cancels-mid-run case — once status='cancelled' lands, no
    # further per-cell work mutates the parent row.
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET samples_evaluated = COALESCE(samples_evaluated, 0) + :n,
                   eval_metadata = (
                       jsonb_set(
                           jsonb_set(
                               COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                               '{samples_passed}',
                               to_jsonb(COALESCE((eval_metadata->>'samples_passed')::int, 0) + :p)
                           ),
                           '{samples_failed}',
                           to_jsonb(COALESCE((eval_metadata->>'samples_failed')::int, 0) + :f)
                       )
                   )::json,
                   has_sample_results = true
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {
            "n": samples_evaluated,
            "p": samples_passed,
            "f": samples_failed,
            "evaluation_id": evaluation_id,
        },
    )


#: Seconds before the first and the second retry of a cell whose judge calls
#: timed out: a minute for a passing overload, then five more for an endpoint
#: that needs longer to recover. Their count is the cell tasks' max_retries.
CELL_TIMEOUT_RETRY_COUNTDOWNS = (60, 300)
#: ``eval_metadata`` key counting a batch run's timeout retries for the UI:
#: ``cells`` retried at least once, ``pending`` waiting for or running a
#: retry, ``recovered`` graded by one, ``failed`` still timed out after the
#: last.
TIMEOUT_RETRIES_KEY = "timeout_retries"


def _bump_timeout_retries(
    db, evaluation_id: str, *, cells: int = 0, pending: int = 0,
    recovered: int = 0, failed: int = 0,
) -> None:
    """Add to the run's ``eval_metadata.timeout_retries`` counters in one
    atomic UPDATE (cells of one run retry concurrently). Like the other
    counters, a terminal run is left alone. Best-effort: the counters only
    inform the UI."""
    from sqlalchemy import text as _text

    try:
        db.execute(
            _text(
                """
                UPDATE evaluation_runs
                   SET eval_metadata = (
                     COALESCE(eval_metadata::jsonb, '{}'::jsonb)
                     || jsonb_build_object(
                          'timeout_retries',
                          jsonb_build_object(
                            'cells', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'cells')::int, 0) + :cells,
                            'pending', GREATEST(COALESCE((eval_metadata::jsonb->'timeout_retries'->>'pending')::int, 0) + :pending, 0),
                            'recovered', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'recovered')::int, 0) + :recovered,
                            'failed', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'failed')::int, 0) + :failed
                          )
                        )
                   )::json
                 WHERE id = :evaluation_id
                   AND status NOT IN ('completed', 'failed', 'cancelled')
                """
            ),
            {
                "evaluation_id": evaluation_id,
                "cells": cells,
                "pending": pending,
                "recovered": recovered,
                "failed": failed,
            },
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        tasks.logger.warning(
            "could not count a timeout retry of evaluation %s: %s", evaluation_id, exc
        )
        db.rollback()


def _retry_cell_after_timeout(task, evaluation_id: str, result: Any) -> Any:
    """Retry a batch cell whose judge calls ran out of time.

    The cell body returns the ``[judge_run_id, field_key]`` pairs whose rows
    record a timeout (``timed_out_pairs``). While retries are left, the cell
    is sent again after :data:`CELL_TIMEOUT_RETRY_COUNTDOWNS` and then calls
    only those judges; their new rows replace the error rows
    (``_bulk_upsert_task_evaluations``), the cell's other rows stand. The
    chord callback waits for the retried cell. Counted in
    :data:`TIMEOUT_RETRIES_KEY` so the run shows the retry while it is
    pending and how it ended."""
    if not isinstance(result, dict):
        return result
    retries = task.request.retries or 0
    is_retry = retries > 0
    status = result.get("status")
    pairs = result.get("timed_out_pairs") or []
    if not is_retry and not (pairs and status == "ok"):
        return result
    db = tasks.SessionLocal()
    try:
        if pairs and status == "ok" and retries < len(CELL_TIMEOUT_RETRY_COUNTDOWNS):
            if not is_retry:
                _bump_timeout_retries(db, evaluation_id, cells=1, pending=1)
            tasks.logger.info(
                "evaluation %s: %d judge call(s) of a cell timed out; retry %d in %d s",
                evaluation_id,
                len(pairs),
                retries + 1,
                CELL_TIMEOUT_RETRY_COUNTDOWNS[retries],
            )
            raise task.retry(
                countdown=CELL_TIMEOUT_RETRY_COUNTDOWNS[retries],
                kwargs={**(task.request.kwargs or {}), "retry_pairs": pairs},
            )
        if is_retry:
            if status == "skipped":
                # Paused or cancelled meanwhile: the retry did not run.
                _bump_timeout_retries(db, evaluation_id, pending=-1)
            elif status == "ok" and not pairs:
                _bump_timeout_retries(db, evaluation_id, pending=-1, recovered=1)
            else:
                _bump_timeout_retries(db, evaluation_id, pending=-1, failed=1)
        return result
    finally:
        db.close()


@app.task(
    name="tasks.evaluate_generation_cell",
    bind=True,
    max_retries=len(CELL_TIMEOUT_RETRY_COUNTDOWNS),
    acks_late=True,
    reject_on_worker_lost=True,
)
def evaluate_generation_cell(
    self,
    evaluation_id: str,
    task_id: str,
    generation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    label_config_version: Optional[str] = None,
    already_evaluated_field_keys: Optional[List[str]] = None,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
    execution_mode: str = "realtime",
    batch_round: int = 0,
) -> Dict[str, Any]:
    """Grade one model generation of a batch run (see the cell body,
    ``evaluation.cell_evaluator``). ``retry_pairs``: a timeout retry
    (:func:`_retry_cell_after_timeout`) or a batch round calls only these
    judges. ``execution_mode`` ``batch``: the cell's OpenAI and Anthropic
    judge calls go through the providers' Batch APIs (``provider_batches``);
    the sweep sends the cell again with ``batch_round`` + 1 once they have
    answered."""
    from evaluation.cell_evaluator import evaluate_generation_cell_impl
    import provider_batches

    def _grade():
        return evaluate_generation_cell_impl(self, evaluation_id, task_id, generation_id, project_id, configs_for_cell, judge_run_ids_by_config, default_judge_run_id, organization_id, triggered_by_user_id, label_config_version, already_evaluated_field_keys, regrade=regrade, retry_pairs=retry_pairs, batch_round=batch_round)

    if provider_batches.is_batch_mode(execution_mode):
        redispatch = {
            "task": "tasks.evaluate_generation_cell",
            "kwargs": {
                "evaluation_id": evaluation_id,
                "task_id": task_id,
                "generation_id": generation_id,
                "project_id": project_id,
                "configs_for_cell": configs_for_cell,
                "judge_run_ids_by_config": judge_run_ids_by_config,
                "default_judge_run_id": default_judge_run_id,
                "organization_id": organization_id,
                "triggered_by_user_id": triggered_by_user_id,
                "label_config_version": label_config_version,
                "already_evaluated_field_keys": already_evaluated_field_keys,
                "regrade": regrade,
                "retry_pairs": retry_pairs,
                "execution_mode": execution_mode,
                "batch_round": batch_round,
            },
        }
        try:
            with provider_batches.batch_scope(
                "evaluation", evaluation_id, f"gen:{generation_id}", redispatch
            ):
                result = _grade()
        except provider_batches.BatchPending:
            # A call outside the judges' deferral (the cell defers judge
            # by judge): the whole cell waits for the sweep.
            return {"status": "batch_pending", "evaluation_id": evaluation_id,
                    "generation_id": generation_id}
    else:
        result = _grade()
    return tasks._retry_cell_after_timeout(self, evaluation_id, result)


@app.task(
    name="tasks.evaluate_annotation_cell",
    bind=True,
    max_retries=len(CELL_TIMEOUT_RETRY_COUNTDOWNS),
    acks_late=True,
    reject_on_worker_lost=True,
)
def evaluate_annotation_cell(
    self,
    evaluation_id: str,
    task_id: str,
    annotation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    already_evaluated_field_keys: Optional[List[str]] = None,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
) -> Dict[str, Any]:
    """Grade one submitted answer of a batch run (see the cell body,
    ``evaluation.cell_evaluator``). ``retry_pairs``: a timeout retry
    (:func:`_retry_cell_after_timeout`) calls only these judges."""
    from evaluation.cell_evaluator import evaluate_annotation_cell_impl
    result = evaluate_annotation_cell_impl(self, evaluation_id, task_id, annotation_id, project_id, configs_for_cell, judge_run_ids_by_config, default_judge_run_id, organization_id, triggered_by_user_id, already_evaluated_field_keys, regrade=regrade, retry_pairs=retry_pairs)
    return tasks._retry_cell_after_timeout(self, evaluation_id, result)
