"""Long answers: MoverScore tokenizes only the prefix it scores.

The reference truncates every text to its first 510 WordPiece tokens after
tokenizing all of it. ``MoverScoreComputer._leading_tokens`` tokenizes a
prefix cut at a space instead. These tests hold it to the reference's tokens
and scores with the baked German checkpoint, on ZJS-length answers and on
texts built to break a prefix cut (no spaces, accents, final sigma, CJK,
characters outside the BMP, control characters, special-token literals).
"""

import random

import pytest
from ml_evaluation.backends.moverscore_impl import MoverScoreComputer

WORDS = [
    "Anspruch", "Klägerin", "Beklagte", "gemäß", "§", "433", "Abs.", "2", "BGB",
    "Kaufvertrag", "Willenserklärung", "Anfechtung", "Irrtum", "Schadensersatz",
    "Pflichtverletzung", "Vertretenmüssen", "Kausalität", "Rücktritt", "Minderung",
    "Fristsetzung", "entbehrlich", "Zurückbehaltungsrecht", "Rückgewähr",
    "Gutgläubigkeit", "Ergebnis:", "(fraglich)", "Verhältnismäßigkeit", "„angemessen“",
    "Straße", "ÄÖÜ", "äöü", "ß", "e.V.", "z.B.", "u.a.",
]


def answer(chars, seed):
    rng = random.Random(repr(seed))
    # Each text draws on its own part of the vocabulary, so a pooled corpus
    # of a few texts has tokens that not every document holds.
    vocabulary = rng.sample(WORDS, len(WORDS) // 2)
    words = []
    while sum(map(len, words)) + len(words) < chars:
        word = rng.choice(vocabulary)
        words.append(word + rng.choice(["", "", "", ",", ".", ".\n\n", ";"]))
    return " ".join(words)[:chars]


EDGE_CASES = {
    "zjs_length": answer(12_500, "zjs"),
    "very_long": answer(60_000, "long"),
    "no_space_at_all": "Rechtsgeschäft" * 800,
    "spaces_only_at_start": "Der Vertrag " + "x" * 9_000,
    "tabs_and_newlines": "\t".join(answer(6_000, "tabs").split(" ")).replace("\t\t", "\n"),
    "final_sigma": " ".join(["ΟΔΟΣ ΚΑΙ ΝΟΜΟΣ"] * 900),
    "cjk_mixed": " ".join(["Der Anspruch 请求权 besteht 合同"] * 600),
    "outside_bmp": " ".join(["Ergebnis 😀 𝔄𝔫𝔰𝔭𝔯𝔲𝔠𝔥 gegeben"] * 700),
    "controls": " ".join(["Klausel\x00 A\u200b\x1c B\ufffd C"] * 900),
    "special_tokens": " ".join(["Der [MASK] Vertrag [SEP] gilt [CLS] fort"] * 700),
    "long_words": " ".join(["Grundstücksverkehrsgenehmigungszuständigkeitsübertragung" * 3] * 400),
    "short": "Der Vertrag ist wirksam.",
}


@pytest.fixture(scope="module")
def computer():
    computer = MoverScoreComputer()
    computer._load_tokenizer()
    return computer


def reference_tokens(computer, text):
    limit = computer._config.max_position_embeddings - 2
    return ["[CLS]", *computer._tokenizer.tokenize(text)[:limit], "[SEP]"]


@pytest.mark.parametrize("name", EDGE_CASES)
def test_prefix_tokens_are_the_reference_tokens(computer, name):
    text = EDGE_CASES[name]
    assert computer._tokens(text) == reference_tokens(computer, text)


@pytest.mark.parametrize("seed", range(20))
def test_prefix_tokens_on_random_cut_points(computer, seed):
    """A prefix may end anywhere in a word; the result never changes."""
    rng = random.Random(repr(seed))
    text = answer(rng.randint(3_000, 20_000), seed)
    text = text[: rng.randint(2_000, len(text))]
    assert computer._tokens(text) == reference_tokens(computer, text)


def test_scores_on_long_answers_match_full_tokenization(computer, monkeypatch):
    """Scores, IDF and all, equal the reference path that tokenizes every
    whole text, on ZJS-length references and answers."""
    references = [answer(15_000, ("reference", i)) for i in range(3)]
    hypotheses = [answer(12_500 * (i + 1), ("answer", i)) for i in range(3)]
    shortcut = computer.compute_moverscore(references, hypotheses)
    monkeypatch.setattr(
        MoverScoreComputer,
        "_leading_tokens",
        lambda self, text, limit: self._tokenizer.tokenize(text)[:limit],
    )
    assert computer.compute_moverscore(references, hypotheses) == shortcut
