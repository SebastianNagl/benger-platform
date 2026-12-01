"""Migration 172: the ``analysis_frame_hashes`` table.

The shared test DB already carries the table (the model), so ``upgrade()``
must be a no-op through its guard, and ``downgrade()`` must drop it so that a
re-run ``upgrade()`` rebuilds it with the same columns, the status check and
the project index.
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager

from sqlalchemy import inspect

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "172_analysis_frame_hashes"
TABLE = "analysis_frame_hashes"


def _load():
    spec = importlib.util.spec_from_file_location(f"mig_{NAME}", os.path.join(VERSIONS, f"{NAME}.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(connection)):
        yield


def _shape(connection):
    insp = inspect(connection)
    return (
        {c["name"]: str(c["type"]) for c in insp.get_columns(TABLE)},
        {c["name"] for c in insp.get_check_constraints(TABLE)},
        {i["name"] for i in insp.get_indexes(TABLE)},
    )


def test_upgrade_is_a_noop_and_downgrade_round_trips(test_db):
    migration = _load()
    connection = test_db.connection()
    before = _shape(connection)
    assert "frame_hash" in before[0] and "ck_analysis_frame_hashes_status" in before[1]
    assert "ix_analysis_frame_hashes_project_created" in before[2]
    with _op_context(connection):
        migration.upgrade()
        assert _shape(connection) == before
        migration.downgrade()
        assert TABLE not in inspect(connection).get_table_names()
        migration.upgrade()
    after = _shape(connection)
    assert set(after[0]) == set(before[0]) and after[1] == before[1] and after[2] == before[2]
    assert migration.down_revision == "171_grading_origin"
