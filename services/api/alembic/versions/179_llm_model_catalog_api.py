"""Catalog models added at runtime by a superadmin

- ``llm_models.added_via_api`` (``BOOLEAN NOT NULL DEFAULT false``): an
  official catalog row created through ``/api/admin/llm-models/models``
  instead of ``seeds/llm_models.yaml``. The seed neither overwrites nor
  deactivates such a row; once the YAML lists the same id, the seed takes
  the row over and clears the flag. CHECK
  ``ck_llm_models_added_via_api_official``: only official rows carry it.
  Every existing row is a YAML or custom row, so the default needs no
  backfill.

Pure additive and idempotent: every step is guarded by an inspector check,
so a database built from the models (the test DB) runs it as a no-op.

Revision ID: 179_llm_model_catalog_api
Revises: 178_human_grade_release_mode
Create Date: 2026-12-04
"""

import sqlalchemy as sa
from sqlalchemy import inspect, text

from alembic import op

revision = "179_llm_model_catalog_api"
down_revision = "178_human_grade_release_mode"
branch_labels = None
depends_on = None

COLUMN = "added_via_api"
CONSTRAINT = "ck_llm_models_added_via_api_official"


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in inspect(op.get_bind()).get_columns(table))


def _has_constraint(name: str) -> bool:
    return bool(
        op.get_bind()
        .execute(text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": name})
        .scalar()
    )


def upgrade() -> None:
    if "llm_models" in _tables():
        if not _has_column("llm_models", COLUMN):
            op.add_column(
                "llm_models",
                sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
            )
        if not _has_constraint(CONSTRAINT):
            op.create_check_constraint(CONSTRAINT, "llm_models", "NOT added_via_api OR is_official")


def downgrade() -> None:
    if "llm_models" in _tables():
        op.execute(f"ALTER TABLE llm_models DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
        if _has_column("llm_models", COLUMN):
            op.drop_column("llm_models", COLUMN)
