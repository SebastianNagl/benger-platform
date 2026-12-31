"""The Celery side of the batch execution mode (``provider_batches``): the
beat sweep, its queue, the replay sender, and the batch scope the cell and
trial tasks run in. The flow itself runs end to end in
tests/integration/test_provider_batch_e2e.py."""

from unittest.mock import MagicMock

import pytest

import celery_queues
import provider_batches
import tasks
from worker_celery import app


def test_the_sweep_runs_every_two_minutes_on_the_maintenance_queue():
    entry = app.conf.beat_schedule["sweep-provider-batches"]
    assert entry["task"] == "tasks.sweep_provider_batches"
    assert entry["schedule"].minute == set(range(0, 60, 2))
    assert celery_queues.TASK_QUEUES["tasks.sweep_provider_batches"] == celery_queues.MAINTENANCE


def test_the_sweep_task_runs_one_sweep(monkeypatch):
    calls = []
    session = MagicMock()
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        provider_batches, "sweep", lambda db, send: calls.append((db, send)) or {"ended": 0}
    )
    assert tasks.sweep_provider_batches.apply().get() == {"ended": 0}
    assert calls == [(session, tasks._send_batch_replays)]
    session.close.assert_called_once()


def test_generation_trials_are_sent_one_by_one(monkeypatch):
    send = MagicMock()
    monkeypatch.setattr(app, "send_task", send)
    items = [
        {"task": "tasks.generate_response", "args": ["g", "p", "t", "m", None, False, None, i],
         "kwargs": {"execution_mode": "batch"}}
        for i in (0, 1)
    ]
    tasks._send_batch_replays("generation", "g", items, "group")
    assert [c.args[0] for c in send.call_args_list] == ["tasks.generate_response"] * 2
    assert send.call_args_list[1].kwargs == {
        "args": items[1]["args"], "kwargs": {"execution_mode": "batch"}
    }


class TestCellScope:
    @pytest.fixture()
    def seen(self, monkeypatch):
        import evaluation.cell_evaluator as cell_evaluator

        seen = {}

        def _impl(*args, **kwargs):
            seen["scope"] = provider_batches.active_scope()
            seen["kwargs"] = kwargs
            return {"status": "ok"}

        monkeypatch.setattr(cell_evaluator, "evaluate_generation_cell_impl", _impl)
        return seen

    def _cell(self, **extra):
        return tasks.evaluate_generation_cell.apply(kwargs={
            "evaluation_id": "run-1", "task_id": "task-1", "generation_id": "gen-1",
            "project_id": "p", "configs_for_cell": [{"id": "c"}],
            "judge_run_ids_by_config": {}, "default_judge_run_id": "jr",
            "organization_id": None, "triggered_by_user_id": "u", **extra,
        }).get()

    def test_a_batch_cell_runs_in_its_scope_and_can_be_sent_again(self, seen):
        self._cell(execution_mode="batch", batch_round=2, retry_pairs=[["jr", "c|a|b"]])
        scope = seen["scope"]
        assert (scope.run_kind, scope.run_id, scope.scope_key) == ("evaluation", "run-1", "gen:gen-1")
        assert scope.redispatch["task"] == "tasks.evaluate_generation_cell"
        sent = scope.redispatch["kwargs"]
        assert sent["execution_mode"] == "batch" and sent["generation_id"] == "gen-1"
        assert sent["retry_pairs"] == [["jr", "c|a|b"]] and sent["batch_round"] == 2
        assert seen["kwargs"]["batch_round"] == 2

    def test_a_realtime_cell_has_no_scope(self, seen):
        self._cell()
        assert seen["scope"] is None
        assert provider_batches.active_scope() is None


class TestTrialScope:
    def test_a_batch_trial_that_waits_ends_as_pending(self, monkeypatch):
        import generation.llm_generation_service as gen_service

        seen = {}

        def _impl(*args):
            seen["scope"] = provider_batches.active_scope()
            raise provider_batches.BatchPending("")

        monkeypatch.setattr(gen_service, "generate_response_impl", _impl)
        monkeypatch.setattr(tasks, "generate_response_impl", _impl, raising=False)
        out = tasks.generate_response.apply(
            args=["gen-1", "p", "t", "gpt-4o", "s0", False, None, 3],
            kwargs={"execution_mode": "batch"},
        ).get()
        assert out == {"status": "batch_pending", "generation_id": "gen-1",
                       "model_id": "gpt-4o", "run_index": 3}
        scope = seen["scope"]
        assert (scope.run_kind, scope.run_id, scope.scope_key) == ("generation", "gen-1", "trial:3")
        assert scope.redispatch == {
            "task": "tasks.generate_response",
            "args": ["gen-1", "p", "t", "gpt-4o", "s0", False, None, 3],
            "kwargs": {"execution_mode": "batch"},
        }

    def test_a_realtime_trial_has_no_scope(self, monkeypatch):
        import generation.llm_generation_service as gen_service

        seen = {}

        def _impl(*args):
            seen["scope"] = provider_batches.active_scope()
            return {"status": "success"}

        monkeypatch.setattr(gen_service, "generate_response_impl", _impl)
        monkeypatch.setattr(tasks, "generate_response_impl", _impl, raising=False)
        tasks.generate_response.apply(args=["gen-1", "p", "t", "gpt-4o", "s0", False, None, 0]).get()
        assert seen["scope"] is None


def test_batch_pending_passes_the_services_error_handling():
    """``except Exception`` in the services and judges lets it through to
    the cell, the one place that defers a call."""
    assert not issubclass(provider_batches.BatchPending, Exception)
    assert issubclass(provider_batches.BatchItemFailed, Exception)
