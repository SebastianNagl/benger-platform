"""provider_batch_requests: submission claim

- ``provider_batch_requests.submission_key`` (varchar(64), nullable): the
  claim of the job submission that took the request. The batch sweep sets
  it, with ``status`` submitted and no ``batch_id``, before it calls the
  provider (the upload and the job's creation run with no transaction
  open), and records the job afterwards in a short transaction. A claim
  whose record was lost is looked up at the provider by a later sweep
  (``provider_batches.reconcile_claimed``) instead of being submitted, and
  paid, a second time.

Additive and catalog-only: a nullable column without a default needs no
table rewrite. Existing rows read NULL (no claim). Idempotent: guards on the
column's existence. Downgrade drops the column.

Revision ID: 215_provider_batch_submission_key
Revises: 214_task_rubric_graph_changes
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "215_provider_batch_submission_key"
down_revision = "214_task_rubric_graph_changes"
branch_labels = None
depends_on = None

TABLE = "provider_batch_requests"
COLUMN = "submission_key"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if COLUMN not in _column_names():
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(64), nullable=True))


def downgrade() -> None:
    if COLUMN in _column_names():
        op.drop_column(TABLE, COLUMN)
