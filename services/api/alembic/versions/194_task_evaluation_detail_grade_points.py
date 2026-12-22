"""The ``details.grade_points`` of every grading in the mirror, for the hourly leaderboard

The hourly ``recompute_aggregates`` lifts ``<metric>.details.grade_points``
into a ``<metric>_grade_points`` leaderboard metric for rows that lack the
flat key (older judge rows). ``details`` lives only in the metrics blob, so
the recompute read the TOASTed ``task_evaluations.metrics`` of every task
evaluation every hour. With this column it reads only the narrow mirror
``task_evaluation_metric_keys``: ``metrics_lite`` for the values and
``detail_grade_points`` for the lift.

``task_evaluation_metric_keys.detail_grade_points`` (``JSONB``, NULL): the
new SQL function ``task_evaluation_detail_grade_points(metrics)``, which
returns ``{metric: points}`` for every metric whose ``details.grade_points``
is a JSON number, NULL when none is. The mirror's trigger now also writes
it. ``metrics_lite`` itself is unchanged, so no other reader of the mirror
sees a difference. The statements are the same as
``models.TASK_EVALUATION_DETAIL_GRADE_POINTS_FUNCTION`` and
``TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION`` (kept verbatim here because a
migration never imports the shared modules).

Operational note: the schema step is catalog-only (a nullable column, a
function, the trigger function replaced; 5 s lock_timeout, retried by
env.py). The fill then runs outside that transaction (``autocommit_block``)
like migration 170's: 2000 heap blocks of ``task_evaluations`` per short
transaction, writing the column of the mirror rows whose value differs
from what the function computes. It reads every metrics blob once (on a dev
copy with 547k task evaluations about 100 s, 80k rows written). A row a
writer changes meanwhile gets its value from the trigger; a catch-up pass
recomputes the rows created or updated since the fill began.

Idempotent: every step is guarded or recomputes (IF NOT EXISTS, OR
REPLACE, the fill only of differing rows), so a database built from the
models and a re-run after an interrupted migration are both safe.

Revision ID: 194_task_evaluation_detail_grade_points
Revises: 193_task_schedule
Create Date: 2026-12-15
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "194_task_evaluation_detail_grade_points"
down_revision = "193_task_schedule"
branch_labels = None
depends_on = None

# Batched fills and CONCURRENTLY index builds in autocommit blocks: every step
# keeps the 5 s lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

FILL_BLOCKS = 2000

_ADD_COLUMN = (
    "ALTER TABLE task_evaluation_metric_keys "
    "ADD COLUMN IF NOT EXISTS detail_grade_points JSONB"
)
_DETAIL_GRADE_POINTS_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_detail_grade_points(m jsonb) RETURNS jsonb AS $fn$
    SELECT jsonb_object_agg(k, v -> 'details' -> 'grade_points')
    FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
    WHERE jsonb_typeof(v -> 'details' -> 'grade_points') = 'number'
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
_SYNC_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_metric_keys_sync() RETURNS trigger AS $fn$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        TRUNCATE task_evaluation_metric_keys;
        RETURN NULL;
    END IF;
    IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND NEW.id IS DISTINCT FROM OLD.id) THEN
        DELETE FROM task_evaluation_metric_keys WHERE task_evaluation_id = OLD.id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        INSERT INTO task_evaluation_metric_keys (
            task_evaluation_id, evaluation_id, annotation_id, generation_id,
            evaluation_config_id, metric_keys, task_id, field_name, created_at,
            metrics_lite, review_status, has_result, grading_origin, gap_fill_only,
            detail_grade_points
        ) VALUES (
            NEW.id, NEW.evaluation_id, NEW.annotation_id, NEW.generation_id,
            NEW.evaluation_config_id, task_evaluation_metric_keys(NEW.metrics),
            NEW.task_id, NEW.field_name, NEW.created_at,
            task_evaluation_metrics_lite(NEW.metrics),
            task_evaluation_review_status(NEW.metrics),
            task_evaluation_has_result(NEW.metrics),
            NEW.grading_origin,
            task_evaluation_gap_fill_only(NEW.grading_origin, NEW.metrics),
            task_evaluation_detail_grade_points(NEW.metrics)
        )
        ON CONFLICT (task_evaluation_id) DO UPDATE SET
            evaluation_id = EXCLUDED.evaluation_id,
            annotation_id = EXCLUDED.annotation_id,
            generation_id = EXCLUDED.generation_id,
            evaluation_config_id = EXCLUDED.evaluation_config_id,
            metric_keys = EXCLUDED.metric_keys,
            task_id = EXCLUDED.task_id,
            field_name = EXCLUDED.field_name,
            created_at = EXCLUDED.created_at,
            metrics_lite = EXCLUDED.metrics_lite,
            review_status = EXCLUDED.review_status,
            has_result = EXCLUDED.has_result,
            grading_origin = EXCLUDED.grading_origin,
            gap_fill_only = EXCLUDED.gap_fill_only,
            detail_grade_points = EXCLUDED.detail_grade_points;
    END IF;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
# Migration 171's sync function, restored by downgrade().
_SYNC_FUNCTION_171 = """
CREATE OR REPLACE FUNCTION task_evaluation_metric_keys_sync() RETURNS trigger AS $fn$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        TRUNCATE task_evaluation_metric_keys;
        RETURN NULL;
    END IF;
    IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND NEW.id IS DISTINCT FROM OLD.id) THEN
        DELETE FROM task_evaluation_metric_keys WHERE task_evaluation_id = OLD.id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        INSERT INTO task_evaluation_metric_keys (
            task_evaluation_id, evaluation_id, annotation_id, generation_id,
            evaluation_config_id, metric_keys, task_id, field_name, created_at,
            metrics_lite, review_status, has_result, grading_origin, gap_fill_only
        ) VALUES (
            NEW.id, NEW.evaluation_id, NEW.annotation_id, NEW.generation_id,
            NEW.evaluation_config_id, task_evaluation_metric_keys(NEW.metrics),
            NEW.task_id, NEW.field_name, NEW.created_at,
            task_evaluation_metrics_lite(NEW.metrics),
            task_evaluation_review_status(NEW.metrics),
            task_evaluation_has_result(NEW.metrics),
            NEW.grading_origin,
            task_evaluation_gap_fill_only(NEW.grading_origin, NEW.metrics)
        )
        ON CONFLICT (task_evaluation_id) DO UPDATE SET
            evaluation_id = EXCLUDED.evaluation_id,
            annotation_id = EXCLUDED.annotation_id,
            generation_id = EXCLUDED.generation_id,
            evaluation_config_id = EXCLUDED.evaluation_config_id,
            metric_keys = EXCLUDED.metric_keys,
            task_id = EXCLUDED.task_id,
            field_name = EXCLUDED.field_name,
            created_at = EXCLUDED.created_at,
            metrics_lite = EXCLUDED.metrics_lite,
            review_status = EXCLUDED.review_status,
            has_result = EXCLUDED.has_result,
            grading_origin = EXCLUDED.grading_origin,
            gap_fill_only = EXCLUDED.gap_fill_only;
    END IF;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""

# Update the mirror rows of the selected task evaluations whose column
# differs from what the function computes.
_UPDATE_SELECT = """
UPDATE task_evaluation_metric_keys k
SET detail_grade_points = s.detail_grade_points
FROM (
    SELECT te.id,
           task_evaluation_detail_grade_points(te.metrics) AS detail_grade_points
    FROM task_evaluations te
    {where}
) s
WHERE k.task_evaluation_id = s.id
  AND k.detail_grade_points IS DISTINCT FROM s.detail_grade_points
"""
_FILL_SQL = _UPDATE_SELECT.replace(
    "{where}",
    "WHERE te.ctid >= CAST('(' || CAST(:first AS text) || ',0)' AS tid)\n"
    "      AND te.ctid < CAST('(' || CAST(:last AS text) || ',0)' AS tid)",
)
_CATCH_UP_SQL = _UPDATE_SELECT.replace(
    "{where}",
    "WHERE te.created_at >= :since OR te.updated_at >= :since",
)


def add_schema() -> None:
    """Column, function and trigger function: catalog-only, inside the
    migration transaction."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_ADD_COLUMN)
    op.execute(_DETAIL_GRADE_POINTS_FUNCTION)
    op.execute(_SYNC_FUNCTION)


def fill(bind, blocks: int = FILL_BLOCKS) -> int:
    """Bring ``detail_grade_points`` of every mirror row in line with its
    task evaluation, ``blocks`` heap blocks per statement, then catch up the
    rows created or updated since the fill began. Returns the number of rows
    written. On an autocommit connection each batch commits on its own."""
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
        result = bind.execute(text(_FILL_SQL), {"first": first, "last": first + blocks})
        written += max(result.rowcount or 0, 0)
    result = bind.execute(text(_CATCH_UP_SQL), {"since": since})
    written += max(result.rowcount or 0, 0)
    return written


def upgrade() -> None:
    add_schema()
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        written = fill(bind)
        bind.execute(text("ANALYZE task_evaluation_metric_keys"))
    logger.info("task_evaluation_metric_keys: %s rows got detail_grade_points", written)


def downgrade() -> None:
    op.execute(_SYNC_FUNCTION_171)
    op.execute(
        "ALTER TABLE task_evaluation_metric_keys DROP COLUMN IF EXISTS detail_grade_points"
    )
    op.execute("DROP FUNCTION IF EXISTS task_evaluation_detail_grade_points(jsonb)")
