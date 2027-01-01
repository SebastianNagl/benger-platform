"""Replaying stored gradings of a solution-graph sheet judge, on the real
test Postgres (core 2.143).

A grading on submit by an inline sheet judge records the sheet, its graph
revision and the key table its grade came from. The replay
(``evaluation.grading_replay``, ``scripts/replay_gradings.py``) grades the
stored answer again with exactly those and reports whether the result is
the same, without writing anything. The exam's key is made stricter after
the grading, so a regrading under today's key would give fewer Notenpunkte
and the replay must still give the stored ones.
"""

import importlib.util
import json
import os
import uuid

import pytest
from mock_chat_server import mock_chat_server
from models import LLMModel, TaskEvaluation
from project_models import TaskRubric, TaskRubricGraph

import immediate_eval_dispatch as ied
import tasks
from evaluation.grading_replay import replay_evaluation
from ml_evaluation.judge_calls import CallLedger, judge_for, structured_call
from rubric_structure import grade_with_applied_scale
from task_rubric_resolution import register_sheet_judge_metric, unregister_sheet_judge_metric

pytestmark = [pytest.mark.integration, pytest.mark.database]

METRIC = "llm_judge_graphstub"
CONFIG_ID = "graph-cfg"
REVISION = "b" * 64
SCHEMA = {"type": "object", "properties": {"score": {"type": "number"}}, "required": ["score"]}
#: The exam's key when the answer was graded, and the stricter one later.
LENIENT = {"unit": "percent", "rounding": "floor", "pass_grade": 4,
           "thresholds": [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90]}
STRICT = {"unit": "percent", "rounding": "floor", "pass_grade": 4,
          "thresholds": [20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 93, 96, 99]}


class _GraphStub:
    """An inline sheet judge: one structured call, its points on the
    sheet's 100 BE, the grade from the key the platform hands it."""

    @staticmethod
    def compute(*, ai_service, judge_model, temperature, max_tokens, thinking_budget,
                reasoning_effort, task_data, prediction, metric_params, task_rubric=None,
                grade_scale=None, run_index=0, seed=None, max_output_tokens=None):
        judge = judge_for(ai_service=ai_service, judge_model=judge_model, temperature=temperature,
                          max_tokens=max_tokens, seed=(seed or 42) + run_index)
        ledger = CallLedger()
        answer = structured_call(judge, system="pass2", user=prediction, schema=SCHEMA,
                                 role="pass2", ledger=ledger)
        if answer is None:
            return {"error": True, "error_message": "judge call failed"}
        total = 100.0 * float(answer["score"])
        grade, passed = grade_with_applied_scale(total, grade_scale)
        return {"score": answer["score"], "total_score": total, "total_max": 100.0,
                "grade_points": grade, "passed": passed}

    @staticmethod
    def aggregate(results, *, requested):
        usable = [r for r in results if not r.get("error")]
        return usable[0] if len(usable) == len(results) else {"error": True, "error_message": "failed"}

    @staticmethod
    def build_row(*, result, error_message):
        if error_message:
            return {"metrics": {METRIC: {"value": None, "method": METRIC, "error": error_message}},
                    "passed": False}
        details = {k: result[k] for k in ("total_score", "total_max", "grade_points", "passed")}
        return {"metrics": {METRIC: {"value": result["score"], "method": METRIC, "details": details,
                                     "error": None}}, "passed": result["passed"]}


@pytest.fixture()
def graded(db_conn, cleanup, monkeypatch, make_user, make_project, make_task, make_annotation):
    monkeypatch.setenv("CUSTOM_MODEL_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.delenv("E2E_TEST_MODE", raising=False)
    for module in ("evaluation.orchestration", "evaluation.inline_judges"):
        monkeypatch.setattr(f"{module}.resolve_inline_judge",
                            lambda metric: _GraphStub if metric == METRIC else None, raising=False)
    register_sheet_judge_metric(METRIC)
    with mock_chat_server() as server:
        server.always(json.dumps({"score": 0.62}))
        owner = make_user()
        model = LLMModel(
            id=f"custom-{uuid.uuid4()}", name="Stub", provider="Custom", model_type="chat",
            capabilities=["text_generation"], is_official=False, is_private=True, created_by=owner.id,
            base_url=server.base_url, endpoint_model_name="stub/judge", requires_api_key=False,
        )
        db_conn.add(model)
        db_conn.commit()
        cleanup.model_ids.append(model.id)
        project = make_project(created_by=owner.id)
        project.immediate_evaluation_enabled = True
        project.evaluation_config = {"grade_scale": LENIENT, "evaluation_configs": [{
            "id": CONFIG_ID, "metric": METRIC, "enabled": True, "prediction_fields": ["loesung"],
            "reference_fields": [], "metric_parameters": {"judge_model": model.id, "use_task_rubric": True,
                                                          "aggregated_runs": 1},
        }]}
        db_conn.commit()
        task = make_task(project.id, {"sachverhalt": "Fall"}, created_by=owner.id)
        sheet = TaskRubric(
            id=str(uuid.uuid4()), task_id=task.id, project_id=project.id, title="Graph",
            criteria={"s1": {"name": "Zulässigkeit", "max_score": 100}}, total_points=100.0,
            source="human", status="active",
        )
        db_conn.add(sheet)
        db_conn.flush()
        db_conn.add(TaskRubricGraph(
            rubric_id=sheet.id, task_id=task.id, project_id=project.id, version=1, change="recorded",
            contract="routes-v1", scoring_version=1, revision_id=REVISION, document_sha256=REVISION,
            document={},
        ))
        db_conn.commit()
        annotation = make_annotation(
            project.id, task.id, completed_by=owner.id,
            result=[{"from_name": "loesung", "type": "textarea", "value": {"text": ["Die Klage ist zulässig."]}}],
        )
        sent = []
        monkeypatch.setattr(ied, "_dispatch_task", lambda name, kwargs, queue, countdown=0: sent.append(kwargs))
        assert ied.ensure_immediate_evaluation_outcome(db_conn, project, task, annotation).status == \
            ied.OUTCOME_DISPATCHED
        cleanup.evaluation_run_ids.append(sent[0]["evaluation_record_id"])
        assert tasks.run_single_sample_evaluation.run(**sent[0])["status"] == "completed"
        try:
            yield project, sheet, sent[0]["evaluation_record_id"], server
        finally:
            unregister_sheet_judge_metric(METRIC)


def _stored(db_conn, run_id):
    db_conn.expire_all()
    [row] = db_conn.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()
    return row


def test_the_row_records_what_it_graded_with(db_conn, graded):
    project, sheet, run_id, _server = graded
    details = _stored(db_conn, run_id).metrics[METRIC]["details"]
    assert details["rubric_id"] == sheet.id and details["graph_revision_id"] == REVISION
    assert details["grade_scale_used"]["thresholds"][0] < 10  # the lenient exam key, in BE
    assert "grade_scale_sha256" not in details
    assert "grading_mode" not in details  # the stub does not take a mode
    assert details["total_score"] == 62.0


def test_a_replay_reproduces_the_grade_after_a_key_change(db_conn, graded):
    project, sheet, run_id, server = graded
    stored = _stored(db_conn, run_id)
    project.evaluation_config = {**project.evaluation_config, "grade_scale": STRICT}
    db_conn.commit()
    calls_before = len(server.bodies)

    report = replay_evaluation(db_conn, run_id, CONFIG_ID)

    assert report["all_replayed"] and report["identical"] == 1, report
    [result] = report["results"]
    assert result["replayed"]["grade_points"] == stored.metrics[METRIC]["details"]["grade_points"]
    assert len(server.bodies) == calls_before + 1  # one real judge call, nothing stored
    assert db_conn.query(TaskEvaluation).filter(TaskEvaluation.task_id == stored.task_id).count() == 1
    # Today's key would grade the same points lower: the pin is what keeps it.
    strict_grade, _ = grade_with_applied_scale(62.0, {**stored.metrics[METRIC]["details"]["grade_scale_used"],
                                                      "thresholds": [t * 1.0 for t in STRICT["thresholds"]]})
    assert strict_grade < result["replayed"]["grade_points"]


def test_the_cli_reports_and_exits_on_the_outcome(db_conn, graded, capsys):
    project, sheet, run_id, _server = graded
    spec = importlib.util.spec_from_file_location(
        "replay_cli", os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "replay_gradings.py")
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.main(["--evaluation-id", run_id, "--config-id", CONFIG_ID]) == 0
    assert "all_replayed: True" in capsys.readouterr().out
    # A row without its recorded key cannot be replayed losslessly.
    row = _stored(db_conn, run_id)
    metrics = json.loads(json.dumps(row.metrics))
    del metrics[METRIC]["details"]["grade_scale_used"]
    row.metrics = metrics
    db_conn.commit()
    assert cli.main(["--evaluation-id", run_id, "--config-id", CONFIG_ID, "--json"]) == 1
    assert '"no_recorded_grade_scale": 1' in capsys.readouterr().out
