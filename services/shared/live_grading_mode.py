"""The live grading mode of a project: two passes on the graph, or the
one-pass fallback on its one-layer projection (core 2.143).

A project whose practice grades come from a solution-graph sheet judge
grades live in one of two modes, chosen per project (per campaign):

- ``two_pass`` (the default): the judge declares the route, code resolves
  it, and the binary judge marks the requirements of that route;
- ``one_pass``: the registered latency fallback, today's binary judge on the
  one-layer projection of the same signed graph.

The platform stores the choice and carries it to the judge; the judge (the
rubric overlay's inline judge, ``evaluation/inline_judges.py``) implements
both modes. A ``compute`` that takes ``grading_mode`` receives the project's
mode, and every row of a sheet judge records the mode it was graded in
(``details.grading_mode``), so the exposure to the fallback is logged per
grading.

Storage: ``project.evaluation_config.live_grading_mode`` (absent means
``two_pass``) and, like the Notenschlüssel's trail
(``grade_scale_history``), a server-owned list of every change,
``live_grading_mode_history`` (``{changed_at, changed_by, from, to}``, newest
last, capped at :data:`MAX_HISTORY_ENTRIES`): a switch to the fallback is
registered in advance and must never happen without a record. Every writer
of ``evaluation_config`` applies :func:`apply_live_grading_mode_write`;
:func:`validate_live_grading_mode` is the contract check.

Dependency-free and pure, like ``grade_scale_history``: the workers import
it too.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

MODE_KEY = "live_grading_mode"
HISTORY_KEY = "live_grading_mode_history"
TWO_PASS = "two_pass"
ONE_PASS = "one_pass"
MODES = (TWO_PASS, ONE_PASS)
DEFAULT_MODE = TWO_PASS
MAX_HISTORY_ENTRIES = 200


def live_grading_mode(evaluation_config: Any) -> str:
    """The project's live grading mode (:data:`DEFAULT_MODE` when unset)."""
    value = evaluation_config.get(MODE_KEY) if isinstance(evaluation_config, dict) else None
    return value if value in MODES else DEFAULT_MODE


def validate_live_grading_mode(value: Any) -> List[str]:
    """Why ``value`` is not a live grading mode (empty: it is, or it is
    None, which clears the setting back to the default)."""
    if value is None or value in MODES:
        return []
    return [f"live_grading_mode must be one of {', '.join(MODES)}"]


def _entries(config: Any) -> List[Dict[str, Any]]:
    entries = config.get(HISTORY_KEY) if isinstance(config, dict) else None
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def apply_live_grading_mode_write(
    stored_config: Any, written_config: Any, *, actor_id: Optional[str],
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The config document a write stores, its mode trail kept server-owned:
    whatever the written document says about :data:`HISTORY_KEY` is replaced
    by the stored entries, and a change of the mode is appended. Returns a
    NEW document; neither input is mutated."""
    stored = stored_config if isinstance(stored_config, dict) else {}
    written = dict(written_config) if isinstance(written_config, dict) else {}
    entries = _entries(stored)
    before, after = live_grading_mode(stored), live_grading_mode(written)
    if before != after:
        entries = entries + [{
            "changed_at": (now or datetime.now(timezone.utc)).isoformat(),
            "changed_by": actor_id,
            "from": before,
            "to": after,
        }]
        entries = entries[-MAX_HISTORY_ENTRIES:]
    if entries:
        written[HISTORY_KEY] = entries
    else:
        written.pop(HISTORY_KEY, None)
    return written


__all__ = [
    "DEFAULT_MODE",
    "HISTORY_KEY",
    "MODES",
    "MODE_KEY",
    "ONE_PASS",
    "TWO_PASS",
    "apply_live_grading_mode_write",
    "live_grading_mode",
    "validate_live_grading_mode",
]
