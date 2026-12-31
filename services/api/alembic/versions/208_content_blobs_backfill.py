"""Move the stored ground truths, predictions and case data into content_blobs

Migration 207 added the content-addressed store; this revision moves the
values every row still carries inline (``task_evaluations.ground_truth`` and
``prediction``, ``generations.case_data``) into it, so each distinct text is
stored once and the rows reference it (services/shared/content_blobs.py).

* A trigger on each table moves any inline value a writer still sends into
  the store as the row is written: a worker of the previous release during
  the rollout, a raw SQL script. From here on no row keeps an inline value,
  so the cleanup migration that drops the columns has nothing left to move.
* The backfill: every row with an inline value gets the reference of its
  text and loses the inline copy. A blob's key is the SHA-256 of the exact
  stored text (the JSON text for the JSON columns), byte for byte what the
  row held, so nothing changes for a reader and the rows of equal texts
  share one blob.

Operational note: the backfill runs outside the migration transaction
(``autocommit_block``), like migration 203: ``FILL_BLOCKS`` heap blocks per
statement, each its own short transaction. A statement hashes the batch's
texts, writes the blobs not stored yet (only then is a text read a second
time) and updates the rows that are still the version it read (``xmin``), so
a concurrent write is never overwritten; a row skipped that way is picked up
by the next pass, which reads only rows that still hold a value. The update
touches no column of the metric-keys mirror trigger and leaves
``updated_at`` alone: the row's content does not change. A run cut short keeps
the batches it committed. The space of the old copies is reused by later
writes; returning it to the operating system needs a ``VACUUM FULL`` of
``task_evaluations`` and ``generations``, an operator step.

Downgrade puts every value back inline (batched the same way) after dropping
the triggers; the blobs stay until migration 207's downgrade drops the table.

Revision ID: 208_content_blobs_backfill
Revises: 207_content_blobs
Create Date: 2026-12-31
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "208_content_blobs_backfill"
down_revision = "207_content_blobs"
branch_labels = None
depends_on = None

# Batched rewrite in an autocommit block: keeps the 5 s lock_timeout but gets
# no 60 s statement_timeout (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

FILL_BLOCKS = 500
#: Passes over the table: the first moves nearly everything, a later one the
#: rows a concurrent write made the first skip.
MAX_PASSES = 3

PUT_FUNCTION = """
CREATE OR REPLACE FUNCTION content_blobs_put(content text) RETURNS varchar AS $fn$
DECLARE
    key varchar(64) := encode(sha256(convert_to(content, 'UTF8')), 'hex');
BEGIN
    -- Written if missing, then locked until the writer commits, so the
    -- orphan sweep cannot delete it before the row referencing it lands.
    FOR attempt IN 1..3 LOOP
        INSERT INTO content_blobs (sha256, body) VALUES (key, content)
        ON CONFLICT (sha256) DO NOTHING;
        PERFORM 1 FROM content_blobs WHERE sha256 = key FOR KEY SHARE;
        IF FOUND THEN
            RETURN key;
        END IF;
    END LOOP;
    RAISE EXCEPTION 'content blob % vanished while being written', key;
END;
$fn$ LANGUAGE plpgsql
"""

#: table -> (trigger function, trigger, [(inline column, reference, json?)])
TABLES = {
    "task_evaluations": [
        ("ground_truth", "ground_truth_sha256", True),
        ("prediction", "prediction_sha256", True),
    ],
    "generations": [("case_data", "case_data_sha256", False)],
}


def _as_text(column: str, is_json: bool, alias: str = "NEW") -> str:
    return f"CAST({alias}.{column} AS text)" if is_json else f"{alias}.{column}"


def _move_function(table: str) -> str:
    moves = "\n".join(
        f"""    IF NEW.{inline} IS NOT NULL THEN
        NEW.{ref} := content_blobs_put({_as_text(inline, is_json)});
        NEW.{inline} := NULL;
    END IF;"""
        for inline, ref, is_json in TABLES[table]
    )
    return f"""
CREATE OR REPLACE FUNCTION {table}_move_texts() RETURNS trigger AS $fn$
BEGIN
{moves}
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
"""


def _move_trigger(table: str) -> str:
    columns = [inline for inline, _ref, _json in TABLES[table]]
    when = " OR ".join(f"NEW.{c} IS NOT NULL" for c in columns)
    return f"""
CREATE OR REPLACE TRIGGER trg_{table}_move_texts
BEFORE INSERT OR UPDATE OF {", ".join(columns)} ON {table}
FOR EACH ROW WHEN ({when})
EXECUTE FUNCTION {table}_move_texts()
"""


def _fill_sql(table: str, where: str) -> str:
    """One statement moving the inline values of the rows ``where`` selects
    (alias ``t``)."""
    fields = TABLES[table]
    any_inline = " OR ".join(f"t.{inline} IS NOT NULL" for inline, _r, _j in fields)
    hashes = ",\n           ".join(
        f"encode(sha256(convert_to({_as_text(inline, j, 't')}, 'UTF8')), 'hex') AS h{i}"
        for i, (inline, _r, j) in enumerate(fields)
    )
    new_ctes = ",\n".join(
        f"""new{i} AS (
    SELECT DISTINCT ON (h.h{i}) h.h{i} AS sha256, h.ct FROM h
     WHERE h.h{i} IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM content_blobs c WHERE c.sha256 = h.h{i})
     ORDER BY h.h{i}
)"""
        for i in range(len(fields))
    )
    bodies = "\n    UNION ALL\n".join(
        f"    SELECT n.sha256, {_as_text(inline, j, 't')} FROM new{i} n "
        f"JOIN {table} t ON t.ctid = n.ct"
        for i, (inline, _r, j) in enumerate(fields)
    )
    sets = ",\n    ".join(
        [f"{inline} = NULL" for inline, _r, _j in fields]
        + [f"{ref} = COALESCE(h.h{i}, r.{ref})" for i, (_inline, ref, _j) in enumerate(fields)]
    )
    return f"""
WITH h AS MATERIALIZED (
    SELECT t.ctid AS ct, t.xmin AS x,
           {hashes}
      FROM {table} t
     WHERE {where} AND ({any_inline})
),
{new_ctes},
stored AS (
    INSERT INTO content_blobs (sha256, body)
{bodies}
    ON CONFLICT (sha256) DO NOTHING
)
UPDATE {table} r SET
    {sets}
FROM h
WHERE r.ctid = h.ct AND r.xmin = h.x
"""


_RANGE = (
    "t.ctid >= CAST('(' || CAST(:first AS text) || ',0)' AS tid) "
    "AND t.ctid < CAST('(' || CAST(:last AS text) || ',0)' AS tid)"
)


def _blocks(bind, table: str) -> int:
    return int(
        bind.execute(
            text(f"SELECT pg_relation_size('{table}') / current_setting('block_size')::int")
        ).scalar()
    )


def _remaining(bind, table: str) -> bool:
    any_inline = " OR ".join(f"{inline} IS NOT NULL" for inline, _r, _j in TABLES[table])
    return bool(bind.execute(text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {any_inline})")).scalar())


def install_triggers(bind) -> None:
    bind.execute(text(PUT_FUNCTION))
    for table in TABLES:
        bind.execute(text(_move_function(table)))
        bind.execute(text(_move_trigger(table)))


def move(bind, table: str, blocks: int = FILL_BLOCKS) -> int:
    """Move the inline values of ``table`` into content_blobs, ``blocks``
    heap blocks per statement, in up to ``MAX_PASSES`` passes. Returns the
    number of rows rewritten. On an autocommit connection each batch commits
    on its own."""
    statement = text(_fill_sql(table, _RANGE))
    written = 0
    for _ in range(MAX_PASSES):
        if not _remaining(bind, table):
            break
        end = _blocks(bind, table)
        for first in range(0, end + 1, blocks):
            result = bind.execute(statement, {"first": first, "last": first + blocks})
            written += max(result.rowcount or 0, 0)
    return written


def upgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        install_triggers(bind)
        for table in TABLES:
            written = move(bind, table)
            logger.info("%s: moved the stored texts of %s rows into content_blobs", table, written)
            if _remaining(bind, table):
                logger.warning(
                    "%s: rows written concurrently still hold inline texts; readers fall "
                    "back to them and the next write moves them",
                    table,
                )


def _restore_sql(table: str) -> str:
    fields = TABLES[table]
    sets = ",\n    ".join(
        [
            f"{inline} = COALESCE(r.{inline}, "
            + (f"CAST(b{i}.body AS json)" if j else f"b{i}.body")
            + ")"
            for i, (inline, _ref, j) in enumerate(fields)
        ]
        + [f"{ref} = NULL" for _inline, ref, _j in fields]
    )
    joins = "\n".join(
        f"LEFT JOIN content_blobs b{i} ON b{i}.sha256 = t.{ref}"
        for i, (_inline, ref, _j) in enumerate(fields)
    )
    any_ref = " OR ".join(f"t.{ref} IS NOT NULL" for _inline, ref, _j in fields)
    return f"""
UPDATE {table} r SET
    {sets}
FROM {table} t
{joins}
WHERE r.ctid = t.ctid AND {_RANGE} AND ({any_ref})
"""


def restore(bind, blocks: int = FILL_BLOCKS) -> None:
    """Drop the triggers and put every value back inline, ``blocks`` heap
    blocks per statement."""
    for table in TABLES:
        bind.execute(text(f"DROP TRIGGER IF EXISTS trg_{table}_move_texts ON {table}"))
        bind.execute(text(f"DROP FUNCTION IF EXISTS {table}_move_texts()"))
    bind.execute(text("DROP FUNCTION IF EXISTS content_blobs_put(text)"))
    for table in TABLES:
        statement = text(_restore_sql(table))
        end = _blocks(bind, table)
        for first in range(0, end + 1, blocks):
            bind.execute(statement, {"first": first, "last": first + blocks})


def downgrade() -> None:
    with op.get_context().autocommit_block():
        restore(op.get_bind())
