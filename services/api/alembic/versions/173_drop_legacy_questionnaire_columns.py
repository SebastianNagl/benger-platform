"""Drop post_annotation_responses and projects.is_published

Migration 165 moved the post-annotation questionnaire into
``project_questionnaires`` (trigger ``after_submit``) and every answer into
``questionnaire_responses``, copying each ``post_annotation_responses`` row
with its id. The old storage stayed for one release so a rollback still
found it:

- ``projects.questionnaire_enabled`` and ``projects.questionnaire_config``,
  which the API kept in step with the after_submit questionnaire;
- the ``post_annotation_responses`` table, no longer written or read.

That release has shipped. No deployed code reads or writes the table, so
this revision drops it. It also drops ``projects.is_published``, which no
model, access check or query has read since before migration 153 (report
publication is ``project_reports.is_published`` and stays).

This release stops mapping the two questionnaire columns, but they stay in
place for one more release: migrations run before the rollout, so the old
pods, whose model still selects them, keep serving for a while and must find
them, and a ``helm rollback`` must find them too. Upgrade only sets
``server_default`` FALSE on ``questionnaire_enabled`` (when it exists), so
inserts from the new model, which no longer names the column, get FALSE
instead of violating NOT NULL. A later revision drops both columns once no
deployed code maps them.

Upgrade first checks that every ``post_annotation_responses`` row has its
copy in ``questionnaire_responses`` (same id); if one does not, it raises
and drops nothing, so no answer is lost. What is already gone is skipped,
so a re-run, or a database built from the models, is a no-op.

Downgrade recreates ``is_published`` (FALSE for every project) and the
(empty) table as production had them before this revision. The
``questionnaire_enabled`` server default stays, since migration 015 created
the column with it.

Revision ID: 173_drop_legacy_questionnaire_columns
Revises: 172_analysis_frame_hashes
Create Date: 2026-12-01
"""

from sqlalchemy import inspect, text

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "173_drop_legacy_questionnaire_columns"
down_revision = "172_analysis_frame_hashes"
branch_labels = None
depends_on = None

_TABLE = "post_annotation_responses"


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _project_columns() -> set:
    return {col["name"] for col in inspect(op.get_bind()).get_columns("projects")}


def upgrade() -> None:
    tables = _tables()
    columns = _project_columns()
    if _TABLE not in tables and "is_published" not in columns and (
        "questionnaire_enabled" not in columns
    ):
        return
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    if _TABLE in tables:
        missing = 0
        if "questionnaire_responses" in tables:
            missing = bind.execute(
                text(
                    "SELECT count(*) FROM post_annotation_responses par "
                    "WHERE NOT EXISTS (SELECT 1 FROM questionnaire_responses qr "
                    "WHERE qr.id = par.id)"
                )
            ).scalar()
        else:
            missing = bind.execute(text("SELECT count(*) FROM post_annotation_responses")).scalar()
        if missing:
            raise RuntimeError(
                "173_drop_legacy_questionnaire_columns: refusing to drop "
                f"post_annotation_responses: {missing} row(s) have no copy in "
                "questionnaire_responses (migration 165 copies them by id). "
                "Copy or delete them, then re-run."
            )
        op.drop_table(_TABLE)
    if "is_published" in columns:
        op.drop_column("projects", "is_published")
    if "questionnaire_enabled" in columns:
        op.alter_column("projects", "questionnaire_enabled", server_default=sa.false())


def downgrade() -> None:
    if "is_published" not in _project_columns():
        op.add_column(
            "projects",
            sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if _TABLE not in _tables():
        op.create_table(
            _TABLE,
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("annotation_id", sa.String(), nullable=False),
            sa.Column("task_id", sa.String(), nullable=False),
            sa.Column("project_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("result", JSONB(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("config_hash", sa.String(length=64), nullable=True),
            sa.ForeignKeyConstraint(["annotation_id"], ["annotations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_par_id", _TABLE, ["id"])
        op.create_index(
            "ix_post_annotation_responses_annotation_id", _TABLE, ["annotation_id"], unique=True
        )
        op.create_index("ix_par_project_id", _TABLE, ["project_id"])
        op.create_index("ix_par_user_project", _TABLE, ["user_id", "project_id"])
