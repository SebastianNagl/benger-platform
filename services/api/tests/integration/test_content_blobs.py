"""The repeated texts of evaluation and generation rows live in content_blobs.

``TaskEvaluation.ground_truth`` / ``prediction`` and ``Generation.case_data``
keep their names and values for every reader and writer; these tests check
that a text is stored once, read back unchanged (also through an async
session, with no lazy load, when the query loads it), selectable as a
column, replaced by pointing to another blob, read from the old inline
column while a row has no reference, and deleted once no row references it
(a purged project leaves no text). An entity load without the texts reads
no blob, and a later read of a text is reported.
"""

import json
import logging
import uuid

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import MissingGreenlet
from sqlalchemy.orm import aliased

import content_blobs
from models import ContentBlob, Generation, TaskEvaluation
from tests.integration.test_project_purge import _seed_generated_project, run_purge
from tests.integration.test_participant_tier import _user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: Loader options of a query that reads the texts.
TE_TEXTS = content_blobs.undefer_texts(TaskEvaluation)
GEN_TEXTS = content_blobs.undefer_texts(Generation)


async def _refs(db, project_task_ids):
    rows = (
        await db.execute(
            text(
                "SELECT ground_truth, prediction, ground_truth_sha256, prediction_sha256 "
                "FROM task_evaluations WHERE task_id = ANY(:ids)"
            ),
            {"ids": list(project_task_ids)},
        )
    ).all()
    return rows


async def _bodies(db, shas):
    rows = await db.execute(
        select(ContentBlob.sha256, ContentBlob.body).where(ContentBlob.sha256.in_(list(shas)))
    )
    return dict(rows.all())


async def test_equal_texts_are_stored_once_and_read_back_unchanged(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=3)

    rows = await _refs(db, task_ids)
    assert len(rows) == 3
    assert {(r.ground_truth, r.prediction) for r in rows} == {(None, None)}
    assert len({r.ground_truth_sha256 for r in rows}) == 1
    assert len({r.prediction_sha256 for r in rows}) == 1
    bodies = await _bodies(db, {rows[0].ground_truth_sha256, rows[0].prediction_sha256})
    assert sorted(bodies.values()) == [json.dumps({"v": "a"}), json.dumps({"v": "b"})]

    case = (
        await db.execute(
            text("SELECT DISTINCT case_data, case_data_sha256 FROM generations WHERE task_id = ANY(:ids)"),
            {"ids": list(task_ids)},
        )
    ).all()
    assert len(case) == 1 and case[0].case_data is None
    assert (await _bodies(db, {case[0].case_data_sha256})) == {case[0].case_data_sha256: "Fall"}

    db.expunge_all()
    loaded = (
        await db.execute(
            select(TaskEvaluation).options(*TE_TEXTS).where(TaskEvaluation.task_id.in_(task_ids))
        )
    ).scalars().all()
    # Loaded with the entity: reading the attributes needs no further query.
    assert [(e.ground_truth, e.prediction) for e in loaded] == [({"v": "a"}, {"v": "b"})] * 3
    gens = (
        await db.execute(select(Generation).options(*GEN_TEXTS).where(Generation.task_id.in_(task_ids)))
    ).scalars().all()
    assert {g.case_data for g in gens} == {"Fall"}


async def test_a_column_select_returns_the_values(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    row = (
        await db.execute(
            select(TaskEvaluation.ground_truth, TaskEvaluation.prediction).where(
                TaskEvaluation.task_id == task_ids[0]
            )
        )
    ).one()
    assert (row.ground_truth, row.prediction) == ({"v": "a"}, {"v": "b"})
    assert (
        await db.execute(select(Generation.case_data).where(Generation.task_id == task_ids[0]).limit(1))
    ).scalar() == "Fall"


async def test_a_new_text_points_to_another_blob_and_leaves_the_old_one(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=2)
    first, second = (
        await db.execute(
            select(TaskEvaluation).where(TaskEvaluation.task_id.in_(task_ids)).order_by(TaskEvaluation.id)
        )
    ).scalars().all()
    old_sha = first.prediction_sha256
    first.prediction = {"v": "revised"}
    assert first.prediction == {"v": "revised"}
    await db.commit()

    assert first.prediction_sha256 != old_sha
    assert second.prediction_sha256 == old_sha
    bodies = await _bodies(db, {old_sha, first.prediction_sha256})
    assert bodies == {old_sha: json.dumps({"v": "b"}), first.prediction_sha256: json.dumps({"v": "revised"})}
    db.expunge_all()
    again = await db.get(TaskEvaluation, first.id, options=TE_TEXTS)
    assert again.prediction == {"v": "revised"}


async def test_a_row_without_a_reference_reads_its_inline_value_until_it_is_written(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    te = (await db.execute(select(TaskEvaluation).where(TaskEvaluation.task_id == task_ids[0]))).scalar_one()
    # A row as it was before migration 210: the values inline, no reference
    # (the move trigger would move them at once; off inside this test's
    # transaction only).
    await db.execute(text("ALTER TABLE task_evaluations DISABLE TRIGGER trg_task_evaluations_move_texts"))
    await db.execute(
        text(
            "UPDATE task_evaluations SET ground_truth = CAST(:gt AS json), "
            "prediction = CAST(:p AS json), ground_truth_sha256 = NULL, prediction_sha256 = NULL "
            "WHERE id = :id"
        ),
        {"gt": '"inline reference"', "p": '{"value": "inline answer"}', "id": te.id},
    )
    db.expunge_all()
    legacy = await db.get(TaskEvaluation, te.id, options=TE_TEXTS)
    assert (legacy.ground_truth, legacy.prediction) == ("inline reference", {"value": "inline answer"})
    assert (
        await db.execute(select(TaskEvaluation.prediction).where(TaskEvaluation.id == te.id))
    ).scalar() == {"value": "inline answer"}
    assert (
        await db.execute(
            text("SELECT prediction(te) ->> 'value' FROM task_evaluations te WHERE id = :id"),
            {"id": te.id},
        )
    ).scalar() == "inline answer"

    await db.execute(text("ALTER TABLE task_evaluations ENABLE TRIGGER trg_task_evaluations_move_texts"))
    legacy.prediction = {"value": "graded again"}
    await db.commit()
    stored = (
        await db.execute(
            text(
                "SELECT ground_truth, prediction, ground_truth_sha256, prediction_sha256 "
                "FROM task_evaluations WHERE id = :id"
            ),
            {"id": te.id},
        )
    ).one()
    # The write clears the inline answer with SQL NULL (JSON null would be
    # moved as the row's text) and moves the other inline text along (the
    # move trigger).
    assert (stored.ground_truth, stored.prediction) == (None, None)
    assert stored.prediction_sha256 == content_blobs.digest(json.dumps({"value": "graded again"}))
    assert await _bodies(db, {stored.ground_truth_sha256}) == {
        stored.ground_truth_sha256: '"inline reference"'
    }
    db.expunge_all()
    again = await db.get(TaskEvaluation, te.id, options=TE_TEXTS)
    assert (again.ground_truth, again.prediction) == ("inline reference", {"value": "graded again"})


async def test_core_rows_carry_references_and_their_blobs_are_written(async_test_db):
    db = async_test_db
    rows = [
        {"id": "a", "ground_truth": "Muster", "prediction": {"value": "x"}, "metrics": {}},
        {"id": "b", "ground_truth": "Muster", "prediction": {"value": "y"}, "metrics": {}},
        {"id": "c", "metrics": {}},
    ]

    def run(session):
        return content_blobs.externalize_rows(
            session.connection(), rows, content_blobs.TASK_EVALUATION_FIELDS
        )

    out = await db.run_sync(run)
    assert [sorted(r) for r in out] == [
        ["ground_truth_sha256", "id", "metrics", "prediction_sha256"],
        ["ground_truth_sha256", "id", "metrics", "prediction_sha256"],
        ["id", "metrics"],
    ]
    assert out[0]["ground_truth_sha256"] == out[1]["ground_truth_sha256"] == content_blobs.digest('"Muster"')
    bodies = await _bodies(db, {r[k] for r in out[:2] for k in ("ground_truth_sha256", "prediction_sha256")})
    assert sorted(bodies.values()) == ['"Muster"', '{"value": "x"}', '{"value": "y"}']
    assert rows[0]["ground_truth"] == "Muster"  # the caller's rows are left alone


async def test_a_purged_project_leaves_no_text_behind(async_test_db):
    db = async_test_db
    owner = await _user(db)
    doomed, doomed_tasks = await _seed_generated_project(db, owner, tasks=2, deleted=True)
    kept, kept_tasks = await _seed_generated_project(db, owner, tasks=1)
    # A text only the doomed project holds.
    only = (
        await db.execute(select(TaskEvaluation).where(TaskEvaluation.task_id == doomed_tasks[0]))
    ).scalar_one()
    only.ground_truth = "Nur im gelöschten Projekt"
    await db.commit()
    only_sha = only.ground_truth_sha256
    shared_sha = content_blobs.digest(json.dumps({"v": "a"}))

    from models import ProjectPurgeJob

    job = ProjectPurgeJob(id=str(uuid.uuid4()), project_id=doomed.id, status="pending", progress=0)
    db.add(job)
    await db.commit()
    await run_purge(db, job.id)
    deleted = await db.run_sync(lambda s: content_blobs.sweep_orphans(s, min_age_seconds=0))

    assert deleted >= 1
    present = await _bodies(db, {only_sha, shared_sha, content_blobs.digest("Fall")})
    assert only_sha not in present
    assert set(present) == {shared_sha, content_blobs.digest("Fall")}
    kept_row = (
        await db.execute(
            select(TaskEvaluation).options(*TE_TEXTS).where(TaskEvaluation.task_id == kept_tasks[0])
        )
    ).scalar_one()
    assert kept_row.ground_truth == {"v": "a"}


async def test_young_orphans_are_kept(async_test_db):
    db = async_test_db
    sha = content_blobs.digest("frisch")
    await db.run_sync(lambda s: content_blobs.store(s.connection(), {sha: "frisch"}))
    await db.commit()
    # Other orphans of the database may go; this one is too young.
    await db.run_sync(lambda s: content_blobs.sweep_orphans(s))
    assert await _bodies(db, {sha}) == {sha: "frisch"}
    await db.run_sync(lambda s: content_blobs.sweep_orphans(s, min_age_seconds=0))
    assert await _bodies(db, {sha}) == {}


async def test_export_batching_counts_the_referenced_texts(async_test_db):
    from export_stream import _payload_size

    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    size = (
        await db.execute(
            select(func.sum(_payload_size(TaskEvaluation))).where(TaskEvaluation.task_id == task_ids[0])
        )
    ).scalar()
    assert size >= len(json.dumps({"v": "a"})) + len(json.dumps({"v": "b"}))
    gen_size = (
        await db.execute(
            select(func.sum(_payload_size(Generation))).where(Generation.task_id == task_ids[0])
        )
    ).scalar()
    assert gen_size >= 2 * (len("Fall") + len("Antwort"))


async def test_the_background_move_and_the_trigger_leave_no_inline_text(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=2)
    first, second = (
        await db.execute(
            select(TaskEvaluation.id).where(TaskEvaluation.task_id.in_(task_ids)).order_by(TaskEvaluation.id)
        )
    ).scalars().all()
    # A raw write of an inline value is moved by the trigger right away.
    await db.execute(
        text("UPDATE task_evaluations SET prediction = CAST(:p AS json) WHERE id = :id"),
        {"p": '"roh geschrieben"', "id": first},
    )
    # A row from before migration 210 waits for the background move.
    await db.execute(text("ALTER TABLE task_evaluations DISABLE TRIGGER trg_task_evaluations_move_texts"))
    await db.execute(
        text(
            "UPDATE task_evaluations SET ground_truth = CAST(:g AS json), ground_truth_sha256 = NULL "
            "WHERE id = :id"
        ),
        {"g": '"alt"', "id": second},
    )
    await db.execute(text("ALTER TABLE task_evaluations ENABLE TRIGGER trg_task_evaluations_move_texts"))

    moved = await db.run_sync(lambda s: content_blobs.move_inline_texts(s))
    assert moved["task_evaluations"] >= 1
    rows = (
        await db.execute(
            text(
                "SELECT id, ground_truth, prediction FROM task_evaluations WHERE id IN (:a, :b)"
            ),
            {"a": first, "b": second},
        )
    ).all()
    assert {(r.ground_truth, r.prediction) for r in rows} == {(None, None)}
    db.expunge_all()
    assert (await db.get(TaskEvaluation, first, options=TE_TEXTS)).prediction == "roh geschrieben"
    assert (await db.get(TaskEvaluation, second, options=TE_TEXTS)).ground_truth == "alt"


async def _lose_prediction(db, te_id):
    # What a writer of the previous release leaves after migration 210: the
    # inline value cleared by the trigger and no reference.
    await db.execute(
        text("UPDATE task_evaluations SET prediction = NULL, prediction_sha256 = NULL WHERE id = :id"),
        {"id": te_id},
    )


def _errors(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "content_blobs" and r.levelname == "ERROR"]


async def test_a_row_without_text_or_reference_is_logged_when_read(async_test_db, caplog):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    te = (await db.execute(select(TaskEvaluation).where(TaskEvaluation.task_id == task_ids[0]))).scalar_one()
    await _lose_prediction(db, te.id)
    db.expunge_all()

    with caplog.at_level(logging.ERROR, logger="content_blobs"):
        lost = await db.get(TaskEvaluation, te.id, options=TE_TEXTS)
        assert lost.prediction is None
        assert lost.prediction is None
        assert lost.ground_truth is not None
    errors = _errors(caplog)
    assert len(errors) == 1
    assert "task_evaluations" in errors[0] and te.id in errors[0] and "prediction" in errors[0]


async def _evaluation_ids(db, task_ids):
    return [
        (await db.execute(select(TaskEvaluation.id).where(TaskEvaluation.task_id == task_id))).scalars().first()
        for task_id in task_ids
    ]


async def _leave_inline(db, te_id):
    # A row from before migration 210, waiting for the background move.
    await db.execute(text("ALTER TABLE task_evaluations DISABLE TRIGGER trg_task_evaluations_move_texts"))
    await db.execute(
        text(
            "UPDATE task_evaluations SET ground_truth = CAST(:g AS json), ground_truth_sha256 = NULL "
            "WHERE id = :id"
        ),
        {"g": '"alt"', "id": te_id},
    )
    await db.execute(text("ALTER TABLE task_evaluations ENABLE TRIGGER trg_task_evaluations_move_texts"))


async def test_the_background_move_reports_rows_without_text_and_finishes(async_test_db, caplog):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=2)
    te_id, inline_id = await _evaluation_ids(db, task_ids)
    await _lose_prediction(db, te_id)
    await _leave_inline(db, inline_id)

    with caplog.at_level(logging.ERROR, logger="content_blobs"):
        moved = await db.run_sync(lambda s: content_blobs.move_inline_texts(s, batch=5))
    assert moved == {"task_evaluations": 1, "generations": 0}
    errors = [e for e in _errors(caplog) if "task_evaluations" in e]
    assert len(errors) == 1
    assert te_id in errors[0]
    assert (
        await db.execute(
            text("SELECT prediction, prediction_sha256 FROM task_evaluations WHERE id = :id"), {"id": te_id}
        )
    ).one() == (None, None)


async def test_a_move_run_that_moves_nothing_reports_nothing(async_test_db, caplog):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    (te_id,) = await _evaluation_ids(db, task_ids)
    await _lose_prediction(db, te_id)

    with caplog.at_level(logging.ERROR, logger="content_blobs"):
        moved = await db.run_sync(lambda s: content_blobs.move_inline_texts(s, batch=5))
    assert moved == {"task_evaluations": 0, "generations": 0}
    assert _errors(caplog) == []


async def _loaded_without_texts(db, task_id):
    db.expunge_all()
    return (
        await db.execute(select(TaskEvaluation).where(TaskEvaluation.task_id == task_id))
    ).scalar_one()


async def test_an_entity_load_reads_no_blob_unless_the_query_asks(async_test_db):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    connection = (await db.connection()).sync_connection
    seen = []

    def listen(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(connection, "before_cursor_execute", listen)
    try:
        row = await _loaded_without_texts(db, task_ids[0])
        # No lookup of the deferred texts; the judge prompts load with the
        # entity, as their inline column did (models.TaskEvaluation).
        assert not [
            s for s in seen if "ground_truth_sha256 =" in s or "prediction_sha256 =" in s
        ]
        assert {"_ground_truth_text", "_prediction_text"} <= sa_inspect(row).unloaded
        assert "_judge_prompts_used_text" not in sa_inspect(row).unloaded
        assert row.metrics == {"score": 1}

        db.expunge_all()
        seen.clear()
        row = (
            await db.execute(
                select(TaskEvaluation).options(*TE_TEXTS).where(TaskEvaluation.task_id == task_ids[0])
            )
        ).scalar_one()
        assert (row.ground_truth, row.prediction) == ({"v": "a"}, {"v": "b"})
        # One query, the lookups inside it.
        assert len(seen) == 1 and content_blobs.TABLE in seen[0]

        seen.clear()
        gen = (
            await db.execute(
                select(Generation)
                .options(*GEN_TEXTS)
                .where(Generation.task_id == task_ids[0])
                .limit(1)
            )
        ).scalar_one()
        assert gen.case_data == "Fall" and len(seen) == 1
    finally:
        event.remove(connection, "before_cursor_execute", listen)


async def test_a_text_read_lazily_on_an_async_session_is_reported_and_fails(
    async_test_db, monkeypatch
):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    row = await _loaded_without_texts(db, task_ids[0])
    reported = []
    monkeypatch.setattr(
        content_blobs, "lazy_text_load_handler", lambda message, site: reported.append((message, site))
    )

    with pytest.raises(MissingGreenlet):
        row.prediction
    assert len(reported) == 1
    message, (path, _line) = reported[0]
    assert "TaskEvaluation.prediction" in message and "undefer_texts" in message
    assert path == __file__


async def test_the_test_suite_fails_a_lazy_text_read_in_product_code(async_test_db):
    """The suite's handler (tests/conftest.py) raises for a read outside the
    tests, before the load: here the export serializer on a row loaded
    without its texts."""
    from serializers import serialize_task_evaluation

    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=1)
    row = await _loaded_without_texts(db, task_ids[0])

    with pytest.raises(content_blobs.LazyTextLoad, match="serializers.py"):
        serialize_task_evaluation(row, mode="full")


async def test_a_lazy_text_read_on_a_sync_session_works_and_warns_once_per_site(
    async_test_db, monkeypatch, caplog
):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=3)
    monkeypatch.setattr(content_blobs, "lazy_text_load_handler", content_blobs._warn_once_per_site)
    monkeypatch.setattr(content_blobs, "_warned_sites", set())
    db.expunge_all()

    def read(session):
        rows = session.query(TaskEvaluation).filter(TaskEvaluation.task_id.in_(task_ids)).all()
        return [row.prediction for row in rows]

    with caplog.at_level(logging.WARNING, logger="content_blobs"):
        values = await db.run_sync(read)
    assert values == [{"v": "b"}] * 3
    warnings = [r.getMessage() for r in caplog.records if r.name == "content_blobs"]
    assert len(warnings) == 1
    assert "TaskEvaluation.prediction" in warnings[0] and __file__ in warnings[0]


async def test_undefer_texts_names_fields_and_takes_aliases():
    alias = aliased(TaskEvaluation)
    # The judge prompts' option is a no-op: they are never deferred.
    assert len(content_blobs.undefer_texts(TaskEvaluation)) == 3
    assert len(content_blobs.undefer_texts(alias, "prediction")) == 1
    assert len(content_blobs.undefer_texts(Generation)) == 1
    with pytest.raises(ValueError, match="case_data"):
        content_blobs.undefer_texts(TaskEvaluation, "case_data")


#: One judge call's prompt provenance (migration 213).
PROMPTS = {"system_prompt": "Du bist Korrektor.", "evaluation_prompt": "Bewerte.", "task_rubric_id": "r1"}


async def test_judge_prompts_are_stored_once_and_none_stores_no_blob(async_test_db, caplog):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=3)
    first, second, third = (
        await db.execute(
            select(TaskEvaluation).where(TaskEvaluation.task_id.in_(task_ids)).order_by(TaskEvaluation.id)
        )
    ).scalars().all()
    first.judge_prompts_used = dict(PROMPTS)
    second.judge_prompts_used = dict(PROMPTS)
    third.judge_prompts_used = None
    await db.commit()
    ids = [first.id, second.id, third.id]

    stored = (
        await db.execute(
            text(
                "SELECT id, judge_prompts_used_inline, judge_prompts_used_sha256 FROM task_evaluations "
                "WHERE id = ANY(:ids) ORDER BY id"
            ),
            {"ids": ids},
        )
    ).all()
    assert [r.judge_prompts_used_inline for r in stored] == [None] * 3
    sha = content_blobs.digest(json.dumps(PROMPTS))
    assert [r.judge_prompts_used_sha256 for r in stored] == [sha, sha, None]
    assert await _bodies(db, {sha}) == {sha: json.dumps(PROMPTS)}

    db.expunge_all()
    with caplog.at_level(logging.ERROR, logger="content_blobs"):
        loaded = {
            e.id: e.judge_prompts_used
            for e in (
                await db.execute(select(TaskEvaluation).where(TaskEvaluation.id.in_(ids)))
            ).scalars()
        }
    assert loaded == {first.id: PROMPTS, second.id: PROMPTS, third.id: None}
    # A row without judge prompts is no lost text.
    assert _errors(caplog) == []
    assert (
        await db.execute(select(TaskEvaluation.judge_prompts_used).where(TaskEvaluation.id == first.id))
    ).scalar() == PROMPTS
    # Raw SQL in attribute notation (the rubric overlay's) reads the function.
    assert (
        await db.execute(
            text("SELECT te.judge_prompts_used::jsonb ->> 'task_rubric_id' FROM task_evaluations te WHERE id = :id"),
            {"id": first.id},
        )
    ).scalar() == "r1"


async def test_inline_judge_prompts_read_until_the_background_move_takes_them(async_test_db, caplog):
    db = async_test_db
    owner = await _user(db)
    _p, task_ids = await _seed_generated_project(db, owner, tasks=2)
    with_prompts, json_null = await _evaluation_ids(db, task_ids)
    # Rows as they were before migration 213: the value inline, no reference;
    # the JSON column stored None as JSON null.
    for te_id, value in ((with_prompts, json.dumps(PROMPTS)), (json_null, "null")):
        await db.execute(
            text("UPDATE task_evaluations SET judge_prompts_used_inline = CAST(:v AS json) WHERE id = :id"),
            {"v": value, "id": te_id},
        )
    db.expunge_all()
    assert (await db.get(TaskEvaluation, with_prompts)).judge_prompts_used == PROMPTS
    assert (await db.get(TaskEvaluation, json_null)).judge_prompts_used is None

    with caplog.at_level(logging.ERROR, logger="content_blobs"):
        moved = await db.run_sync(lambda s: content_blobs.move_inline_texts(s, batch=5))
    assert moved == {"task_evaluations": 2, "generations": 0}
    assert _errors(caplog) == []
    rows = dict(
        (
            await db.execute(
                text(
                    "SELECT id, judge_prompts_used_sha256 FROM task_evaluations "
                    "WHERE id = ANY(:ids) AND judge_prompts_used_inline IS NULL"
                ),
                {"ids": [with_prompts, json_null]},
            )
        ).all()
    )
    assert rows == {with_prompts: content_blobs.digest(json.dumps(PROMPTS)), json_null: None}
    db.expunge_all()
    assert (await db.get(TaskEvaluation, with_prompts)).judge_prompts_used == PROMPTS
    assert (await db.get(TaskEvaluation, json_null)).judge_prompts_used is None


async def test_core_rows_carry_the_judge_prompts_reference(async_test_db):
    db = async_test_db
    rows = [
        {"id": "a", "judge_prompts_used": dict(PROMPTS), "metrics": {}},
        {"id": "b", "judge_prompts_used": None, "metrics": {}},
    ]

    def run(session):
        return content_blobs.externalize_rows(
            session.connection(), rows, content_blobs.TASK_EVALUATION_FIELDS
        )

    out = await db.run_sync(run)
    assert [r["judge_prompts_used_sha256"] for r in out] == [content_blobs.digest(json.dumps(PROMPTS)), None]
    assert all("judge_prompts_used" not in r for r in out)