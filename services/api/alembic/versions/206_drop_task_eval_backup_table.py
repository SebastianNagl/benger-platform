"""Drop the hand-made backup table task_eval_backup_20260630

Production carries ``public.task_eval_backup_20260630`` (2.6 MB), a copy of
task evaluations taken by hand on 2026-06-30. No model, migration, script or
overlay reads it, and the database backups cover what it held.

``DROP TABLE IF EXISTS`` without ``CASCADE``: a database that never had it
is unchanged, and should anything depend on the table the drop fails
instead of removing it too. The lock is taken on that table only (5 s
lock_timeout, retried by env.py). Downgrade cannot bring the copy back and
does nothing.

Revision ID: 206_drop_task_eval_backup_table
Revises: 205_hot_path_partial_indexes
Create Date: 2026-12-31
"""

from alembic import op

revision = "206_drop_task_eval_backup_table"
down_revision = "205_hot_path_partial_indexes"
branch_labels = None
depends_on = None

# No release ever read this table: it was made by hand, outside the models.
contract_phase = "no release reads task_eval_backup_20260630, a hand-made copy"

TABLE = "task_eval_backup_20260630"


def upgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS public.{TABLE}")


def downgrade() -> None:
    # The dropped copy cannot be restored from the schema.
    pass
