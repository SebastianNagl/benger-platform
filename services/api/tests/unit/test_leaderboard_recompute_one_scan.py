"""The hourly leaderboard recompute scans the slim mirror twice, with the same numbers.

`recompute_llm_leaderboard_scores` used to scan task_evaluations once per
(scope, period) for the leaderboard and once per period for the per-project
statistics, each time for the metric values (de-TOASTing every metrics blob)
and again for the counters: 24 scans an hour with the `tum` scope. It now
coerces every value once and counts it into each (period, scope) and
(period, project) group of its run, in one stats scan and one counter scan,
both of the narrow mirror `task_evaluation_metric_keys` (`metrics_lite` and
the `detail_grade_points` of migration 194).

These tests pin both halves of that change:

* the cost: no statement of a recompute reads task_evaluations, and exactly
  two read the mirror;
* the numbers: every row the recompute writes equals what the direct scan
  of that group's run set (`_aggregate_leaderboard_rows` for a scope,
  `_project_cells` for the projects) computes, for every scope and period,
  on runs that exercise every rule of the run sets (public, deleted, TUM
  projects in one or two allowlisted orgs, runs without a project, failed
  runs, the period windows) and of the values (strings, objects, the
  grade-point lift, noise and excluded keys, non-finite and boolean values,
  rows without metrics, constant and single-value buckets, a generation
  evaluated by several runs and by runs of different projects). The direct
  scans read task_evaluations, so the equality also pins that the mirror
  gives the same values as the metrics blob.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

import aggregate_summaries
from aggregate_summaries import (
    PERIODS,
    _aggregate_leaderboard_rows,
    _eval_run_ids_for_scope,
    _period_cutoff,
    _project_cells,
    recompute_llm_leaderboard_scores,
)
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    Generation,
    LLMLeaderboardProjectRollup,
    LLMLeaderboardProjectStat,
    LLMLeaderboardScore,
    Organization,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import Project, ProjectOrganization, Task

pytestmark = pytest.mark.integration

_COUNTERS = ("samples_evaluated", "evaluation_count", "generation_count", "last_evaluated_at")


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
            username=f"lros_{uuid.uuid4().hex[:6]}",
            email=f"lros_{uuid.uuid4().hex[:6]}@example.com",
            name="Recompute scan user",
            hashed_password="x",
            is_active=True,
            email_verified=True,
        )
        db.add(self.user)
        db.flush()
        self.inner_id = 0

    def org(self) -> Organization:
        org = Organization(
            id=str(uuid.uuid4()),
            name=f"Recompute org {uuid.uuid4().hex[:6]}",
            display_name="Recompute org",
            slug=f"recompute-{uuid.uuid4().hex[:8]}",
            is_active=True,
        )
        self.db.add(org)
        self.db.flush()
        return org

    def project(self, *, public=False, deleted=False, orgs=()) -> Project:
        project = Project(
            id=str(uuid.uuid4()),
            title=f"Recompute scan {uuid.uuid4().hex[:6]}",
            created_by=self.user.id,
            label_config="<View/>",
            is_public=public,
            public_role="ANNOTATOR" if public else None,
            deleted_at=datetime.now(timezone.utc) if deleted else None,
        )
        self.db.add(project)
        self.db.flush()
        for org in orgs:
            self.db.add(
                ProjectOrganization(
                    id=str(uuid.uuid4()),
                    project_id=project.id,
                    organization_id=org.id,
                    assigned_by=self.user.id,
                )
            )
        self.db.flush()
        return project

    def generation(self, project: Project, model_id: str) -> Generation:
        self.inner_id += 1
        task = Task(
            id=str(uuid.uuid4()),
            project_id=project.id,
            data={"text": "t"},
            inner_id=self.inner_id,
        )
        self.db.add(task)
        self.db.flush()
        rg = ResponseGeneration(
            id=str(uuid.uuid4()),
            project_id=project.id,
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
        return gen

    def run(self, project, *, age_days=0.0, status="completed", rows=(), task_project=None):
        """One run of `project` (None: a legacy run without a project, its
        tasks in `task_project`) with one TaskEvaluation per `(model or
        Generation, metrics)` in `rows`; a model id gets a new generation."""
        task_project = task_project or project
        created = datetime.now(timezone.utc) - timedelta(days=age_days)
        er = EvaluationRun(
            id=str(uuid.uuid4()),
            project_id=project.id if project else None,
            model_id="recompute-scan-run",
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
        for subject, metrics in rows:
            gen = (
                subject
                if isinstance(subject, Generation)
                else self.generation(task_project, subject)
            )
            self.db.add(
                TaskEvaluation(
                    id=str(uuid.uuid4()),
                    evaluation_id=er.id,
                    judge_run_id=jr.id,
                    task_id=gen.task_id,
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
def world(test_db: Session, monkeypatch):
    """Projects in every visibility and TUM state, runs across the periods,
    and every metric value shape the aggregation coerces."""
    s = _Seeder(test_db)
    tum_a, tum_b, other_org = s.org(), s.org(), s.org()
    monkeypatch.setattr(aggregate_summaries, "_TUM_SCOPE_ORG_IDS", (tum_a.id, tum_b.id))

    # Public and in BOTH allowlisted orgs: one run, counted once under tum.
    public_tum = s.project(public=True, orgs=(tum_a, tum_b))
    private_tum = s.project(orgs=(tum_a,))
    private = s.project(orgs=(other_org,))
    public_deleted = s.project(public=True, deleted=True)
    public = s.project(public=True)

    shared_gen = s.generation(public_tum, "rs-alpha")
    cross_gen = s.generation(private, "rs-beta")

    s.run(
        public_tum,
        rows=[
            (shared_gen, {"accuracy": 0.9, "bleu": "0.25", "accuracy_details": {"x": 1}}),
            ("rs-alpha", {"accuracy": 0.7, "bleu": {"value": 0.5}, "moverscore": 0.3}),
            ("rs-alpha", {"accuracy": 0.4, "llm_judge_falloesung": _grade(0.6, 9)}),
            ("rs-beta", {"accuracy": 0.5, "llm_judge_falloesung": _grade(0.8, 13)}),
            ("rs-beta", {"accuracy": 0.5, "llm_judge_falloesung": _grade(0.3, 4)}),
            # Flat and nested grade points: the flat key wins, counted once.
            (
                "rs-beta",
                {
                    "llm_judge_rubric": _grade(0.5, 7),
                    "llm_judge_rubric_grade_points": 8,
                },
            ),
        ],
    )
    # The shared generation again, monthly but not weekly: one generation.
    s.run(
        public_tum,
        age_days=20,
        rows=[
            (shared_gen, {"accuracy": 0.1, "bleu": 0.75}),
            ("rs-gamma", {"accuracy": " 1_0 ", "bleu": {"score": 0.2}}),
        ],
    )
    s.run(
        private_tum,
        age_days=3,
        rows=[
            ("rs-alpha", {"accuracy": 0.3, "bleu": {"value": {"value": 0.4}}}),
            ("rs-gamma", {"accuracy": "nan", "bleu": True}),
            # Counted as an evaluated sample, contributes no metric value.
            ("rs-gamma", None),
            ("rs-gamma", ["not", "an", "object"]),
        ],
    )
    s.run(private, age_days=40, rows=[(cross_gen, {"accuracy": 0.2}), ("rs-beta", {"accuracy": 0.6})])
    # A legacy run without a project evaluating the same generation as the
    # private project's run: the 'all' scope counts that generation once.
    s.run(None, age_days=1, task_project=private, rows=[(cross_gen, {"accuracy": 0.25})])
    s.run(public_deleted, rows=[("rs-alpha", {"accuracy": 1.0}), ("rs-delta", {"bleu": 0.5})])
    s.run(public, age_days=10, rows=[("rs-delta", {"bleu": 0.5}), ("rs-delta", {"bleu": 0.5})])
    # Never counted: the run did not complete.
    s.run(public, status="failed", rows=[("rs-alpha", {"accuracy": 0.0})])
    test_db.commit()
    return {
        "public_tum": public_tum.id,
        "private": private.id,
    }


def _by_cell(rows):
    return {(r["model_id"], r["metric"]): r for r in rows}


def _stored_scope_rows(db, scope, period):
    return [
        {
            "model_id": r.model_id,
            "metric": r.metric,
            "score": r.score,
            "ci_lower": r.ci_lower,
            "ci_upper": r.ci_upper,
            "samples_evaluated": r.samples_evaluated,
            "evaluation_count": r.evaluation_count,
            "generation_count": r.generation_count,
            "last_evaluated_at": r.last_evaluated_at,
        }
        for r in db.query(LLMLeaderboardScore).filter(
            LLMLeaderboardScore.project_scope_key == scope,
            LLMLeaderboardScore.period == period,
        )
    ]


def _assert_rows_equal(stored, direct):
    stored_cells, direct_cells = _by_cell(stored), _by_cell(direct)
    assert set(stored_cells) == set(direct_cells)
    for cell, expected in direct_cells.items():
        got = stored_cells[cell]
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


def _record_scans(db: Session):
    """Record every statement that reads task_evaluations or its mirror."""
    scans = {"task_evaluations": [], "mirror": []}

    def record(conn, cursor, statement, parameters, context, executemany):
        if "task_evaluations" in statement:
            scans["task_evaluations"].append(statement)
        if "FROM task_evaluation_metric_keys mk" in statement:
            scans["mirror"].append(statement)

    event.listen(db.connection(), "before_cursor_execute", record)
    return scans


class TestRecomputeScansTheMirrorTwice:
    @pytest.mark.parametrize("tum", [True, False], ids=["tum-scope", "gate-lifted"])
    def test_two_scans_per_recompute(self, test_db, world, monkeypatch, tum):
        if not tum:
            monkeypatch.setattr(aggregate_summaries, "_TUM_SCOPE_ORG_IDS", ())
        scans = _record_scans(test_db)
        recompute_llm_leaderboard_scores(test_db)
        # No metrics blob is read; one scan of the metric values, one of the
        # counters, for every scope, period and project together.
        assert scans["task_evaluations"] == []
        assert len(scans["mirror"]) == 2, scans["mirror"]


class TestRecomputeRowsEqualTheDirectScans:
    @pytest.mark.parametrize("scope", ["all", "public", "tum"])
    @pytest.mark.parametrize("period", PERIODS)
    def test_scope_rows(self, test_db, world, scope, period):
        recompute_llm_leaderboard_scores(test_db)
        run_ids = _eval_run_ids_for_scope(test_db, scope, _period_cutoff(period))
        direct = _aggregate_leaderboard_rows(
            test_db, run_ids, scope, period, datetime.now(timezone.utc)
        )
        assert direct, (scope, period)
        _assert_rows_equal(_stored_scope_rows(test_db, scope, period), direct)

    @pytest.mark.parametrize("period", PERIODS)
    def test_project_statistics(self, test_db, world, period):
        recompute_llm_leaderboard_scores(test_db)
        run_ids = _eval_run_ids_for_scope(test_db, "all", _period_cutoff(period))
        direct_stats, direct_rollups = _project_cells(test_db, run_ids)
        assert direct_stats and direct_rollups
        stored_stats = {
            (r.model_id, r.project_id, r.metric): (
                r.n, r.total, r.m2, r.min_value, r.max_value
            )
            for r in test_db.query(LLMLeaderboardProjectStat).filter(
                LLMLeaderboardProjectStat.period == period
            )
        }
        assert set(stored_stats) == {
            (model_id, project_id, metric)
            for model_id, project_id, metric, *_ in direct_stats
        }
        for model_id, project_id, metric, n, total, m2, min_v, max_v in direct_stats:
            got = stored_stats[(model_id, project_id, metric)]
            assert got[0] == n
            assert got[1] == pytest.approx(total, rel=1e-12, abs=1e-12)
            assert got[2] == pytest.approx(m2, rel=1e-9, abs=1e-12)
            assert got[3:] == (min_v, max_v)
        stored_rollups = {
            (r.model_id, r.project_id): (
                r.evaluation_count,
                r.generation_count,
                r.samples_evaluated,
                r.last_evaluated_at,
            )
            for r in test_db.query(LLMLeaderboardProjectRollup).filter(
                LLMLeaderboardProjectRollup.period == period
            )
        }
        assert stored_rollups == {
            (model_id, project_id): tuple(counters)
            for model_id, project_id, *counters in direct_rollups
        }

    def test_hand_computed_numbers(self, test_db, world):
        """Pin the numbers, not only the equality."""
        recompute_llm_leaderboard_scores(test_db)
        overall_all = _by_cell(_stored_scope_rows(test_db, "all", "overall"))
        # rs-beta: three generations in public_tum, cross_gen and one more
        # in the private project's run, and cross_gen again in the legacy
        # run without a project: five generations (a per-project sum would
        # say six), three runs.
        beta = overall_all[("rs-beta", "accuracy")]
        assert beta["generation_count"] == 5
        assert beta["evaluation_count"] == 3
        # rs-alpha in 'all' overall: shared_gen twice, two more generations
        # in public_tum, one in private_tum, one in the deleted project.
        alpha = overall_all[("rs-alpha", "accuracy")]
        assert alpha["generation_count"] == 5
        assert alpha["samples_evaluated"] == 6
        assert alpha["score"] == pytest.approx((0.9 + 0.7 + 0.4 + 0.1 + 0.3 + 1.0) / 6, abs=1e-4)
        # The deleted public project is not public; its run is in 'all'.
        public = _by_cell(_stored_scope_rows(test_db, "public", "overall"))
        assert ("rs-alpha", "accuracy") in public
        assert public[("rs-alpha", "accuracy")]["samples_evaluated"] == 4
        # 'tum': public_tum (two allowlisted orgs, counted once) and
        # private_tum.
        tum = _by_cell(_stored_scope_rows(test_db, "tum", "overall"))
        assert tum[("rs-alpha", "accuracy")]["samples_evaluated"] == 5
        assert tum[("rs-alpha", "accuracy")]["evaluation_count"] == 3
        # Grade points: lifted from details (9; 13 and 4), the flat key wins.
        assert overall_all[("rs-alpha", "llm_judge_falloesung_grade_points")]["score"] == 9
        assert overall_all[("rs-beta", "llm_judge_falloesung_grade_points")]["score"] == 8.5
        assert overall_all[("rs-beta", "llm_judge_rubric_grade_points")]["score"] == 8
        # Never ranked: noise keys and the excluded metric.
        assert ("rs-alpha", "accuracy_details") not in overall_all
        assert ("rs-alpha", "moverscore") not in overall_all
        # A constant bucket has a zero-width interval, not float noise.
        delta = overall_all[("rs-delta", "bleu")]
        assert delta["ci_lower"] == delta["ci_upper"] == 0.5
        # Weekly leaves out the 10-day-old run.
        weekly_public = _by_cell(_stored_scope_rows(test_db, "public", "weekly"))
        assert ("rs-delta", "bleu") not in weekly_public
