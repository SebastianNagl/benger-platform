"""Catalog models added at runtime by a superadmin, and their audit trail

- ``llm_models.added_via_api`` (``BOOLEAN NOT NULL DEFAULT false``): an
  official catalog row created through ``/api/admin/llm-models/models``
  instead of ``seeds/llm_models.yaml``. The seed neither overwrites nor
  deactivates such a row; once the YAML lists the same id, the seed takes
  the row over and clears the flag. CHECK
  ``ck_llm_models_added_via_api_official``: only official rows carry it.
  Every existing row is a YAML or custom row, so the default needs no
  backfill.
- ``llm_model_catalog_events``: who created, changed, deactivated or
  reactivated such a model, when, through a session or an access key
  (prefix only), and the changed catalog fields with old and new value.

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
EVENTS_TABLE = "llm_model_catalog_events"
EVENTS_INDEXES = {
    "ix_llm_model_catalog_events_model_id": ["model_id"],
    "ix_llm_model_catalog_events_created": ["created_at"],
}


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in inspect(op.get_bind()).get_columns(table))


def _has_index(table: str, name: str) -> bool:
    return any(i["name"] == name for i in inspect(op.get_bind()).get_indexes(table))


def _has_constraint(name: str) -> bool:
    return bool(
        op.get_bind()
        .execute(text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": name})
        .scalar()
    )


def upgrade() -> None:
    tables = _tables()
    if "llm_models" in tables:
        if not _has_column("llm_models", COLUMN):
            op.add_column(
                "llm_models",
                sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
            )
        if not _has_constraint(CONSTRAINT):
            op.create_check_constraint(CONSTRAINT, "llm_models", "NOT added_via_api OR is_official")
    if EVENTS_TABLE not in tables:
        op.create_table(
            EVENTS_TABLE,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("model_id", sa.String(), nullable=False),
            sa.Column(
                "actor_user_id",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("actor_kind", sa.String(16), nullable=False),
            sa.Column("key_prefix", sa.String(64), nullable=True),
            sa.Column("action", sa.String(16), nullable=False),
            sa.Column("changes", sa.JSON(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
    for name, columns in EVENTS_INDEXES.items():
        if not _has_index(EVENTS_TABLE, name):
            op.create_index(name, EVENTS_TABLE, columns)


def downgrade() -> None:
    tables = _tables()
    if EVENTS_TABLE in tables:
        op.drop_table(EVENTS_TABLE)
    if "llm_models" in tables:
        op.execute(f"ALTER TABLE llm_models DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
        if _has_column("llm_models", COLUMN):
            op.drop_column("llm_models", COLUMN)
