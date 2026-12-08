"""Move every saved MoverScore selection to the paper implementation.

Migration 182 relabelled every stored word-level MoverScore to
``word_mover_legacy``: the results and the saved selections alike. A saved
selection then kept computing the legacy score on every later run. This
moves the saved selections (project evaluation configs with their cached
metric lists, organization settings, project wizard drafts) to the paper
``moverscore``. Everything that records what was computed keeps the legacy
label: task results, run metrics and metadata, judge-run snapshots, report
snapshots and the ``evaluation_types`` row, which only stops being listed
as an available type.

A legacy config whose prediction and reference fields a ``moverscore``
config next to it already covers is dropped instead, so a project offers
one MoverScore, and the cached metric lists name ``moverscore`` once.
``services/shared/metric_filters.move_legacy_selection`` applies the same
rule to imported projects; this copy stays frozen.

A moved config gets a new id (``<old id>-zhao2019``). A result belongs to a
config through its id, so under the old id the legacy rows would count as
the paper metric's results: a "missing only" run would skip them and the
result views would show the legacy value as the config's MoverScore. Every
other key of the config stays as it is.

Revision ID: 183_moverscore_selections_paper
Revises: 182_moverscore_legacy_identity
"""

import json
import logging

import sqlalchemy as sa

from alembic import op

revision = "183_moverscore_selections_paper"
down_revision = "182_moverscore_legacy_identity"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

LEGACY_ID = "word_mover_legacy"
LEGACY_NAME = "Word-level mover distance (legacy)"
PAPER_ID = "moverscore"
PAPER_NAME = "MoverScore (Zhao et al., 2019)"
CONFIG_ID_SUFFIX = "-zhao2019"

# Saved selections only; every other place keeps what was computed.
SELECTION_COLUMNS = {
    "projects": {"evaluation_config"},
    "organizations": {"settings"},
    "project_wizard_drafts": {"state"},
}


def _fields_key(config):
    return json.dumps(
        [config.get("prediction_fields"), config.get("reference_fields")],
        sort_keys=True,
    )


def move_selection(value):
    """``value`` with every selection of the legacy metric moved to the paper
    one. A legacy config whose prediction and reference fields a
    ``moverscore`` config of the same list already covers is dropped, and a
    metric-name list names ``moverscore`` once. Returns the same structure
    otherwise; idempotent."""
    if isinstance(value, list):
        had_legacy_name = LEGACY_ID in value
        covered = {
            _fields_key(item)
            for item in value
            if isinstance(item, dict) and item.get("metric") == PAPER_ID
        }
        result = []
        for item in value:
            if isinstance(item, dict) and item.get("metric") == LEGACY_ID:
                key = _fields_key(item)
                if key in covered:
                    continue
                covered.add(key)
            moved = move_selection(item)
            if had_legacy_name and moved == PAPER_ID and moved in result:
                continue
            result.append(moved)
        return result
    if isinstance(value, str):
        return PAPER_ID if value == LEGACY_ID else value
    if not isinstance(value, dict):
        return value
    result = {key: move_selection(item) for key, item in value.items()}
    if value.get("metric") == LEGACY_ID and isinstance(value.get("id"), str):
        result["id"] = value["id"] + CONFIG_ID_SUFFIX
    if LEGACY_ID in (value.get("metric"), value.get("name")) and (
        value.get("display_name") == LEGACY_NAME
    ):
        # Only the name migration 182 wrote; a name someone chose stays.
        result["display_name"] = PAPER_NAME
    return result


def moved_config_count(value) -> int:
    """How many evaluation configs of ``value`` select the legacy metric."""
    if isinstance(value, list):
        return sum(moved_config_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = 1 if value.get("metric") == LEGACY_ID else 0
    return own + sum(moved_config_count(item) for item in value.values())


def _rewrite_column(bind, table, column, primary_key):
    # Identifiers come from the fixed table list and the inspected schema.
    quote = bind.dialect.identifier_preparer.quote
    t, c, k = map(quote, (table, column, primary_key))
    rows = bind.execute(
        sa.text(f"SELECT {k}, {c} FROM {t} WHERE CAST({c} AS text) LIKE :pattern"),
        {"pattern": f"%{LEGACY_ID}%"},
    ).fetchall()
    for row_id, value in rows:
        replacement = move_selection(value)
        if replacement == value:
            continue
        bind.execute(
            sa.text(f"UPDATE {t} SET {c} = :value WHERE {k} = :key").bindparams(
                sa.bindparam("value", type_=sa.JSON)
            ),
            {"value": replacement, "key": row_id},
        )
        logger.info(
            "183: %s.%s %s: %d evaluation config(s) moved to %s",
            table,
            column,
            row_id,
            moved_config_count(value),
            PAPER_ID,
        )


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, wanted in SELECTION_COLUMNS.items():
        if table not in tables:
            continue
        keys = inspector.get_pk_constraint(table)["constrained_columns"]
        if len(keys) != 1:
            raise ValueError(f"Expected a single primary key for {table}")
        for column in inspector.get_columns(table):
            if column["name"] in wanted:
                _rewrite_column(bind, table, column["name"], keys[0])
    if "evaluation_types" in tables:
        # The row stays: historical run metrics reference it by key.
        bind.execute(
            sa.text("UPDATE evaluation_types SET is_active = false WHERE id = :legacy"),
            {"legacy": LEGACY_ID},
        )


def downgrade():
    # A moved config may have computed paper MoverScore since; selecting the
    # legacy metric again would compute a different score under its name.
    pass
