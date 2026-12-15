"""Several API processes starting on an empty database all finish migrating.

Every API process (each uvicorn worker, each replica) runs the startup
migration (app/core/startup_migrations.py) under one advisory lock. Before
the fix, the processes waiting for that lock blocked inside
``pg_advisory_lock``, a statement that holds a snapshot while it waits, and
migration 138's ``CREATE INDEX CONCURRENTLY`` waits for every older snapshot:
the lock holder's upgrade waited for the waiters and the waiters for the
holder, so the API with ``--workers 4`` never started on a fresh database.

The test takes the lock itself, starts three startup processes, lets them all
queue up behind it and then releases it, so the two that lose the race are
guaranteed to be waiting while the winner builds the concurrent indexes.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

import psycopg2
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.startup_migrations import ALEMBIC_LOCK_ID, LOCK_APPLICATION_NAME

API_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROCESSES = 3
# An upgrade from empty takes seconds; a deadlocked one never ends.
TIME_LIMIT_SECONDS = 240

_STARTUP = """
import logging, sys
logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(name)s %(message)s")
from alembic.config import Config
from app.core.startup_migrations import run_startup_migrations
url = sys.argv[1]
cfg = Config("alembic.ini")
cfg.set_main_option("sqlalchemy.url", url)
run_startup_migrations(url, cfg, poll_seconds=0.2)
"""


def _sessions(cur) -> str:
    cur.execute(
        "SELECT pid, application_name, state, wait_event_type, wait_event, backend_xmin, "
        "left(query, 80) FROM pg_stat_activity WHERE datname = current_database() "
        "AND pid <> pg_backend_pid() ORDER BY pid"
    )
    return "\n".join(str(row) for row in cur.fetchall())


def _wait_for_lock_sessions(cur, count: int) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        cur.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND application_name = %s",
            (LOCK_APPLICATION_NAME,),
        )
        if cur.fetchone()[0] >= count:
            return
        time.sleep(0.2)
    raise AssertionError(f"the startup processes never reached the lock:\n{_sessions(cur)}")


def test_concurrent_startups_migrate_an_empty_database(empty_database_url):
    head = ScriptDirectory.from_config(Config(os.path.join(API_DIR, "alembic.ini"))).get_current_head()
    env = {**os.environ, "DATABASE_URL": empty_database_url, "DATABASE_URI": empty_database_url}

    holder = psycopg2.connect(empty_database_url)
    holder.autocommit = True
    processes = []
    # Each process logs into a file, not a pipe: the processes are waited
    # for one after the other, so a pipe of the winner would only be read
    # once the processes before it ended, and those wait for the winner.
    # Under pipe pressure (fs.pipe-user-pages-soft, reached with parallel
    # test workers) Linux gives a new pipe one page, the winner's migration
    # log fills it and the startup deadlocks.
    logs = [tempfile.TemporaryFile(mode="w+") for _ in range(PROCESSES)]
    try:
        with holder.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (ALEMBIC_LOCK_ID,))
            processes = [
                subprocess.Popen(
                    [sys.executable, "-c", _STARTUP, empty_database_url],
                    cwd=API_DIR,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                for log in logs
            ]
            _wait_for_lock_sessions(cur, PROCESSES)
            cur.execute("SELECT pg_advisory_unlock(%s)", (ALEMBIC_LOCK_ID,))

            outputs = []
            deadline = time.monotonic() + TIME_LIMIT_SECONDS
            for process, log in zip(processes, logs):
                try:
                    process.wait(timeout=max(deadline - time.monotonic(), 1))
                except subprocess.TimeoutExpired:
                    raise AssertionError(
                        f"startup migration did not finish within {TIME_LIMIT_SECONDS} s; "
                        f"sessions:\n{_sessions(cur)}"
                    ) from None
                log.seek(0)
                out = log.read()
                assert process.returncode == 0, f"startup migration failed:\n{out[-5000:]}"
                outputs.append(out)

            cur.execute("SELECT version_num FROM alembic_version")
            versions = [row[0] for row in cur.fetchall()]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
        for log in logs:
            log.close()
        holder.close()

    assert versions == [head], f"database is at {versions}, the head is {head}"
    # The lock let exactly one process migrate; the others found the head.
    assert sum("No migrations found" in out for out in outputs) == 1, "\n---\n".join(outputs)
    assert sum(f"Current migration: {head}" in out for out in outputs) == PROCESSES - 1
