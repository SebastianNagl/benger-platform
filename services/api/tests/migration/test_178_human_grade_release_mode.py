"""Migration 178: ``projects.human_grade_release_mode``.

The shared test DB already carries the column and its check (the models), so
the upgrade must be a no-op through its guards. The column is nullable with
no backfill (NULL means immediate), the check allows only ``immediate`` and
``review``, and ``downgrade()`` removes both; upgrading again restores them.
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
NAME = "178_human_grade_release_mode"
CONSTRAINT = "ck_projects_human_grade_release_mode"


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
    return {c["name"]: c for c in inspect(conn).get_columns("projects")}


def _has_constraint(conn) -> bool:
    return bool(
        conn.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": CONSTRAINT}
        ).scalar()
    )


def _project(db: Session, **fields) -> str:
    from models import User
    from project_models import Project

    suffix = uuid.uuid4().hex[:8]
    user = User(id=str(uuid.uuid4()), username=f"mig178-{suffix}",
                email=f"mig178-{suffix}@example.com", hashed_password="x", name="Mig 178")
    db.add(user)
    db.flush()
    project = Project(id=str(uuid.uuid4()), title=f"mig178 {suffix}", created_by=user.id, **fields)
    db.add(project)
    db.flush()
    return project.id


def _set_mode(conn, project_id, mode):
    conn.execute(
        text("UPDATE projects SET human_grade_release_mode = :mode WHERE id = :id"),
        {"mode": mode, "id": project_id},
    )


class TestMigration178:
    def test_revision_chains_after_177(self):
        mig = _load()
        assert mig.revision == NAME
        assert mig.down_revision == "177_korrektur_frei_human_run_singleton"

    def test_upgrade_is_a_no_op_on_the_finished_schema(self, test_db: Session):
        conn = test_db.get_bind()
        _run(conn, "upgrade")
        _run(conn, "upgrade")
        column = _columns(conn)["human_grade_release_mode"]
        assert column["nullable"] is True
        assert getattr(column["type"], "length", None) == 16
        assert _has_constraint(conn)

    def test_new_projects_stay_null_and_the_check_allows_only_the_two_modes(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        project_id = _project(test_db)
        assert conn.execute(
            text("SELECT human_grade_release_mode FROM projects WHERE id = :id"),
            {"id": project_id},
        ).scalar() is None
        for mode in ("immediate", "review", None):
            _set_mode(conn, project_id, mode)
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                _set_mode(conn, project_id, "later")

    def test_downgrade_removes_column_and_check_and_upgrade_restores_them(
        self, test_db: Session
    ):
        conn = test_db.get_bind()
        project_id = _project(test_db, human_grade_release_mode="review")
        _run(conn, "downgrade")
        assert "human_grade_release_mode" not in _columns(conn)
        assert not _has_constraint(conn)
        _run(conn, "downgrade")
        _run(conn, "upgrade")
        assert "human_grade_release_mode" in _columns(conn)
        assert _has_constraint(conn)
        # No backfill: the restored column is NULL (immediate) everywhere.
        assert conn.execute(
            text("SELECT human_grade_release_mode FROM projects WHERE id = :id"),
            {"id": project_id},
        ).scalar() is None
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                _set_mode(conn, project_id, "later")
