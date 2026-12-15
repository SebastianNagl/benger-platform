"""Task titles: the rules a stored title follows.

A task's title (``tasks.title``, migration 191) is metadata, not content: it
names the task in lists, exports and headings (an exam project holds several
exams, one per task, and each needs a name), and it never reaches a prompt, a
label-config binding or a content hash. The frontend shows a task without a
title as "Aufgabe {inner_id}" (en "Task", fr "Tâche").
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
