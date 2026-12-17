"""project share links: optional label

- ``project_share_links.label`` (varchar(200), nullable): a name the owner
  gives a link ("Kurs A", "Aushang Bibliothek") so several links of one
  project can be told apart, as invite links already can.

Additive. Idempotent: guards on the column's existence, safe to re-run.
Downgrade drops the column (the labels are lost, nothing else).

Revision ID: 198_share_link_label
Revises: 197_share_link_password_optional
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "198_share_link_label"
down_revision = "197_share_link_password_optional"
branch_labels = None
depends_on = None

TABLE = "project_share_links"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if "label" not in _column_names():
        op.add_column(TABLE, sa.Column("label", sa.String(length=200), nullable=True))


def downgrade() -> None:
    if "label" in _column_names():
        op.drop_column(TABLE, "label")
