"""task_rubric_graphs: the key of each row, re-imports and key changes

- New column ``task_rubric_graphs.grade_scale`` (JSONB, NULL for none): the
  sheet's own Notenschlüssel with the row, so the graph's history shows
  which key the sheet had with each revision. The rows written before are
  filled with the key the sheet had when the row was written: the newest
  ``task_rubric_versions`` state of the sheet recorded up to the row's
  ``created_at`` (the version trigger records the state a transaction
  committed with the transaction's timestamp, which the row shares), else
  the sheet's current key, else NULL for a sheet that no longer exists. A
  JSON null is stored as SQL NULL, the one form of "no key".
- ``ck_task_rubric_graphs_change`` allows ``reimported`` (a new base without
  a parent after the sheet's outline changed outside the graph) and
  ``rekeyed`` (the same revision under another sheet key) besides
  ``recorded``.

The fill runs only in the step that adds the column and with the
append-only trigger of the table switched off for that one statement, in
the same transaction, so no other writer sees the trigger off. The table
holds one row per recorded graph revision, so the fill and the check of
the new constraint are short; both take the table's ACCESS EXCLUSIVE lock
under the 5 s lock_timeout. Idempotent: a database built from the models
(the test DB) already has the column and the constraint and runs it as a
no-op. Downgrade records every ``reimported`` and ``rekeyed`` row as
``recorded`` (the one value the older constraint allows; the trigger is
switched off for that statement too) and drops the column.

Revision ID: 214_task_rubric_graph_changes
Revises: 213_content_blobs_judge_prompts
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "214_task_rubric_graph_changes"
down_revision = "213_content_blobs_judge_prompts"
branch_labels = None
depends_on = None

TABLE = "task_rubric_graphs"
CONSTRAINT = "ck_task_rubric_graphs_change"
#: ``project_models.TASK_RUBRIC_GRAPH_CHANGES`` (a migration never imports the models).
CHANGES = ("recorded", "reimported", "rekeyed")
OLD_CHANGES = ("recorded",)
APPEND_ONLY_TRIGGER = "trg_task_rubric_graphs_append_only"

FILL_KEYS = f"""
UPDATE {TABLE} g
SET grade_scale = NULLIF(
    CASE
        WHEN EXISTS (
            SELECT 1 FROM task_rubric_versions v
            WHERE v.rubric_id = g.rubric_id AND v.created_at <= g.created_at
        )
        THEN (
            SELECT v.grade_scale FROM task_rubric_versions v
            WHERE v.rubric_id = g.rubric_id AND v.created_at <= g.created_at
            ORDER BY v.version DESC
            LIMIT 1
        )
        ELSE (SELECT r.grade_scale FROM task_rubrics r WHERE r.id = g.rubric_id)
    END,
    'null'::jsonb
)
"""


def _columns(table: str) -> set:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def _constraint_definition(bind):
    return bind.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE c.conname = :name AND t.relname = :table AND n.nspname = current_schema()"
        ),
        {"name": CONSTRAINT, "table": TABLE},
    ).scalar()


def _allows(definition, changes) -> bool:
    """Whether the stored constraint allows exactly ``changes``."""
    if definition is None:
        return False
    return all(f"'{c}'" in definition for c in changes) and definition.count("'") == 2 * len(
        changes
    )


def _set_constraint(changes) -> None:
    bind = op.get_bind()
    if _allows(_constraint_definition(bind), changes):
        return
    op.execute(text(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {CONSTRAINT}"))
    allowed = ", ".join(f"'{c}'" for c in changes)
    op.execute(
        text(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK (change IN ({allowed}))")
    )


def _without_append_only(statement: str) -> None:
    op.execute(text(f"ALTER TABLE {TABLE} DISABLE TRIGGER {APPEND_ONLY_TRIGGER}"))
    op.execute(text(statement))
    op.execute(text(f"ALTER TABLE {TABLE} ENABLE TRIGGER {APPEND_ONLY_TRIGGER}"))


def upgrade() -> None:
    if "grade_scale" not in _columns(TABLE):
        op.add_column(TABLE, sa.Column("grade_scale", JSONB(), nullable=True))
        _without_append_only(FILL_KEYS)
    _set_constraint(CHANGES)


def downgrade() -> None:
    allowed = ", ".join(f"'{c}'" for c in OLD_CHANGES)
    _without_append_only(f"UPDATE {TABLE} SET change = 'recorded' WHERE change NOT IN ({allowed})")
    _set_constraint(OLD_CHANGES)
    if "grade_scale" in _columns(TABLE):
        op.drop_column(TABLE, "grade_scale")
