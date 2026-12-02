"""Tests for the precomputed aggregate-summary write + read paths.

The Celery task `recompute_aggregates` populates two summary tables that
back /api/leaderboards/llm-models and /api/dashboard/stats. These tests
seed a small fixture, run the recompute, and verify both the persisted
rows and the read helpers return the correct shape.

Migration 051 introduced the tables; aggregate_summaries.py owns the SQL.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    Generation,
    LLMLeaderboardScore,
    LLMModel,
    Organization,
    ProjectSummary,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import Annotation, Project, Task
from aggregate_summaries import (
    aggregate_model_project_rows,
    live_aggregate_leaderboard,
    read_dashboard_sum,
    read_llm_leaderboard,
    read_llm_model_aggregate,
    read_project_summary,
    recompute_llm_leaderboard_scores,
    recompute_project_summaries,
)


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def seeded(test_db: Session):
    """One public project, two tasks, two model generations, one EvaluationRun
    with two TaskEvaluation rows scoring two distinct metrics. Returns the
    objects the tests need to reference by id.
    """
    user = User(
        id=str(uuid.uuid4()),
        username=f"agg_test_{uuid.uuid4().hex[:6]}",
        email=f"agg_{uuid.uuid4().hex[:6]}@example.com",
        name="Aggregate Test User",
        hashed_password="x",
        is_active=True,
        is_superadmin=False,
        email_verified=True,
    )
    test_db.add(user)

    # The shared leaderboard read (read_llm_leaderboard) filters to models
    # present in llm_models as is_official OR is_public – the BYOM visibility
    # gate added in the leaderboard-leak fix. The models this fixture
    # benchmarks must therefore exist as official catalog rows, or the pivoted
    # read reports zero models. Seed them idempotently so the test does not
    # depend on ambient catalog seeding (init_complete.py does not seed the
    # llm_models catalog; only the running API's startup does).
    for _model_id in ("gpt-4o", "claude-sonnet-4-6"):
        _model = test_db.get(LLMModel, _model_id)
        if _model is None:
            test_db.add(
                LLMModel(
                    id=_model_id,
                    name=_model_id,
                    provider="OpenAI",
                    model_type="chat",
                    capabilities=["text_generation"],
                    is_official=True,
                    is_private=False,
                    is_public=False,
                )
            )
        else:
            _model.is_official = True
            _model.is_private = False
            _model.is_public = False

    project = Project(
        id=str(uuid.uuid4()),
        title="Aggregate test project",
        description="for test_aggregate_summaries",
        created_by=user.id,
        label_config="<View/>",
        is_public=True,
        # ck_projects_public_role_required_when_public — must be set
        # alongside is_public=True.
        public_role="ANNOTATOR",
    )
    test_db.add(project)
    test_db.flush()

    tasks = []
    for i in range(2):
        t = Task(
            id=str(uuid.uuid4()),
            project_id=project.id,
            data={"text": f"task {i}"},
            inner_id=i + 1,
            is_labeled=(i == 0),  # one task is "labeled"
        )
        test_db.add(t)
        tasks.append(t)
    # The generation jobs below reference the tasks (migration 140), and the
    # flush orders tables only along relationship()s.
    test_db.flush()

    # One annotation on the first task so annotations_count > 0.
    ann = Annotation(
        id=str(uuid.uuid4()),
        task_id=tasks[0].id,
        project_id=project.id,
        completed_by=user.id,
        result=[{"value": "x"}],  # non-empty
        was_cancelled=False,
    )
    test_db.add(ann)

    # Two generations with two distinct model IDs. Each Generation gets
    # its own parent ResponseGeneration so the
    # `uq_generations_parent_run_index` (generation_id, run_index) constraint
    # holds — two children of the same parent at run_index=0 would collide.
    rg_a = ResponseGeneration(
        id=str(uuid.uuid4()),
        project_id=project.id,
        task_id=tasks[0].id,
        model_id="gpt-4o",
        status="completed",
        created_by=user.id,
    )
    rg_b = ResponseGeneration(
        id=str(uuid.uuid4()),
        project_id=project.id,
        task_id=tasks[1].id,
        model_id="claude-sonnet-4-6",
        status="completed",
        created_by=user.id,
    )
    test_db.add_all([rg_a, rg_b])
    test_db.flush()

    gen_a = Generation(
        id=str(uuid.uuid4()),
        generation_id=rg_a.id,
        task_id=tasks[0].id,
        model_id="gpt-4o",
        run_index=0,
        response_content="resp-a",
        case_data=json.dumps({}),
        status="completed",
        parse_status="success",
    )
    gen_b = Generation(
        id=str(uuid.uuid4()),
        generation_id=rg_b.id,
        task_id=tasks[1].id,
        model_id="claude-sonnet-4-6",
        run_index=0,
        response_content="resp-b",
        case_data=json.dumps({}),
        status="completed",
        parse_status="success",
    )
    test_db.add_all([gen_a, gen_b])
    test_db.flush()

    er = EvaluationRun(
        id=str(uuid.uuid4()),
        project_id=project.id,
        model_id="gpt-4o",
        evaluation_type_ids=["accuracy"],
        metrics={"accuracy": 0.83},
        eval_metadata={},
        status="completed",
        samples_evaluated=2,
        created_by=user.id,
        created_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
    )
    test_db.add(er)
    test_db.flush()

    jr = EvaluationJudgeRun(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_model_id=None,
        run_index=0,
        status="completed",
    )
    test_db.add(jr)
    test_db.flush()

    # TaskEvaluation rows: one per generation, with two real metrics + one
    # noise metric (`_details`) that must NOT show up in the precomputed
    # aggregates.
    te_a = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_run_id=jr.id,
        task_id=tasks[0].id,
        generation_id=gen_a.id,
        field_name="accuracy:pred:gt",
        answer_type="text",
        ground_truth="x",
        prediction="x",
        metrics={"accuracy": 0.9, "accuracy_details": {"raw": "x"}},
        passed=True,
    )
    te_b = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_run_id=jr.id,
        task_id=tasks[1].id,
        generation_id=gen_b.id,
        field_name="accuracy:pred:gt",
        answer_type="text",
        ground_truth="y",
        prediction="z",
        metrics={"accuracy": 0.6, "accuracy_details": {"raw": "y"}},
        passed=False,
    )
    test_db.add_all([te_a, te_b])
    test_db.commit()

    return {
        "user": user,
        "project": project,
        "tasks": tasks,
        "evaluation_run": er,
        "task_evaluations": [te_a, te_b],
        "generations": [gen_a, gen_b],
    }


# ---------------------------------------------------------------------------
# project_summaries
# ---------------------------------------------------------------------------

class TestProjectSummaries:
    def test_recompute_writes_row_per_period(self, test_db, seeded):
        upserts = recompute_project_summaries(test_db)
        assert upserts >= 3  # at least the 3 periods for our one project

        row = read_project_summary(test_db, seeded["project"].id, period="overall")
        assert row is not None
        assert row.total_tasks == 2
        assert row.labeled_tasks == 1
        assert row.annotations_count == 1
        # Both generations parsed successfully → counted.
        assert row.generations_count == 2
        # `accuracy_details` is noise — only one real (subject, metric) pair
        # per evaluated generation: 2 evaluations × 1 real metric = 2.
        assert row.evaluation_pairs_count == 2
        # available_models is the JSONB list of distinct generation model ids.
        assert set(row.available_models) == {"gpt-4o", "claude-sonnet-4-6"}

    def _judge_row(self, test_db, seeded, *, metrics, config_id, field_name, new_judge_run=False):
        """Add a judged row on the fixture's human annotation."""
        er = seeded["evaluation_run"]
        ann = test_db.query(Annotation).filter(
            Annotation.project_id == seeded["project"].id
        ).one()
        if new_judge_run:
            jr = EvaluationJudgeRun(
                id=str(uuid.uuid4()),
                evaluation_id=er.id,
                judge_model_id=None,
                run_index=test_db.query(EvaluationJudgeRun)
                .filter(EvaluationJudgeRun.evaluation_id == er.id)
                .count(),
                status="completed",
            )
            test_db.add(jr)
            test_db.flush()
            judge_run_id = jr.id
        else:
            judge_run_id = seeded["task_evaluations"][0].judge_run_id
        te = TaskEvaluation(
            id=str(uuid.uuid4()),
            evaluation_id=er.id,
            judge_run_id=judge_run_id,
            task_id=ann.task_id,
            annotation_id=ann.id,
            field_name=field_name,
            answer_type="text",
            ground_truth=None,
            prediction=None,
            metrics=metrics,
            passed=True,
            evaluation_config_id=config_id,
        )
        test_db.add(te)
        test_db.commit()
        return te

    @staticmethod
    def _judge_metrics(base, value, grade_points):
        # The exact key set a judge row carries in prod: the nested blob plus
        # the flat Notenpunkte / passed / raw_score companions.
        return {
            base: {
                "value": value,
                "method": base,
                "details": {"grade_points": grade_points, "passed": True},
                "error": None,
            },
            f"{base}_grade_points": float(grade_points),
            f"{base}_passed": 1.0,
            "raw_score": value,
        }

    @pytest.mark.parametrize("base", ["llm_judge_rubric", "llm_judge_falloesung"])
    def test_notenpunkte_twin_is_not_a_second_evaluation(self, test_db, seeded, base):
        # One judged annotation is ONE evaluation. The registered
        # `<base>_grade_points` twin used to count as a second one, so a
        # project with 24 judged annotations + 1 Korrektur showed 49.
        self._judge_row(
            test_db,
            seeded,
            metrics=self._judge_metrics(base, 0.655, 11),
            config_id="judge-a",
            field_name="loesung",
        )
        recompute_project_summaries(test_db)
        row = read_project_summary(test_db, seeded["project"].id, period="overall")
        assert row.evaluation_pairs_count == 2 + 1  # fixture's 2 + the judged annotation

    def test_two_judge_configs_on_one_answer_count_twice(self, test_db, seeded):
        # Same metric, two configs (e.g. a gpt-5-mini and a gpt-5.4-mini
        # judge): the student gets two grades, so that is two evaluations.
        # A metric without a Notenpunkte twin, so the +2 can only come from
        # the config id being part of the key.
        for config_id in ("judge-a", "judge-b"):
            self._judge_row(
                test_db,
                seeded,
                metrics={
                    "llm_judge_custom": {"value": 0.5, "details": {}, "error": None},
                    "raw_score": 0.5,
                },
                config_id=config_id,
                field_name=f"loesung|{config_id}",
            )
        recompute_project_summaries(test_db)
        row = read_project_summary(test_db, seeded["project"].id, period="overall")
        assert row.evaluation_pairs_count == 2 + 2

    def test_rerun_of_one_config_still_counts_once(self, test_db, seeded):
        # A second judge run of the SAME config re-grades the same cell; the
        # tile reports coverage, not job count.
        for _ in range(2):
            self._judge_row(
                test_db,
                seeded,
                metrics=self._judge_metrics("llm_judge_rubric", 0.5, 9),
                config_id="judge-a",
                field_name="loesung",
                new_judge_run=True,
            )
        recompute_project_summaries(test_db)
        row = read_project_summary(test_db, seeded["project"].id, period="overall")
        assert row.evaluation_pairs_count == 2 + 1

    def test_recompute_is_idempotent(self, test_db, seeded):
        upserts_a = recompute_project_summaries(test_db)
        upserts_b = recompute_project_summaries(test_db)
        # Same number of (project, period) tuples → same number of upserts.
        assert upserts_a == upserts_b
        # And the row count stays bounded.
        count = test_db.query(ProjectSummary).filter(
            ProjectSummary.project_id == seeded["project"].id
        ).count()
        assert count == 3  # exactly one row per period

    def test_read_dashboard_sum_aggregates_across_projects(self, test_db, seeded):
        recompute_project_summaries(test_db)
        # Single-project filter list
        sums = read_dashboard_sum(
            test_db, accessible_project_ids=[seeded["project"].id], period="overall"
        )
        assert sums["project_count"] == 1
        assert sums["total_tasks"] == 2
        assert sums["labeled_tasks"] == 1
        assert sums["annotations_count"] == 1
        assert sums["generations_count"] == 2
        assert sums["evaluation_pairs_count"] == 2

    def test_read_dashboard_sum_returns_zeros_for_empty_scope(self, test_db):
        # No projects in scope at all
        sums = read_dashboard_sum(test_db, accessible_project_ids=[], period="overall")
        assert sums["project_count"] == 0
        assert sums["total_tasks"] == 0
        assert sums["evaluation_pairs_count"] == 0


# ---------------------------------------------------------------------------
# llm_leaderboard_scores
# ---------------------------------------------------------------------------

class TestLLMLeaderboardScores:
    def test_recompute_writes_rows_per_model_metric(self, test_db, seeded):
        upserts = recompute_llm_leaderboard_scores(test_db)
        assert upserts > 0

        # One specific-metric row per (model, metric) for each scope/period.
        # PR #116 removed the synthetic cross-metric 'average' row — pooling
        # values from incompatible scales (0–1, 0–18, 0–100) into one mean
        # rendered as "1400%". The picker no longer offers it and the
        # precompute no longer emits it.
        rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.model_id == "gpt-4o",
            LLMLeaderboardScore.project_scope_key == "public",
            LLMLeaderboardScore.period == "overall",
        ).all()
        metrics_present = {r.metric for r in rows}
        assert "accuracy" in metrics_present
        assert "average" not in metrics_present
        # Noise key must NOT make it into the precomputed rows.
        assert "accuracy_details" not in metrics_present

    def test_score_is_mean_of_raw_metric_values(self, test_db, seeded):
        recompute_llm_leaderboard_scores(test_db)
        row = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.model_id == "gpt-4o",
            LLMLeaderboardScore.project_scope_key == "public",
            LLMLeaderboardScore.period == "overall",
            LLMLeaderboardScore.metric == "accuracy",
        ).one()
        # Two TaskEvaluation rows for accuracy: 0.9 and 0.6 → mean 0.75
        # ...but only gen_a maps to gpt-4o; gen_b is claude-sonnet-4-6. So
        # gpt-4o's "accuracy" row reflects gen_a only: mean = 0.9.
        assert row.score == pytest.approx(0.9, abs=1e-3)
        # samples_evaluated reflects the COUNT of TaskEvaluation rows for
        # this model — 1 (gen_a only).
        assert row.samples_evaluated == 1
        assert row.generation_count == 1

    def test_read_llm_leaderboard_returns_pivoted_entries(self, test_db, seeded):
        recompute_llm_leaderboard_scores(test_db)
        # gpt-4o is the only model with evals; sort by a real metric (PR #116
        # removed the synthetic 'average' that previously was the default sort).
        entries, total_models, available_metrics, computed_at = read_llm_leaderboard(
            test_db,
            project_scope_key="public",
            period="overall",
            sort_metric="accuracy",
            limit=10,
            offset=0,
        )
        assert total_models >= 1
        # gpt-4o should appear (with eval data) and (potentially) claude too.
        model_ids = [e["model_id"] for e in entries]
        assert "gpt-4o" in model_ids
        gpt_entry = next(e for e in entries if e["model_id"] == "gpt-4o")
        assert "accuracy" in gpt_entry["metrics"]
        # 'metrics' dict on each entry should NOT include the 'average' synthetic key.
        assert "average" not in gpt_entry["metrics"]
        assert computed_at is not None

    def test_live_fallback_for_unusual_filter(self, test_db, seeded):
        # No precompute yet; live aggregation should still return data.
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded["project"].id],
            period="overall",
            evaluation_types=None,
        )
        # At least one row per (model, metric) combination present.
        model_metric_pairs = {(r["model_id"], r["metric"]) for r in rows}
        assert ("gpt-4o", "accuracy") in model_metric_pairs
        # PR #116: the synthetic cross-metric 'average' row is no longer
        # emitted — pooling values from incompatible scales (0–1, 0–18,
        # 0–100) into one mean produced dimensionally meaningless numbers
        # that rendered as "1400%". The metric picker no longer offers it.
        assert not any(r["metric"] == "average" for r in rows)


# ---------------------------------------------------------------------------
# Period filter
# ---------------------------------------------------------------------------

class TestPeriodFilter:
    def test_weekly_period_excludes_old_evaluations(self, test_db, seeded):
        # Backdate the EvaluationRun outside the weekly window
        er = seeded["evaluation_run"]
        er.created_at = datetime.now(timezone.utc) - timedelta(days=30)
        er.completed_at = er.created_at
        test_db.commit()

        recompute_llm_leaderboard_scores(test_db)

        weekly_rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.model_id == "gpt-4o",
            LLMLeaderboardScore.period == "weekly",
        ).all()
        # No rows in the weekly window for this model/metric — the run is
        # too old.
        assert weekly_rows == []

        overall_rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.model_id == "gpt-4o",
            LLMLeaderboardScore.period == "overall",
        ).all()
        # 'overall' has no cutoff → row still present.
        assert overall_rows != []


# ---------------------------------------------------------------------------
# Per-model details
# ---------------------------------------------------------------------------

class TestReadLLMModelAggregate:
    def test_returns_per_metric_dict_for_known_model(self, test_db, seeded):
        recompute_llm_leaderboard_scores(test_db)
        agg = read_llm_model_aggregate(
            test_db, model_id="gpt-4o", project_scope_key="public", period="overall"
        )
        assert "accuracy" in agg["metrics"]
        assert agg["metrics"]["accuracy"]["mean"] == pytest.approx(0.9, abs=1e-3)
        assert agg["evaluation_count"] >= 1
        assert agg["samples_evaluated"] >= 1
        assert agg["computed_at"] is not None

    def test_returns_empty_for_unknown_model(self, test_db, seeded):
        recompute_llm_leaderboard_scores(test_db)
        agg = read_llm_model_aggregate(
            test_db,
            model_id="does-not-exist",
            project_scope_key="public",
            period="overall",
        )
        assert agg["metrics"] == {}
        assert agg["evaluation_count"] == 0


# ---------------------------------------------------------------------------
# Falllösung grade-points lift
# ---------------------------------------------------------------------------

@pytest.fixture
def seeded_falloesung(test_db: Session):
    """Two task_evaluations carrying the canonical Falllösung metric shape:
    `metrics.llm_judge_falloesung = {value, details: {raw_score, grade_points}}`.

    Grade points live INSIDE `details`, not as a sibling top-level key. The
    aggregator must lift them out via the dedicated UNION ALL branch so the
    leaderboard's default column (`llm_judge_falloesung_grade_points`) has
    rows to render.
    """
    user = User(
        id=str(uuid.uuid4()),
        username=f"fal_{uuid.uuid4().hex[:6]}",
        email=f"fal_{uuid.uuid4().hex[:6]}@example.com",
        name="Falloesung Test User",
        hashed_password="x",
        is_active=True,
        is_superadmin=False,
        email_verified=True,
    )
    test_db.add(user)

    project = Project(
        id=str(uuid.uuid4()),
        title="Falloesung lift test",
        description="for test_aggregate_summaries",
        created_by=user.id,
        label_config="<View/>",
        is_public=True,
        public_role="ANNOTATOR",
    )
    test_db.add(project)
    test_db.flush()

    task = Task(
        id=str(uuid.uuid4()),
        project_id=project.id,
        data={"text": "fal task"},
        inner_id=1,
        is_labeled=True,
    )
    test_db.add(task)
    test_db.flush()

    rg = ResponseGeneration(
        id=str(uuid.uuid4()),
        project_id=project.id,
        task_id=task.id,
        model_id="gpt-4o",
        status="completed",
        created_by=user.id,
    )
    test_db.add(rg)
    test_db.flush()

    gen_high = Generation(
        id=str(uuid.uuid4()),
        generation_id=rg.id,
        task_id=task.id,
        model_id="gpt-4o",
        run_index=0,
        response_content="answer A",
        case_data=json.dumps({}),
        status="completed",
        parse_status="success",
    )
    gen_low = Generation(
        id=str(uuid.uuid4()),
        generation_id=rg.id,
        task_id=task.id,
        model_id="gpt-4o",
        run_index=1,
        response_content="answer B",
        case_data=json.dumps({}),
        status="completed",
        parse_status="success",
    )
    # Third generation for the grade-points-missing row. It must NOT share
    # gen_high: uq_task_evaluations_cell (049) keys on (evaluation_id,
    # judge_run_id, generation_id, annotation_id, field_name, created_by),
    # and te_missing would otherwise be an exact cell duplicate of te_high.
    gen_missing = Generation(
        id=str(uuid.uuid4()),
        generation_id=rg.id,
        task_id=task.id,
        model_id="gpt-4o",
        run_index=2,
        response_content="answer C",
        case_data=json.dumps({}),
        status="completed",
        parse_status="success",
    )
    test_db.add_all([gen_high, gen_low, gen_missing])
    test_db.flush()

    er = EvaluationRun(
        id=str(uuid.uuid4()),
        project_id=project.id,
        model_id="gpt-4o",
        evaluation_type_ids=["llm_judge_falloesung"],
        metrics={},
        eval_metadata={},
        status="completed",
        samples_evaluated=2,
        created_by=user.id,
        created_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
    )
    test_db.add(er)
    test_db.flush()

    jr = EvaluationJudgeRun(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_model_id=None,
        run_index=0,
        status="completed",
    )
    test_db.add(jr)
    test_db.flush()

    # Raw_score 80 → grade_points 14 (per FALLOESUNG_GRADE_TABLE).
    # Raw_score 40 → grade_points 4.
    # Mean grade_points = 9.0.
    te_high = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_run_id=jr.id,
        task_id=task.id,
        generation_id=gen_high.id,
        field_name="llm_judge_falloesung",
        answer_type="text",
        ground_truth=None,
        prediction=None,
        metrics={
            "llm_judge_falloesung": {
                "value": 0.8,
                "method": "llm_judge_falloesung",
                "details": {
                    "raw_score": 80.0,
                    "grade_points": 14,
                    "passed": True,
                },
                "error": None,
            }
        },
        passed=True,
    )
    te_low = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_run_id=jr.id,
        task_id=task.id,
        generation_id=gen_low.id,
        field_name="llm_judge_falloesung",
        answer_type="text",
        ground_truth=None,
        prediction=None,
        metrics={
            "llm_judge_falloesung": {
                "value": 0.4,
                "method": "llm_judge_falloesung",
                "details": {
                    "raw_score": 40.0,
                    "grade_points": 4,
                    "passed": False,
                },
                "error": None,
            }
        },
        passed=False,
    )
    # A third row missing grade_points — must NOT emit the synthetic metric.
    te_missing = TaskEvaluation(
        id=str(uuid.uuid4()),
        evaluation_id=er.id,
        judge_run_id=jr.id,
        task_id=task.id,
        generation_id=gen_missing.id,
        field_name="llm_judge_falloesung",
        answer_type="text",
        ground_truth=None,
        prediction=None,
        metrics={
            "llm_judge_falloesung": {
                "value": None,
                "details": {"error": "parse failed"},
                "error": "parse failed",
            }
        },
        passed=False,
    )
    test_db.add_all([te_high, te_low, te_missing])
    test_db.commit()

    return {"project": project, "evaluation_run": er}


class TestFalloesungGradePointsLift:
    def test_synthetic_metric_emitted_per_row(self, test_db, seeded_falloesung):
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded_falloesung["project"].id],
            period="overall",
            evaluation_types=None,
        )
        metric_keys = {(r["model_id"], r["metric"]) for r in rows}
        assert ("gpt-4o", "llm_judge_falloesung") in metric_keys
        assert ("gpt-4o", "llm_judge_falloesung_grade_points") in metric_keys

    def test_synthetic_metric_score_is_mean_of_per_row_grade_points(
        self, test_db, seeded_falloesung
    ):
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded_falloesung["project"].id],
            period="overall",
            evaluation_types=None,
        )
        gp_row = next(
            r for r in rows
            if r["model_id"] == "gpt-4o"
            and r["metric"] == "llm_judge_falloesung_grade_points"
        )
        # Mean of grade_points 14 and 4 (the parse-failed row contributes nothing).
        assert gp_row["score"] == pytest.approx(9.0, abs=1e-3)

    def test_precomputed_path_includes_grade_points(self, test_db, seeded_falloesung):
        recompute_llm_leaderboard_scores(test_db)
        gp_rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.model_id == "gpt-4o",
            LLMLeaderboardScore.metric == "llm_judge_falloesung_grade_points",
        ).all()
        # At least one row per (scope, period) combo that the recompute writes.
        assert gp_rows
        # The grade_points scale is 0..18, so the mean is well above 1.
        assert all(r.score != None and r.score > 1 for r in gp_rows)  # noqa: E711


    def _rows(self, test_db, seeded_falloesung):
        return (
            test_db.query(TaskEvaluation)
            .filter(TaskEvaluation.evaluation_id == seeded_falloesung["evaluation_run"].id)
            .all()
        )

    def test_row_with_flat_and_nested_notenpunkte_counts_once(
        self, test_db, seeded_falloesung
    ):
        # Newer writers store the flat `<base>_grade_points` key next to the
        # nested `details.grade_points`. jsonb_each already emits the flat
        # key, so the lift must skip that row: emitting it twice skewed the
        # mean towards such rows and doubled them in `sum`.
        high = next(
            te for te in self._rows(test_db, seeded_falloesung)
            if (te.metrics["llm_judge_falloesung"].get("details") or {}).get("grade_points") == 14
        )
        high.metrics = {**high.metrics, "llm_judge_falloesung_grade_points": 14.0}
        test_db.commit()

        def _gp(aggregation):
            rows = live_aggregate_leaderboard(
                test_db,
                project_ids=[seeded_falloesung["project"].id],
                period="overall",
                evaluation_types=None,
                aggregation=aggregation,
            )
            return next(
                r for r in rows
                if r["model_id"] == "gpt-4o"
                and r["metric"] == "llm_judge_falloesung_grade_points"
            )["score"]

        # 14 (flat, counted once) and 4 (nested, lifted). Double counting the
        # flat row gave mean 10.67 and sum 32.
        assert _gp("average") == pytest.approx(9.0, abs=1e-3)
        assert _gp("sum") == pytest.approx(18.0, abs=1e-3)

    def test_rubric_judge_notenpunkte_are_lifted_too(self, test_db, seeded_falloesung):
        # The Bewertungsbogen judge nests grade_points the same way; its
        # registered twin must reach the leaderboard from nested-only rows.
        low = next(
            te for te in self._rows(test_db, seeded_falloesung)
            if (te.metrics["llm_judge_falloesung"].get("details") or {}).get("grade_points") == 4
        )
        low.metrics = {
            "llm_judge_rubric": {
                "value": 0.45,
                "method": "llm_judge_rubric",
                "details": {"grade_points": 7, "passed": True},
                "error": None,
            }
        }
        test_db.commit()

        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded_falloesung["project"].id],
            period="overall",
            evaluation_types=None,
        )
        scores = {r["metric"]: r["score"] for r in rows if r["model_id"] == "gpt-4o"}
        assert scores["llm_judge_rubric_grade_points"] == pytest.approx(7.0, abs=1e-3)
        assert scores["llm_judge_falloesung_grade_points"] == pytest.approx(14.0, abs=1e-3)


# ---------------------------------------------------------------------------
# Sum aggregation + per-row evaluation_types filter (PR #116)
# ---------------------------------------------------------------------------

class TestSumAggregation:
    def test_sum_returns_total_not_mean(self, test_db, seeded_falloesung):
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded_falloesung["project"].id],
            period="overall",
            evaluation_types=None,
            aggregation="sum",
        )
        gp_row = next(
            r for r in rows
            if r["model_id"] == "gpt-4o"
            and r["metric"] == "llm_judge_falloesung_grade_points"
        )
        # Seed has two non-error grade_points values: 14 + 4 = 18 total.
        assert gp_row["score"] == pytest.approx(18.0, abs=1e-3)
        # CI doesn't apply to a sum; the aggregator clears the bounds so
        # the frontend can hide the CI for the row.
        assert gp_row["ci_lower"] is None
        assert gp_row["ci_upper"] is None

    def test_average_default_unchanged(self, test_db, seeded_falloesung):
        # Sanity: not passing `aggregation` defaults to 'average' and
        # produces the same mean as the existing test fixture asserts.
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded_falloesung["project"].id],
            period="overall",
            evaluation_types=None,
        )
        gp_row = next(
            r for r in rows
            if r["model_id"] == "gpt-4o"
            and r["metric"] == "llm_judge_falloesung_grade_points"
        )
        assert gp_row["score"] == pytest.approx(9.0, abs=1e-3)
        # CI is populated under mean aggregation.
        assert gp_row["ci_lower"] is not None
        assert gp_row["ci_upper"] is not None


class TestEvaluationTypesPerRowFilter:
    def test_eval_types_filters_metric_keys_per_row(self, test_db, seeded):
        # The 'seeded' fixture writes both 'accuracy' and 'accuracy_details'
        # (noise, already filtered) into each TaskEvaluation's metrics dict.
        # Asking for evaluation_types=['accuracy'] should yield rows whose
        # metric key is exactly 'accuracy', not some other metric from the
        # same run that happens to be present in the JSON.
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded["project"].id],
            period="overall",
            evaluation_types=["accuracy"],
        )
        metric_keys = {r["metric"] for r in rows}
        assert metric_keys == {"accuracy"}, (
            f"expected only 'accuracy' rows, got {metric_keys}"
        )

    def test_eval_types_with_unknown_returns_no_rows(self, test_db, seeded):
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded["project"].id],
            period="overall",
            evaluation_types=["this_metric_does_not_exist"],
        )
        # The run-level pre-filter already excludes runs that didn't declare
        # this type, so live aggregation returns nothing. The per-row filter
        # adds defence in depth for runs whose declaration drifted from
        # actual produced metrics.
        assert rows == []

    def test_eval_types_none_returns_all_metric_keys(self, test_db, seeded):
        # Without an eval_types filter the aggregator emits every metric
        # key produced by the runs (the old behaviour).
        rows = live_aggregate_leaderboard(
            test_db,
            project_ids=[seeded["project"].id],
            period="overall",
            evaluation_types=None,
        )
        metric_keys = {r["metric"] for r in rows}
        # At minimum 'accuracy' must be in there; the noise key
        # 'accuracy_details' must NOT be (it's filtered by metric_filters).
        assert "accuracy" in metric_keys
        assert "accuracy_details" not in metric_keys


# ---------------------------------------------------------------------------
# Read-path threshold filter
# ---------------------------------------------------------------------------

class TestReadLLMLeaderboardThreshold:
    def test_min_generation_count_drops_low_sample_models(self, test_db, seeded):
        # The 'seeded' fixture wires gpt-4o with one task_evaluation
        # (samples_evaluated=1, generation_count=1). With a threshold of
        # 50 the model must drop out entirely.
        recompute_llm_leaderboard_scores(test_db)
        entries, total, _, _ = read_llm_leaderboard(
            test_db,
            project_scope_key="public",
            period="overall",
            sort_metric="accuracy",
            limit=10,
            offset=0,
            min_generation_count=50,
        )
        assert total == 0
        assert entries == []

    def test_min_threshold_zero_is_no_op(self, test_db, seeded):
        # Sanity: threshold=0 matches the pre-PR behaviour (every model
        # surfaces). Guards against accidentally filtering on 0.
        recompute_llm_leaderboard_scores(test_db)
        _, total_no_filter, _, _ = read_llm_leaderboard(
            test_db,
            project_scope_key="public",
            period="overall",
            sort_metric="accuracy",
            limit=10,
            offset=0,
        )
        _, total_zero, _, _ = read_llm_leaderboard(
            test_db,
            project_scope_key="public",
            period="overall",
            sort_metric="accuracy",
            limit=10,
            offset=0,
            min_generation_count=0,
            min_samples_evaluated=0,
        )
        assert total_no_filter == total_zero


# ---------------------------------------------------------------------------
# TUM precomputed scope
# ---------------------------------------------------------------------------

class TestTumScope:
    @pytest.fixture(autouse=True)
    def _prod_allowlist(self, monkeypatch):
        # The Docker test stack sets LLM_LEADERBOARD_ALLOWLISTED_ORG_IDS empty
        # (gate lifted); these tests are about the gated scope itself.
        import aggregate_summaries

        monkeypatch.setattr(
            aggregate_summaries,
            "_TUM_SCOPE_ORG_IDS",
            (aggregate_summaries.LLM_LEADERBOARD_ALLOWLIST_DEFAULT,),
        )

    def test_lifted_gate_tum_scope_covers_every_completed_run(
        self, test_db, seeded, monkeypatch
    ):
        # Empty allowlist = gate lifted: the API then queries every project,
        # so the `tum` snapshot must cover every run too. It used to stay
        # empty (an org join against no ids), forcing the API into a live
        # scan of the whole database.
        import aggregate_summaries

        monkeypatch.setattr(aggregate_summaries, "_TUM_SCOPE_ORG_IDS", ())
        recompute_llm_leaderboard_scores(test_db)
        tum = {
            (r.model_id, r.period, r.metric)
            for r in test_db.query(LLMLeaderboardScore).filter(
                LLMLeaderboardScore.project_scope_key == "tum"
            )
        }
        every = {
            (r.model_id, r.period, r.metric)
            for r in test_db.query(LLMLeaderboardScore).filter(
                LLMLeaderboardScore.project_scope_key == "all"
            )
        }
        assert every, "seed must produce rows under the 'all' scope"
        assert tum == every

    def test_allowlist_env_parsing(self):
        from aggregate_summaries import parse_org_id_list

        assert parse_org_id_list("") == ()
        assert parse_org_id_list(" a , b ,, ") == ("a", "b")

    def test_recompute_emits_tum_scope_rows_when_project_assigned(
        self, test_db, seeded
    ):
        # Assign the seeded public project to the TUM allowlist org so the
        # 'tum' scope picks it up. Uses the actual allowlist constant so
        # the test fails loudly if the org id changes.
        from aggregate_summaries import _TUM_SCOPE_ORG_IDS
        from project_models import ProjectOrganization

        tum_org_id = _TUM_SCOPE_ORG_IDS[0]
        # Seed the org if a fresh fixture is missing it. The scope logic keys
        # on the org ID allowlist, not the slug — and the seeded test DB
        # (init_complete.py) already contains an org with slug 'tum' under a
        # DIFFERENT id, so inserting slug='tum' here trips
        # ix_organizations_slug. Use a unique slug; only the id matters.
        if not test_db.get(Organization, tum_org_id):
            test_db.add(
                Organization(
                    id=tum_org_id,
                    name="TUM scope test org",
                    display_name="TUM scope test org",
                    slug=f"tum-scope-{uuid.uuid4().hex[:8]}",
                    is_active=True,
                )
            )
        test_db.add(
            ProjectOrganization(
                id=str(uuid.uuid4()),
                project_id=seeded["project"].id,
                organization_id=tum_org_id,
                assigned_by=seeded["user"].id,
            )
        )
        test_db.commit()

        recompute_llm_leaderboard_scores(test_db)
        tum_rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.project_scope_key == "tum",
        ).all()
        assert tum_rows, "scope='tum' rows must be emitted for TUM-assigned projects"
        # And the same model that surfaces under 'public' (seeded) shows
        # up under 'tum' too — the scope just narrows the project set.
        assert any(r.model_id == "gpt-4o" for r in tum_rows)

    def test_non_tum_project_not_emitted_under_tum_scope(self, test_db, seeded):
        # Without a project_organizations row pointing at TUM, the seeded
        # project must NOT contribute to the 'tum' scope. Guards against
        # a SQL bug where the JOIN degenerates into a cross product.
        recompute_llm_leaderboard_scores(test_db)
        tum_rows = test_db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.project_scope_key == "tum",
        ).all()
        assert tum_rows == []


# ---------------------------------------------------------------------------
# aggregate_model_project_rows — one model across projects
# ---------------------------------------------------------------------------


class TestAggregateModelProjectRows:
    """Per-(project, metric) rollup for ONE model, used by the model detail
    view (`GET /leaderboards/llm-models/{id}/projects`)."""

    def test_single_project_metrics_and_counts(self, test_db, seeded):
        er = seeded["evaluation_run"]
        project = seeded["project"]

        out = aggregate_model_project_rows(test_db, "gpt-4o", [er.id])

        assert list(out) == [project.id]
        row = out[project.id]
        # Only the real metric key survives the noise filter.
        assert list(row["metrics"]) == ["accuracy"]
        acc = row["metrics"]["accuracy"]
        assert acc["mean"] == pytest.approx(0.9)
        assert acc["n"] == 1
        # One sample: no confidence interval.
        assert acc["ci_lower"] is None and acc["ci_upper"] is None
        assert row["evaluation_count"] == 1
        assert row["generation_count"] == 1
        assert row["samples_evaluated"] == 1
        assert row["last_evaluated_at"] is not None

    def test_other_model_gets_its_own_scores(self, test_db, seeded):
        er = seeded["evaluation_run"]
        out = aggregate_model_project_rows(test_db, "claude-sonnet-4-6", [er.id])
        acc = out[seeded["project"].id]["metrics"]["accuracy"]
        assert acc["mean"] == pytest.approx(0.6)

    def test_unknown_model_and_empty_run_ids_are_empty(self, test_db, seeded):
        er = seeded["evaluation_run"]
        assert aggregate_model_project_rows(test_db, "no-such-model", [er.id]) == {}
        assert aggregate_model_project_rows(test_db, "gpt-4o", []) == {}

    def test_two_projects_bucket_separately_with_ci(self, test_db, seeded):
        """A second project with two scored samples for the same model gets
        its own bucket (own mean, n=2 → CI present) next to the first."""
        user = seeded["user"]
        p2 = Project(
            id=str(uuid.uuid4()),
            title="Second project",
            created_by=user.id,
            label_config="<View/>",
            is_public=True,
            public_role="ANNOTATOR",
        )
        test_db.add(p2)
        test_db.flush()
        rg = ResponseGeneration(
            id=str(uuid.uuid4()),
            project_id=p2.id,
            model_id="gpt-4o",
            status="completed",
            created_by=user.id,
        )
        test_db.add(rg)
        test_db.flush()
        er2 = EvaluationRun(
            id=str(uuid.uuid4()),
            project_id=p2.id,
            model_id="gpt-4o",
            evaluation_type_ids=["accuracy"],
            metrics={},
            eval_metadata={},
            status="completed",
            samples_evaluated=2,
            created_by=user.id,
            created_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
        )
        test_db.add(er2)
        test_db.flush()
        jr = EvaluationJudgeRun(
            id=str(uuid.uuid4()),
            evaluation_id=er2.id,
            judge_model_id=None,
            run_index=0,
            status="completed",
        )
        test_db.add(jr)
        test_db.flush()
        for i, score in enumerate((0.2, 0.4)):
            task = Task(
                id=str(uuid.uuid4()),
                project_id=p2.id,
                data={"text": f"p2 task {i}"},
                inner_id=i + 1,
            )
            test_db.add(task)
            test_db.flush()
            gen = Generation(
                id=str(uuid.uuid4()),
                generation_id=rg.id,
                task_id=task.id,
                model_id="gpt-4o",
                run_index=i,
                response_content="r",
                case_data=json.dumps({}),
                status="completed",
                parse_status="success",
            )
            test_db.add(gen)
            test_db.flush()
            test_db.add(
                TaskEvaluation(
                    id=str(uuid.uuid4()),
                    evaluation_id=er2.id,
                    judge_run_id=jr.id,
                    task_id=task.id,
                    generation_id=gen.id,
                    field_name="answer",
                    answer_type="choices",
                    ground_truth={"value": "x"},
                    prediction={"value": "x"},
                    metrics={"accuracy": score},
                    passed=True,
                )
            )
        test_db.flush()

        out = aggregate_model_project_rows(
            test_db, "gpt-4o", [seeded["evaluation_run"].id, er2.id]
        )

        assert set(out) == {seeded["project"].id, p2.id}
        assert out[seeded["project"].id]["metrics"]["accuracy"]["mean"] == pytest.approx(0.9)
        acc2 = out[p2.id]["metrics"]["accuracy"]
        assert acc2["mean"] == pytest.approx(0.3)
        assert acc2["n"] == 2
        assert acc2["ci_lower"] is not None and acc2["ci_lower"] < 0.3
        assert acc2["ci_upper"] is not None and acc2["ci_upper"] > 0.3
        assert out[p2.id]["samples_evaluated"] == 2
        assert out[p2.id]["generation_count"] == 2

    def test_grade_points_lifted_once(self, test_db, seeded_falloesung):
        er = seeded_falloesung["evaluation_run"]
        project = seeded_falloesung["project"]

        out = aggregate_model_project_rows(test_db, "gpt-4o", [er.id])

        metrics = out[project.id]["metrics"]
        assert "llm_judge_falloesung" in metrics
        assert "llm_judge_falloesung_grade_points" in metrics
        gp = metrics["llm_judge_falloesung_grade_points"]
        # Lifted from details.grade_points: as many rows as carry it, each
        # counted once (the flat-key rows are skipped by the lift branch).
        assert gp["n"] <= metrics["llm_judge_falloesung"]["n"]
        assert gp["n"] >= 1
