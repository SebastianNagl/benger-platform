"""Indexes for the export's keyset pages

The project export reads each section a page at a time
(``stream_io.batch_utils.iter_query_pages``): the section's filter, its own
order with the primary key last, the rows after the previous page's last
row, ``LIMIT``. Without an index in that order every page sorts the whole
section again, so a section of N rows costs about N^2 / page size row
visits. These indexes put each ordered section's filter column first, then
its order, then the primary key, so a page is one index range:

* ``tasks (project_id, inner_id, created_at, id)``: the task section and the
  Label Studio tasks (``export_stream._tasks_in_order``).
* ``task_rubrics (project_id, created_at, id)``.
* ``task_rubric_review_events (project_id, created_at, id)``.
* ``grading_review_events (project_id, created_at, id)``.
* ``questionnaire_responses (project_id, created_at, id)``.

The sections ordered by the primary key alone use the primary key index.

Additive: the indexes build ``CONCURRENTLY`` in an autocommit block, so
reads and writes continue while they build. An index left invalid by an
interrupted build is dropped and built again. Downgrade drops them the same
way.

Revision ID: 216_export_keyset_indexes
Revises: 215_provider_batch_submission_key
Create Date: 2027-01-01
"""

from sqlalchemy import text

from alembic import op

revision = "216_export_keyset_indexes"
down_revision = "215_provider_batch_submission_key"
branch_labels = None
depends_on = None

# CONCURRENTLY index builds in an autocommit block: keeps the 5 s
# lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

INDEXES = (
    ("ix_tasks_project_export_order", "tasks (project_id, inner_id, created_at, id)"),
    ("ix_task_rubrics_project_created_id", "task_rubrics (project_id, created_at, id)"),
    (
        "ix_task_rubric_review_events_project_created_id",
        "task_rubric_review_events (project_id, created_at, id)",
    ),
    (
        "ix_grading_review_events_project_created_id",
        "grading_review_events (project_id, created_at, id)",
    ),
    (
        "ix_questionnaire_responses_project_created_id",
        "questionnaire_responses (project_id, created_at, id)",
    ),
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
    """Build every missing or invalid index (``bind`` in autocommit mode;
    idempotent)."""
    for name, definition in INDEXES:
        state = _index_state(bind, name)
        if state is False:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        if state is not True:
            bind.execute(text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {definition}"))


def drop(bind) -> None:
    """Drop the indexes (``bind`` in autocommit mode; idempotent)."""
    for name, _ in INDEXES:
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))


def upgrade() -> None:
    bind = op.get_bind()
    with op.get_context().autocommit_block():
        build(bind)


def downgrade() -> None:
    bind = op.get_bind()
    with op.get_context().autocommit_block():
        drop(bind)
