"""Per-project leaderboard statistics merge into the live aggregation's numbers.

An explicit project filter on the LLM leaderboard used to aggregate
task_evaluations live, which for the largest projects ran past the API's
statement timeout (503). The hourly recompute now stores mergeable
per-(model, project, period) statistics (`llm_leaderboard_project_stats`,
`llm_leaderboard_project_rollups`), and `read_llm_leaderboard_project_rows`
merges them for any project set. These tests pin that the merged rows equal
what `live_aggregate_leaderboard` computes for the same projects, for one
project and several, every period, both aggregations and the metric variants
(plain numbers, numeric strings, {"value": ...} objects, constant and
single-value buckets, the grade-point lift, noise keys, rows without metrics).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

import aggregate_summaries
from aggregate_summaries import (
    PERIODS,
    live_aggregate_leaderboard,
    read_llm_leaderboard_project_rows,
    recompute_llm_leaderboard_scores,
)
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    Generation,
    LLMLeaderboardProjectRollup,
    LLMLeaderboardProjectStat,
    LLMLeaderboardScore,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import Project, Task

pytestmark = pytest.mark.integration


def _grade(value, points):
    return {
        "value": value,
        "method": "llm_judge_falloesung",
        "details": {"raw_score": value * 100, "grade_points": points},
    }


class _Seeder:
    def __init__(self, db: Session):
        self.db = db
        self.user = User(
            id=str(uuid.uuid4()),
            username=f"llps_{uuid.uuid4().hex[:6]}",
            email=f"llps_{uuid.uuid4().hex[:6]}@example.com",
            name="Project stats user",
            hashed_password="x",
            is_active=True,
            email_verified=True,
        )
        db.add(self.user)
        db.flush()
        self.inner_id = 0

    def project(self) -> Project:
        project = Project(
            id=str(uuid.uuid4()),
            title=f"Project stats {uuid.uuid4().hex[:6]}",
            created_by=self.user.id,
            label_config="<View/>",
        )
        self.db.add(project)
        self.db.flush()
        return project

    def run(self, project, *, age_days=0, status="completed", rows=(), task_project=None):
        """One run of `project` with one TaskEvaluation per (model, metrics)
        in `rows`, each on its own task and generation. `project=None` is a
        legacy run without a project; its tasks live in `task_project`."""
        task_project = task_project or project
        created = datetime.now(timezone.utc) - timedelta(days=age_days)
        er = EvaluationRun(
            id=str(uuid.uuid4()),
            project_id=project.id if project else None,
            model_id="project-stats-run",
            evaluation_type_ids=["accuracy"],
            metrics={},
            eval_metadata={},
            status=status,
            created_by=self.user.id,
            created_at=created,
            completed_at=created + timedelta(minutes=5),
        )
        self.db.add(er)
        self.db.flush()
        jr = EvaluationJudgeRun(
            id=str(uuid.uuid4()),
            evaluation_id=er.id,
            judge_model_id=None,
            run_index=0,
            status="completed",
        )
        self.db.add(jr)
        self.db.flush()
        for model_id, metrics in rows:
            self.inner_id += 1
            task = Task(
                id=str(uuid.uuid4()),
                project_id=task_project.id,
                data={"text": "t"},
                inner_id=self.inner_id,
            )
            self.db.add(task)
            self.db.flush()
            rg = ResponseGeneration(
                id=str(uuid.uuid4()),
                project_id=task_project.id,
                task_id=task.id,
                model_id=model_id,
                status="completed",
                created_by=self.user.id,
            )
            self.db.add(rg)
            self.db.flush()
            gen = Generation(
                id=str(uuid.uuid4()),
                generation_id=rg.id,
                task_id=task.id,
                model_id=model_id,
                run_index=0,
                response_content="answer",
                case_data=json.dumps({}),
                status="completed",
                parse_status="success",
            )
            self.db.add(gen)
            self.db.flush()
            self.db.add(
                TaskEvaluation(
                    id=str(uuid.uuid4()),
                    evaluation_id=er.id,
                    judge_run_id=jr.id,
                    task_id=task.id,
                    generation_id=gen.id,
                    field_name="answer",
                    answer_type="text",
                    ground_truth="x",
                    prediction="y",
                    metrics=metrics,
                    passed=True,
                )
            )
        self.db.flush()
        return er


@pytest.fixture
def projects(test_db: Session):
    """Three projects whose runs span the periods, with every metric shape
    the aggregation coerces."""
    s = _Seeder(test_db)
    p1, p2, p3 = s.project(), s.project(), s.project()
    s.run(
        p1,
        rows=[
            ("ps-alpha", {"accuracy": 0.9, "bleu": "0.25", "accuracy_details": {"x": 1}}),
            ("ps-alpha", {"accuracy": 0.7, "bleu": {"value": 0.5}}),
            ("ps-alpha", {"accuracy": 0.4, "llm_judge_falloesung": _grade(0.6, 9)}),
            ("ps-beta", {"accuracy": 0.5, "llm_judge_falloesung": _grade(0.8, 13)}),
            ("ps-beta", {"accuracy": 0.5, "llm_judge_falloesung": _grade(0.3, 4)}),
        ],
    )
    # Monthly but not weekly.
    s.run(p1, age_days=20, rows=[("ps-alpha", {"accuracy": 0.1, "bleu": 0.75})])
    s.run(
        p2,
        rows=[
            ("ps-alpha", {"accuracy": 0.3}),
            ("ps-beta", {"accuracy": 0.8, "bleu": 0.1}),
            ("ps-gamma", {"bleu": 1.0}),
            # Counted as an evaluated sample, contributes no metric value.
            ("ps-gamma", None),
        ],
    )
    # Overall only.
    s.run(p3, age_days=40, rows=[("ps-beta", {"accuracy": 0.2}), ("ps-beta", {"accuracy": 0.6})])
    # A legacy run without a project: only the unfiltered merge counts it.
    s.run(None, task_project=p3, rows=[("ps-alpha", {"accuracy": 0.25})])
    # Never counted: the run did not complete.
    s.run(p2, status="failed", rows=[("ps-alpha", {"accuracy": 0.0})])
    test_db.commit()
    recompute_llm_leaderboard_scores(test_db)
    return {"p1": p1.id, "p2": p2.id, "p3": p3.id}


_COUNTERS = ("samples_evaluated", "evaluation_count", "generation_count", "last_evaluated_at")


def _by_cell(rows):
    return {(r["model_id"], r["metric"]): r for r in rows}


def _assert_rows_equal(merged, live):
    merged_cells, live_cells = _by_cell(merged), _by_cell(live)
    assert set(merged_cells) == set(live_cells)
    for cell, expected in live_cells.items():
        got = merged_cells[cell]
        assert got["score"] == expected["score"], cell
        for bound in ("ci_lower", "ci_upper"):
            if expected[bound] is None:
                assert got[bound] is None, (cell, bound)
            else:
                assert got[bound] == pytest.approx(expected[bound], rel=1e-12, abs=1e-12), (
                    cell,
                    bound,
                )
        for counter in _COUNTERS:
            assert got[counter] == expected[counter], (cell, counter)


class TestMergedRowsEqualLiveAggregation:
    @pytest.mark.parametrize("aggregation", ["average", "sum"])
    @pytest.mark.parametrize("period", PERIODS)
    @pytest.mark.parametrize(
        "selection",
        [["p1"], ["p2"], ["p3"], ["p1", "p2"], ["p1", "p2", "p3"]],
        ids=lambda sel: "+".join(sel),
    )
    def test_project_set(self, test_db, projects, selection, period, aggregation):
        project_ids = [projects[key] for key in selection]
        merged, computed_at = read_llm_leaderboard_project_rows(
            test_db, project_ids, period, aggregation=aggregation
        )
        live = live_aggregate_leaderboard(
            test_db, project_ids, period, None, aggregation=aggregation
        )
        _assert_rows_equal(merged, live)
        assert (computed_at is not None) == bool(merged)

    @pytest.mark.parametrize("aggregation", ["average", "sum"])
    @pytest.mark.parametrize("period", PERIODS)
    def test_every_project(self, test_db, projects, period, aggregation):
        """`project_ids=None` merges every project and the runs without one,
        like the unfiltered live aggregation."""
        merged, _ = read_llm_leaderboard_project_rows(
            test_db, None, period, aggregation=aggregation
        )
        live = live_aggregate_leaderboard(
            test_db, None, period, None, aggregation=aggregation
        )
        _assert_rows_equal(merged, live)

    def test_one_model(self, test_db, projects):
        project_ids = [projects["p1"], projects["p2"]]
        merged, _ = read_llm_leaderboard_project_rows(
            test_db, project_ids, "overall", model_id="ps-beta"
        )
        live = [
            r
            for r in live_aggregate_leaderboard(test_db, project_ids, "overall", None)
            if r["model_id"] == "ps-beta"
        ]
        assert merged
        _assert_rows_equal(merged, live)

    def test_hand_computed_merge(self, test_db, projects):
        """Pin the numbers, not only the equality: accuracy of ps-alpha over
        p1 and p2 is the mean of 0.9, 0.7, 0.4, 0.1 and 0.3."""
        merged, _ = read_llm_leaderboard_project_rows(
            test_db, [projects["p1"], projects["p2"]], "overall"
        )
        cells = _by_cell(merged)
        alpha = cells[("ps-alpha", "accuracy")]
        assert alpha["score"] == pytest.approx(0.48)
        assert alpha["samples_evaluated"] == 5
        assert alpha["evaluation_count"] == 3
        assert alpha["generation_count"] == 5
        # Grade points lifted from details: (9) for alpha, (13 + 4) / 2 for beta.
        assert cells[("ps-alpha", "llm_judge_falloesung_grade_points")]["score"] == 9
        assert cells[("ps-beta", "llm_judge_falloesung_grade_points")]["score"] == 8.5
        # Noise keys are never stored.
        assert ("ps-alpha", "accuracy_details") not in cells
        # A constant bucket has a zero-width interval, not float noise.
        beta_p1, _ = read_llm_leaderboard_project_rows(test_db, [projects["p1"]], "overall")
        beta_acc = _by_cell(beta_p1)[("ps-beta", "accuracy")]
        assert beta_acc["ci_lower"] == beta_acc["ci_upper"] == 0.5

    def test_empty_project_list_reads_nothing(self, test_db, projects):
        assert read_llm_leaderboard_project_rows(test_db, [], "overall") == ([], None)

    def test_project_without_statistics_is_empty(self, test_db, projects):
        assert read_llm_leaderboard_project_rows(
            test_db, [str(uuid.uuid4())], "overall"
        ) == ([], None)


class TestProjectsEvaluatedAfterTheRecompute:
    """A project with no statistics yet used to be left out of a filter that
    also named a covered project. It is now scanned live and pooled in."""

    def test_uncovered_project_is_pooled_with_covered_ones(self, test_db, projects):
        s = _Seeder(test_db)
        p4 = s.project()
        s.run(
            p4,
            rows=[
                ("ps-alpha", {"accuracy": 0.6, "bleu": 0.2}),
                ("ps-delta", {"accuracy": 1.0}),
            ],
        )
        test_db.commit()
        for selection in (
            [p4.id],
            [projects["p1"], p4.id],
            [projects["p1"], projects["p2"], p4.id],
        ):
            for period in PERIODS:
                merged, computed_at = read_llm_leaderboard_project_rows(
                    test_db, selection, period
                )
                live = live_aggregate_leaderboard(test_db, selection, period, None)
                _assert_rows_equal(merged, live)
                # Only a part served from the snapshot carries its time (p1
                # has runs in every period).
                assert (computed_at is None) == (selection == [p4.id]), (
                    selection,
                    period,
                )

        # Hand-computed: accuracy of ps-alpha over p1 (0.9, 0.7, 0.4, 0.1)
        # and p4 (0.6) is 2.7 / 5; ps-delta exists only in p4.
        merged, _ = read_llm_leaderboard_project_rows(
            test_db, [projects["p1"], p4.id], "overall"
        )
        cells = _by_cell(merged)
        assert cells[("ps-alpha", "accuracy")]["score"] == pytest.approx(0.54)
        assert cells[("ps-alpha", "accuracy")]["samples_evaluated"] == 5
        assert cells[("ps-alpha", "accuracy")]["evaluation_count"] == 3
        assert cells[("ps-delta", "accuracy")]["score"] == 1.0

    def test_uncovered_project_for_one_model(self, test_db, projects):
        s = _Seeder(test_db)
        p4 = s.project()
        s.run(p4, rows=[("ps-beta", {"accuracy": 0.9}), ("ps-alpha", {"accuracy": 0.0})])
        test_db.commit()
        project_ids = [projects["p1"], p4.id]
        merged, _ = read_llm_leaderboard_project_rows(
            test_db, project_ids, "overall", model_id="ps-beta"
        )
        live = [
            r
            for r in live_aggregate_leaderboard(test_db, project_ids, "overall", None)
            if r["model_id"] == "ps-beta"
        ]
        _assert_rows_equal(merged, live)
        # ps-beta: 0.5 and 0.5 in p1, 0.9 in p4; scores carry 4 decimals.
        assert _by_cell(merged)[("ps-beta", "accuracy")]["score"] == 0.6333

    def test_covered_project_serves_the_snapshot(self, test_db, projects):
        """A covered project's new runs wait for the next hourly recompute,
        like the unfiltered leaderboard: the filter serves the numbers of the
        last recompute, not a live scan."""
        selection = [projects["p1"]]
        at_recompute = live_aggregate_leaderboard(test_db, selection, "overall", None)
        _Seeder(test_db).run(
            test_db.get(Project, projects["p1"]), rows=[("ps-alpha", {"accuracy": 0.0})]
        )
        test_db.commit()
        merged, computed_at = read_llm_leaderboard_project_rows(
            test_db, selection, "overall"
        )
        _assert_rows_equal(merged, at_recompute)
        assert computed_at is not None


class TestRecomputeReplacesRows:
    def test_rows_of_a_deleted_run_disappear(self, test_db, projects):
        """The per-project tables are rebuilt as a whole: once p3's only run
        is gone, p3 has no statistics left."""
        test_db.query(EvaluationRun).filter(
            EvaluationRun.project_id == projects["p3"]
        ).delete(synchronize_session=False)
        test_db.commit()
        recompute_llm_leaderboard_scores(test_db)
        for model in (LLMLeaderboardProjectStat, LLMLeaderboardProjectRollup):
            assert (
                test_db.query(model).filter(model.project_id == projects["p3"]).count()
                == 0
            )

    def test_rebuild_is_idempotent(self, test_db, projects):
        before, _ = read_llm_leaderboard_project_rows(test_db, None, "overall")
        recompute_llm_leaderboard_scores(test_db)
        after, _ = read_llm_leaderboard_project_rows(test_db, None, "overall")
        # The confidence bounds come from a float aggregation whose summation
        # order the database may change between two runs (seen: a last-digit
        # difference in ci_upper), so they are compared to 1e-12 as everywhere
        # in this module; everything else must be exactly the same.
        inexact = {"computed_at", "ci_lower", "ci_upper"}
        strip = lambda rows: sorted(  # noqa: E731
            ({k: v for k, v in r.items() if k not in inexact} for r in rows),
            key=lambda r: (r["model_id"], r["metric"]),
        )
        assert strip(before) == strip(after)
        _assert_rows_equal(after, before)

    def test_snapshot_rows_no_longer_produced_are_deleted(self, test_db, projects):
        """A model whose runs left the weekly window used to keep its weekly
        snapshot row forever; the recompute now drops rows it did not
        rewrite."""
        stale = LLMLeaderboardScore(
            id=str(uuid.uuid4()),
            model_id="ps-retired",
            project_scope_key="all",
            period="weekly",
            metric="accuracy",
            score=0.5,
            computed_at=datetime.now(timezone.utc) - timedelta(days=8),
        )
        test_db.add(stale)
        test_db.commit()
        recompute_llm_leaderboard_scores(test_db)
        assert (
            test_db.query(LLMLeaderboardScore)
            .filter(LLMLeaderboardScore.model_id == "ps-retired")
            .count()
            == 0
        )
        # The rows the recompute did produce stay.
        assert (
            test_db.query(LLMLeaderboardScore)
            .filter(
                LLMLeaderboardScore.model_id == "ps-alpha",
                LLMLeaderboardScore.project_scope_key == "all",
                LLMLeaderboardScore.period == "weekly",
            )
            .count()
            > 0
        )

    def test_scope_without_runs_loses_its_stale_rows(self, test_db, projects, monkeypatch):
        """A (scope, period) without any completed run used to be skipped and
        kept its old snapshot rows forever; it now ends up empty. The scopes
        that have runs come out of the recompute unchanged."""
        # A 'tum' scope whose only org has no projects has no runs at all.
        monkeypatch.setattr(aggregate_summaries, "_TUM_SCOPE_ORG_IDS", (str(uuid.uuid4()),))

        def snapshot(scope):
            return sorted(
                (r.model_id, r.period, r.metric, r.score, r.samples_evaluated)
                for r in test_db.query(LLMLeaderboardScore).filter(
                    LLMLeaderboardScore.project_scope_key == scope
                )
            )

        recompute_llm_leaderboard_scores(test_db)
        all_before = snapshot("all")
        assert all_before
        for period in PERIODS:
            test_db.add(
                LLMLeaderboardScore(
                    id=str(uuid.uuid4()),
                    model_id="ps-alpha",
                    project_scope_key="tum",
                    period=period,
                    metric="accuracy",
                    score=0.5,
                    computed_at=datetime.now(timezone.utc) - timedelta(hours=2),
                )
            )
        test_db.commit()
        recompute_llm_leaderboard_scores(test_db)
        assert snapshot("tum") == []
        assert snapshot("all") == all_before
