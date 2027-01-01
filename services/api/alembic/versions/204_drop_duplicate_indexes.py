"""Drop indexes that duplicate a primary key or unique constraint

Most tables were created with ``id = Column(..., primary_key=True,
index=True)``, which gives the id column two identical B-tree indexes: the
primary key's and a plain ``ix_<table>_id``. A few tables got the same pair
for a unique constraint (``uq_ps_scope`` and ``ix_ps_lookup``, the unique
``token`` of share links plus its plain index, and so on). The second index
is never chosen over the first and is maintained on every insert, update of
the key and delete; on production the 51 copies held 75 MB. The models no
longer declare them.

The duplicates are found in the catalog rather than listed by name, because
databases built at different times carry different sets and names: an index
is dropped when another index of the same table backs a primary key or
unique constraint and has the same access method, columns, operator
classes and collations, neither has an expression or a predicate, and the
dropped one backs no constraint (a foreign key may depend on a unique
index; such an index is kept). Only the ``public`` schema is looked at.

Operational note: every drop is ``DROP INDEX CONCURRENTLY`` in an
autocommit block, so it waits for running transactions on the table but
blocks neither reads nor writes. Idempotent: a second run finds nothing.
Downgrade does not recreate the copies: they hold no information, and the
previous release reads through the constraint indexes as well.

Revision ID: 204_drop_duplicate_indexes
Revises: 203_task_evaluation_judge_output_dedup
Create Date: 2026-12-31
"""

import logging
from typing import List

from sqlalchemy import text

from alembic import op

revision = "204_drop_duplicate_indexes"
down_revision = "203_task_evaluation_judge_output_dedup"
branch_labels = None
depends_on = None

# CONCURRENTLY drops in an autocommit block: every step keeps the 5 s
# lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

# Indexes of ``:schema`` that duplicate the index of a primary key or unique
# constraint of the same table and back no constraint themselves.
DUPLICATES_SQL = """
SELECT DISTINCT quote_ident(n.nspname) || '.' || quote_ident(dc.relname) AS name
FROM pg_index d
JOIN pg_class dc ON dc.oid = d.indexrelid
JOIN pg_namespace n ON n.oid = dc.relnamespace
JOIN pg_index k
  ON k.indrelid = d.indrelid
 AND k.indexrelid <> d.indexrelid
 AND k.indkey::text = d.indkey::text
 AND k.indclass::text = d.indclass::text
 AND k.indcollation::text = d.indcollation::text
 AND k.indexprs IS NULL AND d.indexprs IS NULL
 AND k.indpred IS NULL AND d.indpred IS NULL
JOIN pg_class kc ON kc.oid = k.indexrelid AND kc.relam = dc.relam
JOIN pg_constraint c
  ON c.conindid = k.indexrelid AND c.conrelid = k.indrelid AND c.contype IN ('p', 'u')
WHERE n.nspname = :schema
  AND d.indisvalid AND k.indisvalid
  AND NOT EXISTS (SELECT 1 FROM pg_constraint x WHERE x.conindid = d.indexrelid)
ORDER BY 1
"""


def duplicate_indexes(bind, schema: str = "public") -> List[str]:
    """Qualified names of the indexes :data:`DUPLICATES_SQL` finds."""
    return [row[0] for row in bind.execute(text(DUPLICATES_SQL), {"schema": schema})]


def drop_duplicates(bind, schema: str = "public") -> List[str]:
    """Drop every duplicate index of ``schema`` concurrently (``bind`` must
    be in autocommit mode) and return their names."""
    dropped = duplicate_indexes(bind, schema)
    for name in dropped:
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
    return dropped


def upgrade() -> None:
    with op.get_context().autocommit_block():
        dropped = drop_duplicates(op.get_bind())
    logger.info("dropped %s duplicate indexes: %s", len(dropped), ", ".join(dropped))


def downgrade() -> None:
    # The dropped indexes were copies of constraint indexes; nothing to restore.
    pass
