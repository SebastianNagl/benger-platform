"""One release mode per project for the human Korrektur grades

``projects.human_grade_release_mode`` (``VARCHAR(16)``, NULL or
``immediate`` / ``review``, CHECK ``ck_projects_human_grade_release_mode``):
whether a grade an editor saves in the Korrektur reaches the participants
at once (``immediate``) or is held until an editor releases it there
(``review``). It is independent of ``grading_release_mode`` (migration
170), which decides for the automatic gradings only. NULL means
``immediate``, today's behaviour, so no project changes and there is no
backfill.

Operational note: catalog-only (a nullable column and a CHECK on the small
``projects`` table; 5 s lock_timeout, retried by env.py).

Idempotent: the column is added with IF NOT EXISTS and the constraint only
when it is missing, so a database built from the models and a re-run are
both safe.

Revision ID: 178_human_grade_release_mode
Revises: 177_korrektur_frei_human_run_singleton
Create Date: 2026-12-04
"""

from sqlalchemy import text

from alembic import op

revision = "178_human_grade_release_mode"
down_revision = "177_korrektur_frei_human_run_singleton"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_projects_human_grade_release_mode"

_ADD_COLUMN = (
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS human_grade_release_mode VARCHAR(16)"
)
_ADD_CONSTRAINT = (
    f"ALTER TABLE projects ADD CONSTRAINT {CONSTRAINT} CHECK "
    "(human_grade_release_mode IS NULL OR human_grade_release_mode IN ('immediate', 'review'))"
)


def _has_constraint(bind, name: str) -> bool:
    return bool(
        bind.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": name}
        ).scalar()
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_ADD_COLUMN)
    if not _has_constraint(op.get_bind(), CONSTRAINT):
        op.execute(_ADD_CONSTRAINT)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"ALTER TABLE projects DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS human_grade_release_mode")
