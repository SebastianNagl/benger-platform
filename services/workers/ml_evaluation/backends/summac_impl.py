"""SummaC-ZS (Laban, Schnabel, Bennett and Hearst, TACL 2022, "SummaC:
Re-Visiting NLI-based Models for Inconsistency Detection in Summarization").

A port of ``SummaCZS`` from the authors' ``summac/model_summac.py``
(github.com/tingofurro/summac) with the settings of their README:
``granularity="sentence"``, ``op1="max"``, ``op2="mean"``, ``use_ent`` and
``use_con``. Both texts are split into sentences; sentences of ten characters
or fewer are dropped and the source keeps its first 100 (``max_doc_sents``).
An NLI model scores every (source sentence, prediction sentence) pair, which
gives an entailment matrix E and a contradiction matrix C; the score is

    mean over prediction sentences j of ( max_i E[i, j] - max_i C[i, j] ),

so it lies in [-1, 1]. Each pair is cut to 500 tokens (``max_input_length``,
longest sequence first, as the upstream call ends up doing).

Platform adaptations, recorded in each result's details:

- The NLI model is the multilingual
  ``MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`` (MNLI, ANLI,
  Fever-NLI, LingNLI and WANLI machine-translated into 26 languages, German
  among them, plus XNLI), because the paper's ``vitc`` model is English only.
  ``model_name="vitc"`` selects the paper's model
  (``tals/albert-xlarge-vitaminc-mnli``), with which this module reproduces
  the scores printed in the upstream README.
- Sentences are split per language (:mod:`ml_evaluation.text_units`: German
  Punkt with legal abbreviations for German, English Punkt otherwise) instead
  of NLTK's English model for every language.
- Upstream returns 0.0 when either text has no sentence longer than ten
  characters; here that case is an error and no score is stored.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from ..text_units import detect_language, split_sentences
from . import hf_models

#: model_name -> (checkpoint, pinned revision, entailment index,
#: contradiction index). Indices as in upstream ``model_map``.
MODELS: Dict[str, Tuple[str, str, int, int]] = {
    "mdeberta-xnli": (
        "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7",
        "b5113eb38ab63efdd7f280f8c144ea8b13f978ce",
        0,
        2,
    ),
    "vitc": (
        "tals/albert-xlarge-vitaminc-mnli",
        "3082ba54344bd9ddada2be1c5e9b4131721d2a5d",
        0,
        1,
    ),
}
DEFAULT_MODEL = "mdeberta-xnli"
#: Upstream SummaCImager defaults.
MAX_DOC_SENTS = 100
MAX_INPUT_LENGTH = 500
MIN_SENTENCE_CHARS = 10
BATCH_SIZE = 20
MAX_DETAILED_SENTENCES = 50


def _sentences(text: str) -> Tuple[List[str], str]:
    """The sentences SummaC scores (longer than ten characters) and the
    splitter language: English when the text reads as English, else German."""
    lang = "en" if detect_language(text) == "en" else "de"
    return [s for s in split_sentences(text, lang) if len(s) > MIN_SENTENCE_CHARS], lang


def compute(reference: str, prediction: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """SummaC-ZS of ``prediction`` against ``reference`` (the source):
    ``{"value": score in [-1, 1], "details": {...}}``."""
    import numpy as np
    import torch

    hf_models.require_pytorch("SummaC-ZS")
    model_name = parameters.get("model_name") or DEFAULT_MODEL
    if model_name not in MODELS:
        raise ValueError(
            f"Unknown SummaC-ZS model {model_name!r}; choose one of {sorted(MODELS)}"
        )
    card, revision, entailment, contradiction = MODELS[model_name]

    source_all, source_lang = _sentences(reference)
    source = source_all[:MAX_DOC_SENTS]
    hypotheses, prediction_lang = _sentences(prediction)
    if not source:
        raise ValueError(
            "SummaC-ZS found no reference sentence longer than ten characters; no score was computed"
        )
    if not hypotheses:
        raise ValueError(
            "SummaC-ZS found no prediction sentence longer than ten characters; no score was computed"
        )

    tokenizer, model = hf_models.sequence_classifier(card, revision)
    pairs = [(i, j) for i in range(len(source)) for j in range(len(hypotheses))]
    lengths = [
        len(ids)
        for ids in tokenizer(
            [source[i] for i, _ in pairs], [hypotheses[j] for _, j in pairs], truncation=False
        )["input_ids"]
    ]
    truncated_pairs = sum(length > MAX_INPUT_LENGTH for length in lengths)
    # Batches of pairs of similar length need less padding, which saves a
    # third of the time on long texts; with the attention mask every pair's
    # probabilities are the same as in upstream's order.
    pairs = [pair for _, pair in sorted(zip(lengths, pairs), key=lambda item: item[0])]
    image = np.zeros((2, len(source), len(hypotheses)))
    with torch.no_grad():
        for start in range(0, len(pairs), BATCH_SIZE):
            batch = pairs[start : start + BATCH_SIZE]
            premises = [source[i] for i, _ in batch]
            hypothesis_texts = [hypotheses[j] for _, j in batch]
            inputs = tokenizer(
                premises,
                hypothesis_texts,
                padding=True,
                truncation=True,
                max_length=MAX_INPUT_LENGTH,
                return_tensors="pt",
            )
            probabilities = torch.softmax(model(**inputs).logits, dim=-1)
            for (i, j), row in zip(batch, probabilities.tolist()):
                image[0, i, j] = row[entailment]
                image[1, i, j] = row[contradiction]

    entailment_max = image[0].max(axis=0)
    contradiction_max = image[1].max(axis=0)
    sentence_scores = entailment_max - contradiction_max
    value = float(np.mean(sentence_scores))
    return {
        "value": value,
        "details": {
            "model_name": model_name,
            "model": card,
            "revision": revision,
            "granularity": "sentence",
            "op1": "max",
            "op2": "mean",
            "use_ent": True,
            "use_con": True,
            "reference_sentences": len(source_all),
            "reference_sentences_used": len(source),
            "reference_truncated": len(source_all) > MAX_DOC_SENTS,
            "prediction_sentences": len(hypotheses),
            "sentence_languages": {"reference": source_lang, "prediction": prediction_lang},
            "max_input_length": MAX_INPUT_LENGTH,
            "truncated_pairs": truncated_pairs,
            "sentences": [
                {
                    "sentence": hypotheses[j],
                    "entailment": float(entailment_max[j]),
                    "contradiction": float(contradiction_max[j]),
                    "score": float(sentence_scores[j]),
                }
                for j in range(min(len(hypotheses), MAX_DETAILED_SENTENCES))
            ],
            "backend": "pytorch",
        },
    }


__all__ = ["DEFAULT_MODEL", "MAX_DOC_SENTS", "MODELS", "compute"]
