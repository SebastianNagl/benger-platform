"""Add the explicit edit timestamp for Korrektur comments and replies.

Nullable, without a default or backfill: existing comments stay unedited.
The extended editor owns writes; resolution updates must not set it.
Replies share the korrektur_comments table. Column guards follow migration 154.

Revision ID: 181_korrektur_comment_edited_at
Revises: 180_gemini_4_argon_references
Create Date: 2026-12-06
"""

import sqlalchemy as sa
from alembic import op

revision = "181_korrektur_comment_edited_at"
down_revision = "180_gemini_4_argon_references"
branch_labels = None
depends_on = None


def _column_exists() -> bool:
    return "edited_at" in {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("korrektur_comments")
    }


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    if not _column_exists():
        op.add_column(
            "korrektur_comments",
            sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    if _column_exists():
        op.drop_column("korrektur_comments", "edited_at")
