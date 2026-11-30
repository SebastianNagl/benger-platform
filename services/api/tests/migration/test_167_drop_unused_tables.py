"""Migration 167: drop twelve tables that no code writes.

The models are gone, so the shared test DB (``create_all``, plus the drift
fixup in tests/fixtures/database.py) has none of the tables: ``upgrade()``
must be a no-op there, twice. ``downgrade()`` recreates them exactly as
production had them before this revision (the expected shapes below are
taken from a schema dump of production), and a following ``upgrade()``
drops them again with their indexes and the ``tags`` sequence. If any of
them holds a row, ``upgrade()`` raises and drops nothing. Every test runs
inside the ``test_db`` transaction, which rolls back.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

MIGRATION_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__), "..", "..", "alembic", "versions", "167_drop_unused_tables.py"
    )
)

# table -> {column: nullable}
COLUMNS = {
    "data_exports": {
        "id": False, "project_id": False, "exported_by": False, "export_format": False,
        "filters": True, "total_items": False, "file_name": False, "file_url": True,
        "file_size": True, "status": False, "error_message": True, "created_at": False,
        "completed_at": True, "expires_at": True,
    },
    "data_imports": {
        "id": False, "project_id": False, "imported_by": False, "file_name": True,
        "file_format": False, "total_items": False, "imported_items": False,
        "failed_items": False, "status": False, "error_message": True, "created_at": False,
        "completed_at": True,
    },
    "default_config_history": {
        "id": False, "config_type": False, "task_type": False, "old_config": True,
        "new_config": False, "change_reason": True, "changed_by": False, "changed_at": False,
    },
    "default_evaluation_configs": {
        "task_type": False, "evaluation_method_ids": True, "generation_config": True,
        "created_at": False, "updated_at": False, "updated_by": True,
    },
    "human_evaluation_dimensions": {
        "id": False, "project_id": False, "dimension_name": False, "description": True,
        "scale_labels": True, "is_active": False, "display_order": False, "created_at": False,
    },
    "human_evaluation_mappings": {
        "id": False, "config_id": False, "anonymous_response_id": False,
        "actual_response_id": True, "model_id": True, "anonymous_model_name": False,
        "response_text": False, "response_type": False, "question_data": False,
        "display_order": False, "created_at": False,
    },
    "tags": {
        "id": False, "name": False, "normalized_name": False, "color": True,
        "description": True, "usage_count": False, "created_by": True, "created_at": True,
        "updated_at": True,
    },
    "task_templates": {
        "id": False, "name": False, "version": False, "semantic_version": False,
        "version_notes": True, "description": True, "category": True,
        "parent_template_id": True, "schema": False, "is_active": False, "is_system": False,
        "is_public": False, "organization_id": True, "tags": True, "usage_count": False,
        "rating": True, "rating_count": False, "last_used_at": True,
        "preview_image_url": True, "template_metadata": True, "created_by": False,
        "created_at": True, "updated_at": True,
    },
    "template_categories": {
        "id": False, "name": False, "display_name": False, "description": True, "icon": True,
        "parent_category_id": True, "sort_order": False, "is_active": False,
        "created_at": False, "updated_at": True,
    },
    "template_ratings": {
        "id": False, "template_id": False, "user_id": False, "rating": False, "review": True,
        "created_at": False, "updated_at": True,
    },
    "template_sharing": {
        "id": False, "template_id": False, "shared_with_organization_id": False,
        "permission": False, "shared_by": False, "shared_at": False, "expires_at": True,
    },
    "template_versions": {
        "id": False, "template_id": False, "version": False, "schema": False,
        "version_notes": True, "created_by": False, "created_at": False,
        "is_major_version": False, "parent_version_id": True,
    },
}

# table -> {column: (referred table, ON DELETE)}
FOREIGN_KEYS = {
    "data_exports": {"exported_by": ("users", None), "project_id": ("projects", "CASCADE")},
    "data_imports": {"imported_by": ("users", None), "project_id": ("projects", "CASCADE")},
    "default_config_history": {"changed_by": ("users", None)},
    "default_evaluation_configs": {"updated_by": ("users", "SET NULL")},
    "human_evaluation_dimensions": {"project_id": ("projects", "CASCADE")},
    "human_evaluation_mappings": {"config_id": ("human_evaluation_configs", None)},
    "tags": {"created_by": ("users", "SET NULL")},
    "task_templates": {
        "created_by": ("users", None),
        "organization_id": ("organizations", "CASCADE"),
        "parent_template_id": ("task_templates", "SET NULL"),
    },
    "template_categories": {"parent_category_id": ("template_categories", "SET NULL")},
    "template_ratings": {
        "template_id": ("task_templates", "CASCADE"),
        "user_id": ("users", "CASCADE"),
    },
    "template_sharing": {
        "shared_by": ("users", None),
        "shared_with_organization_id": ("organizations", "CASCADE"),
        "template_id": ("task_templates", "CASCADE"),
    },
    "template_versions": {
        "created_by": ("users", None),
        "parent_version_id": ("template_versions", "SET NULL"),
        "template_id": ("task_templates", "CASCADE"),
    },
}

# table -> {constraint name: columns}
UNIQUES = {
    "human_evaluation_dimensions": {"unique_project_dimension": ["project_id", "dimension_name"]},
    "human_evaluation_mappings": {
        "unique_anonymous_response_per_config": ["config_id", "anonymous_response_id"],
        "unique_display_order_per_config": ["config_id", "display_order"],
    },
    "template_categories": {"template_categories_name_key": ["name"]},
    "template_ratings": {"unique_template_rating": ["template_id", "user_id"]},
    "template_sharing": {
        "unique_template_sharing": ["template_id", "shared_with_organization_id"]
    },
    "template_versions": {"unique_template_version": ["template_id", "version"]},
}

# table -> {index name: (columns, unique)}
INDEXES = {
    "data_exports": {"ix_data_exports_id": (["id"], False)},
    "data_imports": {"ix_data_imports_id": (["id"], False)},
    "default_config_history": {
        "ix_default_config_history_changed_at": (["changed_at"], False),
        "ix_default_config_history_id": (["id"], False),
        "ix_default_config_history_task_type": (["task_type"], False),
    },
    "default_evaluation_configs": {
        "ix_default_evaluation_configs_task_type": (["task_type"], False)
    },
    "human_evaluation_dimensions": {
        "ix_human_evaluation_dimensions_id": (["id"], False),
        "ix_human_evaluation_dimensions_project_id": (["project_id"], False),
    },
    "human_evaluation_mappings": {"ix_human_evaluation_mappings_id": (["id"], False)},
    "tags": {
        "ix_tags_name": (["name"], True),
        "ix_tags_normalized_name": (["normalized_name"], False),
    },
    "task_templates": {"ix_task_templates_id": (["id"], False)},
    "template_categories": {"ix_template_categories_id": (["id"], False)},
    "template_ratings": {"ix_template_ratings_id": (["id"], False)},
    "template_sharing": {"ix_template_sharing_id": (["id"], False)},
    "template_versions": {"ix_template_versions_id": (["id"], False)},
}

TABLES = set(COLUMNS)
ALL_INDEXES = sorted(name for per_table in INDEXES.values() for name in per_table)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_167", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@contextmanager
def _op_context(connection):
    """Install the alembic ``op`` proxy bound to the test connection."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    ctx = MigrationContext.configure(connection)
    with Operations.context(ctx):
        yield


def _present(conn) -> set:
    return TABLES & set(inspect(conn).get_table_names())


def _uid(prefix="x") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class TestMigration167:
    def test_revision_chains_after_166(self):
        mig = _load_migration()
        assert mig.revision == "167_drop_unused_tables"
        assert mig.down_revision == "166_grading_review_events"
        assert set(mig.TABLES) == TABLES and len(mig.TABLES) == len(TABLES)

    def test_models_are_gone(self):
        import models
        import project_models
        from models import Base

        for name in (
            "Tag", "TaskTemplate", "TemplateVersion", "TemplateSharing", "TemplateRating",
            "TemplateCategory", "HumanEvaluationMapping", "HumanEvaluationDimension",
            "DefaultEvaluationConfig", "DefaultConfigHistory",
        ):
            assert not hasattr(models, name), name
        for name in ("DataImport", "DataExport"):
            assert not hasattr(project_models, name), name
        assert TABLES.isdisjoint(Base.metadata.tables)

    def test_user_deletion_no_longer_lists_the_tables(self):
        import inspect as pyinspect

        from auth_module import user_service

        source = pyinspect.getsource(user_service.delete_user)
        for table in TABLES:
            assert f'("{table}",' not in source, table

    def test_upgrade_is_a_noop_without_the_tables(self, test_db: Session):
        conn = test_db.get_bind()
        assert _present(conn) == set()
        mig = _load_migration()
        with _op_context(conn):
            mig.upgrade()
            mig.upgrade()
        assert _present(conn) == set()

    def test_downgrade_recreates_the_production_shape(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()
            mig.downgrade()  # idempotent

        insp = inspect(conn)
        assert _present(conn) == TABLES
        for table in sorted(TABLES):
            cols = {c["name"]: c for c in insp.get_columns(table)}
            assert {n: c["nullable"] for n, c in cols.items()} == COLUMNS[table], table
            fks = {
                fk["constrained_columns"][0]: (
                    fk["referred_table"],
                    (fk.get("options") or {}).get("ondelete"),
                )
                for fk in insp.get_foreign_keys(table)
            }
            assert fks == FOREIGN_KEYS.get(table, {}), table
            uniques = {u["name"]: u["column_names"] for u in insp.get_unique_constraints(table)}
            assert uniques == UNIQUES.get(table, {}), table
            plain = {
                ix["name"]: (ix["column_names"], bool(ix["unique"]))
                for ix in insp.get_indexes(table)
                if not ix.get("duplicates_constraint")
            }
            assert plain == INDEXES[table], table
            for name, col in cols.items():
                if name in ("created_at", "changed_at", "shared_at") or (
                    table == "default_evaluation_configs" and name == "updated_at"
                ):
                    assert "now()" in str(col["default"]), (table, name)

        assert "nextval('tags_id_seq'" in str(
            {c["name"]: c for c in insp.get_columns("tags")}["id"]["default"]
        )
        checks = {c["name"]: c["sqltext"] for c in insp.get_check_constraints("template_ratings")}
        assert set(checks) == {"check_rating_range"}
        assert "rating >= 1" in checks["check_rating_range"]
        assert "rating <= 5" in checks["check_rating_range"]
        pk = insp.get_pk_constraint("default_evaluation_configs")["constrained_columns"]
        assert pk == ["task_type"]

    def test_no_kept_table_references_them(self, test_db: Session):
        """Only the dropped tables point at each other, so the drop cascades nowhere."""
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()
        referrers = conn.execute(
            text(
                "SELECT DISTINCT c.conrelid::regclass::text FROM pg_constraint c "
                "WHERE c.contype = 'f' AND c.confrelid::regclass::text = ANY(:tables)"
            ),
            {"tables": sorted(TABLES)},
        ).scalars().all()
        assert set(referrers) <= TABLES

    def test_upgrade_drops_the_empty_tables_indexes_and_sequence(self, test_db: Session):
        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()
            mig.upgrade()
        assert _present(conn) == set()
        leftover = conn.execute(
            text("SELECT relname FROM pg_class WHERE relname = ANY(:names)"),
            {"names": ALL_INDEXES + ["tags_id_seq"]},
        ).scalars().all()
        assert leftover == []

    @pytest.mark.parametrize("filled", ["tags", "template_categories", "data_exports"])
    def test_upgrade_refuses_when_a_table_holds_rows(self, test_db: Session, filled):
        from models import User
        from project_models import Project

        conn = test_db.get_bind()
        mig = _load_migration()
        with _op_context(conn):
            mig.downgrade()

        if filled == "tags":
            conn.exec_driver_sql(
                "INSERT INTO tags (name, normalized_name, usage_count) VALUES ('t', 't', 0)"
            )
        elif filled == "template_categories":
            conn.exec_driver_sql(
                "INSERT INTO template_categories (id, name, display_name, sort_order, is_active) "
                f"VALUES ('{_uid('cat')}', 'c', 'C', 0, true)"
            )
        else:
            user = User(
                id=_uid("usr"), username=_uid("un"), email=f"{_uid('m')}@example.com", name="U"
            )
            test_db.add(user)
            test_db.flush()
            project = Project(id=_uid("prj"), title="P", created_by=user.id)
            test_db.add(project)
            test_db.flush()
            conn.exec_driver_sql(
                "INSERT INTO data_exports (id, project_id, exported_by, export_format, "
                "total_items, file_name, status) "
                f"VALUES ('{_uid('exp')}', '{project.id}', '{user.id}', 'json', 1, 'f', 'done')"
            )

        with _op_context(conn):
            with pytest.raises(RuntimeError, match=filled):
                mig.upgrade()
        assert _present(conn) == TABLES
