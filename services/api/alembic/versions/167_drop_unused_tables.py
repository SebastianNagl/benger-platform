"""Drop twelve tables that no code writes

``001_complete_baseline`` created these tables for features that were never
built or were replaced, and no released version of the platform or its
overlays ever wrote a row to any of them:

- task templates: ``task_templates``, ``template_versions``,
  ``template_sharing``, ``template_ratings``, ``template_categories``;
- ``tags``;
- human evaluation: ``human_evaluation_mappings`` and
  ``human_evaluation_dimensions`` (Likert dimensions come from the session
  and the evaluation config; the project report read this table for labels
  and order, but nothing ever filled it);
- defaults: ``default_evaluation_configs``, ``default_config_history``;
- ``data_imports``, ``data_exports`` (imports and exports are tracked in
  ``import_jobs`` and ``export_jobs``).

No other table references them, and no view or trigger depends on them.

Upgrade first checks every table that exists: if any of them holds a row it
raises and drops nothing, so a deployment that put data there by hand keeps
it and can decide what to do with it. Otherwise it drops them in dependency
order. Tables that are already gone are skipped, so a re-run, or a database
built from the models, is a no-op.

Downgrade recreates the empty tables exactly as production had them before
this revision (columns, defaults, keys, foreign keys with their ``ON DELETE``
actions, unique and check constraints, indexes, the ``tags`` id sequence).

Revision ID: 167_drop_unused_tables
Revises: 166_grading_review_events
Create Date: 2026-11-30
"""

from sqlalchemy import inspect, text

from alembic import op
import sqlalchemy as sa


revision = "167_drop_unused_tables"
down_revision = "166_grading_review_events"
branch_labels = None
depends_on = None


# Children before parents: the template tables reference task_templates, and
# task_templates, template_categories and template_versions reference themselves.
TABLES = (
    "template_versions",
    "template_sharing",
    "template_ratings",
    "task_templates",
    "template_categories",
    "tags",
    "human_evaluation_mappings",
    "human_evaluation_dimensions",
    "default_config_history",
    "default_evaluation_configs",
    "data_imports",
    "data_exports",
)


def _existing() -> list:
    present = set(inspect(op.get_bind()).get_table_names())
    return [t for t in TABLES if t in present]


def upgrade() -> None:
    tables = _existing()
    if not tables:
        return
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    # Names come from the constant tuple above, never from input.
    filled = [
        t for t in tables if bind.execute(text(f"SELECT EXISTS (SELECT 1 FROM {t})")).scalar()
    ]
    if filled:
        raise RuntimeError(
            "167_drop_unused_tables: refusing to drop tables that hold rows: "
            + ", ".join(filled)
            + ". No platform code reads or writes them; export or delete the rows, then re-run."
        )
    for table in tables:
        op.drop_table(table)


def _created_at(nullable: bool = False) -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=nullable,
    )


def downgrade() -> None:
    present = set(inspect(op.get_bind()).get_table_names())

    def create(name, *columns, indexes=()):
        if name in present:
            return
        op.create_table(name, *columns)
        for index_name, cols, unique in indexes:
            op.create_index(index_name, name, cols, unique=unique)

    create(
        "data_exports",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("exported_by", sa.String(), nullable=False),
        sa.Column("export_format", sa.String(), nullable=False),
        sa.Column("filters", sa.JSON(), nullable=True),
        sa.Column("total_items", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("file_url", sa.Text(), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        _created_at(),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["exported_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        indexes=[("ix_data_exports_id", ["id"], False)],
    )
    create(
        "data_imports",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("imported_by", sa.String(), nullable=False),
        sa.Column("file_name", sa.String(), nullable=True),
        sa.Column("file_format", sa.String(), nullable=False),
        sa.Column("total_items", sa.Integer(), nullable=False),
        sa.Column("imported_items", sa.Integer(), nullable=False),
        sa.Column("failed_items", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        _created_at(),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["imported_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        indexes=[("ix_data_imports_id", ["id"], False)],
    )
    create(
        "default_evaluation_configs",
        sa.Column("task_type", sa.String(), nullable=False),
        sa.Column("evaluation_method_ids", sa.JSON(), nullable=True),
        sa.Column("generation_config", sa.JSON(), nullable=True),
        _created_at(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("task_type"),
        indexes=[("ix_default_evaluation_configs_task_type", ["task_type"], False)],
    )
    create(
        "default_config_history",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("config_type", sa.String(), nullable=False),
        sa.Column("task_type", sa.String(), nullable=False),
        sa.Column("old_config", sa.JSON(), nullable=True),
        sa.Column("new_config", sa.JSON(), nullable=False),
        sa.Column("change_reason", sa.Text(), nullable=True),
        sa.Column("changed_by", sa.String(), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["changed_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        indexes=[
            ("ix_default_config_history_changed_at", ["changed_at"], False),
            ("ix_default_config_history_id", ["id"], False),
            ("ix_default_config_history_task_type", ["task_type"], False),
        ],
    )
    create(
        "human_evaluation_dimensions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("dimension_name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("scale_labels", sa.JSON(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("display_order", sa.Integer(), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "dimension_name", name="unique_project_dimension"),
        indexes=[
            ("ix_human_evaluation_dimensions_id", ["id"], False),
            ("ix_human_evaluation_dimensions_project_id", ["project_id"], False),
        ],
    )
    create(
        "human_evaluation_mappings",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("config_id", sa.String(), nullable=False),
        sa.Column("anonymous_response_id", sa.String(), nullable=False),
        sa.Column("actual_response_id", sa.String(), nullable=True),
        sa.Column("model_id", sa.String(), nullable=True),
        sa.Column("anonymous_model_name", sa.String(), nullable=False),
        sa.Column("response_text", sa.Text(), nullable=False),
        sa.Column("response_type", sa.String(), nullable=False),
        sa.Column("question_data", sa.JSON(), nullable=False),
        sa.Column("display_order", sa.Integer(), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(["config_id"], ["human_evaluation_configs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "config_id", "anonymous_response_id", name="unique_anonymous_response_per_config"
        ),
        sa.UniqueConstraint("config_id", "display_order", name="unique_display_order_per_config"),
        indexes=[("ix_human_evaluation_mappings_id", ["id"], False)],
    )
    create(
        "tags",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("normalized_name", sa.String(length=100), nullable=False),
        sa.Column("color", sa.String(length=7), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("usage_count", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        _created_at(nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        indexes=[
            ("ix_tags_name", ["name"], True),
            ("ix_tags_normalized_name", ["normalized_name"], False),
        ],
    )
    create(
        "template_categories",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("icon", sa.String(), nullable=True),
        sa.Column("parent_category_id", sa.String(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        _created_at(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["parent_category_id"], ["template_categories.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="template_categories_name_key"),
        indexes=[("ix_template_categories_id", ["id"], False)],
    )
    create(
        "task_templates",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("semantic_version", sa.String(), nullable=False),
        sa.Column("version_notes", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("parent_template_id", sa.String(), nullable=True),
        sa.Column("schema", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_system", sa.Boolean(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("organization_id", sa.String(), nullable=True),
        sa.Column("tags", sa.Text(), nullable=True),
        sa.Column("usage_count", sa.Integer(), nullable=False),
        sa.Column("rating", sa.Float(), nullable=True),
        sa.Column("rating_count", sa.Integer(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("preview_image_url", sa.String(), nullable=True),
        sa.Column("template_metadata", sa.JSON(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        _created_at(nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_template_id"], ["task_templates.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        indexes=[("ix_task_templates_id", ["id"], False)],
    )
    create(
        "template_ratings",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("template_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("review", sa.Text(), nullable=True),
        _created_at(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("rating >= 1 AND rating <= 5", name="check_rating_range"),
        sa.ForeignKeyConstraint(["template_id"], ["task_templates.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("template_id", "user_id", name="unique_template_rating"),
        indexes=[("ix_template_ratings_id", ["id"], False)],
    )
    create(
        "template_sharing",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("template_id", sa.String(), nullable=False),
        sa.Column("shared_with_organization_id", sa.String(), nullable=False),
        sa.Column("permission", sa.String(), nullable=False),
        sa.Column("shared_by", sa.String(), nullable=False),
        sa.Column(
            "shared_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["shared_by"], ["users.id"]),
        sa.ForeignKeyConstraint(
            ["shared_with_organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["template_id"], ["task_templates.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "template_id", "shared_with_organization_id", name="unique_template_sharing"
        ),
        indexes=[("ix_template_sharing_id", ["id"], False)],
    )
    create(
        "template_versions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("template_id", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("schema", sa.JSON(), nullable=False),
        sa.Column("version_notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        _created_at(),
        sa.Column("is_major_version", sa.Boolean(), nullable=False),
        sa.Column("parent_version_id", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(
            ["parent_version_id"], ["template_versions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["template_id"], ["task_templates.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("template_id", "version", name="unique_template_version"),
        indexes=[("ix_template_versions_id", ["id"], False)],
    )
