"""Migration 213: the judge prompts move into content_blobs.

Each test runs on a database of its own with just the columns migrations
209-213 touch, in the state migration 211 left production in, the judge
prompts typed ``json`` as on production (a database built from the
migrations has ``jsonb``; a test covers that too). Rows are written before
migration 213, the way the production rows were.
"""

import importlib.util
import json
from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]

REVISIONS = {
    209: "209_content_blobs",
    210: "210_content_blobs_backfill",
    211: "211_content_blobs_references",
    213: "213_content_blobs_judge_prompts",
}


def migration(number):
    name = REVISIONS[number]
    spec = importlib.util.spec_from_file_location(
        f"mig_{number}", API / "alembic" / "versions" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tables_sql(json_type="json"):
    return f"""
    CREATE TABLE task_evaluations (
        id text PRIMARY KEY,
        ground_truth {json_type} NOT NULL,
        prediction {json_type} NOT NULL,
        judge_prompts_used {json_type},
        metrics jsonb NOT NULL DEFAULT '{{}}',
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz
    );
    CREATE TABLE generations (
        id text PRIMARY KEY,
        case_data text NOT NULL
    );
    """


#: One judge call's provenance, written into two rows (one per criterion),
#: as SQLAlchemy's JSON type serialized it (json.dumps).
PROMPTS = json.dumps(
    {
        "system_prompt": "Du bist Korrektor. Antworte nur mit JSON.",
        "evaluation_prompt": "Bewerte die Lösung anhand der Musterlösung.",
        "judge_model": "judge-a",
        "temperature": 0.0,
        "task_rubric_id": "r1",
    }
)
OTHER = json.dumps({"source": "human", "task_rubric_id": "r2"})

#: id -> judge_prompts_used as stored: two rows share one value, one holds
#: another, one the JSON null the column stored for None, one SQL NULL.
ROWS = {"te0": PROMPTS, "te1": PROMPTS, "te2": OTHER, "te3": "null", "te4": None}

#: The rubric overlay's raw SQL (rubric_delta._first_graded), attribute notation.
RUBRIC_SQL = """
SELECT te.judge_prompts_used::jsonb ->> 'task_rubric_id' AS rubric_id, min(te.created_at)
  FROM task_evaluations te
 WHERE (te.judge_prompts_used::jsonb ->> 'task_rubric_id') IS NOT NULL
 GROUP BY 1 ORDER BY 1
"""


def _engine(url):
    return sa.create_engine(url, isolation_level="AUTOCOMMIT")


def _at_211(conn, json_type="json"):
    conn.execute(sa.text(tables_sql(json_type)))
    migration(209).apply(conn)
    migration(210).install(conn)
    migration(211).build(conn)


def _insert_rows(conn):
    for id_, prompts in ROWS.items():
        conn.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, ground_truth, prediction, judge_prompts_used) "
                "VALUES (:id, CAST('\"M\"' AS json), CAST('\"A\"' AS json), CAST(:p AS json))"
            ),
            {"id": id_, "p": prompts},
        )


def _upgrade(conn):
    migration(213).apply(conn)
    migration(213).build(conn)


@pytest.fixture
def engine(empty_database_url):
    engine = _engine(empty_database_url)
    with engine.connect() as conn:
        _at_211(conn)
        _insert_rows(conn)
    yield engine
    engine.dispose()


def _move(engine, **kwargs):
    """The worker's background move (content_blobs.move_inline_texts)."""
    import content_blobs
    from sqlalchemy.orm import Session

    with Session(bind=engine) as session:
        return content_blobs.move_inline_texts(session, **kwargs)


def _rows(conn):
    return conn.execute(
        sa.text(
            "SELECT id, judge_prompts_used_inline::text AS inline, judge_prompts_used_sha256 AS sha "
            "FROM task_evaluations ORDER BY id"
        )
    ).all()


def _read(conn):
    """Every row's judge prompts through the read function, as text."""
    return conn.execute(
        sa.text("SELECT id, judge_prompts_used(te)::text FROM task_evaluations te ORDER BY id")
    ).all()


def _blob(conn, sha):
    return conn.execute(
        sa.text("SELECT body FROM content_blobs WHERE sha256 = :s"), {"s": sha}
    ).scalar()


def test_revision_chains_after_212():
    script = ScriptDirectory(str(API / "alembic"))
    assert script.get_revision(REVISIONS[213]).down_revision == "212_task_rubric_graphs"


#: The tables as ``create_all`` builds them from the models (the columns
#: the read functions and triggers of content_blobs.DDL name).
MODELS_TABLES_SQL = """
CREATE TABLE content_blobs (
    sha256 varchar(64) PRIMARY KEY,
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE task_evaluations (
    id text PRIMARY KEY,
    ground_truth json,
    prediction json,
    ground_truth_sha256 varchar(64) REFERENCES content_blobs (sha256),
    prediction_sha256 varchar(64) REFERENCES content_blobs (sha256),
    judge_prompts_used_inline json,
    judge_prompts_used_sha256 varchar(64) REFERENCES content_blobs (sha256)
);
CREATE TABLE generations (
    id text PRIMARY KEY,
    case_data text,
    case_data_sha256 varchar(64) REFERENCES content_blobs (sha256)
);
"""

#: id -> (blob body referenced, inline value), each state a row can be in
#: once migration 213 ran, and the value the row holds (its blob, else its
#: inline value; a JSON null reads as the JSON null it is).
READ_CASES = {
    "blob": ((PROMPTS, None), PROMPTS),
    "blob_and_inline": ((PROMPTS, OTHER), PROMPTS),
    "inline": ((None, OTHER), OTHER),
    "json_null": ((None, "null"), "null"),
    "sql_null": ((None, None), None),
}


def _read_cases(conn):
    import content_blobs

    for id_, ((body, inline), _) in READ_CASES.items():
        sha = None
        if body is not None:
            sha = content_blobs.digest(body)
            conn.execute(
                sa.text(
                    "INSERT INTO content_blobs (sha256, body) VALUES (:s, :b) "
                    "ON CONFLICT (sha256) DO NOTHING"
                ),
                {"s": sha, "b": body},
            )
        conn.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, judge_prompts_used_inline, judge_prompts_used_sha256) "
                "VALUES (:id, CAST(:inline AS json), :sha)"
            ),
            {"id": id_, "inline": inline, "sha": sha},
        )
    return dict(_read(conn))


def test_the_models_and_the_migration_install_the_same_read_function(empty_database_url):
    import content_blobs

    expected = {id_: value for id_, (_, value) in READ_CASES.items()}
    engine = _engine(empty_database_url)
    try:
        with engine.connect() as conn:
            conn.execute(sa.text(MODELS_TABLES_SQL))
            for statement in content_blobs.DDL:
                conn.execute(sa.DDL(statement))
            from_models = _read_cases(conn)
            conn.execute(sa.text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
            _at_211(conn)
            _upgrade(conn)
            from_migration = _read_cases(conn)
    finally:
        engine.dispose()
    assert from_models == expected
    assert from_migration == expected


def test_the_rubric_overlays_raw_sql_reads_the_same_before_and_after_the_move(engine):
    with engine.connect() as conn:
        before = [tuple(r) for r in conn.execute(sa.text(RUBRIC_SQL))]
        assert [r[0] for r in before] == ["r1", "r2"]
        _upgrade(conn)
        assert [tuple(r) for r in conn.execute(sa.text(RUBRIC_SQL))] == before
        _move(engine)
        assert all(r.inline is None for r in _rows(conn))
        assert [tuple(r) for r in conn.execute(sa.text(RUBRIC_SQL))] == before
        # Functional notation, what the overlay switches to, reads the same.
        assert conn.execute(
            sa.text("SELECT judge_prompts_used(te) ->> 'task_rubric_id' FROM task_evaluations te WHERE id = 'te2'")
        ).scalar() == "r2"


def test_the_move_stores_each_value_once_and_keeps_it_byte_for_byte(engine):
    with engine.connect() as conn:
        _upgrade(conn)
        assert _move(engine) == {"task_evaluations": 4, "generations": 0}
        rows = {r.id: r for r in _rows(conn)}
        assert all(r.inline is None for r in rows.values())
        assert rows["te0"].sha == rows["te1"].sha
        assert _blob(conn, rows["te0"].sha) == PROMPTS
        assert _blob(conn, rows["te2"].sha) == OTHER
        # None, whether stored as JSON null or SQL NULL, gets no blob.
        assert rows["te3"].sha is None and rows["te4"].sha is None
        assert conn.execute(
            sa.text("SELECT count(*) FROM content_blobs WHERE body IN (:a, :b)"),
            {"a": PROMPTS, "b": OTHER},
        ).scalar() == 2
        assert dict(_read(conn)) == {"te0": PROMPTS, "te1": PROMPTS, "te2": OTHER, "te3": None, "te4": None}
        assert _move(engine) == {"task_evaluations": 0, "generations": 0}


def test_rows_not_yet_moved_read_their_inline_value(engine):
    with engine.connect() as conn:
        before = _read(conn)
        _upgrade(conn)
        assert _read(conn) == before
        assert dict(before)["te3"] == "null"


def test_the_migration_is_idempotent_and_validates_the_reference(engine):
    with engine.connect() as conn:
        _upgrade(conn)
        _move(engine)
        _upgrade(conn)
        indexes = conn.execute(
            sa.text(
                "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c "
                "ON c.oid = i.indexrelid WHERE c.relname LIKE '%judge_prompts%' ORDER BY 1"
            )
        ).all()
        assert indexes == [
            ("ix_task_evaluations_inline_judge_prompts", True),
            ("ix_task_evaluations_judge_prompts_used_sha256", True),
        ]
        assert conn.execute(
            sa.text(
                "SELECT convalidated FROM pg_constraint "
                "WHERE conname = 'fk_task_evaluations_judge_prompts_used_sha256'"
            )
        ).scalar() is True
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text("DELETE FROM content_blobs WHERE body = :b"), {"b": OTHER})


def test_a_writer_of_the_previous_release_fails_instead_of_losing_the_value(engine):
    with engine.connect() as conn:
        _upgrade(conn)
        with pytest.raises(sa.exc.ProgrammingError, match="judge_prompts_used"):
            conn.execute(
                sa.text(
                    "INSERT INTO task_evaluations (id, ground_truth, prediction, judge_prompts_used) "
                    "VALUES ('old', CAST('1' AS json), CAST('1' AS json), CAST('{}' AS json))"
                )
            )


def test_the_sweep_keeps_a_blob_only_the_judge_prompts_reference(engine):
    import content_blobs
    from sqlalchemy.orm import Session

    with engine.connect() as conn:
        _upgrade(conn)
        _move(engine)
        conn.execute(sa.text("UPDATE task_evaluations SET judge_prompts_used_sha256 = NULL WHERE id = 'te2'"))
        with Session(bind=engine) as session:
            assert content_blobs.sweep_orphans(session, min_age_seconds=0) == 1
        assert _blob(conn, content_blobs.digest(OTHER)) is None
        assert _blob(conn, content_blobs.digest(PROMPTS)) == PROMPTS


@pytest.mark.parametrize("json_type", ["json", "jsonb"])
def test_downgrade_puts_every_value_back_inline(empty_database_url, json_type):
    engine = _engine(empty_database_url)
    try:
        with engine.connect() as conn:
            _at_211(conn, json_type)
            _insert_rows(conn)
            values = conn.execute(
                sa.text("SELECT id, judge_prompts_used FROM task_evaluations ORDER BY id")
            ).all()
            _upgrade(conn)
            _move(engine)
            mig = migration(213)
            mig.restore(conn, blocks=1)
            mig.revert(conn)
            # A moved JSON null comes back as SQL NULL, which reads the same.
            assert conn.execute(
                sa.text("SELECT id, judge_prompts_used FROM task_evaluations ORDER BY id")
            ).all() == values
            assert conn.execute(
                sa.text("SELECT judge_prompts_used IS NULL FROM task_evaluations WHERE id = 'te3'")
            ).scalar() is True
            columns = set(
                conn.execute(
                    sa.text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'task_evaluations'"
                    )
                ).scalars()
            )
            assert "judge_prompts_used" in columns
            assert not {"judge_prompts_used_inline", "judge_prompts_used_sha256"} & columns
            assert conn.execute(
                sa.text("SELECT count(*) FROM pg_class WHERE relname LIKE '%judge_prompts%'")
            ).scalar() == 0
            assert [tuple(r) for r in conn.execute(sa.text(RUBRIC_SQL))][0][0] == "r1"
    finally:
        engine.dispose()
