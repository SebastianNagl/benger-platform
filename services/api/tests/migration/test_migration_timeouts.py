"""Every migration step runs with lock_timeout 5s and statement_timeout 60s.

``alembic/env.py`` installs ``utils.migration_timeouts`` on the migration
connection: each revision's upgrade/downgrade starts with ``SET LOCAL``
statements, re-applied when a step continues in a new transaction after an
``autocommit_block()``. A revision flagged ``concurrently = True`` keeps the
lock timeout but runs without the statement timeout.

The first tests check the wrapper alone; the last ones run fake revisions
through a real alembic MigrationContext on the test Postgres and read the
settings back with ``SHOW`` inside each step.
"""

import types
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import NullPool

from alembic import op
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from utils import migration_timeouts

API = Path(__file__).resolve().parents[2]


def _module(concurrently=None, upgrade=None, downgrade=None):
    module = types.ModuleType("rev")
    if concurrently is not None:
        module.concurrently = concurrently
    module.upgrade = upgrade or (lambda: None)
    module.downgrade = downgrade or (lambda: None)
    return module


class TestStatements:
    def test_plain_revision(self):
        assert migration_timeouts.timeout_statements(False) == [
            "SET LOCAL lock_timeout = '5s'",
            "SET LOCAL statement_timeout = '60s'",
        ]

    def test_concurrently_revision_keeps_the_lock_timeout_only(self):
        assert migration_timeouts.timeout_statements(True) == [
            "SET LOCAL lock_timeout = '5s'",
            "SET LOCAL statement_timeout TO DEFAULT",
        ]

    @pytest.mark.parametrize(
        "value, flagged", [(True, True), (None, False), (False, False), ("yes", False), (1, False)]
    )
    def test_only_an_explicit_true_flags_a_revision(self, value, flagged):
        assert migration_timeouts.is_concurrently(_module(concurrently=value)) is flagged


class TestWrapStep:
    def test_statements_run_before_the_step_and_mark_it_current(self):
        calls = []
        current = migration_timeouts._CurrentStep()

        def upgrade():
            calls.append(("upgrade", list(current.statements)))
            return "done"

        module = _module(upgrade=upgrade)
        wrapped = migration_timeouts.wrap_step(upgrade, module, calls.append, current)
        assert wrapped() == "done"
        statements = migration_timeouts.timeout_statements(False)
        assert calls == [*statements, ("upgrade", statements)]
        assert current.statements is None

    def test_current_step_is_cleared_when_the_step_fails(self):
        current = migration_timeouts._CurrentStep()

        def upgrade():
            raise RuntimeError("boom")

        wrapped = migration_timeouts.wrap_step(upgrade, _module(), lambda s: None, current)
        with pytest.raises(RuntimeError):
            wrapped()
        assert current.statements is None

    def test_a_retry_rewraps_from_the_original(self):
        """A lock retry installs again on a new connection: the step must
        report to the new attempt's state and run the statements once."""
        first_state = migration_timeouts._CurrentStep()
        second_state = migration_timeouts._CurrentStep()
        executed, seen = [], []

        def upgrade():
            seen.append((first_state.statements, second_state.statements))

        module = _module(upgrade=upgrade)
        first = migration_timeouts.wrap_step(upgrade, module, executed.append, first_state)
        second = migration_timeouts.wrap_step(first, module, executed.append, second_state)
        assert second.__wrapped__ is upgrade
        second()
        statements = migration_timeouts.timeout_statements(False)
        assert executed == statements
        assert seen == [(None, statements)]


@pytest.fixture
def migration_connection():
    """A connection like env.py's: own engine, no session timeouts, real
    transactions (autocommit_block commits)."""
    import database

    engine = sa.create_engine(database.DATABASE_URL, poolclass=NullPool)
    with engine.connect() as connection:
        yield connection
    engine.dispose()


def _settings():
    bind = op.get_bind()
    return {
        "lock": bind.execute(sa.text("SHOW lock_timeout")).scalar(),
        "statement": bind.execute(sa.text("SHOW statement_timeout")).scalar(),
    }


def _run(connection, *modules):
    """Run the modules' upgrades as alembic steps on ``connection``, in one
    transaction like env.py (no transaction_per_migration)."""
    ctx = MigrationContext.configure(connection)
    migration_timeouts.install(connection, modules, execute=ctx.execute)
    with Operations.context(ctx):
        with ctx.begin_transaction():
            for module in modules:
                module.upgrade()


def test_a_step_runs_with_both_timeouts_also_after_an_autocommit_block(migration_connection):
    seen = {}
    default = migration_connection.execute(sa.text("SHOW statement_timeout")).scalar()
    migration_connection.rollback()

    def upgrade():
        seen["start"] = _settings()
        with op.get_context().autocommit_block():
            # Outside any transaction: SET LOCAL does not reach here.
            seen["autocommit"] = _settings()
        seen["after"] = _settings()

    _run(migration_connection, _module(upgrade=upgrade))

    assert seen["start"] == {"lock": "5s", "statement": "1min"}
    assert seen["autocommit"]["statement"] == default
    assert seen["after"] == {"lock": "5s", "statement": "1min"}


def test_a_concurrently_revision_has_no_statement_timeout(migration_connection):
    seen = {}
    default = migration_connection.execute(sa.text("SHOW statement_timeout")).scalar()
    migration_connection.rollback()

    def plain():
        seen["plain"] = _settings()

    def concurrent():
        seen["concurrent"] = _settings()
        with op.get_context().autocommit_block():
            pass
        seen["concurrent_after"] = _settings()

    # One shared transaction, as env.py runs them: the flagged step must undo
    # the 60 s the plain step before it set.
    _run(migration_connection, _module(upgrade=plain), _module(concurrently=True, upgrade=concurrent))

    assert seen["plain"] == {"lock": "5s", "statement": "1min"}
    assert seen["concurrent"] == {"lock": "5s", "statement": default}
    assert seen["concurrent_after"] == {"lock": "5s", "statement": default}


def test_a_blocked_step_fails_with_a_lock_timeout(migration_connection):
    """What run_with_lock_retry retries: another session holds the table."""
    import database
    from utils.migration_lock_retry import RETRYABLE_PGCODES

    table = "migration_timeout_probe"
    with database.engine.begin() as setup:
        setup.execute(sa.text(f"CREATE TABLE IF NOT EXISTS {table} (id int)"))
    holder = database.engine.connect()
    try:
        holder.execute(sa.text(f"LOCK TABLE {table} IN ACCESS SHARE MODE"))

        def upgrade():
            op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS note text")

        with pytest.raises(sa.exc.OperationalError) as caught:
            _run(migration_connection, _module(upgrade=upgrade))
        assert caught.value.orig.pgcode in RETRYABLE_PGCODES
    finally:
        holder.rollback()
        holder.close()
        with database.engine.begin() as cleanup:
            cleanup.execute(sa.text(f"DROP TABLE IF EXISTS {table}"))


def test_every_revision_with_autocommit_work_is_flagged():
    """Revisions that build indexes CONCURRENTLY or fill in batches outside
    the transaction carry the flag, so their transactional parts (a SET NOT
    NULL after a fill) are not cut off at 60 s on a large database."""
    scripts = ScriptDirectory(str(API / "alembic"))
    unflagged = []
    for script in scripts.walk_revisions():
        source = Path(script.path).read_text()
        long_running = "autocommit_block" in source or "CONCURRENTLY" in source
        if long_running and not migration_timeouts.is_concurrently(script.module):
            unflagged.append(script.revision)
    assert unflagged == []
