"""Task titles: the rules a stored title follows, and how readers show it.

A task's title (``tasks.title``, migration 191) is metadata, not content: it
names the task in lists, exports and headings (an exam project holds several
exams, one per task, and each needs a name), and it never reaches a prompt, a
label-config binding or a content hash. The frontend shows a task without a
title as "Aufgabe {inner_id}" (en "Task", fr "Tâche").

Writing: :func:`normalize_task_title` and :func:`import_task_title`.

Reading (core 2.133): lists, exports, prints and LMS columns name a task by
its number followed by its title ("Aufgabe 3: BGB AT",
:func:`numbered_task_label`); a task without a title goes by its number.
Readers that predate the column took a title from the task data
(``data.title`` or ``data.titel``) and keep that fallback for tasks without
a column title (:func:`legacy_task_title`), so a title only the data states
does not vanish from them; every other reader uses the column alone
(:func:`task_title`). ``name`` is never read: in research datasets it can be
a person's name.
"""

from __future__ import annotations

import re
from typing import Any, Optional

#: Width of ``tasks.title`` (``String(200)``).
TASK_TITLE_MAX_LENGTH = 200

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


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #

#: Task data keys the readers that predate ``tasks.title`` took a title from.
LEGACY_TITLE_KEYS = ("title", "titel")


def clean_title(value: Any) -> Optional[str]:
    """``value`` as a one-line title of at most :data:`TASK_TITLE_MAX_LENGTH`
    characters for display, else None. Lenient where
    :func:`normalize_task_title` is strict: anything but a non-blank string
    is None, every kind of whitespace collapses and a long value is cut."""
    if not isinstance(value, str):
        return None
    title = " ".join(value.split())
    if not title:
        return None
    return title[:TASK_TITLE_MAX_LENGTH].rstrip()


def task_title(task: Any) -> Optional[str]:
    """The task's own title (``tasks.title``), or None."""
    return clean_title(getattr(task, "title", None))


def legacy_task_title(title: Any, data: Any) -> Optional[str]:
    """``title`` (the column), else the title the task data states
    (``title``, else ``titel``), else None."""
    own = clean_title(title)
    if own or not isinstance(data, dict):
        return own
    for key in LEGACY_TITLE_KEYS:
        found = clean_title(data.get(key))
        if found:
            return found
    return None


def numbered_task_label(number: str, title: Any, separator: str = ": ") -> str:
    """``number`` (the caller's "Aufgabe {n}") followed by the task's title
    when it has one: "Aufgabe 3: BGB AT". Lists, exports and headings name a
    task this way, so the number an import matches stays in sight."""
    own = clean_title(title)
    return f"{number}{separator}{own}" if own else number
