"""The sample endpoints return the full answer and reference.

The evaluation worker stored a row's ``prediction`` and ``ground_truth`` cut
to 1,000 characters while the score was computed on the full text, so every
long answer looked cut off on the evaluation result page. The rows written
before the worker kept the full text are read back in full from the graded
generation (or annotation) and the task data.
"""

import uuid
from datetime import datetime, timezone

import pytest

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    Generation,
    LLMModel,
    ResponseGeneration,
    TaskEvaluation,
    User,
)
from project_models import Annotation, Project, Task

MODEL = "custom-fulltext-0001"
ANSWER = "Gutachten. " + "Der Verweis war rechtmäßig, weil A handelte. " * 130
MUSTER = "Musterlösung. " + "X ist strafbar gemäß § 223 StGB. " * 600
CONFIG = "cfg-judge"


def _uid():
    return str(uuid.uuid4())


async def _seed(db, *, prediction=None, ground_truth=None, response=ANSWER):
    """A generation graded by a judge row whose texts are stored cut, as the
    worker stored them before (``str(value)[:1000]``)."""
    user = User(
        id=_uid(), username=f"ft-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Viewer", is_superadmin=True, is_active=True, email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    if await db.get(LLMModel, MODEL) is None:
        db.add(LLMModel(
            id=MODEL, name="Fulltext custom", provider="custom", model_type="chat",
            capabilities=["text_generation"], is_official=False, is_public=True,
            base_url="http://gpu.example.org:40001/v1", endpoint_model_name="ft",
        ))
    await db.flush()
    project = Project(
        id=_uid(), title="Fulltext", created_by=user.id,
        evaluation_config={"evaluation_configs": [{
            "id": CONFIG, "metric": "llm_judge_falloesung",
            "prediction_fields": ["__all_model__"],
            "reference_fields": ["task.musterloesung"],
        }]},
    )
    db.add(project)
    await db.flush()
    task = Task(
        id=_uid(), project_id=project.id, inner_id=1,
        data={"aufgabe": "Prüfen Sie.", "musterloesung": MUSTER},
    )
    db.add(task)
    await db.flush()
    job = ResponseGeneration(
        id=_uid(), project_id=project.id, task_id=task.id, model_id=MODEL,
        status="completed", created_by=user.id,
    )
    db.add(job)
    await db.flush()
    gen = Generation(
        id=_uid(), generation_id=job.id, task_id=task.id, model_id=MODEL,
        case_data="{}", response_content=response, status="completed",
    )
    db.add(gen)
    run = EvaluationRun(
        id=_uid(), project_id=project.id, model_id=MODEL,
        evaluation_type_ids=["llm_judge_falloesung"], metrics={}, status="completed",
        created_by=user.id, eval_metadata={"evaluation_type": "evaluation"},
    )
    db.add(run)
    await db.flush()
    judge_run = EvaluationJudgeRun(
        id=_uid(), evaluation_id=run.id, judge_model_id="gpt-judge", run_index=0,
        status="completed",
    )
    db.add(judge_run)
    await db.flush()
    row = TaskEvaluation(
        id=_uid(), evaluation_id=run.id, judge_run_id=judge_run.id, task_id=task.id,
        generation_id=gen.id, evaluation_config_id=CONFIG,
        field_name=f"{CONFIG}|__all_model__|task.musterloesung", answer_type="text",
        ground_truth=MUSTER[:1000] if ground_truth is None else ground_truth,
        prediction=ANSWER[:1000] if prediction is None else prediction,
        metrics={"llm_judge_falloesung": {"value": 0.39, "method": "llm_judge_falloesung"}},
        passed=True, created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    await db.commit()
    return user, run, task, row


def _as(user):
    app.dependency_overrides[require_user] = lambda: AuthUser(
        id=user.id, username=user.username, email=user.email, name=user.name,
        is_superadmin=True, is_active=True, email_verified=True,
        created_at=datetime.now(timezone.utc),
    )


async def _samples(client, user, run):
    _as(user)
    try:
        resp = await client.get(f"/api/evaluations/{run.id}/samples")
    finally:
        app.dependency_overrides.pop(require_user, None)
    assert resp.status_code == 200, resp.text
    (item,) = resp.json()["items"]
    return item


async def _sample_result(client, user, task_id, model_id):
    _as(user)
    try:
        resp = await client.get(
            "/api/evaluations/sample-result",
            params={"task_id": task_id, "model_id": model_id},
        )
    finally:
        app.dependency_overrides.pop(require_user, None)
    assert resp.status_code == 200, resp.text
    (item,) = resp.json()["results"]
    return item


@pytest.mark.integration
class TestSampleEndpointsReturnFullText:
    @pytest.mark.asyncio
    async def test_samples_return_the_full_answer_and_reference(
        self, async_test_client, async_test_db
    ):
        user, run, _, _ = await _seed(async_test_db)
        item = await _samples(async_test_client, user, run)
        assert len(ANSWER) > 1000 and len(MUSTER) > 1000
        assert item["prediction"] == ANSWER
        assert item["ground_truth"] == MUSTER
        assert item["prediction_cut"] is False
        assert item["ground_truth_cut"] is False

    @pytest.mark.asyncio
    async def test_sample_result_returns_the_full_answer_and_reference(
        self, async_test_client, async_test_db
    ):
        user, _, task, _ = await _seed(async_test_db)
        item = await _sample_result(async_test_client, user, task.id, MODEL)
        assert item["prediction"] == ANSWER
        assert item["ground_truth"] == MUSTER

    @pytest.mark.asyncio
    async def test_a_row_stored_in_full_comes_back_as_stored(
        self, async_test_client, async_test_db
    ):
        user, run, _, _ = await _seed(async_test_db, prediction=ANSWER, ground_truth=MUSTER)
        item = await _samples(async_test_client, user, run)
        assert item["prediction"] == ANSWER
        assert item["ground_truth"] == MUSTER

    @pytest.mark.asyncio
    async def test_a_source_changed_since_grading_keeps_the_stored_copy(
        self, async_test_client, async_test_db
    ):
        """A generation re-parsed or edited since the grading is not the text
        that was graded: the stored copy stays rather than a different text."""
        user, run, _, _ = await _seed(async_test_db, response="Neue Antwort. " * 200)
        item = await _samples(async_test_client, user, run)
        assert item["prediction"] == ANSWER[:1000]
        assert item["prediction_cut"] is True
        assert item["ground_truth"] == MUSTER
        assert item["ground_truth_cut"] is False

    @pytest.mark.asyncio
    async def test_sample_result_flags_a_kept_cut_copy(
        self, async_test_client, async_test_db
    ):
        user, _, task, _ = await _seed(async_test_db, response="Neue Antwort. " * 200)
        task.data = {"aufgabe": "Prüfen Sie.", "musterloesung": "Neue Musterlösung. " * 80}
        await async_test_db.commit()
        item = await _sample_result(async_test_client, user, task.id, MODEL)
        assert item["prediction"] == ANSWER[:1000]
        assert item["ground_truth"] == MUSTER[:1000]
        assert item["prediction_cut"] is True
        assert item["ground_truth_cut"] is True

    @pytest.mark.asyncio
    async def test_a_whole_answer_of_exactly_1000_characters_is_not_flagged(
        self, async_test_client, async_test_db
    ):
        """A text that happens to be 1,000 characters long and matches its
        source as a whole was never cut."""
        whole = ("Kurze Antwort. " * 100)[:1000]
        user, run, _, _ = await _seed(async_test_db, prediction=whole, response=whole)
        item = await _samples(async_test_client, user, run)
        assert item["prediction"] == whole
        assert item["prediction_cut"] is False

    @pytest.mark.asyncio
    async def test_a_reference_read_from_a_ground_truth_annotation_comes_back_in_full(
        self, async_test_client, async_test_db
    ):
        """The worker reads a reference field that is not a task field from
        the task's annotation; the full reference is read back from there."""
        user, run, task, row = await _seed(async_test_db)
        async_test_db.add(Annotation(
            id=_uid(), task_id=task.id, project_id=task.project_id,
            completed_by=user.id, was_cancelled=False,
            result=[{
                "from_name": "musterloesung", "to_name": "text", "type": "textarea",
                "value": {"text": [MUSTER]},
            }],
        ))
        task.data = {"aufgabe": "Prüfen Sie."}
        row.field_name = f"{CONFIG}|__all_model__|musterloesung"
        await async_test_db.commit()
        item = await _samples(async_test_client, user, run)
        assert item["ground_truth"] == MUSTER
        assert item["ground_truth_cut"] is False
        item = await _sample_result(async_test_client, user, task.id, MODEL)
        assert item["ground_truth"] == MUSTER
        assert item["ground_truth_cut"] is False

    @pytest.mark.asyncio
    async def test_an_annotation_row_returns_the_full_submitted_answer(
        self, async_test_client, async_test_db
    ):
        user, run, task, row = await _seed(async_test_db)
        annotation = Annotation(
            id=_uid(), task_id=task.id, project_id=task.project_id,
            completed_by=user.id, was_cancelled=False,
            result=[{
                "from_name": "loesung", "to_name": "text", "type": "textarea",
                "value": {"text": [ANSWER]},
            }],
        )
        async_test_db.add(annotation)
        await async_test_db.flush()
        row.generation_id = None
        row.annotation_id = annotation.id
        row.field_name = f"{CONFIG}|human:loesung|task.musterloesung"
        await async_test_db.commit()
        item = await _samples(async_test_client, user, run)
        assert item["prediction"] == ANSWER
        assert item["ground_truth"] == MUSTER


class _AnnotatingPackage:
    """Stand-in for an overlay that adds a value per sample row."""

    def __init__(self, hook):
        self._hook = hook

    def get_hooks(self):
        return {"sample_row_annotations": self._hook}


@pytest.mark.integration
class TestSamplesCarryExtensionValues:
    """The samples endpoint passes each row the values an extension package
    adds (hook ``sample_row_annotations``), e.g. the extended grading
    review's state, so the table cell shows what the review page shows."""

    @pytest.mark.asyncio
    async def test_the_hook_answer_lands_on_the_row(
        self, async_test_client, async_test_db, monkeypatch
    ):
        import extensions

        user, run, _, row = await _seed(async_test_db)
        seen = {}

        def hook(db, run_arg, rows):
            seen["run"] = run_arg.id
            seen["rows"] = [r.id for r in rows]
            # The rows are usable on the sync side of the session.
            return {r.id: {"review_state": "confirmed" if r.passed else "open"} for r in rows}

        monkeypatch.setattr(extensions, "_extended", _AnnotatingPackage(hook))
        item = await _samples(async_test_client, user, run)
        assert item["extensions"] == {"review_state": "confirmed"}
        assert seen == {"run": run.id, "rows": [row.id]}

    @pytest.mark.asyncio
    async def test_without_a_package_the_field_is_null(
        self, async_test_client, async_test_db, monkeypatch
    ):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        user, run, _, _ = await _seed(async_test_db)
        item = await _samples(async_test_client, user, run)
        assert item["extensions"] is None

    @pytest.mark.asyncio
    async def test_a_failing_hook_leaves_the_table_working(
        self, async_test_client, async_test_db, monkeypatch
    ):
        import extensions

        def hook(db, run_arg, rows):
            raise RuntimeError("hook exploded")

        monkeypatch.setattr(extensions, "_extended", _AnnotatingPackage(hook))
        user, run, _, _ = await _seed(async_test_db)
        item = await _samples(async_test_client, user, run)
        assert item["extensions"] is None
        assert item["prediction"] == ANSWER
