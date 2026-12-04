"""Feature flags: the state ``everyone_except``

A flag in state ``everyone_except`` is on for everybody except the users and
the members of the organizations its ``feature_flag_targets`` rows name (a
denylist over the same rows an ``allowlist`` uses). The check constraint
``ck_feature_flags_state`` is replaced by one that also allows the new state;
nothing else changes, no flag row is written.

Guarded: the upgrade only replaces the constraint when it does not allow
``everyone_except`` yet, so a second run is a no-op. The downgrade turns
every ``everyone_except`` row into ``everyone`` (the state without the
exclusions; the target rows stay and are ignored there) before it restores
the old constraint, and is guarded the same way.

Revision ID: 176_feature_flag_everyone_except
Revises: 175_backfill_run_error_rows
Create Date: 2026-12-04
"""

import sqlalchemy as sa

from alembic import op


revision = "176_feature_flag_everyone_except"
down_revision = "175_backfill_run_error_rows"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_feature_flags_state"
NEW_STATE = "everyone_except"
STATES_BEFORE = ("off", "everyone", "allowlist")
STATES_AFTER = STATES_BEFORE + (NEW_STATE,)


def _condition(states) -> str:
    return "state IN (" + ", ".join(f"'{s}'" for s in states) + ")"


def _constraint_definition():
    """The current definition of the state check, or None without one."""
    return (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
                "JOIN pg_class t ON t.oid = c.conrelid "
                "WHERE t.relname = 'feature_flags' AND c.conname = :name"
            ),
            {"name": CONSTRAINT},
        )
        .scalar()
    )


def _replace_constraint(states) -> None:
    if _constraint_definition() is not None:
        op.drop_constraint(CONSTRAINT, "feature_flags", type_="check")
    op.create_check_constraint(CONSTRAINT, "feature_flags", _condition(states))


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    definition = _constraint_definition()
    if definition is not None and f"'{NEW_STATE}'" in definition:
        return
    _replace_constraint(STATES_AFTER)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"UPDATE feature_flags SET state = 'everyone' WHERE state = '{NEW_STATE}'")
    definition = _constraint_definition()
    if definition is not None and f"'{NEW_STATE}'" not in definition:
        return
    _replace_constraint(STATES_BEFORE)
