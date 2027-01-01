"""Store the judge prompts once: task_evaluations.judge_prompts_used into content_blobs

Every judge row carries the prompt provenance of its judge call
(``task_evaluations.judge_prompts_used``: the rendered system and evaluation
prompts, the criteria, the judge model and its settings), and one call
writes the same value into several rows: about 1 GB of production's
database. Migrations 209-211 moved the reference solutions, answers and case
data into ``content_blobs``; this revision does the same for the judge
prompts (services/shared/content_blobs.py, ``JUDGE_PROMPTS_FIELD``).

* ``task_evaluations.judge_prompts_used_sha256``: the reference, a foreign
  key to the store (added NOT VALID and validated at the end, over the rows
  moved by then; new writes are checked from this revision on), with an
  index for the orphan sweep.
* The inline column is renamed ``judge_prompts_used_inline``. The rubric
  overlay reads ``te.judge_prompts_used`` in raw SQL; with no column of that
  name, PostgreSQL resolves that attribute notation to the function
  ``judge_prompts_used(task_evaluations)``, which this revision points at the
  blob, falling back to the inline column. So that reader, and every other
  raw SQL reader in either notation, reads the value wherever it is stored.
* A partial index lists the rows that still hold an inline value. The
  background move of migration 210 (``content_blobs.move_inline_texts``, the
  beat task ``tasks.move_inline_content_texts``, every ten minutes) works
  through it in batches of 500 rows, until it is empty. A row whose inline
  value is JSON ``null`` (what the JSON column stored for ``None``) gets no
  blob: it reads as None, as before.

Unlike migration 210 there is no move trigger: no writer of this release
names the inline column, and a writer of the previous release fails on the
renamed column instead of writing a value (see the deploy order below).

Deploy order: as for migration 210, the previous release's workers and beat
are scaled to zero before this revision runs, and it ships in the downtime
window. Its readers keep working (their SELECT of
``task_evaluations.judge_prompts_used`` reads the function), but its writers
of task evaluation rows fail until the new release serves. That is the
rename's price, and why it is a contract phase: keeping the column's name
would leave the rubric overlay's raw SQL reading NULL for every moved row,
silently, until the overlay changes, while a failing old writer is loud and
is bounded by the downtime window. Rolling back to the previous release
therefore needs this revision's downgrade first.

Operational note: the column steps are catalog changes (5 s lock_timeout,
retried by run_with_lock_retry). The indexes build ``CONCURRENTLY`` in an
autocommit block, so reads and writes continue while they build; an index
left invalid by an interrupted build is dropped and built again. Freed
space is reused by later writes; returning it to the operating system needs
a ``VACUUM FULL task_evaluations``, an operator step.

Downgrade puts every value back inline (in batches of heap blocks outside a
transaction, like migration 210's), restores the column's name and the
function's passthrough body, and drops the reference. A moved JSON ``null``
comes back as SQL NULL, which reads the same.

Revision ID: 213_content_blobs_judge_prompts
Revises: 212_task_rubric_graphs
Create Date: 2027-01-01
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "213_content_blobs_judge_prompts"
down_revision = "212_task_rubric_graphs"
branch_labels = None
depends_on = None

# The rename breaks the previous release's writers of task evaluation rows
# (see the docstring): acceptable only in the downtime window.
contract_phase = (
    "ships in the downtime window with migration 210's deploy order (no writer of "
    "the previous release runs); its readers of judge_prompts_used read the function"
)

# CONCURRENTLY index builds and batched writes in an autocommit block: keeps
# the 5 s lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

TABLE = "task_evaluations"
COLUMN = "judge_prompts_used"
INLINE = "judge_prompts_used_inline"
REFERENCE = "judge_prompts_used_sha256"
CONSTRAINT = f"fk_{TABLE}_{REFERENCE}"
REFERENCE_INDEX = f"ix_{TABLE}_{REFERENCE}"
INLINE_INDEX = f"ix_{TABLE}_inline_judge_prompts"

RESTORE_BLOCKS = 500

# The same text as content_blobs.JUDGE_PROMPTS_READ_FUNCTION, kept verbatim
# here because a migration never imports the application code.
READ_FUNCTION = (
    "CREATE OR REPLACE FUNCTION judge_prompts_used(task_evaluations) RETURNS json "
    "LANGUAGE sql STABLE AS $fn$ SELECT COALESCE((SELECT CAST(b.body AS json) "
    "FROM content_blobs b WHERE b.sha256 = $1.judge_prompts_used_sha256), "
    "CAST($1.judge_prompts_used_inline AS json)) $fn$"
)

# Migration 209's body, for the downgrade.
PASSTHROUGH_FUNCTION = (
    "CREATE OR REPLACE FUNCTION judge_prompts_used(task_evaluations) RETURNS json "
    "LANGUAGE sql STABLE AS $fn$ SELECT CAST($1.judge_prompts_used AS json) $fn$"
)


def _columns(bind) -> set:
    return set(
        bind.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = :table"
            ),
            {"table": TABLE},
        ).scalars()
    )


def _constraint_exists(bind) -> bool:
    return bool(
        bind.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": CONSTRAINT}
        ).scalar()
    )


def _index_state(bind, name: str):
    """None (missing), True (valid) or False (left invalid by an
    interrupted concurrent build)."""
    return bind.execute(
        text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = :name AND n.nspname = current_schema()"
        ),
        {"name": name},
    ).scalar()


def apply(bind) -> None:
    """The reference, the renamed inline column and the read function, in
    one transaction, so no reader ever sees the column renamed under the old
    function body (idempotent)."""
    bind.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {REFERENCE} varchar(64)"))
    if COLUMN in _columns(bind):
        bind.execute(text(f"ALTER TABLE {TABLE} RENAME COLUMN {COLUMN} TO {INLINE}"))
    if not _constraint_exists(bind):
        bind.execute(
            text(
                f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} FOREIGN KEY ({REFERENCE}) "
                "REFERENCES content_blobs (sha256) NOT VALID"
            )
        )
    bind.execute(text(READ_FUNCTION))


def build(bind) -> None:
    """The partial index of the rows left to move and the reference's index,
    then the constraint validated (``bind`` in autocommit mode;
    idempotent)."""
    for name, definition in (
        (INLINE_INDEX, f"ON {TABLE} (id) WHERE {INLINE} IS NOT NULL"),
        (REFERENCE_INDEX, f"ON {TABLE} ({REFERENCE})"),
    ):
        state = _index_state(bind, name)
        if state is False:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        if state is not True:
            bind.execute(text(f"CREATE INDEX CONCURRENTLY {name} {definition}"))
    bind.execute(text(f"ALTER TABLE {TABLE} VALIDATE CONSTRAINT {CONSTRAINT}"))


def upgrade() -> None:
    bind = op.get_bind()
    apply(bind)
    with op.get_context().autocommit_block():
        build(bind)
        left = bind.execute(text(f"SELECT count(*) FROM {TABLE} WHERE {INLINE} IS NOT NULL")).scalar()
        logger.info("%s: %s rows left for the background move of the judge prompts", TABLE, left)


_RANGE = (
    "t.ctid >= CAST('(' || CAST(:first AS text) || ',0)' AS tid) "
    "AND t.ctid < CAST('(' || CAST(:last AS text) || ',0)' AS tid)"
)


def _column_type(bind) -> str:
    """The inline column's own type: ``json`` on production, ``jsonb`` on a
    database built from the migrations."""
    return bind.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = CAST(:table AS regclass) AND attname = :column"
        ),
        {"table": TABLE, "column": INLINE},
    ).scalar()


def restore(bind, blocks: int = RESTORE_BLOCKS) -> None:
    """Drop the indexes and put every value back inline, ``blocks`` heap
    blocks per statement (``bind`` in autocommit mode)."""
    for name in (INLINE_INDEX, REFERENCE_INDEX):
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
    if INLINE in _columns(bind):
        statement = text(
            f"""
UPDATE {TABLE} r SET
    {INLINE} = COALESCE(r.{INLINE}, CAST(b.body AS {_column_type(bind)})),
    {REFERENCE} = NULL
FROM {TABLE} t
LEFT JOIN content_blobs b ON b.sha256 = t.{REFERENCE}
WHERE r.ctid = t.ctid AND {_RANGE} AND t.{REFERENCE} IS NOT NULL
"""
        )
        end = int(
            bind.execute(
                text(f"SELECT pg_relation_size('{TABLE}') / current_setting('block_size')::int")
            ).scalar()
        )
        for first in range(0, end + 1, blocks):
            bind.execute(statement, {"first": first, "last": first + blocks})


def revert(bind) -> None:
    """Undo :func:`apply` once :func:`restore` put every value back inline:
    the column's old name and the function's passthrough body, in one
    transaction, then the reference dropped."""
    if INLINE in _columns(bind):
        bind.execute(text(f"ALTER TABLE {TABLE} RENAME COLUMN {INLINE} TO {COLUMN}"))
    bind.execute(text(PASSTHROUGH_FUNCTION))
    bind.execute(text(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {CONSTRAINT}"))
    bind.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {REFERENCE}"))


def downgrade() -> None:
    with op.get_context().autocommit_block():
        restore(op.get_bind())
    revert(op.get_bind())
