"""add projects.enable_questionnaires

Fifth per-project feature-visibility flag (next to enable_annotation /
enable_generation / enable_evaluation from 032 and enable_prompts from 121):
whether the "Fragebögen" card renders on the project detail page. Pure UI
gate like the others: switched-on questionnaires keep running either way.

The card is hidden by default, for new and existing projects alike. A
project that already has a switched-on questionnaire made that choice
explicitly, so it keeps the card (TRUE).

Idempotent: guards on column existence, safe to re-run (091 pattern). The
backfill runs only when the column is added, so a re-run never overrides a
choice made since.

Revision ID: 195_project_enable_questionnaires
Revises: 194_task_evaluation_detail_grade_points
Create Date: 2026-12-16
"""

from sqlalchemy import inspect

from alembic import op
import sqlalchemy as sa


revision = "195_project_enable_questionnaires"
down_revision = "194_task_evaluation_detail_grade_points"
branch_labels = None
depends_on = None


TABLE_NAME = "projects"
COLUMN_NAME = "enable_questionnaires"


def _column_exists(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = inspect(bind)
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if _column_exists(TABLE_NAME, COLUMN_NAME):
        return
    op.add_column(
        TABLE_NAME,
        sa.Column(
            COLUMN_NAME,
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE projects SET enable_questionnaires = TRUE
        WHERE EXISTS (
            SELECT 1 FROM project_questionnaires q
            WHERE q.project_id = projects.id AND q.enabled
        )
        """
    )


def downgrade() -> None:
    if _column_exists(TABLE_NAME, COLUMN_NAME):
        op.drop_column(TABLE_NAME, COLUMN_NAME)
