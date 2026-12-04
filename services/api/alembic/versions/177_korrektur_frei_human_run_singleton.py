"""Partial unique index for the korrektur_frei human-run singleton

Sibling of migrations 037 (``korrektur_falloesung``), 061
(``korrektur_custom``), 122 (``korrektur_feedback``) and 158
(``korrektur_peer``). The extended edition's ``submit_frei_grade`` endpoint
(the free human Korrektur: one Notenpunkte grade and an overall comment,
without a grading scheme) resolves its destination run through
``get_or_create_human_eval_run(db, project_id, "korrektur_frei", ...)``,
which upserts with ``INSERT ... ON CONFLICT`` against a per-metric partial
unique index. Without this index the upsert raises "no unique or exclusion
constraint matching the ON CONFLICT specification".

One index per metric, not one combined predicate: the unique key is
``(project_id, model_id)`` with ``model_id`` always ``'human'``, so a
combined predicate would collapse the metrics' singletons into one row.

Idempotent (``IF NOT EXISTS`` / ``IF EXISTS``), like its siblings.

Revision ID: 177_korrektur_frei_human_run_singleton
Revises: 176_feature_flag_everyone_except
Create Date: 2026-12-04
"""

from alembic import op


revision = "177_korrektur_frei_human_run_singleton"
down_revision = "176_feature_flag_everyone_except"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_human_eval_run_per_project_metric_frei
        ON evaluation_runs (project_id, model_id)
        WHERE model_id = 'human'
          AND (eval_metadata ->> 'evaluation_type') = 'korrektur_frei'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_human_eval_run_per_project_metric_frei")
