"""Store the repeated long texts once: content_blobs and the row references

Every task evaluation row carried its own copy of the reference solution
(``task_evaluations.ground_truth``) and of the graded answer
(``prediction``), and every generation row a copy of the task input its
prompt was built from (``generations.case_data``): the same Musterlösung
once per metric, judge, run and model, about 5.5 GB of a 10 GB production
database. This revision adds the content-addressed store; migration 210
installs the triggers that move inline values a writer still sends and the
partial indexes of the rows still holding one, the background beat task
``tasks.move_inline_content_texts`` moves the existing values later, and
migration 211 indexes the references (services/shared/content_blobs.py).

* ``content_blobs (sha256, body, created_at)``: one row per distinct text,
  keyed by the SHA-256 (hex) of its UTF-8 bytes. A check constraint ties the
  key to the body, and a trigger rejects every UPDATE, so a stored text can
  never change: the exact run-time text of a row stays provable.
* ``task_evaluations.ground_truth_sha256`` and ``prediction_sha256``,
  ``generations.case_data_sha256``: the references, foreign keys to the
  store (added NOT VALID; migration 211 validates them over the rows moved
  by then, and new writes are checked from this revision on).
* The inline columns lose NOT NULL: a row with a reference has none. They
  stay until a later cleanup migration drops them, and readers fall back to
  them while a row has no reference yet.
* SQL functions ``ground_truth(task_evaluations)``,
  ``prediction(task_evaluations)``, ``judge_prompts_used(task_evaluations)``
  and ``case_data(generations)`` return a row's value wherever it is
  stored. Raw SQL reads ``ground_truth(te)`` in functional notation; once the
  inline columns are dropped, the attribute notation ``te.ground_truth``
  resolves to these functions as well, so old queries keep working.
  ``judge_prompts_used`` is not moved yet (the rubric overlay reads it in raw
  SQL); its function lets such readers switch first.

Deploy order: the workers and beat of the previous release are scaled to
zero before migration 210 runs (it ships in the downtime window); a release
that does not know the references must not write or read the rows once
their texts move (see migration 210 and services/shared/content_blobs.py).

Operational note: catalog changes only. The ALTERs take their table lock
for a moment (5 s lock_timeout, retried by run_with_lock_retry).

Revision ID: 209_content_blobs
Revises: 208_provider_batch_requests
Create Date: 2026-12-31
"""

from sqlalchemy import text

from alembic import op

revision = "209_content_blobs"
down_revision = "208_provider_batch_requests"
branch_labels = None
depends_on = None

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS content_blobs (
    sha256 varchar(64) PRIMARY KEY,
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_content_blobs_sha256_of_body
        CHECK (sha256 = encode(sha256(convert_to(body, 'UTF8')), 'hex'))
)
"""

IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION content_blobs_immutable() RETURNS trigger AS $fn$
BEGIN
    RAISE EXCEPTION 'content_blobs rows are immutable; reference another blob instead'
        USING ERRCODE = 'restrict_violation';
END;
$fn$ LANGUAGE plpgsql
"""

IMMUTABLE_TRIGGER = """
CREATE OR REPLACE TRIGGER trg_content_blobs_immutable
BEFORE UPDATE ON content_blobs
FOR EACH ROW EXECUTE FUNCTION content_blobs_immutable()
"""

#: (table, reference column, inline column)
REFERENCES = (
    ("task_evaluations", "ground_truth_sha256", "ground_truth"),
    ("task_evaluations", "prediction_sha256", "prediction"),
    ("generations", "case_data_sha256", "case_data"),
)

#: Functions readable as ``name(row)``, and as ``row.name`` once the column
#: ``name`` is gone. ``(name, row type, result type, body)``.
READ_FUNCTIONS = (
    (
        "ground_truth",
        "task_evaluations",
        "json",
        "SELECT COALESCE((SELECT CAST(b.body AS json) FROM content_blobs b "
        "WHERE b.sha256 = $1.ground_truth_sha256), CAST($1.ground_truth AS json))",
    ),
    (
        "prediction",
        "task_evaluations",
        "json",
        "SELECT COALESCE((SELECT CAST(b.body AS json) FROM content_blobs b "
        "WHERE b.sha256 = $1.prediction_sha256), CAST($1.prediction AS json))",
    ),
    ("judge_prompts_used", "task_evaluations", "json", "SELECT CAST($1.judge_prompts_used AS json)"),
    (
        "case_data",
        "generations",
        "text",
        "SELECT COALESCE((SELECT b.body FROM content_blobs b "
        "WHERE b.sha256 = $1.case_data_sha256), $1.case_data)",
    ),
)


def _constraint_exists(bind, name: str) -> bool:
    return bool(
        bind.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": name}
        ).scalar()
    )


def apply(bind) -> None:
    """Create the store, the references and the read functions (idempotent)."""
    bind.execute(text(CREATE_TABLE))
    bind.execute(text(IMMUTABLE_FUNCTION))
    bind.execute(text(IMMUTABLE_TRIGGER))
    for table, ref, inline in REFERENCES:
        bind.execute(
            text(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {ref} varchar(64), "
                f"ALTER COLUMN {inline} DROP NOT NULL"
            )
        )
        name = f"fk_{table}_{ref}"
        if not _constraint_exists(bind, name):
            bind.execute(
                text(
                    f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({ref}) "
                    "REFERENCES content_blobs (sha256) NOT VALID"
                )
            )
    for name, row_type, result, body in READ_FUNCTIONS:
        bind.execute(
            text(
                f"CREATE OR REPLACE FUNCTION {name}({row_type}) RETURNS {result} "
                f"LANGUAGE sql STABLE AS $fn$ {body} $fn$"
            )
        )


def upgrade() -> None:
    apply(op.get_bind())


def revert(bind) -> None:
    """Undo :func:`apply`; only once migration 210's downgrade has put every
    value back inline."""
    for name, row_type, _result, _body in READ_FUNCTIONS:
        bind.execute(text(f"DROP FUNCTION IF EXISTS {name}({row_type})"))
    for table, ref, inline in REFERENCES:
        bind.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS fk_{table}_{ref}"))
        bind.execute(text(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {ref}"))
        bind.execute(text(f"ALTER TABLE {table} ALTER COLUMN {inline} SET NOT NULL"))
    bind.execute(text("DROP TABLE IF EXISTS content_blobs"))
    bind.execute(text("DROP FUNCTION IF EXISTS content_blobs_immutable()"))


def downgrade() -> None:
    revert(op.get_bind())
