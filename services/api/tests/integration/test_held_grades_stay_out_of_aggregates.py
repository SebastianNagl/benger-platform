"""A grade of a participant's answer that waits for its release stays out of
the aggregate views a participant can read.

A held Korrektur grade (``korrektur_custom`` on the human run, with
``details.review = {"status": "draft", "reason": "held"}``) must not reach
the project statistics (``POST /statistics``, open to annotators of a
non-exam project and to anyone on a public one), the metric distribution of
a run, or the series of a report snapshot (shown to project members and, once
public, to anyone). Released grades and grades without a review stay in.
"""

from datetime import datetime, timezone

import pytest

from models import TaskEvaluation
from report_snapshot import build_report_snapshot
from tests.integration.test_statistics_sheet_labels import (
    _annotation,
    _as_user,
    _judge_run,
    _project,
    _run,
    _seed_user,
    _task,
    _uid,
)

BASE = "/api/evaluations"
HELD = 0.99
VISIBLE = (0.2, 0.4, 0.6)


async def _held_project(db, admin):
    """Four answers graded by a person: three visible grades (one released
    by a teacher, two never held) and one held grade of 0.99."""
    project = await _project(db, admin)
    project.evaluation_config = {"evaluation_configs": [
        {"id": "cfg-human", "metric": "korrektur_custom", "enabled": True},
    ]}
    human_run = await _run(db, project, admin.id, model_id="human")
    judge_run = await _judge_run(db, human_run)
    reviews = [None, None, {"status": "released"}, {"status": "draft", "reason": "held"}]
    values = [*VISIBLE, HELD]
    for i, (value, review) in enumerate(zip(values, reviews)):
        task = await _task(db, project, admin.id, i + 1)
        ann = await _annotation(db, project, task, admin)
        details = {"review": review} if review else {}
        db.add(TaskEvaluation(
            id=_uid(), evaluation_id=human_run.id, judge_run_id=judge_run.id,
            task_id=task.id, annotation_id=ann.id, field_name="cfg-human|a|b",
            evaluation_config_id="cfg-human", answer_type="text",
            ground_truth={"value": "ref"}, prediction={"value": "hyp"},
            metrics={"korrektur_custom": {"value": value, "details": details}},
            passed=True, created_at=datetime.now(timezone.utc),
        ))
    await db.flush()
    await db.commit()
    return project, human_run


@pytest.mark.integration
class TestHeldGradesStayOutOfAggregates:
    @pytest.mark.asyncio
    async def test_statistics_leave_the_held_grade_out(self, async_test_client, async_test_db):
        admin = await _seed_user(async_test_db)
        project, _ = await _held_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{project.id}/statistics",
                json={"metrics": ["korrektur_custom"], "aggregation": "sample", "methods": ["ci"]},
            )
        assert resp.status_code == 200, resp.text
        values = sorted(s["value"] for s in resp.json()["raw_scores"])
        assert values == pytest.approx(sorted(VISIBLE))

    @pytest.mark.asyncio
    async def test_distribution_leaves_the_held_grade_out(self, async_test_client, async_test_db):
        admin = await _seed_user(async_test_db)
        _, human_run = await _held_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.get(
                f"{BASE}/{human_run.id}/metrics/korrektur_custom/distribution"
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["max"] == pytest.approx(max(VISIBLE))
        assert body["mean"] == pytest.approx(sum(VISIBLE) / len(VISIBLE))
        assert body["min"] == pytest.approx(min(VISIBLE))


    @pytest.mark.asyncio
    async def test_distribution_histogram_counts_the_maximum(self, async_test_client, async_test_db):
        """0.2 + 10 * 0.04 is 0.6000000000000001 in floats: the last bucket
        must still count the maximum 0.6."""
        admin = await _seed_user(async_test_db)
        _, human_run = await _held_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.get(
                f"{BASE}/{human_run.id}/metrics/korrektur_custom/distribution"
            )
        assert resp.status_code == 200, resp.text
        assert list(resp.json()["histogram"].values())[-1] == 1

    @pytest.mark.asyncio
    async def test_report_snapshot_leaves_the_held_grade_out(self, async_test_db):
        admin = await _seed_user(async_test_db)
        project, _ = await _held_project(async_test_db, admin)

        snap = await async_test_db.run_sync(lambda s: build_report_snapshot(s, project.id))

        human = [s for s in snap["series"] if s["config_id"] == "cfg-human"]
        assert len(human) == 1
        stats = human[0]["metrics"]["korrektur_custom"]
        assert stats["n"] == len(VISIBLE)
        assert stats["max"] / stats["min"] == pytest.approx(max(VISIBLE) / min(VISIBLE))
