"""Migration 196: the invite_links and invite_link_redemptions tables.

The shared test DB already has both tables (``create_all`` from the
models), so ``upgrade()`` must be a no-op twice; ``downgrade()`` drops them
and a second ``upgrade()`` rebuilds the same shape. All of it runs inside
the test transaction, which is rolled back.
"""

import importlib.util
from pathlib import Path

import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parents[2]
REVISION = "196_invite_links"


def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_196", API / "alembic" / "versions" / f"{REVISION}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tables(conn):
    return set(sa.inspect(conn).get_table_names())


def test_revision_chains_after_195():
    scripts = ScriptDirectory(str(API / "alembic"))
    assert scripts.get_revision(REVISION).down_revision == "195_project_enable_questionnaires"


def test_upgrade_is_idempotent_and_downgrade_round_trips(test_db):
    conn = test_db.get_bind()
    mig = migration()
    with Operations.context(MigrationContext.configure(conn)):
        mig.upgrade()
        mig.upgrade()
        assert {"invite_links", "invite_link_redemptions"} <= _tables(conn)
        mig.downgrade()
        mig.downgrade()
        assert not {"invite_links", "invite_link_redemptions"} & _tables(conn)
        mig.upgrade()

    insp = sa.inspect(conn)
    columns = {c["name"]: c for c in insp.get_columns("invite_links")}
    assert columns["token_hash"]["nullable"] is False
    assert columns["group_id"]["nullable"] is True
    assert columns["max_uses"]["nullable"] is True
    unique = {
        tuple(ix["column_names"]) for ix in insp.get_indexes("invite_links") if ix["unique"]
    }
    assert ("token_hash",) in unique
    group_fk = next(
        fk for fk in insp.get_foreign_keys("invite_links") if fk["constrained_columns"] == ["group_id"]
    )
    # A deleted group removes its links instead of widening them to the org.
    assert group_fk["options"].get("ondelete") == "CASCADE"
    redemption_uniques = {
        tuple(u["column_names"]) for u in insp.get_unique_constraints("invite_link_redemptions")
    }
    assert ("invite_link_id", "user_id") in redemption_uniques
