"""A small ``routes-v1`` graph document for the solution graph tests.

``GRAPH_REVISION_ID`` is the revision id the rubric overlay's own
``benger_rubric.routes.schema.revision_id`` computes for :func:`graph_document`
with its defaults (checked against benger-rubric dev on 2026-12-31), so the
platform's hash is tested for parity with the overlay's, not only with
itself.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Optional

GRAPH_REVISION_ID = "0acb94689528c1004616c652f08f436196d7c533575b1de227fb990a2919491b"

_BASE: Dict[str, Any] = {
    "contract": "routes-v1",
    "scoring_version": 1,
    "revision": {
        "sheet_id": "sheet-1",
        "revision_id": None,
        "parent_revision": None,
        "source": {"kind": "outline"},
        "header": {"gesamtregel": None, "beifang": None},
        "approvals": [],
    },
    "meta": {
        "rechtsordnung": "Deutschland",
        "bearbeitervermerke": ["Gutachten über alle aufgeworfenen Rechtsfragen"],
    },
    "zuteilung": {"modus": "checklist", "checklist_modus": "flat", "gesamt_einheiten": 200},
    "root": "R",
    "nodes": [
        {"id": "R", "kind": "bogen", "einheiten": 200},
        {"id": "P1", "kind": "arbeitsergebnis", "bezeichnung": "Gutachten", "art": "gutachten"},
        {
            "id": "S1",
            "kind": "pruefungspunkt",
            "key": "s1_zulaessigkeit",
            "bezeichnung": "Zulässigkeit",
            "einheiten": 200,
            "be": 100.0,
        },
        {
            "id": "S1-1",
            "kind": "anforderung",
            "text": "Statthaftigkeit der Anfechtungsklage (§ 42 I VwGO)",
            "gewicht": 1,
            "massstab": "richtig",
            "einheiten": 200,
            "be": 100.0,
        },
    ],
    "edges": [
        {"kind": "teil_von", "from": "P1", "to": "R", "order": 0},
        {"kind": "teil_von", "from": "S1", "to": "P1", "order": 0},
        {"kind": "teil_von", "from": "S1-1", "to": "S1", "order": 0},
    ],
    "routes": {"gold_traces": [], "canonical": None, "independent": [], "examiner_equivalent": []},
    "penalties": [],
    "audit": [],
}


def graph_document(
    *,
    text: Optional[str] = None,
    parent: Optional[str] = None,
    approvals: Optional[list] = None,
    stamp: bool = True,
) -> Dict[str, Any]:
    """The fixture graph. ``text`` replaces the requirement's text (a content
    change, so a new revision id), ``parent`` and ``approvals`` set the
    revision record; ``stamp`` writes the computed revision id into it."""
    from task_rubric_graphs import revision_id_of

    doc = copy.deepcopy(_BASE)
    if text is not None:
        doc["nodes"][3]["text"] = text
    doc["revision"]["parent_revision"] = parent
    if approvals is not None:
        doc["revision"]["approvals"] = approvals
    if stamp:
        doc["revision"]["revision_id"] = revision_id_of(doc)
    return doc

