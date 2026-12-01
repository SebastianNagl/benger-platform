"""Real names for admins: one switch per organization and per group, and its history

- ``organizations.admins_see_real_names`` and
  ``organization_groups.admins_see_real_names`` (``BOOLEAN NOT NULL DEFAULT
  false``): when an organization's switch is on, its admins (and
  superadmins working in it) see the real name and email of its members
  wherever the app would show a pseudonym; a group's switch does the same
  for the admins of that group and the group's members
  (``shared/real_name_access.py``). Every existing organization and group
  starts with the switch off, so nothing changes until an admin turns it on.
- ``organization_setting_events``: who changed such a switch, when, and from
  what to what. ``group_name`` is a snapshot, so an entry stays readable
  after its group is deleted (``group_id`` is then NULL). Ids and values
  only, no personal data.

Pure additive and idempotent: every step is guarded by an inspector check,
so a database built from the models (the test DB) runs it as a no-op.

Revision ID: 174_admin_real_names
Revises: 173_drop_legacy_questionnaire_columns
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "174_admin_real_names"
down_revision = "173_drop_legacy_questionnaire_columns"
branch_labels = None
depends_on = None

COLUMN = "admins_see_real_names"
SWITCH_TABLES = ("organizations", "organization_groups")
EVENTS_TABLE = "organization_setting_events"
EVENTS_INDEX = "ix_organization_setting_events_org_created"


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in inspect(op.get_bind()).get_columns(table))


def _has_index(table: str, name: str) -> bool:
    return any(i["name"] == name for i in inspect(op.get_bind()).get_indexes(table))


def upgrade() -> None:
    tables = _tables()
    for table in SWITCH_TABLES:
        if table in tables and not _has_column(table, COLUMN):
            op.add_column(
                table,
                sa.Column(
                    COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()
                ),
            )
    if EVENTS_TABLE not in tables:
        op.create_table(
            EVENTS_TABLE,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column(
                "organization_id",
                sa.String(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "group_id",
                sa.String(),
                sa.ForeignKey("organization_groups.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("group_name", sa.String(255), nullable=True),
            sa.Column(
                "actor_user_id",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("setting", sa.String(64), nullable=False),
            sa.Column("old_value", sa.JSON(), nullable=True),
            sa.Column("new_value", sa.JSON(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
    if not _has_index(EVENTS_TABLE, EVENTS_INDEX):
        op.create_index(
            EVENTS_INDEX, EVENTS_TABLE, ["organization_id", "created_at"]
        )


def downgrade() -> None:
    tables = _tables()
    if EVENTS_TABLE in tables:
        op.drop_table(EVENTS_TABLE)
    for table in SWITCH_TABLES:
        if table in tables and _has_column(table, COLUMN):
            op.drop_column(table, COLUMN)
