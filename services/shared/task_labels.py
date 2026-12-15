"""Task titles and the label a task is shown under.

A task's title (``tasks.title``, migration 191) is metadata, not content: it
names the task in lists, exports and headings (an exam project holds several
exams, one per task, and each needs a name), and it never reaches a prompt, a
label-config binding or a content hash. Tasks without a title are shown as
"Aufgabe {inner_id}" (en "Task", fr "Tâche").

Every reader that needs a task's name goes through :func:`task_label`, so the
fallback is the same everywhere. Before the column existed, a few readers took
the name from ``task.data["title"]`` (or ``titel``); :func:`legacy_data_title`
reads that convention for readers that still fall back to it for one release,
and migration 191 copies it into the column for exam projects.
"""

from __future__ import annotations

import re
from typing import Any, Optional

#: Width of ``tasks.title`` (``String(200)``).
TASK_TITLE_MAX_LENGTH = 200

#: The word a task without a title is labelled with, per UI language.
_TASK_WORD = {"de": "Aufgabe", "en": "Task", "fr": "Tâche"}
_DEFAULT_LANGUAGE = "de"

#: The keys of ``task.data`` earlier readers took a title from. Not ``name``:
#: in research datasets that can be a person's name.
LEGACY_DATA_TITLE_KEYS = ("title", "titel")

# ASCII whitespace only, so migration 191's SQL backfill (which uses the same
# class) normalizes exactly like this module; a no-break space stays.
_WHITESPACE = re.compile(r"[ \t\n\r\f\v]+")


class TaskTitleError(ValueError):
    """A title that cannot be stored (not a string, or too long)."""


def normalize_task_title(value: Any, *, truncate: bool = False) -> Optional[str]:
    """The stored form of a title: one line, trimmed, ``None`` when empty.

    Runs of ASCII whitespace (line breaks included) become one space. A title longer
    than :data:`TASK_TITLE_MAX_LENGTH` raises :class:`TaskTitleError`, or is
    cut to that length with ``truncate=True`` (imports, which should not fail
    over a label). Anything but a string or ``None`` raises.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TaskTitleError("A task title must be a string")
    title = _WHITESPACE.sub(" ", value).strip(" ")
    if not title:
        return None
    if len(title) > TASK_TITLE_MAX_LENGTH:
        if not truncate:
            raise TaskTitleError(
                f"A task title can be at most {TASK_TITLE_MAX_LENGTH} characters long"
            )
        title = title[:TASK_TITLE_MAX_LENGTH].rstrip(" ")
    return title


def import_task_title(value: Any) -> Optional[str]:
    """The title an imported task gets from its exported ``title`` field:
    normalized and cut to length, ``None`` for anything unusable, so a
    malformed title never fails an import."""
    try:
        return normalize_task_title(value, truncate=True)
    except TaskTitleError:
        return None


def legacy_data_title(data: Any) -> Optional[str]:
    """The title the ``task.data`` convention gives (``title``, else
    ``titel``), normalized; ``None`` when neither holds a usable string."""
    if not isinstance(data, dict):
        return None
    for key in LEGACY_DATA_TITLE_KEYS:
        title = import_task_title(data.get(key))
        if title:
            return title
    return None


def task_label(
    title: Optional[str],
    inner_id: Optional[int],
    language: Optional[str] = None,
) -> str:
    """The name a task is shown under: its title, else "Aufgabe {inner_id}"
    in ``language`` (``de``, ``en`` or ``fr``; German when unknown).

    A blank title counts as none. A task without a number (``inner_id`` is
    ``None``) is labelled with the bare word.
    """
    if isinstance(title, str) and title.strip():
        return title.strip()
    word = _TASK_WORD.get((language or "").split("-")[0].lower(), _TASK_WORD[_DEFAULT_LANGUAGE])
    return word if inner_id is None else f"{word} {inner_id}"


def label_for_task(task: Any, language: Optional[str] = None) -> str:
    """:func:`task_label` for a task row (anything with ``title`` and
    ``inner_id``)."""
    return task_label(getattr(task, "title", None), getattr(task, "inner_id", None), language)
