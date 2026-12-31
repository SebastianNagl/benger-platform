"""Judge rows stop storing their raw answer twice

An LLM judge row keeps the judge's raw answer and the call telemetry in its
own columns (``task_evaluations.raw_output``, ``seed``, ``finish_reason``,
``truncated``, ``refusal``, ``latency_ms``, ``input_tokens``,
``output_tokens``; migration 040). The row builders also copied them into
the metrics blob, as ``<metric>.details.raw_output`` and under
``<metric>.details.call_metadata``. Nearly every judge row therefore held the
10-30 KB answer twice, and every reader of ``metrics`` that only wanted a
score de-TOASTed it. The workers no longer write the copies
(``tasks._judge_call_details``); this migration removes them from the rows
already written.

Lossless by construction: for each metric blob of a row, ``details.raw_output``
is removed only when it equals the row's ``raw_output`` column (or is the
empty string while the column is NULL or empty), and a key of
``details.call_metadata`` only when it equals its column (``response_time_ms``
is ``latency_ms``). ``error_type`` stays in the blob, where the missing-only
retry check reads it. Every other key of ``details`` and of ``call_metadata``
(temperature, retries, provider, billing ids, reasoning effort) is kept.

Operational note: the rewrite runs outside the migration transaction
(``autocommit_block``), like migration 194's fill: 2000 heap blocks of
``task_evaluations`` per statement, each its own short transaction, writing
only rows whose blob changes. Writers are not blocked beyond the row locks
of the batch in flight. A catch-up pass covers rows written meanwhile by a
worker of the previous release. The freed space is reused by later writes;
returning it to the operating system needs a ``VACUUM FULL``, which is an
operator step, not part of this migration.

Idempotent: a second run finds nothing left to remove. Downgrade is a no-op:
the removed values are still in the columns.

Revision ID: 203_task_evaluation_judge_output_dedup
Revises: 202_lti_grade_sync_claim
Create Date: 2026-12-31
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "203_task_evaluation_judge_output_dedup"
down_revision = "202_lti_grade_sync_claim"
branch_labels = None
depends_on = None

# Batched rewrite in an autocommit block: keeps the 5 s lock_timeout but gets
# no 60 s statement_timeout (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

FILL_BLOCKS = 2000

# The metrics blob of row ``t`` without the copies of the row's columns. For
# each metric blob ``e.v`` with a ``details`` object: ``details.raw_output``
# goes when it equals the column (``d``), then the keys of
# ``details.call_metadata`` that equal their columns.
_CLEAN_METRICS = """
(
    SELECT jsonb_object_agg(
        e.k,
        CASE
            WHEN jsonb_typeof(e.v) = 'object' AND jsonb_typeof(e.v -> 'details') = 'object'
            THEN jsonb_set(e.v, '{details}', (
                SELECT CASE
                    WHEN jsonb_typeof(d.details -> 'call_metadata') = 'object'
                    THEN jsonb_set(
                        d.details,
                        '{call_metadata}',
                        (d.details -> 'call_metadata') - ARRAY(
                            SELECT c.k
                            FROM (VALUES
                                ('seed', to_jsonb(t.seed)),
                                ('finish_reason', to_jsonb(t.finish_reason)),
                                ('truncated', to_jsonb(t.truncated)),
                                ('refusal', to_jsonb(t.refusal)),
                                ('response_time_ms', to_jsonb(t.latency_ms)),
                                ('input_tokens', to_jsonb(t.input_tokens)),
                                ('output_tokens', to_jsonb(t.output_tokens))
                            ) AS c(k, col)
                            WHERE (d.details -> 'call_metadata') -> c.k
                                  = COALESCE(c.col, 'null'::jsonb)
                        )
                    )
                    ELSE d.details
                END
                FROM (
                    SELECT CASE
                        WHEN (e.v -> 'details') ? 'raw_output'
                         AND (
                             (e.v -> 'details' -> 'raw_output')
                                 = COALESCE(to_jsonb(t.raw_output), 'null'::jsonb)
                             OR ((e.v -> 'details' -> 'raw_output') = '""'::jsonb
                                 AND COALESCE(t.raw_output, '') = '')
                         )
                        THEN (e.v -> 'details') - 'raw_output'
                        ELSE e.v -> 'details'
                    END AS details
                ) AS d
            ))
            ELSE e.v
        END
    )
    FROM jsonb_each(t.metrics) AS e(k, v)
)
"""

# Rows that may carry a copy: some metric blob has details.raw_output or
# details.call_metadata.
_CANDIDATE = (
    "jsonb_typeof(t.metrics) = 'object' AND jsonb_path_exists(t.metrics, "
    "'$.* ? (exists(@.details.raw_output) || exists(@.details.call_metadata))')"
)

_UPDATE_SELECT = (
    """
UPDATE task_evaluations te
SET metrics = s.metrics
FROM (
    SELECT t.id, """
    + _CLEAN_METRICS
    + """ AS metrics, t.metrics AS old_metrics
    FROM task_evaluations t
    WHERE {where} AND """
    + _CANDIDATE
    + """
) s
WHERE te.id = s.id AND s.metrics IS DISTINCT FROM s.old_metrics
"""
)

FILL_SQL = _UPDATE_SELECT.replace(
    "{where}",
    "t.ctid >= CAST('(' || CAST(:first AS text) || ',0)' AS tid)\n"
    "      AND t.ctid < CAST('(' || CAST(:last AS text) || ',0)' AS tid)",
)
CATCH_UP_SQL = _UPDATE_SELECT.replace(
    "{where}", "(t.created_at >= :since OR t.updated_at >= :since)"
)


def dedup(bind, blocks: int = FILL_BLOCKS) -> int:
    """Remove the column copies from every task evaluation, ``blocks`` heap
    blocks per statement, then from the rows created or updated since the
    pass began. Returns the number of rows rewritten. On an autocommit
    connection each batch commits on its own."""
    since = bind.execute(text("SELECT now() - interval '5 minutes'")).scalar()
    end = int(
        bind.execute(
            text(
                "SELECT pg_relation_size('task_evaluations') / "
                "current_setting('block_size')::int"
            )
        ).scalar()
    )
    written = 0
    for first in range(0, end + 1, blocks):
        result = bind.execute(text(FILL_SQL), {"first": first, "last": first + blocks})
        written += max(result.rowcount or 0, 0)
    result = bind.execute(text(CATCH_UP_SQL), {"since": since})
    written += max(result.rowcount or 0, 0)
    return written


def upgrade() -> None:
    with op.get_context().autocommit_block():
        written = dedup(op.get_bind())
    logger.info("task_evaluations: removed judge output copies from %s rows", written)


def downgrade() -> None:
    # Nothing to restore: every removed value is still in its column.
    pass
