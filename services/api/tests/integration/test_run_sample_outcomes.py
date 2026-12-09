"""The run page's summary counts an error row apart from a failed grade.

A row whose judge call was cut off or failed holds no grade. The stored
counters (``eval_metadata.samples_passed/failed``) counted it as failed, so a
run whose judge crashed read "Nicht bestanden 1, Bestehensquote 0,0 %" like a
failed student. ``GET /api/evaluations/run/results/{id}`` now carries
``sample_outcomes`` counted from the rows, with the pass rate over the graded
rows only, and each sample row carries its ``error_type``.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation, User
from project_models import Project, Task

TRUNCATED = (
    "judge response was truncated before the JSON completed (finish_reason=length)"
)


def _uid():
    return str(uuid.uuid4())


async def _seed(db, rows, meta=None):
    """A run with one row per entry of ``rows``: 'ok', 'fail' or 'error'."""
    user = User(
        id=_uid(),
        username=f"so-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Viewer",
        is_superadmin=True,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.flush()
    project = Project(id=_uid(), title="Outcomes", created_by=user.id)
    db.add(project)
    await db.flush()
    task = Task(id=_uid(), project_id=project.id, inner_id=1, data={"text": "Q"})
    db.add(task)
    await db.flush()
    run = EvaluationRun(
        id=_uid(),
        project_id=project.id,
        model_id="unknown",
        evaluation_type_ids=["llm_judge_rubric"],
        metrics={},
        status="completed",
        samples_evaluated=len(rows),
        created_by=user.id,
        eval_metadata={"evaluation_type": "evaluation", **(meta or {})},
    )
    db.add(run)
    await db.flush()
    judge_run = EvaluationJudgeRun(
        id=_uid(),
        evaluation_id=run.id,
        judge_model_id="custom-judge",
        run_index=0,
        status="completed",
    )
    db.add(judge_run)
    await db.flush()
    start = datetime.now(timezone.utc)
    for index, row in enumerate(rows):
        error = row == "error"
        db.add(
            TaskEvaluation(
                id=_uid(),
                evaluation_id=run.id,
                judge_run_id=judge_run.id,
                task_id=task.id,
                field_name=f"cfg|loesung|ref{index}",
                answer_type="long_text",
                ground_truth={},
                prediction={},
                metrics={} if error else {"llm_judge_rubric": 0.5},
                passed=row == "ok",
                error_type="truncated" if error else None,
                error_message=TRUNCATED if error else None,
                created_at=start + timedelta(seconds=index),
            )
        )
    await db.commit()
    return user, run


async def _get(client, user, path):
    app.dependency_overrides[require_user] = lambda: AuthUser(
        id=user.id,
        username=user.username,
        email=user.email,
        name=user.name,
        is_superadmin=True,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    try:
        resp = await client.get(path)
    finally:
        app.dependency_overrides.pop(require_user, None)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.integration
class TestRunSampleOutcomes:
    @pytest.mark.asyncio
    async def test_error_rows_count_apart_from_failed_grades(
        self, async_test_client, async_test_db
    ):
        # The stored counters, as the sub-tasks wrote them: the error row is
        # in samples_failed.
        user, run = await _seed(
            async_test_db,
            ["ok", "fail", "error"],
            meta={"samples_passed": 1, "samples_failed": 2, "pass_rate": 1 / 3},
        )
        body = await _get(
            async_test_client, user, f"/api/evaluations/run/results/{run.id}"
        )
        assert body["sample_outcomes"] == {
            "passed": 1,
            "failed": 1,
            "errored": 1,
            "pass_rate": 0.5,
        }

    @pytest.mark.asyncio
    async def test_only_error_rows_have_no_pass_rate(
        self, async_test_client, async_test_db
    ):
        user, run = await _seed(
            async_test_db,
            ["error"],
            meta={"samples_passed": 0, "samples_failed": 1, "pass_rate": 0},
        )
        body = await _get(
            async_test_client, user, f"/api/evaluations/run/results/{run.id}"
        )
        assert body["sample_outcomes"] == {
            "passed": 0,
            "failed": 0,
            "errored": 1,
            "pass_rate": None,
        }

    @pytest.mark.asyncio
    async def test_a_run_without_rows_reads_its_counters(
        self, async_test_client, async_test_db
    ):
        user, run = await _seed(
            async_test_db,
            [],
            meta={"samples_passed": 0, "samples_failed": 0, "samples_errored": 0},
        )
        body = await _get(
            async_test_client, user, f"/api/evaluations/run/results/{run.id}"
        )
        assert body["sample_outcomes"] == {
            "passed": 0,
            "failed": 0,
            "errored": 0,
            "pass_rate": None,
        }

    @pytest.mark.asyncio
    async def test_rows_of_a_run_without_the_flag_are_shown(
        self, async_test_client, async_test_db
    ):
        """Runs before the cell sub-tasks set ``has_sample_results`` keep it
        false although their rows exist; the run page loads its rows only
        when the flag is true, so it showed "0 of 0" for 1,338 such runs on
        the development data."""
        user, run = await _seed(async_test_db, ["ok", "fail"])
        body = await _get(
            async_test_client, user, f"/api/evaluations/run/results/{run.id}"
        )
        assert body["has_sample_results"] is True

        user, empty = await _seed(async_test_db, [])
        body = await _get(
            async_test_client, user, f"/api/evaluations/run/results/{empty.id}"
        )
        assert body["has_sample_results"] is False

    @pytest.mark.asyncio
    async def test_project_results_progress_counts_error_rows_apart(
        self, async_test_client, async_test_db
    ):
        # The project page's per-run card: the stored counter holds the error
        # row as failed, the progress served shows it as errored.
        user, run = await _seed(
            async_test_db,
            ["ok", "fail", "error"],
            meta={"samples_passed": 1, "samples_failed": 2},
        )
        body = await _get(
            async_test_client,
            user,
            f"/api/evaluations/run/results/project/{run.project_id}",
        )
        (card,) = [e for e in body["evaluations"] if e["evaluation_id"] == run.id]
        assert card["progress"]["samples_passed"] == 1
        assert card["progress"]["samples_failed"] == 1
        assert card["progress"]["samples_errored"] == 1

    @pytest.mark.asyncio
    async def test_sample_rows_carry_their_error_type(
        self, async_test_client, async_test_db
    ):
        user, run = await _seed(async_test_db, ["ok", "error"])
        body = await _get(async_test_client, user, f"/api/evaluations/{run.id}/samples")
        by_type = {item["error_type"]: item for item in body["items"]}
        assert set(by_type) == {None, "truncated"}
        assert by_type["truncated"]["error_message"] == TRUNCATED
