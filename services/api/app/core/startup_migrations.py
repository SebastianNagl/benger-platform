"""The API's startup migration: ``alembic upgrade head`` under an advisory lock.

Every API process (each uvicorn worker, each replica) runs this in its
lifespan. A Postgres advisory lock lets exactly one of them migrate at a
time; the others wait for it and then find the database at head.

Two rules keep the waiting from blocking the migration itself:

- The lock connection runs in autocommit, so it never sits idle in an open
  transaction while ``command.upgrade`` works on its own connection (see
  alembic/env.py). An open transaction there kept its locks (on
  ``alembic_version`` among others) for the whole upgrade.
- A waiting process polls ``pg_try_advisory_lock`` instead of blocking in
  ``pg_advisory_lock``. A statement that blocks holds a snapshot for as long
  as it waits, and ``CREATE INDEX CONCURRENTLY`` (migrations 138 and 139)
  waits for every older snapshot to end. The holder's upgrade then waited
  for the waiters, which waited for the holder: with ``--workers 4`` a fresh
  database never finished starting. Between two short polls a waiter holds
  no snapshot, so the concurrent build goes through.
"""

from __future__ import annotations

import logging
import time

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext

logger = logging.getLogger(__name__)

# Arbitrary but stable (0xBE9E70 ≈ "BENGER0"); shared by every API process.
ALEMBIC_LOCK_ID = 0xBE9E70
# Marks the lock session in pg_stat_activity (the upgrade itself connects as
# "benger-migrations", see alembic/env.py).
LOCK_APPLICATION_NAME = "benger-api-migrate-lock"
LOCK_POLL_SECONDS = 0.5


def _acquire_lock(conn, poll_seconds: float) -> None:
    waited = False
    while not conn.execute(
        text("SELECT pg_try_advisory_lock(:id)"), {"id": ALEMBIC_LOCK_ID}
    ).scalar():
        if not waited:
            logger.info("Another process is migrating the database; waiting for it")
            waited = True
        time.sleep(poll_seconds)


def run_startup_migrations(
    database_url: str,
    alembic_cfg: Config,
    *,
    poll_seconds: float = LOCK_POLL_SECONDS,
) -> None:
    """Upgrade the database to head, one process at a time."""
    connect_args = (
        {"application_name": LOCK_APPLICATION_NAME}
        if database_url.startswith("postgresql")
        else {}
    )
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with engine.connect() as conn:
            _acquire_lock(conn, poll_seconds)
            try:
                current_rev = MigrationContext.configure(conn).get_current_revision()
                if current_rev is None:
                    logger.info("No migrations found, running initial setup...")
                    command.upgrade(alembic_cfg, "head")
                    logger.info("Database schema created via Alembic migrations")
                else:
                    logger.info(f"Current migration: {current_rev}")
                    command.upgrade(alembic_cfg, "head")
                    logger.info("Database migrations up to date")
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": ALEMBIC_LOCK_ID})
    finally:
        engine.dispose()
