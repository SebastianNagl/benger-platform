"""Move the stored ground truths, predictions and case data into content_blobs

Migration 209 added the content-addressed store; this revision makes sure
every value the rows still carry inline (``task_evaluations.ground_truth``
and ``prediction``, ``generations.case_data``) ends up in it, so each
distinct text is stored once and the rows reference it
(services/shared/content_blobs.py).

* A trigger on each table moves any inline value a writer still sends into
  the store as the row is written (a raw SQL script). A blob's key is the SHA-256 of the exact
  stored text (the JSON text for the JSON columns), byte for byte what the
  row held, so nothing changes for a reader and rows of equal texts share
  one blob.
* A partial index per table lists the rows that still hold an inline value.
  The rows written before this revision are moved by the worker in the
  background (``content_blobs.move_inline_texts``, the beat task
  ``tasks.move_inline_content_texts``, every ten minutes), in batches of 500
  rows that skip rows other transactions hold, until the indexes are empty.
  Readers fall back to the inline value until then, so nothing waits for it.

Deploy order: the workers and beat of the previous release are scaled to
zero before this revision runs (it ships in the downtime window). That
release knows no references: its upsert of a regraded row sets the inline
values the trigger has cleared and none of the references, which leaves the
row with neither, and its readers see None for every moved row. Rows left
that way are logged by the readers and reported by the background move
(``content_blobs.report_missing_texts``).

Why not in the migration job: on a copy shaped like production (733,594 task
evaluations, 71,176 generations, 12.5 GB of inline text) moving everything
in ctid batches took 335 s on 2 CPUs, about 60 percent of it writing the new
row versions into the twelve indexes of task_evaluations, which production
has more of than the copy. The job's limit is 300 s. Here the job only
builds two partial indexes (under a second on that copy); the background
move took about 0.4 ms per row there.

Freed space is reused by later writes; returning it to the operating system
needs a ``VACUUM FULL task_evaluations, generations`` (197 s on that copy,
17 GB down to 3.75 GB), an operator step.

Downgrade drops the triggers and the indexes, then puts every value back
inline, in batches of heap blocks outside a transaction (437 s on that copy);
the blobs stay until migration 209's downgrade drops the table.

Revision ID: 210_content_blobs_backfill
Revises: 209_content_blobs
Create Date: 2026-12-31
"""

import logging

from sqlalchemy import text

from alembic import op

revision = "210_content_blobs_backfill"
down_revision = "209_content_blobs"
branch_labels = None
depends_on = None

# CONCURRENTLY index builds and batched writes in an autocommit block: keeps
# the 5 s lock_timeout but gets no 60 s statement_timeout
# (utils/migration_timeouts.py).
concurrently = True

logger = logging.getLogger("alembic.runtime.migration")

RESTORE_BLOCKS = 500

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

#: table -> [(inline column, reference, json?)]
TABLES = {
    "task_evaluations": [
        ("ground_truth", "ground_truth_sha256", True),
        ("prediction", "prediction_sha256", True),
    ],
    "generations": [("case_data", "case_data_sha256", False)],
}


def _inline_index(table: str) -> str:
    return f"ix_{table}_inline_texts"


def _any_inline(table: str) -> str:
    return " OR ".join(f"{inline} IS NOT NULL" for inline, _r, _j in TABLES[table])


def _move_function(table: str) -> str:
    moves = "\n".join(
        f"""    IF NEW.{inline} IS NOT NULL THEN
        NEW.{ref} := content_blobs_put(CAST(NEW.{inline} AS text));
        NEW.{inline} := NULL;
    END IF;"""
        for inline, ref, _json in TABLES[table]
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


def install(bind) -> None:
    """The move triggers and the partial indexes of the rows left to move
    (``bind`` in autocommit mode; idempotent)."""
    bind.execute(text(PUT_FUNCTION))
    for table in TABLES:
        bind.execute(text(_move_function(table)))
        bind.execute(text(_move_trigger(table)))
    for table in TABLES:
        name = _inline_index(table)
        state = _index_state(bind, name)
        if state is False:
            bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        if state is not True:
            bind.execute(
                text(f"CREATE INDEX CONCURRENTLY {name} ON {table} (id) WHERE {_any_inline(table)}")
            )


def upgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        install(bind)
        for table in TABLES:
            left = bind.execute(
                text(f"SELECT count(*) FROM {table} WHERE {_any_inline(table)}")
            ).scalar()
            logger.info("%s: %s rows left for the background move into content_blobs", table, left)


_RANGE = (
    "t.ctid >= CAST('(' || CAST(:first AS text) || ',0)' AS tid) "
    "AND t.ctid < CAST('(' || CAST(:last AS text) || ',0)' AS tid)"
)


def _column_type(bind, table: str, column: str) -> str:
    """The column's own type: ``json`` on production, ``jsonb`` on a database
    built from the migrations."""
    return bind.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = CAST(:table AS regclass) AND attname = :column"
        ),
        {"table": table, "column": column},
    ).scalar()


def _restore_sql(bind, table: str) -> str:
    fields = TABLES[table]
    sets = ",\n    ".join(
        [
            f"{inline} = COALESCE(r.{inline}, "
            + (
                f"CAST(b{i}.body AS {_column_type(bind, table, inline)})"
                if j
                else f"b{i}.body"
            )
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


def _blocks(bind, table: str) -> int:
    return int(
        bind.execute(
            text(f"SELECT pg_relation_size('{table}') / current_setting('block_size')::int")
        ).scalar()
    )


def restore(bind, blocks: int = RESTORE_BLOCKS) -> None:
    """Drop the triggers and the indexes and put every value back inline,
    ``blocks`` heap blocks per statement (``bind`` in autocommit mode)."""
    for table in TABLES:
        bind.execute(text(f"DROP TRIGGER IF EXISTS trg_{table}_move_texts ON {table}"))
        bind.execute(text(f"DROP FUNCTION IF EXISTS {table}_move_texts()"))
        bind.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_inline_index(table)}"))
    bind.execute(text("DROP FUNCTION IF EXISTS content_blobs_put(text)"))
    for table in TABLES:
        statement = text(_restore_sql(bind, table))
        end = _blocks(bind, table)
        for first in range(0, end + 1, blocks):
            bind.execute(statement, {"first": first, "last": first + blocks})


def downgrade() -> None:
    with op.get_context().autocommit_block():
        restore(op.get_bind())
