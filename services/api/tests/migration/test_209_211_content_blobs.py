"""Migrations 209-211: the repeated texts move into content_blobs.

Each test runs on a database of its own with just the columns the
migrations touch, the inline columns typed ``json`` as on production (a
database built from the migrations has ``jsonb``; a test covers that too).
Rows are written before the move triggers exist, the way the production rows
were. The schema also has migration 213's judge prompts reference, which the
background move and the orphan sweep of this release expect
(test_213_content_blobs_judge_prompts.py covers that revision).
"""

import importlib.util
import json
import threading
import time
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
        judge_prompts_used json,
        metrics jsonb NOT NULL DEFAULT '{{}}',
        updated_at timestamptz
    );
    CREATE TABLE generations (
        id text PRIMARY KEY,
        case_data text NOT NULL
    );
    """


MUSTER = '"Die Klage ist zul\\u00e4ssig und begr\\u00fcndet."'
ANSWERS = ['{"value": "Antwort A"}', '{"value":"Antwort B"}', '"Antwort C"']
CASE = '{"text": "Sachverhalt", "task_item_id": "t1"}'


def _engine(url):
    return sa.create_engine(url, isolation_level="AUTOCOMMIT")


def _schema(conn, json_type="json"):
    conn.execute(sa.text(tables_sql(json_type)))
    migration(209).apply(conn)
    migration(213).apply(conn)


@pytest.fixture
def engine(empty_database_url):
    engine = _engine(empty_database_url)
    with engine.connect() as conn:
        _schema(conn)
    yield engine
    engine.dispose()


def _insert_rows(conn):
    for i, answer in enumerate(ANSWERS):
        conn.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, ground_truth, prediction) "
                "VALUES (:id, CAST(:gt AS json), CAST(:p AS json))"
            ),
            {"id": f"te{i}", "gt": MUSTER, "p": answer},
        )
    for i in range(2):
        conn.execute(
            sa.text("INSERT INTO generations (id, case_data) VALUES (:id, :c)"),
            {"id": f"g{i}", "c": CASE},
        )


def _evaluations(conn):
    return conn.execute(
        sa.text(
            "SELECT id, ground_truth::text, prediction::text, ground_truth_sha256, "
            "prediction_sha256 FROM task_evaluations ORDER BY id"
        )
    ).all()


def _move(engine, **kwargs):
    """The worker's background move (content_blobs.move_inline_texts)."""
    import content_blobs
    from sqlalchemy.orm import Session

    with Session(bind=engine) as session:
        return content_blobs.move_inline_texts(session, **kwargs)


def _blob(conn, sha):
    return conn.execute(
        sa.text("SELECT body FROM content_blobs WHERE sha256 = :s"), {"s": sha}
    ).scalar()


def test_revisions_chain_after_208():
    script = ScriptDirectory(str(API / "alembic"))
    assert script.get_revision(REVISIONS[209]).down_revision == "208_provider_batch_requests"
    assert script.get_revision(REVISIONS[210]).down_revision == REVISIONS[209]
    assert script.get_revision(REVISIONS[211]).down_revision == REVISIONS[210]


def test_the_move_stores_every_text_once_and_keeps_it_byte_for_byte(engine):
    mig = migration(210)
    with engine.connect() as conn:
        _insert_rows(conn)
        mig.install(conn)
        assert _move(engine) == {"task_evaluations": 3, "generations": 2}

        rows = _evaluations(conn)
        assert [(r.ground_truth, r.prediction) for r in rows] == [(None, None)] * 3
        assert len({r.ground_truth_sha256 for r in rows}) == 1
        assert [_blob(conn, r.prediction_sha256) for r in rows] == ANSWERS
        # The exact stored JSON text, including its escapes and spacing.
        assert _blob(conn, rows[0].ground_truth_sha256) == MUSTER
        generations = conn.execute(
            sa.text("SELECT case_data, case_data_sha256 FROM generations ORDER BY id")
        ).all()
        assert [g.case_data for g in generations] == [None, None]
        assert {_blob(conn, g.case_data_sha256) for g in generations} == {CASE}
        assert conn.execute(sa.text("SELECT count(*) FROM content_blobs")).scalar() == 5


def test_the_key_is_the_sha256_of_the_body(engine):
    import hashlib

    with engine.connect() as conn:
        _insert_rows(conn)
        mig = migration(210)
        mig.install(conn)
        _move(engine)
        for sha, body in conn.execute(sa.text("SELECT sha256, body FROM content_blobs")):
            assert sha == hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_read_functions_return_the_value_wherever_it_is_stored(engine):
    with engine.connect() as conn:
        _insert_rows(conn)
        before = conn.execute(
            sa.text(
                "SELECT ground_truth(te)::text, prediction(te)::text FROM task_evaluations te "
                "ORDER BY id"
            )
        ).all()
        mig = migration(210)
        mig.install(conn)
        _move(engine)
        after = conn.execute(
            sa.text(
                "SELECT ground_truth(te)::text, prediction(te)::text FROM task_evaluations te "
                "ORDER BY id"
            )
        ).all()
        assert after == before == [(MUSTER, a) for a in ANSWERS]
        assert conn.execute(
            sa.text("SELECT prediction(te) ->> 'value' FROM task_evaluations te WHERE id = 'te0'")
        ).scalar() == "Antwort A"
        assert conn.execute(sa.text("SELECT case_data(g) FROM generations g WHERE id = 'g0'")).scalar() == CASE
        conn.execute(
            sa.text(
                "UPDATE task_evaluations SET judge_prompts_used_inline = "
                "CAST('{\"task_rubric_id\": \"r1\"}' AS json) WHERE id = 'te0'"
            )
        )
        assert conn.execute(
            sa.text(
                "SELECT judge_prompts_used(te) ->> 'task_rubric_id' FROM task_evaluations te "
                "WHERE id = 'te0'"
            )
        ).scalar() == "r1"


def test_small_batches_move_every_row_and_a_rerun_is_a_no_op(engine):
    mig = migration(210)
    with engine.connect() as conn:
        for i in range(300):
            conn.execute(
                sa.text(
                    "INSERT INTO task_evaluations (id, ground_truth, prediction) "
                    "VALUES (:id, CAST(:gt AS json), CAST(:p AS json))"
                ),
                {"id": f"r{i:03d}", "gt": MUSTER, "p": json.dumps({"value": f"answer {i % 7}"})},
            )
        mig.install(conn)
        assert _move(engine, batch=7) == {"task_evaluations": 300, "generations": 0}
        assert _move(engine, batch=7) == {"task_evaluations": 0, "generations": 0}
        assert conn.execute(
            sa.text(
                "SELECT count(*) FROM task_evaluations WHERE ground_truth IS NOT NULL "
                "OR prediction IS NOT NULL OR ground_truth_sha256 IS NULL"
            )
        ).scalar() == 0
        assert conn.execute(sa.text("SELECT count(*) FROM content_blobs")).scalar() == 8


def test_a_jsonb_database_is_moved_too(empty_database_url):
    engine = _engine(empty_database_url)
    try:
        with engine.connect() as conn:
            _schema(conn, "jsonb")
            _insert_rows(conn)
            mig = migration(210)
            mig.install(conn)
            assert _move(engine)["task_evaluations"] == 3
            values = conn.execute(
                sa.text("SELECT prediction(te) FROM task_evaluations te ORDER BY id")
            ).scalars().all()
            assert values == [json.loads(a) for a in ANSWERS]
    finally:
        engine.dispose()


def test_downgrade_puts_the_values_back_into_jsonb_columns(empty_database_url):
    """A database built from the migrations has jsonb columns; restoring into
    them used to fail with "COALESCE could not convert type json to jsonb"."""
    engine = _engine(empty_database_url)
    try:
        with engine.connect() as conn:
            _schema(conn, "jsonb")
            _insert_rows(conn)
            mig = migration(210)
            mig.install(conn)
            assert _move(engine)["task_evaluations"] == 3
            mig.restore(conn, blocks=1)
            rows = conn.execute(
                sa.text(
                    "SELECT ground_truth, prediction, ground_truth_sha256, prediction_sha256 "
                    "FROM task_evaluations ORDER BY id"
                )
            ).all()
            assert rows == [(json.loads(MUSTER), json.loads(a), None, None) for a in ANSWERS]
    finally:
        engine.dispose()


def test_the_trigger_moves_values_a_writer_still_sends_inline(engine):
    mig = migration(210)
    with engine.connect() as conn:
        mig.install(conn)
        conn.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, ground_truth, prediction) "
                "VALUES ('old', CAST(:gt AS json), CAST(:p AS json))"
            ),
            {"gt": MUSTER, "p": ANSWERS[0]},
        )
        conn.execute(sa.text("INSERT INTO generations (id, case_data) VALUES ('g', :c)"), {"c": CASE})
        row = _evaluations(conn)[0]
        assert (row.ground_truth, row.prediction) == (None, None)
        assert (_blob(conn, row.ground_truth_sha256), _blob(conn, row.prediction_sha256)) == (
            MUSTER,
            ANSWERS[0],
        )
        assert conn.execute(sa.text("SELECT case_data FROM generations")).scalar() is None

        conn.execute(
            sa.text("UPDATE task_evaluations SET prediction = CAST(:p AS json) WHERE id = 'old'"),
            {"p": ANSWERS[1]},
        )
        row = _evaluations(conn)[0]
        assert row.prediction is None
        assert _blob(conn, row.prediction_sha256) == ANSWERS[1]
        assert _blob(conn, row.ground_truth_sha256) == MUSTER


def test_a_row_another_transaction_holds_is_skipped_and_moved_later(engine):
    """The move never waits for a row lock: a row a worker is writing is
    left for the next run, and the worker's write is kept."""
    mig = migration(210)
    with engine.connect() as setup:
        _insert_rows(setup)
        mig.install(setup)

    with engine.connect() as worker, engine.connect() as observer:
        worker.execute(sa.text("BEGIN"))
        worker.execute(
            sa.text("UPDATE task_evaluations SET metrics = '{\"score\": 1}' WHERE id = 'te0'")
        )
        assert _move(engine)["task_evaluations"] == 2
        assert observer.execute(
            sa.text("SELECT prediction::text FROM task_evaluations WHERE id = 'te0'")
        ).scalar() == ANSWERS[0]
        worker.execute(sa.text("COMMIT"))

        assert _move(engine)["task_evaluations"] == 1
        row = _evaluations(observer)[0]
        assert row.prediction is None and _blob(observer, row.prediction_sha256) == ANSWERS[0]
        assert observer.execute(
            sa.text("SELECT metrics FROM task_evaluations WHERE id = 'te0'")
        ).scalar() == {"score": 1}


def test_the_migration_lists_the_rows_left_and_a_spent_budget_stops_the_move(engine):
    mig = migration(210)
    with engine.connect() as conn:
        _insert_rows(conn)
        mig.install(conn)
        mig.install(conn)  # idempotent
        indexes = conn.execute(
            sa.text(
                "SELECT c.relname, i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname LIKE 'ix_%_inline_texts' "
                "ORDER BY 1"
            )
        ).all()
        assert indexes == [
            ("ix_generations_inline_texts", True),
            ("ix_task_evaluations_inline_texts", True),
        ]
        assert _move(engine, budget_seconds=0) == {"task_evaluations": 0, "generations": 0}
        assert _move(engine) == {"task_evaluations": 3, "generations": 2}
        left = conn.execute(
            sa.text(
                "SELECT count(*) FROM task_evaluations "
                "WHERE ground_truth IS NOT NULL OR prediction IS NOT NULL"
            )
        ).scalar()
        assert left == 0


def test_downgrade_puts_every_value_back_inline(engine):
    mig = migration(210)
    with engine.connect() as conn:
        _insert_rows(conn)
        before = _evaluations(conn)
        mig.install(conn)
        _move(engine)
        mig.restore(conn, blocks=1)

        assert _evaluations(conn) == before
        assert conn.execute(
            sa.text("SELECT case_data, case_data_sha256 FROM generations ORDER BY id")
        ).all() == [(CASE, None), (CASE, None)]
        assert conn.execute(
            sa.text("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'trg_%_move_texts'")
        ).scalar() == 0
        assert conn.execute(
            sa.text("SELECT count(*) FROM pg_class WHERE relname LIKE 'ix_%_inline_texts'")
        ).scalar() == 0
        migration(213).revert(conn)
        migration(209).revert(conn)
        assert conn.execute(sa.text("SELECT to_regclass('content_blobs')")).scalar() is None
        assert conn.execute(
            sa.text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = 'task_evaluations' AND column_name = 'ground_truth'"
            )
        ).scalar() == "NO"


def test_211_indexes_the_references_and_validates_their_keys(engine):
    with engine.connect() as conn:
        _insert_rows(conn)
        mig = migration(210)
        mig.install(conn)
        _move(engine)
        migration(211).build(conn)
        migration(211).build(conn)  # idempotent
        indexes = conn.execute(
            sa.text(
                "SELECT c.relname, i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname LIKE 'ix_%_sha256' "
                "AND c.relname <> 'ix_task_evaluations_judge_prompts_used_sha256' ORDER BY 1"
            )
        ).all()
        assert indexes == [
            ("ix_generations_case_data_sha256", True),
            ("ix_task_evaluations_ground_truth_sha256", True),
            ("ix_task_evaluations_prediction_sha256", True),
        ]
        assert conn.execute(
            sa.text(
                "SELECT bool_and(convalidated) FROM pg_constraint WHERE conname IN "
                "('fk_task_evaluations_ground_truth_sha256', "
                "'fk_task_evaluations_prediction_sha256', 'fk_generations_case_data_sha256')"
            )
        ).scalar() is True
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text("DELETE FROM content_blobs"))


def test_blobs_cannot_change_or_carry_a_wrong_key(engine):
    with engine.connect() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO content_blobs (sha256, body) "
                "VALUES (encode(sha256(convert_to('x', 'UTF8')), 'hex'), 'x')"
            )
        )
        with pytest.raises(sa.exc.DBAPIError, match="immutable"):
            conn.execute(sa.text("UPDATE content_blobs SET body = 'y'"))
        with pytest.raises(sa.exc.IntegrityError, match="ck_content_blobs_sha256_of_body"):
            conn.execute(
                sa.text(
                    "INSERT INTO content_blobs (sha256, body) "
                    "VALUES (encode(sha256(convert_to('z', 'UTF8')), 'hex'), 'y')"
                )
            )


def test_a_text_that_is_both_reference_and_answer_is_stored_once(engine):
    mig = migration(210)
    with engine.connect() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, ground_truth, prediction) "
                "VALUES ('same', CAST(:t AS json), CAST(:t AS json))"
            ),
            {"t": MUSTER},
        )
        mig.install(conn)
        assert _move(engine)["task_evaluations"] == 1
        row = _evaluations(conn)[0]
        assert row.ground_truth_sha256 == row.prediction_sha256
        assert conn.execute(sa.text("SELECT body FROM content_blobs")).scalars().all() == [MUSTER]


def _orphan(conn, body):
    import content_blobs

    sha = content_blobs.digest(body)
    conn.execute(
        sa.text(
            "INSERT INTO content_blobs (sha256, body, created_at) "
            "VALUES (:s, :b, now() - interval '1 hour')"
        ),
        {"s": sha, "b": body},
    )
    return sha


def test_a_blob_being_written_is_locked_against_the_sweep(engine):
    import content_blobs

    with engine.connect() as setup:
        sha = _orphan(setup, "geteilt")
    with engine.connect() as writer, engine.connect() as sweeper:
        writer.execute(sa.text("BEGIN"))
        content_blobs.store(writer, {sha: "geteilt"})
        sweeper.execute(sa.text("SET lock_timeout = '500ms'"))
        with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
            sweeper.execute(sa.text("DELETE FROM content_blobs WHERE sha256 = :s"), {"s": sha})
        writer.execute(sa.text("COMMIT"))


def test_a_sweep_that_races_a_new_reference_keeps_the_blob(engine):
    """A writer references an orphan while the sweep deletes it: the delete
    waits for the writer's lock, then fails on the foreign key; the sweep
    rolls that batch back, keeps the blob and finishes."""
    import content_blobs
    from sqlalchemy.orm import Session

    with engine.connect() as setup:
        sha = _orphan(setup, "wieder verwendet")
        gone = _orphan(setup, "verwaist")
    with engine.connect() as writer, engine.connect() as observer:
        writer.execute(sa.text("BEGIN"))
        writer.execute(
            sa.text(
                "INSERT INTO task_evaluations (id, ground_truth_sha256, prediction_sha256) "
                "VALUES ('new', :s, :s)"
            ),
            {"s": sha},
        )
        session = Session(bind=engine)
        sweep_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar()
        outcome = {}

        def run_sweep():
            outcome["deleted"] = content_blobs.sweep_orphans(session, batch=1, min_age_seconds=0)

        thread = threading.Thread(target=run_sweep)
        thread.start()
        deadline = time.monotonic() + 10
        while observer.execute(
            sa.text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
            {"pid": sweep_pid},
        ).scalar() != "Lock":
            assert time.monotonic() < deadline, "the sweep never waited for the writer's lock"
            time.sleep(0.05)
        writer.execute(sa.text("COMMIT"))
        thread.join(timeout=10)
        session.close()

        assert outcome == {"deleted": 1}
        remaining = set(observer.execute(sa.text("SELECT sha256 FROM content_blobs")).scalars())
        assert sha in remaining and gone not in remaining
