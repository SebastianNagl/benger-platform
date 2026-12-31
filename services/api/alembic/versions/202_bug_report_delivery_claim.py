"""bug_reports: delivery claim

- ``bug_reports.delivery_claimed_at`` (timestamptz, nullable): when a worker
  claimed the report for one delivery attempt. The attempt runs its GitHub
  calls with no transaction open and clears the claim when it records the
  outcome; a claim older than ``bug_reports.CLAIM_TIMEOUT`` (a worker that
  died mid-attempt) no longer blocks the next attempt.

Additive and catalog-only: a nullable column without a default needs no
table rewrite. Existing rows read NULL (not claimed). Idempotent: guards on
the column's existence. Downgrade drops the column.

Revision ID: 202_bug_report_delivery_claim
Revises: 201_annotation_submitted_late
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "202_bug_report_delivery_claim"
down_revision = "201_annotation_submitted_late"
branch_labels = None
depends_on = None

TABLE = "bug_reports"
COLUMN = "delivery_claimed_at"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if COLUMN not in _column_names():
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    if COLUMN in _column_names():
        op.drop_column(TABLE, COLUMN)
