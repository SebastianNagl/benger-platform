"""One release mode per project, and the release state of every grading in the mirror

Two parts, one rule: a grading that waits for a teacher's release is never
the current grading of its cell, and whether gradings wait is one choice
per project.

``projects.grading_release_mode`` (``VARCHAR(16)``, NULL or ``immediate`` /
``review``, CHECK ``ck_projects_grading_release_mode``): whether the
automatic gradings of a submitted answer are released at once or wait for a
teacher, for every method of the project, first gradings and re-gradings
alike (``grading_basis.project_release_mode``). Until now each config chose
for itself (``metric_parameters.auto_release``), and a re-grade always
waited as a draft.

Backfill, exact: every project with at least one enabled automatic config
(a method a person does not grade, i.e. not ``korrektur_*``) gets the mode
its configs imply, by the rule of ``grading_basis.release_mode_from_configs``
(kept verbatim here because a migration never imports the shared modules):
a config holds when ``auto_release`` is exactly ``false``, or, for
``llm_judge_feedback``, when it is not exactly ``true``. A project whose
automatic configs all hold becomes ``review``, all release ``immediate``,
and a project with both (mixed) ``review``; the log line names the counts
per mode and the number of mixed projects made ``review``, to check after
deploy. A project that already has a mode keeps it; one without automatic
configs stays NULL and follows its configs. No grading row is changed: a
grade a student already received (released, or never held) stays visible
and current, and only gradings written after the migration follow the
project's mode.

``task_evaluation_metric_keys.review_status`` (``VARCHAR``, NULL for a row
never held, ``released``, else the waiting status) and ``has_result``
(``BOOLEAN NOT NULL DEFAULT false``: a score or a successful feedback-only
judge result): what ``current_scores`` needs from the ``details`` the lite
metrics drop, so the readers of the mirror rank a row exactly as the
readers of the full metrics do. Both come from the new SQL functions
``task_evaluation_review_status(jsonb)`` and
``task_evaluation_has_result(jsonb)`` (twins of
``metric_filters.row_review_status`` and ``current_scores.row_has_score``),
which the mirror's trigger now also writes. The statements are the same as
``models.TASK_EVALUATION_REVIEW_STATUS_FUNCTION``,
``TASK_EVALUATION_HAS_RESULT_FUNCTION`` and
``TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION``.

Operational note: the schema step is catalog-only (a nullable column, a
column with a constant default, a CHECK on the small ``projects`` table,
function and trigger replacement; 5 s lock_timeout, retried by env.py). The
mirror fill then runs outside that transaction (``autocommit_block``) like
migration 139's: 2000 heap blocks of ``task_evaluations`` per short
transaction, updating the mirror rows whose two columns differ from what
the functions compute. It reads every metrics blob once (about 3 minutes
per million task evaluations). A row a writer changed meanwhile gets its
values from the trigger; a catch-up pass recomputes the rows created or
updated since the fill began, which covers a writer whose statement still
ran the old trigger function and a fill batch that read a row just before
a writer changed it.

Idempotent: every step is guarded or recomputes (IF NOT EXISTS, OR
REPLACE, the constraint check, the backfill only of NULL modes, the fill
only of differing rows), so a database built from the models and a re-run
after an interrupted migration are both safe.

Revision ID: 170_grading_release_mode
Revises: 169_grading_review_event_people
Create Date: 2026-11-30
"""

import json
import logging
from typing import Any, Mapping, Optional

from sqlalchemy import text

from alembic import op

revision = "170_grading_release_mode"
down_revision = "169_grading_review_event_people"
branch_labels = None
depends_on = None

# Batched fills and CONCURRENTLY index builds in autocommit blocks: every step
# keeps the 5 s lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

FILL_BLOCKS = 2000
IMMEDIATE = "immediate"
REVIEW = "review"
_AUTO_RELEASE = "auto_release"
_HOLD_BY_DEFAULT = frozenset({"llm_judge_feedback"})
_CONSTRAINT = "ck_projects_grading_release_mode"

_ADD_PROJECT_COLUMN = "ALTER TABLE projects ADD COLUMN IF NOT EXISTS grading_release_mode VARCHAR(16)"
_ADD_CONSTRAINT = (
    f"ALTER TABLE projects ADD CONSTRAINT {_CONSTRAINT} CHECK "
    "(grading_release_mode IS NULL OR grading_release_mode IN ('immediate', 'review'))"
)
_ADD_MIRROR_COLUMNS = """
ALTER TABLE task_evaluation_metric_keys
    ADD COLUMN IF NOT EXISTS review_status VARCHAR,
    ADD COLUMN IF NOT EXISTS has_result BOOLEAN NOT NULL DEFAULT false
"""
_REVIEW_STATUS_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_review_status(m jsonb) RETURNS varchar AS $fn$
    WITH d AS (
        SELECT v -> 'details' AS details
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
        WHERE jsonb_typeof(v) = 'object' AND jsonb_typeof(v -> 'details') = 'object'
        UNION ALL
        SELECT v
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
        WHERE jsonb_typeof(v) = 'object' AND right(k, 8) = '_details'
    ), s AS (
        SELECT CASE
            WHEN jsonb_typeof(details -> 'review') = 'object'
                 AND COALESCE(jsonb_typeof(details -> 'review' -> 'status'), 'null') <> 'null'
            THEN CASE WHEN jsonb_typeof(details -> 'review' -> 'status') = 'string'
                      THEN details -> 'review' ->> 'status' ELSE 'draft' END
            WHEN details -> 'feedback_only' = 'true'::jsonb THEN 'draft'
        END AS status
        FROM d
    )
    SELECT COALESCE(
        (SELECT min(status COLLATE "C") FROM s WHERE status <> 'released'),
        (SELECT 'released' FROM s WHERE status = 'released' LIMIT 1)
    )
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
_HAS_RESULT_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_has_result(m jsonb) RETURNS boolean AS $fn$
    SELECT COALESCE(bool_or(
        k <> 'error' AND (
            jsonb_typeof(v) = 'number'
            OR (jsonb_typeof(v) = 'object' AND (
                jsonb_typeof(v -> 'value') = 'number'
                OR (jsonb_typeof(v -> 'details') = 'object'
                    AND v -> 'details' -> 'feedback_only' = 'true'::jsonb
                    AND (v -> 'error' IS NULL OR v -> 'error' IN (
                        'null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb,
                        '[]'::jsonb, '{}'::jsonb)))
                OR (right(k, 9) <> '_response' AND (
                    jsonb_typeof(v -> 'total_score') = 'number'
                    OR jsonb_typeof(v -> 'score') = 'number'
                    OR (jsonb_typeof(v -> 'value') = 'object' AND jsonb_typeof(
                        v -> 'value' -> NULLIF(CASE
                            WHEN v -> 'primary_metric_key' IS NULL OR v -> 'primary_metric_key' IN (
                                'null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb,
                                '[]'::jsonb, '{}'::jsonb)
                            THEN (SELECT key FROM jsonb_object_keys(v -> 'value') AS key LIMIT 1)
                            WHEN jsonb_typeof(v -> 'primary_metric_key') = 'string'
                            THEN v ->> 'primary_metric_key'
                        END, '')) = 'number')
                ))
            ))
        )), false)
    FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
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
# Migration 139's sync function, restored by downgrade().
_SYNC_FUNCTION_139 = """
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
            metrics_lite
        ) VALUES (
            NEW.id, NEW.evaluation_id, NEW.annotation_id, NEW.generation_id,
            NEW.evaluation_config_id, task_evaluation_metric_keys(NEW.metrics),
            NEW.task_id, NEW.field_name, NEW.created_at,
            task_evaluation_metrics_lite(NEW.metrics)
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
            metrics_lite = EXCLUDED.metrics_lite;
    END IF;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""

# Update the mirror rows of the selected task evaluations whose new columns
# differ from what the functions compute.
_UPDATE_SELECT = """
UPDATE task_evaluation_metric_keys k
SET review_status = s.review_status, has_result = s.has_result
FROM (
    SELECT te.id,
           task_evaluation_review_status(te.metrics) AS review_status,
           task_evaluation_has_result(te.metrics) AS has_result
    FROM task_evaluations te
    {where}
) s
WHERE k.task_evaluation_id = s.id
  AND (k.review_status IS DISTINCT FROM s.review_status
       OR k.has_result IS DISTINCT FROM s.has_result)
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


def _has_constraint(bind, name: str) -> bool:
    return bool(
        bind.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": name}
        ).scalar()
    )


def add_schema() -> None:
    """Columns, constraint, functions and trigger function: catalog-only,
    inside the migration transaction."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_ADD_PROJECT_COLUMN)
    if not _has_constraint(op.get_bind(), _CONSTRAINT):
        op.execute(_ADD_CONSTRAINT)
    op.execute(_ADD_MIRROR_COLUMNS)
    op.execute(_REVIEW_STATUS_FUNCTION)
    op.execute(_HAS_RESULT_FUNCTION)
    op.execute(_SYNC_FUNCTION)


def _configs(evaluation_config: Any) -> list:
    if isinstance(evaluation_config, str):
        try:
            evaluation_config = json.loads(evaluation_config)
        except ValueError:
            return []
    if isinstance(evaluation_config, Mapping):
        evaluation_config = evaluation_config.get("evaluation_configs")
    if not isinstance(evaluation_config, list):
        return []
    return [
        c for c in evaluation_config
        if isinstance(c, Mapping) and c.get("enabled", True) is not False
    ]


def _is_automatic(config: Mapping[str, Any]) -> bool:
    metric = config.get("metric")
    return isinstance(metric, str) and bool(metric) and not metric.startswith("korrektur_")


def config_holds(config: Mapping[str, Any]) -> bool:
    """``grading_basis.holds_first_grading`` for an automatic config."""
    params = config.get("metric_parameters")
    value = params.get(_AUTO_RELEASE) if isinstance(params, Mapping) else None
    if config.get("metric") in _HOLD_BY_DEFAULT:
        return value is not True
    return value is False


def backfill_mode(evaluation_config: Any) -> Optional[str]:
    """The mode a project's configs imply, None without automatic configs."""
    automatic = [c for c in _configs(evaluation_config) if _is_automatic(c)]
    if not automatic:
        return None
    return REVIEW if any(config_holds(c) for c in automatic) else IMMEDIATE


def is_mixed(evaluation_config: Any) -> bool:
    holds = {config_holds(c) for c in _configs(evaluation_config) if _is_automatic(c)}
    return holds == {True, False}


def backfill_projects(bind) -> dict:
    """Store the implied mode on every project without one. Returns the
    counts per mode and of mixed projects (made ``review``)."""
    rows = bind.execute(
        text(
            "SELECT id, evaluation_config FROM projects "
            "WHERE grading_release_mode IS NULL AND evaluation_config IS NOT NULL"
        )
    ).all()
    counts = {IMMEDIATE: 0, REVIEW: 0, "mixed": 0}
    for project_id, evaluation_config in rows:
        mode = backfill_mode(evaluation_config)
        if mode is None:
            continue
        counts[mode] += 1
        if is_mixed(evaluation_config):
            counts["mixed"] += 1
        bind.execute(
            text(
                "UPDATE projects SET grading_release_mode = :mode "
                "WHERE id = :id AND grading_release_mode IS NULL"
            ),
            {"mode": mode, "id": project_id},
        )
    return counts


def fill(bind, blocks: int = FILL_BLOCKS) -> int:
    """Bring ``review_status`` and ``has_result`` of every mirror row in line
    with its task evaluation, ``blocks`` heap blocks per statement, then
    catch up the rows created or updated since the fill began. Returns the
    number of rows written. On an autocommit connection each batch commits
    on its own."""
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
    counts = backfill_projects(op.get_bind())
    logger.info(
        "grading_release_mode backfilled: %s immediate, %s review (of which %s with "
        "mixed configs, made review)",
        counts[IMMEDIATE], counts[REVIEW], counts["mixed"],
    )
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        written = fill(bind)
        bind.execute(text("ANALYZE task_evaluation_metric_keys"))
    logger.info("task_evaluation_metric_keys: %s rows got review_status/has_result", written)


def downgrade() -> None:
    op.execute(_SYNC_FUNCTION_139)
    op.execute(
        "ALTER TABLE task_evaluation_metric_keys "
        "DROP COLUMN IF EXISTS review_status, DROP COLUMN IF EXISTS has_result"
    )
    op.execute("DROP FUNCTION IF EXISTS task_evaluation_review_status(jsonb)")
    op.execute("DROP FUNCTION IF EXISTS task_evaluation_has_result(jsonb)")
    op.execute(f"ALTER TABLE projects DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS grading_release_mode")
