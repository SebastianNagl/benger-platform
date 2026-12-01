"""Shape tests for migration 174: the real-name switches and their history.

The shared test DB already carries the columns and the table (created from
the models), so ``upgrade()`` must be a clean no-op, twice. ``downgrade()``
removes them; a re-run ``upgrade()`` rebuilds them with the switch off.
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MIGRATION_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "alembic",
        "versions",
        "174_admin_real_names.py",
    )
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_174", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    ctx = MigrationContext.configure(connection)
    with Operations.context(ctx):
        yield


def _switch_column(conn, table):
    return next(
        (c for c in inspect(conn).get_columns(table) if c["name"] == "admins_see_real_names"),
        None,
    )


def _shape(conn):
    return (
        _switch_column(conn, "organizations"),
        _switch_column(conn, "organization_groups"),
        "organization_setting_events" in inspect(conn).get_table_names(),
    )


class TestMigration174Shape:
    def test_revision_chain(self):
        mig = _load_migration()
        assert mig.revision == "174_admin_real_names"
        assert mig.down_revision == "173_drop_legacy_questionnaire_columns"

    def test_upgrade_is_idempotent_on_existing_schema(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()
        org_col, group_col, has_events = _shape(conn)
        assert org_col is not None and org_col["nullable"] is False
        assert group_col is not None and group_col["nullable"] is False
        assert has_events

    def test_downgrade_then_upgrade_rebuilds_shape(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()
        assert _shape(conn) == (None, None, False)
        with _op_context(conn):
            mig.upgrade()
        org_col, group_col, has_events = _shape(conn)
        assert org_col is not None and group_col is not None and has_events
        default = conn.execute(
            text(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'organizations' AND column_name = 'admins_see_real_names'"
            )
        ).scalar()
        assert default == "false"
        assert "ix_organization_setting_events_org_created" in {
            i["name"] for i in inspect(conn).get_indexes("organization_setting_events")
        }
