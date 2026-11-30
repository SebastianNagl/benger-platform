"""People of the grading review history live only in columns (core 2.97).

``grading_review_events`` is append-only. Its review snapshots
(``review_before`` / ``review_after``) used to carry ``reviewed_by`` and
``checked_by`` (user ids), so deleting an account emptied ``actor_id`` and
left the same id in the JSON for good. Now:

- a writer that hands in snapshots with those keys (the overlay's
  ``record_events`` does, up to its 2.97 update) gets them moved to the
  person columns on insert, and the JSON keeps none;
- a writer that sets the columns itself (the 2.97 shape) is stored as is;
- deleting the account empties every column that named the person, through
  the trigger's one exception, and nothing else of the entry changes;
- the same holds for a ``diff`` whose ``changes`` list has an entry for
  ``reviewed_by`` or ``checked_by``;
- no path stores a person in the JSON (a CHECK refuses it).
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

T = "2026-11-21T10:30:00+00:00"


def _user(db, tag, *, superadmin=False):
    from models import User

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=str(uuid.uuid4()), username=f"grp-{tag}-{suffix}",
        email=f"grp-{tag}-{suffix}@example.com", hashed_password="x", name=f"Person {tag}",
        is_superadmin=superadmin,
    )
    db.add(user)
    db.flush()
    return user


@pytest.fixture
def seed(test_db: Session):
    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation
    from project_models import Annotation, Project, Task

    db = test_db
    owner = _user(db, "owner")
    # delete_user needs another superadmin to hand ownership to.
    _user(db, "admin", superadmin=True)
    checker, reviewer, student = _user(db, "checker"), _user(db, "reviewer"), _user(db, "student")
    project = Project(id=str(uuid.uuid4()), title="grp", created_by=owner.id)
    db.add(project)
    db.flush()
    task = Task(id=str(uuid.uuid4()), project_id=project.id, data={"text": "x"}, inner_id=1)
    db.add(task)
    db.flush()
    annotation = Annotation(
        id=str(uuid.uuid4()), task_id=task.id, project_id=project.id,
        completed_by=student.id, result=[],
    )
    run = EvaluationRun(
        id=str(uuid.uuid4()), project_id=project.id, model_id="immediate",
        evaluation_type_ids=[], metrics={}, status="completed", created_by=owner.id,
    )
    db.add_all([annotation, run])
    db.flush()
    judge = EvaluationJudgeRun(id=str(uuid.uuid4()), evaluation_id=run.id)
    db.add(judge)
    db.flush()
    row = TaskEvaluation(
        id=str(uuid.uuid4()), evaluation_id=run.id, judge_run_id=judge.id, task_id=task.id,
        annotation_id=annotation.id, field_name="loesung", evaluation_config_id="cfg",
        answer_type="text", ground_truth="", prediction="", metrics={}, passed=True,
    )
    db.add(row)
    db.flush()
    return {
        "db": db, "project": project, "task": task, "row": row, "checker": checker,
        "reviewer": reviewer,
    }


MARKDOWN_CHANGE = {"field": "markdown", "before": None, "after": "Gut."}


def _overlay_event(seed, *, review_before, review_after, actor, diff=None, **columns):
    """An entry as the overlay's ``record_events`` builds it."""
    from models import GradingReviewEvent

    return GradingReviewEvent(
        id=str(uuid.uuid4()), project_id=seed["project"].id, task_id=seed["task"].id,
        task_evaluation_id=seed["row"].id, annotation_id=seed["row"].annotation_id,
        evaluation_config_id="cfg", metric="llm_judge_feedback", actor_id=actor,
        event="released", review_before=review_before, review_after=review_after,
        diff=diff if diff is not None else {"changes": [dict(MARKDOWN_CHANGE)]},
        context={"state": "released", "provenance": "ai_edited"},
        **columns,
    )


def _stored(db, event_id):
    return db.execute(
        text("SELECT * FROM grading_review_events WHERE id = :id"), {"id": event_id}
    ).mappings().one()


def _text_of(row) -> str:
    return json.dumps({k: v for k, v in row.items()}, default=str)


class TestWrites:
    def test_snapshot_people_move_to_their_columns(self, seed):
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        before = {"status": "draft", "checked_by": checker, "checked_at": T, "reviewed_by": checker}
        after = {
            "status": "released", "released_by": "teacher", "markdown": "Gut.",
            "checked_by": checker, "checked_at": T, "reviewed_by": reviewer, "updated_at": T,
        }
        shared_after = dict(after)
        event = _overlay_event(seed, review_before=before, review_after=shared_after, actor=reviewer)
        db.add(event)
        db.flush()

        stored = _stored(db, event.id)
        assert stored["review_before"] == {"status": "draft", "checked_at": T}
        assert stored["review_after"] == {
            "status": "released", "released_by": "teacher", "markdown": "Gut.",
            "checked_at": T, "updated_at": T,
        }
        assert (stored["reviewed_by_before"], stored["checked_by_before"]) == (checker, checker)
        assert (stored["reviewed_by_after"], stored["checked_by_after"]) == (reviewer, checker)
        assert stored["actor_id"] == reviewer
        assert stored["context"] == {"state": "released", "provenance": "ai_edited"}
        # The writer's dict (shared between the entries of one write) is untouched.
        assert shared_after == after

    def test_the_new_shape_is_stored_as_is(self, seed):
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        event = _overlay_event(
            seed, review_before={"status": "draft"}, review_after={"status": "released"},
            actor=reviewer, reviewed_by_after=reviewer, checked_by_after=checker,
        )
        db.add(event)
        db.flush()
        stored = _stored(db, event.id)
        assert stored["review_after"] == {"status": "released"}
        assert (stored["reviewed_by_after"], stored["checked_by_after"]) == (reviewer, checker)
        assert stored["reviewed_by_before"] is None and stored["checked_by_before"] is None

    def test_a_column_the_writer_set_wins_over_the_snapshot(self, seed):
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        event = _overlay_event(
            seed, review_before=None, review_after={"status": "released", "reviewed_by": checker},
            actor=reviewer, reviewed_by_after=reviewer,
        )
        db.add(event)
        db.flush()
        stored = _stored(db, event.id)
        assert stored["review_after"] == {"status": "released"}
        assert stored["reviewed_by_after"] == reviewer

    def test_a_person_key_without_an_id_is_dropped(self, seed):
        db, reviewer = seed["db"], seed["reviewer"].id
        event = _overlay_event(
            seed, review_before={"status": "draft", "checked_by": None},
            review_after={"status": "released", "reviewed_by": ""}, actor=reviewer,
        )
        db.add(event)
        db.flush()
        stored = _stored(db, event.id)
        assert stored["review_before"] == {"status": "draft"}
        assert stored["review_after"] == {"status": "released"}
        assert stored["checked_by_before"] is None and stored["reviewed_by_after"] is None

    def test_diff_people_move_to_their_columns(self, seed):
        """The overlay's diff is a field-level list of changes; a change of
        ``reviewed_by`` or ``checked_by`` names people on both sides."""
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        diff = {
            "changes": [
                {"field": "reviewed_by", "before": checker, "after": reviewer},
                dict(MARKDOWN_CHANGE),
                {"field": "checked_by", "before": None, "after": checker},
            ],
            "summary": "released",
            "reviewed_by": reviewer,
        }
        shared = json.loads(json.dumps(diff))
        event = _overlay_event(
            seed, review_before={"status": "draft"}, review_after={"status": "released"},
            actor=reviewer, diff=shared,
        )
        db.add(event)
        db.flush()

        stored = _stored(db, event.id)
        assert stored["diff"] == {"changes": [MARKDOWN_CHANGE], "summary": "released"}
        assert (stored["reviewed_by_before"], stored["reviewed_by_after"]) == (checker, reviewer)
        assert (stored["checked_by_before"], stored["checked_by_after"]) == (None, checker)
        assert shared == diff

    def test_a_diff_naming_only_people_is_emptied(self, seed):
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        event = _overlay_event(
            seed, review_before={"status": "draft", "checked_by": reviewer},
            review_after={"status": "draft"}, actor=reviewer, checked_by_after=reviewer,
            diff={"changes": [{"field": "checked_by", "before": checker, "after": checker}]},
        )
        db.add(event)
        db.flush()
        stored = _stored(db, event.id)
        assert stored["diff"] is None
        # The snapshot and a column the writer set come before the diff.
        assert (stored["checked_by_before"], stored["checked_by_after"]) == (reviewer, reviewer)

    def test_an_id_that_is_no_longer_a_user_fills_no_column(self, seed):
        """The overlay copies the grading's review, which may still name a
        deleted account; the write must not fail on the users foreign key."""
        from auth_module.user_service import delete_user

        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        gone = _user(db, "gone").id
        db.commit()
        assert delete_user(db, gone) is True
        event = _overlay_event(
            seed, review_before={"status": "draft", "checked_by": gone, "reviewed_by": gone},
            review_after={"status": "released", "checked_by": gone}, actor=reviewer,
            diff={"changes": [
                {"field": "reviewed_by", "before": checker, "after": gone},
                {"field": "checked_by", "before": gone, "after": gone},
                dict(MARKDOWN_CHANGE),
            ]},
        )
        db.add(event)
        db.flush()
        stored = _stored(db, event.id)
        assert gone not in _text_of(stored)
        assert stored["review_before"] == {"status": "draft"}
        assert stored["review_after"] == {"status": "released"}
        assert stored["diff"] == {"changes": [MARKDOWN_CHANGE]}
        # A gone id in the snapshot gives way to a user the diff names.
        assert stored["reviewed_by_before"] == checker
        assert stored["checked_by_before"] is None
        assert stored["reviewed_by_after"] is None and stored["checked_by_after"] is None

    @pytest.mark.parametrize(
        ("column", "value"),
        [
            ("review_before", {"checked_by": "@"}),
            ("review_after", {"checked_by": "@"}),
            ("context", {"checked_by": "@"}),
            ("diff", {"checked_by": "@"}),
            ("diff", {"changes": [{"field": "markdown"}, {"field": "reviewed_by", "after": "@"}]}),
        ],
    )
    def test_no_other_path_stores_a_person_in_the_json(self, seed, column, value):
        db = seed["db"]
        conn = db.get_bind()
        savepoint = conn.begin_nested()
        with pytest.raises(IntegrityError, match="ck_grading_review_events_no_people_in_json"):
            conn.execute(
                text(
                    "INSERT INTO grading_review_events (id, project_id, task_id, event, "
                    f"{column}) VALUES (:id, :p, :t, 'released', CAST(:json AS jsonb))"
                ),
                {
                    "id": str(uuid.uuid4()), "p": seed["project"].id, "t": seed["task"].id,
                    "json": json.dumps(value).replace('"@"', json.dumps(seed["checker"].id)),
                },
            )
        savepoint.rollback()

    @pytest.mark.parametrize(
        "diff",
        [
            {"changes": [{"field": "markdown", "before": "reviewed_by"}, "checked_by", 3]},
            {"changes": {"field": "reviewed_by"}},
            ["reviewed_by"],
        ],
    )
    def test_the_check_lets_other_diffs_through(self, seed, diff):
        conn = seed["db"].get_bind()
        event_id = str(uuid.uuid4())
        conn.execute(
            text(
                "INSERT INTO grading_review_events (id, project_id, task_id, event, diff) "
                "VALUES (:id, :p, :t, 'released', CAST(:json AS jsonb))"
            ),
            {"id": event_id, "p": seed["project"].id, "t": seed["task"].id, "json": json.dumps(diff)},
        )
        assert _stored(seed["db"], event_id)["diff"] == diff


class TestAccountDeletion:
    def test_deleting_an_account_leaves_no_id_of_the_person(self, seed):
        """End to end: entries written the way the overlay writes them today,
        then the account is deleted through ``delete_user``."""
        from auth_module.user_service import delete_user

        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        checked = _overlay_event(
            seed, review_before={"status": "draft"},
            review_after={"status": "draft", "checked_by": checker, "reviewed_by": checker},
            actor=checker,
        )
        released = _overlay_event(
            seed,
            review_before={"status": "draft", "checked_by": checker, "reviewed_by": checker},
            review_after={"status": "released", "checked_by": checker, "reviewed_by": reviewer},
            actor=reviewer,
            diff={"changes": [
                {"field": "reviewed_by", "before": checker, "after": reviewer},
                dict(MARKDOWN_CHANGE),
            ]},
        )
        reassigned = _overlay_event(
            seed, review_before={"status": "draft"}, review_after={"status": "draft"},
            actor=reviewer,
            diff={"changes": [{"field": "checked_by", "before": checker, "after": None}]},
        )
        db.add_all([checked, released, reassigned])
        db.commit()
        kept_before = {e.id: _stored(db, e.id) for e in (checked, released, reassigned)}

        assert delete_user(db, checker) is True
        db.expire_all()

        for event in (checked, released, reassigned):
            stored = _stored(db, event.id)
            assert checker not in _text_of(stored)
            # Only the person columns changed.
            changed = {k for k in stored if stored[k] != kept_before[event.id][k]}
            assert changed <= {
                "actor_id", "reviewed_by_before", "checked_by_before", "reviewed_by_after",
                "checked_by_after",
            }
        assert _stored(db, released.id)["actor_id"] == reviewer
        assert _stored(db, released.id)["reviewed_by_after"] == reviewer
        assert _stored(db, checked.id)["actor_id"] is None
        assert _stored(db, released.id)["diff"] == {"changes": [MARKDOWN_CHANGE]}
        assert _stored(db, reassigned.id)["diff"] is None

    def test_the_trigger_still_refuses_everything_else(self, seed):
        db, checker, reviewer = seed["db"], seed["checker"].id, seed["reviewer"].id
        event = _overlay_event(
            seed, review_before=None, review_after={"status": "released"}, actor=reviewer,
            checked_by_after=checker,
        )
        db.add(event)
        db.flush()
        conn = db.get_bind()
        for statement in (
            # Re-pointing a person is no SET NULL action.
            "UPDATE grading_review_events SET checked_by_after = :other WHERE id = :id",
            "UPDATE grading_review_events SET reviewed_by_before = :other WHERE id = :id",
            # Nulling a person together with another change is refused too.
            "UPDATE grading_review_events SET checked_by_after = NULL, event = 'edited' "
            "WHERE id = :id",
            "UPDATE grading_review_events SET metric = 'x' WHERE id = :id",
        ):
            savepoint = conn.begin_nested()
            with pytest.raises(DBAPIError, match="append-only"):
                conn.execute(text(statement), {"id": event.id, "other": reviewer})
            savepoint.rollback()
        conn.execute(
            text("UPDATE grading_review_events SET checked_by_after = NULL WHERE id = :id"),
            {"id": event.id},
        )
        assert _stored(db, event.id)["checked_by_after"] is None
        db.expire_all()
