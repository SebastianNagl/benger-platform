"""invite links: optional expiry date

- ``invite_links.expires_at`` becomes nullable: a link created without an
  expiry date stays valid until it is revoked or used up, like a project
  share link without one.

Idempotent: only changes the column while it is still NOT NULL. Downgrade
gives every link without an expiry date one at its creation plus 366 days
(the former longest validity) and makes the column NOT NULL again.

Revision ID: 199_invite_link_optional_expiry
Revises: 198_share_link_label
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "199_invite_link_optional_expiry"
down_revision = "198_share_link_label"
branch_labels = None
depends_on = None

TABLE = "invite_links"


def _expires_nullable() -> bool:
    for column in inspect(op.get_bind()).get_columns(TABLE):
        if column["name"] == "expires_at":
            return bool(column["nullable"])
    return True


def upgrade() -> None:
    if not _expires_nullable():
        op.alter_column(
            TABLE, "expires_at", existing_type=sa.DateTime(timezone=True), nullable=True
        )


def downgrade() -> None:
    if _expires_nullable():
        op.execute(
            "UPDATE invite_links SET expires_at = created_at + interval '366 days' "
            "WHERE expires_at IS NULL"
        )
        op.alter_column(
            TABLE, "expires_at", existing_type=sa.DateTime(timezone=True), nullable=False
        )
