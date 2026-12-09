"""Give BERTScore and Semantic Similarity results computed on lowercased text
their own metric identity.

Before core 2.119 the worker lowercased every string before BERTScore and
Semantic Similarity read it, although both models are cased: their stored
numbers are not what the metric names claim. Like migration 182 for the
word-level MoverScore, every record of what was computed moves to a legacy
id: task results, run metrics and metadata (config snapshots included),
judge-run snapshots, report snapshots and ``evaluation_run_metrics`` with a
new ``evaluation_types`` row. Numbers, inputs and config ids of those records
stay as they are.

Saved selections (project evaluation configs, organization settings, project
wizard drafts) keep the fixed metric, so the next run computes it on the
stored text. Like migration 183, a kept config gets a new id
(``<old id>-cased``): a result belongs to a config through its id, so under
the old id the legacy rows would count as the fixed metric's results, "only
missing" runs would skip their cells and the result views would show the
legacy value as the config's score. The legacy rows stay readable on the run
pages and in reports under the legacy label.

Precomputed cross-project leaderboard rows of both metrics are deleted: the
legacy ids are never ranked, and BERTScore and Semantic Similarity rows are
rebuilt from cased results by the next recompute.

Every step logs its row counts per project (per organization for
organization settings), so the effect on each project can be reported.

Revision ID: 184_semantic_lowercased_legacy
Revises: 183_moverscore_selections_paper
"""

import logging

import sqlalchemy as sa

from alembic import op

revision = "184_semantic_lowercased_legacy"
down_revision = "183_moverscore_selections_paper"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

LEGACY_IDS = {
    "bertscore": "bertscore_lowercased_legacy",
    "semantic_similarity": "semantic_similarity_lowercased_legacy",
}
LEGACY_NAMES = {
    "bertscore_lowercased_legacy": "BERTScore on lowercased text (legacy)",
    "semantic_similarity_lowercased_legacy": "Semantic Similarity on lowercased text (legacy)",
}
FIXED_NAMES = {
    "bertscore": "BERTScore (Zhang et al., 2020)",
    "semantic_similarity": "Semantic Similarity",
}
CONFIG_ID_SUFFIX = "-cased"

# What was computed: every metric id here moves to its legacy id. Task
# results move in bulk SQL (_relabel_task_results).
RECORD_COLUMNS = {
    "evaluation_runs": {"metrics", "eval_metadata", "evaluation_type_ids"},
    "evaluation_judge_runs": {"metric_parameters_snapshot"},
    "project_reports": {"content"},
}
# Saved selections: the fixed metric stays, under a new config id.
SELECTION_COLUMNS = {
    "projects": {"evaluation_config"},
    "organizations": {"settings"},
    "project_wizard_drafts": {"state"},
}
# The project (for organizations: the organization) a row belongs to, as SQL
# over the table's own columns; {t} is the quoted table name.
OWNER_SQL = {
    "evaluation_runs": "project_id",
    "evaluation_judge_runs": (
        "(SELECT er.project_id FROM evaluation_runs er WHERE er.id = {t}.evaluation_id)"
    ),
    "project_reports": "project_id",
    "projects": "id",
    "organizations": "id",
    "project_wizard_drafts": "project_id",
}


def _legacy_key(value):
    """A metric key, or the metric part of ``<field>|<metric>`` run keys."""
    if not isinstance(value, str):
        return value
    parts = value.split("|")
    parts[-1] = LEGACY_IDS.get(parts[-1], parts[-1])
    return "|".join(parts)


def relabel_record(value):
    """``value`` (a record of what was computed) with both metrics moved to
    their legacy ids. Numbers and config ids stay; idempotent."""
    if isinstance(value, list):
        return [relabel_record(item) for item in value]
    if isinstance(value, str):
        return LEGACY_IDS.get(value, value)
    if not isinstance(value, dict):
        return value
    # Report snapshot method entry: {"id", "name", "category", "scale"}. In
    # every other object "id" is a config id, which may equal a metric name.
    method_entry = "scale" in value and value.get("id") in LEGACY_IDS
    result = {}
    for key, item in value.items():
        new_key = _legacy_key(key)
        if new_key in result:
            raise ValueError(f"Metric key collision at {new_key}")
        keep = key == "id" and not method_entry
        result[new_key] = item if keep else relabel_record(item)
    legacy = LEGACY_IDS.get(value.get("metric"))
    if legacy:
        # A config snapshot: name it after what it computed.
        result["display_name"] = LEGACY_NAMES[legacy]
    if method_entry:
        result["name"] = LEGACY_NAMES[LEGACY_IDS[value["id"]]]
    return result


def move_selection(value):
    """``value`` (a saved selection) with every config of BERTScore or
    Semantic Similarity under a new id; the metric and every other key stay.
    Idempotent."""
    if isinstance(value, list):
        return [move_selection(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: move_selection(item) for key, item in value.items()}
    config_id = value.get("id")
    if (
        value.get("metric") in LEGACY_IDS
        and isinstance(config_id, str)
        and not config_id.endswith(CONFIG_ID_SUFFIX)
    ):
        result["id"] = config_id + CONFIG_ID_SUFFIX
    return result


def moved_config_count(value) -> int:
    """How many evaluation configs of ``value`` select either metric."""
    if isinstance(value, list):
        return sum(moved_config_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = 1 if value.get("metric") in LEGACY_IDS else 0
    return own + sum(moved_config_count(item) for item in value.values())


def _owner_label(table):
    return "organization" if table == "organizations" else "project"


def _log_per_owner(what, table, counts):
    """One log line per project (or organization) and a total."""
    label = _owner_label(table)
    for owner in sorted(counts, key=lambda o: (o is None, str(o))):
        logger.info("184: %s: %s %s: %d", what, label, owner, counts[owner])
    logger.info("184: %s: %d in total", what, sum(counts.values()))


def _rows(bind, table, column, primary_key):
    # Identifiers come from the fixed table lists and the inspected schema.
    quote = bind.dialect.identifier_preparer.quote
    t, c, k = map(quote, (table, column, primary_key))
    owner = OWNER_SQL[table].format(t=t)
    rows = bind.execute(
        sa.text(f"SELECT {k}, {c}, {owner} FROM {t} WHERE CAST({c} AS text) ~ :pattern"),
        # A metric id as a whole JSON string, or as the last part of a run
        # metric key "<config>|<prediction>|<reference>|<metric>".
        {"pattern": '"([^"]*\\|)?(bertscore|semantic_similarity)"'},
    ).fetchall()
    return t, c, k, rows


def _relabel_task_results(bind):
    """Move each metric's task results to its legacy id in one statement per
    metric: the key, and the ``method`` its result dict names. Scores and
    every other key of the row stay. Tens of thousands of rows would take
    minutes one by one, past the migration job's deadline. The rows to move
    are counted per project first (through their evaluation run)."""
    if "task_evaluations" not in set(sa.inspect(bind).get_table_names()):
        return
    if sa.inspect(bind).has_table("task_evaluation_metric_keys"):
        # The narrow, trigger-kept mirror owns the metric keys; reading it
        # avoids de-TOASTing every large judge result.
        where = (
            "task_evaluations.id IN (SELECT task_evaluation_id FROM "
            "task_evaluation_metric_keys WHERE metric_keys ? :old) "
            "AND task_evaluations.metrics ? :old"
        )
    else:
        where = "task_evaluations.metrics ? :old"
    for old, new in LEGACY_IDS.items():
        params = {"old": old, "new": new}
        collisions = bind.execute(
            sa.text(f"SELECT count(*) FROM task_evaluations WHERE {where} AND metrics ? :new"),
            params,
        ).scalar()
        if collisions:
            raise ValueError(f"Metric key collision at {new} in {collisions} task result(s)")
        per_project = dict(
            bind.execute(
                sa.text(f"""
                SELECT er.project_id, count(*) FROM task_evaluations
                LEFT JOIN evaluation_runs er ON er.id = task_evaluations.evaluation_id
                WHERE {where} GROUP BY er.project_id
            """),
                params,
            ).fetchall()
        )
        moved = bind.execute(
            sa.text(f"""
            UPDATE task_evaluations
            SET metrics = (metrics - CAST(:old AS text)) || jsonb_build_object(
                CAST(:new AS text),
                CASE WHEN jsonb_typeof(metrics -> CAST(:old AS text)) = 'object'
                      AND metrics -> CAST(:old AS text) ? 'method'
                     THEN jsonb_set(metrics -> CAST(:old AS text), '{{method}}',
                                    to_jsonb(CAST(:new AS text)))
                     ELSE metrics -> CAST(:old AS text) END)
            WHERE {where}
        """),
            params,
        ).rowcount
        _log_per_owner(
            f"task_evaluations.metrics: {old} result(s) moved to {new}",
            "evaluation_runs",
            per_project,
        )
        if moved != sum(per_project.values()):
            raise ValueError(
                f"Moved {moved} {old} result(s) but counted {sum(per_project.values())}"
            )


def _rewrite(bind, table, column, primary_key, transform, count_configs=False):
    """Rewrite each row of ``table.column`` that ``transform`` changes, and
    log the rewritten rows (or, for saved selections, the moved configs) per
    project."""
    t, c, k, rows = _rows(bind, table, column, primary_key)
    counts = {}
    for row_id, value, owner in rows:
        replacement = transform(value)
        if replacement == value:
            continue
        bind.execute(
            sa.text(f"UPDATE {t} SET {c} = :value WHERE {k} = :key").bindparams(
                sa.bindparam("value", type_=sa.JSON)
            ),
            {"value": replacement, "key": row_id},
        )
        counts[owner] = counts.get(owner, 0) + (
            moved_config_count(value) if count_configs else 1
        )
    what = "evaluation config(s) moved to a new id" if count_configs else "row(s) rewritten"
    _log_per_owner(f"{table}.{column}: {what}", table, counts)


def _each_column(bind, columns, callback):
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, wanted in columns.items():
        if table not in tables:
            continue
        keys = inspector.get_pk_constraint(table)["constrained_columns"]
        if len(keys) != 1:
            raise ValueError(f"Expected a single primary key for {table}")
        for column in inspector.get_columns(table):
            if column["name"] in wanted:
                callback(table, column["name"], keys[0])


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    if "evaluation_types" in tables:
        # Catalog rows for the legacy ids first, so run metrics can move.
        for fixed, legacy in LEGACY_IDS.items():
            bind.execute(
                sa.text("""
                INSERT INTO evaluation_types
                    (id, name, description, category, higher_is_better, value_range,
                     applicable_project_types, is_active)
                SELECT :legacy, :name, description, category, higher_is_better,
                       value_range, applicable_project_types, false
                FROM evaluation_types WHERE id = :fixed
                ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, is_active = false
            """),
                {"legacy": legacy, "name": LEGACY_NAMES[legacy], "fixed": fixed},
            )
            if "evaluation_run_metrics" in tables:
                bind.execute(
                    sa.text(
                        "UPDATE evaluation_run_metrics SET evaluation_type_id = :legacy "
                        "WHERE evaluation_type_id = :fixed"
                    ),
                    {"legacy": legacy, "fixed": fixed},
                )
        # Rescaled BERTScore can be negative; cosine similarity spans -1..1.
        bind.execute(
            sa.text(
                "UPDATE evaluation_types SET name = :name, value_range = NULL "
                "WHERE id = 'bertscore'"
            ),
            {"name": FIXED_NAMES["bertscore"]},
        )
        bind.execute(
            sa.text(
                "UPDATE evaluation_types SET value_range = CAST(:range AS json) "
                "WHERE id = 'semantic_similarity'"
            ),
            {"range": '{"min": -1, "max": 1}'},
        )

    _relabel_task_results(bind)
    # task_evaluation_metric_keys is refreshed by its metrics UPDATE trigger.
    _each_column(
        bind,
        RECORD_COLUMNS,
        lambda table, column, key: _rewrite(bind, table, column, key, relabel_record),
    )

    _each_column(
        bind,
        SELECTION_COLUMNS,
        lambda table, column, key: _rewrite(
            bind, table, column, key, move_selection, count_configs=True
        ),
    )

    if "llm_leaderboard_scores" in tables:
        deleted = bind.execute(
            sa.text("DELETE FROM llm_leaderboard_scores WHERE metric IN :metrics").bindparams(
                sa.bindparam("metrics", expanding=True)
            ),
            {"metrics": list(LEGACY_IDS)},
        ).rowcount
        logger.info("184: llm_leaderboard_scores: %d cross-project row(s) deleted", deleted)


def downgrade():
    # New cased results may exist under the fixed ids by now. Merging the
    # legacy identity back would mislabel them, so the relabel is permanent.
    pass
