"""Every writer gives a new project's first grading-sheet method the 40 % key.

``rubric_structure.with_sheet_default_grade_scale`` is the rule (unit-tested
in ``tests/unit/test_sheet_default_grade_scale.py``). Only a project marked
at creation (``SHEET_DEFAULT_MARKER_KEY``, written by ``POST /api/projects``
and the import) gets the key; a project created before keeps the platform
default. These tests pin that each writer of ``evaluation_config`` applies
it against Postgres and records the new key in the trail:

- the eval-config PUT (the wizard and the project page),
- the project PATCH,
- a run started with inline configs on a project without configs,
- the project import, which leaves a copy that brings gradings or a sheet
  with a key of its own alone.

A project that already grades on a sheet or with Falllösung without a key
keeps the platform default (50 %), and a key someone chose is never
replaced. The default key carries ``origin: "default"``: a sheet with a key
of its own keeps grading on it, whether it came before the method or after,
until somebody saves the project key (``rubric_structure.resolve_grade_scale``).
"""

from __future__ import annotations

import io
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from models import User
from project_models import Project, ProjectOrganization, Task, TaskRubric
from rubric_structure import (
    SHEET_DEFAULT_MARKER_KEY,
    criteria_from_structure,
    effective_grade_scale,
    grade_for_rubric,
    grade_scale_from_preset,
    normalize_structure,
    render_grade_scale_text,
    with_sheet_default_marker,
)
from sqlalchemy import select

from routers.projects._import_stream import run_full_project_import

BASE = "/api/evaluations"
FORTY = grade_scale_from_preset("uebungsklausur")
# The 40 % key as the default stores it: it yields to a sheet's own key.
DEFAULT_FORTY = {**FORTY, "origin": "default"}
STANDARD = grade_scale_from_preset("standard")
# A sheet's own (absolute) key, as rubric_import reads it off a Bewertungsbogen.
SHEET_KEY = {
    "unit": "BE",
    "thresholds": [5 * i for i in range(1, 19)],
    "rounding": "floor",
    "pass_grade": 4,
}

STRUCTURE = normalize_structure(
    {
        "version": 1,
        "nodes": [
            {
                "id": "a",
                "level": 0,
                "kind": "section",
                "label": "A.",
                "title": "Zulässigkeit",
            },
            {
                "id": "b",
                "level": 1,
                "kind": "step",
                "label": "I.",
                "title": "Rechtsweg",
                "max_score": 40,
            },
            {
                "id": "c",
                "level": 1,
                "kind": "step",
                "label": "II.",
                "title": "Klageart",
                "max_score": 60,
            },
        ],
    }
)


def _uid():
    return str(uuid.uuid4())


def _method(metric):
    return {
        "id": metric,
        "metric": metric,
        "enabled": True,
        "prediction_fields": ["__all_model__"],
        "reference_fields": [],
    }


def _sans_history(config):
    return {k: v for k, v in (config or {}).items() if k != "grade_scale_history"}


def _grade(config, points, rubric=None):
    """Notenpunkte for ``points`` of 100 under the project's config, the call
    every grader makes."""
    grade, passed, _ = grade_for_rubric(rubric, points, 100.0, config)
    return grade, passed


# ---------------------------------------------------------------------------
# sync lane: the eval-config PUT
# ---------------------------------------------------------------------------


def _seed_project(
    test_db, test_users, test_org, evaluation_config=None, *, marked=True
):
    """A project as ``POST /api/projects`` creates it (``marked``) or as one
    created before 2.109 is stored (unmarked)."""
    project = Project(
        id=_uid(),
        title="Notenschlüssel Vorgabe",
        created_by=test_users[0].id,
        label_config='<View><Text name="text" value="$text"/></View>',
        evaluation_config=(
            with_sheet_default_marker(evaluation_config)
            if marked
            else evaluation_config
        ),
    )
    test_db.add(project)
    test_db.flush()
    test_db.add(
        ProjectOrganization(
            id=_uid(),
            project_id=project.id,
            organization_id=test_org.id,
            assigned_by=test_users[0].id,
        )
    )
    test_db.commit()
    return project


def _stored(test_db, project_id):
    test_db.expire_all()
    return (
        test_db.query(Project).filter(Project.id == project_id).one().evaluation_config
    )


def _seed_sheet(db, project_id, grade_scale=None):
    """A task with an active sheet of 100 points; ``grade_scale`` is the
    sheet's own key. Returns the sheet row."""
    task = Task(id=_uid(), project_id=project_id, data={"text": "one"}, inner_id=1)
    db.add(task)
    rubric = TaskRubric(
        id=_uid(),
        task_id=task.id,
        project_id=project_id,
        title="Bogen",
        criteria=criteria_from_structure(STRUCTURE),
        total_points=100.0,
        structure=STRUCTURE,
        grade_scale=grade_scale,
        source="human",
        status="active",
    )
    db.add(rubric)
    return rubric


def _seed_key_grading(db, project_id, user_id, metric="llm_judge_falloesung"):
    """A stored Falllösung grading of the project: a grade that the project's
    key already gave."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

    task = Task(id=_uid(), project_id=project_id, data={"text": "two"}, inner_id=99)
    db.add(task)
    db.flush()
    run = EvaluationRun(
        id=_uid(),
        project_id=project_id,
        model_id="gpt-5-mini",
        evaluation_type_ids=[],
        metrics={},
        created_by=user_id,
    )
    db.add(run)
    db.flush()
    judge_run = EvaluationJudgeRun(
        id=_uid(), evaluation_id=run.id, judge_model_id="gpt-5-mini", run_index=0,
        status="completed",
    )
    db.add(judge_run)
    db.flush()
    db.add(
        TaskEvaluation(
            id=_uid(),
            evaluation_id=run.id,
            judge_run_id=judge_run.id,
            task_id=task.id,
            field_name="answer",
            answer_type="text",
            ground_truth={"text": ""},
            prediction={"text": "Gutachten"},
            metrics={metric: {"value": 0.45, "details": {"grade_points": 3}}},
            passed=False,
        )
    )
    db.commit()


def _put(client, auth_headers, project_id, body):
    return client.put(
        f"{BASE}/projects/{project_id}/evaluation-config",
        json=body,
        headers=auth_headers["admin"],
    )


@pytest.mark.integration
class TestEvalConfigPut:
    def test_a_new_project_gets_the_40_percent_key_with_its_first_sheet_method(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)

        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["config"]["grade_scale"] == DEFAULT_FORTY

        config = _stored(test_db, project.id)
        assert config["grade_scale"] == DEFAULT_FORTY
        history = config["grade_scale_history"]
        assert len(history) == 1
        assert history[0]["from"] is None
        assert history[0]["to"]["preset"] == "uebungsklausur"
        assert history[0]["changed_by"] == test_users[0].id
        # 40 of 100 points pass now (4 Notenpunkte).
        assert _grade(config, 40) == (4, True)

    def test_the_human_korrektur_by_sheet_counts_too(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("bleu"), _method("korrektur_custom")]},
        )
        assert resp.status_code == 200, resp.text
        assert _stored(test_db, project.id)["grade_scale"] == DEFAULT_FORTY

    def test_a_project_without_a_sheet_method_keeps_todays_behaviour(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_falloesung")]},
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert "grade_scale" not in config
        assert "grade_scale_history" not in config

    def test_an_existing_sheet_project_without_a_key_still_grades_at_50_percent(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(
            test_db,
            test_users,
            test_org,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert _grade(project.evaluation_config, 45) == (3, False)

        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [
                    _method("llm_judge_rubric"),
                    _method("korrektur_custom"),
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert "grade_scale" not in config
        assert "grade_scale_history" not in config
        assert _grade(config, 45) == (3, False)
        assert _grade(config, 50) == (4, True)

    def test_a_stored_key_is_never_replaced(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(
            test_db, test_users, test_org, {"grade_scale": STANDARD}
        )
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        assert _stored(test_db, project.id)["grade_scale"] == STANDARD

    def test_a_key_sent_with_the_first_sheet_method_wins(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [_method("llm_judge_rubric")],
                "grade_scale": STANDARD,
            },
        )
        assert resp.status_code == 200, resp.text
        assert _stored(test_db, project.id)["grade_scale"] == STANDARD

    def test_an_explicit_null_is_a_choice(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")], "grade_scale": None},
        )
        assert resp.status_code == 200, resp.text
        assert "grade_scale" not in _stored(test_db, project.id)

    def test_the_wizard_order_keeps_the_key_the_user_picked(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """The wizard saves the methods first, then the key the user picked."""
        project = _seed_project(test_db, test_users, test_org)
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("llm_judge_rubric")]},
            ).status_code
            == 200
        )
        assert (
            _put(
                client, auth_headers, project.id, {"grade_scale": STANDARD}
            ).status_code
            == 200
        )
        # A later save of the methods leaves the chosen key alone.
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {
                    "evaluation_configs": [
                        _method("llm_judge_rubric"),
                        _method("korrektur_custom"),
                    ]
                },
            ).status_code
            == 200
        )

        config = _stored(test_db, project.id)
        assert config["grade_scale"] == STANDARD
        assert [e["to"]["preset"] for e in config["grade_scale_history"]] == [
            "uebungsklausur",
            "standard",
        ]

    def test_a_key_cleared_on_purpose_stays_cleared(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("llm_judge_rubric")]},
            ).status_code
            == 200
        )
        assert (
            _put(client, auth_headers, project.id, {"grade_scale": None}).status_code
            == 200
        )
        # The sheet method goes and comes back.
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("bleu")]},
            ).status_code
            == 200
        )
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("llm_judge_rubric")]},
            ).status_code
            == 200
        )

        assert "grade_scale" not in _stored(test_db, project.id)

    def test_a_project_created_before_never_gets_the_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """A project graded by Falllösung on the implicit standard key adds a
        sheet judge: its grades stay at 50 %."""
        project = _seed_project(
            test_db,
            test_users,
            test_org,
            {"evaluation_configs": [_method("llm_judge_falloesung")]},
            marked=False,
        )
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [
                    _method("llm_judge_falloesung"),
                    _method("llm_judge_rubric"),
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert "grade_scale" not in config
        assert "grade_scale_history" not in config
        assert _grade(config, 45) == (3, False)
        assert _grade(config, 50) == (4, True)

    def test_a_body_cannot_mark_a_project_created_before(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org, marked=False)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [_method("llm_judge_rubric")],
                SHEET_DEFAULT_MARKER_KEY: "uebungsklausur",
            },
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert SHEET_DEFAULT_MARKER_KEY not in config
        assert "grade_scale" not in config

    def test_a_body_cannot_drop_the_mark(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        assert (
            _put(
                client, auth_headers, project.id, {SHEET_DEFAULT_MARKER_KEY: None}
            ).status_code
            == 200
        )
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("llm_judge_rubric")]},
            ).status_code
            == 200
        )
        assert _stored(test_db, project.id)["grade_scale"] == DEFAULT_FORTY

    def test_a_new_project_graded_by_falloesung_keeps_its_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(
            test_db,
            test_users,
            test_org,
            {"evaluation_configs": [_method("llm_judge_falloesung")]},
        )
        _seed_key_grading(test_db, project.id, test_users[0].id)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [
                    _method("llm_judge_falloesung"),
                    _method("llm_judge_rubric"),
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert "grade_scale" not in config
        assert _grade(config, 45) == (3, False)

    def test_a_new_falloesung_project_without_gradings_gets_the_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """A new exam built with the Falllösung pair (the synthetic exams)
        that has graded nothing yet gets the 40 % key with its first
        Bewertungsbogen: no stored grade can move."""
        project = _seed_project(
            test_db,
            test_users,
            test_org,
            {"evaluation_configs": [_method("llm_judge_falloesung")]},
        )
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [
                    _method("llm_judge_falloesung"),
                    _method("llm_judge_rubric"),
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        assert _stored(test_db, project.id)["grade_scale"] == DEFAULT_FORTY

    def test_a_human_falloesung_grading_also_holds_the_key_back(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(
            test_db,
            test_users,
            test_org,
            {"evaluation_configs": [_method("korrektur_falloesung")]},
        )
        _seed_key_grading(
            test_db, project.id, test_users[0].id, metric="korrektur_falloesung"
        )
        resp = _put(
            client,
            auth_headers,
            project.id,
            {
                "evaluation_configs": [
                    _method("korrektur_falloesung"),
                    _method("llm_judge_rubric"),
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        assert "grade_scale" not in _stored(test_db, project.id)

    def test_a_project_that_saved_bleu_first_still_gets_the_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """The wizard saves its methods step by step; BLEU gives no
        Notenpunkte, so a sheet judge added later brings the 40 % key."""
        project = _seed_project(test_db, test_users, test_org)
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("bleu")]},
            ).status_code
            == 200
        )
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("bleu"), _method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert config["grade_scale"] == DEFAULT_FORTY
        assert _grade(config, 40) == (4, True)

    def test_a_sheet_stored_first_keeps_grading_on_its_own_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """SHEET_KEY passes at 20 of 100 points (4th threshold), the 40 %
        default at 40: the sheet's key grades."""
        project = _seed_project(test_db, test_users, test_org)
        sheet = _seed_sheet(test_db, project.id, SHEET_KEY)
        test_db.commit()
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert config["grade_scale"] == DEFAULT_FORTY
        assert _grade(config, 20, sheet) == (4, True)
        assert grade_for_rubric(sheet, 20, 100.0, config)[2] == "rubric"

    def test_a_sheet_stored_after_the_method_keeps_grading_on_its_own_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        """The wizard's order: the methods are saved before the sheets."""
        project = _seed_project(test_db, test_users, test_org)
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        sheet = _seed_sheet(test_db, project.id, SHEET_KEY)
        keyless = _seed_sheet(test_db, project.id)
        test_db.commit()
        config = _stored(test_db, project.id)
        assert _grade(config, 20, sheet) == (4, True)
        # A sheet without a key of its own grades on the 40 % default.
        assert _grade(config, 39, keyless) == (3, False)
        assert _grade(config, 40, keyless) == (4, True)

    def test_sending_the_default_key_back_makes_it_the_users_choice(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        sheet = _seed_sheet(test_db, project.id, SHEET_KEY)
        test_db.commit()
        assert (
            _put(
                client,
                auth_headers,
                project.id,
                {"evaluation_configs": [_method("llm_judge_rubric")]},
            ).status_code
            == 200
        )
        sent = _stored(test_db, project.id)["grade_scale"]
        assert (
            _put(client, auth_headers, project.id, {"grade_scale": sent}).status_code
            == 200
        )

        config = _stored(test_db, project.id)
        assert config["grade_scale"] == FORTY
        assert len(config["grade_scale_history"]) == 2
        # The confirmed key is the exam's: it wins over the sheet's own.
        assert _grade(config, 20, sheet) == (2, False)
        assert _grade(config, 40, sheet) == (4, True)

    def test_a_key_somebody_chose_wins_over_a_sheet_key(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        sheet = _seed_sheet(test_db, project.id, SHEET_KEY)
        test_db.commit()
        resp = _put(client, auth_headers, project.id, {"grade_scale": DEFAULT_FORTY})
        assert resp.status_code == 200, resp.text
        config = _stored(test_db, project.id)
        assert config["grade_scale"] == FORTY
        assert _grade(config, 20, sheet) == (2, False)

    def test_a_sheet_without_a_key_of_its_own_gets_the_default(
        self, client, test_db, test_users, auth_headers, test_org
    ):
        project = _seed_project(test_db, test_users, test_org)
        _seed_sheet(test_db, project.id)
        test_db.commit()
        resp = _put(
            client,
            auth_headers,
            project.id,
            {"evaluation_configs": [_method("llm_judge_rubric")]},
        )
        assert resp.status_code == 200, resp.text
        assert _stored(test_db, project.id)["grade_scale"] == DEFAULT_FORTY


# ---------------------------------------------------------------------------
# async lane: the project PATCH
# ---------------------------------------------------------------------------


@contextmanager
def _as_user(db_user):
    from auth_module.dependencies import require_user
    from auth_module.models import User as AuthUser
    from main import app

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


async def _make_user(db) -> User:
    user = User(
        id=_uid(),
        username=f"key-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name="Key Tester",
        is_superadmin=False,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.flush()
    return user


async def _make_project(db, owner, evaluation_config=None, *, marked=True) -> Project:
    project = Project(
        id=_uid(),
        title="Probeklausur",
        created_by=owner.id,
        is_private=True,
        evaluation_config=(
            with_sheet_default_marker(evaluation_config)
            if marked
            else evaluation_config
        ),
    )
    db.add(project)
    await db.flush()
    return project


async def _stored_async(db, project_id):
    db.expire_all()
    return (
        await db.execute(
            select(Project.evaluation_config).where(Project.id == project_id)
        )
    ).scalar_one()


@pytest.mark.integration
class TestProjectPatch:
    @pytest.mark.asyncio
    async def test_the_first_sheet_method_brings_the_40_percent_key(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        project = await _make_project(async_test_db, owner)
        project_id, owner_id = project.id, owner.id
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [_method("llm_judge_rubric")]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert config["grade_scale"] == DEFAULT_FORTY
        assert config["grade_scale_history"][0]["changed_by"] == owner_id

    @pytest.mark.asyncio
    async def test_an_existing_sheet_project_keeps_the_platform_default(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        project = await _make_project(
            async_test_db, owner, {"evaluation_configs": [_method("llm_judge_rubric")]}
        )
        project_id = project.id
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [
                            _method("llm_judge_rubric"),
                            _method("korrektur_custom"),
                        ]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert "grade_scale" not in config
        assert _grade(config, 45) == (3, False)

    @pytest.mark.asyncio
    async def test_a_key_in_the_same_patch_wins(self, async_test_client, async_test_db):
        owner = await _make_user(async_test_db)
        project = await _make_project(async_test_db, owner)
        project_id = project.id
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [_method("llm_judge_rubric")],
                        "grade_scale": STANDARD,
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        assert (await _stored_async(async_test_db, project_id))[
            "grade_scale"
        ] == STANDARD

    @pytest.mark.asyncio
    async def test_a_project_created_through_the_api_gets_the_key_later(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        await async_test_db.commit()

        with _as_user(owner):
            created = await async_test_client.post(
                "/api/projects/",
                json={
                    "title": "Neue Klausur",
                    "label_config": '<View><Text name="text" value="$text"/>'
                    '<TextArea name="answer" toName="text"/></View>',
                },
            )
            assert created.status_code == 200, created.text
            project_id = created.json()["id"]
            # The mark is no config yet: the first load still builds one.
            loaded = await async_test_client.get(
                f"{BASE}/projects/{project_id}/evaluation-config"
            )
            assert loaded.status_code == 200, loaded.text
            assert loaded.json()["detected_answer_types"]
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [_method("llm_judge_rubric")]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert config[SHEET_DEFAULT_MARKER_KEY] == "uebungsklausur"
        assert config["grade_scale"] == DEFAULT_FORTY
        assert _grade(config, 40) == (4, True)

    @pytest.mark.asyncio
    async def test_a_project_created_before_keeps_the_platform_default(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        project = await _make_project(
            async_test_db,
            owner,
            {"evaluation_configs": [_method("llm_judge_falloesung")]},
            marked=False,
        )
        project_id = project.id
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [
                            _method("llm_judge_falloesung"),
                            _method("llm_judge_rubric"),
                        ],
                        SHEET_DEFAULT_MARKER_KEY: "uebungsklausur",
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert "grade_scale" not in config
        assert SHEET_DEFAULT_MARKER_KEY not in config
        assert _grade(config, 45) == (3, False)

    @pytest.mark.asyncio
    async def test_a_new_falloesung_project_without_gradings_gets_the_key(
        self, async_test_client, async_test_db
    ):
        """The async writer asks the same question: no stored Falllösung
        grading, so the first Bewertungsbogen brings the 40 % key."""
        owner = await _make_user(async_test_db)
        project = await _make_project(
            async_test_db, owner, {"evaluation_configs": [_method("llm_judge_falloesung")]}
        )
        project_id = project.id
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [
                            _method("llm_judge_falloesung"),
                            _method("llm_judge_rubric"),
                        ]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert config["grade_scale"] == DEFAULT_FORTY

    @pytest.mark.asyncio
    async def test_a_sheet_with_its_own_key_keeps_grading_on_it(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        project = await _make_project(async_test_db, owner)
        project_id = project.id
        _seed_sheet(async_test_db, project_id, SHEET_KEY)
        await async_test_db.commit()

        with _as_user(owner):
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [_method("llm_judge_rubric")]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert config["grade_scale"] == DEFAULT_FORTY
        sheet = (
            await async_test_db.execute(
                select(TaskRubric).where(TaskRubric.project_id == project_id)
            )
        ).scalar_one()
        assert _grade(config, 20, sheet) == (4, True)


@pytest.mark.integration
class TestWizardDraft:
    @pytest.mark.asyncio
    async def test_a_draft_project_gets_the_key_with_its_first_sheet_method(
        self, async_test_client, async_test_db
    ):
        owner = await _make_user(async_test_db)
        await async_test_db.commit()

        with _as_user(owner):
            created = await async_test_client.post(
                "/api/projects/wizard-drafts",
                json={
                    "title": "Klausur Draft",
                    "kind": "exam",
                    "label_config": '<View><Text name="text" value="$text"/></View>',
                    "client_key": _uid(),
                    "state": {"title": "Klausur Draft"},
                    "step_id": "projectInfo",
                },
            )
            assert created.status_code == 201, created.text
            project_id = created.json()["project_id"]
            resp = await async_test_client.patch(
                f"/api/projects/{project_id}",
                json={
                    "evaluation_config": {
                        "evaluation_configs": [_method("llm_judge_rubric")]
                    }
                },
            )
        assert resp.status_code == 200, resp.text
        config = await _stored_async(async_test_db, project_id)
        assert config["grade_scale"] == DEFAULT_FORTY
        assert _grade(config, 40) == (4, True)


# ---------------------------------------------------------------------------
# the key-grading lookup the writers share
# ---------------------------------------------------------------------------


def _selects_during(test_db, call):
    from sqlalchemy import event

    statements = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    conn = test_db.connection()
    event.listen(conn, "before_cursor_execute", _record)
    try:
        result = call()
    finally:
        event.remove(conn, "before_cursor_execute", _record)
    return result, [s for s in statements if s.lstrip().upper().startswith("SELECT")]


@pytest.mark.integration
class TestKeyGradingLookup:
    def test_a_project_created_before_is_never_asked(
        self, test_db, test_users, test_org
    ):
        """An old exam graded by Falllösung can never get the key, so saving
        its config does not scan its gradings, however many it has."""
        from task_rubric_service import sheet_default_grade_scale_sync

        stored = {"evaluation_configs": [_method("llm_judge_falloesung")]}
        project = _seed_project(test_db, test_users, test_org, stored, marked=False)
        _seed_key_grading(test_db, project.id, test_users[0].id)
        project_id = project.id
        written = {
            "evaluation_configs": [
                _method("llm_judge_falloesung"),
                _method("llm_judge_rubric"),
            ]
        }

        result, selects = _selects_during(
            test_db,
            lambda: sheet_default_grade_scale_sync(test_db, project_id, stored, written),
        )

        assert result is written
        assert selects == []

    def test_a_key_in_the_body_is_never_asked(self, test_db, test_users, test_org):
        from task_rubric_service import sheet_default_grade_scale_sync

        stored = with_sheet_default_marker(
            {"evaluation_configs": [_method("llm_judge_falloesung")]}
        )
        project = _seed_project(test_db, test_users, test_org, stored, marked=False)
        project_id = project.id
        written = {
            **stored,
            "evaluation_configs": [
                _method("llm_judge_falloesung"),
                _method("llm_judge_rubric"),
            ],
            "grade_scale": grade_scale_from_preset("standard"),
        }

        result, selects = _selects_during(
            test_db,
            lambda: sheet_default_grade_scale_sync(
                test_db, project_id, stored, written, written
            ),
        )

        assert result is written
        assert selects == []

    def test_the_lookup_finds_a_falloesung_grading_of_the_project_only(
        self, test_db, test_users, test_org
    ):
        from task_rubric_service import project_has_key_gradings_sync

        graded = _seed_project(test_db, test_users, test_org)
        other = _seed_project(test_db, test_users, test_org)
        assert project_has_key_gradings_sync(test_db, graded.id) is False

        _seed_key_grading(test_db, graded.id, test_users[0].id)

        assert project_has_key_gradings_sync(test_db, graded.id) is True
        assert project_has_key_gradings_sync(test_db, other.id) is False

    def test_another_metric_is_no_key_grading(self, test_db, test_users, test_org):
        from task_rubric_service import project_has_key_gradings_sync

        project = _seed_project(test_db, test_users, test_org)
        _seed_key_grading(test_db, project.id, test_users[0].id, metric="bleu")

        assert project_has_key_gradings_sync(test_db, project.id) is False


# ---------------------------------------------------------------------------
# a run started with inline configs
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestRunWithInlineConfigs:
    def test_the_stored_configs_bring_the_40_percent_key(
        self, test_db, test_users, test_org
    ):
        from routers.evaluations.multi_field._common import EvaluationConfigItem
        from routers.evaluations.multi_field.run import _store_configs_if_unconfigured

        project = _seed_project(test_db, test_users, test_org)
        configs = [EvaluationConfigItem(**_method("llm_judge_rubric"))]

        _store_configs_if_unconfigured(test_db, test_users[0], project.id, configs)

        config = _stored(test_db, project.id)
        assert config["grade_scale"] == DEFAULT_FORTY
        assert config["grade_scale_history"][0]["changed_by"] == test_users[0].id


# ---------------------------------------------------------------------------
# the project import
# ---------------------------------------------------------------------------


def _payload(evaluation_config, *, rubric_grade_scale=None, task_evaluations=None):
    data = {
        "format_version": "1.0.0",
        "project": {
            "title": f"Import {uuid.uuid4().hex[:6]}",
            "label_config": '<View><Text name="text" value="$text"/></View>',
            "evaluation_config": evaluation_config,
        },
        "tasks": [{"id": "task-1", "data": {"text": "one"}}],
        "task_rubrics": [
            {
                "id": "rubric-1",
                "task_id": "task-1",
                "title": "Bogen",
                "criteria": criteria_from_structure(STRUCTURE),
                "structure": STRUCTURE,
                "total_points": 100,
                "grade_scale": rubric_grade_scale,
                "source": "human",
                "status": "active",
            }
        ],
    }
    if task_evaluations is not None:
        data["task_evaluations"] = task_evaluations
    return io.BytesIO(json.dumps(data).encode("utf-8"))


def _imported(test_db, result):
    test_db.expire_all()
    project = test_db.query(Project).filter(Project.id == result["project_id"]).one()
    task = test_db.query(Task).filter(Task.project_id == project.id).one()
    return project.evaluation_config, task


@pytest.mark.integration
class TestImport:
    def test_an_imported_sheet_project_without_a_key_gets_the_40_percent_key(
        self, test_db, test_users
    ):
        result = run_full_project_import(
            test_db,
            _payload({"evaluation_configs": [_method("llm_judge_rubric")]}),
            test_users[1].id,
        )
        config, task = _imported(test_db, result)
        assert config[SHEET_DEFAULT_MARKER_KEY] == "uebungsklausur"
        assert config["grade_scale"] == DEFAULT_FORTY
        assert config["grade_scale_history"][0]["changed_by"] == test_users[1].id
        # The sheet's task-data copy shows the key it now grades with.
        assert task.data["bewertungsbogen"].endswith(
            render_grade_scale_text(effective_grade_scale(DEFAULT_FORTY, 100.0))
        )

    def test_an_imported_key_is_kept(self, test_db, test_users):
        result = run_full_project_import(
            test_db,
            _payload(
                {
                    "evaluation_configs": [_method("llm_judge_rubric")],
                    "grade_scale": STANDARD,
                }
            ),
            test_users[1].id,
        )
        config, _ = _imported(test_db, result)
        assert config["grade_scale"] == STANDARD
        assert "grade_scale_history" not in config

    def test_a_copy_that_brings_gradings_keeps_its_curve(self, test_db, test_users):
        source = {"evaluation_configs": [_method("llm_judge_rubric")]}
        result = run_full_project_import(
            test_db,
            _payload(
                with_sheet_default_marker(source),
                task_evaluations=[{"id": "te-1", "task_id": "task-1"}],
            ),
            test_users[1].id,
        )
        config, _ = _imported(test_db, result)
        # Unmarked too: an exported mark is never taken over.
        assert _sans_history(config) == source

    def test_a_copy_whose_sheet_has_its_own_key_keeps_grading_on_it(
        self, test_db, test_users
    ):
        source = {"evaluation_configs": [_method("llm_judge_rubric")]}
        result = run_full_project_import(
            test_db, _payload(source, rubric_grade_scale=SHEET_KEY), test_users[1].id
        )
        config, task = _imported(test_db, result)
        assert config["grade_scale"] == DEFAULT_FORTY
        sheet = test_db.query(TaskRubric).filter(TaskRubric.task_id == task.id).one()
        assert _grade(config, 20, sheet) == (4, True)
        # The mirror shows the sheet's key, the one that grades.
        assert task.data["bewertungsbogen"].endswith(
            render_grade_scale_text(effective_grade_scale(SHEET_KEY, 100.0))
        )

    def test_an_import_without_a_sheet_method_changes_nothing(
        self, test_db, test_users
    ):
        source = {"evaluation_configs": [_method("llm_judge_falloesung")]}
        result = run_full_project_import(test_db, _payload(source), test_users[1].id)
        config, _ = _imported(test_db, result)
        assert config == with_sheet_default_marker(source)
