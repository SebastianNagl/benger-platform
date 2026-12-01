"""Hash-only reads of analysis frames

``analysis_frame_hashes``: one row per request to hash the frame of a spec
without running the analysis. The worker builds the frame the way an analysis
run does and stores only its content hash, row count and counts, so a caller
can compare the hash with the ``frame_hash`` of an earlier run and see that
the underlying data changed (for example answers were parsed again).
Columns: ``id``, ``project_id`` (cascades with the project), ``created_by``
(``SET NULL``), ``status`` (pending, running, completed, failed), the spec as
submitted and normalized with its hash and versions, the engine version,
``frame_hash``, ``frame_rows``, ``frame_counts``, ``resolved_inputs``,
``codes``, ``warnings``, ``error_message``, ``celery_task_id`` and the
timestamps.

Idempotent: every step is guarded, so a database built from the models (the
test DB) runs it as a no-op.

Revision ID: 172_analysis_frame_hashes
Revises: 171_grading_origin
Create Date: 2026-12-01
"""

from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

from alembic import op
import sqlalchemy as sa

revision = "172_analysis_frame_hashes"
down_revision = "171_grading_origin"
branch_labels = None
depends_on = None

_TABLE = "analysis_frame_hashes"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    if _TABLE in inspect(op.get_bind()).get_table_names():
        return
    jsonb = postgresql.JSONB()
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("spec", jsonb, nullable=False),
        sa.Column("normalized_spec", jsonb, nullable=False),
        sa.Column("spec_hash", sa.String(64), nullable=False),
        sa.Column("spec_version", sa.Integer(), nullable=False),
        sa.Column("engine_version", sa.String(32), nullable=False),
        sa.Column("frame_hash", sa.String(64), nullable=True),
        sa.Column("frame_rows", sa.Integer(), nullable=True),
        sa.Column("frame_counts", jsonb, nullable=True),
        sa.Column("resolved_inputs", jsonb, nullable=True),
        sa.Column("codes", jsonb, nullable=True),
        sa.Column("warnings", jsonb, nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_analysis_frame_hashes_status",
        ),
    )
    op.create_index("ix_analysis_frame_hashes_project_created", _TABLE, ["project_id", "created_at"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP TABLE IF EXISTS {_TABLE}")
