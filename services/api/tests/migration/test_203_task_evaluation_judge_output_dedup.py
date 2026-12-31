"""Migration 203: judge rows lose the copies of their columns in ``metrics``.

``task_evaluations`` is shadowed by a temporary table with the columns the
migration reads, so the shared schema and its mirror trigger are untouched.
The concurrent-write test needs a table two sessions see, so it uses a
database of its own.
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
REVISION = "203_task_evaluation_judge_output_dedup"

ANSWER = '{"scores": {"s01": {"score": 3}}, "total_score": 3}'
EXTRA_CALL_KEYS = {
    "total_tokens": 1200,
    "temperature": 0.0,
    "retry_attempts": 1,
    "provider_name": "openai",
    "billed_user_id": "u1",
}


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_203", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLE_COLUMNS = """
                id text PRIMARY KEY,
                metrics jsonb NOT NULL,
                raw_output text,
                seed integer,
                finish_reason varchar(64),
                truncated boolean NOT NULL DEFAULT false,
                refusal boolean NOT NULL DEFAULT false,
                latency_ms integer,
                input_tokens integer,
                output_tokens integer,
                created_at timestamptz NOT NULL DEFAULT now() - interval '1 day',
                updated_at timestamptz
"""


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    conn.execute(
        sa.text(f"CREATE TEMPORARY TABLE task_evaluations ({TABLE_COLUMNS}) ON COMMIT DROP")
    )
    yield conn


def _insert(conn, id_, metrics, **columns):
    cols = {"raw_output": None, "seed": None, "finish_reason": None, "truncated": False,
            "refusal": False, "latency_ms": None, "input_tokens": None, "output_tokens": None}
    cols.update(columns)
    conn.execute(
        sa.text(
            "INSERT INTO task_evaluations (id, metrics, raw_output, seed, finish_reason, "
            "truncated, refusal, latency_ms, input_tokens, output_tokens) VALUES "
            "(:id, CAST(:metrics AS jsonb), :raw_output, :seed, :finish_reason, :truncated, "
            ":refusal, :latency_ms, :input_tokens, :output_tokens)"
        ),
        {"id": id_, "metrics": json.dumps(metrics), **cols},
    )


def _metrics(conn, id_):
    return conn.execute(
        sa.text("SELECT metrics FROM task_evaluations WHERE id = :id"), {"id": id_}
    ).scalar()


def _judge_blob(raw_output, call_metadata):
    return {
        "llm_judge_rubric": {
            "value": 0.75,
            "method": "llm_judge_rubric",
            "details": {
                "scores": {"s01": {"score": 3}},
                "total_score": 3.0,
                "total_max": 4.0,
                "overall_assessment": "ok",
                "call_metadata": call_metadata,
                "raw_output": raw_output,
            },
            "error": None,
        },
        "raw_score": 0.75,
        "llm_judge_rubric_grade_points": 11.0,
    }


COLUMNS = {
    "raw_output": ANSWER,
    "seed": 7,
    "finish_reason": "stop",
    "truncated": False,
    "refusal": False,
    "latency_ms": 1234,
    "input_tokens": 900,
    "output_tokens": 300,
}
CALL_METADATA = {
    "seed": 7,
    "finish_reason": "stop",
    "truncated": False,
    "refusal": False,
    "response_time_ms": 1234,
    "input_tokens": 900,
    "output_tokens": 300,
    **EXTRA_CALL_KEYS,
}


def test_revision_chains_after_202_bug_report_delivery_claim():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "202_bug_report_delivery_claim"


def test_copies_of_the_columns_are_removed_and_the_rest_kept(connection):
    _insert(connection, "dup", _judge_blob(ANSWER, CALL_METADATA), **COLUMNS)

    assert migration().dedup(connection) == 1

    metrics = _metrics(connection, "dup")
    details = metrics["llm_judge_rubric"]["details"]
    assert "raw_output" not in details
    assert details["call_metadata"] == EXTRA_CALL_KEYS
    # Everything else of the blob is untouched.
    expected = _judge_blob(ANSWER, EXTRA_CALL_KEYS)
    del expected["llm_judge_rubric"]["details"]["raw_output"]
    assert metrics == expected


def test_error_type_stays_for_the_retry_check(connection):
    blob = {
        "llm_judge_rubric": {
            "value": None,
            "method": "llm_judge_rubric",
            "details": {
                "raw_output": "",
                "call_metadata": {"error_type": "timeout", "input_tokens": None},
            },
            "error": "judge timed out",
        }
    }
    _insert(connection, "err", blob, latency_ms=812)

    migration().dedup(connection)

    details = _metrics(connection, "err")["llm_judge_rubric"]["details"]
    # "" with a NULL column, and a NULL token count with a NULL column, are
    # copies; the error type is not.
    assert details == {"call_metadata": {"error_type": "timeout"}}


def test_rows_without_any_call_column_are_not_read(connection):
    # Only empty copies are possible there; the blob is left as it is.
    blob = _judge_blob("", {"input_tokens": None})
    _insert(connection, "no_columns", blob)

    assert migration().dedup(connection) == 0
    assert _metrics(connection, "no_columns") == blob


@pytest.mark.parametrize(
    "case, blob, columns",
    [
        # The column holds another text: the blob's is the only copy.
        ("other text", _judge_blob("something else", {}), COLUMNS),
        # A legacy row without columns keeps its raw answer.
        ("no column", _judge_blob(ANSWER, {}), {}),
        # The column rounded the latency, and the blob has no truncated value
        # the column could hold: not equal, so kept.
        (
            "different values",
            _judge_blob(ANSWER, {"response_time_ms": 1234.6, "truncated": None}),
            {**COLUMNS, "latency_ms": 1235},
        ),
    ],
)
def test_values_that_differ_from_their_column_are_kept(connection, case, blob, columns):
    _insert(connection, case, blob, **columns)

    migration().dedup(connection)

    details = _metrics(connection, case)["llm_judge_rubric"]["details"]
    original = blob["llm_judge_rubric"]["details"]
    if columns.get("raw_output") == original["raw_output"]:
        assert "raw_output" not in details
    else:
        assert details["raw_output"] == original["raw_output"]
    assert details["call_metadata"] == original["call_metadata"]


def test_rows_without_copies_are_not_written(connection):
    _insert(connection, "plain", {"bleu": 0.4, "rouge": {"value": 0.5, "details": {"n": 2}}})
    _insert(connection, "scalar", {"exact_match": 1.0}, raw_output=ANSWER)
    _insert(connection, "array", [1, 2])

    assert migration().dedup(connection) == 0
    assert _metrics(connection, "plain") == {"bleu": 0.4, "rouge": {"value": 0.5, "details": {"n": 2}}}
    assert _metrics(connection, "array") == [1, 2]


def test_small_batches_cover_every_row_and_a_rerun_is_a_no_op(connection):
    for i in range(300):
        _insert(connection, f"r{i:03d}", _judge_blob(ANSWER, CALL_METADATA), **COLUMNS)

    mig = migration()
    assert mig.dedup(connection, blocks=1) == 300
    assert mig.dedup(connection, blocks=1) == 0
    left = connection.execute(
        sa.text(
            "SELECT count(*) FROM task_evaluations "
            "WHERE metrics -> 'llm_judge_rubric' -> 'details' ? 'raw_output'"
        )
    ).scalar()
    assert left == 0


def test_catch_up_covers_rows_written_during_the_pass(connection):
    """A row a worker of the previous release writes after the block scan
    passed it is picked up by the created_at / updated_at catch-up."""
    mig = migration()
    since = connection.execute(sa.text("SELECT now() - interval '5 minutes'")).scalar()
    _insert(connection, "late", _judge_blob(ANSWER, CALL_METADATA), **COLUMNS)
    connection.execute(sa.text("UPDATE task_evaluations SET created_at = now() WHERE id = 'late'"))

    connection.execute(sa.text(mig.STRIP_FUNCTION))
    connection.execute(sa.text(mig.CATCH_UP_SQL), {"since": since})

    assert "raw_output" not in _metrics(connection, "late")["llm_judge_rubric"]["details"]


def _response_blob(raw_output, call_metadata):
    """A single-score judge row: the judge's answer under ``<metric>_response``."""
    return {
        "llm_judge_custom": 0.75,
        "raw_score": 4,
        "llm_judge_custom_response": {
            "score": 4,
            "justification": "gut",
            "_raw_output": raw_output,
            "_call_metadata": call_metadata,
        },
        "llm_judge_custom_passed": 1.0,
    }


def test_single_score_answer_loses_the_copies_of_its_columns(connection):
    _insert(connection, "single", _response_blob(ANSWER, CALL_METADATA), **COLUMNS)

    assert migration().dedup(connection) == 1

    expected = _response_blob(ANSWER, EXTRA_CALL_KEYS)
    del expected["llm_judge_custom_response"]["_raw_output"]
    assert _metrics(connection, "single") == expected


def test_single_score_error_keeps_its_error_type(connection):
    blob = _response_blob("", {"error_type": "timeout", "input_tokens": None})
    blob["llm_judge_custom"] = None
    _insert(connection, "single_err", blob, latency_ms=812)

    migration().dedup(connection)

    response = _metrics(connection, "single_err")["llm_judge_custom_response"]
    assert "_raw_output" not in response
    assert response["_call_metadata"] == {"error_type": "timeout"}


@pytest.mark.parametrize(
    "case, blob, columns",
    [
        ("single other text", _response_blob("something else", {}), COLUMNS),
        ("single no column", _response_blob(ANSWER, {}), {}),
        (
            "single different values",
            _response_blob(ANSWER, {"response_time_ms": 1234.6, "seed": 8}),
            {**COLUMNS, "latency_ms": 1235},
        ),
    ],
)
def test_single_score_values_that_differ_from_their_column_are_kept(
    connection, case, blob, columns
):
    _insert(connection, case, blob, **columns)

    migration().dedup(connection)

    response = _metrics(connection, case)["llm_judge_custom_response"]
    original = blob["llm_judge_custom_response"]
    if columns.get("raw_output") == original["_raw_output"]:
        assert "_raw_output" not in response
    else:
        assert response["_raw_output"] == original["_raw_output"]
    assert response["_call_metadata"] == original["_call_metadata"]


def _details_blob(raw_output, call_metadata):
    """An immediate single-score judge row: the answer under ``<metric>_details``."""
    return {
        "llm_judge_correctness": 1.0,
        "llm_judge_correctness_details": {
            "score": 5,
            "_raw_output": raw_output,
            "_call_metadata": call_metadata,
        },
        "raw_score": 1.0,
    }


def test_an_answer_stored_under_any_key_loses_the_copies(connection):
    _insert(connection, "details", _details_blob(ANSWER, CALL_METADATA), **COLUMNS)
    _insert(
        connection,
        "details differ",
        _details_blob("something else", {"response_time_ms": 1234.6, "seed": 8}),
        **{**COLUMNS, "latency_ms": 1235},
    )

    assert migration().dedup(connection) == 1

    assert _metrics(connection, "details")["llm_judge_correctness_details"] == {
        "score": 5,
        "_call_metadata": EXTRA_CALL_KEYS,
    }
    assert _metrics(connection, "details differ") == _details_blob(
        "something else", {"response_time_ms": 1234.6, "seed": 8}
    )


def test_a_raw_answer_without_call_metadata_is_kept(connection):
    # Not a judge answer the writers strip: nothing marks it as one.
    blob = {"other": {"_raw_output": ANSWER}}
    _insert(connection, "other", blob, **COLUMNS)

    assert migration().dedup(connection) == 0
    assert _metrics(connection, "other") == blob


@pytest.fixture
def shared_engine(empty_database_url):
    engine = sa.create_engine(empty_database_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text(f"CREATE TABLE task_evaluations ({TABLE_COLUMNS})"))
    yield engine
    engine.dispose()


def test_a_concurrent_write_is_not_overwritten(shared_engine):
    """A worker that rewrites a row's metrics while a batch has read it and
    waits for the row lock keeps its write: the batch skips that row."""
    mig = migration()
    newer = {**_judge_blob(ANSWER, CALL_METADATA), "grading_basis": {"stamped": True}}
    with shared_engine.connect() as setup:
        _insert(setup, "raced", _judge_blob(ANSWER, CALL_METADATA), **COLUMNS)

    with shared_engine.connect() as worker, shared_engine.connect() as batch, \
            shared_engine.connect() as observer:
        batch.execute(sa.text(mig.STRIP_FUNCTION))
        batch_pid = batch.execute(sa.text("SELECT pg_backend_pid()")).scalar()
        worker.execute(sa.text("BEGIN"))
        worker.execute(
            sa.text("UPDATE task_evaluations SET metrics = CAST(:m AS jsonb) WHERE id = 'raced'"),
            {"m": json.dumps(newer)},
        )

        outcome = {}

        def run_batch():
            result = batch.execute(sa.text(mig.FILL_SQL), {"first": 0, "last": 2000})
            outcome["rows"] = result.rowcount

        thread = threading.Thread(target=run_batch)
        thread.start()
        deadline = time.monotonic() + 10
        while observer.execute(
            sa.text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
            {"pid": batch_pid},
        ).scalar() != "Lock":
            assert time.monotonic() < deadline, "the batch never waited for the row lock"
            time.sleep(0.05)
        worker.execute(sa.text("COMMIT"))
        thread.join(timeout=10)

        assert outcome == {"rows": 0}
        assert _metrics(observer, "raced") == newer
