"""What the provider reported for the call that failed a generation job.

A trial whose call produced no answer writes no `generations` row, so a cell
whose model reasoned until `max_tokens` left neither its token usage, its
finish reason nor its reasoning anywhere (the Qwen/Qwen4-35B-A3B benchmark of
2026-12-12: 267 such cells, their spend unrecorded). Three nullable columns
on `response_generations` keep them:

- `failure_details` (JSON): finish_reason, truncated, max_tokens, usage
  (prompt, completion, total and reasoning tokens and cost_usd, NULL when the
  call reported none), reasoning_chars, error_type, response_time_ms and
  run_index of the failed call.
- `failure_reasoning` (TEXT): the reasoning that call returned.
- `failed_attempts` (JSON): one record per failed provider call of the job,
  in the shape of `failure_details` plus `failed_at`. Unlike the two columns
  above, which show the latest failure and are reset by a retry, this list
  is only ever appended to: a retried cell, a sibling trial that fails after
  the job already failed and every failed call of a trial keep their usage
  and cost.

Rows written before this migration keep NULL in all three.

The generation cost estimate reads how long a model's earlier answers were
(routers/cost_estimate.py), across projects for a model new to a project.
`ix_generations_model_created` (model_id, created_at) serves that lookup; the
existing generation indexes all lead with task_id.

Idempotent: a column or index is added only when missing.

Revision ID: 189_generation_failure_details
Revises: 188_drop_project_questionnaire_columns
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "189_generation_failure_details"
down_revision = "188_drop_project_questionnaire_columns"
branch_labels = None
depends_on = None

_TABLE = "response_generations"
_MODEL_INDEX = "ix_generations_model_created"


def _columns() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def _generation_indexes() -> set:
    return {ix["name"] for ix in inspect(op.get_bind()).get_indexes("generations")}


def upgrade():
    existing = _columns()
    if "failure_details" not in existing:
        op.add_column(_TABLE, sa.Column("failure_details", sa.JSON(none_as_null=True), nullable=True))
    if "failure_reasoning" not in existing:
        op.add_column(_TABLE, sa.Column("failure_reasoning", sa.Text(), nullable=True))
    if "failed_attempts" not in existing:
        op.add_column(_TABLE, sa.Column("failed_attempts", sa.JSON(none_as_null=True), nullable=True))
    if _MODEL_INDEX not in _generation_indexes():
        op.create_index(_MODEL_INDEX, "generations", ["model_id", "created_at"])


def downgrade():
    if _MODEL_INDEX in _generation_indexes():
        op.drop_index(_MODEL_INDEX, table_name="generations")
    existing = _columns()
    if "failed_attempts" in existing:
        op.drop_column(_TABLE, "failed_attempts")
    if "failure_reasoning" in existing:
        op.drop_column(_TABLE, "failure_reasoning")
    if "failure_details" in existing:
        op.drop_column(_TABLE, "failure_details")
