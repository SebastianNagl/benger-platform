"""Partial indexes for unread notifications, running runs and open timers

Three periodic or per-request queries read a small, filtered part of a table
without an index for that part, so each one scanned the whole table (over
8 days on production: 5,002 scans reading 261 million rows of
``notifications``, 34,437 scans of ``evaluation_runs``, 13,748 of
``timer_sessions``):

* ``ix_notifications_unread_user`` on ``notifications (user_id, type,
  created_at) WHERE is_read = false``: the unread count and list, the
  per-type de-duplication when a notification fans out, and the stats.
* ``ix_evaluation_runs_running`` on ``evaluation_runs (id) WHERE status =
  'running'``: the reaper of orphaned runs, every 5 minutes.
* ``ix_timer_sessions_open`` on ``timer_sessions (project_id, task_id,
  user_id) WHERE completed_at IS NULL``: the open-session lookups of the
  timer and exam routes and the sweep of expired strict timers.

The models declare the same indexes, so a database built from them has them.

Operational note: ``CREATE INDEX CONCURRENTLY`` in an autocommit block, so
reads and writes continue while each index builds (the tables are small).
An index left invalid by an interrupted build is dropped and built again;
a valid one is kept. Downgrade drops the three indexes, concurrently too.

Revision ID: 205_hot_path_partial_indexes
Revises: 204_drop_duplicate_indexes
Create Date: 2026-12-31
"""

from sqlalchemy import text

from alembic import op

revision = "205_hot_path_partial_indexes"
down_revision = "204_drop_duplicate_indexes"
branch_labels = None
depends_on = None

# CONCURRENTLY builds in an autocommit block: every step keeps the 5 s
# lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

INDEXES = {
    "ix_notifications_unread_user": (
        "notifications (user_id, type, created_at) WHERE is_read = false"
    ),
    "ix_evaluation_runs_running": "evaluation_runs (id) WHERE status = 'running'",
    "ix_timer_sessions_open": (
        "timer_sessions (project_id, task_id, user_id) WHERE completed_at IS NULL"
    ),
}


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


def build_indexes(bind) -> None:
    """Build every index of :data:`INDEXES` that is not there and valid
    (``bind`` must be in autocommit mode)."""
    for name, definition in INDEXES.items():
        state = _index_state(bind, name)
        if state is True:
            continue
        if state is False:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        bind.execute(text(f"CREATE INDEX CONCURRENTLY {name} ON {definition}"))


def drop_indexes(bind) -> None:
    """Drop the indexes of :data:`INDEXES` (``bind`` in autocommit mode)."""
    for name in INDEXES:
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))


def upgrade() -> None:
    with op.get_context().autocommit_block():
        build_indexes(op.get_bind())


def downgrade() -> None:
    with op.get_context().autocommit_block():
        drop_indexes(op.get_bind())
