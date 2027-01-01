"""Migration 204: indexes that duplicate a primary key or unique constraint go.

The cases run in a database of their own (``empty_database_url``), on an
autocommit connection, because ``DROP INDEX CONCURRENTLY`` cannot run in a
transaction.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "204_drop_duplicate_indexes"


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_204", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn(empty_database_url):
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        yield connection
    engine.dispose()


def _indexes(conn, table: str, schema: str = "public") -> set:
    return {
        row[0]
        for row in conn.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE schemaname = :s AND tablename = :t"),
            {"s": schema, "t": table},
        )
    }


SETUP = """
CREATE TABLE pk_dup (id text PRIMARY KEY, code text);
CREATE INDEX ix_pk_dup_id ON pk_dup (id);
-- Not copies: a predicate, an expression, another operator class.
CREATE INDEX ix_pk_dup_id_partial ON pk_dup (id) WHERE code IS NOT NULL;
CREATE INDEX ix_pk_dup_lower ON pk_dup (lower(id));
CREATE INDEX ix_pk_dup_pattern ON pk_dup (id text_pattern_ops);

CREATE TABLE uq_dup (id text PRIMARY KEY, a text, b text, CONSTRAINT uq_dup_ab UNIQUE (a, b));
CREATE INDEX ix_uq_dup_ab ON uq_dup (a, b);
CREATE UNIQUE INDEX ix_uq_dup_ab_unique ON uq_dup (a, b);
-- Other column order: not a copy.
CREATE INDEX ix_uq_dup_ba ON uq_dup (b, a);

-- A foreign key that depends on a unique index which a constraint
-- duplicates later: the index must stay.
CREATE TABLE fk_target (id text PRIMARY KEY, code text NOT NULL);
CREATE UNIQUE INDEX ix_fk_target_code ON fk_target (code);
CREATE TABLE fk_source (id text PRIMARY KEY, code text REFERENCES fk_target (code));
ALTER TABLE fk_target ADD CONSTRAINT fk_target_code_key UNIQUE (code);

-- Another schema is not looked at.
CREATE SCHEMA other;
CREATE TABLE other.pk_dup (id text PRIMARY KEY);
CREATE INDEX ix_other_pk_dup_id ON other.pk_dup (id);
"""


def test_revision_chains_after_203():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "203_task_evaluation_judge_output_dedup"


def test_only_exact_copies_of_constraint_indexes_are_dropped(conn):
    for statement in SETUP.split(";"):
        if statement.strip():
            conn.execute(sa.text(statement))

    dropped = migration().drop_duplicates(conn)

    assert dropped == ["public.ix_pk_dup_id", "public.ix_uq_dup_ab", "public.ix_uq_dup_ab_unique"]
    assert _indexes(conn, "pk_dup") == {
        "pk_dup_pkey", "ix_pk_dup_id_partial", "ix_pk_dup_lower", "ix_pk_dup_pattern",
    }
    assert _indexes(conn, "uq_dup") == {"uq_dup_pkey", "uq_dup_ab", "ix_uq_dup_ba"}
    assert "ix_fk_target_code" in _indexes(conn, "fk_target")
    assert "ix_other_pk_dup_id" in _indexes(conn, "pk_dup", schema="other")
    # Uniqueness is still enforced by the constraint.
    conn.execute(sa.text("INSERT INTO uq_dup VALUES ('1', 'x', 'y')"))
    with pytest.raises(sa.exc.IntegrityError):
        conn.execute(sa.text("INSERT INTO uq_dup VALUES ('2', 'x', 'y')"))
    # A second run finds nothing.
    assert migration().drop_duplicates(conn) == []


def test_a_database_built_from_the_models_has_no_duplicates(empty_database_url):
    """The models no longer declare an index beside a primary key or unique
    constraint, so a database built from them needs no cleanup. Built fresh:
    the shared test database may predate the change (create_all never drops
    an index)."""
    from database import Base
    import models  # noqa: F401
    import project_models  # noqa: F401
    import report_models  # noqa: F401

    engine = sa.create_engine(empty_database_url)
    try:
        Base.metadata.create_all(bind=engine)
        with engine.connect() as conn:
            assert migration().duplicate_indexes(conn) == []
    finally:
        engine.dispose()
