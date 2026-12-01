"""How a grading of a submitted answer came about, so a batch run never replaces a student's grade

``task_evaluations.grading_origin`` (``VARCHAR(16)``, NULL): ``submit`` for
the grading on submit, ``regrade`` for an explicit re-grade run and
``batch`` for a plain batch run ("Evaluation starten", research runs), on
the rows of a submitted answer; a run's finalize later turns the batch row
that filled a gap into ``gap_fill`` (core 2.101, no schema of its own). A model generation's row, a human grading
and every row written before this migration stay NULL and rank as before.

The mirror ``task_evaluation_metric_keys`` gets ``grading_origin`` and
``gap_fill_only`` (``BOOLEAN NOT NULL DEFAULT false``): the new SQL function
``task_evaluation_gap_fill_only(origin, metrics)`` (twin of
``current_scores.gap_fill_only``), true for a ``batch`` row a teacher has not
released. Such a row ranks below every on-submit and re-grade row of its
cell (``current_scores``): it is the current grading only where no other
row with a result exists, a gap the batch run filled. The statements are the
same as ``models.TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION``,
``TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION`` and
``TASK_EVALUATION_METRIC_KEYS_ROW_TRIGGER`` (kept verbatim here because a
migration never imports the shared modules); the row trigger now also fires
on an update of ``grading_origin``.

No backfill: no existing row has an origin, so every mirror row is already
right (NULL, false). Catalog-only (two nullable or constant-default
columns, a function, the trigger function and trigger replaced; 5 s
lock_timeout, retried by env.py).

Idempotent (IF NOT EXISTS, OR REPLACE), so a database built from the models
and a re-run are both safe.

Revision ID: 171_grading_origin
Revises: 170_grading_release_mode
Create Date: 2026-12-01
"""

from alembic import op

revision = "171_grading_origin"
down_revision = "170_grading_release_mode"
branch_labels = None
depends_on = None

_ADD_COLUMNS = (
    "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS grading_origin VARCHAR(16)",
    """
ALTER TABLE task_evaluation_metric_keys
    ADD COLUMN IF NOT EXISTS grading_origin VARCHAR(16),
    ADD COLUMN IF NOT EXISTS gap_fill_only BOOLEAN NOT NULL DEFAULT false
""",
)
_GAP_FILL_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_gap_fill_only(origin varchar, m jsonb)
RETURNS boolean AS $fn$
    SELECT COALESCE(origin = 'batch', false) AND NOT EXISTS (
        SELECT 1
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v),
        LATERAL (
            SELECT v -> 'details' AS d
            UNION ALL
            SELECT v WHERE right(k, 8) = '_details'
        ) x
        WHERE jsonb_typeof(v) = 'object'
          AND jsonb_typeof(x.d) = 'object'
          AND jsonb_typeof(x.d -> 'review') = 'object'
          AND x.d -> 'review' ->> 'status' = 'released'
          AND x.d -> 'review' ->> 'released_by' = 'teacher'
    )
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
_ROW_TRIGGER = """
CREATE OR REPLACE TRIGGER trg_task_evaluation_metric_keys
AFTER INSERT OR DELETE OR UPDATE OF
    id, evaluation_id, annotation_id, generation_id, evaluation_config_id, metrics,
    task_id, field_name, created_at, grading_origin
ON task_evaluations
FOR EACH ROW EXECUTE FUNCTION task_evaluation_metric_keys_sync()
"""
# Migration 170's sync function and migration 139's trigger, restored by
# downgrade().
_SYNC_FUNCTION_170 = """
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
            metrics_lite, review_status, has_result
        ) VALUES (
            NEW.id, NEW.evaluation_id, NEW.annotation_id, NEW.generation_id,
            NEW.evaluation_config_id, task_evaluation_metric_keys(NEW.metrics),
            NEW.task_id, NEW.field_name, NEW.created_at,
            task_evaluation_metrics_lite(NEW.metrics),
            task_evaluation_review_status(NEW.metrics),
            task_evaluation_has_result(NEW.metrics)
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
            has_result = EXCLUDED.has_result;
    END IF;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
_ROW_TRIGGER_139 = """
CREATE OR REPLACE TRIGGER trg_task_evaluation_metric_keys
AFTER INSERT OR DELETE OR UPDATE OF
    id, evaluation_id, annotation_id, generation_id, evaluation_config_id, metrics,
    task_id, field_name, created_at
ON task_evaluations
FOR EACH ROW EXECUTE FUNCTION task_evaluation_metric_keys_sync()
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for statement in _ADD_COLUMNS:
        op.execute(statement)
    op.execute(_GAP_FILL_ONLY_FUNCTION)
    op.execute(_SYNC_FUNCTION)
    op.execute(_ROW_TRIGGER)


def downgrade() -> None:
    op.execute(_ROW_TRIGGER_139)
    op.execute(_SYNC_FUNCTION_170)
    op.execute(
        "ALTER TABLE task_evaluation_metric_keys "
        "DROP COLUMN IF EXISTS grading_origin, DROP COLUMN IF EXISTS gap_fill_only"
    )
    op.execute("DROP FUNCTION IF EXISTS task_evaluation_gap_fill_only(varchar, jsonb)")
    op.execute("ALTER TABLE task_evaluations DROP COLUMN IF EXISTS grading_origin")
