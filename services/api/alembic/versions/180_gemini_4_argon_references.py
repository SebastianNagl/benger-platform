"""Point saved references from gemini-4-argon to gemini-4-carbon.

Google deprecated ``gemini-4-argon`` on 2026-12-01 and answers requests for
it with ``gemini-4-carbon`` from 2026-12-15; the 2026-12-04 catalog refresh
marks it inactive, and the platform refuses inactive models
(``shared/model_availability``). Projects, organizations and wizard drafts
that name it would stop working, so this migration rewrites those
references the way 162 did for the previous retirements: the same walk over
every JSON value of the saved configs (``rewrite_model_references`` of 162,
loaded, not copied) and ``projects.handwriting_ocr_model``, with this
migration's own mapping. Results keep their model ids.

Counts per column and key path are printed. Idempotent: a second run finds
no reference. Downgrade is a no-op, since the retired model no longer runs.

Revision ID: 180_gemini_4_argon_references
Revises: 179_llm_model_catalog_api
Create Date: 2026-12-04
"""

import importlib.util
import json
from collections import Counter
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "180_gemini_4_argon_references"
down_revision = "179_llm_model_catalog_api"
branch_labels = None
depends_on = None

#: Retired id -> replacement.
REPLACEMENTS = {"gemini-4-argon": "gemini-4-carbon"}

TABLES = ("projects", "organizations", "project_wizard_drafts")


def _load_162():
    path = Path(__file__).with_name("162_retired_model_references_everywhere.py")
    spec = importlib.util.spec_from_file_location(
        "_migration_162_retired_model_references_everywhere", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rewrite_table(m162, conn, table, per_path, counts):
    if not inspect(conn).has_table(table):
        return
    key = m162._key_column(conn, table)
    if key is None:
        return
    ids = list(REPLACEMENTS)
    for column, cast in sorted(m162._json_columns(conn, table).items()):
        where = " OR ".join(f"{column}::text LIKE :p{i}" for i in range(len(ids)))
        params = {f"p{i}": f'%"{rid}"%' for i, rid in enumerate(ids)}
        rows = conn.execute(
            sa.text(f"SELECT {key}, {column} FROM {table} WHERE {where}"), params
        ).fetchall()
        updated = 0
        for row_key, value in rows:
            new_value, _retired, paths = m162.rewrite_model_references(
                m162._load(value), column, REPLACEMENTS
            )
            if new_value is None:
                continue
            for path, n in paths.items():
                per_path[f"{table}.{path}"] += n
            conn.execute(
                sa.text(f"UPDATE {table} SET {column} = CAST(:v AS {cast}) WHERE {key} = :k"),
                {"v": json.dumps(new_value), "k": row_key},
            )
            updated += 1
        counts[f"{table}.{column}"] = updated


def upgrade() -> None:
    m162 = _load_162()
    conn = op.get_bind()
    per_path = Counter()
    counts = {}
    for table in TABLES:
        _rewrite_table(m162, conn, table, per_path, counts)
    ocr = 0
    if inspect(conn).has_table("projects") and "handwriting_ocr_model" in {
        c["name"] for c in inspect(conn).get_columns("projects")
    }:
        for retired, replacement in REPLACEMENTS.items():
            ocr += conn.execute(
                sa.text(
                    "UPDATE projects SET handwriting_ocr_model = :new "
                    "WHERE handwriting_ocr_model = :old"
                ),
                {"new": replacement, "old": retired},
            ).rowcount
    counts["projects.handwriting_ocr_model"] = ocr
    summary = ", ".join(f"{name}={n}" for name, n in sorted(counts.items()))
    print(f"180: rewrote gemini-4-argon references: {summary}")
    by_path = ", ".join(f"{p}={n}" for p, n in sorted(per_path.items())) or "none"
    print(f"180: rewritten references per key path: {by_path}")


def downgrade() -> None:
    # Nothing to restore: the retired model no longer runs.
    pass
