"""Judge rows stop storing their raw answer twice

An LLM judge row keeps the judge's raw answer and the call telemetry in its
own columns (``task_evaluations.raw_output``, ``seed``, ``finish_reason``,
``truncated``, ``refusal``, ``latency_ms``, ``input_tokens``,
``output_tokens``; migration 040). The row builders also copied them into
the metrics blob, as ``<metric>.details.raw_output`` and under
``<metric>.details.call_metadata`` (multi-dimension judges), or as
``_raw_output`` and ``_call_metadata`` of the judge answer a single-score
judge stores whole (under ``<metric>_response`` or ``<metric>_details``,
recognised by its ``_call_metadata`` object). Nearly every judge row therefore
held the 10-30 KB answer twice, and every reader of ``metrics`` that only
wanted a score de-TOASTed it. The workers no longer write the copies
(``tasks._judge_call_details``, ``tasks._judge_response_blob``); this
migration removes them from the rows already written.

Lossless by construction: in both places, the raw answer is removed only
when it equals the row's ``raw_output`` column (or is the empty string while
the column is NULL or empty), and a call metadata key only when it equals its
column (``response_time_ms`` is ``latency_ms``). ``error_type`` stays in the
blob, where the missing-only retry check reads it. Every other key (temperature,
retries, provider, billing ids, reasoning effort) is kept.
Only rows with a filled call column are read (a heap-only check, so the
blobs of deterministic metric rows stay untouched); a row whose call
columns are all NULL could only hold empty copies.

Operational note: the rewrite runs outside the migration transaction
(``autocommit_block``), like migration 194's fill: 2000 heap blocks of
``task_evaluations`` per statement, each its own short transaction, writing
only rows whose blob changes. Writers are not blocked beyond the row locks
of the batch in flight. A row another transaction changes between a batch's
read and its write is skipped rather than overwritten with the blob computed
from the older version (the write requires the row's ``xmin`` to be the one
read), so no concurrent write is lost. A catch-up pass covers rows written
meanwhile by a worker of the previous release, and the skipped rows. On a copy shaped like production (730k
task evaluations, 80k judge rows with a 14 KB answer in both places, 490 MB
of judge metrics) the migration took 83 s and left 120 MB; the migration
job's limit is 300 s. A run cut short keeps the batches it committed, and
the next run only reads those rows again. The freed space is reused by later writes;
returning it to the operating system needs a ``VACUUM FULL``, which is an
operator step, not part of this migration.

Idempotent: a second run finds nothing left to remove. Downgrade is a no-op:
the removed values are still in the columns.

Revision ID: 203_task_evaluation_judge_output_dedup
Revises: 202_bug_report_delivery_claim
Create Date: 2026-12-31
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "203_task_evaluation_judge_output_dedup"
down_revision = "202_bug_report_delivery_claim"
branch_labels = None
depends_on = None

# Batched rewrite in an autocommit block: keeps the 5 s lock_timeout but gets
# no 60 s statement_timeout (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

FILL_BLOCKS = 2000

# The metrics blob ``m`` of a row without the copies of the row's columns,
# NULL when it has none. ``cols`` holds the call columns under their
# call_metadata names (``response_time_ms`` is ``latency_ms``). For each
# metric blob with a ``details`` object, ``details.raw_output`` goes when it
# equals ``raw`` (or is "" while ``raw`` is NULL or empty), then each key of
# ``details.call_metadata`` that equals its column; the same for
# ``_raw_output`` and ``_call_metadata`` of each metric blob that is a
# judge answer stored whole (one with a ``_call_metadata`` object, whatever
# its key). A session-local
# function, so every piece is computed once per row (the same as one SQL
# expression rebuilt the 10-30 KB details about ten times per row).
STRIP_FUNCTION = """
CREATE OR REPLACE FUNCTION pg_temp.task_evaluation_strip_judge_copies(
    m jsonb, raw text, cols jsonb
) RETURNS jsonb LANGUAGE plpgsql IMMUTABLE AS $fn$
DECLARE
    metric text;
    blob jsonb;
    details jsonb;
    call jsonb;
    col text;
    raw_json jsonb := COALESCE(to_jsonb(raw), 'null'::jsonb);
    result jsonb := '{}'::jsonb;
    changed boolean := false;
BEGIN
    FOR metric, blob IN SELECT * FROM jsonb_each(m) LOOP
        IF jsonb_typeof(blob) = 'object' AND jsonb_typeof(blob -> '_call_metadata') = 'object' THEN
            IF blob ? '_raw_output' AND (
                blob -> '_raw_output' = raw_json
                OR (blob -> '_raw_output' = '""'::jsonb AND COALESCE(raw, '') = '')
            ) THEN
                blob := blob - '_raw_output';
                changed := true;
            END IF;
            call := blob -> '_call_metadata';
            FOR col IN SELECT jsonb_object_keys(cols) LOOP
                IF call ? col AND call -> col = cols -> col THEN
                    call := call - col;
                    changed := true;
                END IF;
            END LOOP;
            blob := jsonb_set(blob, '{_call_metadata}', call);
        ELSIF jsonb_typeof(blob) = 'object' AND jsonb_typeof(blob -> 'details') = 'object' THEN
            details := blob -> 'details';
            IF details ? 'raw_output' AND (
                details -> 'raw_output' = raw_json
                OR (details -> 'raw_output' = '""'::jsonb AND COALESCE(raw, '') = '')
            ) THEN
                details := details - 'raw_output';
                changed := true;
            END IF;
            call := details -> 'call_metadata';
            IF jsonb_typeof(call) = 'object' THEN
                FOR col IN SELECT jsonb_object_keys(cols) LOOP
                    IF call ? col AND call -> col = cols -> col THEN
                        call := call - col;
                        changed := true;
                    END IF;
                END LOOP;
                details := jsonb_set(details, '{call_metadata}', call);
            END IF;
            blob := jsonb_set(blob, '{details}', details);
        END IF;
        result := result || jsonb_build_object(metric, blob);
    END LOOP;
    IF changed THEN
        RETURN result;
    END IF;
    RETURN NULL;
END;
$fn$
"""

# Rows that may carry a copy: a call column is filled (checked on the heap
# tuple alone, so the metrics blob of the many rows of deterministic metrics
# is never read) and some metric blob has details.raw_output,
# details.call_metadata, _raw_output or _call_metadata. A row with every call column NULL can only hold
# empty copies and is left as it is.
_CANDIDATE = (
    "(t.raw_output IS NOT NULL OR t.input_tokens IS NOT NULL "
    "OR t.output_tokens IS NOT NULL OR t.latency_ms IS NOT NULL "
    "OR t.seed IS NOT NULL OR t.finish_reason IS NOT NULL) "
    "AND jsonb_typeof(t.metrics) = 'object' AND jsonb_path_exists(t.metrics, "
    "'$.* ? (exists(@.details.raw_output) || exists(@.details.call_metadata) "
    "|| exists(@._raw_output) || exists(@._call_metadata))')"
)

# The cleaned blobs of a batch are computed first (materialized), then only
# the rows with a copy are written, and only while they are the version read:
# a row another transaction updated in between fails the ``xmin`` check of
# the write's recheck and keeps that transaction's blob.
_UPDATE_SELECT = (
    """
WITH s AS MATERIALIZED (
    SELECT t.id, t.xmin AS x, pg_temp.task_evaluation_strip_judge_copies(
        t.metrics,
        t.raw_output,
        jsonb_build_object(
            'seed', t.seed,
            'finish_reason', t.finish_reason,
            'truncated', t.truncated,
            'refusal', t.refusal,
            'response_time_ms', t.latency_ms,
            'input_tokens', t.input_tokens,
            'output_tokens', t.output_tokens
        )
    ) AS metrics
    FROM task_evaluations t
    WHERE {where} AND """
    + _CANDIDATE
    + """
)
UPDATE task_evaluations te
SET metrics = s.metrics
FROM s
WHERE te.id = s.id AND te.xmin = s.x AND s.metrics IS NOT NULL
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
    bind.execute(text(STRIP_FUNCTION))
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
