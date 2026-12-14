"""Drop projects.questionnaire_enabled and projects.questionnaire_config

Migration 165 moved the post-annotation questionnaire into
``project_questionnaires`` (trigger ``after_submit``). The two #1208 columns
on ``projects`` stayed while deployed code still mapped them: migration 173
gave ``questionnaire_enabled`` a server default FALSE and left both in place
for one more release, because the pods of the release before it still
selected them. That release is gone; no deployed model, query or overlay
names either column, so this revision drops them. (``projects.is_published``,
the other unmapped column, was already dropped by migration 173.)

Upgrade first checks that every project with a legacy questionnaire
(``questionnaire_enabled`` TRUE or a non-blank ``questionnaire_config``) has
its ``after_submit`` questionnaire; if one does not, it raises and drops
nothing, so no questionnaire is lost. Columns already gone are skipped, so a
re-run, or a database built from the models, is a no-op.

Downgrade recreates both columns as migration 015 and 173 left them
(``questionnaire_enabled`` NOT NULL with server default FALSE,
``questionnaire_config`` nullable TEXT) and fills them from each project's
``after_submit`` questionnaire, which the API kept them in step with.

Revision ID: 187_drop_project_questionnaire_columns
Revises: 186_llm_leaderboard_project_stats
Create Date: 2026-12-14
"""

from sqlalchemy import inspect, text

from alembic import op
import sqlalchemy as sa


revision = "187_drop_project_questionnaire_columns"
down_revision = "186_llm_leaderboard_project_stats"
branch_labels = None
depends_on = None

_COLUMNS = ("questionnaire_enabled", "questionnaire_config")


def _project_columns() -> set:
    return {col["name"] for col in inspect(op.get_bind()).get_columns("projects")}


def _has_table(name: str) -> bool:
    return name in inspect(op.get_bind()).get_table_names()


def _legacy_condition(columns: set) -> str:
    parts = []
    if "questionnaire_enabled" in columns:
        parts.append("p.questionnaire_enabled IS TRUE")
    if "questionnaire_config" in columns:
        parts.append("COALESCE(btrim(p.questionnaire_config), '') <> ''")
    return " OR ".join(parts)


def upgrade() -> None:
    present = _project_columns() & set(_COLUMNS)
    if not present:
        return
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    condition = _legacy_condition(present)
    if _has_table("project_questionnaires"):
        query = (
            "SELECT count(*) FROM projects p WHERE (" + condition + ") "
            "AND NOT EXISTS (SELECT 1 FROM project_questionnaires q "
            "WHERE q.project_id = p.id AND q.trigger = 'after_submit')"
        )
    else:
        query = "SELECT count(*) FROM projects p WHERE " + condition
    missing = bind.execute(text(query)).scalar()
    if missing:
        raise RuntimeError(
            "187_drop_project_questionnaire_columns: refusing to drop "
            f"projects.questionnaire_enabled/questionnaire_config: {missing} "
            "project(s) have a legacy questionnaire but no after_submit row in "
            "project_questionnaires (migration 165 copies them). Copy or clear "
            "them, then re-run."
        )
    for column in _COLUMNS:
        if column in present:
            op.drop_column("projects", column)


def downgrade() -> None:
    columns = _project_columns()
    if "questionnaire_enabled" not in columns:
        op.add_column(
            "projects",
            sa.Column(
                "questionnaire_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )
    if "questionnaire_config" not in columns:
        op.add_column("projects", sa.Column("questionnaire_config", sa.Text(), nullable=True))
    if _has_table("project_questionnaires"):
        op.execute(
            "UPDATE projects p SET questionnaire_enabled = q.enabled, "
            "questionnaire_config = q.config FROM project_questionnaires q "
            "WHERE q.project_id = p.id AND q.trigger = 'after_submit'"
        )
