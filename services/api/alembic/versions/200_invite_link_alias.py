"""invite links: optional alias

- ``invite_links.alias`` (varchar(40), nullable): a short name a link's
  managers may give it, so people can type ``/join/<alias>`` instead of the
  token. Opt-in: existing links get none.
- ``uq_invite_links_alias_not_revoked``: a unique index over the aliases of
  links that are not revoked, so an alias names one link at a time. Expiry
  and the use cap depend on the clock and on joins, which an index cannot
  see; the application releases an ended link's alias when another link
  takes it over (``services/invite_link_service.assign_alias``).

Additive. Idempotent: guards on the column's and the index's existence.
Downgrade drops the index and the column (the aliases are lost, the links
and their tokens stay).

Revision ID: 200_invite_link_alias
Revises: 199_invite_link_optional_expiry
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "200_invite_link_alias"
down_revision = "199_invite_link_optional_expiry"
branch_labels = None
depends_on = None

TABLE = "invite_links"
INDEX = "uq_invite_links_alias_not_revoked"


def _column_names() -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def _index_names() -> set:
    return {i["name"] for i in inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    if "alias" not in _column_names():
        op.add_column(TABLE, sa.Column("alias", sa.String(length=40), nullable=True))
    if INDEX not in _index_names():
        op.create_index(
            INDEX,
            TABLE,
            ["alias"],
            unique=True,
            postgresql_where=sa.text("alias IS NOT NULL AND revoked_at IS NULL"),
        )


def downgrade() -> None:
    if INDEX in _index_names():
        op.drop_index(INDEX, table_name=TABLE)
    if "alias" in _column_names():
        op.drop_column(TABLE, "alias")
