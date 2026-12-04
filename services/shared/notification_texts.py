"""Localized notification titles and messages.

A notification row stores a title and a message, which the notification
emails and any client without its own catalog show as they are. They are
written in the recipient's language from ``notification_texts.json``, one
title and message per notification type in German, English and French.

The JSON mirrors ``notifications.content`` of the frontend catalogs
(``services/frontend/src/locales/<lang>/common.json``), which the web app
uses to show a notification in the reader's interface language; a frontend
test keeps the two identical. The placeholders (``{project_title}``) are
filled from the notification's ``data``, with the same key aliases the
frontend applies (``normalizeData`` in ``lib/notificationTranslation.ts``).
Three optional parts, read the same way by the frontend:

* ``data["text_key"]`` picks another catalog entry than the type's own, for
  a notification type that covers two events (``member_added_to_group``);
* an entry's ``extras``, ordered ``[key, sentence]`` pairs, append each
  sentence whose ``data[key]`` is set (a due date, the assigner's notes);
* an entry's ``fallbackTitle``, a title without placeholders, stands in
  when the data cannot fill the title (rows from before a caller sent
  ``project_title``).

Two cases keep the text the caller wrote:

* a placeholder the data cannot fill and no ``fallbackTitle`` covers (an
  older caller with other keys), so a notification never shows a literal
  ``{task_name}``;
* the free-text types (``FREE_TEXT_TYPES``): a system or security alert
  carries a message written by a person or a monitor, which a fixed
  catalog sentence would replace with a generic one.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

#: Languages the catalog carries; anything else falls back to ``DEFAULT``.
LANGUAGES = ("de", "en", "fr")
DEFAULT_LANGUAGE = "de"

#: Types whose message is free text from the caller, kept as written.
FREE_TEXT_TYPES = frozenset(
    {
        "error_occurred",
        "performance_alert",
        "security_alert",
        "system_alert",
        "system_maintenance",
    }
)

_PLACEHOLDER = re.compile(r"\{(\w+)\}")

with open(Path(__file__).with_name("notification_texts.json"), encoding="utf-8") as _fh:
    TEXTS: dict = json.load(_fh)

# Keys some callers use for the same value (frontend ``normalizeData``).
_ALIASES = {
    "project_deleted": {"deleted_by_username": "deleted_by"},
    "project_archived": {"archived_by_username": "archived_by"},
    "data_import_success": {
        "imported_items_count": "task_count",
        "imported_by_username": "imported_by",
    },
    "labeling_config_updated": {"updated_by_username": "updated_by"},
}


def _language(language: Optional[str]) -> str:
    code = (language or "").strip().lower()[:2]
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


def _values(notification_type: str, data: Optional[Mapping[str, Any]]) -> dict:
    values = dict(data or {})
    for key, alias in _ALIASES.get(notification_type, {}).items():
        if values.get(key) in (None, "") and values.get(alias) not in (None, ""):
            values[key] = values[alias]
    return values


def _is_set(value: Any) -> bool:
    return value not in (None, "", 0, False)


def _fill(template: str, values: Mapping[str, Any]) -> Optional[str]:
    missing = False

    def replace(match: re.Match) -> str:
        nonlocal missing
        value = values.get(match.group(1))
        if value is None or value == "":
            missing = True
            return match.group(0)
        return str(value)

    text = _PLACEHOLDER.sub(replace, template)
    return None if missing else text


def localized_notification(
    notification_type: str,
    data: Optional[Mapping[str, Any]],
    language: Optional[str],
) -> Optional[Tuple[str, str]]:
    """``(title, message)`` of a notification in ``language``, or ``None``
    when the caller's own text stays: a free-text or unknown type, or a
    placeholder the data cannot fill."""
    if notification_type in FREE_TEXT_TYPES:
        return None
    entry = TEXTS.get((data or {}).get("text_key") or notification_type)
    if not entry:
        return None
    texts = entry[_language(language)]
    values = _values(notification_type, data)
    title = _fill(texts["title"], values)
    if title is None and "fallbackTitle" in texts:
        title = _fill(texts["fallbackTitle"], values)
    message = _fill(texts["message"], values)
    if title is None or message is None:
        return None
    for key, sentence in texts.get("extras", []):
        if _is_set(values.get(key)):
            message += _fill(sentence, values) or ""
    return title, message
