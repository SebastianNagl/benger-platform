"""Migration 203: judge rows lose the copies of their columns in ``metrics``.

``task_evaluations`` is shadowed by a temporary table with the columns the
migration reads, so the shared schema and its mirror trigger are untouched.
"""

import importlib.util
import json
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


@pytest.fixture
def connection(test_db):
    conn = test_db.get_bind()
    conn.execute(
        sa.text(
            """
            CREATE TEMPORARY TABLE task_evaluations (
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
            ) ON COMMIT DROP
            """
        )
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


def test_revision_chains_after_202():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "202_lti_grade_sync_claim"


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
