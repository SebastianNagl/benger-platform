"""Drop the post-annotation questionnaire leftovers and projects.is_published

Migration 165 moved the post-annotation questionnaire into
``project_questionnaires`` (trigger ``after_submit``) and every answer into
``questionnaire_responses``, copying each ``post_annotation_responses`` row
with its id. The old storage stayed for one release so a rollback still
found it:

- ``projects.questionnaire_enabled`` and ``projects.questionnaire_config``,
  which the API kept in step with the after_submit questionnaire;
- the ``post_annotation_responses`` table, no longer written or read.

That release has shipped, and no code reads or writes them anymore, so this
revision drops them. It also drops ``projects.is_published``, which no
model, access check or query has read since before migration 153 (report
publication is ``project_reports.is_published`` and stays).

Upgrade first checks that every ``post_annotation_responses`` row has its
copy in ``questionnaire_responses`` (same id); if one does not, it raises
and drops nothing, so no answer is lost. Columns and the table that are
already gone are skipped, so a re-run, or a database built from the models,
is a no-op.

Downgrade recreates the columns and the (empty) table as production had
them before this revision, and refills the two questionnaire columns from
each project's after_submit questionnaire, which the release before this
one kept them equal to. ``is_published`` comes back FALSE for every project.

Revision ID: 172_drop_legacy_questionnaire_columns
Revises: 170_grading_release_mode
Create Date: 2026-12-01
"""

from sqlalchemy import inspect, text

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "172_drop_legacy_questionnaire_columns"
down_revision = "170_grading_release_mode"
branch_labels = None
depends_on = None

_TABLE = "post_annotation_responses"
_COLUMNS = ("questionnaire_enabled", "questionnaire_config", "is_published")


def _tables() -> set:
    return set(inspect(op.get_bind()).get_table_names())


def _project_columns() -> set:
    return {col["name"] for col in inspect(op.get_bind()).get_columns("projects")}


def upgrade() -> None:
    tables = _tables()
    columns = [c for c in _COLUMNS if c in _project_columns()]
    if _TABLE not in tables and not columns:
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
                "172_drop_legacy_questionnaire_columns: refusing to drop "
                f"post_annotation_responses: {missing} row(s) have no copy in "
                "questionnaire_responses (migration 165 copies them by id). "
                "Copy or delete them, then re-run."
            )
        op.drop_table(_TABLE)
    for column in columns:
        op.drop_column("projects", column)


def downgrade() -> None:
    columns = _project_columns()
    if "questionnaire_enabled" not in columns:
        op.add_column(
            "projects",
            sa.Column(
                "questionnaire_enabled",
                sa.Boolean(),
                nullable=False,
                server_default="false",
            ),
        )
    if "questionnaire_config" not in columns:
        op.add_column("projects", sa.Column("questionnaire_config", sa.Text(), nullable=True))
    if "is_published" not in columns:
        op.add_column(
            "projects",
            sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "project_questionnaires" in _tables():
        op.execute(
            "UPDATE projects p SET questionnaire_enabled = q.enabled, "
            "questionnaire_config = q.config "
            "FROM project_questionnaires q "
            "WHERE q.project_id = p.id AND q.trigger = 'after_submit'"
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
