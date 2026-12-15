"""The cohort leaderboard of a project with several exams (one per task).

``GET /api/projects/{id}/cohort-leaderboard`` ranks one task with
``?task_id=`` or, without it, everyone by the mean of their best score per
task. It ranks the consented share members plus every submitter, since
organisation and LMS participants never join through a share link. The full
tier sees every row by the project's names; a participant sees the share
members as before and every other submitter only by pseudonym, without the
account id. The response keeps ``{leaderboard, total}`` and adds the tasks
for a picker.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.routers.projects.test_student_sharing import _as_user, _join, _make_exam


pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


async def _user(db, *, name, pseudonym=None, use_pseudonym=True):
    from models import User

    u = User(
        id=str(uuid.uuid4()),
        username=f"cohort-{uuid.uuid4().hex[:8]}",
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        name=name,
        pseudonym=pseudonym,
        use_pseudonym=use_pseudonym,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _task(db, exam, inner_id, title=None):
    from project_models import Task

    task = Task(
        id=str(uuid.uuid4()), project_id=exam.id, data={"sachverhalt": "S"},
        inner_id=inner_id, title=title,
    )
    db.add(task)
    await db.flush()
    return task


async def _submit(db, exam, task, student, score=None, *, at=T0, cancelled=False,
                  ground_truth=False):
    """One annotation of ``student`` on ``task``, graded on submit with
    ``score`` (no grading when ``None``)."""
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation

    annotation = Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=exam.id, completed_by=student.id,
        result=[{"from_name": "loesung", "value": {"text": ["..."]}}],
        was_cancelled=cancelled, ground_truth=ground_truth, created_at=at,
    )
    db.add(annotation)
    await db.flush()
    if score is not None:
        run = EvaluationRun(
            id=str(uuid.uuid4()), project_id=exam.id, model_id="immediate",
            evaluation_type_ids=[], metrics={}, created_by=exam.created_by,
        )
        db.add(run)
        await db.flush()
        judge_run = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id)
        db.add(judge_run)
        await db.flush()
        db.add(TaskEvaluation(
            id=str(uuid.uuid4()), evaluation_id=run.id, judge_run_id=judge_run.id,
            task_id=task.id, annotation_id=annotation.id, field_name="loesung",
            evaluation_config_id="cfg-judge", answer_type="long_text",
            ground_truth="M", prediction="...",
            metrics={"llm_judge_falloesung": {
                "value": score, "method": "llm_judge_falloesung", "details": {}, "error": None,
            }},
            passed=True, created_at=at,
        ))
    await db.commit()
    return annotation


@pytest.fixture
async def world(async_test_client, async_test_db):
    """An exam with two tasks. ``member`` joined through the share link;
    ``org_a`` and ``org_b`` came another way (no share membership), as
    organisation and LMS participants do.

    Task 1: member 0.9, org_a 0.5. Task 2: member 0.2, org_b 0.8, org_a
    submitted but is not graded yet.
    """
    db = async_test_db
    owner = await _user(db, name="Owner Teacher")
    member = await _user(db, name="Mia Member", pseudonym="Blauer Falke")
    org_a = await _user(db, name="Anna Real", pseudonym="Roter Fuchs", use_pseudonym=False)
    org_b = await _user(db, name="Ben Real", pseudonym=None)
    exam = await _make_exam(db, owner)
    await _join(async_test_client, owner, member, exam)
    first = await _task(db, exam, 1, "Klausur 1: BGB AT")
    second = await _task(db, exam, 2)
    await _submit(db, exam, first, member, 0.9, at=T0)
    await _submit(db, exam, first, org_a, 0.5, at=T0)
    await _submit(db, exam, second, member, 0.2, at=T0 + timedelta(days=1))
    await _submit(db, exam, second, org_b, 0.8, at=T0 + timedelta(days=1))
    await _submit(db, exam, second, org_a, None, at=T0 + timedelta(days=1))
    return {
        "owner": owner, "member": member, "org_a": org_a, "org_b": org_b,
        "exam": exam, "first": first, "second": second,
    }


async def _board(client, viewer, exam, task_id=None):
    url = f"/api/projects/{exam.id}/cohort-leaderboard"
    if task_id:
        url += f"?task_id={task_id}"
    with _as_user(viewer):
        r = await client.get(url)
    assert r.status_code == 200, r.text
    return r.json()


async def test_teacher_ranks_every_submitter_across_the_tasks(async_test_client, world):
    body = await _board(async_test_client, world["owner"], world["exam"])

    assert body["task_id"] is None
    assert body["score_rule"] == "mean_of_task_bests"
    rows = body["leaderboard"]
    assert body["total"] == len(rows) == 3
    # org_b 0.8; member mean(0.9, 0.2) = 0.55; org_a 0.5 (task 2 not graded).
    assert [r["user_id"] for r in rows] == [
        world["org_b"].id, world["member"].id, world["org_a"].id,
    ]
    assert [r["rank"] for r in rows] == [1, 2, 3]
    assert rows[1]["best_score"] == pytest.approx(0.55)
    assert rows[1]["last_score"] == pytest.approx(0.2)
    assert rows[1]["attempts"] == 2
    # The teacher sees the names the project's lists show.
    assert [r["display_name"] for r in rows] == ["Ben Real", "Blauer Falke", "Anna Real"]
    assert not any(r["is_current_user"] for r in rows)

    assert body["tasks"] == [
        {"id": world["first"].id, "inner_id": 1, "title": "Klausur 1: BGB AT",
         "submitters": 2, "scored": 2},
        {"id": world["second"].id, "inner_id": 2, "title": None,
         "submitters": 3, "scored": 2},
    ]
    # With several exams the picker starts on the newest one.
    assert body["default_task_id"] == world["second"].id


async def test_task_filter_ranks_the_submitters_of_that_task(async_test_client, world):
    first = await _board(async_test_client, world["owner"], world["exam"], world["first"].id)
    assert first["task_id"] == world["first"].id
    assert first["score_rule"] == "best_attempt"
    # org_b never submitted to task 1 and is no share member: not ranked.
    assert [(r["user_id"], r["best_score"]) for r in first["leaderboard"]] == [
        (world["member"].id, pytest.approx(0.9)),
        (world["org_a"].id, pytest.approx(0.5)),
    ]
    assert first["total"] == 2
    # The picker data does not depend on the filter.
    assert [t["id"] for t in first["tasks"]] == [world["first"].id, world["second"].id]
    assert first["default_task_id"] == world["second"].id

    second = await _board(async_test_client, world["owner"], world["exam"], world["second"].id)
    rows = second["leaderboard"]
    # The submitter without a grading yet ranks last.
    assert [r["user_id"] for r in rows] == [
        world["org_b"].id, world["member"].id, world["org_a"].id,
    ]
    assert rows[2]["best_score"] is None
    assert rows[2]["attempts"] == 0
    assert rows[1]["best_score"] == pytest.approx(0.2)


async def test_participant_sees_other_submitters_only_by_pseudonym(async_test_client, world):
    body = await _board(async_test_client, world["member"], world["exam"], world["second"].id)
    rows = body["leaderboard"]
    assert [r["display_name"] for r in rows] == [
        f"User {world['org_b'].id[:8]}",  # no pseudonym: the neutral label
        "Blauer Falke",
        "Roter Fuchs",  # the pseudonym, although Anna shows her real name
    ]
    own = rows[1]
    assert own["is_current_user"] is True
    assert own["user_id"] == world["member"].id
    # No account id of a person who never opted in to the cohort.
    for row in (rows[0], rows[2]):
        assert row["user_id"].startswith("anon-")
        assert row["user_id"] not in (world["org_a"].id, world["org_b"].id)
    assert len({r["user_id"] for r in rows}) == 3
    # The row keys are stable between calls.
    again = await _board(async_test_client, world["member"], world["exam"], world["second"].id)
    assert [r["user_id"] for r in again["leaderboard"]] == [r["user_id"] for r in rows]
    serialized = str(body)
    assert "Anna Real" not in serialized and "Ben Real" not in serialized


async def test_submitter_without_membership_sees_the_share_member_and_themself(
    async_test_client, world
):
    body = await _board(async_test_client, world["org_a"], world["exam"], world["first"].id)
    rows = body["leaderboard"]
    assert [(r["display_name"], r["is_current_user"]) for r in rows] == [
        ("Blauer Falke", False),  # consented on joining
        ("Anna Real", True),  # their own row, as they show themself
    ]
    assert rows[0]["user_id"] == world["member"].id
    assert rows[1]["user_id"] == world["org_a"].id


async def test_task_of_another_project_is_not_found(async_test_client, async_test_db, world):
    other = await _make_exam(async_test_db, world["owner"])
    foreign = await _task(async_test_db, other, 1)
    await async_test_db.commit()
    with _as_user(world["owner"]):
        r = await async_test_client.get(
            f"/api/projects/{world['exam'].id}/cohort-leaderboard?task_id={foreign.id}"
        )
        assert r.status_code == 404, r.text
        r = await async_test_client.get(
            f"/api/projects/{world['exam'].id}/cohort-leaderboard?task_id={uuid.uuid4()}"
        )
        assert r.status_code == 404, r.text


async def test_stranger_is_refused(async_test_client, async_test_db, world):
    stranger = await _user(async_test_db, name="Stranger")
    await async_test_db.commit()
    with _as_user(stranger):
        r = await async_test_client.get(
            f"/api/projects/{world['exam'].id}/cohort-leaderboard?task_id={world['first'].id}"
        )
    assert r.status_code == 403, r.text


async def test_single_task_project_keeps_one_board(async_test_client, async_test_db):
    """One exam: no picker default, and the board across the tasks is the
    board of that task."""
    db = async_test_db
    owner = await _user(db, name="Owner")
    a = await _user(db, name="A", pseudonym="Gelbe Eule")
    b = await _user(db, name="B", pseudonym="Grüner Hase")
    exam = await _make_exam(db, owner)
    task = await _task(db, exam, 1)
    await _submit(db, exam, task, a, 0.4)
    await _submit(db, exam, task, b, 0.7)

    whole = await _board(async_test_client, owner, exam)
    one = await _board(async_test_client, owner, exam, task.id)
    assert whole["default_task_id"] is None
    assert [t["id"] for t in whole["tasks"]] == [task.id]
    strip = lambda body: [(r["user_id"], r["best_score"], r["rank"]) for r in body["leaderboard"]]
    assert strip(whole) == strip(one) == [
        (b.id, pytest.approx(0.7), 1), (a.id, pytest.approx(0.4), 2),
    ]


async def test_cancelled_and_reference_answers_rank_nobody(async_test_client, async_test_db):
    db = async_test_db
    owner = await _user(db, name="Owner")
    withdrawn = await _user(db, name="W", pseudonym="Weiße Taube")
    exam = await _make_exam(db, owner)
    task = await _task(db, exam, 1)
    await _submit(db, exam, task, withdrawn, 0.9, cancelled=True)
    await _submit(db, exam, task, owner, 1.0, ground_truth=True)

    body = await _board(async_test_client, owner, exam)
    assert body["leaderboard"] == []
    assert body["total"] == 0
    assert body["tasks"] == []
    assert body["default_task_id"] is None


async def test_share_members_see_each_other_as_before(async_test_client, async_test_db):
    """Share members keep the names they opted into by joining: another
    member shows by real name when they turned their pseudonym off, by
    pseudonym otherwise, with the account id, as before core 2.126. Only
    the submitters who never joined are masked."""
    db = async_test_db
    owner = await _user(db, name="Owner")
    named = await _user(db, name="Nora Named", pseudonym="Stiller See", use_pseudonym=False)
    aliased = await _user(db, name="Paul Pseudo", pseudonym="Kühler Wind")
    outsider = await _user(db, name="Olga Outside", pseudonym="Leiser Bach", use_pseudonym=False)
    exam = await _make_exam(db, owner)
    await _join(async_test_client, owner, named, exam)
    await _join(async_test_client, owner, aliased, exam)
    task = await _task(db, exam, 1)
    await _submit(db, exam, task, named, 0.9)
    await _submit(db, exam, task, aliased, 0.6)
    await _submit(db, exam, task, outsider, 0.3)

    body = await _board(async_test_client, aliased, exam)
    assert [(r["user_id"], r["display_name"], r["is_current_user"]) for r in body["leaderboard"]][:2] == [
        (named.id, "Nora Named", False),
        (aliased.id, "Kühler Wind", True),
    ]
    third = body["leaderboard"][2]
    assert third["display_name"] == "Leiser Bach"
    assert third["user_id"].startswith("anon-")
