"""Content-addressed storage of the long texts evaluation rows repeat.

Every task evaluation row used to carry its own copy of the reference
solution (``task_evaluations.ground_truth``) and of the graded answer
(``prediction``), and every generation row a copy of the task input the
prompt was built from (``generations.case_data``). The same Musterlösung was
stored once per metric, judge, run and model: about 5.5 GB of a 10 GB
production database. Each text is now stored once, in ``content_blobs``,
under the SHA-256 of its exact body, and the rows reference it
(``ground_truth_sha256``, ``prediction_sha256``, ``case_data_sha256``;
migrations 209-211). The prompt provenance of the judge rows
(``task_evaluations.judge_prompts_used``: the rendered prompts and the judge
settings, equal for every row one judge call wrote, about 1 GB) followed
with migration 213 (``judge_prompts_used_sha256``).

Academic provenance is unchanged: a row still names the exact text it was
evaluated or generated with, byte for byte, and that text can never change
under it. A blob is never updated; a row that is given another text points
to another blob. Rows whose texts were equal before share one blob.

For the code the move is invisible. ``TaskEvaluation.ground_truth``,
``TaskEvaluation.prediction``, ``TaskEvaluation.judge_prompts_used`` and
``Generation.case_data`` stay attributes of the same name and type
(:func:`content_attribute`):

* The text is read by a correlated primary-key lookup of the blob, a
  deferred column of the entity (:func:`text_property`): loading entities
  does not read the bodies, so a score-only path that loads whole rows
  reads no blob. A path that reads the text loads it with the entity, in
  the same SELECT, by the option :func:`undefer_texts`
  (``select(TaskEvaluation).options(*undefer_texts(TaskEvaluation))``).
  Reading the text of an entity loaded without it is a lazy load: one
  more query per row on a sync session, an error on an async one. The
  attribute reports every such load (:data:`lazy_text_load_handler`: a
  warning, an error in the tests). In a query the attribute is the lookup
  expression, so ``select(TaskEvaluation.prediction)`` still returns the
  value. The judge prompts are the exception: they load with the entity,
  as their inline column did, since the platform's and the overlays'
  readers of ``judge_prompts_used`` load plain entities.
* Setting the attribute (constructor keyword, assignment) hashes the value
  and sets the reference; the blob is written right before the row, by the
  ``before_flush`` hook of :func:`_store_pending_blobs`.
* Core inserts of row dicts go through :func:`externalize_rows`.

Dual read during the rollout: the old inline columns stay (nullable) until
the cleanup migration drops them, and a value still found there is read when
the row has no reference yet. Migration 210 installs a trigger that moves any
inline value a writer still sends (a raw SQL script) into a blob; the rows
written before it are moved in the background (:func:`move_inline_texts`,
the beat task ``tasks.move_inline_content_texts``), so the migration job
stays short.

Deploy order: the workers and beat of the previous release are scaled to
zero before migration 210 runs (it ships in the downtime window). A release
that does not know the references cannot run beside it: its upsert of a
regraded row copies the inline values the trigger has already cleared and
none of the references, which leaves a row with neither, and its readers
see None for every moved row. Such a row is never read as None silently:
the attribute logs it (once per instance and field) and the background move
reports the count and sample ids per table (:func:`report_missing_texts`).
Raw SQL can read the texts with the functions of the same name in
functional notation (``ground_truth(te)``, ``prediction(te)``,
``judge_prompts_used(te)``, ``case_data(g)``), which read the blob or the
inline value. Once the columns are dropped, attribute notation
(``te.ground_truth``) resolves to these functions as well. For the judge
prompts that is already so: migration 213 renamed their inline column to
``judge_prompts_used_inline``, because an overlay reads
``te.judge_prompts_used`` in raw SQL, which now calls the function. A
previous release's writer of that column fails instead of writing a value
no reader would find, so migration 213 ships in the downtime window too.

Deletion: a blob only lives while a row references it (foreign keys with no
cascade guard every reference). :func:`sweep_orphans` deletes the blobs no
row references any more, so a purged project leaves no text behind; it runs
after every project purge and daily from beat.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import JSON, Text, cast, column, event, func, inspect, select, table
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Session, column_property, undefer

logger = logging.getLogger(__name__)

TABLE = "content_blobs"

#: Lightweight handle on the table (the mapped class is ``models.ContentBlob``);
#: keeps this module free of the models import, which imports it.
blobs = table(TABLE, column("sha256", Text), column("body", Text))

#: Instance ``__dict__`` keys: the blobs a set attribute still has to write
#: (``{name: (sha, body)}``) and the parsed values read or set
#: (``{name: (sha, text, value)}``).
_PENDING = "_content_blobs_pending"
_VALUES = "_content_blobs_values"
#: Instance ``__dict__`` key: the fields already reported as missing.
_MISSING = "_content_blobs_missing"

#: Bound on the referenced rows a store statement carries.
_STORE_CHUNK = 500

#: Marks a cached value that was set, not read: it stands until the reference
#: changes, even when it has no blob (a text field set to None).
_SET = object()


def digest(body: str) -> str:
    """The SHA-256 of ``body`` (UTF-8) as 64 hex digits: a blob's key."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContentField:
    """One text kept in ``content_blobs``: the attribute ``name`` of the
    model, its reference column ``<name>_sha256`` and its old inline column
    (named ``name`` in the database, or ``column`` where that differs).
    ``json_value``: the value is JSON (the body is its JSON text, serialized
    like the ``JSON`` column type did, so the bodies of old and new rows
    match); otherwise it is the text itself. ``optional``: a row may have no
    value; ``None`` (and an inline JSON ``null``) then stores no blob and
    reads back as ``None``, so a row without either is not a lost text."""

    name: str
    json_value: bool
    optional: bool = False
    column: Optional[str] = None

    @property
    def inline_column(self) -> str:
        """The inline column's name in the database."""
        return self.column or self.name

    @property
    def sha_attr(self) -> str:
        return f"{self.name}_sha256"

    @property
    def inline_attr(self) -> str:
        return f"_{self.name}_inline"

    @property
    def text_attr(self) -> str:
        return f"_{self.name}_text"

    def body(self, value: Any) -> Optional[str]:
        """The stored body of ``value``. A required JSON field stores
        ``None`` as JSON ``null``, as the JSON column did; an optional or text
        field stores no blob."""
        if value is None and (self.optional or not self.json_value):
            return None
        if self.json_value:
            return json.dumps(value)
        return value if isinstance(value, str) else str(value)

    def parse(self, text: Optional[str]) -> Any:
        if text is None:
            return None
        return json.loads(text) if self.json_value else text


#: The prompt provenance of a judge row (``judge_prompts_used``, migration
#: 213): the rendered prompts and the judge settings, the same for every row
#: one judge call wrote. Its inline column was renamed
#: ``judge_prompts_used_inline``, so raw SQL naming ``te.judge_prompts_used``
#: reads the function of that name, which finds the value wherever it is.
JUDGE_PROMPTS_FIELD = ContentField(
    "judge_prompts_used", json_value=True, optional=True, column="judge_prompts_used_inline"
)

TASK_EVALUATION_FIELDS: Tuple[ContentField, ...] = (
    ContentField("ground_truth", json_value=True),
    ContentField("prediction", json_value=True),
    JUDGE_PROMPTS_FIELD,
)
GENERATION_FIELDS: Tuple[ContentField, ...] = (ContentField("case_data", json_value=False),)


#: ``judge_prompts_used(task_evaluations)`` (migration 213): the row's
#: judge prompts from its blob, else from the inline column. Raw SQL reads it
#: as ``judge_prompts_used(te)``, and ``te.judge_prompts_used`` resolves to it
#: as well, the table having no column of that name any more.
JUDGE_PROMPTS_READ_FUNCTION = (
    "CREATE OR REPLACE FUNCTION judge_prompts_used(task_evaluations) RETURNS json "
    "LANGUAGE sql STABLE AS $fn$ SELECT COALESCE((SELECT CAST(b.body AS json) "
    "FROM content_blobs b WHERE b.sha256 = $1.judge_prompts_used_sha256), "
    "CAST($1.judge_prompts_used_inline AS json)) $fn$"
)

#: The key of a blob is the SHA-256 of its body (migration 209's check).
SHA_OF_BODY_CHECK = "sha256 = encode(sha256(convert_to(body, 'UTF8')), 'hex')"

#: Database objects of migrations 209, 210 and 213 beside the tables (the
#: partial indexes are declared on the models), for a database built
#: from the models (``models`` runs them after ``create_all``). A long-lived
#: test database whose tables ``create_all`` skipped also gets the reference
#: columns, loses the NOT NULL of the inline ones and gets the judge prompts
#: column renamed.
DDL: Tuple[str, ...] = (
    "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS ground_truth_sha256 varchar(64)",
    "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS prediction_sha256 varchar(64)",
    "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS judge_prompts_used_sha256 varchar(64)",
    "ALTER TABLE generations ADD COLUMN IF NOT EXISTS case_data_sha256 varchar(64)",
    "ALTER TABLE task_evaluations ALTER COLUMN ground_truth DROP NOT NULL, "
    "ALTER COLUMN prediction DROP NOT NULL",
    "ALTER TABLE generations ALTER COLUMN case_data DROP NOT NULL",
    # Migration 213: before the read function below, which names the new column.
    """
DO $do$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = current_schema() AND table_name = 'task_evaluations'
           AND column_name = 'judge_prompts_used'
    ) THEN
        ALTER TABLE task_evaluations RENAME COLUMN judge_prompts_used TO judge_prompts_used_inline;
    END IF;
END
$do$
""",
    """
CREATE OR REPLACE FUNCTION content_blobs_immutable() RETURNS trigger AS $fn$
BEGIN
    RAISE EXCEPTION 'content_blobs rows are immutable; reference another blob instead'
        USING ERRCODE = 'restrict_violation';
END;
$fn$ LANGUAGE plpgsql
""",
    """
CREATE OR REPLACE TRIGGER trg_content_blobs_immutable
BEFORE UPDATE ON content_blobs
FOR EACH ROW EXECUTE FUNCTION content_blobs_immutable()
""",
    "CREATE OR REPLACE FUNCTION ground_truth(task_evaluations) RETURNS json "
    "LANGUAGE sql STABLE AS $fn$ SELECT COALESCE((SELECT CAST(b.body AS json) "
    "FROM content_blobs b WHERE b.sha256 = $1.ground_truth_sha256), CAST($1.ground_truth AS json)) $fn$",
    "CREATE OR REPLACE FUNCTION prediction(task_evaluations) RETURNS json "
    "LANGUAGE sql STABLE AS $fn$ SELECT COALESCE((SELECT CAST(b.body AS json) "
    "FROM content_blobs b WHERE b.sha256 = $1.prediction_sha256), CAST($1.prediction AS json)) $fn$",
    JUDGE_PROMPTS_READ_FUNCTION,
    "CREATE OR REPLACE FUNCTION case_data(generations) RETURNS text "
    "LANGUAGE sql STABLE AS $fn$ SELECT COALESCE((SELECT b.body "
    "FROM content_blobs b WHERE b.sha256 = $1.case_data_sha256), $1.case_data) $fn$",
    # Migration 210: the inline values a writer still sends move into blobs.
    """
CREATE OR REPLACE FUNCTION content_blobs_put(content text) RETURNS varchar AS $fn$
DECLARE
    key varchar(64) := encode(sha256(convert_to(content, 'UTF8')), 'hex');
BEGIN
    FOR attempt IN 1..3 LOOP
        INSERT INTO content_blobs (sha256, body) VALUES (key, content)
        ON CONFLICT (sha256) DO NOTHING;
        PERFORM 1 FROM content_blobs WHERE sha256 = key FOR KEY SHARE;
        IF FOUND THEN
            RETURN key;
        END IF;
    END LOOP;
    -- Doubled: sa.DDL applies Python string formatting.
    RAISE EXCEPTION 'content blob %% vanished while being written', key;
END;
$fn$ LANGUAGE plpgsql
""",
    """
CREATE OR REPLACE FUNCTION task_evaluations_move_texts() RETURNS trigger AS $fn$
BEGIN
    IF NEW.ground_truth IS NOT NULL THEN
        NEW.ground_truth_sha256 := content_blobs_put(CAST(NEW.ground_truth AS text));
        NEW.ground_truth := NULL;
    END IF;
    IF NEW.prediction IS NOT NULL THEN
        NEW.prediction_sha256 := content_blobs_put(CAST(NEW.prediction AS text));
        NEW.prediction := NULL;
    END IF;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
""",
    """
CREATE OR REPLACE TRIGGER trg_task_evaluations_move_texts
BEFORE INSERT OR UPDATE OF ground_truth, prediction ON task_evaluations
FOR EACH ROW WHEN (NEW.ground_truth IS NOT NULL OR NEW.prediction IS NOT NULL)
EXECUTE FUNCTION task_evaluations_move_texts()
""",
    """
CREATE OR REPLACE FUNCTION generations_move_texts() RETURNS trigger AS $fn$
BEGIN
    IF NEW.case_data IS NOT NULL THEN
        NEW.case_data_sha256 := content_blobs_put(NEW.case_data);
        NEW.case_data := NULL;
    END IF;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
""",
    """
CREATE OR REPLACE TRIGGER trg_generations_move_texts
BEFORE INSERT OR UPDATE OF case_data ON generations
FOR EACH ROW WHEN (NEW.case_data IS NOT NULL)
EXECUTE FUNCTION generations_move_texts()
""",
)

#: Partial indexes of the rows that still hold an inline value (migrations
#: 210 and 213): the background move finds its work through them, and they
#: are empty once it is done. ``(name, table, predicate)``.
INLINE_INDEXES: Tuple[Tuple[str, str, str], ...] = (
    (
        "ix_task_evaluations_inline_texts",
        "task_evaluations",
        "ground_truth IS NOT NULL OR prediction IS NOT NULL",
    ),
    ("ix_generations_inline_texts", "generations", "case_data IS NOT NULL"),
    (
        "ix_task_evaluations_inline_judge_prompts",
        "task_evaluations",
        "judge_prompts_used_inline IS NOT NULL",
    ),
)

#: Rows moved per statement by :func:`move_inline_texts`.
MOVE_BATCH = 500


def _has_inline_value(field: ContentField, row: str) -> str:
    """SQL condition: ``row`` holds an inline value of ``field`` that
    belongs in a blob. An optional JSON field's JSON ``null`` (what the JSON
    column stored for ``None``) is no value: it reads as ``None`` without a
    blob."""
    inline = f"{row}.{field.inline_column}"
    if field.optional and field.json_value:
        return f"{inline} IS NOT NULL AND json_typeof(CAST({inline} AS json)) <> 'null'"
    return f"{inline} IS NOT NULL"


def _move_sql(table: str, predicate: str, fields: Sequence[ContentField]) -> str:
    sets = ",\n    ".join(
        [
            f"{f.sha_attr} = CASE WHEN {_has_inline_value(f, 't')} THEN "
            f"content_blobs_put(CAST(t.{f.inline_column} AS text)) ELSE t.{f.sha_attr} END"
            for f in fields
        ]
        + [f"{f.inline_column} = NULL" for f in fields]
    )
    return f"""
WITH s AS (
    SELECT id FROM {table} WHERE {predicate}
     LIMIT :limit
       FOR UPDATE SKIP LOCKED
)
UPDATE {table} t SET
    {sets}
FROM s
WHERE t.id = s.id
"""


#: ``(table, predicate of the rows to move, fields)``, in the order the move
#: runs them. The judge prompts have a partial index of their own (migration
#: 213), so migration 210's index and work list stay as they were.
_MOVES = (
    ("task_evaluations", INLINE_INDEXES[0][2], TASK_EVALUATION_FIELDS[:2]),
    ("generations", INLINE_INDEXES[1][2], GENERATION_FIELDS),
    ("task_evaluations", INLINE_INDEXES[2][2], (JUDGE_PROMPTS_FIELD,)),
)


def _missing_predicate(fields: Sequence[ContentField]) -> str:
    return " OR ".join(
        f"({f.sha_attr} IS NULL AND {f.inline_column} IS NULL)" for f in fields if not f.optional
    )


#: Ids of rows with a missing text listed per table by :func:`report_missing_texts`.
MISSING_SAMPLE = 10


def report_missing_texts(session: Session, table_name: str, fields: Sequence[ContentField]) -> int:
    """Log (error) the rows of ``table_name`` that hold neither an inline
    value nor a reference for one of ``fields``, with their count and a
    sample of ids, and return the count. Only the required fields count (a
    JSON null has the blob ``null``), so such a row lost its text: a writer
    of the previous release that ran after migration 210 (see the module
    docstring). An optional field (the judge prompts) can have neither."""
    from sqlalchemy import text

    count, sample = session.execute(
        text(
            f"SELECT count(*), (array_agg(id ORDER BY id))[1:{MISSING_SAMPLE}] "
            f"FROM {table_name} WHERE {_missing_predicate(fields)}"
        )
    ).one()
    if count:
        logger.error(
            "content blobs: %d %s row(s) hold neither an inline text nor a reference "
            "(lost text), e.g. ids %s",
            count,
            table_name,
            list(sample or []),
        )
    return int(count)


def move_inline_texts(
    session: Session, batch: int = MOVE_BATCH, budget_seconds: float = 300.0
) -> Dict[str, int]:
    """Move the texts rows still hold inline (written before migration 210,
    or by a writer that bypassed the move trigger's columns) into blobs,
    ``batch`` rows per transaction, until none is left or ``budget_seconds``
    have passed. Returns the rows moved per table (a row whose judge prompts
    move in a later pass than its other texts counts once per pass).

    A row another transaction holds is skipped (``SKIP LOCKED``) and moved by
    a later run. The update touches neither ``updated_at`` nor a column of
    the metric-keys mirror: the row's content does not change. Once a pass
    moved rows and has nothing left to move, the table's rows without a
    required text are reported (:func:`report_missing_texts`);
    the move never selects them. A run that moves nothing only looks at the
    empty partial indexes: rows can only lose their text while old texts
    are still being moved, and a later read logs them anyway."""
    import time

    from sqlalchemy import text

    deadline = time.monotonic() + budget_seconds
    moved: Dict[str, int] = {}
    for table_name, predicate, fields in _MOVES:
        statement = text(_move_sql(table_name, predicate, fields))
        moved.setdefault(table_name, 0)
        passed = 0
        while time.monotonic() < deadline:
            count = session.execute(statement, {"limit": batch}).rowcount or 0
            session.commit()
            passed += count
            if count < batch:
                if passed and not all(f.optional for f in fields):
                    report_missing_texts(session, table_name, fields)
                break
        moved[table_name] += passed
    return moved


def text_expression(inline_column, sha_column):
    """SQL expression: the text of a field, from its blob, else from the
    old inline column (dual read until the cleanup migration)."""
    body = select(blobs.c.body).where(blobs.c.sha256 == sha_column).scalar_subquery()
    return func.coalesce(body, cast(inline_column, Text))


def text_property(inline_column, sha_column, deferred: bool = True):
    """The model's ``_<name>_text`` column: :func:`text_expression`,
    deferred, so an entity load reads no blob unless the query asks for
    the text (:func:`undefer_texts`). ``deferred=False`` loads it with the
    entity (the judge prompts, whose readers load plain entities)."""
    return column_property(text_expression(inline_column, sha_column), deferred=deferred)


#: The content fields of each mapped table.
FIELDS_BY_TABLE: Dict[str, Tuple[ContentField, ...]] = {
    "task_evaluations": TASK_EVALUATION_FIELDS,
    "generations": GENERATION_FIELDS,
}


def undefer_texts(model, *names: str) -> List[Any]:
    """Loader options that read the texts of ``model``'s entities (all its
    content fields, or the ones named) in the query that loads them, for a
    path that reads them: ``query.options(*undefer_texts(TaskEvaluation))``.
    ``model`` may be the mapped class or an alias of it."""
    fields = FIELDS_BY_TABLE[inspect(model).mapper.local_table.name]
    unknown = set(names) - {f.name for f in fields}
    if unknown:
        raise ValueError(f"not a content field of {model}: {sorted(unknown)}")
    return [undefer(getattr(model, f.text_attr)) for f in fields if not names or f.name in names]


class LazyTextLoad(RuntimeError):
    """A text read from an entity loaded without it (see :func:`undefer_texts`)."""


#: Code locations already warned about: a loop over many rows logs once.
_warned_sites: set = set()


def _warn_once_per_site(message: str, site: Tuple[str, int]) -> None:
    if site not in _warned_sites:
        _warned_sites.add(site)
        logger.warning("%s (first time at %s:%d)", message, *site, stack_info=True)

#: What reading a text the entity was loaded without does, called with the
#: message and the code location ``(file, line)`` that read it. The default
#: logs a warning once per location and the value is still read (one more
#: query on a sync session; an async session raises on the load itself).
#: The test suites raise :class:`LazyTextLoad` for a read from product code,
#: so a path that needs :func:`undefer_texts` fails there.
lazy_text_load_handler: Callable[[str, Tuple[str, int]], None] = _warn_once_per_site


def _check_text_loaded(instance, field: ContentField) -> None:
    """Report a read of ``field`` that would lazy-load its text: a stored
    row whose columns are loaded but not this text. A whole expired row
    (after a commit) is refreshed as before and not reported."""
    state = instance.__dict__
    if field.text_attr in state or field.sha_attr not in state or not _is_persisted(instance):
        return
    name = type(instance).__name__
    lazy_text_load_handler(
        f"content blobs: {name}.{field.name} read from a row loaded without its text "
        f"(a lazy load per row, an error on an async session); load it with "
        f"content_blobs.undefer_texts({name})",
        _caller_site(),
    )


def _caller_site() -> Tuple[str, int]:
    """The first frame outside this module and SQLAlchemy: the code that read the text."""
    frame = sys._getframe(1)
    while frame is not None:
        name = frame.f_code.co_filename
        if name != __file__ and f"{os.sep}sqlalchemy{os.sep}" not in name:
            return name, frame.f_lineno
        frame = frame.f_back
    return "?", 0


def _values(instance) -> Dict[str, Tuple[Any, Any, Any]]:
    return instance.__dict__.setdefault(_VALUES, {})


def content_attribute(field: ContentField) -> hybrid_property:
    """The model attribute ``field.name``: reads the field's text (a
    deferred column, see :func:`text_property` and :func:`undefer_texts`)
    and returns the value;
    setting it hashes the value, sets the reference and queues the blob for
    the next flush."""

    def fget(instance):
        state = instance.__dict__
        sha = state.get(field.sha_attr)
        loaded = state.get(field.text_attr)
        cached = state.get(_VALUES, {}).get(field.name)
        if cached is not None and cached[0] == sha and field.sha_attr in state:
            if cached[1] is _SET or sha is not None or (loaded is not None and cached[1] is loaded):
                return cached[2]
        _check_text_loaded(instance, field)
        text = getattr(instance, field.text_attr)
        sha = getattr(instance, field.sha_attr)
        if text is None and sha is None and not field.optional and _is_persisted(instance):
            _report_missing(instance, field)
        value = field.parse(text)
        _values(instance)[field.name] = (sha, text, value)
        return value

    def fset(instance, value):
        body = field.body(value)
        sha = digest(body) if body is not None else None
        pending = instance.__dict__.setdefault(_PENDING, {})
        if sha is None:
            pending.pop(field.name, None)
        else:
            pending[field.name] = (sha, body)
        setattr(instance, field.sha_attr, sha)
        if _is_persisted(instance):
            # The old inline copy goes with the first write of the row.
            setattr(instance, field.inline_attr, None)
        _values(instance)[field.name] = (sha, _SET, value)

    def expr(cls):
        text = getattr(cls, field.text_attr)
        if field.json_value:
            return cast(text, JSON).label(field.name)
        return text.label(field.name)

    return hybrid_property(fget, fset, expr=expr)


def _report_missing(instance, field: ContentField) -> None:
    """Log (error, once per instance and field) a stored row that holds
    neither an inline value nor a reference for ``field``: its text is lost
    (see :func:`report_missing_texts`); it reads as None."""
    reported = instance.__dict__.setdefault(_MISSING, set())
    if field.name in reported:
        return
    reported.add(field.name)
    identity = inspect(instance).identity
    logger.error(
        "content blobs: %s row %s holds neither an inline %s nor a reference (lost text)",
        instance.__tablename__,
        identity[0] if identity and len(identity) == 1 else identity,
        field.name,
    )


def _is_persisted(instance) -> bool:
    state = inspect(instance)
    return state.persistent or state.detached


def store(connection, bodies: Mapping[str, str]) -> None:
    """Write the blobs ``{sha: body}`` that do not exist yet, and lock every
    one of them (``FOR KEY SHARE``) until the transaction ends, so the
    orphan sweep cannot delete a blob between this write and the insert of
    the row that references it. A blob the sweep deleted after the insert
    found it present is written again."""
    if not bodies:
        return
    shas = sorted(bodies)
    for start in range(0, len(shas), _STORE_CHUNK):
        chunk = shas[start : start + _STORE_CHUNK]
        missing = chunk
        for _ in range(3):
            _insert_missing(connection, [(sha, bodies[sha]) for sha in missing])
            locked = {
                row[0]
                for row in connection.execute(
                    select(blobs.c.sha256)
                    .where(blobs.c.sha256.in_(chunk))
                    .with_for_update(key_share=True)
                )
            }
            missing = [sha for sha in chunk if sha not in locked]
            if not missing:
                break
        else:
            raise RuntimeError(f"content blobs vanished while being written: {missing[:3]}")


def _insert_missing(connection, rows: Sequence[Tuple[str, str]]) -> None:
    if not rows:
        return
    values = [{"sha256": sha, "body": body} for sha, body in rows]
    if connection.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    connection.execute(insert(blobs).values(values).on_conflict_do_nothing(index_elements=["sha256"]))


@event.listens_for(Session, "before_flush")
def _store_pending_blobs(session, flush_context, instances) -> None:
    """Write the blobs of every new or changed row before the rows. The
    pending map stays on the instance: writing it again is a no-op, and a
    flush that is rolled back and repeated still finds it."""
    bodies: Dict[str, str] = {}
    for instance in list(session.new) + list(session.dirty):
        pending = instance.__dict__.get(_PENDING)
        if pending:
            for sha, body in pending.values():
                bodies[sha] = body
    if bodies:
        store(session.connection(), bodies)


def externalize_rows(
    connection, rows: Iterable[Mapping[str, Any]], fields: Sequence[ContentField]
) -> List[Dict[str, Any]]:
    """Core insert rows with the values of ``fields`` replaced by their
    references, the blobs written (:func:`store`). A row without a field's
    key keeps it unset."""
    out: List[Dict[str, Any]] = []
    bodies: Dict[str, str] = {}
    for row in rows:
        new = dict(row)
        for field in fields:
            if field.name not in new:
                continue
            body = field.body(new.pop(field.name))
            sha = digest(body) if body is not None else None
            if sha is not None:
                bodies[sha] = body
            new[field.sha_attr] = sha
        out.append(new)
    store(connection, bodies)
    return out


#: The reference columns that keep a blob alive: ``(table, column)``.
REFERENCES: Tuple[Tuple[str, str], ...] = tuple(
    ("task_evaluations", f.sha_attr) for f in TASK_EVALUATION_FIELDS
) + tuple(("generations", f.sha_attr) for f in GENERATION_FIELDS)

#: Blobs checked per sweep statement.
SWEEP_BATCH = 2000


def _orphan_sql():
    from sqlalchemy import text

    unreferenced = " AND ".join(
        f"NOT EXISTS (SELECT 1 FROM {t} r WHERE r.{c} = b.sha256)" for t, c in REFERENCES
    )
    return text(
        f"""
        WITH batch AS (
            SELECT b.sha256 FROM {TABLE} b
             WHERE b.sha256 > :after
             ORDER BY b.sha256
             LIMIT :limit
        ), orphans AS (
            SELECT b.sha256 FROM {TABLE} b JOIN batch USING (sha256)
             WHERE {unreferenced}
               AND b.created_at <= now() - make_interval(secs => :min_age)
        ), gone AS (
            DELETE FROM {TABLE} b USING orphans o WHERE b.sha256 = o.sha256
            RETURNING b.sha256
        )
        SELECT (SELECT max(sha256) FROM batch), (SELECT count(*) FROM gone)
        """
    )


#: A blob younger than this is never swept: its row may not be written yet.
SWEEP_MIN_AGE_SECONDS = 60


def sweep_orphans(
    session: Session, batch: int = SWEEP_BATCH, min_age_seconds: float = SWEEP_MIN_AGE_SECONDS
) -> int:
    """Delete every blob no row references, ``batch`` blobs per transaction.
    Returns the number deleted.

    Blobs written in the last ``min_age_seconds`` are left alone (their row
    may not be written yet). A blob a writer references while the sweep deletes it
    makes that batch fail on the foreign key, which rolls it back; the
    remaining batches go on and the next sweep retries it."""
    deleted = 0
    after = ""
    statement = _orphan_sql()
    while True:
        try:
            last, gone = session.execute(
                statement, {"after": after, "limit": batch, "min_age": min_age_seconds}
            ).one()
            session.commit()
        except IntegrityError:
            session.rollback()
            keys = (
                select(blobs.c.sha256)
                .where(blobs.c.sha256 > after)
                .order_by(blobs.c.sha256)
                .limit(batch)
                .subquery()
            )
            last = session.execute(select(func.max(keys.c.sha256))).scalar()
            session.rollback()
            gone = 0
            logger.info("content blobs: a sweep batch raced a writer, left for the next sweep")
        if last is None:
            return deleted
        deleted += int(gone or 0)
        after = last
