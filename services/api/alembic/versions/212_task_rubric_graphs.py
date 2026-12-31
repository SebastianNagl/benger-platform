"""task_rubric_graphs + a second active sheet per task: solution graphs

- New table ``task_rubric_graphs``: one row per immutable revision of the
  solution graph a grading sheet carries (a ``routes-v1`` document of the
  rubric overlay): the sheet, its task and project, a version number per
  sheet, how the row came to be (``recorded`` or ``cloned``), the contract,
  the scoring version, the revision id (the sha256 the platform recomputes
  over everything but the document's ``revision`` record), the parent
  revision, the sha256 of the whole document, the document, who wrote it
  and when. A ``BEFORE UPDATE`` trigger keeps the table append-only, except
  setting ``actor_id`` to NULL (its ``ON DELETE SET NULL``).
- New column ``task_rubrics.graph_revision_id``: the revision id of the
  sheet's current graph, NULL for a sheet without one. An ``AFTER INSERT``
  trigger on ``task_rubric_graphs`` (``trg_task_rubric_graphs_current``)
  sets it, so every writer keeps it.
- New partial unique index ``ux_task_rubrics_one_second_active``: at most
  one sheet per task with ``status = 'second_active'``, the task's second
  active sheet (two practice grades per submission). The one-active index
  ``ux_task_rubrics_one_active`` is unchanged, so every reader of the
  task's active sheet keeps reading exactly one.

The function and trigger SQL are the same as
``project_models.TASK_RUBRIC_GRAPHS_DDL``, kept verbatim here because a
migration never imports the models.

Additive (a new table, a nullable column and a new index; no existing row
has the new status), so it is safe to run online: the index on
``task_rubrics`` builds ``CONCURRENTLY`` in an autocommit block, so writes
to the sheets continue while it builds; an index left invalid by an
interrupted build is dropped and built again. Idempotent: every step is
guarded or replaces itself, so a database built from the models (the test
DB) runs it as a no-op. Downgrade drops the index, the table with its
trigger functions and the column; a second active sheet becomes a
candidate first, since no reader before this migration knows the status.

Revision ID: 212_task_rubric_graphs
Revises: 211_content_blobs_references
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "212_task_rubric_graphs"
down_revision = "211_content_blobs_references"
branch_labels = None
depends_on = None

# The index on task_rubrics builds CONCURRENTLY in an autocommit block: that
# step keeps the 5 s lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

TABLE = "task_rubric_graphs"
SECOND_ACTIVE_INDEX = "ux_task_rubrics_one_second_active"
SECOND_ACTIVE_DEFINITION = "task_rubrics (task_id) WHERE status = 'second_active'"

APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION task_rubric_graphs_append_only() RETURNS trigger AS $fn$
BEGIN
    IF (to_jsonb(NEW) - 'actor_id') IS DISTINCT FROM (to_jsonb(OLD) - 'actor_id')
       OR (NEW.actor_id IS DISTINCT FROM OLD.actor_id AND NEW.actor_id IS NOT NULL) THEN
        RAISE EXCEPTION 'task_rubric_graphs is append-only'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
"""
APPEND_ONLY_TRIGGER_DROP = (
    "DROP TRIGGER IF EXISTS trg_task_rubric_graphs_append_only ON task_rubric_graphs"
)
APPEND_ONLY_TRIGGER = """
CREATE TRIGGER trg_task_rubric_graphs_append_only
BEFORE UPDATE ON task_rubric_graphs
FOR EACH ROW EXECUTE FUNCTION task_rubric_graphs_append_only()
"""
CURRENT_FUNCTION = """
CREATE OR REPLACE FUNCTION task_rubric_graphs_current() RETURNS trigger AS $fn$
BEGIN
    UPDATE task_rubrics SET graph_revision_id = NEW.revision_id WHERE id = NEW.rubric_id;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
CURRENT_TRIGGER_DROP = (
    "DROP TRIGGER IF EXISTS trg_task_rubric_graphs_current ON task_rubric_graphs"
)
CURRENT_TRIGGER = """
CREATE TRIGGER trg_task_rubric_graphs_current
AFTER INSERT ON task_rubric_graphs
FOR EACH ROW EXECUTE FUNCTION task_rubric_graphs_current()
"""


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _indexes(table: str) -> set:
    return {i["name"] for i in inspect(op.get_bind()).get_indexes(table)}


def _columns(table: str) -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def _index_state(bind, name: str):
    """None (missing), True (valid) or False (left invalid by an
    interrupted concurrent build)."""
    return bind.execute(
        text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = :name AND n.nspname = current_schema()"
        ),
        {"name": name},
    ).scalar()


def build_second_active_index(bind) -> None:
    """Build the second-active index unless it is there and valid (``bind``
    must be in autocommit mode)."""
    state = _index_state(bind, SECOND_ACTIVE_INDEX)
    if state is True:
        return
    if state is False:
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {SECOND_ACTIVE_INDEX}"))
    bind.execute(
        text(f"CREATE UNIQUE INDEX CONCURRENTLY {SECOND_ACTIVE_INDEX} ON {SECOND_ACTIVE_DEFINITION}")
    )


def upgrade() -> None:
    if "graph_revision_id" not in _columns("task_rubrics"):
        op.add_column(
            "task_rubrics", sa.Column("graph_revision_id", sa.String(64), nullable=True)
        )
    if TABLE not in _tables():
        op.create_table(
            TABLE,
            sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
            sa.Column("rubric_id", sa.String(), nullable=False),
            sa.Column(
                "task_id",
                sa.String(),
                sa.ForeignKey("tasks.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "project_id",
                sa.String(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("change", sa.String(16), nullable=False),
            sa.Column("contract", sa.String(32), nullable=False),
            sa.Column("scoring_version", sa.Integer(), nullable=True),
            sa.Column("revision_id", sa.String(64), nullable=False),
            sa.Column("parent_revision", sa.String(64), nullable=True),
            sa.Column("document_sha256", sa.String(64), nullable=False),
            sa.Column("document", JSONB(), nullable=False),
            sa.Column(
                "actor_id",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint(
                "rubric_id", "version", name="uq_task_rubric_graphs_rubric_version"
            ),
            sa.CheckConstraint(
                "change IN ('recorded', 'cloned')", name="ck_task_rubric_graphs_change"
            ),
            sa.CheckConstraint(
                "revision_id ~ '^[0-9a-f]{64}$'", name="ck_task_rubric_graphs_revision_id"
            ),
        )
        op.create_index("ix_task_rubric_graphs_task_id", TABLE, ["task_id"])
        op.create_index("ix_task_rubric_graphs_project_id", TABLE, ["project_id"])
        op.create_index(
            "ix_task_rubric_graphs_task_revision", TABLE, ["task_id", "revision_id"]
        )
    op.execute(text(APPEND_ONLY_FUNCTION))
    op.execute(text(APPEND_ONLY_TRIGGER_DROP))
    op.execute(text(APPEND_ONLY_TRIGGER))
    op.execute(text(CURRENT_FUNCTION))
    op.execute(text(CURRENT_TRIGGER_DROP))
    op.execute(text(CURRENT_TRIGGER))

    with op.get_context().autocommit_block():
        build_second_active_index(op.get_bind())


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.get_bind().execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {SECOND_ACTIVE_INDEX}"))
    if TABLE in _tables():
        op.drop_table(TABLE)
    op.execute(text("DROP FUNCTION IF EXISTS task_rubric_graphs_append_only()"))
    op.execute(text("DROP FUNCTION IF EXISTS task_rubric_graphs_current()"))
    if "graph_revision_id" in _columns("task_rubrics"):
        op.drop_column("task_rubrics", "graph_revision_id")
    # Last: the UPDATE queues the deferred version trigger of task_rubrics,
    # after which the table cannot be altered in this transaction.
    op.execute(
        text("UPDATE task_rubrics SET status = 'candidate' WHERE status = 'second_active'")
    )
