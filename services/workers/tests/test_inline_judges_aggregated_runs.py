"""Aggregated runs of an overlay inline judge (core 2.142).

An inline judge that provides ``aggregate`` is run by the platform several
times on one answer (``metric_parameters.aggregated_runs``, at most five),
and one row stores what ``aggregate`` makes of the runs, in the bulk cells
and on submit alike. Covered: the run count, that every run gets its own
index and the caller's context, that a raising run reaches ``aggregate`` as
a failed run, that a judge without ``aggregate`` keeps one call, and that
the immediate lane runs such a judge through the platform instead of the
judge's own ``evaluate_single``.
"""

import contextvars
import threading
from unittest.mock import MagicMock, patch

import pytest

from evaluation.inline_judges import (
    MAX_AGGREGATED_RUNS,
    aggregated_runs,
    aggregates_runs,
    compute_judgment,
    inline_judge_row,
)

LABEL = contextvars.ContextVar("label", default=None)


# The rows go through the grading writer; these fake sessions take them
# as ORM adds (conftest.orm_grading_writes).
pytestmark = pytest.mark.usefixtures("orm_grading_writes")


class _RunJudge:
    """compute records its run; aggregate counts the usable runs and takes
    the median score (a stand-in for the overlay's coherent-trace rule)."""

    def __init__(self, scores, *, fail_index=None, metric="m"):
        self.metric = metric
        self.scores = scores
        self.fail_index = fail_index
        self.seen = []
        self.threads = set()
        self.lock = threading.Lock()
        self.aggregated = None

    def compute(self, *, run_index=0, **kwargs):
        with self.lock:
            self.seen.append((run_index, LABEL.get(), kwargs["prediction"]))
            self.threads.add(threading.get_ident())
        if run_index == self.fail_index:
            raise RuntimeError("provider gone")
        return {"score": self.scores[run_index], "_call_metadata": {"input_tokens": 10}}

    def aggregate(self, results, *, requested):
        self.aggregated = (list(results), requested)
        usable = [r["score"] for r in results if not r.get("error")]
        if len(usable) < 2:
            return {
                "error": True,
                "error_message": "fewer than two usable runs",
                "error_type": "failed_runs",
            }
        usable.sort()
        return {
            "score": usable[len(usable) // 2],
            "runs": {"requested": requested, "usable": len(usable)},
            "_call_metadata": {"input_tokens": 10 * len(results)},
        }

    def build_row(self, *, result, error_message):
        if error_message:
            return {
                "metrics": {self.metric: {"value": None, "error": error_message}},
                "passed": False,
            }
        return {
            "metrics": {
                self.metric: {
                    "value": result["score"],
                    "details": result,
                    "error": None,
                }
            },
            "passed": result["score"] >= 0.5,
        }


def _settings():
    return dict(
        ai_service="svc",
        judge_model="m",
        temperature=0.0,
        max_tokens=100,
        thinking_budget=None,
        reasoning_effort=None,
        task_data={},
        prediction="P",
        metric_params={},
    )


class TestRunCount:
    @pytest.mark.parametrize(
        "value, runs",
        [
            (None, 1),
            (3, 3),
            (1, 1),
            (0, 1),
            (-2, 1),
            (9, MAX_AGGREGATED_RUNS),
            ("3", 1),
            (True, 1),
            (2.0, 1),
        ],
    )
    def test_the_configured_count_clamped(self, value, runs):
        params = {} if value is None else {"aggregated_runs": value}
        assert aggregated_runs(_RunJudge([0.5]), params) == runs

    def test_a_judge_without_aggregate_runs_once(self):
        class Plain:
            def compute(self, **kwargs):
                return {}

        assert not aggregates_runs(Plain())
        assert aggregated_runs(Plain(), {"aggregated_runs": 3}) == 1


class TestComputeJudgment:
    def test_three_runs_each_with_its_index_and_the_callers_context(self):
        judge = _RunJudge([0.2, 0.8, 0.6])
        LABEL.set("jr-1|loesung")
        out = compute_judgment(judge, runs=3, **_settings())
        assert sorted(judge.seen) == [
            (0, "jr-1|loesung", "P"),
            (1, "jr-1|loesung", "P"),
            (2, "jr-1|loesung", "P"),
        ]
        results, requested = judge.aggregated
        assert requested == 3
        # aggregate gets the results in run order.
        assert [r["score"] for r in results] == [0.2, 0.8, 0.6]
        assert out["score"] == 0.6 and out["runs"] == {"requested": 3, "usable": 3}
        assert threading.get_ident() not in judge.threads

    def test_a_raising_run_reaches_aggregate_as_a_failed_run(self):
        judge = _RunJudge([0.2, 0.8, 0.6], fail_index=1)
        out = compute_judgment(judge, runs=3, **_settings())
        results, _ = judge.aggregated
        assert (
            results[1]["error"] is True
            and "provider gone" in results[1]["error_message"]
        )
        assert out["runs"] == {"requested": 3, "usable": 2}

    def test_two_failed_runs_of_three_leave_no_grade(self):
        judge = _RunJudge([0.2, 0.8, 0.6])

        def flaky(*, run_index=0, **kwargs):
            if run_index:
                raise RuntimeError("down")
            return {"score": 0.2}

        judge.compute = flaky
        out = compute_judgment(judge, runs=3, **_settings())
        assert out["error"] is True and out["error_type"] == "failed_runs"

    def test_one_run_is_still_aggregated(self):
        judge = _RunJudge([0.7])
        compute_judgment(judge, runs=1, **_settings())
        results, requested = judge.aggregated
        assert requested == 1 and [r["score"] for r in results] == [0.7]

    def test_an_exception_while_waiting_does_not_join_a_running_run(self):
        release = threading.Event()
        started = threading.Event()

        class Stuck(_RunJudge):
            def compute(self, *, run_index=0, **kwargs):
                if run_index == 0:
                    return {"score": 0.5}
                started.set()
                release.wait(10)
                return {"score": 0.5}

        class SoftLimit(BaseException):
            pass

        def raise_on_wait(self, timeout=None):
            started.wait(5)
            raise SoftLimit()

        import time
        from concurrent.futures import Future

        began = time.monotonic()
        try:
            with patch.object(Future, "result", raise_on_wait):
                with pytest.raises(SoftLimit):
                    compute_judgment(Stuck([0.5, 0.5]), runs=2, **_settings())
            assert time.monotonic() - began < 5
        finally:
            release.set()

    def test_a_judge_without_aggregate_is_called_once_without_run_index(self):
        calls = []

        class Plain:
            def compute(self, **kwargs):
                calls.append(kwargs)
                return {"score": 1}

        assert compute_judgment(Plain(), runs=3, **_settings()) == {"score": 1}
        assert len(calls) == 1 and "run_index" not in calls[0]

    def test_a_compute_without_run_index_gets_none(self):
        seen = []

        class NoIndex(_RunJudge):
            def compute(
                self,
                *,
                ai_service,
                judge_model,
                temperature,
                max_tokens,
                thinking_budget,
                reasoning_effort,
                task_data,
                prediction,
                metric_params,
            ):
                seen.append(dict(locals()))
                return {"score": 0.5}

        compute_judgment(NoIndex([0.5]), runs=2, **_settings())
        assert len(seen) == 2 and all("run_index" not in k for k in seen)


def test_the_bulk_row_stores_the_aggregate():
    judge = _RunJudge([0.2, 0.8, 0.6])
    evaluator = MagicMock(
        ai_service="svc",
        judge_model="m",
        temperature=0.0,
        max_tokens=100,
        thinking_budget=None,
        reasoning_effort=None,
    )
    row = inline_judge_row(
        judge,
        evaluator=evaluator,
        task_data={},
        prediction="P",
        metric_params={"aggregated_runs": 3},
        row={"id": "r1"},
    )
    assert row["metrics"]["m"]["value"] == 0.6
    assert row["metrics"]["m"]["details"]["runs"] == {"requested": 3, "usable": 3}
    assert row["passed"] is True and row["error_message"] is None


class TestImmediateLane:
    def _run(self, judge, metric_params, db):
        import tasks as tasks_module
        from tasks import _run_immediate_config_job

        job = {
            "metric_type": "llm_judge_graph",
            "metric_params": metric_params,
            "field_name": "loesung",
            "prediction_value": "answer text",
            "reference_value": "",
            "judge_run_id": "jr-1",
            "evaluation_config_id": "cfg-1",
            "record_id": "rec-1",
        }
        with patch.object(tasks_module, "SessionLocal", return_value=db), patch(
            "evaluation.orchestration.resolve_inline_judge", return_value=judge
        ):
            return _run_immediate_config_job(
                job=job,
                dispatch_eval_id="eval-1",
                project_id="proj-1",
                task_id="task-1",
                annotation_id="ann-1",
                organization_id=None,
                user_id="user-1",
                task_data={"sachverhalt": "Fall"},
            )

    def test_an_aggregating_judge_is_run_by_the_platform(self):
        judge = _RunJudge([0.2, 0.8, 0.6], metric="llm_judge_graph")
        judge.evaluate_single = MagicMock(
            side_effect=AssertionError("must not be called")
        )
        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
        )
        db = MagicMock()
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ):
            result = self._run(judge, {"aggregated_runs": 3}, db)
        assert result["status"] == "completed" and result["score"] == 0.6
        assert len(judge.seen) == 3
        [row] = [c.args[0] for c in db.add.call_args_list]
        assert (
            row.id == "rec-1"
            and row.evaluation_id == "eval-1"
            and row.judge_run_id == "jr-1"
        )
        assert row.evaluation_config_id == "cfg-1" and row.prediction == "answer text"
        assert row.metrics["llm_judge_graph"]["details"]["runs"] == {
            "requested": 3,
            "usable": 3,
        }
        assert row.passed is True

    def test_the_row_is_held_once(self):
        judge = _RunJudge([0.2, 0.8, 0.6], metric="llm_judge_graph")
        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
            max_output_tokens=None,
        )
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ), patch("evaluation.orchestration._hold_written_row") as second_stamp, patch(
            "evaluation.orchestration.held_on_submit", side_effect=lambda m, c: m
        ) as stamp:
            self._run(judge, {"aggregated_runs": 3}, MagicMock())
        stamp.assert_called_once()
        second_stamp.assert_not_called()

    def test_the_output_limit_reaches_a_compute_that_takes_it(self):
        seen = []

        class Limited(_RunJudge):
            def compute(self, *, max_output_tokens=None, run_index=0, **kwargs):
                seen.append(max_output_tokens)
                return {"score": 0.5}

        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
            max_output_tokens=32000,
        )
        inline_judge_row(
            Limited([0.5]),
            evaluator=evaluator,
            task_data={},
            prediction="P",
            metric_params={"aggregated_runs": 2},
            row={"id": "r1"},
        )
        assert seen == [32000, 32000]

    def test_a_failed_aggregate_is_an_error_and_not_a_successful_grading(self):
        import tasks as tasks_module

        judge = _RunJudge([0.2, 0.8, 0.6], metric="llm_judge_graph")

        def flaky(*, run_index=0, **kwargs):
            if run_index:
                raise RuntimeError("provider outage")
            return {"score": 0.2}

        judge.compute = flaky
        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
            max_output_tokens=None,
        )
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ):
            result = self._run(judge, {"aggregated_runs": 3}, MagicMock())
        assert result["status"] == "error"
        assert result["error"] == "fewer than two usable runs"
        with patch.object(
            tasks_module, "_run_grading_finalize_hook"
        ) as finalize, patch.object(
            tasks_module, "_notify_immediate_grading_received"
        ) as notify:
            tasks_module._settle_immediate_grading(
                MagicMock(),
                "eval-1",
                [result],
                "proj-1",
                "task-1",
                "ann-1",
                graded=True,
            )
        finalize.assert_called_once_with("eval-1", False)
        notify.assert_not_called()

    def test_a_scoreless_successful_aggregate_is_completed(self):
        class FeedbackOnly(_RunJudge):
            def aggregate(self, results, *, requested):
                return {"feedback": "well argued"}

            def build_row(self, *, result, error_message):
                return {
                    "metrics": {
                        self.metric: {"value": None, "details": result, "error": None}
                    },
                    "passed": None,
                }

        judge = FeedbackOnly([0.5, 0.5, 0.5], metric="llm_judge_graph")
        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
            max_output_tokens=None,
        )
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ):
            result = self._run(judge, {"aggregated_runs": 3}, MagicMock())
        assert (
            result["status"] == "completed"
            and result["score"] is None
            and result["error"] is None
        )

    def test_no_key_for_the_judge_writes_the_auth_error_row(self):
        judge = _RunJudge([0.5], metric="llm_judge_graph")
        evaluator = MagicMock(ai_service=None)
        db = MagicMock()
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ):
            self._run(judge, {"aggregated_runs": 3}, db)
        assert judge.seen == []
        [row] = [c.args[0] for c in db.add.call_args_list]
        assert row.error_type == "auth"

    def test_a_judge_without_aggregate_keeps_its_own_lane(self):
        judge = MagicMock(spec=["compute", "build_row", "evaluate_single"])
        judge.evaluate_single.return_value = {
            "status": "completed",
            "record_id": "rec-1",
            "score": None,
        }
        db = MagicMock()
        assert self._run(judge, {"aggregated_runs": 3}, db)["status"] == "completed"
        judge.evaluate_single.assert_called_once()
        judge.compute.assert_not_called()


class TestSeveralOverlays:
    """The rubric overlay (graph judge) and the extended overlay (feedback
    judge) both provide get_inline_judge; each metric resolves to its own."""

    @staticmethod
    def _overlays(rubric_lookup, extended_lookup):
        import sys
        import types

        modules = {}
        for name, lookup in (
            ("benger_rubric", rubric_lookup),
            ("benger_extended", extended_lookup),
        ):
            pkg = types.ModuleType(name)
            workers = types.ModuleType(f"{name}.workers")
            workers.get_inline_judge = lookup
            pkg.workers = workers
            modules[name] = pkg
            modules[f"{name}.workers"] = workers
        return patch.dict(sys.modules, modules)

    def test_each_metric_resolves_to_its_overlays_judge(self):
        from evaluation.inline_judges import resolve_inline_judge

        graph, feedback = object(), object()
        with self._overlays(
            lambda metric: graph if metric == "llm_judge_graph" else None,
            lambda metric: feedback if metric == "llm_judge_feedback" else None,
        ), patch(
            "extension_registry.configured_names",
            return_value=["benger_rubric", "benger_extended", "benger_compliance"],
        ):
            assert resolve_inline_judge("llm_judge_graph") is graph
            assert resolve_inline_judge("llm_judge_feedback") is feedback
            assert resolve_inline_judge("llm_judge_custom") is None

    def test_a_raising_overlay_does_not_hide_the_next_one(self):
        from evaluation.inline_judges import resolve_inline_judge

        feedback = object()

        def broken(metric):
            raise RuntimeError("broken overlay")

        with self._overlays(
            broken, lambda metric: feedback if metric == "llm_judge_feedback" else None
        ), patch(
            "extension_registry.configured_names",
            return_value=["benger_rubric", "benger_extended"],
        ):
            assert resolve_inline_judge("llm_judge_feedback") is feedback


def test_the_seed_reaches_a_compute_that_takes_it():
    seen = []

    class Seeded(_RunJudge):
        def compute(self, *, seed=None, run_index=0, **kwargs):
            seen.append((seed, run_index))
            return {"score": 0.5}

    evaluator = MagicMock(
        ai_service="svc",
        judge_model="m",
        temperature=0.0,
        max_tokens=100,
        thinking_budget=None,
        reasoning_effort=None,
        max_output_tokens=None,
        seed=1234,
    )
    inline_judge_row(
        Seeded([0.5]),
        evaluator=evaluator,
        task_data={},
        prediction="P",
        metric_params={"aggregated_runs": 3},
        row={"id": "r1"},
    )
    assert sorted(seen) == [(1234, 0), (1234, 1), (1234, 2)]


class TestSheetSurvivesThePreRunCommit:
    """The runs read the task's sheet from several threads after the commit
    that ends the read transaction: the session must not expire it, else each
    thread would lazy-reload it on the one shared session."""

    def test_the_session_keeps_loaded_rows_across_the_commit(self):
        from evaluation.judge_evaluator import evaluate_inline_judge_single

        states = []
        db = MagicMock()
        db.expire_on_commit = True
        db.commit.side_effect = lambda: states.append(db.expire_on_commit)
        sheet = MagicMock(id="rub-7", graph_revision_id="a" * 64)
        reads = []

        class SheetJudge(_RunJudge):
            def compute(self, *, task_rubric=None, run_index=0, **kwargs):
                reads.append(task_rubric.graph_revision_id)
                return {"score": 0.5}

        evaluator = MagicMock(
            ai_service="svc",
            judge_model="m",
            temperature=0.0,
            max_tokens=100,
            thinking_budget=None,
            reasoning_effort=None,
            max_output_tokens=None,
            seed=42,
        )
        with patch(
            "evaluation.judge_evaluator.build_immediate_judge",
            return_value=(evaluator, "openai"),
        ):
            evaluate_inline_judge_single(
                db,
                SheetJudge([0.5], metric="llm_judge_graph"),
                record_id="rec-1",
                immediate_eval_id="eval-1",
                judge_run_id="jr-1",
                project_id="p",
                task_id="t",
                annotation_id=None,
                user_id="u",
                field_name="loesung",
                metric_type="llm_judge_graph",
                prediction="P",
                task_data={},
                metric_params={"aggregated_runs": 3},
                organization_id=None,
                task_rubric=sheet,
            )
        # The commit that ends the read transaction before the runs keeps
        # the loaded rows (session_transactions.end_transaction); the job's
        # own session keeps them on every commit (the test below).
        assert states[0] is False
        assert reads == ["a" * 64] * 3

    def test_the_immediate_job_session_does_not_expire_on_commit(self):
        import tasks as tasks_module
        from tasks import _run_immediate_config_job

        db = MagicMock()
        db.expire_on_commit = True
        job = {
            "metric_type": "exact_match",
            "metric_params": {},
            "field_name": "loesung",
            "prediction_value": "a",
            "reference_value": "a",
            "judge_run_id": "jr-1",
            "evaluation_config_id": "cfg-1",
            "record_id": "rec-1",
        }
        with patch.object(tasks_module, "SessionLocal", return_value=db):
            _run_immediate_config_job(
                job=job,
                dispatch_eval_id="eval-1",
                project_id="p",
                task_id="t",
                annotation_id=None,
                organization_id=None,
                user_id="u",
                task_data={},
            )
        assert db.expire_on_commit is False
