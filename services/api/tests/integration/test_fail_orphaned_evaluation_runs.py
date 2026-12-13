"""The command that fails batch runs a killed orchestrator left ``running``.

On production the Qwen4 ZJS Fälle MoverScore run
205bcf15-1247-497e-b87a-7c968b8508d1 stays ``running`` with no scored rows
since its worker was OOM-killed on 2026-12-12; it was started before the
orchestrator stamped its start, so the beat reaper cannot judge it. The
command must list exactly the running batch runs that never dispatched, write
nothing in a dry run, fail only the runs named with ``--apply``, and refuse a
run that is not listed or already has scored rows.
"""

import uuid
from datetime import timedelta

import pytest
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
from orphaned_evaluation_runs import ERROR_MESSAGE, lease
from project_models import Project, Task
from scripts.fail_orphaned_evaluation_runs import find_candidates, main
from sqlalchemy import func


def _uid() -> str:
    return str(uuid.uuid4())


def _ago(delta):
    return lambda now: (now - delta).isoformat()


# key: (status, eval_metadata stamps as {key: now -> iso}, age, scored rows,
# listed by the dry run)
RUNS = {
    # Started by an earlier release, killed before dispatch (the Qwen4 run).
    "legacy_killed": ("running", {}, timedelta(days=1, hours=3), 0, True),
    # Started by this release, killed before dispatch: the reaper's case too.
    "stamped_killed": (
        "running",
        {"orchestrator_started_at": _ago(lease() + timedelta(hours=1))},
        timedelta(hours=2),
        0,
        True,
    ),
    "legacy_with_rows": ("running", {}, timedelta(days=2), 1, True),
    "legacy_too_young": ("running", {}, timedelta(hours=3), 0, False),
    "dispatched": (
        "running",
        {"dispatched_at": _ago(timedelta(days=3))},
        timedelta(days=3),
        0,
        False,
    ),
    "stamped_alive": (
        "running",
        {"orchestrator_started_at": _ago(timedelta(minutes=5))},
        timedelta(minutes=5),
        0,
        False,
    ),
    "immediate": (
        "running", {"evaluation_type": lambda _now: "immediate"}, timedelta(days=2), 0, False
    ),
    "finished": ("completed", {}, timedelta(days=4), 0, False),
}
LISTED = {key for key, run in RUNS.items() if run[-1]}


@pytest.fixture
def stored(test_db, test_users):
    admin = test_users[0]
    project = Project(
        id=_uid(),
        title=f"ZJS Fälle {_uid()[:8]}",
        label_config='<View><Text name="text" value="$text"/></View>',
        created_by=admin.id,
    )
    test_db.add(project)
    test_db.flush()
    task = Task(id=_uid(), project_id=project.id, inner_id=1, data={"text": "Fall"},
                created_by=admin.id)
    test_db.add(task)
    test_db.flush()
    # The database clock the command compares against (transaction start).
    now = test_db.query(func.now()).scalar()
    ids = {}
    for key, (status, meta, age, rows, _listed) in RUNS.items():
        run = EvaluationRun(
            id=_uid(),
            project_id=project.id,
            model_id="moverscore-run",
            evaluation_type_ids=[],
            metrics={},
            eval_metadata={key: value(now) for key, value in meta.items()},
            status=status,
            created_by=admin.id,
            created_at=now - age,
        )
        test_db.add(run)
        test_db.flush()
        judge_run = EvaluationJudgeRun(
            id=_uid(), evaluation_id=run.id, judge_model_id=None, run_index=0,
            status="running",
        )
        test_db.add(judge_run)
        test_db.flush()
        for _ in range(rows):
            test_db.add(TaskEvaluation(
                id=_uid(), evaluation_id=run.id, judge_run_id=judge_run.id,
                task_id=task.id, evaluation_config_id="mover",
                field_name="mover|__all_model__|task.solution", answer_type="text",
                ground_truth="a", prediction="b", metrics={"moverscore": {"value": 0.3}},
            ))
        ids[key] = run.id
    test_db.commit()
    return ids


def _statuses(test_db, ids):
    test_db.expire_all()
    return {key: test_db.get(EvaluationRun, run_id).status for key, run_id in ids.items()}


def test_lists_running_runs_that_never_dispatched(test_db, stored):
    mine = {run_id: key for key, run_id in stored.items()}
    found = {
        mine[c.id]: c for c in find_candidates(test_db, timedelta(hours=24)) if c.id in mine
    }
    assert set(found) == LISTED
    assert found["legacy_with_rows"].scored_rows == 1
    assert found["stamped_killed"].stamped and not found["legacy_killed"].stamped


def test_dry_run_writes_nothing(test_db, stored, capsys):
    before = _statuses(test_db, stored)
    assert main([], db=test_db) == 0
    assert _statuses(test_db, stored) == before
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert all(stored[key] in out for key in LISTED)
    assert stored["dispatched"] not in out


def test_apply_fails_only_the_named_run_and_its_judge_runs(test_db, stored, capsys):
    target = stored["legacy_killed"]
    assert main(["--apply", "--run-id", target], db=test_db) == 0
    assert _statuses(test_db, stored) == {
        key: ("failed" if key == "legacy_killed" else RUNS[key][0]) for key in stored
    }
    run = test_db.get(EvaluationRun, target)
    assert run.error_message == ERROR_MESSAGE and run.completed_at is not None
    (judge_run,) = test_db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id == target
    )
    assert judge_run.status == "failed"
    assert "marked failed: 1" in capsys.readouterr().out

    # Once failed it is no longer listed, so a second apply refuses.
    assert main(["--apply", "--run-id", target], db=test_db) == 1


@pytest.mark.parametrize("key", ["legacy_with_rows", "dispatched", "stamped_alive"])
def test_apply_refuses_runs_it_must_not_touch(test_db, stored, capsys, key):
    before = _statuses(test_db, stored)
    assert main(
        ["--apply", "--run-id", stored["legacy_killed"], "--run-id", stored[key]], db=test_db
    ) == 1
    assert _statuses(test_db, stored) == before
    assert "REFUSED, nothing written" in capsys.readouterr().out


def test_apply_needs_a_run_id(test_db):
    with pytest.raises(SystemExit):
        main(["--apply"], db=test_db)
