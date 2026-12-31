"""The envelope of a solution graph (``task_rubric_graphs``, core 2.141).

The platform recomputes a graph's revision id with the contract's canonical
JSON and refuses a document whose stated id does not match, so a revision id
names one content for good. The fixture's id is the one the rubric overlay
computes, so the two hashes agree.
"""

import math

import pytest

from task_rubric_graphs import (
    MAX_DOCUMENT_BYTES,
    canonical_json,
    is_revision_id,
    revision_id_of,
    sha256_of,
    validate_graph_document,
)
from tests.fixtures.solution_graphs import GRAPH_REVISION_ID, graph_document


def test_the_revision_id_matches_the_overlays_hash():
    doc = graph_document()
    assert revision_id_of(doc) == GRAPH_REVISION_ID
    assert doc["revision"]["revision_id"] == GRAPH_REVISION_ID
    assert validate_graph_document(doc) == []


def test_the_revision_record_is_outside_the_revision_id():
    signed = graph_document(approvals=[{"by": "approver", "at": "2027-02-10"}], parent="c" * 64)
    assert signed["revision"]["revision_id"] == GRAPH_REVISION_ID
    # ... but inside the document hash.
    assert sha256_of(signed) != sha256_of(graph_document())


def test_content_changes_the_revision_id():
    assert graph_document(text="Klagebefugnis")["revision"]["revision_id"] != GRAPH_REVISION_ID


def test_canonical_json_sorts_keys_and_keeps_utf8():
    assert canonical_json({"b": 1, "a": "§ ä"}) == '{"a":"§ ä","b":1}'


def test_a_wrong_revision_id_is_refused():
    doc = graph_document()
    doc["nodes"][3]["text"] = "manipuliert"
    errors = validate_graph_document(doc)
    assert any("stimmt nicht mit dem Inhalt überein" in e for e in errors)


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda d: d.update(contract="checklist-9"), "Unbekannter Graph-Vertrag"),
        (lambda d: d.update(scoring_version=0), "scoring_version"),
        (lambda d: d.update(scoring_version=True), "scoring_version"),
        (lambda d: d.update(root=""), "root"),
        (lambda d: d.update(nodes={}), "nodes"),
        (lambda d: d.update(edges=None), "edges"),
        (lambda d: d["revision"].update(parent_revision="short"), "parent_revision"),
    ],
)
def test_envelope_errors(mutate, fragment):
    doc = graph_document()
    mutate(doc)
    doc["revision"]["revision_id"] = revision_id_of(doc)
    errors = validate_graph_document(doc)
    assert any(fragment in e for e in errors), errors


def test_not_an_object_and_no_revision_record():
    assert validate_graph_document([]) == ["Der Lösungsgraph muss ein JSON-Objekt sein."]
    doc = graph_document()
    del doc["revision"]
    assert "revision muss ein JSON-Objekt sein." in validate_graph_document(doc)


def test_a_document_that_is_no_json_is_refused():
    doc = graph_document()
    doc["meta"]["gewicht"] = math.nan
    assert any("kein gültiges JSON" in e for e in validate_graph_document(doc))


def test_an_oversized_document_is_refused():
    doc = graph_document(stamp=False)
    doc["meta"]["warnungen"] = ["x" * (MAX_DOCUMENT_BYTES + 1)]
    doc["revision"]["revision_id"] = revision_id_of(doc)
    assert any("höchstens" in e for e in validate_graph_document(doc))


def test_is_revision_id():
    assert is_revision_id(GRAPH_REVISION_ID)
    assert not is_revision_id(GRAPH_REVISION_ID.upper())
    assert not is_revision_id(None)
