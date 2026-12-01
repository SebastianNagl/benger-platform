"""One rule for the current grading, in Python and in SQL, on the same rows.

``current_scores`` ranks the rows of a cell in Python (over full metrics, or
over the lite metrics of the ``task_evaluation_metric_keys`` mirror plus its
``review_status`` and ``has_result`` columns) and in SQL (a ``row_number()``
window ordered by ``sql_current_rank_order``, over the mirror or over the
full metrics). The audit found the two disagreeing: a held draft ranked as
the current grading (B5), and a feedback-only judge result counted as a
result in Python but not in SQL or over lite metrics (B6). Every path below
must pick the same current row of every cell, and the SQL twins of the two
row rules (``task_evaluation_review_status``, ``task_evaluation_has_result``)
must agree with Python on every shape. Since core 2.101 a plain batch row
(``grading_origin`` ``batch``, ``task_evaluation_gap_fill_only``) ranks below
every other row with a result in all of them, the oldest such row first.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

import current_scores as cs
from metric_filters import row_review_status
from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
from models import TaskEvaluationMetricKeys as MK
from project_models import Annotation, Project, Task

pytestmark = pytest.mark.integration

CFG = "llm_judge_custom-parity"
T0 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
CONFIGS = {
    CFG: {
        "id": CFG, "metric": "llm_judge_custom",
        "prediction_fields": ["human:loesung"],
        "reference_fields": ["task.musterloesung"],
    }
}


def _uid() -> str:
    return str(uuid.uuid4())


def _judge(value, status=None, **details):
    blob = {"value": value}
    if status is not None:
        details["review"] = {"status": status}
    if details:
        blob["details"] = details
    return {"llm_judge_custom": blob}


FAILED = {"llm_judge_custom": {"value": None, "error": "judge failed"}}


def _released_by(value, who, reason=None):
    review = {"status": "released", "released_by": who}
    if reason:
        review["reason"] = reason
    return {"llm_judge_custom": {"value": value, "details": {"review": review}}}


# Per cell (one answer each): its rows as (minutes after T0, metrics), and
# the expected (current, waiting draft) as indexes into those rows.
CELLS = {
    "held draft after a released grade": (
        [(0, _judge(0.8, "released")), (60, _judge(0.3, "draft"))], (0, 1),
    ),
    "re-grade draft after a never-held grade": (
        [(0, _judge(0.8)), (60, _judge(0.4, "draft", reason="regrade"))], (0, 1),
    ),
    "released re-grade": (
        [(0, _judge(0.8, "released")), (60, _judge(0.4, "released"))], (1, None),
    ),
    "only a draft": ([(0, _judge(0.5, "draft"))], (None, 0)),
    "draft older than the current grade": (
        [(0, _judge(0.3, "draft")), (60, _judge(0.8))], (1, None),
    ),
    "held draft before a failed retry": ([(0, _judge(0.5, "draft")), (10, FAILED)], (1, 0)),
    "feedback-only result before a failed retry": (
        [(0, _judge(None, "released", feedback_only=True)), (10, FAILED)], (0, None),
    ),
    "waiting feedback-only result": (
        [(0, _judge(0.7)), (10, _judge(None, feedback_only=True))], (0, 1),
    ),
    "only failures": ([(0, FAILED), (10, FAILED)], (1, None)),
    "score before a failure": ([(0, _judge(0.6)), (10, FAILED)], (0, None)),
    "legacy korrektur blob before a failure": (
        [(0, {"korrektur_falloesung": {"total_score": 51.5}}), (10, FAILED)], (0, None),
    ),
    "multi-output value before a failure": (
        [(0, {"rouge": {"value": {"f1": 0.4, "p": 0.5}, "primary_metric_key": "f1"}}), (5, FAILED)],
        (0, None),
    ),
    "flat row with a waiting details sibling": (
        [
            (0, {"llm_judge_custom": 0.9}),
            (5, {"llm_judge_custom": 0.2, "llm_judge_custom_details": {"review": {"status": "draft"}}}),
        ],
        (0, 1),
    ),
    "checked but not released": (
        [(0, _judge(0.9, "released")), (5, _judge(0.1, "checked"))], (0, 1),
    ),
    "peer feedback next to a staff grade": (
        [
            (0, {"korrektur_feedback": {"value": 0.75}}),
            (60, {"korrektur_peer": {"value": None, "details": {"feedback_only": True}}}),
        ],
        (0, None),
    ),
    "peer feedback alone": (
        [(0, {"korrektur_peer": {"value": None, "details": {"feedback_only": True}}})], (0, None),
    ),
    # Core 2.101: (minutes, metrics, grading_origin).
    "plain batch after the grading on submit": (
        [(0, _judge(0.8), "submit"), (60, _released_by(0.3, "judge", "batch"), "batch")], (0, None),
    ),
    "plain batch after a legacy grade": (
        [(0, _judge(0.8)), (60, _judge(0.3), "batch")], (0, None),
    ),
    "plain batch fills a failed grading on submit": (
        [(0, FAILED, "submit"), (60, _released_by(0.3, "judge", "batch"), "batch")], (1, None),
    ),
    "failed plain batch after a failed grading on submit": (
        [(0, FAILED, "submit"), (60, FAILED, "batch")], (0, None),
    ),
    "re-grade after the grading on submit": (
        [(0, _judge(0.8), "submit"), (60, _released_by(0.3, "judge", "regrade"), "regrade")],
        (1, None),
    ),
    "plain batch a teacher released": (
        [(0, _judge(0.8), "submit"), (60, _released_by(0.3, "teacher"), "batch")], (1, None),
    ),
    "held plain batch draft next to the grading on submit": (
        [(0, _judge(0.8, "released"), "submit"), (60, _judge(0.3, "draft", reason="held"), "batch")],
        (0, None),
    ),
    "withdrawn feedback batch row after the grading on submit": (
        [(0, _judge(0.8), "submit"), (60, _judge(None, feedback_only=True), "batch")], (0, None),
    ),
    "feedback-only gap fill": (
        [
            (0, FAILED, "submit"),
            (60, {"llm_judge_custom": {"value": None, "details": {
                "feedback_only": True,
                "review": {"status": "released", "released_by": "judge", "reason": "batch"},
            }}}, "batch"),
        ],
        (1, None),
    ),
    "second batch over a gap fill": (
        [
            (0, FAILED, "submit"),
            (30, _released_by(0.3, "judge", "batch"), "batch"),
            (60, _released_by(0.6, "judge", "batch"), "batch"),
        ],
        (1, None),
    ),
    "two rows of one run in one cell": (
        [(30, _released_by(0.3, "judge", "batch"), "batch"),
         (30, _released_by(0.9, "judge", "batch"), "batch")],
        (0, None),
    ),
    "batch after a stored gap fill": (
        [
            (0, FAILED, "submit"),
            (30, _released_by(0.3, "judge", "batch"), "gap_fill"),
            (60, _released_by(0.6, "judge", "batch"), "batch"),
        ],
        (1, None),
    ),
    "re-grade after a stored gap fill": (
        [
            (0, _released_by(0.3, "judge", "batch"), "gap_fill"),
            (60, _released_by(0.6, "judge", "regrade"), "regrade"),
        ],
        (1, None),
    ),
    "plain batch between an older grade and a newer failure": (
        [
            (0, _judge(0.8), "submit"),
            (30, _released_by(0.3, "judge", "batch"), "batch"),
            (60, FAILED, "submit"),
        ],
        (0, None),
    ),
    "plain batch with a result before a newer failure": (
        [(30, _released_by(0.3, "judge", "batch"), "batch"), (60, FAILED, "submit")],
        (0, None),
    ),
    "failed first gap fill then a successful one": (
        [(0, FAILED, "batch"), (60, _released_by(0.6, "judge", "batch"), "batch")], (1, None),
    ),
}


@pytest.fixture
def parity_rows(test_db, test_users):
    admin = test_users[0]
    project = Project(
        id=_uid(), title=f"Parity {_uid()[:8]}", created_by=admin.id,
        label_config='<View><Text name="text" value="$text"/>'
        '<TextArea name="loesung" toName="text"/></View>',
        evaluation_config={"evaluation_configs": list(CONFIGS.values())},
    )
    test_db.add(project)
    test_db.flush()
    run = EvaluationRun(
        id=_uid(), project_id=project.id, model_id="immediate",
        evaluation_type_ids=["llm_judge_custom"], metrics={}, status="completed",
        created_by=admin.id,
    )
    test_db.add(run)
    test_db.flush()
    # One judge run per row of a cell: a cell's rows are separate gradings.
    judges = []
    for index in range(max(len(rows) for rows, _want in CELLS.values())):
        judge = EvaluationJudgeRun(id=_uid(), evaluation_id=run.id, judge_model_id="gpt-4o",
                                   run_index=index, status="completed")
        test_db.add(judge)
        judges.append(judge)
    test_db.flush()
    expected = {}
    for inner_id, (name, (rows, (current, draft))) in enumerate(CELLS.items(), start=1):
        # One task per cell: an account answers a task once.
        task = Task(id=_uid(), project_id=project.id, inner_id=inner_id,
                    data={"text": "Fall"}, created_by=admin.id)
        test_db.add(task)
        test_db.flush()
        ann = Annotation(id=_uid(), task_id=task.id, project_id=project.id,
                         completed_by=admin.id, result=[], was_cancelled=False)
        test_db.add(ann)
        test_db.flush()
        # A cell's row ids ascend with the row index, so rows of the same
        # minute break their tie in the order listed.
        cell_ids = sorted(_uid() for _ in rows)
        ids = []
        for index, (minutes, metrics, *origin) in enumerate(rows):
            row = TaskEvaluation(
                id=cell_ids[index], evaluation_id=run.id, judge_run_id=judges[index].id, task_id=task.id,
                annotation_id=ann.id, field_name="human:loesung", evaluation_config_id=CFG,
                answer_type="text", ground_truth="M", prediction="A", metrics=metrics,
                passed=True, created_at=T0 + timedelta(minutes=minutes),
                grading_origin=origin[0] if origin else None,
            )
            test_db.add(row)
            ids.append(row.id)
        expected[ann.id] = (
            name,
            ids[current] if current is not None else None,
            ids[draft] if draft is not None else None,
        )
    test_db.commit()
    return run.id, expected


def _by_annotation(picks):
    return {
        key[1]: (
            pick.current and cs.row_id(pick.current),
            pick.draft and cs.row_id(pick.draft),
        )
        for key, pick in picks.items()
    }


def _python_full(test_db, run_id):
    rows = test_db.query(TaskEvaluation).filter(TaskEvaluation.evaluation_id == run_id).all()
    return _by_annotation(cs.pick_cells(rows, CONFIGS))


def _python_mirror(test_db, run_id):
    rows = test_db.execute(
        select(
            MK.task_evaluation_id.label("id"), MK.task_id, MK.annotation_id, MK.generation_id,
            MK.field_name, MK.evaluation_config_id, MK.metrics_lite.label("metrics"),
            MK.created_at, MK.review_status, MK.has_result, MK.gap_fill_only, MK.grading_origin,
        ).where(MK.evaluation_id == run_id)
    ).all()
    return _by_annotation(cs.pick_cells(rows, CONFIGS))


def _sql_current(test_db, *, subject, config, field, metrics, created, row_id, review, has_result,
                 gap_fill, where):
    ranked = (
        select(
            subject.label("annotation_id"),
            row_id.label("id"),
            func.row_number().over(
                partition_by=cs.sql_cell_partition(subject, config, field, CONFIGS),
                order_by=cs.sql_current_rank_order(
                    metrics, created, row_id, review_col=review, has_result_col=has_result,
                    gap_fill_col=gap_fill,
                ),
            ).label("rn"),
            cs.sql_awaits_release(review, metrics).label("awaits_release"),
        )
        .where(where)
        .subquery()
    )
    return {
        r.annotation_id: r.id
        for r in test_db.execute(
            select(ranked.c.annotation_id, ranked.c.id).where(
                ranked.c.rn == 1, ~ranked.c.awaits_release
            )
        ).all()
    }


def test_every_path_picks_the_same_current_grading(test_db, parity_rows):
    run_id, expected = parity_rows
    want = {ann: (current, draft) for ann, (_name, current, draft) in expected.items()}
    names = {ann: name for ann, (name, _c, _d) in expected.items()}

    full = _python_full(test_db, run_id)
    mirror = _python_mirror(test_db, run_id)
    for ann in want:
        assert full.get(ann, (None, None)) == want[ann], names[ann]
        assert mirror.get(ann, (None, None)) == want[ann], names[ann]

    sql_mirror = _sql_current(
        test_db, subject=MK.annotation_id, config=MK.evaluation_config_id,
        field=MK.field_name, metrics=MK.metrics_lite, created=MK.created_at,
        row_id=MK.task_evaluation_id, review=MK.review_status, has_result=MK.has_result,
        gap_fill=MK.gap_fill_only, where=MK.evaluation_id == run_id,
    )
    sql_full = _sql_current(
        test_db, subject=TaskEvaluation.annotation_id,
        config=TaskEvaluation.evaluation_config_id, field=TaskEvaluation.field_name,
        metrics=TaskEvaluation.metrics, created=TaskEvaluation.created_at,
        row_id=TaskEvaluation.id,
        review=cs.sql_review_status(TaskEvaluation.metrics),
        has_result=cs.sql_has_result(TaskEvaluation.metrics),
        gap_fill=cs.sql_gap_fill_only(TaskEvaluation.metrics, TaskEvaluation.grading_origin),
        where=TaskEvaluation.evaluation_id == run_id,
    )
    want_current = {ann: current for ann, (current, _draft) in want.items() if current}
    assert sql_mirror == want_current
    assert sql_full == want_current


def test_the_mirror_columns_follow_updates(test_db, parity_rows):
    """A teacher's release rewrites the row's metrics; the trigger keeps the
    mirror's release state in step."""
    run_id, expected = parity_rows
    ann, (_name, _current, draft_id) = next(
        (a, v) for a, v in expected.items() if v[0] == "held draft after a released grade"
    )
    row = test_db.get(TaskEvaluation, draft_id)
    row.metrics = _judge(0.3, "released")
    test_db.commit()
    assert test_db.get(MK, draft_id).review_status == "released"
    assert _python_mirror(test_db, run_id)[ann] == (draft_id, None)


def test_a_teacher_release_lifts_a_batch_row_in_the_mirror(test_db, parity_rows):
    """The overlay's release writes ``released_by = "teacher"`` into the
    row's metrics; the trigger recomputes ``gap_fill_only``, so the released
    batch row becomes the current grading in every reader."""
    run_id, expected = parity_rows
    ann, (_name, submit_id, _draft) = next(
        (a, v) for a, v in expected.items() if v[0] == "plain batch after the grading on submit"
    )
    batch_id = next(
        r.id for r in test_db.query(TaskEvaluation).filter(
            TaskEvaluation.annotation_id == ann, TaskEvaluation.grading_origin == "batch"
        )
    )
    mirror = test_db.get(MK, batch_id)
    assert (mirror.grading_origin, mirror.gap_fill_only) == ("batch", True)
    row = test_db.get(TaskEvaluation, batch_id)
    row.metrics = _released_by(0.3, "teacher")
    test_db.commit()
    test_db.expire_all()
    assert test_db.get(MK, batch_id).gap_fill_only is False
    assert _python_mirror(test_db, run_id)[ann] == (batch_id, None)
    assert _python_full(test_db, run_id)[ann] == (batch_id, None)
    assert submit_id != batch_id


SHAPES = [
    None, "text", [], {}, {"bleu": 0.4}, {"bleu": True}, {"error": 1.0},
    {"m": {"value": 0.4}}, {"m": {"value": True}}, {"m": {"value": None, "error": "x"}},
    {"m_response": 4}, {"m_response": {"score": 4}}, {"m": {"score": 4}}, {"m": {"total_score": 2}},
    {"m": {"value": {"f1": 0.4}}}, {"m": {"value": {"f1": "x", "p": 0.2}}},
    {"m": {"value": {"f1": "x", "p": 0.2}, "primary_metric_key": "p"}},
    {"m": {"value": {"f1": 0.1}, "primary_metric_key": 5}},
    {"m": {"value": {"": 0.1}}}, {"m": {"value": {}, "score": 1}},
    {"m": {"value": None, "details": {"feedback_only": True}}},
    {"m": {"value": None, "details": {"feedback_only": True}, "error": "boom"}},
    {"m": {"value": None, "details": {"feedback_only": True}, "error": ""}},
    {"m": {"value": None, "details": {"feedback_only": True}, "error": 0}},
    {"m": {"value": None, "details": {"feedback_only": True}, "error": False}},
    {"m": {"value": None, "details": {"feedback_only": "true"}}},
    {"m": {"value": 0.5, "details": {"review": {"status": "draft"}}}},
    {"m": {"value": 0.5, "details": {"review": {"status": "released"}}}},
    {"m": {"value": 0.5, "details": {"review": {"status": None}, "feedback_only": True}}},
    {"m": {"value": 0.5, "details": {"review": {"status": 3}}}},
    {"m": {"value": 0.5, "details": {"review": "released"}}},
    {"m": {"value": 0.5, "details": {"review": {"status": "released"}, "feedback_only": True}}},
    {
        "a": {"value": 0.5, "details": {"review": {"status": "released"}}},
        "b": {"value": 0.5, "details": {"review": {"status": "zz-check"}}},
        "c": {"value": 0.5, "details": {"review": {"status": "draft"}}},
    },
    {"m": 0.5, "m_details": {"review": {"status": "draft"}}},
    {"m": 0.5, "m_details": {"feedback_only": True}},
    {"m_details": {"details": {"review": {"status": "released"}}, "review": {"status": "draft"}}},
]


@pytest.mark.parametrize("metrics", SHAPES)
def test_the_sql_twins_agree_with_python(test_db, metrics):
    # Python reads the stored JSONB back (its key order is the one every
    # reader sees), so compare on the round-tripped value.
    stored, status, has_result = test_db.execute(
        text(
            "SELECT CAST(:m AS jsonb), task_evaluation_review_status(CAST(:m AS jsonb)), "
            "task_evaluation_has_result(CAST(:m AS jsonb))"
        ),
        {"m": json.dumps(metrics)},
    ).one()
    assert status == row_review_status(stored)
    assert has_result is cs.row_has_score(stored)


TEACHER_SHAPES = SHAPES + [
    {"m": {"value": 0.5, "details": {"review": {"status": "released", "released_by": "teacher"}}}},
    {"m": {"value": 0.5, "details": {"review": {"status": "released", "released_by": "judge"}}}},
    {"m": {"value": 0.5, "details": {"review": {"status": "draft", "released_by": "teacher"}}}},
    {"m": 0.5, "m_details": {"review": {"status": "released", "released_by": "teacher"}}},
    {"m_details": {"details": {"review": {"status": "released", "released_by": "teacher"}}}},
    {"m": {"value": 0.5, "details": {"review": ["released", "teacher"]}}},
]


@pytest.mark.parametrize("origin", [None, "submit", "regrade", "batch", "gap_fill"])
@pytest.mark.parametrize("metrics", TEACHER_SHAPES)
def test_the_gap_fill_twin_agrees_with_python(test_db, metrics, origin):
    stored, gap_fill_only = test_db.execute(
        text(
            "SELECT CAST(:m AS jsonb), "
            "task_evaluation_gap_fill_only(CAST(:o AS varchar), CAST(:m AS jsonb))"
        ),
        {"m": json.dumps(metrics), "o": origin},
    ).one()
    assert gap_fill_only is cs.gap_fill_only(origin, stored)
