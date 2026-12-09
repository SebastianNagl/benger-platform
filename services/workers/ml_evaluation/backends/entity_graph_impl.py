"""Coherence as the entity graph of Guinaudeau and Strube (ACL 2013,
"Graph-based Local Coherence Modeling").

The entity graph is the unsupervised form of the entity grid of Barzilay and
Lapata (2008): the grid is read as the incidence matrix of a bipartite graph
of sentences and discourse entities, so no ranking model has to be trained
(the grid's ranking SVM needs labelled document permutations, of which there
are none for German legal text). Following the paper's best setting for
discriminating a text from its sentence permutations (P_Acc with distance,
without coreference resolution, Table 3):

1. Every noun of the text is a discourse entity (section 4: "all nouns in a
   document are considered as discourse entities"), identified by its
   lemma.
2. An entity's weight in a sentence is its grammatical role there: 3 as
   subject (S), 2 as object (O), 1 otherwise (X); an entity mentioned
   several times in a sentence takes its highest role.
3. The projection graph links each sentence i to every later sentence k that
   shares an entity, with weight
   W_ik = sum over shared entities e of w(e, s_i) * w(e, s_k) / (k - i).
4. Coherence is the average outdegree, sum of all W_ik divided by the number
   of sentences N.

The score is not bounded above: it grows with how densely the sentences
share entities in prominent roles, and it is 0 when no two sentences share
one. Compare it between answers to the same task, not as a percentage.

German specifics, recorded in each result: sentences come from
:mod:`ml_evaluation.text_units` (German Punkt with legal abbreviations,
headings on their own line), and the roles from spaCy's ``de_core_news_md``
dependency parser, which uses the TIGER labels: ``sb`` (the grammatical
subject, also of a passive clause) is S, ``oa``/``oa2``/``da``/``og``
(accusative, second accusative, dative and genitive object) are O, every
other label is X (so the agent of a passive, "von V", is X, as a "by"
phrase is in English). A
noun in a coordination (``K und V verlangen ...``) takes the role of the
coordination. Nouns are tokens tagged NOUN or PROPN with at least one letter
(so "§" is none). The text is read whole; there is no length limit. The
parser is German; the metric runs on any text but records the detected
language and a warning when the text reads as English.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from ..text_units import detect_language, split_sentences
from . import hf_models

#: Role weights of the paper (section 4).
ROLE_WEIGHTS = {"S": 3, "O": 2, "X": 1}
SUBJECT_LABELS = frozenset({"sb"})
OBJECT_LABELS = frozenset({"oa", "oa2", "da", "og"})
COORDINATION_LABELS = frozenset({"cj", "cd"})
NOUN_TAGS = frozenset({"NOUN", "PROPN"})
MAX_DETAILED_ENTITIES = 30


#: The warning a result carries when the text reads as English.
ENGLISH_WARNING = (
    "Coherence parses the text with spaCy's German de_core_news_md; on English "
    "text the roles and entities, and so the score, are unreliable."
)


def role_of(token) -> str:
    """S, O or X for a noun token, from its TIGER dependency label; a
    conjunct takes the label of the coordination it belongs to."""
    head = token
    while head.dep_ in COORDINATION_LABELS and head.head is not head:
        head = head.head
    if head.dep_ in SUBJECT_LABELS:
        return "S"
    if head.dep_ in OBJECT_LABELS:
        return "O"
    return "X"


def entity_grid(docs) -> Dict[str, Dict[int, str]]:
    """entity lemma -> {sentence index: role} for parsed sentences."""
    grid: Dict[str, Dict[int, str]] = {}
    for index, doc in enumerate(docs):
        for token in doc:
            if token.pos_ not in NOUN_TAGS or not any(ch.isalpha() for ch in token.text):
                continue
            entity = (token.lemma_ or token.text).lower()
            role = role_of(token)
            cells = grid.setdefault(entity, {})
            if ROLE_WEIGHTS[role] > ROLE_WEIGHTS.get(cells.get(index, ""), 0):
                cells[index] = role
    return grid


def local_coherence(grid: Dict[str, Dict[int, str]], sentence_count: int) -> Tuple[float, int]:
    """Average outdegree of the P_Acc projection with distance, and the
    number of its edges (sentence pairs sharing an entity)."""
    weights: Dict[Tuple[int, int], float] = {}
    for cells in grid.values():
        indices = sorted(cells)
        for a, i in enumerate(indices):
            for k in indices[a + 1 :]:
                weights[(i, k)] = weights.get((i, k), 0.0) + (
                    ROLE_WEIGHTS[cells[i]] * ROLE_WEIGHTS[cells[k]] / (k - i)
                )
    return sum(weights.values()) / sentence_count, len(weights)


def compute(text: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Entity-graph coherence of ``text``: ``{"value", "details"}``."""
    if not text.strip():
        raise ValueError("Coherence requires a non-empty text")
    language = detect_language(text)
    sentences = split_sentences(text, "de")
    if len(sentences) < 2:
        raise ValueError(
            f"Coherence links sentences and needs at least two; found {len(sentences)}"
        )
    nlp = hf_models.spacy_german()
    docs = list(nlp.pipe(sentences, disable=["ner"]))
    grid = entity_grid(docs)
    value, edges = local_coherence(grid, len(sentences))
    shared = sorted(
        ((entity, cells) for entity, cells in grid.items() if len(cells) > 1),
        key=lambda item: (-len(item[1]), item[0]),
    )
    return {
        "value": value,
        "details": {
            "method": "entity graph, P_Acc projection with distance (Guinaudeau and Strube, 2013)",
            "role_weights": dict(ROLE_WEIGHTS),
            "coreference": False,
            "spacy_model": hf_models.spacy_version(nlp),
            "language": language,
            "warning": ENGLISH_WARNING if language == "en" else None,
            "sentence_count": len(sentences),
            "entity_count": len(grid),
            "shared_entity_count": len(shared),
            "edge_count": edges,
            "shared_entities": [
                {"entity": entity, "roles": {str(i): role for i, role in sorted(cells.items())}}
                for entity, cells in shared[:MAX_DETAILED_ENTITIES]
            ],
        },
    }


__all__ = ["ENGLISH_WARNING", "compute", "entity_grid", "local_coherence", "role_of"]
