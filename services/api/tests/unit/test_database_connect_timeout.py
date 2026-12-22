"""A database connect that does not complete fails fast as a retryable 503.

After a PostgreSQL restart a new connection hung for 39 s in a staging load
test: the sync engine set no libpq connect_timeout and the async engine kept
asyncpg's 60 s. The browser aborts a request after 30 s and does not repeat
it, so a student's submit was lost. Both engines now give up after
DB_CONNECT_TIMEOUT seconds (default 3), and the API answers a connection it
could not open with a 503, which the browser repeats.

``database`` and ``main`` build their engines at import, so each case runs in
a fresh interpreter whose DATABASE_URL points at a local socket that accepts
TCP connections but never answers, the way a database that is still starting
behaves.
"""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from database import is_database_connect_failure

API = Path(__file__).resolve().parents[2]

SETTINGS_PROBE = """
import json, database
print(json.dumps({
    "sync": database.connect_args["connect_timeout"],
    "async": database.async_connect_args["timeout"],
}))
"""

REQUEST_PROBE = """
import json, sys, time
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
import database, main

COMMIT_FIRST = sys.argv[1] == "commit-first"


def commit_elsewhere():
    # A write the request committed before it needed a new connection.
    with Session(create_engine("sqlite://")) as session:
        session.execute(text("SELECT 1"))
        session.commit()


@main.app.get("/connect-timeout-probe/sync")
def sync_probe(db=Depends(database.get_db)):
    if COMMIT_FIRST:
        commit_elsewhere()
    db.execute(text("SELECT 1"))
    return {}

@main.app.get("/connect-timeout-probe/async")
async def async_probe(db=Depends(database.get_async_db)):
    if COMMIT_FIRST:
        commit_elsewhere()
    await db.execute(text("SELECT 1"))
    return {}

client = TestClient(main.app, raise_server_exceptions=False)
out = {}
for lane in ("sync", "async"):
    start = time.monotonic()
    response = client.get(f"/connect-timeout-probe/{lane}")
    out[lane] = {
        "status": response.status_code,
        "seconds": time.monotonic() - start,
        "body": response.json(),
        "retry_after": response.headers.get("retry-after"),
    }
print(json.dumps(out))
"""


def _run(probe: str, database_url: str, *args: str, **env) -> dict:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DB_CONNECT_TIMEOUT", "DATABASE_URI", "ASYNC_DATABASE_URL")
    }
    base["DATABASE_URL"] = database_url
    base.update(env)
    out = subprocess.run(
        [sys.executable, "-c", probe, *args],
        cwd=API,
        env=base,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr[-4000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.fixture
def silent_database():
    """A TCP port that accepts connections and never sends a byte."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(64)
    try:
        yield f"postgresql://user:secret@127.0.0.1:{server.getsockname()[1]}/benger"
    finally:
        server.close()


UNREACHABLE = "postgresql://user:secret@db.invalid:5432/benger"


def test_default_connect_timeout_is_three_seconds():
    assert _run(SETTINGS_PROBE, UNREACHABLE) == {"sync": 3, "async": 3}


def test_env_sets_the_connect_timeout():
    assert _run(SETTINGS_PROBE, UNREACHABLE, DB_CONNECT_TIMEOUT="7") == {
        "sync": 7,
        "async": 7,
    }


@pytest.mark.parametrize(("value", "expected"), [("soon", 3), ("0", 1), ("-4", 1)])
def test_invalid_connect_timeout_falls_back(value, expected):
    """Garbage keeps the default. 0 would mean no limit for libpq, so the
    timeout never drops below 1 s."""
    settings = _run(SETTINGS_PROBE, UNREACHABLE, DB_CONNECT_TIMEOUT=value)
    assert settings == {"sync": expected, "async": expected}


def test_connect_that_times_out_answers_503_within_the_timeout(silent_database):
    timeout = 2
    lanes = _run(
        REQUEST_PROBE, silent_database, "no-commit", DB_CONNECT_TIMEOUT=str(timeout)
    )
    for lane, result in lanes.items():
        assert result["status"] == 503, (lane, result)
        assert result["body"] == {"detail": "Database briefly unavailable, please retry"}
        assert result["retry_after"] == "2"
        # Bounded by the connect timeout (plus request overhead), not by
        # libpq's unlimited wait or asyncpg's 60 s.
        assert timeout - 0.5 <= result["seconds"] < timeout + 3, (lane, result)


def test_connect_failure_after_a_commit_stays_a_final_500(silent_database):
    """The browser repeats a 503, POSTs included. A request that already
    committed a write must not be repeated, so a connection it cannot open
    afterwards is the 500 nobody repeats."""
    lanes = _run(
        REQUEST_PROBE, silent_database, "commit-first", DB_CONNECT_TIMEOUT="1"
    )
    for lane, result in lanes.items():
        assert result["status"] == 500, (lane, result)
        assert result["retry_after"] is None, (lane, result)


class TestIsDatabaseConnectFailure:
    def test_error_while_connecting(self):
        import psycopg2

        exc = OperationalError(None, None, psycopg2.OperationalError("timeout expired"))
        assert is_database_connect_failure(exc)

    def test_exhausted_pool(self):
        assert is_database_connect_failure(PoolTimeoutError("QueuePool limit reached"))

    def test_refused_connection(self):
        assert is_database_connect_failure(ConnectionRefusedError(111, "refused"))

    def test_error_during_a_statement_is_not_a_connect_failure(self):
        """A statement that broke off or was cancelled may have taken effect:
        it stays a 500, which the browser does not repeat."""
        import psycopg2

        exc = OperationalError(
            "UPDATE tasks SET x = 1", {}, psycopg2.OperationalError("server closed")
        )
        assert not is_database_connect_failure(exc)

    def test_other_errors(self):
        import psycopg2

        assert not is_database_connect_failure(
            IntegrityError("INSERT", {}, psycopg2.IntegrityError("duplicate"))
        )
        assert not is_database_connect_failure(TimeoutError("provider call"))
        assert not is_database_connect_failure(ValueError("bad input"))
