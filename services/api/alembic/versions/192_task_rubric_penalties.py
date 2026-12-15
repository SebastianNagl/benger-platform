"""Penalties on grading sheets: ``task_rubrics.penalties``

- New nullable JSONB column ``task_rubrics.penalties``: the sheet's optional
  penalty lines (``{"version": 1, "lines": [...]}``), each deducting points
  and/or failing the exam when a grader applies it (contract in
  ``services/shared/rubric_penalties.py``). NULL means the sheet has none,
  which is every existing sheet, so nothing is backfilled.
- ``task_rubric_versions`` records it: a new nullable column ``penalties``,
  the record function compares and stores it, and the version trigger also
  fires on an UPDATE OF ``penalties``. Existing versions keep NULL, which is
  what their sheets carried.

The function and trigger SQL are the same as
``project_models.TASK_RUBRIC_VERSIONS_DDL``, kept verbatim here because a
migration never imports the models; the downgrade restores migration 190's
versions of both.

Idempotent: a column is added only when missing, the function replaces
itself and the trigger is dropped and created again (a constraint trigger
has no ``CREATE OR REPLACE``).

Revision ID: 192_task_rubric_penalties
Revises: 191_task_title
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "192_task_rubric_penalties"
down_revision = "191_task_title"
branch_labels = None
depends_on = None

_RECORD_FUNCTION = """
CREATE OR REPLACE FUNCTION task_rubric_versions_record() RETURNS trigger AS $fn$
DECLARE
    cur record;
    prev record;
    has_prev boolean;
    next_version integer := 1;
    changed jsonb := '[]'::jsonb;
    parent text;
    root text;
    actor text;
    actor_from text;
BEGIN
    SELECT * INTO cur FROM task_rubrics WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF jsonb_typeof(cur.generation_metadata::jsonb) = 'object' THEN
        parent := NULLIF(cur.generation_metadata::jsonb ->> 'cloned_from', '');
    END IF;
    IF parent IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM task_rubrics o WHERE o.id = parent AND o.project_id = cur.project_id
       )
       AND NOT EXISTS (
           SELECT 1 FROM task_rubric_versions o
            WHERE o.rubric_id = parent AND o.project_id = cur.project_id
       ) THEN
        parent := NULL;
    END IF;
    SELECT * INTO prev FROM task_rubric_versions
     WHERE rubric_id = cur.id ORDER BY version DESC LIMIT 1;
    has_prev := FOUND;
    IF has_prev THEN
        IF cur.title IS DISTINCT FROM prev.title THEN
            changed := changed || '["title"]'::jsonb;
        END IF;
        IF cur.criteria::jsonb IS DISTINCT FROM prev.criteria THEN
            changed := changed || '["criteria"]'::jsonb;
        END IF;
        IF cur.total_points IS DISTINCT FROM prev.total_points THEN
            changed := changed || '["total_points"]'::jsonb;
        END IF;
        IF cur.structure::jsonb IS DISTINCT FROM prev.structure THEN
            changed := changed || '["structure"]'::jsonb;
        END IF;
        IF cur.grade_scale::jsonb IS DISTINCT FROM prev.grade_scale THEN
            changed := changed || '["grade_scale"]'::jsonb;
        END IF;
        IF cur.penalties::jsonb IS DISTINCT FROM prev.penalties THEN
            changed := changed || '["penalties"]'::jsonb;
        END IF;
        IF cur.source IS DISTINCT FROM prev.source THEN
            changed := changed || '["source"]'::jsonb;
        END IF;
        IF cur.status IS DISTINCT FROM prev.status THEN
            changed := changed || '["status"]'::jsonb;
        END IF;
        IF cur.review_state IS DISTINCT FROM prev.review_state THEN
            changed := changed || '["review_state"]'::jsonb;
        END IF;
        IF cur.reviewed_at IS DISTINCT FROM prev.reviewed_at THEN
            changed := changed || '["reviewed_at"]'::jsonb;
        END IF;
        IF cur.reviewed_by IS DISTINCT FROM prev.reviewed_by THEN
            changed := changed || '["reviewed_by"]'::jsonb;
        END IF;
        IF changed = '[]'::jsonb THEN
            RETURN NULL;
        END IF;
        root := prev.lineage_root_id;
        next_version := prev.version + 1;
    ELSE
        IF parent IS NOT NULL THEN
            SELECT v.lineage_root_id INTO root FROM task_rubric_versions v
             WHERE v.rubric_id = parent AND v.project_id = cur.project_id
             ORDER BY v.version DESC LIMIT 1;
        END IF;
        root := COALESCE(root, parent, cur.id);
    END IF;

    actor := NULLIF(current_setting('benger.actor_id', true), '');
    actor_from := 'session';
    IF actor IS NULL THEN
        IF NOT has_prev THEN
            actor := cur.created_by;
            actor_from := 'created_by';
        ELSIF changed ?| ARRAY['review_state', 'reviewed_at', 'reviewed_by'] THEN
            actor := cur.reviewed_by;
            actor_from := 'reviewed_by';
        END IF;
    END IF;
    IF actor IS NOT NULL AND NOT EXISTS (SELECT 1 FROM users WHERE id = actor) THEN
        actor := NULL;
    END IF;
    IF actor IS NULL THEN
        actor_from := NULL;
    END IF;

    INSERT INTO task_rubric_versions (
        rubric_id, task_id, project_id, lineage_root_id, cloned_from, version, change,
        changed_fields, title, criteria, total_points, structure, grade_scale, penalties,
        source, status, review_state, reviewed_at, reviewed_by, actor_id, actor_source
    ) VALUES (
        cur.id, cur.task_id, cur.project_id, root, parent, next_version,
        CASE WHEN has_prev THEN 'updated' ELSE 'created' END,
        CASE WHEN has_prev THEN changed END,
        cur.title, cur.criteria::jsonb, cur.total_points, cur.structure::jsonb,
        cur.grade_scale::jsonb, cur.penalties::jsonb, cur.source, cur.status,
        cur.review_state, cur.reviewed_at, cur.reviewed_by, actor, actor_from
    );
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
_RECORD_TRIGGER_DROP = "DROP TRIGGER IF EXISTS trg_task_rubric_versions_record ON task_rubrics"
_RECORD_TRIGGER = """
CREATE CONSTRAINT TRIGGER trg_task_rubric_versions_record
AFTER INSERT OR UPDATE OF title, criteria, total_points, structure, grade_scale, penalties,
    source, status, review_state, reviewed_at, reviewed_by
ON task_rubrics
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION task_rubric_versions_record()
"""

# Migration 190's function and trigger, which the downgrade restores.
_RECORD_FUNCTION_190 = """
CREATE OR REPLACE FUNCTION task_rubric_versions_record() RETURNS trigger AS $fn$
DECLARE
    cur record;
    prev record;
    has_prev boolean;
    next_version integer := 1;
    changed jsonb := '[]'::jsonb;
    parent text;
    root text;
    actor text;
    actor_from text;
BEGIN
    SELECT * INTO cur FROM task_rubrics WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF jsonb_typeof(cur.generation_metadata::jsonb) = 'object' THEN
        parent := NULLIF(cur.generation_metadata::jsonb ->> 'cloned_from', '');
    END IF;
    IF parent IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM task_rubrics o WHERE o.id = parent AND o.project_id = cur.project_id
       )
       AND NOT EXISTS (
           SELECT 1 FROM task_rubric_versions o
            WHERE o.rubric_id = parent AND o.project_id = cur.project_id
       ) THEN
        parent := NULL;
    END IF;
    SELECT * INTO prev FROM task_rubric_versions
     WHERE rubric_id = cur.id ORDER BY version DESC LIMIT 1;
    has_prev := FOUND;
    IF has_prev THEN
        IF cur.title IS DISTINCT FROM prev.title THEN
            changed := changed || '["title"]'::jsonb;
        END IF;
        IF cur.criteria::jsonb IS DISTINCT FROM prev.criteria THEN
            changed := changed || '["criteria"]'::jsonb;
        END IF;
        IF cur.total_points IS DISTINCT FROM prev.total_points THEN
            changed := changed || '["total_points"]'::jsonb;
        END IF;
        IF cur.structure::jsonb IS DISTINCT FROM prev.structure THEN
            changed := changed || '["structure"]'::jsonb;
        END IF;
        IF cur.grade_scale::jsonb IS DISTINCT FROM prev.grade_scale THEN
            changed := changed || '["grade_scale"]'::jsonb;
        END IF;
        IF cur.source IS DISTINCT FROM prev.source THEN
            changed := changed || '["source"]'::jsonb;
        END IF;
        IF cur.status IS DISTINCT FROM prev.status THEN
            changed := changed || '["status"]'::jsonb;
        END IF;
        IF cur.review_state IS DISTINCT FROM prev.review_state THEN
            changed := changed || '["review_state"]'::jsonb;
        END IF;
        IF cur.reviewed_at IS DISTINCT FROM prev.reviewed_at THEN
            changed := changed || '["reviewed_at"]'::jsonb;
        END IF;
        IF cur.reviewed_by IS DISTINCT FROM prev.reviewed_by THEN
            changed := changed || '["reviewed_by"]'::jsonb;
        END IF;
        IF changed = '[]'::jsonb THEN
            RETURN NULL;
        END IF;
        root := prev.lineage_root_id;
        next_version := prev.version + 1;
    ELSE
        IF parent IS NOT NULL THEN
            SELECT v.lineage_root_id INTO root FROM task_rubric_versions v
             WHERE v.rubric_id = parent AND v.project_id = cur.project_id
             ORDER BY v.version DESC LIMIT 1;
        END IF;
        root := COALESCE(root, parent, cur.id);
    END IF;

    actor := NULLIF(current_setting('benger.actor_id', true), '');
    actor_from := 'session';
    IF actor IS NULL THEN
        IF NOT has_prev THEN
            actor := cur.created_by;
            actor_from := 'created_by';
        ELSIF changed ?| ARRAY['review_state', 'reviewed_at', 'reviewed_by'] THEN
            actor := cur.reviewed_by;
            actor_from := 'reviewed_by';
        END IF;
    END IF;
    IF actor IS NOT NULL AND NOT EXISTS (SELECT 1 FROM users WHERE id = actor) THEN
        actor := NULL;
    END IF;
    IF actor IS NULL THEN
        actor_from := NULL;
    END IF;

    INSERT INTO task_rubric_versions (
        rubric_id, task_id, project_id, lineage_root_id, cloned_from, version, change,
        changed_fields, title, criteria, total_points, structure, grade_scale, source,
        status, review_state, reviewed_at, reviewed_by, actor_id, actor_source
    ) VALUES (
        cur.id, cur.task_id, cur.project_id, root, parent, next_version,
        CASE WHEN has_prev THEN 'updated' ELSE 'created' END,
        CASE WHEN has_prev THEN changed END,
        cur.title, cur.criteria::jsonb, cur.total_points, cur.structure::jsonb,
        cur.grade_scale::jsonb, cur.source, cur.status, cur.review_state, cur.reviewed_at,
        cur.reviewed_by, actor, actor_from
    );
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
_RECORD_TRIGGER_190 = """
CREATE CONSTRAINT TRIGGER trg_task_rubric_versions_record
AFTER INSERT OR UPDATE OF title, criteria, total_points, structure, grade_scale, source,
    status, review_state, reviewed_at, reviewed_by
ON task_rubrics
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION task_rubric_versions_record()
"""


def _has_column(table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table in ("task_rubrics", "task_rubric_versions"):
        if not _has_column(table, "penalties"):
            op.add_column(table, sa.Column("penalties", postgresql.JSONB(), nullable=True))
    op.execute(_RECORD_FUNCTION)
    op.execute(_RECORD_TRIGGER_DROP)
    op.execute(_RECORD_TRIGGER)


def downgrade() -> None:
    op.execute(_RECORD_TRIGGER_DROP)
    op.execute(_RECORD_FUNCTION_190)
    op.execute(_RECORD_TRIGGER_190)
    for table in ("task_rubric_versions", "task_rubrics"):
        if _has_column(table, "penalties"):
            op.drop_column(table, "penalties")
