"""Give historical word-level transport its own metric identity.

Only labels/keys, saved metric selections and stored report snapshots change;
precomputed MoverScore leaderboard rows are deleted. ``task_evaluations.passed`` becomes nullable
for metrics without a pass rule. Numeric scores, inputs,
config ids and the association between a result and its config stay intact.
Newly created MoverScore configs use the contextual paper implementation.

Revision ID: 182_moverscore_legacy_identity
Revises: 181_korrektur_comment_edited_at
"""

import sqlalchemy as sa

from alembic import op

revision = "182_moverscore_legacy_identity"
down_revision = "181_korrektur_comment_edited_at"
branch_labels = None
depends_on = None

LEGACY_ID = "word_mover_legacy"
LEGACY_NAME = "Word-level mover distance (legacy)"


def rename_key(value):
    if not isinstance(value, str):
        return value
    # Run aggregates use <field>|<metric>, including pipe-encoded fields.
    parts = value.split("|")
    if parts[-1] == "moverscore":
        parts[-1] = LEGACY_ID
    return "|".join(parts)


def relabel(value):
    """Historical JSON contract: preserve numbers and custom config ids."""
    if isinstance(value, list):
        return [relabel(item) for item in value]
    if isinstance(value, str):
        return LEGACY_ID if value == "moverscore" else value
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        new_key = rename_key(key)
        if new_key in result:
            raise ValueError(f"Metric key collision at {new_key}")
        result[new_key] = relabel(item)
    if value.get("metric") == "moverscore" or value.get("name") == "moverscore":
        result["display_name"] = LEGACY_NAME
    if value.get("id") == "moverscore" and "scale" in value:
        # Report snapshot method entry: {"id", "name", "category", "scale"}.
        result["name"] = LEGACY_NAME
    return result


def _rewrite_column(bind, table, column, primary_key):
    # All identifiers come from the inspected schema or the fixed table list.
    quote = bind.dialect.identifier_preparer.quote
    t, c, k = map(quote, (table, column, primary_key))
    predicate, params = f"CAST({c} AS text) LIKE :pattern", {"pattern": "%moverscore%"}
    if table == "task_evaluations":
        # Avoid de-TOASTing every large judge result just to find the small
        # MoverScore rows. The narrow, trigger-kept mirror owns those keys.
        if sa.inspect(bind).has_table("task_evaluation_metric_keys"):
            predicate = (
                f"{k} IN (SELECT task_evaluation_id FROM task_evaluation_metric_keys "
                "WHERE metric_keys ? :metric)"
            )
        else:
            predicate = f"{c} ? :metric"
        params = {"metric": "moverscore"}
    rows = bind.execute(
        sa.text(f"SELECT {k}, {c} FROM {t} WHERE {predicate}"), params
    ).fetchall()
    for row_id, value in rows:
        replacement = relabel(value)
        if replacement != value:
            bind.execute(
                sa.text(f"UPDATE {t} SET {c} = :value WHERE {k} = :key").bindparams(
                    sa.bindparam("value", type_=sa.JSON)
                ),
                {"value": replacement, "key": row_id},
            )


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    # Move the old catalog row first, while preserving foreign-key users.
    if "evaluation_types" in tables:
        bind.execute(
            sa.text("""
            INSERT INTO evaluation_types
                (id, name, description, category, higher_is_better, value_range,
                 applicable_project_types, is_active)
            SELECT :legacy, :name, description, category, higher_is_better,
                   value_range, applicable_project_types, is_active
            FROM evaluation_types WHERE id = 'moverscore'
            ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name
        """),
            {"legacy": LEGACY_ID, "name": LEGACY_NAME},
        )
        if "evaluation_run_metrics" in tables:
            bind.execute(
                sa.text(
                    "UPDATE evaluation_run_metrics SET evaluation_type_id = :legacy "
                    "WHERE evaluation_type_id = 'moverscore'"
                ),
                {"legacy": LEGACY_ID},
            )
        bind.execute(
            sa.text(
                "UPDATE evaluation_types SET name = 'MoverScore (Zhao et al., 2019)', "
                "value_range = NULL WHERE id = 'moverscore'"
            )
        )

    columns = {
        "task_evaluations": {"metrics"},
        "evaluation_runs": {"metrics", "eval_metadata", "evaluation_type_ids"},
        "evaluation_judge_runs": {"metric_parameters_snapshot"},
        "projects": {"evaluation_config"},
        "organizations": None,
        "project_wizard_drafts": None,
        "project_reports": {"content"},
    }
    for table, wanted in columns.items():
        if table not in tables:
            continue
        keys = inspector.get_pk_constraint(table)["constrained_columns"]
        if len(keys) != 1:
            raise ValueError(f"Expected a single primary key for {table}")
        for column in inspector.get_columns(table):
            if isinstance(column["type"], sa.JSON) and (
                wanted is None or column["name"] in wanted
            ):
                _rewrite_column(bind, table, column["name"], keys[0])
    # task_evaluation_metric_keys is refreshed by its metrics UPDATE trigger.
    # Contextual MoverScore has no pass threshold: its rows store passed NULL.
    if "task_evaluations" in tables and any(
        c["name"] == "passed" for c in inspector.get_columns("task_evaluations")
    ):
        bind.execute(
            sa.text("ALTER TABLE task_evaluations ALTER COLUMN passed DROP NOT NULL")
        )
    # Contextual MoverScore is corpus-dependent and never ranked across
    # projects, so no precomputed row may stay under its id. The next
    # recompute rebuilds the legacy rows from the relabelled results.
    if "llm_leaderboard_scores" in tables:
        bind.execute(
            sa.text("DELETE FROM llm_leaderboard_scores WHERE metric = 'moverscore'")
        )


def downgrade():
    # New contextual results may now exist. Merging their identity with the
    # historical metric would mislabel them, so the data relabel is permanent.
    pass
