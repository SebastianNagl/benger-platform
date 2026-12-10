"""Precomputed per-project statistics for the LLM leaderboard.

The precomputed `llm_leaderboard_scores` rows cover only the default scopes
('all', 'public', 'tum'), so every explicit project filter aggregated
task_evaluations live. For the largest projects that scan runs past the API's
statement timeout and the leaderboard answered 503.

Two tables hold what a project filter needs instead, rebuilt by the Celery
task `recompute_aggregates`:

- `llm_leaderboard_project_stats`: one row per (period, project, model,
  metric) with the value count, sum, sum of squared deviations from the mean
  (`m2`), minimum and maximum. Rows of several projects merge exactly into
  their combined mean and sample standard deviation.
- `llm_leaderboard_project_rollups`: one row per (period, project, model)
  with the distinct runs, distinct generations, TaskEvaluation rows and the
  latest run completion. These add up across projects.

The unique constraints lead with (period, project_id), which is how the API
reads them. `project_id` is NULL for runs without a project (legacy rows):
only the unfiltered merge includes them, as the unfiltered live aggregation
does, and NULLS NOT DISTINCT keeps those cells unique too. Both tables start empty; the first recompute after the deploy
fills them, and until then a project filter keeps aggregating live.

Idempotent: tables and constraints are created only when missing.

Revision ID: 186_llm_leaderboard_project_stats
Revises: 185_factuality_legacy
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "186_llm_leaderboard_project_stats"
down_revision = "185_factuality_legacy"
branch_labels = None
depends_on = None


def _table_exists(name: str) -> bool:
    return name in inspect(op.get_bind()).get_table_names()


def upgrade():
    if not _table_exists("llm_leaderboard_project_stats"):
        op.create_table(
            "llm_leaderboard_project_stats",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("model_id", sa.String(), nullable=False),
            sa.Column(
                "project_id",
                sa.String(),
                nullable=True,
                comment="NULL for runs without a project",
            ),
            sa.Column(
                "period",
                sa.String(),
                nullable=False,
                comment="'overall' | 'monthly' | 'weekly'",
            ),
            sa.Column("metric", sa.String(), nullable=False),
            sa.Column("n", sa.Integer(), nullable=False),
            sa.Column("total", sa.Float(), nullable=False),
            sa.Column(
                "m2",
                sa.Float(),
                nullable=False,
                comment="Sum of squared deviations from the project mean",
            ),
            sa.Column("min_value", sa.Float(), nullable=False),
            sa.Column("max_value", sa.Float(), nullable=False),
            sa.Column(
                "computed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "period",
                "project_id",
                "model_id",
                "metric",
                name="uq_llps_cell",
                postgresql_nulls_not_distinct=True,
            ),
        )

    if not _table_exists("llm_leaderboard_project_rollups"):
        op.create_table(
            "llm_leaderboard_project_rollups",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("model_id", sa.String(), nullable=False),
            sa.Column(
                "project_id",
                sa.String(),
                nullable=True,
                comment="NULL for runs without a project",
            ),
            sa.Column(
                "period",
                sa.String(),
                nullable=False,
                comment="'overall' | 'monthly' | 'weekly'",
            ),
            sa.Column("evaluation_count", sa.Integer(), nullable=False),
            sa.Column("generation_count", sa.Integer(), nullable=False),
            sa.Column("samples_evaluated", sa.Integer(), nullable=False),
            sa.Column(
                "last_evaluated_at", sa.DateTime(timezone=True), nullable=True
            ),
            sa.Column(
                "computed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "period",
                "project_id",
                "model_id",
                name="uq_llpr_cell",
                postgresql_nulls_not_distinct=True,
            ),
        )


def downgrade():
    if _table_exists("llm_leaderboard_project_rollups"):
        op.drop_table("llm_leaderboard_project_rollups")
    if _table_exists("llm_leaderboard_project_stats"):
        op.drop_table("llm_leaderboard_project_stats")
