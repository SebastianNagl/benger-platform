"""POST /api/evaluations/run records the model(s) it evaluates and makes a
run started through the API with inline configs show up on the
evaluations page.

Defect 5: a run was labelled with the project's most common generation
model whatever ``model_ids`` said, so a run restricted to another model read
"Modell: <most common>" and a merge of it put that model on the selection.
Defect 13: inline configs were not stored, so the evaluations page (which
lists the project's configs) said "not configured" next to finished rows.
"""

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import (
    EvaluationRun,
    Generation,
    ResponseGeneration,
    User,
)
from project_models import Project, Task
from routers.evaluations.multi_field.run import _run_model_label

CONFIG = {
    "id": "cfg-bleu",
    "metric": "bleu",
    "prediction_fields": ["answer"],
    "reference_fields": ["reference"],
    "enabled": True,
}


def _uid():
    return str(uuid.uuid4())


@pytest.fixture
def seeded(test_db):
    user = User(
        id=_uid(), username=f"er-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Runner", is_superadmin=True, is_active=True, email_verified=True,
    )
    test_db.add(user)
    test_db.flush()
    project = Project(
        id=_uid(), title="Run labels", created_by=user.id,
        label_config='<View><Text name="text" value="$text"/><TextArea name="answer" toName="text"/></View>',
    )
    test_db.add(project)
    test_db.flush()
    task = Task(id=_uid(), project_id=project.id, inner_id=1, data={"text": "Q", "reference": "A"})
    test_db.add(task)
    test_db.flush()
    # The common model has two generations, the other one.
    for model_id, n in (("model-common", 2), ("model-other", 1)):
        job = ResponseGeneration(
            id=_uid(), project_id=project.id, task_id=task.id, model_id=model_id,
            status="completed", created_by=user.id,
        )
        test_db.add(job)
        test_db.flush()
        for r in range(n):
            test_db.add(Generation(
                id=_uid(), generation_id=job.id, task_id=task.id, model_id=model_id,
                run_index=r, case_data="{}", response_content="A", status="completed",
                parse_status="success",
            ))
    test_db.commit()
    return user, project


def _run(client, user, body, send_task=None):
    auth_user = AuthUser(
        id=user.id, username=user.username, email=user.email, name=user.name,
        is_superadmin=user.is_superadmin, is_active=True, email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        with patch(
            "routers.evaluations.multi_field.run.celery_app.send_task",
            send_task or MagicMock(return_value=MagicMock(id="celery-run")),
        ), patch(
            "routers.evaluations.multi_field.run.resolve_user_org_for_project",
            return_value=None,
        ):
            return client.post("/api/evaluations/run", json=body)
    finally:
        app.dependency_overrides.pop(require_user, None)


@pytest.mark.integration
class TestRunRecordsItsModel:
    def test_a_run_restricted_to_one_model_carries_that_model(self, client, test_db, seeded):
        user, project = seeded
        send_task = MagicMock(return_value=MagicMock(id="celery-run"))
        resp = _run(client, user, {
            "project_id": project.id,
            "evaluation_configs": [CONFIG],
            "model_ids": ["model-other"],
        }, send_task=send_task)
        assert resp.status_code == 200, resp.text
        send_task.assert_called_once()
        assert send_task.call_args.args[0] == "tasks.run_evaluation"
        dispatched = send_task.call_args.kwargs["kwargs"]
        assert dispatched["evaluation_id"] == resp.json()["evaluation_id"]
        assert dispatched["model_ids"] == ["model-other"]
        run = test_db.get(EvaluationRun, resp.json()["evaluation_id"])
        assert run.model_id == "model-other"
        assert run.eval_metadata["planned_model_ids"] == ["model-other"]
        assert "evaluated_model_ids" not in run.eval_metadata

    def test_a_run_over_several_models_names_none(self, client, test_db, seeded):
        user, project = seeded
        resp = _run(client, user, {"project_id": project.id, "evaluation_configs": [CONFIG]})
        assert resp.status_code == 200, resp.text
        run = test_db.get(EvaluationRun, resp.json()["evaluation_id"])
        assert run.model_id == "unknown"
        assert run.eval_metadata["planned_model_ids"] == ["model-common", "model-other"]
        assert "evaluated_model_ids" not in run.eval_metadata


@pytest.mark.integration
class TestBatchExecutionMode:
    """execution_mode "batch" (shared/provider_batches.py) is opt-in, recorded
    on the run and sent to the orchestrator; a real-time run sends nothing
    new."""

    def test_a_batch_run_is_recorded_and_dispatched_as_one(self, client, test_db, seeded):
        user, project = seeded
        send_task = MagicMock(return_value=MagicMock(id="celery-run"))
        resp = _run(client, user, {
            "project_id": project.id, "evaluation_configs": [CONFIG],
            "execution_mode": "batch",
        }, send_task=send_task)
        assert resp.status_code == 200, resp.text
        assert send_task.call_args.kwargs["kwargs"]["execution_mode"] == "batch"
        run = test_db.get(EvaluationRun, resp.json()["evaluation_id"])
        assert run.eval_metadata["execution_mode"] == "batch"

    def test_a_realtime_run_sends_no_mode(self, client, test_db, seeded):
        user, project = seeded
        send_task = MagicMock(return_value=MagicMock(id="celery-run"))
        resp = _run(client, user, {"project_id": project.id, "evaluation_configs": [CONFIG]},
                    send_task=send_task)
        assert resp.status_code == 200, resp.text
        assert "execution_mode" not in send_task.call_args.kwargs["kwargs"]
        run = test_db.get(EvaluationRun, resp.json()["evaluation_id"])
        assert run.eval_metadata["execution_mode"] == "realtime"

    @pytest.mark.parametrize(
        "extra",
        [{"execution_mode": "nightly"}, {"execution_mode": "batch", "outdated_only": True}],
    )
    def test_unknown_modes_and_batch_regrades_are_refused(self, client, seeded, extra):
        user, project = seeded
        send_task = MagicMock(return_value=MagicMock(id="celery-run"))
        resp = _run(client, user, {
            "project_id": project.id, "evaluation_configs": [CONFIG], **extra,
        }, send_task=send_task)
        assert resp.status_code == 422, resp.text
        send_task.assert_not_called()


@pytest.mark.integration
class TestInlineConfigsAreStored:
    def test_configs_of_a_run_on_an_unconfigured_project_are_saved(
        self, client, test_db, seeded
    ):
        user, project = seeded
        resp = _run(client, user, {
            "project_id": project.id,
            "evaluation_configs": [CONFIG],
            "model_ids": ["model-other"],
        })
        assert resp.status_code == 200, resp.text
        test_db.expire_all()
        stored = test_db.get(Project, project.id).evaluation_config
        assert [c["id"] for c in stored["evaluation_configs"]] == ["cfg-bleu"]

    def test_existing_configs_are_left_alone(self, client, test_db, seeded):
        user, project = seeded
        project.evaluation_config = {"evaluation_configs": [{**CONFIG, "id": "cfg-mine"}]}
        test_db.commit()
        resp = _run(client, user, {
            "project_id": project.id,
            "evaluation_configs": [CONFIG],
            "model_ids": ["model-other"],
        })
        assert resp.status_code == 200, resp.text
        test_db.expire_all()
        stored = test_db.get(Project, project.id).evaluation_config
        assert [c["id"] for c in stored["evaluation_configs"]] == ["cfg-mine"]

    def test_a_caller_without_admin_rights_starts_no_run_and_leaves_the_config(
        self, client, test_db, seeded
    ):
        # A public project's CONTRIBUTOR visitor used to pass the launch gate;
        # starting runs now administers the project, so the run is refused
        # and the project's configs stay as they are.
        _owner, project = seeded
        visitor = User(
            id=_uid(), username=f"pv-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
            name="Public visitor", is_superadmin=False, is_active=True, email_verified=True,
        )
        test_db.add(visitor)
        project.is_private = False
        project.is_public = True
        project.public_role = "CONTRIBUTOR"
        test_db.commit()

        resp = _run(client, visitor, {
            "project_id": project.id,
            "evaluation_configs": [CONFIG],
            "model_ids": ["model-other"],
        })
        assert resp.status_code == 403, resp.text
        test_db.expire_all()
        stored = test_db.get(Project, project.id).evaluation_config or {}
        assert not stored.get("evaluation_configs")


@pytest.mark.integration
class TestRunConfigSaveReMirrorsSheets:
    """A run that saves its configs on the project is a writer of the
    methods: when they all grade on their own scale, the sheets' task-data
    mirrors lose the Notenschlüssel the sheet was activated with."""

    @pytest.fixture
    def bleu_has_own_scale(self):
        from rubric_structure import register_own_scale_metric, unregister_own_scale_metric

        register_own_scale_metric(CONFIG["metric"])
        yield
        unregister_own_scale_metric(CONFIG["metric"])

    def test_own_scale_run_configs_drop_the_key(
        self, client, test_db, seeded, bleu_has_own_scale
    ):
        from project_models import TaskRubric
        from rubric_structure import (
            criteria_from_structure,
            mirror_rubric_into_task_data,
            normalize_structure,
        )

        user, project = seeded
        task = test_db.query(Task).filter(Task.project_id == project.id).one()
        structure = normalize_structure(
            {
                "version": 1,
                "nodes": [
                    {"id": "b", "level": 0, "kind": "step", "label": "I.", "title": "Rechtsweg", "max_score": 10},
                ],
            }
        )
        rubric = TaskRubric(
            id=_uid(), task_id=task.id, project_id=project.id, title="Bogen",
            criteria=criteria_from_structure(structure), total_points=10.0,
            structure=structure, source="human", status="active",
        )
        test_db.add(rubric)
        test_db.flush()
        mirror_rubric_into_task_data(task, rubric, {})
        test_db.commit()
        assert "NOTENSCHLÜSSEL" in task.data["bewertungsbogen"]
        task_id = task.id

        resp = _run(client, user, {
            "project_id": project.id,
            "evaluation_configs": [CONFIG],
            "model_ids": ["model-other"],
        })
        assert resp.status_code == 200, resp.text
        test_db.expire_all()
        mirror = test_db.get(Task, task_id).data["bewertungsbogen"]
        assert "NOTENSCHLÜSSEL" not in mirror
        assert "Rechtsweg" in mirror


def test_run_model_label():
    assert _run_model_label(["m"]) == "m"
    assert _run_model_label(["a", "b"]) == "unknown"
    assert _run_model_label([]) == "unknown"
