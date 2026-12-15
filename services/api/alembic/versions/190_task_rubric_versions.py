"""Grading sheet versions: the content history of every ``task_rubrics`` row

- New table ``task_rubric_versions``: one row per recorded state of a sheet
  (title, criteria, total points, outline, Notenschlüssel, source, status and
  the check), with the sheet, its task and project, the lineage root (the
  sheet an edit chain of clones started from), a version number per sheet,
  what changed, who changed it (``actor_id`` and ``actor_source``) and the
  time.
- A deferred constraint trigger on ``task_rubrics``
  (``trg_task_rubric_versions_record``) records, when a transaction commits,
  the committed state of every sheet the transaction inserted or whose
  content columns it updated, unless that state is already the sheet's
  latest version. So every writer is covered (the platform, the overlay and
  its generation worker, imports, raw SQL), a sheet inserted and promoted in
  one transaction gets one version, and a state that existed only inside a
  transaction gets none. The person comes from the transaction setting
  ``benger.actor_id`` (``task_rubric_service.set_rubric_actor``), else the
  creator of a new sheet or the checker of a changed check.
- A ``BEFORE UPDATE`` trigger keeps the table append-only, except setting
  ``actor_id`` and/or ``reviewed_by`` to NULL (their ``ON DELETE SET NULL``).
- Backfill: every existing sheet gets its current state as version 1 with
  ``change = 'backfill'`` (earlier states were not kept), its lineage root
  found by following ``generation_metadata.cloned_from`` within the
  project. Sheets that
  already have a version are skipped, so a re-run adds nothing.

The function and trigger SQL are the same as
``project_models.TASK_RUBRIC_VERSIONS_DDL``, kept verbatim here because a
migration never imports the models.

Idempotent: every step is guarded or replaces itself (a trigger is only
created when missing), so a database built
from the models (the test DB, which gets the triggers from the metadata's
``after_create`` listener) runs it as a no-op apart from the backfill.

Revision ID: 190_task_rubric_versions
Revises: 189_generation_failure_details
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "190_task_rubric_versions"
down_revision = "189_generation_failure_details"
branch_labels = None
depends_on = None

_TABLE = "task_rubric_versions"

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
_RECORD_TRIGGER_DROP = "DROP TRIGGER IF EXISTS trg_task_rubric_versions_record ON task_rubrics"
_RECORD_TRIGGER = """
CREATE CONSTRAINT TRIGGER trg_task_rubric_versions_record
AFTER INSERT OR UPDATE OF title, criteria, total_points, structure, grade_scale, source,
    status, review_state, reviewed_at, reviewed_by
ON task_rubrics
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION task_rubric_versions_record()
"""
_APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION task_rubric_versions_append_only() RETURNS trigger AS $fn$
BEGIN
    IF (to_jsonb(NEW) - 'actor_id' - 'reviewed_by') IS DISTINCT FROM (to_jsonb(OLD) - 'actor_id' - 'reviewed_by')
       OR (NEW.actor_id IS DISTINCT FROM OLD.actor_id AND NEW.actor_id IS NOT NULL)
       OR (NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by AND NEW.reviewed_by IS NOT NULL) THEN
        RAISE EXCEPTION 'task_rubric_versions is append-only'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
"""
_APPEND_ONLY_TRIGGER_DROP = (
    "DROP TRIGGER IF EXISTS trg_task_rubric_versions_append_only ON task_rubric_versions"
)
_APPEND_ONLY_TRIGGER = """
CREATE TRIGGER trg_task_rubric_versions_append_only
BEFORE UPDATE ON task_rubric_versions
FOR EACH ROW EXECUTE FUNCTION task_rubric_versions_append_only()
"""

# The current state of every sheet that has no version yet, as version 1.
# A sheet's parent is the sheet its ``generation_metadata.cloned_from``
# names, when that is a sheet of the same project; else it has none. The
# lineage walk starts at the sheets without a parent (their own root) and
# follows the parents down; the depth bound only guards against a cycle no
# writer can make.
_BACKFILL = """
WITH RECURSIVE parents AS (
    SELECT r.id, o.id AS parent
      FROM task_rubrics r
      LEFT JOIN task_rubrics o
        ON jsonb_typeof(r.generation_metadata::jsonb) = 'object'
       AND o.id = r.generation_metadata::jsonb ->> 'cloned_from'
       AND o.project_id = r.project_id
), lineage AS (
    SELECT p.id, p.id AS root, 0 AS depth
      FROM parents p
     WHERE p.parent IS NULL
    UNION ALL
    SELECT c.id, l.root, l.depth + 1
      FROM parents c
      JOIN lineage l ON c.parent = l.id
     WHERE l.depth < 1000
)
INSERT INTO task_rubric_versions (
    rubric_id, task_id, project_id, lineage_root_id, cloned_from, version, change,
    changed_fields, title, criteria, total_points, structure, grade_scale, source,
    status, review_state, reviewed_at, reviewed_by, actor_id, actor_source
)
SELECT r.id, r.task_id, r.project_id, COALESCE(l.root, r.id), p.parent, 1, 'backfill',
       NULL, r.title, r.criteria::jsonb, r.total_points, r.structure::jsonb,
       r.grade_scale::jsonb, r.source, r.status, r.review_state, r.reviewed_at,
       r.reviewed_by, NULL, NULL
  FROM task_rubrics r
  JOIN parents p ON p.id = r.id
  LEFT JOIN (SELECT DISTINCT ON (id) id, root FROM lineage ORDER BY id, depth) l
         ON l.id = r.id
 WHERE NOT EXISTS (SELECT 1 FROM task_rubric_versions v WHERE v.rubric_id = r.id)
 ORDER BY r.created_at, r.id
"""


def _insp():
    return inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return table in _insp().get_table_names()


def _has_index(table: str, name: str) -> bool:
    return name in {i["name"] for i in _insp().get_indexes(table)}


def _has_trigger(name: str) -> bool:
    found = op.get_bind().execute(
        text("SELECT 1 FROM pg_trigger WHERE tgname = :name AND NOT tgisinternal"),
        {"name": name},
    )
    return found.first() is not None


def upgrade() -> None:
    if not _has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
            sa.Column("rubric_id", sa.String(), nullable=False),
            sa.Column(
                "task_id", sa.String(),
                sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column(
                "project_id", sa.String(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("lineage_root_id", sa.String(), nullable=False),
            sa.Column("cloned_from", sa.String(), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("change", sa.String(16), nullable=False),
            sa.Column("changed_fields", postgresql.JSONB(), nullable=True),
            sa.Column("title", sa.String(), nullable=True),
            sa.Column("criteria", postgresql.JSONB(), nullable=True),
            sa.Column("total_points", sa.Float(), nullable=True),
            sa.Column("structure", postgresql.JSONB(), nullable=True),
            sa.Column("grade_scale", postgresql.JSONB(), nullable=True),
            sa.Column("source", sa.String(16), nullable=True),
            sa.Column("status", sa.String(16), nullable=True),
            sa.Column("review_state", sa.String(16), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "reviewed_by", sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
            ),
            sa.Column(
                "actor_id", sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
            ),
            sa.Column("actor_source", sa.String(16), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True),
                server_default=sa.func.now(), nullable=False,
            ),
            sa.UniqueConstraint(
                "rubric_id", "version", name="uq_task_rubric_versions_rubric_version"
            ),
        )
    for name, columns in (
        ("ix_task_rubric_versions_task_id", ["task_id"]),
        ("ix_task_rubric_versions_project_id", ["project_id"]),
        ("ix_task_rubric_versions_lineage_root_id", ["lineage_root_id"]),
        ("ix_task_rubric_versions_project_created", ["project_id", "created_at"]),
    ):
        if not _has_index(_TABLE, name):
            op.create_index(name, _TABLE, columns)

    op.execute(_RECORD_FUNCTION)
    op.execute(_APPEND_ONLY_FUNCTION)
    if not _has_trigger("trg_task_rubric_versions_record"):
        op.execute(_RECORD_TRIGGER)
    if not _has_trigger("trg_task_rubric_versions_append_only"):
        op.execute(_APPEND_ONLY_TRIGGER)
    op.get_bind().execute(text(_BACKFILL))


def downgrade() -> None:
    op.execute(_RECORD_TRIGGER_DROP)
    if _has_table(_TABLE):
        op.execute(_APPEND_ONLY_TRIGGER_DROP)
        op.drop_table(_TABLE)
    op.execute("DROP FUNCTION IF EXISTS task_rubric_versions_append_only()")
    op.execute("DROP FUNCTION IF EXISTS task_rubric_versions_record()")
