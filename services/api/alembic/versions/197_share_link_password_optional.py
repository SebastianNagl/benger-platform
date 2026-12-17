"""project share links: password optional per link

- ``project_share_links.password_required`` (boolean, NOT NULL): off lets
  anyone holding the link join without a password. Every existing link keeps
  its password (the column is added with TRUE for them); new links default
  to FALSE (no password unless the owner sets one).
- ``project_share_links.password_hash`` becomes nullable: a link created
  without a password has none.

Additive. Idempotent: guards on the column's existence and nullability,
safe to re-run.

Revision ID: 197_share_link_password_optional
Revises: 196_invite_links
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "197_share_link_password_optional"
down_revision = "196_invite_links"
branch_labels = None
depends_on = None

TABLE = "project_share_links"


def _columns() -> dict:
    return {c["name"]: c for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    columns = _columns()
    if "password_required" not in columns:
        # TRUE for every existing link (unchanged behaviour), then FALSE as
        # the default for links created from now on.
        op.add_column(
            TABLE,
            sa.Column(
                "password_required",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            ),
        )
        op.alter_column(
            TABLE,
            "password_required",
            existing_type=sa.Boolean(),
            server_default=sa.false(),
        )
    if not columns["password_hash"]["nullable"]:
        op.alter_column(TABLE, "password_hash", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    columns = _columns()
    if "password_required" in columns:
        # A link without a password cannot go back to the NOT NULL schema:
        # it is revoked and given an unusable hash, so nobody joins through
        # it any more.
        op.execute(
            "UPDATE project_share_links SET revoked_at = COALESCE(revoked_at, now()), "
            "password_hash = '!' WHERE password_hash IS NULL"
        )
        op.drop_column(TABLE, "password_required")
    if columns["password_hash"]["nullable"]:
        op.alter_column(TABLE, "password_hash", existing_type=sa.String(), nullable=False)
