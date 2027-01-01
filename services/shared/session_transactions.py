"""Ending a session's transaction before a slow call outside the database.

A worker task reads its inputs (the judge model row, the caller's key, the
task, the case facts), then waits on an LLM provider, a mail provider or
object storage for seconds to minutes. A SQLAlchemy session that stays in
the transaction those reads opened keeps its Postgres backend ``idle in
transaction`` for the whole wait: it holds AccessShareLocks on every table it
read (which blocked the 2026-10-15 migration on ``users``), pins a snapshot
autovacuum cannot pass, and keeps a pooled connection checked out. The
worker connections end such a transaction after
``WORKER_IDLE_IN_TX_TIMEOUT_MS`` (``services/workers/database.py``), so a
call longer than that kills the session and the task fails at its next
statement (2027-01-01: every grading on submit stored that failure instead
of its grade).

So a task reads what it needs, ends the transaction with
:func:`end_transaction`, makes the call with none open, and writes the
result in a short transaction of its own afterwards. A session returns its
connection to the pool when its transaction ends; the next statement opens a
fresh transaction on a fresh checkout.
"""

from __future__ import annotations


def end_transaction(db) -> None:
    """Commit ``db``'s open transaction and keep the loaded rows readable.

    Commit, not rollback, so a write a lookup helper made while the inputs
    were read is kept. The rows stay loaded (``expire_on_commit`` is off for
    this one commit): reading an attribute of an expired row afterwards
    would reload it and open a new transaction at once, during the very
    call this is meant to free. The session's own setting is restored
    afterwards, so the task's later commits behave as before.
    """
    expire = db.expire_on_commit
    db.expire_on_commit = False
    try:
        db.commit()
    finally:
        db.expire_on_commit = expire
