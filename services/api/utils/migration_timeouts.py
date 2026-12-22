"""Lock and statement timeouts for every migration step.

Migrations run against the live database while the previous release still
serves traffic (the Helm pre-upgrade job, and the API lifespan as fallback).
An ``ALTER TABLE`` that waits for its lock queues every later query on that
table behind it, so a migration blocked by one long transaction (an idle
worker session holds its locks for up to 30 minutes) froze every read and
autosave on a hot table. Setting ``lock_timeout`` was left to each author;
several revisions on hot tables did not.

:func:`install` makes every migration step start with::

    SET LOCAL lock_timeout = '5s'
    SET LOCAL statement_timeout = '60s'

so a blocked step fails after 5 s and ``run_with_lock_retry``
(utils/migration_lock_retry.py) runs the upgrade again 20 s later, and a
statement that would hold its lock for minutes fails instead of blocking the
table. A revision that needs other values sets them itself (its own
``SET LOCAL`` comes later and wins).

A revision with long-running work sets the module attribute
``concurrently = True``: index builds ``CONCURRENTLY`` and batched fills, run
in ``autocommit_block()``. It keeps the lock timeout but gets no statement
timeout. (Statements inside an autocommit block run outside any transaction,
so ``SET LOCAL`` never reaches them anyway; the flag covers the transactional
parts of such a revision, e.g. a ``SET NOT NULL`` that scans the table the
block just filled.)

``SET LOCAL`` lasts until the transaction ends. A step that leaves an
autocommit block continues in a new transaction, so the settings are applied
again whenever the migration connection begins one during a step.

Plain module (no ``alembic.context`` import) so it can be unit tested without
running alembic. Used by ``alembic/env.py``.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable, Iterable, List, Optional

from sqlalchemy import event

logger = logging.getLogger("alembic.timeouts")

LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "60s"

# Module attribute a revision sets to opt out of the statement timeout.
CONCURRENTLY_FLAG = "concurrently"

_WRAPPED = "_benger_timeouts_wrapped"


def is_concurrently(module: Any) -> bool:
    """Whether the revision module is flagged ``concurrently = True``."""
    return getattr(module, CONCURRENTLY_FLAG, False) is True


def timeout_statements(concurrently: bool) -> List[str]:
    """The ``SET LOCAL`` statements a step of such a revision starts with.

    A flagged revision resets ``statement_timeout`` to the session default:
    without transaction_per_migration all steps share one transaction, so an
    earlier step's 60 s would otherwise still apply.
    """
    statements = [f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"]
    if concurrently:
        statements.append("SET LOCAL statement_timeout TO DEFAULT")
    else:
        statements.append(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
    return statements


class _CurrentStep:
    """The statements of the step that is running, for transactions it begins."""

    statements: Optional[List[str]] = None


def wrap_step(
    fn: Callable[..., Any],
    module: Any,
    execute: Callable[[str], Any],
    current: _CurrentStep,
) -> Callable[..., Any]:
    """``fn`` (a revision's upgrade or downgrade) preceded by the timeouts.

    An already wrapped ``fn`` (the previous attempt of a lock retry, which ran
    on another connection) is wrapped again from its original.
    """
    if getattr(fn, _WRAPPED, False):
        fn = fn.__wrapped__
    statements = timeout_statements(is_concurrently(module))

    @functools.wraps(fn)
    def step(*args: Any, **kwargs: Any) -> Any:
        for statement in statements:
            execute(statement)
        current.statements = statements
        try:
            return fn(*args, **kwargs)
        finally:
            current.statements = None

    setattr(step, _WRAPPED, True)
    return step


def install(
    connection: Any,
    revision_modules: Iterable[Any],
    execute: Callable[[str], Any],
) -> None:
    """Apply the timeouts to every step alembic runs on ``connection``.

    ``revision_modules`` are the loaded revision files (their ``upgrade`` and
    ``downgrade`` are replaced by wrapped versions); ``execute`` runs one SQL
    string in the migration's current transaction (``op.execute``).
    """
    current = _CurrentStep()
    for module in revision_modules:
        for name in ("upgrade", "downgrade"):
            fn = getattr(module, name, None)
            if callable(fn):
                setattr(module, name, wrap_step(fn, module, execute, current))

    def _reapply(conn: Any) -> None:
        # A step left an autocommit block and began a new transaction (or an
        # autocommit block began its own pseudo-transaction, skipped: SET
        # LOCAL means nothing outside a transaction). Runs before SQLAlchemy
        # marks the transaction begun, so the statements go straight to the
        # DBAPI cursor, which opens the database transaction they belong to.
        statements = current.statements
        if not statements:
            return
        if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
            return
        cursor = conn.connection.dbapi_connection.cursor()
        try:
            for statement in statements:
                cursor.execute(statement)
        finally:
            cursor.close()

    event.listen(connection, "begin", _reapply)
