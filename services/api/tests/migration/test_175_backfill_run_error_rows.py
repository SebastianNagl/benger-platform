"""Migration 175: stored runs settled by their error rows, as #759 settles new ones.

The fixture is shaped like the stored runs on production: a batch run whose
only row is a truncated judge answer (completed before #759), a grading on
submit whose only row failed, a batch run with one error row among scored
ones, a run that skipped every cell because everything was graded (no
rows), a cancelled run of error rows, a run already failed, and a run
with no error at all. Every test runs inside the ``test_db`` transaction,
which rolls back.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)
TRUNCATED = (
    "judge response was truncated before the JSON completed "
    "(finish_reason=length); raise metric_parameters.max_tokens for this metric"
)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location(
        "mig_175", os.path.join(VERSIONS, "175_backfill_run_error_rows.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _uid() -> str:
    return str(uuid.uuid4())


class _Fixture:
    def __init__(self, db):
        from models import User
        from project_models import Project, Task

        self.db = db
        self.user = User(
            id=_uid(),
            username=f"mig175-{_uid()[:8]}",
            email=f"mig175-{_uid()[:8]}@example.com",
            name="Mig 175",
            is_superadmin=False,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )
        db.add(self.user)
        db.flush()
        self.project = Project(id=_uid(), title="Exam", created_by=self.user.id)
        db.add(self.project)
        db.flush()
        self.task = Task(
            id=_uid(),
            project_id=self.project.id,
            data={"text": "Sachverhalt"},
            inner_id=1,
            created_by=self.user.id,
        )
        db.add(self.task)
        db.flush()

    def run(
        self,
        run_type="evaluation",
        status="completed",
        meta=None,
        rows=(),
        judge="custom-judge",
    ):
        """A run with one judge run and ``rows`` (each 'ok', 'fail' or an error message)."""
        from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

        run = EvaluationRun(
            id=_uid(),
            project_id=self.project.id,
            model_id="unknown",
            evaluation_type_ids=["llm_judge_rubric"],
            metrics={},
            eval_metadata={"evaluation_type": run_type, **(meta or {})},
            status=status,
            samples_evaluated=len(rows),
            has_sample_results=bool(rows),
            created_by=self.user.id,
        )
        self.db.add(run)
        self.db.flush()
        judge_run = EvaluationJudgeRun(
            id=_uid(),
            evaluation_id=run.id,
            judge_model_id=judge,
            run_index=0,
            status="completed",
        )
        self.db.add(judge_run)
        self.db.flush()
        run.eval_metadata = {
            **run.eval_metadata,
            "judges_by_config": {
                "cfg": [
                    {
                        "judge_model_id": judge,
                        "run_index": 0,
                        "judge_run_id": judge_run.id,
                        "status": "completed",
                        "samples_evaluated": len(rows),
                        "error_message": None,
                    }
                ]
            },
        }
        start = datetime.now(timezone.utc)
        for index, row in enumerate(rows):
            error = row not in ("ok", "fail")
            self.db.add(
                TaskEvaluation(
                    id=_uid(),
                    evaluation_id=run.id,
                    judge_run_id=judge_run.id,
                    task_id=self.task.id,
                    field_name=f"cfg|loesung|ref{index}",
                    answer_type="long_text",
                    ground_truth={},
                    prediction={},
                    metrics={} if error else {"llm_judge_rubric": 0.4},
                    passed=row == "ok",
                    error_message=row if error else None,
                    error_type="truncated" if error else None,
                    created_at=start + timedelta(seconds=index),
                )
            )
        self.db.flush()
        return run, judge_run


def _state(db, run_id):
    from sqlalchemy import text

    row = db.execute(
        text(
            "SELECT status, error_message, eval_metadata::text FROM evaluation_runs WHERE id = :id"
        ),
        {"id": run_id},
    ).one()
    jr = db.execute(
        text(
            "SELECT status, error_message FROM evaluation_judge_runs WHERE evaluation_id = :id"
        ),
        {"id": run_id},
    ).one()
    return (
        row.status,
        row.error_message,
        json.loads(row[2]),
        (jr.status, jr.error_message),
    )


def _upgrade(migration, db):
    with patch.object(migration.op, "get_bind", return_value=db.connection()):
        migration.upgrade()
    db.commit()


@pytest.mark.integration
class TestMigration175:
    def test_revision_chains_after_174(self, migration):
        assert migration.revision == "175_backfill_run_error_rows"
        assert migration.down_revision == "174_admin_real_names"

    def test_stored_runs_settle_like_new_runs(self, test_db, migration, capsys):
        f = _Fixture(test_db)
        only_error, _ = f.run(rows=[TRUNCATED])
        submit_error, _ = f.run(run_type="immediate", rows=["provider error 500"])
        partial, _ = f.run(rows=["ok", "fail", TRUNCATED])
        skipped, _ = f.run(
            meta={"note": "no cells to dispatch (missing-only short-circuit)"}
        )
        cancelled, _ = f.run(status="cancelled", rows=[TRUNCATED])
        already_failed, _ = f.run(status="failed", rows=[TRUNCATED])
        clean, _ = f.run(rows=["ok", "fail"])
        human, _ = f.run(run_type="korrektur_custom", rows=[TRUNCATED])
        test_db.commit()
        untouched = {
            run.id: _state(test_db, run.id)
            for run in (skipped, cancelled, clean, human)
        }

        _upgrade(migration, test_db)

        # Only error rows, before #759: failed with the row's reason, its
        # judge run too, and the count the /runs badge reads.
        status, error, meta, judge = _state(test_db, only_error.id)
        assert status == "failed"
        assert error == f"all judge_runs failed: {TRUNCATED}"
        assert meta["samples_errored"] == 1
        assert meta["any_judge_failed"] is True
        record = meta["backfill_175"]
        assert record["revision"] == "175_backfill_run_error_rows"
        assert (record["status"], record["error_message"]) == ("completed", None)
        assert record["meta"]["samples_errored"] == {"absent": True}
        assert record["meta"]["judges_by_config"]["cfg"][0]["status"] == "completed"
        assert list(record["judge_runs"].values()) == [
            {"status": "completed", "error_message": None}
        ]
        assert judge == ("failed", TRUNCATED)
        assert meta["judges_by_config"]["cfg"][0]["status"] == "failed"
        assert meta["judges_by_config"]["cfg"][0]["error_message"] == TRUNCATED
        assert meta["evaluation_type"] == "evaluation"

        status, error, meta, judge = _state(test_db, submit_error.id)
        assert (status, error) == (
            "failed",
            "all judge_runs failed: provider error 500",
        )
        assert meta["samples_errored"] == 1
        assert judge == ("failed", "provider error 500")

        # Some error rows: the run graded, stays completed, counts them.
        status, error, meta, judge = _state(test_db, partial.id)
        assert (status, error) == ("completed", None)
        assert meta["samples_errored"] == 1
        assert meta["backfill_175"]["status"] == "completed"
        assert meta["backfill_175"]["judge_runs"] == {}
        assert judge == ("completed", None)

        # A run already failed records the count and keeps its own message.
        status, error, meta, judge = _state(test_db, already_failed.id)
        assert (status, error) == ("failed", None)
        assert meta["samples_errored"] == 1

        for run_id, before in untouched.items():
            assert _state(test_db, run_id) == before

        out = capsys.readouterr().out
        assert (
            "175: settled stored runs by their error rows: runs_counted=4, "
            "runs_failed=2, judge_runs_failed=3"
        ) in out

    def test_second_upgrade_changes_nothing(self, test_db, migration, capsys):
        f = _Fixture(test_db)
        only_error, _ = f.run(rows=[TRUNCATED])
        partial, _ = f.run(rows=["ok", TRUNCATED])
        test_db.commit()

        _upgrade(migration, test_db)
        after_first = {r.id: _state(test_db, r.id) for r in (only_error, partial)}
        capsys.readouterr()

        _upgrade(migration, test_db)

        assert {
            r.id: _state(test_db, r.id) for r in (only_error, partial)
        } == after_first
        assert (
            "runs_counted=0, runs_failed=0, judge_runs_failed=0"
            in capsys.readouterr().out
        )

    def test_downgrade_restores_exactly_the_changed_rows(
        self, test_db, migration, capsys
    ):
        f = _Fixture(test_db)
        only_error, _ = f.run(rows=[TRUNCATED])
        submit_error, _ = f.run(run_type="immediate", rows=["provider error 500"])
        partial, _ = f.run(rows=["ok", "fail", TRUNCATED])
        already_failed, _ = f.run(status="failed", rows=[TRUNCATED])
        clean, _ = f.run(rows=["ok", "fail"])
        test_db.commit()
        runs = (only_error, submit_error, partial, already_failed, clean)
        original = {r.id: _state(test_db, r.id) for r in runs}

        _upgrade(migration, test_db)
        upgraded = {r.id: _state(test_db, r.id) for r in runs}
        assert upgraded[only_error.id][0] == "failed"
        capsys.readouterr()

        with patch.object(migration.op, "get_bind", return_value=test_db.connection()):
            migration.downgrade()
        test_db.commit()

        assert {r.id: _state(test_db, r.id) for r in runs} == original
        assert "175 downgrade: restored runs=4, judge_runs=3" in capsys.readouterr().out

        # Upgrade again: the same end state as the first upgrade.
        _upgrade(migration, test_db)
        assert {r.id: _state(test_db, r.id) for r in runs} == upgraded
