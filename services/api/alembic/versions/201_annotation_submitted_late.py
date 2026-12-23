"""annotations: late mark

- ``annotations.submitted_late`` (boolean, NOT NULL, default false): the
  submission was handed in after the task's access window had closed, which
  an overlay may allow (an exam timer session that was still running, see
  the ``allows_late_submission`` hook). The platform never sets it; the
  overlay does. When it was handed in is the row's ``created_at``.

Additive and catalog-only: a constant default needs no table rewrite (5 s
lock_timeout, retried by env.py). Existing rows read false. Idempotent:
guards on the column's existence. Downgrade drops the column (the marks are
lost, the submissions stay).

Revision ID: 201_annotation_submitted_late
Revises: 200_invite_link_alias
Create Date: 2026-12-23
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "201_annotation_submitted_late"
down_revision = "200_invite_link_alias"
branch_labels = None
depends_on = None

TABLE = "annotations"
COLUMN = "submitted_late"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if COLUMN not in _column_names():
        op.add_column(
            TABLE,
            sa.Column(
                COLUMN,
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )


def downgrade() -> None:
    if COLUMN in _column_names():
        op.drop_column(TABLE, COLUMN)
