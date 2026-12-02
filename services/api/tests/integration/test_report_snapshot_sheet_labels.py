"""The report snapshot names the grading sheet behind every method's results
and flags a human-grading vs method comparison that rests on different sheets.

Seeds the situation of a project with two sheet-grading judge methods: a
human ``korrektur_custom`` grade and the first judge method rest on the sheet
of one generator, the second judge method on the sheet of another.
"""

import hashlib
import uuid
from datetime import datetime, timezone

import pytest

from models import EvaluationJudgeRun, EvaluationRun, LLMModel, TaskEvaluation, User
from project_models import Annotation, Project, Task, TaskRubric
from report_snapshot import build_report_snapshot

LUNA = "custom-luna"
QWEN = "custom-qwen"


def _uid() -> str:
    return str(uuid.uuid4())


async def _user(db):
    u = User(
        id=_uid(), username=f"u-{_uid()[:8]}", email=f"{_uid()[:8]}@example.com",
        name="Sheet User", pseudonym="Prüfling", use_pseudonym=True, is_superadmin=True,
        is_active=True, email_verified=True, created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _generators(db, *, public=True):
    for model_id, name in ((LUNA, "GPT-6 Luna"), (QWEN, "Qwen 4")):
        db.add(LLMModel(
            id=model_id, name=name, provider="custom", model_type="chat", capabilities=[],
            is_active=True, is_official=False, is_public=public, is_private=not public,
            base_url="https://models.example.org/v1", endpoint_model_name=name,
        ))
    await db.flush()


async def _seed(db, user, *, n_tasks=4):
    project = Project(
        id=_uid(), title="Two sheets", created_by=user.id,
        label_config='<View><Text name="text" value="$text"/></View>',
        evaluation_config={"evaluation_configs": [
            {"id": "cfg-human", "metric": "korrektur_custom", "display_name": "Korrektur", "enabled": True},
            {"id": "cfg-luna", "metric": "llm_judge_rubric", "display_name": "Luna", "enabled": True,
             "metric_parameters": {"judge_model": "judge-luna"}},
            {"id": "cfg-qwen", "metric": "llm_judge_rubric", "display_name": "Qwen", "enabled": True,
             "metric_parameters": {"judge_model": "judge-qwen"}},
        ]},
    )
    db.add(project)
    await db.flush()
    runs = {}
    for name, model_id in (("human", "human"), ("ai", "immediate")):
        er = EvaluationRun(
            id=_uid(), project_id=project.id, model_id=model_id, evaluation_type_ids=[name],
            metrics={}, status="completed", samples_evaluated=0, has_sample_results=True,
            created_by=user.id, created_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
            eval_metadata={"evaluation_type": "korrektur_custom"} if name == "human" else None,
        )
        db.add(er)
        runs[name] = er
    await db.flush()
    judge_runs = {}
    for key, er, judge in (("human", runs["human"], None), ("luna", runs["ai"], "judge-luna"),
                           ("qwen", runs["ai"], "judge-qwen")):
        jr = EvaluationJudgeRun(id=_uid(), evaluation_id=er.id, judge_model_id=judge, run_index=0, status="completed")
        db.add(jr)
        judge_runs[key] = jr
    await db.flush()
    for i in range(n_tasks):
        t = Task(id=_uid(), project_id=project.id, data={"text": f"t{i}"}, inner_id=i + 1, created_by=user.id)
        db.add(t)
        await db.flush()
        ann = Annotation(
            id=_uid(), task_id=t.id, project_id=project.id, completed_by=user.id,
            result=[{"from_name": "x", "to_name": "y", "type": "textarea", "value": {"text": ["a"]}}],
        )
        db.add(ann)
        sheets = {}
        for gen in (LUNA, QWEN):
            sheet = TaskRubric(
                id=_uid(), task_id=t.id, project_id=project.id,
                criteria={"a": {"name": "A", "max_score": 100}}, total_points=100, source="llm",
                generator_model_id=gen, status="active" if gen == LUNA else "candidate",
            )
            db.add(sheet)
            sheets[gen] = sheet
        await db.flush()
        for key, cfg, metric, er, sheet, value in (
            ("human", "cfg-human", "korrektur_custom", runs["human"], sheets[LUNA], 0.5 + i / 10),
            ("luna", "cfg-luna", "llm_judge_rubric", runs["ai"], sheets[LUNA], 0.6 + i / 10),
            ("qwen", "cfg-qwen", "llm_judge_rubric", runs["ai"], sheets[QWEN], 0.4 + i / 10),
        ):
            db.add(TaskEvaluation(
                id=_uid(), evaluation_id=er.id, judge_run_id=judge_runs[key].id, task_id=t.id,
                annotation_id=ann.id, field_name=f"{cfg}|a|b", evaluation_config_id=cfg,
                answer_type="text", ground_truth={"value": "r"}, prediction={"value": "h"},
                metrics={metric: {"value": value, "details": {"rubric_id": sheet.id}}}, passed=True,
            ))
    await db.flush()
    await db.commit()
    return project


async def _snapshot(db, project_id, **kw):
    return await db.run_sync(lambda s: build_report_snapshot(s, project_id, **kw))


@pytest.mark.integration
class TestSnapshotSheetLabels:
    @pytest.mark.asyncio
    async def test_every_config_names_its_sheet(self, async_test_db):
        user = await _user(async_test_db)
        await _generators(async_test_db)
        project = await _seed(async_test_db, user)

        snap = await _snapshot(async_test_db, project.id)

        sheets = {c["id"]: c.get("sheets") for c in snap["configs"]}
        assert [s["label"] for s in sheets["cfg-human"]] == ["GPT-6 Luna"]
        assert [s["label"] for s in sheets["cfg-luna"]] == ["GPT-6 Luna"]
        assert [s["label"] for s in sheets["cfg-qwen"]] == ["Qwen 4"]
        assert sheets["cfg-qwen"][0]["n"] == 4

    @pytest.mark.asyncio
    async def test_every_method_mean_carries_its_sheet(self, async_test_db):
        user = await _user(async_test_db)
        await _generators(async_test_db)
        project = await _seed(async_test_db, user)

        snap = await _snapshot(async_test_db, project.id)

        by_cfg = {s["config_id"]: s for s in snap["series"]}
        assert [s["label"] for s in by_cfg["cfg-qwen"]["sheets"]] == ["Qwen 4"]
        assert [s["label"] for s in by_cfg["cfg-human"]["sheets"]] == ["GPT-6 Luna"]

    @pytest.mark.asyncio
    async def test_human_vs_method_on_different_sheets_is_flagged(self, async_test_db):
        user = await _user(async_test_db)
        await _generators(async_test_db)
        project = await _seed(async_test_db, user)

        snap = await _snapshot(async_test_db, project.id)

        comparisons = {c["method_config_id"]: c for c in snap["sheet_comparisons"]}
        assert set(comparisons) == {"cfg-luna", "cfg-qwen"}
        assert comparisons["cfg-luna"]["cross_sheet"] is False
        assert comparisons["cfg-qwen"]["cross_sheet"] is True
        assert comparisons["cfg-qwen"]["human_config_id"] == "cfg-human"
        assert [s["label"] for s in comparisons["cfg-qwen"]["method_sheets"]] == ["Qwen 4"]
        assert [s["label"] for s in comparisons["cfg-qwen"]["human_sheets"]] == ["GPT-6 Luna"]

    @pytest.mark.asyncio
    async def test_private_generator_is_not_named_but_stays_distinct(self, async_test_db):
        """A private (BYOM) generator follows the hidden-model rule of every
        published report: no name and no id, still a different sheet."""
        user = await _user(async_test_db)
        await _generators(async_test_db, public=False)
        project = await _seed(async_test_db, user)

        snap = await _snapshot(async_test_db, project.id)

        text = repr(snap)
        assert "GPT-6 Luna" not in text and "Qwen 4" not in text
        assert LUNA not in text and QWEN not in text
        # A hash of the model id would let a reader test candidate ids.
        for model_id in (LUNA, QWEN):
            digest = hashlib.sha256(model_id.encode("utf-8")).hexdigest()
            assert digest[:8] not in text
        comparisons = {c["method_config_id"]: c for c in snap["sheet_comparisons"]}
        assert comparisons["cfg-qwen"]["cross_sheet"] is True
        assert comparisons["cfg-luna"]["cross_sheet"] is False
        assert comparisons["cfg-qwen"]["method_sheets"][0]["label"] is None
        assert comparisons["cfg-qwen"]["method_sheets"][0]["key"] != comparisons["cfg-qwen"]["human_sheets"][0]["key"]

        shown = await _snapshot(async_test_db, project.id, include_private_models=True)
        shown_sheets = {c["id"]: c["sheets"] for c in shown["configs"]}
        assert [s["label"] for s in shown_sheets["cfg-qwen"]] == ["Qwen 4"]

    @pytest.mark.asyncio
    async def test_deterministic_project_has_no_sheet_comparisons(self, async_test_db):
        user = await _user(async_test_db)
        project = Project(
            id=_uid(), title="Plain", created_by=user.id,
            label_config='<View><Text name="text" value="$text"/></View>',
        )
        async_test_db.add(project)
        await async_test_db.commit()

        snap = await _snapshot(async_test_db, project.id)

        assert snap["sheet_comparisons"] == []
