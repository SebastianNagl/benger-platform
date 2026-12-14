"""Give re-grades and teacher-released batch gradings from before core 2.101 their origin

Migration 171 added ``task_evaluations.grading_origin`` without a backfill,
so every row written before it has none. Two kinds of those rows of a
submitted answer (``annotation_id`` set, no ``generation_id``, as
``grading_basis.stamp_rows`` decides) are what core 2.101 would have
stamped, and this migration stores that origin on them:

* ``regrade``: the rows of an explicit re-grade run
  (``eval_metadata.regrade`` true).
* ``batch``: the rows of a plain batch run (``eval_metadata.evaluation_type``
  ``evaluation``, not a re-grade) that a teacher released
  (``details.review.status = "released"`` and ``details.review.released_by =
  "teacher"`` in a metric blob's ``details`` or a flat ``<metric>_details``
  sibling, the rule of ``task_evaluation_gap_fill_only``). Per the decision
  of 2026-12-01 a batch grading a teacher released counts as a batch row
  like one written today. A batch row no teacher released keeps no origin:
  as ``batch`` it would rank below every other grading of its cell
  (``current_scores.gap_fill_only``), so the migration leaves it as it is.

Neither origin changes which row is a cell's current grading: a ``regrade``
row and a teacher-released ``batch`` row rank like a row without an origin.
What changes is where the rows count. The student views
(``routers.projects.helpers.student_visible_rows``) take a batch run's row
only through its origin, so a teacher's re-grade and a teacher's release
from before 2.101 now reach the student's dashboard as they do today, and
teacher views label a teacher-released batch row that is not current as a
batch result (``current_scores.is_batch_result``). The mirror
(``task_evaluation_metric_keys``) follows through its row trigger, which
fires on an update of ``grading_origin``.

Grading on submit (``immediate``, and the legacy ``llm_judge`` Falllösung
runs), human gradings (``korrektur_*``), model generations and rows that
already have an origin stay as they are.

Production on 2026-12-14 (read-only count, alembic 186): 0 rows of either
kind. The 39 answer rows of the 8 re-grade runs all carry ``regrade``
already (they were written after 2.101), and no row without an origin on a
batch run carries a teacher's release. The migration matters for databases
that graded with re-grades or teacher releases before 2.101.

Every changed row is recorded in ``grading_origin_backfill_187``
(``task_evaluation_id``, the origin set). The downgrade sets the origin back
to NULL on exactly those rows, where it is still the recorded one, and drops
the record, so upgrade, downgrade and upgrade again end where one upgrade
does. Idempotent: only rows without an origin change, so a second upgrade
changes nothing and keeps the first record. Both directions print their
row counts.

Revision ID: 187_legacy_grading_origin
Revises: 186_llm_leaderboard_project_stats
Create Date: 2026-12-14
"""

import sqlalchemy as sa

from alembic import op

revision = "187_legacy_grading_origin"
down_revision = "186_llm_leaderboard_project_stats"
branch_labels = None
depends_on = None

#: Rows this migration gave an origin, with that origin (read by downgrade()).
RECORD_TABLE = "grading_origin_backfill_187"

_CREATE_RECORD = f"""
CREATE TABLE IF NOT EXISTS {RECORD_TABLE} (
    task_evaluation_id VARCHAR PRIMARY KEY
        REFERENCES task_evaluations(id) ON DELETE CASCADE,
    grading_origin VARCHAR(16) NOT NULL
)
"""

# A row of a submitted answer without an origin, joined to its run ``r``.
_LEGACY_ANSWER_ROW = """
te.evaluation_id = r.id
AND te.grading_origin IS NULL
AND te.annotation_id IS NOT NULL
AND te.generation_id IS NULL
"""

_IS_REGRADE_RUN = "(r.eval_metadata::jsonb ->> 'regrade') = 'true'"

# The released-by-a-teacher test of ``task_evaluation_gap_fill_only``
# (migration 171), kept verbatim so a later change of that function does not
# change what this migration did.
_RELEASED_BY_TEACHER = """
EXISTS (
    SELECT 1
    FROM jsonb_each(CASE WHEN jsonb_typeof(te.metrics) = 'object' THEN te.metrics ELSE '{}'::jsonb END) AS j(k, v),
    LATERAL (
        SELECT v -> 'details' AS d
        UNION ALL
        SELECT v WHERE right(k, 8) = '_details'
    ) x
    WHERE jsonb_typeof(v) = 'object'
      AND jsonb_typeof(x.d) = 'object'
      AND jsonb_typeof(x.d -> 'review') = 'object'
      AND x.d -> 'review' ->> 'status' = 'released'
      AND x.d -> 'review' ->> 'released_by' = 'teacher'
)
"""

_BACKFILLS = (
    ("regrade", _IS_REGRADE_RUN),
    (
        "batch",
        f"""
        (r.eval_metadata::jsonb ->> 'evaluation_type') = 'evaluation'
        AND NOT COALESCE({_IS_REGRADE_RUN}, false)
        AND {_RELEASED_BY_TEACHER}
        """,
    ),
)


def _record_exists(bind) -> bool:
    return bind.execute(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": RECORD_TABLE}).scalar()


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    bind.execute(sa.text(_CREATE_RECORD))
    counts = {}
    for origin, run_condition in _BACKFILLS:
        counts[origin] = bind.execute(
            sa.text(
                f"""
                WITH changed AS (
                    UPDATE task_evaluations te
                    SET grading_origin = :origin
                    FROM evaluation_runs r
                    WHERE {_LEGACY_ANSWER_ROW} AND {run_condition}
                    RETURNING te.id
                )
                INSERT INTO {RECORD_TABLE} (task_evaluation_id, grading_origin)
                SELECT id, :origin FROM changed
                ON CONFLICT (task_evaluation_id) DO NOTHING
                """
            ),
            {"origin": origin},
        ).rowcount
    print(
        "187: gave legacy rows of submitted answers their origin: "
        f"regrade={counts['regrade']}, batch={counts['batch']}"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not _record_exists(bind):
        print("187 downgrade: no record, restored rows=0")
        return
    bind.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    restored = bind.execute(
        sa.text(
            f"""
            UPDATE task_evaluations te
            SET grading_origin = NULL
            FROM {RECORD_TABLE} b
            WHERE te.id = b.task_evaluation_id
              AND te.grading_origin = b.grading_origin
            """
        )
    ).rowcount
    bind.execute(sa.text(f"DROP TABLE {RECORD_TABLE}"))
    print(f"187 downgrade: restored rows={restored}")
