"""The statistics endpoint names the grading sheet behind a result and flags
comparisons across different sheets.

With two sheet-grading methods in one project (two ``llm_judge_rubric``
configs whose judges generate their own sheet) the human ``korrektur_custom``
grade rests on one of the two sheets. A correlation of the human grade with
the other method compares two different sheets; the statistics must say so.

Rows carry ``details.rubric_id``; the sheet's generator
(``task_rubrics.generator_model_id``) tells two sheets apart, and its name
comes from ``llm_models``.
"""

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import (
    EvaluationJudgeRun,
    EvaluationRun,
    LLMModel,
    TaskEvaluation,
    User,
)
from project_models import Annotation, Project, Task, TaskRubric

BASE = "/api/evaluations"

LUNA = "custom-luna"
QWEN = "custom-qwen"


def _uid():
    return str(uuid.uuid4())


@contextmanager
def _as_user(db_user: User):
    auth_user = AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=db_user.is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=db_user.created_at or datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


async def _seed_user(db):
    u = User(
        id=_uid(),
        username=f"sheet-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Sheet Labels User",
        hashed_password="hashed",
        is_superadmin=True,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _seed_generators(db):
    for model_id, name in ((LUNA, "GPT-6 Luna"), (QWEN, "Qwen 4")):
        existing = await db.get(LLMModel, model_id)
        if existing is None:
            db.add(
                LLMModel(
                    id=model_id,
                    name=name,
                    provider="custom",
                    model_type="chat",
                    capabilities=[],
                    is_active=True,
                    is_official=False,
                    base_url="https://models.example.org/v1",
                    endpoint_model_name=name,
                )
            )
    await db.flush()


async def _project(db, admin):
    p = Project(
        id=_uid(),
        title=f"Sheets {uuid.uuid4().hex[:6]}",
        created_by=admin.id,
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    db.add(p)
    await db.flush()
    return p


async def _task(db, project, admin_id, inner_id):
    t = Task(
        id=_uid(), project_id=project.id, data={"text": f"t{inner_id}"},
        inner_id=inner_id, created_by=admin_id,
    )
    db.add(t)
    await db.flush()
    return t


async def _rubric(db, project, task, generator, *, active=False):
    r = TaskRubric(
        id=_uid(),
        task_id=task.id,
        project_id=project.id,
        criteria={"a": {"name": "A", "max_score": 100}},
        total_points=100,
        source="llm",
        generator_model_id=generator,
        status="active" if active else "candidate",
    )
    db.add(r)
    await db.flush()
    return r


async def _annotation(db, project, task, user):
    a = Annotation(
        id=_uid(), task_id=task.id, project_id=project.id, completed_by=user.id,
        result=[{"from_name": "x", "to_name": "y", "type": "textarea", "value": {"text": ["a"]}}],
    )
    db.add(a)
    await db.flush()
    return a


async def _run(db, project, admin_id, *, model_id="immediate"):
    er = EvaluationRun(
        id=_uid(), project_id=project.id, model_id=model_id,
        evaluation_type_ids=["llm_judge_rubric"], metrics={}, status="completed",
        samples_evaluated=0, has_sample_results=True, created_by=admin_id,
        created_at=datetime.now(timezone.utc), completed_at=datetime.now(timezone.utc),
    )
    db.add(er)
    await db.flush()
    return er


async def _judge_run(db, er, judge_model_id=None):
    jr = EvaluationJudgeRun(
        id=_uid(), evaluation_id=er.id, judge_model_id=judge_model_id,
        run_index=0, status="completed",
    )
    db.add(jr)
    await db.flush()
    return jr


async def _row(db, er, jr, task, annotation, cfg_id, metric, value, rubric):
    te = TaskEvaluation(
        id=_uid(), evaluation_id=er.id, judge_run_id=jr.id, task_id=task.id,
        annotation_id=annotation.id, field_name=f"{cfg_id}|a|b",
        evaluation_config_id=cfg_id, answer_type="text",
        ground_truth={"value": "ref"}, prediction={"value": "hyp"},
        metrics={metric: {"value": value, "details": {"rubric_id": rubric.id}}},
        passed=True,
    )
    db.add(te)
    await db.flush()
    return te


async def _two_method_project(db, admin, *, n_tasks=5):
    """A project graded by a human (korrektur_custom) and two judge methods.

    The human and the Luna method grade on the Luna sheet of every task, the
    Qwen method on the Qwen sheet. Scores are chosen so the human tracks Luna
    exactly and Qwen loosely.
    """
    await _seed_generators(db)
    p = await _project(db, admin)
    human_run = await _run(db, p, admin.id, model_id="human")
    ai_run = await _run(db, p, admin.id)
    jr_h = await _judge_run(db, human_run)
    jr_l = await _judge_run(db, ai_run, "judge-luna")
    jr_q = await _judge_run(db, ai_run, "judge-qwen")
    human = [0.2, 0.4, 0.6, 0.8, 0.5]
    qwen = [0.9, 0.1, 0.5, 0.3, 0.7]
    for i in range(n_tasks):
        t = await _task(db, p, admin.id, i + 1)
        ann = await _annotation(db, p, t, admin)
        luna_sheet = await _rubric(db, p, t, LUNA, active=True)
        qwen_sheet = await _rubric(db, p, t, QWEN)
        await _row(db, human_run, jr_h, t, ann, "cfg-human", "korrektur_custom", human[i], luna_sheet)
        await _row(db, ai_run, jr_l, t, ann, "cfg-luna", "llm_judge_rubric", human[i], luna_sheet)
        await _row(db, ai_run, jr_q, t, ann, "cfg-qwen", "llm_judge_rubric", qwen[i], qwen_sheet)
    await db.commit()
    return p


@pytest.mark.integration
class TestCorrelationAcrossSheets:
    @pytest.mark.asyncio
    async def test_correlation_is_per_method_pair_and_labels_cross_sheet(
        self, async_test_client, async_test_db
    ):
        """Human vs Luna rest on one sheet, human vs Qwen on two: the response
        carries one correlation per pair of methods with the sheet of each
        side and the cross-sheet flag (still showing the number)."""
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                },
            )
        assert resp.status_code == 200, resp.text
        pairs = resp.json().get("correlation_pairs") or []
        by_cfgs = {(p_["config_a"], p_["config_b"]): p_ for p_ in pairs}

        human_luna = by_cfgs[("cfg-human", "cfg-luna")]
        assert human_luna["cross_sheet"] is False
        assert human_luna["n"] == 5
        assert human_luna["r"] == pytest.approx(1.0)
        assert [s["key"] for s in human_luna["sheets_a"]] == [LUNA]
        assert [s["label"] for s in human_luna["sheets_b"]] == ["GPT-6 Luna"]

        human_qwen = by_cfgs[("cfg-human", "cfg-qwen")]
        assert human_qwen["cross_sheet"] is True
        assert human_qwen["r"] is not None and abs(human_qwen["r"]) < 0.99
        assert [s["label"] for s in human_qwen["sheets_a"]] == ["GPT-6 Luna"]
        assert [s["label"] for s in human_qwen["sheets_b"]] == ["Qwen 4"]

    @pytest.mark.asyncio
    async def test_matrix_cell_is_flagged_when_any_method_pair_is_cross_sheet(
        self, async_test_client, async_test_db
    ):
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                },
            )
        assert resp.status_code == 200, resp.text
        flags = resp.json().get("correlation_cross_sheet") or {}
        assert flags["korrektur_custom"]["llm_judge_rubric"] is True
        assert flags["llm_judge_rubric"]["korrektur_custom"] is True

    @pytest.mark.asyncio
    async def test_matrix_cell_pairs_methods_by_task_not_by_position(
        self, async_test_client, async_test_db
    ):
        """The human grade has 5 rows, the two judge methods 10: the matrix
        cell lines the values up by task and subject (5 + 5 matched pairs),
        where pairing by position gave nothing for lists of unequal length."""
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                },
            )
        assert resp.status_code == 200, resp.text
        cell = resp.json()["correlations"]["korrektur_custom"]["llm_judge_rubric"]
        # Only the same-sheet pair (human vs Luna, 5 matched tasks) is pooled;
        # Luna tracks the human exactly. Pooling the cross-sheet Qwen pair as
        # well would pull r below 1.
        assert cell == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_matrix_cell_with_only_cross_sheet_pairs_is_empty_and_flagged(
        self, async_test_client, async_test_db
    ):
        """Scoped to the human and Qwen methods, every pair behind the cell
        is cross-sheet: the cell has no pooled value, is flagged, and the
        per-pair table still carries the labelled value."""
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                    "evaluation_config_ids": ["cfg-human", "cfg-qwen"],
                },
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["correlations"]["korrektur_custom"]["llm_judge_rubric"] is None
        assert body["correlation_cross_sheet"]["korrektur_custom"]["llm_judge_rubric"] is True
        assert [p_["cross_sheet"] for p_ in body["correlation_pairs"]] == [True]
        assert body["correlation_pairs"][0]["r"] is not None

    @pytest.mark.asyncio
    async def test_cross_sheet_pair_too_small_for_the_table_does_not_flag_the_cell(
        self, async_test_client, async_test_db
    ):
        """A cross-sheet pair with 2 shared tasks is not in the per-pair
        table, so the matrix must not point the reader there for it."""
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin, n_tasks=2)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                    "evaluation_config_ids": ["cfg-human", "cfg-qwen"],
                },
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert not body.get("correlation_pairs")
        flags = body.get("correlation_cross_sheet") or {}
        assert flags.get("korrektur_custom", {}).get("llm_judge_rubric") is not True

    @pytest.mark.asyncio
    async def test_single_sheet_comparison_is_not_flagged(
        self, async_test_client, async_test_db
    ):
        """Scoped to the human and Luna methods only, nothing is cross-sheet."""
        admin = await _seed_user(async_test_db)
        p = await _two_method_project(async_test_db, admin)

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={
                    "metrics": ["korrektur_custom", "llm_judge_rubric"],
                    "aggregation": "overall",
                    "methods": ["correlation"],
                    "evaluation_config_ids": ["cfg-human", "cfg-luna"],
                },
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        flags = body.get("correlation_cross_sheet") or {}
        assert flags["korrektur_custom"]["llm_judge_rubric"] is False
        assert [p_["cross_sheet"] for p_ in body["correlation_pairs"]] == [False]


@pytest.mark.integration
class TestJudgeAgreementAcrossSheets:
    @pytest.mark.asyncio
    async def test_agreement_names_the_sheet_and_never_pools_two_generators(
        self, async_test_client, async_test_db
    ):
        """One method whose rows rest on two generators (the active sheet
        changed between runs) is agreement-compared per generator, each group
        names its sheet."""
        admin = await _seed_user(async_test_db)
        await _seed_generators(async_test_db)
        p = await _project(async_test_db, admin)
        er = await _run(async_test_db, p, admin.id)
        jr_a = await _judge_run(async_test_db, er, "judge-a")
        jr_b = await _judge_run(async_test_db, er, "judge-b")
        scores = [(0.2, 0.3), (0.4, 0.5), (0.6, 0.5), (0.8, 0.9)]
        for i, (a, b) in enumerate(scores):
            t = await _task(async_test_db, p, admin.id, i + 1)
            ann = await _annotation(async_test_db, p, t, admin)
            generator = LUNA if i < 2 else QWEN
            sheet = await _rubric(async_test_db, p, t, generator, active=True)
            await _row(async_test_db, er, jr_a, t, ann, "cfg-x", "llm_judge_rubric", a, sheet)
            await _row(async_test_db, er, jr_b, t, ann, "cfg-x", "llm_judge_rubric", b, sheet)
        await async_test_db.commit()

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={"metrics": ["llm_judge_rubric"], "aggregation": "model", "methods": ["ci"]},
            )
        assert resp.status_code == 200, resp.text
        agreement = resp.json().get("judge_agreement_by_model_metric") or {}
        by_sheet = {
            tuple(s["key"] for s in entry["sheets"]): entry
            for entry in agreement.values()
            if entry.get("sheets")
        }
        assert set(by_sheet) == {(LUNA,), (QWEN,)}, agreement
        assert by_sheet[(LUNA,)]["n_items"] == 2
        assert by_sheet[(QWEN,)]["n_items"] == 2
        assert by_sheet[(LUNA,)]["sheets"][0]["label"] == "GPT-6 Luna"

    @pytest.mark.asyncio
    async def test_agreement_of_a_single_sheet_keeps_its_key_and_gains_a_label(
        self, async_test_client, async_test_db
    ):
        admin = await _seed_user(async_test_db)
        await _seed_generators(async_test_db)
        p = await _project(async_test_db, admin)
        er = await _run(async_test_db, p, admin.id)
        jr_a = await _judge_run(async_test_db, er, "judge-a")
        jr_b = await _judge_run(async_test_db, er, "judge-b")
        for i in range(3):
            t = await _task(async_test_db, p, admin.id, i + 1)
            ann = await _annotation(async_test_db, p, t, admin)
            sheet = await _rubric(async_test_db, p, t, LUNA, active=True)
            await _row(async_test_db, er, jr_a, t, ann, "cfg-x", "llm_judge_rubric", 0.2 + i / 10, sheet)
            await _row(async_test_db, er, jr_b, t, ann, "cfg-x", "llm_judge_rubric", 0.3 + i / 10, sheet)
        await async_test_db.commit()

        with _as_user(admin):
            resp = await async_test_client.post(
                f"{BASE}/projects/{p.id}/statistics",
                json={"metrics": ["llm_judge_rubric"], "aggregation": "model", "methods": ["ci"]},
            )
        assert resp.status_code == 200, resp.text
        agreement = resp.json().get("judge_agreement_by_model_metric") or {}
        assert len(agreement) == 1
        (key, entry), = agreement.items()
        assert key.count("|") == 2 and key.endswith("|cfg-x|llm_judge_rubric")
        assert [s["label"] for s in entry["sheets"]] == ["GPT-6 Luna"]
