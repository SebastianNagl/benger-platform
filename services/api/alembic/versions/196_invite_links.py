"""add invite_links and invite_link_redemptions

Reusable invite links (and their QR codes) into an organization or one of its
groups, the sibling of the email ``invitations``:

- ``invite_links``: target (``organization_id`` CASCADE, optional
  ``group_id`` CASCADE so a group link never widens to the whole org), the
  roles it grants (``role`` org role, ``group_role`` iff ``group_id``), an
  optional ``label``, ``token_hash`` (sha256 hex, unique lookup key) and
  ``token_encrypted`` (Fernet, so managers can copy the link again), creator,
  expiry, optional ``max_uses`` with the running ``use_count``, and the
  revocation (``revoked_at`` / ``revoked_by``).
- ``invite_link_redemptions``: one row per (link, person): ``pending`` for a
  sign-up waiting for its email confirmation, ``joined`` once the
  memberships were granted, ``rejected`` when the link was revoked (or its
  creator lost the right to invite) before the confirmation arrived.

Pure additive. Idempotent: guards on table existence, safe to re-run.

Revision ID: 196_invite_links
Revises: 195_project_enable_questionnaires
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "196_invite_links"
down_revision = "195_project_enable_questionnaires"
branch_labels = None
depends_on = None


ROLE_ENUM = postgresql.ENUM(
    "ORG_ADMIN", "CONTRIBUTOR", "ANNOTATOR", name="organizationrole", create_type=False
)


def _table_exists(table: str) -> bool:
    return table in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _table_exists("invite_links"):
        op.create_table(
            "invite_links",
            sa.Column("id", sa.String(), primary_key=True, index=True),
            sa.Column(
                "organization_id",
                sa.String(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "group_id",
                sa.String(),
                sa.ForeignKey("organization_groups.id", ondelete="CASCADE"),
                nullable=True,
                index=True,
            ),
            sa.Column("role", ROLE_ENUM, nullable=False),
            sa.Column("group_role", ROLE_ENUM, nullable=True),
            sa.Column("label", sa.String(length=200), nullable=True),
            sa.Column(
                "token_hash", sa.String(length=64), nullable=False, unique=True, index=True
            ),
            sa.Column("token_encrypted", sa.Text(), nullable=False),
            sa.Column(
                "created_by",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("max_uses", sa.Integer(), nullable=True),
            sa.Column("use_count", sa.Integer(), server_default="0", nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "revoked_by",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.CheckConstraint(
                "(group_id IS NULL) = (group_role IS NULL)",
                name="ck_invite_links_group_role_with_group",
            ),
            sa.CheckConstraint(
                "max_uses IS NULL OR max_uses >= 1",
                name="ck_invite_links_max_uses_positive",
            ),
        )

    if not _table_exists("invite_link_redemptions"):
        op.create_table(
            "invite_link_redemptions",
            sa.Column("id", sa.String(), primary_key=True, index=True),
            sa.Column(
                "invite_link_id",
                sa.String(),
                sa.ForeignKey("invite_links.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "user_id",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("joined_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "invite_link_id", "user_id", name="uq_invite_link_redemption"
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'joined', 'rejected')",
                name="ck_invite_link_redemptions_status",
            ),
        )


def downgrade() -> None:
    if _table_exists("invite_link_redemptions"):
        op.drop_table("invite_link_redemptions")
    if _table_exists("invite_links"):
        op.drop_table("invite_links")
