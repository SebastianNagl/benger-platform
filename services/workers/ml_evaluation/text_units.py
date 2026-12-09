"""Language check and sentence splitting for the factuality and coherence
metrics (FactCC, SummaC-ZS, QAGS, Coherence).

Each of these metrics runs models trained for one language, and each splits
a text into sentences. Both steps used to be wrong on German legal text:
language was guessed from capitalisation of text that had already been
lowercased, and NLTK's English Punkt model split at every "Abs.", "gem." or
"i.V.m.". This module does both steps once, on the text as stored.

:func:`detect_language` counts function words, which are frequent and
unambiguous in running text of either language, and returns ``None`` when a
text has too few of them to tell. :func:`split_sentences` splits at line
breaks first (headings of a Gutachten such as "A. Anspruch aus § 433 BGB"
stand on their own line without a full stop) and then runs NLTK's Punkt model
for the language, with the abbreviations of German legal writing added to the
German model.
"""

from __future__ import annotations

import re
import threading
from typing import Dict, List, Optional

#: Function words that occur in almost every sentence of one language and
#: are not frequent words of the other, so "in", "an", "so", "was" and
#: "will" are in neither list ("die" stays German: it is rare in English).
_FUNCTION_WORDS: Dict[str, frozenset] = {
    "de": frozenset(
        """
        der die das den dem des ein eine einen einem einer eines und ist sind
        nicht nicht auch sich zu mit von auf für bei aus nach durch gegen ohne
        um über unter wird werden wurde wurden hat haben hatte kann können muss
        müssen dass wenn oder aber als wie noch nur schon sein seine ihr ihre
        dieser diese dieses zum zur vom beim im am es er sie wir ob da
        """.split()
    ),
    "en": frozenset(
        """
        the and is are not of to that it for with as on be by this these those
        were has have had from which who whom whose shall would should
        could can may must their its they he she we or but if than then
        there been being does did at
        """.split()
    ),
}

#: A text needs at least this many function words before its language is
#: decided; shorter texts (a single noun phrase, a number) stay undecided.
MIN_FUNCTION_WORDS = 3

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def detect_language(text: str) -> Optional[str]:
    """``"de"`` or ``"en"`` for the language whose function words occur more
    often in ``text``, ``None`` when neither reaches
    :data:`MIN_FUNCTION_WORDS` or both are equally frequent."""
    counts = {lang: 0 for lang in _FUNCTION_WORDS}
    for word in _WORD.findall(text.lower()):
        for lang, words in _FUNCTION_WORDS.items():
            if word in words:
                counts[lang] += 1
    best = max(counts, key=counts.get)
    others = [count for lang, count in counts.items() if lang != best]
    if counts[best] < MIN_FUNCTION_WORDS or counts[best] in others:
        return None
    return best


#: Abbreviations of German legal writing that NLTK's German Punkt model does
#: not know, lowercase and without the final full stop (Punkt's format).
#: Without them "Abs. 1 S. 1", "gem. § 280" or "i.V.m. § 241" end a sentence.
GERMAN_LEGAL_ABBREVIATIONS = frozenset(
    """
    a.a.o a.e a.f abs abschn allg alt anh anm art aufl az bd beschl bgbl bsp
    bspw ca d.h dgl e.v einf entspr evtl f ff gem ggf grds hs hrsg i.e i.e.s
    i.d.r i.s i.s.d i.s.v i.v.m i.w.s insb inkl kap lit m.e m.w.n nr o.a o.ä
    rn rdnr rspr s s.o s.u sog st str u.a u.ä u.u urt usw v var vgl vorb z.b
    ziff zit
    """.split()
)

_tokenizers: Dict[str, object] = {}
_lock = threading.Lock()

#: Punkt model per language code.
_PUNKT_LANGUAGE = {"de": "german", "en": "english"}


def _punkt(lang: str):
    tokenizer = _tokenizers.get(lang)
    if tokenizer is not None:
        return tokenizer
    with _lock:
        tokenizer = _tokenizers.get(lang)
        if tokenizer is None:
            from nltk.tokenize.punkt import PunktTokenizer

            tokenizer = PunktTokenizer(_PUNKT_LANGUAGE[lang])
            if lang == "de":
                tokenizer._params.abbrev_types.update(GERMAN_LEGAL_ABBREVIATIONS)
            _tokenizers[lang] = tokenizer
    return tokenizer


def split_sentences(text: str, lang: str) -> List[str]:
    """The sentences of ``text`` in order: each non-empty line split by
    Punkt for ``lang`` (``"de"`` or ``"en"``), stripped."""
    if lang not in _PUNKT_LANGUAGE:
        raise ValueError(f"No sentence splitter for language {lang!r}")
    tokenizer = _punkt(lang)
    sentences: List[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            sentences.extend(s.strip() for s in tokenizer.tokenize(line) if s.strip())
    return sentences


__all__ = [
    "GERMAN_LEGAL_ABBREVIATIONS",
    "MIN_FUNCTION_WORDS",
    "detect_language",
    "split_sentences",
]
