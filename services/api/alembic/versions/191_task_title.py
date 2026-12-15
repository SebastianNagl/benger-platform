"""A title per task: ``tasks.title``.

An exam project can hold several exams, one per task, and each needs a name
in lists, exports and headings. Until now a few readers took it from
``task.data["title"]``, which mixes a label into the exam content (it would
reach prompts and label-config bindings, and a dataset's own ``title`` field
would become a label by accident). The nullable ``title`` column (at most 200
characters) holds it as metadata instead; NULL is shown as "Aufgabe
{inner_id}".

Backfill: for exam projects (``projects.kind = 'exam'``) only, a task without
a title takes ``data.title``, else ``data.titel``, when that is a non-blank
string: whitespace runs become one space, the text is trimmed and cut to 200
characters (the rules of ``task_labels.normalize_task_title``). A key is read
only when the project's label config binds it, so the title never shows a
blinded reader (annotators, roleless readers, blinded API keys) anything
``data`` hid from them: blinding keeps the keys
``LabelConfigParser.bound_data_fields`` returns, compared case-insensitively
by their top-level segment (``blinding.visible_top_level_keys``, mirrored
here because that module imports the ORM). The parser runs without the field
types of extension packages, which register only at API startup, so a key
bound on such an element alone is not read: the backfill may copy less than
a blinded reader sees, never more. A project binding neither key, or without
a label config, keeps NULL titles until an editor sets them. ``data.name`` is
never read (in research datasets it can be a person's name), and tasks of
every other project stay NULL. ``data`` itself is left as it is.

Idempotent: the column is added only when missing, and the backfill only
fills NULL titles. The column is outside the frozen-design trigger's
``UPDATE OF`` list, so the backfill (like any title edit) also works on tasks
of a frozen variant design.

Revision ID: 191_task_title
Revises: 190_task_rubric_versions
"""

import re

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from services.label_config.parser import LabelConfigParser

revision = "191_task_title"
down_revision = "190_task_rubric_versions"
branch_labels = None
depends_on = None

_TABLE = "tasks"
_COLUMN = "title"
_MAX_LENGTH = 200

_KEYS = ("title", "titel")

# ``data`` is json (not jsonb); ``json_typeof`` guards against a non-object
# payload or a non-string value under the key.
_BACKFILL = sa.text(
    f"""
    WITH candidates AS (
        SELECT t.id,
               CASE
                   WHEN :use_title
                        AND json_typeof(t.data -> 'title') = 'string'
                        AND btrim(regexp_replace(t.data ->> 'title', '[ \\t\\n\\r\\f\\v]+', ' ', 'g')) <> ''
                   THEN t.data ->> 'title'
                   WHEN :use_titel
                        AND json_typeof(t.data -> 'titel') = 'string'
                        AND btrim(regexp_replace(t.data ->> 'titel', '[ \\t\\n\\r\\f\\v]+', ' ', 'g')) <> ''
                   THEN t.data ->> 'titel'
               END AS raw
          FROM tasks t
         WHERE t.project_id IN :project_ids
           AND t.title IS NULL
           AND json_typeof(t.data) = 'object'
    )
    UPDATE tasks
       SET title = rtrim(left(btrim(regexp_replace(c.raw, '[ \\t\\n\\r\\f\\v]+', ' ', 'g')), {_MAX_LENGTH}))
      FROM candidates c
     WHERE tasks.id = c.id
       AND c.raw IS NOT NULL
    """
).bindparams(sa.bindparam("project_ids", expanding=True))


def _bound_title_keys(label_config) -> frozenset:
    """The keys of :data:`_KEYS` a blinded reader of a project with this
    label config sees (``blinding.visible_top_level_keys`` over
    ``LabelConfigParser.bound_data_fields``)."""
    visible = {
        re.split(r"[.\[]", field, maxsplit=1)[0].casefold()
        for field in LabelConfigParser.bound_data_fields(label_config)
    }
    return frozenset(key for key in _KEYS if key in visible)


def _backfill() -> None:
    bind = op.get_bind()
    projects_by_keys: dict = {}
    rows = bind.execute(sa.text("SELECT id, label_config FROM projects WHERE kind = 'exam'"))
    for project_id, label_config in rows:
        keys = _bound_title_keys(label_config)
        if keys:
            projects_by_keys.setdefault(keys, []).append(project_id)
    for keys, project_ids in projects_by_keys.items():
        bind.execute(
            _BACKFILL,
            {
                "use_title": "title" in keys,
                "use_titel": "titel" in keys,
                "project_ids": project_ids,
            },
        )


def _column_exists() -> bool:
    insp = inspect(op.get_bind())
    if _TABLE not in insp.get_table_names():
        return False
    return _COLUMN in {col["name"] for col in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if not _column_exists():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(_MAX_LENGTH), nullable=True))
    _backfill()


def downgrade() -> None:
    if _column_exists():
        op.drop_column(_TABLE, _COLUMN)
