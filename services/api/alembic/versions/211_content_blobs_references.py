"""Index and validate the content_blobs references

The references (``task_evaluations.ground_truth_sha256`` and
``prediction_sha256``, ``generations.case_data_sha256``) get an index each,
so deleting a blob (the orphan sweep, ``content_blobs.sweep_orphans``)
checks its references with an index lookup instead of a scan of the table,
and their foreign keys, added NOT VALID by migration 209, are validated.

Migration 210 only installs the move triggers and the partial indexes; the
background beat task (``tasks.move_inline_content_texts``) fills the
references of the existing rows later. So when this revision runs, most
references may still be NULL and ``VALIDATE CONSTRAINT`` checks only the
rows moved by then; every write from migration 209 on is checked by the
constraint regardless. The move is complete once the partial indexes of
migration 210 are empty, not after this revision.

Operational note: ``CREATE INDEX CONCURRENTLY`` in an autocommit block, so
reads and writes continue while each index builds; an index left invalid by
an interrupted build is dropped and built again, a valid one is kept. The
keys repeat a lot (one reference solution per task field), which B-tree
deduplication stores compactly. ``VALIDATE CONSTRAINT`` takes a SHARE UPDATE
EXCLUSIVE lock, which lets reads and writes go on. Downgrade drops the
indexes (the constraints stay valid).

Revision ID: 211_content_blobs_references
Revises: 210_content_blobs_backfill
Create Date: 2026-12-31
"""

from sqlalchemy import text

from alembic import op

revision = "211_content_blobs_references"
down_revision = "210_content_blobs_backfill"
branch_labels = None
depends_on = None

# CONCURRENTLY builds in an autocommit block: every step keeps the 5 s
# lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

#: (table, reference column); index ix_<table>_<column>, constraint fk_<table>_<column>.
REFERENCES = (
    ("task_evaluations", "ground_truth_sha256"),
    ("task_evaluations", "prediction_sha256"),
    ("generations", "case_data_sha256"),
)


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


def build(bind) -> None:
    """Build the missing indexes and validate the constraints (``bind`` in
    autocommit mode)."""
    for table, column in REFERENCES:
        name = f"ix_{table}_{column}"
        state = _index_state(bind, name)
        if state is False:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        if state is not True:
            bind.execute(text(f"CREATE INDEX CONCURRENTLY {name} ON {table} ({column})"))
    for table, column in REFERENCES:
        bind.execute(text(f"ALTER TABLE {table} VALIDATE CONSTRAINT fk_{table}_{column}"))


def upgrade() -> None:
    with op.get_context().autocommit_block():
        build(op.get_bind())


def downgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        for table, column in REFERENCES:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS ix_{table}_{column}"))
