"""llm_models: cached-input, cache-write and long-context prices

- ``llm_models.pricing`` (JSON, nullable): the prices a catalog entry
  carries beside ``input_cost_per_million`` / ``output_cost_per_million``
  (llm_models.yaml ``pricing``): ``cached_input_cost_per_million``,
  ``cache_write_cost_per_million`` and ``long_context`` (``threshold_tokens``,
  ``input_multiplier``, ``output_multiplier``). The cost of a call
  (``provider_capabilities.calculate_cost``) bills prompt-cache reads and
  writes and long prompts at these prices.

Additive and catalog-only (a nullable column without a default needs no
table rewrite); the next seed fills it from the YAML. Idempotent: guards on
the column's existence. Downgrade drops the column; costs then fall back to
the flat input price.

Revision ID: 207_llm_model_pricing
Revises: 206_drop_task_eval_backup_table
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "207_llm_model_pricing"
down_revision = "206_drop_task_eval_backup_table"
branch_labels = None
depends_on = None

TABLE = "llm_models"
COLUMN = "pricing"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if COLUMN not in _column_names():
        op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    if COLUMN in _column_names():
        op.drop_column(TABLE, COLUMN)
