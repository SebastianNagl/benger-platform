"""Unit tests for the /api/runs single-run inventory router.

Covers the pure metadata-extraction helpers and the permission-filtering /
404 / 403 branches of the (async) handlers. The router was migrated to the
async DB lane, so the handler-level tests call the coroutine handlers with a
real ``async_test_db`` AsyncSession (seeding the rows they need) and patch the
async access helper to drive the accessibility branch — ``db.query`` Mocks no
longer model the ``await db.execute(...)`` surface the handlers use.
"""

import uuid
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import pytest

from auth_module.models import User as AuthUser
from models import ResponseGeneration, User
from project_models import Project, Task


def _uid() -> str:
    return str(uuid.uuid4())


def _auth_user(is_superadmin: bool = False, user_id: str = "u1"):
    return AuthUser(
        id=user_id,
        username="runs-unit",
        email="runs-unit@test.com",
        name="Runs Unit",
        is_superadmin=is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )


def _make_request():
    request = Mock()
    request.state.organization_context = "private"
    request.state.principal = None
    return request


async def _seed_user(db):
    u = User(
        id=_uid(),
        username=f"u-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name="Runs Unit User",
        is_superadmin=False,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _seed_project(db, creator):
    proj = Project(
        id=_uid(),
        title=f"Runs Unit {uuid.uuid4().hex[:6]}",
        created_by=creator.id,
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    db.add(proj)
    await db.flush()
    return proj


async def _seed_generation(db, project, *, model_id="gpt-4o", status="completed"):
    task = Task(
        id=_uid(),
        project_id=project.id,
        inner_id=1,
        data={"text": "t"},
        created_by=project.created_by,
        updated_by=project.created_by,
    )
    db.add(task)
    await db.flush()
    rg = ResponseGeneration(
        id=_uid(),
        project_id=project.id,
        task_id=task.id,
        model_id=model_id,
        status=status,
        created_by=project.created_by,
    )
    db.add(rg)
    await db.flush()
    return rg


# ---------------------------------------------------------------------------
# list_runs — permission filtering
# ---------------------------------------------------------------------------


class TestListRunsPermissionFilter:
    @pytest.mark.asyncio
    @patch("routers.runs.get_accessible_project_ids_async")
    @patch("routers.runs.check_project_accessible_async")
    async def test_evaluation_tab_filters_inaccessible_projects(
        self, mock_access, mock_listed, async_test_db
    ):
        """Non-superadmin must not see runs from projects they can't access."""
        from routers.runs import list_runs


        from models import EvaluationRun

        creator = await _seed_user(async_test_db)
        proj_a = await _seed_project(async_test_db, creator)
        proj_b = await _seed_project(async_test_db, creator)
        er_a = EvaluationRun(
            id=_uid(),
            project_id=proj_a.id,
            model_id="gpt-4o",
            evaluation_type_ids=["accuracy"],
            metrics={"accuracy": 0.9},
            status="completed",
            samples_evaluated=5,
            eval_metadata={"evaluation_configs": [{"metric": "accuracy"}]},
            created_by=creator.id,
        )
        er_b = EvaluationRun(
            id=_uid(),
            project_id=proj_b.id,
            model_id="gpt-4o",
            evaluation_type_ids=["accuracy"],
            metrics={"accuracy": 0.9},
            status="completed",
            samples_evaluated=5,
            eval_metadata={"evaluation_configs": [{"metric": "accuracy"}]},
            created_by=creator.id,
        )
        async_test_db.add_all([er_a, er_b])
        await async_test_db.commit()

        # Both are listed for the user, but the check forbids proj_b.
        async def _listed(db, user):
            return [proj_a.id, proj_b.id]

        async def _access(db, user, pid):
            return pid == proj_a.id

        mock_listed.side_effect = _listed
        mock_access.side_effect = _access

        resp = await list_runs(
            request=_make_request(),
            type="evaluation",
            project_id=None,
            status_filter=None,
            page=1,
            page_size=200,
            current_user=_auth_user(is_superadmin=False),
            db=async_test_db,
        )

        item_ids = {it.id for it in resp.items}
        assert er_a.id in item_ids
        assert er_b.id not in item_ids
        # The filter is part of the query: total counts the listed runs only.
        assert resp.total == len(resp.items)

    @pytest.mark.asyncio
    @patch("routers.runs.get_accessible_project_ids_async")
    @patch("routers.runs.check_project_accessible_async")
    async def test_generation_tab_filters_inaccessible_projects(
        self, mock_access, mock_listed, async_test_db
    ):
        from routers.runs import list_runs


        creator = await _seed_user(async_test_db)
        proj_a = await _seed_project(async_test_db, creator)
        proj_b = await _seed_project(async_test_db, creator)
        gen_a = await _seed_generation(async_test_db, proj_a)
        gen_b = await _seed_generation(async_test_db, proj_b)
        await async_test_db.commit()

        async def _listed(db, user):
            return [proj_a.id, proj_b.id]

        async def _access(db, user, pid):
            return pid == proj_a.id

        mock_listed.side_effect = _listed
        mock_access.side_effect = _access

        resp = await list_runs(
            request=_make_request(),
            type="generation",
            project_id=None,
            status_filter=None,
            page=1,
            page_size=200,
            current_user=_auth_user(is_superadmin=False),
            db=async_test_db,
        )

        item_ids = {it.id for it in resp.items}
        assert gen_a.id in item_ids
        assert gen_b.id not in item_ids

    @pytest.mark.asyncio
    @patch("routers.runs.check_project_accessible_async")
    async def test_checks_only_projects_the_user_may_reach(
        self, mock_access, async_test_db
    ):
        """A member is checked only on the projects they may reach (their own,
        the public ones, their listed ones), not on every project with runs."""
        from routers.runs import list_runs

        member = await _seed_user(async_test_db)
        stranger = await _seed_user(async_test_db)
        own = await _seed_project(async_test_db, member)
        public = await _seed_project(async_test_db, stranger)
        public.is_public = True
        public.public_role = "ANNOTATOR"
        others = [await _seed_project(async_test_db, stranger) for _ in range(3)]
        own_gen = await _seed_generation(async_test_db, own)
        public_gen = await _seed_generation(async_test_db, public)
        for p in others:
            await _seed_generation(async_test_db, p)
        await async_test_db.commit()

        async def _access(db, user, pid):
            return True

        mock_access.side_effect = _access

        resp = await list_runs(
            request=_make_request(),
            type="generation",
            project_id=None,
            status_filter=None,
            page=1,
            page_size=200,
            current_user=_auth_user(is_superadmin=False, user_id=member.id),
            db=async_test_db,
        )

        checked = {c.args[2] for c in mock_access.call_args_list}
        assert checked == {own.id, public.id}
        assert {it.id for it in resp.items} == {own_gen.id, public_gen.id}
        assert resp.total == 2


# ---------------------------------------------------------------------------
# get_generation_run — 403 on inaccessible project / 404 on missing
# ---------------------------------------------------------------------------


class TestGetGenerationRunPermission:
    @pytest.mark.asyncio
    @patch("routers.runs.check_project_accessible_async", return_value=False)
    async def test_returns_403_when_project_inaccessible(
        self, _mock_access, async_test_db
    ):
        from fastapi import HTTPException

        from routers.runs import get_generation_run

        creator = await _seed_user(async_test_db)
        proj = await _seed_project(async_test_db, creator)
        rg = await _seed_generation(async_test_db, proj)
        await async_test_db.commit()

        with pytest.raises(HTTPException) as exc:
            await get_generation_run(
                generation_id=rg.id,
                current_user=_auth_user(is_superadmin=False),
                db=async_test_db,
            )
        assert exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_returns_404_when_generation_missing(self, async_test_db):
        from fastapi import HTTPException

        from routers.runs import get_generation_run

        with pytest.raises(HTTPException) as exc:
            await get_generation_run(
                generation_id="missing-" + _uid(),
                current_user=_auth_user(),
                db=async_test_db,
            )
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Helpers — judge model + metric extraction (pure, no DB)
# ---------------------------------------------------------------------------


class TestExtractJudgeModels:
    def test_extracts_from_new_judges_shape(self):
        from evaluation_run_models import run_judge_model_ids

        meta = {
            "evaluation_configs": [
                {
                    "metric": "llm_judge_classic",
                    "metric_parameters": {
                        "judges": [
                            {"judge_model_id": "gpt-4o", "runs": 2},
                            {"judge_model_id": "claude-3-7", "runs": 1},
                        ]
                    },
                }
            ]
        }
        assert run_judge_model_ids(meta) == ["gpt-4o", "claude-3-7"]

    def test_falls_back_to_legacy_judge_model(self):
        from evaluation_run_models import run_judge_model_ids

        meta = {
            "evaluation_configs": [
                {
                    "metric": "llm_judge_falloesung",
                    "metric_parameters": {"judge_model": "gpt-4o-mini"},
                }
            ]
        }
        assert run_judge_model_ids(meta) == ["gpt-4o-mini"]

    def test_dedupes_across_configs(self):
        from evaluation_run_models import run_judge_model_ids

        meta = {
            "evaluation_configs": [
                {
                    "metric": "llm_judge_helpfulness",
                    "metric_parameters": {
                        "judges": [{"judge_model_id": "gpt-4o", "runs": 1}]
                    },
                },
                {
                    "metric": "llm_judge_correctness",
                    "metric_parameters": {
                        "judges": [{"judge_model_id": "gpt-4o", "runs": 1}]
                    },
                },
            ]
        }
        assert run_judge_model_ids(meta) == ["gpt-4o"]

    def test_empty_metadata_returns_empty(self):
        from evaluation_run_models import run_judge_model_ids

        assert run_judge_model_ids(None) == []
        assert run_judge_model_ids({}) == []
        assert run_judge_model_ids({"evaluation_configs": []}) == []


class TestEvaluationSummarySamplesErrored:
    """The run list shows how many samples of a run ended in an error row."""

    def _row(self, **overrides):
        from types import SimpleNamespace

        values = dict(
            id="ev-1",
            project_id="p1",
            status="completed",
            created_at=None,
            completed_at=None,
            created_by="u1",
            error_message=None,
            model_id="unknown",
            samples_evaluated=13,
            eval_metadata={"samples_failed": 2, "samples_errored": 1},
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_carries_the_error_row_count_not_the_below_threshold_count(self):
        from routers.runs import _evaluation_to_summary

        summary = _evaluation_to_summary(self._row(), {})
        assert summary.samples_errored == 1
        assert summary.samples_evaluated == 13

    def test_below_threshold_samples_alone_give_no_count(self):
        from routers.runs import _evaluation_to_summary

        summary = _evaluation_to_summary(
            self._row(eval_metadata={"samples_failed": 2, "samples_passed": 11}), {}
        )
        assert summary.samples_errored is None

    @pytest.mark.parametrize(
        "meta", [None, {}, {"samples_errored": "2"}, {"samples_errored": True}]
    )
    def test_unrecorded_or_malformed_count_is_none(self, meta):
        from routers.runs import _samples_errored

        assert _samples_errored(meta) is None


# ---------------------------------------------------------------------------
# list_runs — model names, judges of a grading on submit, submissions
# ---------------------------------------------------------------------------


class TestListRunsModelNames:
    """The list names custom models as the run page does (``LLMModel.name``),
    takes a grading on submit's judge from its judge runs (its configs carry
    only ids) and names submissions as the target of a run over them."""

    @pytest.mark.asyncio
    async def test_names_judges_and_targets(self, async_test_db):
        from models import EvaluationJudgeRun, EvaluationRun, LLMModel
        from routers.runs import list_runs

        creator = await _seed_user(async_test_db)
        proj = await _seed_project(async_test_db, creator)
        qwen = f"custom-{_uid()}"
        async_test_db.add(
            LLMModel(
                id=qwen,
                name="Campus LLM - Qwen3.8-27B",
                provider="Custom",
                model_type="chat",
                capabilities=["text_generation"],
                is_active=True,
                is_official=False,
                created_by=creator.id,
                base_url="https://llm.example.org/v1",
                endpoint_model_name="qwen3.8-27b",
            )
        )
        batch = EvaluationRun(
            id=_uid(),
            project_id=proj.id,
            model_id="unknown",
            evaluation_type_ids=["llm_judge_rubric"],
            metrics={},
            status="completed",
            samples_evaluated=1,
            eval_metadata={
                "evaluation_type": "evaluation",
                "evaluated_model_ids": [],
                "ann_cells_dispatched": 1,
                "evaluation_configs": [
                    {
                        "metric": "llm_judge_rubric",
                        "metric_parameters": {
                            "judges": [{"judge_model_id": qwen, "runs": 1}]
                        },
                    }
                ],
            },
            created_by=creator.id,
            created_at=datetime(2026, 12, 3, 7, 0, tzinfo=timezone.utc),
        )
        on_submit = EvaluationRun(
            id=_uid(),
            project_id=proj.id,
            model_id="immediate",
            evaluation_type_ids=["llm_judge_rubric"],
            metrics={},
            status="completed",
            samples_evaluated=1,
            eval_metadata={
                "evaluation_type": "immediate",
                "configs": [{"id": "rubric", "metric": "llm_judge_rubric"}],
            },
            created_by=creator.id,
            created_at=datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc),
        )
        unlisted = EvaluationRun(
            id=_uid(),
            project_id=proj.id,
            model_id="gpt-unlisted",
            evaluation_type_ids=["accuracy"],
            metrics={},
            status="completed",
            samples_evaluated=1,
            eval_metadata={"evaluation_type": "evaluation", "gen_cells_dispatched": 1},
            created_by=creator.id,
            created_at=datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc),
        )
        async_test_db.add_all([batch, on_submit, unlisted])
        await async_test_db.flush()
        async_test_db.add(
            EvaluationJudgeRun(
                id=_uid(),
                evaluation_id=on_submit.id,
                judge_model_id=qwen,
                run_index=0,
                status="completed",
            )
        )
        await async_test_db.commit()

        resp = await list_runs(
            request=_make_request(),
            type="evaluation",
            project_id=proj.id,
            status_filter=None,
            page=1,
            page_size=25,
            current_user=_auth_user(is_superadmin=True),
            db=async_test_db,
        )
        by_id = {item.id: item for item in resp.items}

        assert by_id[batch.id].judge_models == [qwen]
        assert by_id[batch.id].model_names == {qwen: "Campus LLM - Qwen3.8-27B"}
        assert by_id[batch.id].graded_submissions is True

        # The grading on submit's judge comes from its judge run.
        assert by_id[on_submit.id].judge_models == [qwen]
        assert by_id[on_submit.id].model_names == {qwen: "Campus LLM - Qwen3.8-27B"}
        assert by_id[on_submit.id].graded_submissions is True

        # A model this instance does not list has no name; a run over
        # generations did not grade submissions.
        assert by_id[unlisted.id].evaluated_model_ids == ["gpt-unlisted"]
        assert by_id[unlisted.id].model_names is None
        assert by_id[unlisted.id].graded_submissions is False


class TestGradedSubmissions:
    @pytest.mark.parametrize(
        "meta, expected",
        [
            ({"evaluation_type": "immediate"}, True),
            ({"evaluation_type": "korrektur_custom"}, True),
            ({"evaluation_type": "evaluation", "ann_cells_dispatched": 2}, True),
            ({"evaluation_type": "evaluation", "ann_cells_dispatched": 0}, False),
            ({"evaluation_type": "evaluation", "ann_cells_dispatched": True}, False),
            ({"evaluation_type": "evaluation"}, False),
            (None, False),
        ],
    )
    def test_graded_submissions(self, meta, expected):
        from routers.runs import _graded_submissions

        assert _graded_submissions(meta) is expected
