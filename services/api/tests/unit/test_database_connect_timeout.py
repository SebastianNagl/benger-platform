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
import json, os, sys, time
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import (
    Column, Integer, MetaData, Table, create_engine, func, select, text,
)
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session, registry
from sqlalchemy.pool import NullPool
import database, main

MODE = sys.argv[1]
WRITE_URL = os.environ.get("PROBE_WRITE_DATABASE_URL", "")

rows = Table("connect_probe_rows", MetaData(), Column("id", Integer, primary_key=True))


class Row:
    pass


registry().map_imperatively(Row, rows)

if MODE != "none":
    write_engine = create_engine(WRITE_URL, poolclass=NullPool)
    rows.drop(write_engine, checkfirst=True)
    rows.create(write_engine)
    async_write_engine = create_async_engine(
        WRITE_URL.replace("postgresql://", "postgresql+asyncpg://", 1),
        poolclass=NullPool,
    )


def terminate_backend(pid):
    # PostgreSQL going away between the flushed write and the COMMIT.
    with write_engine.connect() as connection:
        connection.execute(select(func.pg_terminate_backend(pid)))


def sync_commit_first():
    with Session(write_engine) as session:
        if MODE == "read":
            session.execute(select(rows.c.id))
        elif MODE == "savepoint":
            with session.begin_nested():
                session.execute(select(rows.c.id))
            nested = session.begin_nested()
            session.execute(select(rows.c.id))
            nested.rollback()
        else:
            session.add(Row())
        if MODE == "lost":
            session.flush()
            terminate_backend(session.execute(select(func.pg_backend_pid())).scalar())
        session.commit()


async def async_commit_first():
    async with AsyncSession(async_write_engine) as session:
        if MODE == "read":
            await session.execute(select(rows.c.id))
        elif MODE == "savepoint":
            async with session.begin_nested():
                await session.execute(select(rows.c.id))
            nested = await session.begin_nested()
            await session.execute(select(rows.c.id))
            await nested.rollback()
        else:
            session.add(Row())
        if MODE == "lost":
            await session.flush()
            pid = (await session.execute(select(func.pg_backend_pid()))).scalar()
            terminate_backend(pid)
        await session.commit()


@main.app.get("/connect-timeout-probe/sync")
def sync_probe(db=Depends(database.get_db)):
    if MODE != "none":
        sync_commit_first()
    db.execute(text("SELECT 1"))
    return {}

@main.app.get("/connect-timeout-probe/async")
async def async_probe(db=Depends(database.get_async_db)):
    if MODE != "none":
        await async_commit_first()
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
if MODE != "none":
    with write_engine.connect() as connection:
        out["rows_written"] = len(connection.execute(select(rows.c.id)).all())
    rows.drop(write_engine)
print(json.dumps(out))
"""


def _run(probe: str, database_url: str, *args: str, **env) -> dict:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DB_CONNECT_TIMEOUT", "DATABASE_URI", "ASYNC_DATABASE_URL")
    }
    base["DATABASE_URL"] = database_url
    # The probe imports main, which needs the shared modules: in the test
    # container they sit at /shared, on a host checkout in services/shared
    # (conftest puts it on this process's path, the child inherits it here).
    base["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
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


@pytest.mark.parametrize(
    ("value", "expected"), [("soon", 3), ("0", 2), ("-4", 2), ("1", 2)]
)
def test_invalid_connect_timeout_falls_back(value, expected):
    """Garbage keeps the default. 0 would mean no limit for libpq, and libpq
    turns 1 into 2 s, so both engines get at least 2 s."""
    settings = _run(SETTINGS_PROBE, UNREACHABLE, DB_CONNECT_TIMEOUT=value)
    assert settings == {"sync": expected, "async": expected}


def test_connect_that_times_out_answers_503_within_the_timeout(silent_database):
    timeout = 2
    lanes = _run(
        REQUEST_PROBE, silent_database, "none", DB_CONNECT_TIMEOUT=str(timeout)
    )
    for lane, result in lanes.items():
        assert result["status"] == 503, (lane, result)
        assert result["body"] == {"detail": "Database briefly unavailable, please retry"}
        assert result["retry_after"] == "2"
        # Bounded by the connect timeout (plus request overhead), not by
        # libpq's unlimited wait or asyncpg's 60 s.
        assert timeout - 0.5 <= result["seconds"] < timeout + 3, (lane, result)


def _commit_first(mode: str, silent_database: str) -> dict:
    return _run(
        REQUEST_PROBE,
        silent_database,
        mode,
        DB_CONNECT_TIMEOUT="2",
        PROBE_WRITE_DATABASE_URL=os.environ["DATABASE_URL"],
    )


def test_connect_failure_after_a_committed_write_stays_a_final_500(silent_database):
    """The browser repeats a 503, POSTs included. A request that already
    committed a write (sync Session and AsyncSession alike) must not be
    repeated, so a connection it cannot open afterwards is the 500 nobody
    repeats."""
    out = _commit_first("write", silent_database)
    assert out.pop("rows_written") == 2
    for lane, result in out.items():
        assert result["status"] == 500, (lane, result)
        assert result["retry_after"] is None, (lane, result)


def test_commit_whose_connection_is_lost_stays_a_final_500(silent_database):
    """A COMMIT whose connection drops leaves the client unsure whether the
    write took effect, so repeating the request could write twice."""
    out = _commit_first("lost", silent_database)
    out.pop("rows_written")
    for lane, result in out.items():
        assert result["status"] == 500, (lane, result)
        assert result["retry_after"] is None, (lane, result)


def test_connect_failure_after_a_read_only_commit_stays_a_503(silent_database):
    """Authentication ends its user lookup with a commit that writes nothing
    on nearly every request; a connect failure after it is still safe to
    repeat."""
    out = _commit_first("read", silent_database)
    assert out.pop("rows_written") == 0
    for lane, result in out.items():
        assert result["status"] == 503, (lane, result)
        assert result["retry_after"] == "2", (lane, result)


def test_connect_failure_after_read_only_savepoints_stays_a_503(silent_database):
    """Extension hooks such as the exam open block run their reads inside a
    savepoint, released or rolled back; that writes nothing either."""
    out = _commit_first("savepoint", silent_database)
    assert out.pop("rows_written") == 0
    for lane, result in out.items():
        assert result["status"] == 503, (lane, result)
        assert result["retry_after"] == "2", (lane, result)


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
