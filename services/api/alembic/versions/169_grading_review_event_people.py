"""People of the grading review history only in columns

Until now ``grading_review_events`` kept the people a review names inside
its JSON: ``review_before`` and ``review_after`` are snapshots of a
grading's review, and those carry ``reviewed_by`` and ``checked_by`` (user
ids). Deleting an account emptied ``actor_id`` (``ON DELETE SET NULL``) but
left the same id in the JSON, which the append-only trigger let nobody
remove. From core 2.97 on, people are only in columns:

- Four new nullable columns, each a ``users`` foreign key with ``ON DELETE
  SET NULL``: ``reviewed_by_before``, ``checked_by_before``,
  ``reviewed_by_after`` and ``checked_by_after`` (the ``reviewed_by`` and
  ``checked_by`` of ``review_before`` and ``review_after``).
- The append-only trigger keeps its one exception, now spelled out as a list:
  an UPDATE may only set link columns to NULL (``task_evaluation_id``,
  ``annotation_id``, ``actor_id`` and the four person columns), which their
  ``ON DELETE SET NULL`` actions need when a grading, a submission or an
  account is deleted. Every other UPDATE is refused, as before.
- Backfill, once: every entry whose JSON names a person gets that person in
  the column and loses the key from the JSON (``context`` too, should it
  hold one). The same holds for ``diff``: an entry of its ``changes`` list
  for ``reviewed_by`` or ``checked_by`` (``{"field": ..., "before": ...,
  "after": ...}``) fills the ``_before`` and ``_after`` columns where the
  snapshots left them empty and is dropped (a ``changes`` list left empty
  goes, and a ``diff`` left empty becomes NULL), and top-level
  ``reviewed_by`` / ``checked_by`` keys of ``diff`` go too. An id that is no longer a user stays NULL, as ``ON DELETE SET
  NULL`` would have left it. The trigger is disabled for this one UPDATE
  only, inside the migration's transaction.
- A CHECK (``ck_grading_review_events_no_people_in_json``) then refuses
  ``reviewed_by`` and ``checked_by`` in ``review_before``, ``review_after``,
  ``context`` and ``diff``, and such entries in ``diff.changes``. The model moves them to the columns on insert, so a
  writer that still hands in snapshots with them keeps working.

The SQL of the trigger function and the CHECK is the same as
``models.GRADING_REVIEW_EVENTS_DDL``, kept verbatim here because a migration
never imports the models.

Idempotent: columns, keys and the CHECK are added only when missing, so a
database built from the models (the test DB) runs the schema steps as a
no-op; the backfill touches only entries that still name a person in the
JSON.

Downgrade puts the people back into the review snapshots (a column that
is NULL adds nothing; ``diff`` keeps no entry for them) and restores the
trigger of migration 166.

Revision ID: 169_grading_review_event_people
Revises: 168_compliance_assessment_attester
Create Date: 2026-11-30
"""

from sqlalchemy import inspect, text

from alembic import op
import sqlalchemy as sa

revision = "169_grading_review_event_people"
down_revision = "168_compliance_assessment_attester"
branch_labels = None
depends_on = None

_EVENTS = "grading_review_events"
_TRIGGER = "trg_grading_review_events_append_only"
_CHECK = "ck_grading_review_events_no_people_in_json"

#: ``(JSON column, key, person column)``.
PEOPLE = (
    ("review_before", "reviewed_by", "reviewed_by_before"),
    ("review_before", "checked_by", "checked_by_before"),
    ("review_after", "reviewed_by", "reviewed_by_after"),
    ("review_after", "checked_by", "checked_by_after"),
)
_PERSON_KEYS = ("reviewed_by", "checked_by")

APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION grading_review_events_append_only() RETURNS trigger AS $fn$
DECLARE
    -- The one exception: an UPDATE may set these link columns to NULL (the
    -- grading, the submission and the people; their ON DELETE SET NULL
    -- actions, e.g. when an account is deleted) and change nothing else.
    links CONSTANT text[] := ARRAY['task_evaluation_id', 'annotation_id', 'actor_id', 'reviewed_by_before', 'checked_by_before', 'reviewed_by_after', 'checked_by_after'];
    old_row CONSTANT jsonb := to_jsonb(OLD);
    new_row CONSTANT jsonb := to_jsonb(NEW);
    link text;
BEGIN
    IF (new_row - links) IS DISTINCT FROM (old_row - links) THEN
        RAISE EXCEPTION 'grading_review_events is append-only'
            USING ERRCODE = 'restrict_violation';
    END IF;
    FOREACH link IN ARRAY links LOOP
        IF new_row -> link IS DISTINCT FROM old_row -> link
           AND jsonb_typeof(new_row -> link) IS DISTINCT FROM 'null' THEN
            RAISE EXCEPTION 'grading_review_events is append-only'
                USING ERRCODE = 'restrict_violation';
        END IF;
    END LOOP;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
"""

NO_PEOPLE_IN_JSON = """
ALTER TABLE grading_review_events ADD CONSTRAINT ck_grading_review_events_no_people_in_json
CHECK (
    NOT (jsonb_typeof(review_before) = 'object' AND review_before ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(review_after) = 'object' AND review_after ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(context) = 'object' AND context ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(diff) = 'object' AND diff ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (
        jsonb_typeof(diff -> 'changes') = 'array'
        AND jsonb_path_exists(
            diff -> 'changes', 'strict $[*] ? (@.field == "reviewed_by" || @.field == "checked_by")'
        )
    )
)
"""

#: The trigger function of migration 166, restored by the downgrade.
_APPEND_ONLY_FUNCTION_166 = """
CREATE OR REPLACE FUNCTION grading_review_events_append_only() RETURNS trigger AS $fn$
BEGIN
    IF (to_jsonb(NEW) - 'task_evaluation_id' - 'annotation_id' - 'actor_id')
           IS DISTINCT FROM (to_jsonb(OLD) - 'task_evaluation_id' - 'annotation_id' - 'actor_id')
       OR (NEW.task_evaluation_id IS DISTINCT FROM OLD.task_evaluation_id AND NEW.task_evaluation_id IS NOT NULL)
       OR (NEW.annotation_id IS DISTINCT FROM OLD.annotation_id AND NEW.annotation_id IS NOT NULL)
       OR (NEW.actor_id IS DISTINCT FROM OLD.actor_id AND NEW.actor_id IS NOT NULL) THEN
        RAISE EXCEPTION 'grading_review_events is append-only'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
"""

_KEYS_SQL = "ARRAY['reviewed_by', 'checked_by']"


#: The entries of ``diff.changes`` (an empty array when it has none), with
#: their position.
_CHANGES = (
    "jsonb_array_elements(CASE WHEN jsonb_typeof(diff -> 'changes') = 'array' "
    "THEN diff -> 'changes' ELSE '[]'::jsonb END) WITH ORDINALITY AS c(change, n)"
)
#: An entry of ``diff.changes`` that names a person.
_PERSON_CHANGE = "c.change ->> 'field' IN ('reviewed_by', 'checked_by')"
#: Whether ``diff`` names a person (what the CHECK refuses).
_DIFF_NAMES_PERSON = (
    f"((jsonb_typeof(diff) = 'object' AND diff ?| {_KEYS_SQL}) OR "
    f"(jsonb_typeof(diff -> 'changes') = 'array' AND EXISTS "
    f"(SELECT 1 FROM {_CHANGES} WHERE {_PERSON_CHANGE})))"
)


def _person(json_column: str, key: str, column: str) -> str:
    """The column's value after the backfill: the one it has, else the
    snapshot's id, else the id of the first ``diff.changes`` entry for the
    key, each only when that is still a user."""
    side = column.rsplit("_", 1)[1]
    return (
        f"{column} = COALESCE({column}, (SELECT u.id FROM users u "
        f"WHERE u.id = CASE WHEN jsonb_typeof({json_column}) = 'object' "
        f"THEN {json_column} ->> '{key}' END), (SELECT u.id FROM users u "
        f"WHERE u.id = (SELECT c.change ->> '{side}' FROM {_CHANGES} "
        f"WHERE c.change ->> 'field' = '{key}' AND c.change ->> '{side}' <> '' "
        f"ORDER BY c.n LIMIT 1)))"
    )


def _strip(json_column: str) -> str:
    return (
        f"{json_column} = CASE WHEN jsonb_typeof({json_column}) = 'object' "
        f"THEN {json_column} - {_KEYS_SQL} ELSE {json_column} END"
    )


#: ``diff.changes`` without the entries that name a person.
_KEPT_CHANGES = (
    f"(SELECT COALESCE(jsonb_agg(c.change ORDER BY c.n), '[]'::jsonb) FROM {_CHANGES} "
    f"WHERE {_PERSON_CHANGE} IS NOT TRUE)"
)
#: ``diff`` without its people: no person keys, no ``changes`` entry naming
#: a person, no ``changes`` left empty, and NULL when nothing is left.
_STRIP_DIFF = (
    f"diff = CASE WHEN {_DIFF_NAMES_PERSON} THEN NULLIF("
    f"CASE WHEN jsonb_typeof(diff -> 'changes') <> 'array' THEN diff - {_KEYS_SQL} "
    f"WHEN {_KEPT_CHANGES} = '[]'::jsonb THEN diff - {_KEYS_SQL} - 'changes' "
    f"ELSE (diff - {_KEYS_SQL}) || jsonb_build_object('changes', {_KEPT_CHANGES}) END, "
    f"'{{}}'::jsonb) ELSE diff END"
)

BACKFILL_SQL = (
    f"UPDATE {_EVENTS} SET "
    + ", ".join(
        [_person(*person) for person in PEOPLE]
        + [_strip(c) for c in ("review_before", "review_after", "context")]
        + [_STRIP_DIFF]
    )
    + " WHERE "
    + " OR ".join(
        [
            f"(jsonb_typeof({c}) = 'object' AND {c} ?| {_KEYS_SQL})"
            for c in ("review_before", "review_after", "context")
        ]
        + [_DIFF_NAMES_PERSON]
    )
)


def _restore(json_column: str) -> str:
    """Downgrade: the JSON with its people put back from the columns."""
    pairs = ", ".join(
        f"'{key}', {column}" for jc, key, column in PEOPLE if jc == json_column
    )
    return (
        f"{json_column} = CASE WHEN jsonb_typeof({json_column}) = 'object' "
        f"THEN {json_column} || jsonb_strip_nulls(jsonb_build_object({pairs})) "
        f"ELSE {json_column} END"
    )


RESTORE_SQL = (
    f"UPDATE {_EVENTS} SET "
    + ", ".join(_restore(c) for c in ("review_before", "review_after"))
    + " WHERE "
    + " OR ".join(f"{column} IS NOT NULL" for _, _, column in PEOPLE)
)


def _insp():
    return inspect(op.get_bind())


def _has_check() -> bool:
    return (
        op.get_bind()
        .execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = :name"), {"name": _CHECK}
        )
        .first()
        is not None
    )


def _has_trigger() -> bool:
    return (
        op.get_bind()
        .execute(
            text("SELECT 1 FROM pg_trigger WHERE tgname = :name AND NOT tgisinternal"),
            {"name": _TRIGGER},
        )
        .first()
        is not None
    )


def _foreign_key_columns() -> set:
    return {
        tuple(fk["constrained_columns"])[0]
        for fk in _insp().get_foreign_keys(_EVENTS)
        if fk.get("referred_table") == "users" and len(fk["constrained_columns"]) == 1
    }


def backfill(connection) -> None:
    """Move the people out of the JSON into the columns (see the module
    doc), with the append-only trigger off for this one UPDATE."""
    connection.execute(text(f"ALTER TABLE {_EVENTS} DISABLE TRIGGER {_TRIGGER}"))
    connection.execute(text(BACKFILL_SQL))
    connection.execute(text(f"ALTER TABLE {_EVENTS} ENABLE TRIGGER {_TRIGGER}"))


def upgrade() -> None:
    if _EVENTS not in _insp().get_table_names():
        return
    columns = {c["name"] for c in _insp().get_columns(_EVENTS)}
    for _, _, column in PEOPLE:
        if column not in columns:
            op.add_column(_EVENTS, sa.Column(column, sa.String(), nullable=True))
    keyed = _foreign_key_columns()
    for _, _, column in PEOPLE:
        if column not in keyed:
            op.create_foreign_key(
                f"fk_{_EVENTS}_{column}", _EVENTS, "users", [column], ["id"], ondelete="SET NULL"
            )

    op.execute(APPEND_ONLY_FUNCTION)
    if _has_trigger():
        backfill(op.get_bind())
    else:
        op.get_bind().execute(text(BACKFILL_SQL))
    if not _has_check():
        op.execute(NO_PEOPLE_IN_JSON)


def downgrade() -> None:
    if _EVENTS not in _insp().get_table_names():
        return
    op.execute(f"ALTER TABLE {_EVENTS} DROP CONSTRAINT IF EXISTS {_CHECK}")
    columns = {c["name"] for c in _insp().get_columns(_EVENTS)}
    if all(column in columns for _, _, column in PEOPLE):
        trigger = _has_trigger()
        if trigger:
            op.execute(f"ALTER TABLE {_EVENTS} DISABLE TRIGGER {_TRIGGER}")
        op.execute(RESTORE_SQL)
        if trigger:
            op.execute(f"ALTER TABLE {_EVENTS} ENABLE TRIGGER {_TRIGGER}")
    op.execute(_APPEND_ONLY_FUNCTION_166)
    for _, _, column in PEOPLE:
        if column in columns:
            op.drop_column(_EVENTS, column)
