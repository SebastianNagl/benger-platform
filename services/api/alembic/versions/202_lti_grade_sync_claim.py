"""lti_grade_syncs: claim lease and send-attempt columns

- ``claimed_at`` (timestamptz): claim lease for the LTI grade push; a worker
  sets it when it takes the row.
- ``attempt_at`` (timestamptz): the AGS timestamp of the last send attempt,
  reused on a resend so a retry after an unknown outcome is an idempotent
  re-post.
- ``attempt_hash`` (text): hash of the payload last sent.

The platform only holds the columns; the grade-push worker of the overlay
uses them. Additive and catalog-only: three nullable columns without a
default need no table rewrite (5 s lock_timeout, retried by env.py).
Idempotent: each column is added only when missing. Downgrade drops them
(the leases and attempt records are lost, the syncs stay).

Revision ID: 202_lti_grade_sync_claim
Revises: 201_annotation_submitted_late
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "202_lti_grade_sync_claim"
down_revision = "201_annotation_submitted_late"
branch_labels = None
depends_on = None

TABLE = "lti_grade_syncs"
COLUMNS = (
    ("claimed_at", sa.DateTime(timezone=True)),
    ("attempt_at", sa.DateTime(timezone=True)),
    ("attempt_hash", sa.Text()),
)


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _column_names()
    for name, type_ in COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    existing = _column_names()
    for name, _ in reversed(COLUMNS):
        if name in existing:
            op.drop_column(TABLE, name)
