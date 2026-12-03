"""Stored evaluation runs settled by their error rows, as new runs are

Platform #759 made the worker settle a run from its rows: a row with an
error (``error_type`` or ``error_message`` set: a judge answer cut off at
its budget, a failed call, an ``ungradeable`` pair) does not count as
graded. A judge run with only such rows ends failed with the first row's
reason, a run whose judge runs all ended so is failed (``all judge_runs
failed: <reasons>``), and every settled run records how many of its rows
are error rows in ``eval_metadata.samples_errored`` (the error badge on
/runs). Runs that finished before #759 still show "completed" with no
badge, also when they graded nothing.

For every batch run (``evaluation``) and grading on submit (``immediate``)
that ended ``completed`` or ``failed`` and has an error row, this
migration applies the same rule to the stored rows:

- ``eval_metadata.samples_errored`` = its error rows;
- each judge run whose rows are all error rows becomes ``failed`` with the
  first row's message (also in ``eval_metadata.judges_by_config``);
- a ``completed`` run whose rows are all error rows becomes ``failed``
  with the message of #759 and ``eval_metadata.any_judge_failed`` true.

Every run it changes keeps what it had in ``eval_metadata.backfill_175``:
its status, error message, ``samples_errored``, ``any_judge_failed`` and
``judges_by_config`` entries, and the status and error message of each
judge run it failed (judge runs have no metadata of their own). The
downgrade restores exactly those runs and judge runs from that record and
removes it, so upgrade, downgrade and upgrade again end where one upgrade
does.

Left as they are: runs with no rows at all (a run that skipped every cell
because everything was already graded is ``completed`` under #759 too),
cancelled, running or paused runs, and the human-graded run types.

Idempotent: a run already settled this way (count recorded, status and
judge runs matching) is skipped, so a second upgrade changes nothing and
the first record stays. Both directions print how many runs and judge
runs they changed.

Revision ID: 175_backfill_run_error_rows
Revises: 174_admin_real_names
Create Date: 2026-12-03
"""

import copy
import json

import sqlalchemy as sa

from alembic import op

revision = "175_backfill_run_error_rows"
down_revision = "174_admin_real_names"
branch_labels = None
depends_on = None

#: Run types the worker settles from their rows (#759).
RUN_TYPES = ("evaluation", "immediate")
#: Terminal statuses a run is settled from; cancelled runs stay cancelled.
SETTLED_STATUSES = ("completed", "failed")

_ERROR_ROW = "(te.error_type IS NOT NULL OR te.error_message IS NOT NULL)"

#: ``eval_metadata`` key of what a run had before this migration changed it.
RECORD_KEY = "backfill_175"
#: Marks a metadata key the run did not have, so the downgrade removes it.
ABSENT = {"absent": True}
_RESTORED_META_KEYS = ("samples_errored", "any_judge_failed", "judges_by_config")


def _all_failed_message(reasons) -> str:
    """``tasks._all_failed_message``: the first two distinct reasons."""
    distinct = []
    for reason in reasons:
        reason = (reason or "").strip()
        if reason and reason not in distinct:
            distinct.append(reason)
    if not distinct:
        return "all judge_runs failed"
    return ("all judge_runs failed: " + "; ".join(distinct[:2]))[:1000]


def _candidates(bind):
    """Settled runs of the worker's types with at least one error row."""
    return bind.execute(
        sa.text(
            f"""
            SELECT r.id, r.status, r.error_message, r.eval_metadata::text AS meta,
                   count(te.id) AS total,
                   count(te.id) FILTER (WHERE {_ERROR_ROW}) AS errored
            FROM evaluation_runs r
            JOIN task_evaluations te ON te.evaluation_id = r.id
            WHERE r.status IN :statuses
              AND (r.eval_metadata::jsonb ->> 'evaluation_type') IN :types
            GROUP BY r.id, r.status, r.error_message, r.eval_metadata::text
            HAVING count(te.id) FILTER (WHERE {_ERROR_ROW}) > 0
            ORDER BY r.id
            """
        ).bindparams(
            sa.bindparam("statuses", expanding=True),
            sa.bindparam("types", expanding=True),
        ),
        {"statuses": list(SETTLED_STATUSES), "types": list(RUN_TYPES)},
    ).all()


def _judge_runs(bind, run_id):
    """The run's judge runs with their row counts and first error message."""
    return bind.execute(
        sa.text(
            f"""
            SELECT jr.id, jr.status, jr.error_message,
                   count(te.id) AS total,
                   count(te.id) FILTER (WHERE NOT {_ERROR_ROW}) AS graded,
                   (SELECT te2.error_message FROM task_evaluations te2
                     WHERE te2.judge_run_id = jr.id
                     ORDER BY te2.created_at, te2.id LIMIT 1) AS first_reason
            FROM evaluation_judge_runs jr
            LEFT JOIN task_evaluations te ON te.judge_run_id = jr.id
            WHERE jr.evaluation_id = :run_id
            GROUP BY jr.id, jr.status, jr.error_message, jr.run_index, jr.judge_model_id
            ORDER BY jr.run_index, jr.judge_model_id, jr.id
            """
        ),
        {"run_id": run_id},
    ).all()


def _first_row_reasons(bind, run_id):
    """Error messages of a run's rows, oldest first (a run without judge runs)."""
    return [
        row[0]
        for row in bind.execute(
            sa.text(
                """
                SELECT error_message FROM task_evaluations
                WHERE evaluation_id = :run_id AND error_message IS NOT NULL
                ORDER BY created_at, id LIMIT 2
                """
            ),
            {"run_id": run_id},
        ).all()
    ]


def _patch_judges_by_config(meta, settled):
    """``judges_by_config`` entries of the judge runs settled to failed."""
    by_config = meta.get("judges_by_config")
    if not isinstance(by_config, dict):
        return
    for entries in by_config.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("judge_run_id") in settled:
                entry["status"] = "failed"
                entry["error_message"] = settled[entry["judge_run_id"]]


def upgrade() -> None:
    bind = op.get_bind()
    runs_counted = runs_failed = judge_runs_failed = 0
    for run in _candidates(bind):
        meta = json.loads(run.meta) if run.meta else {}
        if not isinstance(meta, dict):
            meta = {}
        all_errors = run.errored == run.total
        changed = False
        before = {
            "status": run.status,
            "error_message": run.error_message,
            "meta": {
                key: copy.deepcopy(meta[key]) if key in meta else ABSENT
                for key in _RESTORED_META_KEYS
            },
            "judge_runs": {},
        }

        if meta.get("samples_errored") != run.errored:
            meta["samples_errored"] = int(run.errored)
            runs_counted += 1
            changed = True

        # Judge runs whose rows are all error rows end failed with the first
        # row's reason (tasks._finalize_judge_runs_by_rows).
        settled = {}
        judge_runs = _judge_runs(bind, run.id)
        for jr in judge_runs:
            if jr.total > 0 and jr.graded == 0 and jr.status != "failed":
                bind.execute(
                    sa.text(
                        "UPDATE evaluation_judge_runs SET status = 'failed', "
                        "error_message = :reason WHERE id = :id"
                    ),
                    {"id": jr.id, "reason": jr.first_reason},
                )
                settled[jr.id] = jr.first_reason
                before["judge_runs"][jr.id] = {
                    "status": jr.status,
                    "error_message": jr.error_message,
                }
                judge_runs_failed += 1
        if settled:
            _patch_judges_by_config(meta, settled)
            changed = True

        status, error_message = run.status, None
        if all_errors and run.status == "completed":
            reasons = [
                settled.get(jr.id, jr.first_reason if jr.total else jr.error_message)
                for jr in judge_runs
            ] or _first_row_reasons(bind, run.id)
            status = "failed"
            error_message = _all_failed_message(reasons)
            meta["any_judge_failed"] = True
            runs_failed += 1
            changed = True

        if not changed:
            continue
        # A rerun keeps the first record: it holds the state before 175.
        meta.setdefault(RECORD_KEY, {"revision": revision, **before})
        params = {"id": run.id, "meta": json.dumps(meta), "status": status}
        if error_message is None:
            bind.execute(
                sa.text(
                    "UPDATE evaluation_runs SET eval_metadata = CAST(:meta AS json), "
                    "status = :status WHERE id = :id"
                ),
                params,
            )
        else:
            bind.execute(
                sa.text(
                    "UPDATE evaluation_runs SET eval_metadata = CAST(:meta AS json), "
                    "status = :status, error_message = :error WHERE id = :id"
                ),
                {**params, "error": error_message},
            )

    print(
        f"175: settled stored runs by their error rows: runs_counted={runs_counted}, "
        f"runs_failed={runs_failed}, judge_runs_failed={judge_runs_failed}"
    )


def downgrade() -> None:
    """Restore every run and judge run this migration changed from the run's
    ``backfill_175`` record, and remove the record."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, eval_metadata::text AS meta FROM evaluation_runs "
            "WHERE (eval_metadata::jsonb) ? :key ORDER BY id"
        ),
        {"key": RECORD_KEY},
    ).all()
    runs_restored = judge_runs_restored = 0
    for row in rows:
        meta = json.loads(row.meta)
        record = meta.pop(RECORD_KEY, None)
        if not isinstance(record, dict):
            continue
        for key, value in (record.get("meta") or {}).items():
            if value == ABSENT:
                meta.pop(key, None)
            else:
                meta[key] = value
        for jr_id, jr in (record.get("judge_runs") or {}).items():
            judge_runs_restored += bind.execute(
                sa.text(
                    "UPDATE evaluation_judge_runs SET status = :status, "
                    "error_message = :error WHERE id = :id AND evaluation_id = :run_id"
                ),
                {
                    "id": jr_id,
                    "run_id": row.id,
                    "status": jr.get("status"),
                    "error": jr.get("error_message"),
                },
            ).rowcount
        bind.execute(
            sa.text(
                "UPDATE evaluation_runs SET status = :status, error_message = :error, "
                "eval_metadata = CAST(:meta AS json) WHERE id = :id"
            ),
            {
                "id": row.id,
                "status": record.get("status"),
                "error": record.get("error_message"),
                "meta": json.dumps(meta),
            },
        )
        runs_restored += 1
    print(
        f"175 downgrade: restored runs={runs_restored}, "
        f"judge_runs={judge_runs_restored}"
    )
