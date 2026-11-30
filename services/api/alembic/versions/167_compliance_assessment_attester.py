"""Who attested a compliance assessment.

- ``compliance_assessments.attested_by`` (String, FK ``users.id`` ON DELETE
  SET NULL, nullable): the user who attested.
- ``compliance_assessments.attested_by_key_id`` (String, FK ``api_keys.id``
  ON DELETE SET NULL, nullable): the access key that user acted through, if
  any.

They mirror ``created_by`` / ``created_by_key_id`` and are stamped together
with ``attested_at`` by ``compliance_records.transition_assessment``
(core 2.96). No backfill: who attested an earlier assessment was never
recorded, so those rows keep NULL.

Pure additive and idempotent: every step is guarded by an inspector check,
so a database built from the models (the test DB) runs it as a no-op.

Revision ID: 167_compliance_assessment_attester
Revises: 166_grading_review_events
Create Date: 2026-11-30
"""

from sqlalchemy import inspect

from alembic import op
import sqlalchemy as sa

revision = "167_compliance_assessment_attester"
down_revision = "166_grading_review_events"
branch_labels = None
depends_on = None

_TABLE = "compliance_assessments"
# column -> (referred table, foreign key name)
_COLUMNS = {
    "attested_by": ("users", "fk_compliance_assessments_attested_by_users"),
    "attested_by_key_id": (
        "api_keys",
        "fk_compliance_assessments_attested_by_key_id_api_keys",
    ),
}


def _columns() -> set:
    insp = inspect(op.get_bind())
    if _TABLE not in insp.get_table_names():
        return set()
    return {col["name"] for col in insp.get_columns(_TABLE)}


def _foreign_keys() -> dict:
    """Constrained column -> foreign key name, for single-column keys."""
    insp = inspect(op.get_bind())
    if _TABLE not in insp.get_table_names():
        return {}
    return {
        fk["constrained_columns"][0]: fk["name"]
        for fk in insp.get_foreign_keys(_TABLE)
        if len(fk["constrained_columns"]) == 1
    }


def upgrade() -> None:
    if _TABLE not in inspect(op.get_bind()).get_table_names():
        return
    columns = _columns()
    for column in _COLUMNS:
        if column not in columns:
            op.add_column(_TABLE, sa.Column(column, sa.String(), nullable=True))
    keys = _foreign_keys()
    for column, (referred, name) in _COLUMNS.items():
        if column not in keys:
            op.create_foreign_key(
                name, _TABLE, referred, [column], ["id"], ondelete="SET NULL"
            )


def downgrade() -> None:
    keys = _foreign_keys()
    columns = _columns()
    for column in _COLUMNS:
        if column in keys:
            op.drop_constraint(keys[column], _TABLE, type_="foreignkey")
        if column in columns:
            op.drop_column(_TABLE, column)
