"""Migration 179: ``llm_models.added_via_api`` and ``llm_model_catalog_events``.

The shared test DB already carries both (the models), so the upgrade must be a
no-op through its guards. The column defaults to false for every existing row,
the check allows it only on official rows, and ``downgrade()`` removes column,
check and table; upgrading again restores them.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
NAME = "179_llm_model_catalog_api"
CONSTRAINT = "ck_llm_models_added_via_api_official"
EVENTS = "llm_model_catalog_events"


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


def _run(conn, direction: str):
    with _op_context(conn):
        getattr(_load(), direction)()


def _columns(conn):
    return {c["name"]: c for c in inspect(conn).get_columns("llm_models")}


def _has_constraint(conn) -> bool:
    return bool(
        conn.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": CONSTRAINT}
        ).scalar()
    )


def _official_row(conn) -> str:
    model_id = f"mig179-{uuid.uuid4().hex[:8]}"
    conn.execute(
        text(
            "INSERT INTO llm_models (id, name, provider, model_type, capabilities, "
            "is_active, is_official) VALUES (:id, 'Mig 179', 'DeepInfra', 'chat', "
            "'[\"text-generation\"]', true, true)"
        ),
        {"id": model_id},
    )
    return model_id


def _custom_row(conn) -> str:
    model_id = f"custom-{uuid.uuid4()}"
    conn.execute(
        text(
            "INSERT INTO llm_models (id, name, provider, model_type, capabilities, "
            "is_active, is_official, base_url, endpoint_model_name) VALUES (:id, "
            "'Mig 179 custom', 'Custom', 'chat', '[\"text-generation\"]', true, false, "
            "'https://example.com/v1', 'm')"
        ),
        {"id": model_id},
    )
    return model_id


def _flag(conn, model_id):
    return conn.execute(
        text("SELECT added_via_api FROM llm_models WHERE id = :id"), {"id": model_id}
    ).scalar()


def _set_flag(conn, model_id):
    conn.execute(
        text("UPDATE llm_models SET added_via_api = true WHERE id = :id"), {"id": model_id}
    )


class TestMigration179:
    def test_revision_chains_after_178(self):
        mig = _load()
        assert mig.revision == NAME
        assert mig.down_revision == "178_human_grade_release_mode"

    def test_upgrade_is_a_no_op_on_the_finished_schema(self, test_db: Session):
        conn = test_db.get_bind()
        _run(conn, "upgrade")
        _run(conn, "upgrade")
        column = _columns(conn)["added_via_api"]
        assert column["nullable"] is False
        assert _has_constraint(conn)
        assert EVENTS in inspect(conn).get_table_names()

    def test_rows_default_to_false_and_only_official_rows_take_the_flag(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        official = _official_row(conn)
        custom = _custom_row(conn)
        assert _flag(conn, official) is False
        assert _flag(conn, custom) is False
        _set_flag(conn, official)
        assert _flag(conn, official) is True
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                _set_flag(conn, custom)

    def test_downgrade_removes_everything_and_upgrade_restores_it(self, test_db: Session):
        conn = test_db.get_bind()
        official = _official_row(conn)
        _run(conn, "downgrade")
        assert "added_via_api" not in _columns(conn)
        assert not _has_constraint(conn)
        assert EVENTS not in inspect(conn).get_table_names()
        _run(conn, "downgrade")
        _run(conn, "upgrade")
        assert _flag(conn, official) is False
        assert _has_constraint(conn)
        assert EVENTS in inspect(conn).get_table_names()
        indexes = {i["name"] for i in inspect(conn).get_indexes(EVENTS)}
        assert {
            "ix_llm_model_catalog_events_model_id",
            "ix_llm_model_catalog_events_created",
        } <= indexes
