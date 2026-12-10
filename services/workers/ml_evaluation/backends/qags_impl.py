"""QAGS (Wang, Cho and Lewis, ACL 2020, "Asking and Answering Questions to
Evaluate the Factual Consistency of Summaries"), for German text.

The steps and their settings follow the paper (section 4 and appendix B)
and the authors' code (github.com/W4ngatang/qags, ``qg_utils.py`` and
``qa_utils.py``). The prediction plays the part of the summary and the
reference the part of the source article:

1. Answer candidates are the named entities and noun chunks spaCy finds in
   the prediction, deduplicated; ten are used, sampled when there are more
   and drawn with repetition when there are fewer (``n_ans_per_txt=10``).
2. An answer-conditional question generation model writes questions about
   each candidate in the prediction: beam search with ten beams, all ten
   kept, length penalty 1.0, trigram repetition blocking, 8 to 60 tokens.
3. Questions are filtered as in ``filter_qsts``: questions the QA model
   cannot answer from the prediction are dropped, the rest sorted by
   probability, cut after the first "?", and dropped when without "?",
   duplicated or shorter than three tokens. The 20 most probable are used;
   when fewer remain, random generated questions fill up to 20.
4. An extractive QA model that can answer "no answer" (SQuAD 2.0 style)
   answers each question from the prediction and from the reference.
5. The two answers are compared by SQuAD token F1 (1 when both are "no
   answer", 0 when only one is), and QAGS is the mean F1 over the questions.

German adaptations (the paper's models are English, so these replace them;
recorded in every result's details):

- answer candidates: spaCy ``de_core_news_md`` instead of ``en_core_web_lg``;
- question generation: ``lmqg/mt5-base-dequad-qg`` (Ushio, Alva-Manchego and
  Camacho-Collados, EMNLP 2022), mT5-base fine-tuned for answer-aware
  question generation on GermanQuAD, which marks the answer with ``<hl>``
  in the paragraph instead of appending it after a marker token like the
  paper's BART model. The model reads 512 tokens; for a longer prediction it
  reads the sentences around the answer that fit (``qg_windowed``);
- question answering: ``deutsche-telekom/electra-base-de-squad2``, a German
  ELECTRA fine-tuned on deQuAD 2.0 (German SQuAD 2.0 with unanswerable
  questions) instead of BERT-large on SQuAD 2.0. Long texts are read in
  overlapping windows (384 tokens, stride 128), as SQuAD models do;
- answer F1 normalisation: MLQA's German rule (Lewis et al., ACL 2020:
  lowercase, drop Unicode punctuation and the German articles) instead of
  SQuAD's English articles.

Sampling uses a fixed seed (``details.seed``), so a score is reproducible.
The models are German; the metric runs on any text, but records the detected
language of both texts and a warning when either reads as English.
docs/development/factuality-metrics.md describes the method and its limits.
"""

from __future__ import annotations

import random
import re
import sys
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Tuple

from ..text_units import detect_language, split_sentences
from . import hf_models

QG_MODEL = "lmqg/mt5-base-dequad-qg"
QG_REVISION = "d60d8fdbc7bbf6d8b799a468dc568477830c541c"
QA_MODEL = "deutsche-telekom/electra-base-de-squad2"
QA_REVISION = "ed28bfc62eb5b38599633b65de3adfc8dfe3f5e5"

#: Paper settings (appendix B; qg_utils.py / qa_utils.py defaults).
N_ANSWERS = 10
N_BEAMS = 10
N_QUESTIONS = 20
MIN_QUESTION_TOKENS = 3
GENERATION = {
    "num_beams": N_BEAMS,
    "num_return_sequences": N_BEAMS,
    "length_penalty": 1.0,
    "no_repeat_ngram_size": 3,
    "min_length": 8,
    "max_length": 60,
}
#: Input length the QG model was fine-tuned with (lmqg trainer_config.json).
QG_MAX_INPUT = 512
HIGHLIGHT = "<hl>"
#: QA reading window (SQuAD's max_seq_length/doc_stride) and the longest
#: answer span in tokens (SQuAD's max_answer_length).
QA_OPTIONS = {"max_seq_len": 384, "doc_stride": 128, "max_answer_len": 30}
SEED = 0


#: The warning a result carries when a text reads as English.
ENGLISH_WARNING = (
    "QAGS runs German question generation and answering models; on English "
    "text its scores are unreliable."
)


# ---------------------------------------------------------------------------
# Answer similarity (qa_utils.f1_score with MLQA's German normalisation)
# ---------------------------------------------------------------------------

_PUNCTUATION = {
    chr(i) for i in range(sys.maxunicode) if unicodedata.category(chr(i)).startswith("P")
}
_GERMAN_ARTICLES = re.compile(r"\b(ein|eine|einen|einem|eines|einer|der|die|das|den|dem|des)\b")


def normalize_answer(text: str) -> str:
    """MLQA ``normalize_answer(s, "de")``: lowercase, remove punctuation,
    remove German articles, collapse whitespace."""
    text = text.lower()
    text = "".join(ch for ch in text if ch not in _PUNCTUATION)
    text = _GERMAN_ARTICLES.sub(" ", text)
    return " ".join(text.split())


def answer_f1(reference_answer: str, prediction_answer: str) -> float:
    """``qa_utils.f1_score``: token F1 of the normalised answers; when
    either is empty ("no answer"), 1 if both are, else 0."""
    gold = normalize_answer(reference_answer).split()
    predicted = normalize_answer(prediction_answer).split()
    if not gold or not predicted:
        return float(gold == predicted)
    same = sum((Counter(gold) & Counter(predicted)).values())
    if same == 0:
        return 0.0
    precision = same / len(predicted)
    recall = same / len(gold)
    return 2 * precision * recall / (precision + recall)


# ---------------------------------------------------------------------------
# Pipeline steps
# ---------------------------------------------------------------------------


def answer_candidates(nlp, text: str, rng: random.Random) -> Tuple[List[Tuple[str, int, int]], int]:
    """Ten (text, start, end) answer spans of ``text`` (``extract_ans`` and
    ``prepare_ans_conditional_data``) and the number of distinct candidates."""
    doc = nlp(text)
    spans: Dict[str, Tuple[int, int]] = {}
    for span in list(doc.ents) + list(doc.noun_chunks):
        spans.setdefault(span.text, (span.start_char, span.end_char))
    # Upstream deduplicates through a set (arbitrary order); sorting makes
    # the seeded sampling below reproducible.
    distinct = sorted(spans)
    if not distinct:
        return [], 0
    chosen = list(distinct)
    if len(chosen) < N_ANSWERS:
        chosen += rng.choices(chosen, k=N_ANSWERS - len(chosen))
    if len(chosen) > N_ANSWERS:
        chosen = rng.sample(chosen, N_ANSWERS)
    return [(answer, *spans[answer]) for answer in chosen], len(distinct)


def _sentence_offsets(text: str) -> List[Tuple[int, int]]:
    offsets, position = [], 0
    for sentence in split_sentences(text, "de"):
        start = text.find(sentence, position)
        if start < 0:  # pragma: no cover - split_sentences only strips
            continue
        offsets.append((start, start + len(sentence)))
        position = start + len(sentence)
    return offsets


def qg_input(tokenizer, text: str, start: int, end: int) -> Tuple[str, bool]:
    """The QG model's input: ``text`` with the answer between ``<hl>``
    marks, or, when that exceeds the model's 512 tokens, the sentences
    around the answer that fit. Returns the input and whether it was
    windowed."""

    def highlighted(a: int, b: int) -> str:
        return f"{text[a:start]}{HIGHLIGHT} {text[start:end]} {HIGHLIGHT}{text[end:b]}".strip()

    def fits(candidate: str) -> bool:
        return len(tokenizer(candidate)["input_ids"]) <= QG_MAX_INPUT

    full = highlighted(0, len(text))
    if fits(full):
        return full, False
    sentences = _sentence_offsets(text)
    first = next(
        (k for k, (a, b) in enumerate(sentences) if a <= start < b),
        0,
    )
    last = next(
        (k for k, (a, b) in enumerate(sentences) if a < end <= b),
        first,
    )
    low, high = first, max(first, last)
    window = highlighted(min(sentences[low][0], start), max(sentences[high][1], end))
    grown = True
    while grown:
        grown = False
        if low > 0:
            candidate = highlighted(sentences[low - 1][0], sentences[high][1])
            if fits(candidate):
                low, window, grown = low - 1, candidate, True
        if high + 1 < len(sentences):
            candidate = highlighted(sentences[low][0], sentences[high + 1][1])
            if fits(candidate):
                high, window, grown = high + 1, candidate, True
    if not fits(window):
        # One sentence longer than the model's input: keep the answer and
        # as much text on each side as fits.
        tokens = tokenizer.tokenize(window)
        marker = tokens.index(HIGHLIGHT) if HIGHLIGHT in tokens else 0
        half = (QG_MAX_INPUT - 2) // 2
        lo = max(0, marker - half)
        window = tokenizer.convert_tokens_to_string(tokens[lo : lo + QG_MAX_INPUT - 2])
    return window, True


def generate_questions(tokenizer, model, inputs: List[str]) -> List[Tuple[str, float]]:
    """Ten beam-search questions with their scores (length-normalised log
    probability) per input, in input order.

    An input that occurs again (a short prediction has fewer than ten
    candidates, so they are drawn with repetition) gets the questions of its
    first occurrence: beam search is deterministic, so generating again would
    only repeat them, at several seconds per input on a CPU."""
    import torch

    generated: Dict[str, List[Tuple[str, float]]] = {}
    questions: List[Tuple[str, float]] = []
    with torch.no_grad():
        for text in inputs:
            if text not in generated:
                encoded = tokenizer(text, return_tensors="pt", truncation=True, max_length=QG_MAX_INPUT)
                output = model.generate(
                    **encoded, **GENERATION, output_scores=True, return_dict_in_generate=True
                )
                generated[text] = [
                    (tokenizer.decode(sequence, skip_special_tokens=True), float(score))
                    for sequence, score in zip(output.sequences, output.sequences_scores)
                ]
            questions.extend(generated[text])
    return questions


def answer(qa, question: str, context: str) -> str:
    """The QA model's answer to ``question`` from ``context``; ``""`` for
    "no answer"."""
    result = qa(question=question, context=context, handle_impossible_answer=True, **QA_OPTIONS)
    if isinstance(result, list):
        result = result[0]
    return result["answer"].strip()


def filter_questions(
    generated: List[Tuple[str, float]], answers_on_prediction: List[str], rng: random.Random
) -> Tuple[List[str], int]:
    """``qa_utils.filter_qsts`` with ``act_anss``: the questions QAGS asks
    and how many passed the filters before any random fill-up."""
    kept = [(q, p) for (q, p), a in zip(generated, answers_on_prediction) if a]
    kept.sort(key=lambda item: item[1], reverse=True)
    clean: List[str] = []
    for question, _ in kept:
        if "?" not in question:
            continue
        question = question[: question.index("?") + 1]
        if question in clean or len(question.split()) < MIN_QUESTION_TOKENS:
            continue
        clean.append(question)
    n_clean = len(clean)
    if n_clean < N_QUESTIONS:
        pool = [q for q, _ in generated]
        clean += rng.sample(pool, min(N_QUESTIONS - n_clean, len(pool)))
    return clean[:N_QUESTIONS], n_clean


def compute(reference: str, prediction: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """QAGS of ``prediction`` (the summary) against ``reference`` (the
    source): ``{"value": mean answer F1, "details": {...}}``."""
    hf_models.require_pytorch("QAGS")
    if not reference.strip():
        raise ValueError("QAGS requires a non-empty reference text")
    if not prediction.strip():
        raise ValueError("QAGS requires a non-empty prediction text")
    languages = {
        "reference": detect_language(reference),
        "prediction": detect_language(prediction),
    }

    rng = random.Random(SEED)
    nlp = hf_models.spacy_german()
    candidates, distinct = answer_candidates(nlp, prediction, rng)
    if not candidates:
        raise ValueError(
            "QAGS found no named entity or noun phrase in the prediction to ask about; "
            "no score was computed"
        )

    qg_tokenizer, qg_model = hf_models.seq2seq(QG_MODEL, QG_REVISION)
    inputs, windowed = [], 0
    for _, start, end in candidates:
        text, was_windowed = qg_input(qg_tokenizer, prediction, start, end)
        inputs.append(text)
        windowed += was_windowed
    generated = generate_questions(qg_tokenizer, qg_model, inputs)

    qa = hf_models.question_answering(QA_MODEL, QA_REVISION)
    # The same question on the same text gets the same answer; a kept
    # question usually is a generated one, so its first answer is reused.
    answers_on_prediction: Dict[str, str] = {}

    def on_prediction(question: str) -> str:
        if question not in answers_on_prediction:
            answers_on_prediction[question] = answer(qa, question, prediction)
        return answers_on_prediction[question]

    questions, n_clean = filter_questions(
        generated, [on_prediction(question) for question, _ in generated], rng
    )

    rows: List[Dict[str, Any]] = []
    for question in questions:
        prediction_answer = on_prediction(question)
        reference_answer = answer(qa, question, reference)
        rows.append(
            {
                "question": question,
                "prediction_answer": prediction_answer,
                "reference_answer": reference_answer,
                "f1": answer_f1(reference_answer, prediction_answer),
            }
        )
    value = sum(row["f1"] for row in rows) / len(rows)
    return {
        "value": value,
        "details": {
            "qg_model": QG_MODEL,
            "qg_revision": QG_REVISION,
            "qa_model": QA_MODEL,
            "qa_revision": QA_REVISION,
            "spacy_model": hf_models.spacy_version(nlp),
            "seed": SEED,
            "languages": languages,
            "warning": ENGLISH_WARNING if "en" in languages.values() else None,
            "answer_candidates": [c[0] for c in candidates],
            "distinct_answer_candidates": distinct,
            "questions_generated": len(generated),
            "questions_passing_filters": n_clean,
            "questions_filled_at_random": max(0, len(questions) - n_clean),
            "qg_windowed": windowed,
            "questions": rows,
            "answer_similarity": "SQuAD token F1, MLQA German normalisation",
            "backend": "pytorch",
        },
    }


__all__ = [
    "QA_MODEL",
    "QA_REVISION",
    "ENGLISH_WARNING",
    "QG_MODEL",
    "QG_REVISION",
    "answer_f1",
    "compute",
    "filter_questions",
    "normalize_answer",
]
