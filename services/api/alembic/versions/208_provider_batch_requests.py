"""provider_batches + provider_batch_requests: the batch execution mode

An evaluation or generation run started with ``execution_mode`` ``batch``
sends its OpenAI and Anthropic calls through the providers' Batch APIs
(``shared/provider_batches.py``):

- ``provider_batches``: one job on a provider's Batch API (its id, provider,
  endpoint, model, status, the encrypted key it was submitted with until it
  ended, the request count).
- ``provider_batch_requests``: one provider call of such a run: its key
  within the run, the request body until it is submitted, the encrypted key
  until then, how to send its cell or trial again, its status (pending,
  submitted, succeeded, errored, expired, canceled), the answer, and when it
  was read, sent again and settled.

Additive (two new tables, no change to an existing one), so it is safe to
run online. Idempotent: guards on the tables' existence. Downgrade drops
both tables; runs still waiting for a batch job then stay running until
they are cancelled.

Revision ID: 208_provider_batch_requests
Revises: 207_llm_model_pricing
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "208_provider_batch_requests"
down_revision = "207_llm_model_pricing"
branch_labels = None
depends_on = None

BATCHES = "provider_batches"
REQUESTS = "provider_batch_requests"


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if BATCHES not in tables:
        op.create_table(
            BATCHES,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("endpoint", sa.String(64), nullable=False),
            sa.Column("model", sa.String(), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="submitted"),
            sa.Column("provider_status", sa.String(32), nullable=True),
            sa.Column("credential", sa.Text(), nullable=True),
            sa.Column("credential_fingerprint", sa.String(64), nullable=False),
            sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("input_file_id", sa.String(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column(
                "submitted_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('submitted', 'ended')", name="ck_provider_batches_status"
            ),
        )
        op.create_index("ix_provider_batches_status", BATCHES, ["status"])
    if REQUESTS not in tables:
        op.create_table(
            REQUESTS,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("call_key", sa.String(64), nullable=False),
            sa.Column("run_kind", sa.String(16), nullable=False),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("scope_key", sa.String(), nullable=False),
            sa.Column("label", sa.String(), nullable=False, server_default=""),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("endpoint", sa.String(64), nullable=False),
            sa.Column("model", sa.String(), nullable=False),
            sa.Column("body", JSONB(), nullable=True),
            sa.Column("credential", sa.Text(), nullable=True),
            sa.Column("credential_fingerprint", sa.String(64), nullable=False),
            sa.Column("redispatch", JSONB(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column(
                "batch_id",
                sa.String(),
                sa.ForeignKey(f"{BATCHES}.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("result", JSONB(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("redispatched_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("replay_group", sa.String(), nullable=True),
            sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("capacity_retries", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("submit_after", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending', 'submitted', 'succeeded', 'errored', 'expired', 'canceled')",
                name="ck_provider_batch_requests_status",
            ),
            sa.CheckConstraint(
                "run_kind IN ('evaluation', 'generation')",
                name="ck_provider_batch_requests_run_kind",
            ),
        )
        op.create_index("ix_provider_batch_requests_call_key", REQUESTS, ["call_key"])
        op.create_index("ix_provider_batch_requests_run", REQUESTS, ["run_kind", "run_id"])
        op.create_index("ix_provider_batch_requests_status", REQUESTS, ["status"])
        op.create_index("ix_provider_batch_requests_batch", REQUESTS, ["batch_id"])


def downgrade() -> None:
    tables = _tables()
    if REQUESTS in tables:
        op.drop_table(REQUESTS)
    if BATCHES in tables:
        op.drop_table(BATCHES)
