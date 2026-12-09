"""FactCC (Kryściński, McCann, Xiong and Socher, EMNLP 2020, "Evaluating the
Factual Consistency of Abstractive Text Summarization").

FactCC is a trained classifier, not a formula: English ``bert-base-uncased``
fine-tuned on claim sentences of CNN/DailyMail articles and synthetic
corruptions of them, labelled CORRECT or INCORRECT against the article. This
module runs the authors' model as ported to Hugging Face
(``manueldeprada/FactCC``, whose model card reproduces the paper's test-set
results) exactly as that port and the authors' ``modeling/utils.py`` feed it:

- segment A is the source (the reference text), segment B one claim sentence
  of the prediction, ``[CLS] source [SEP] claim [SEP]``;
- only the source is cut to fit the 512-token input (``only_first``), so the
  claim is always read whole; ``details.source_truncated`` says when the
  source was longer;
- the score of a claim is the softmax probability of the label ``CORRECT``
  (class 0 of the checkpoint), and the score of a prediction is the mean
  over its sentences, since the model was trained and evaluated on single
  claim sentences.

The model is trained on English only. It still runs on any text (users
decide what to score), but on German text its scores are unreliable noise;
each result records the detected language of both texts
(:func:`ml_evaluation.text_units.detect_language`) and, for any text not
recognised as English, a warning that names SummaC-ZS, the multilingual NLI
metric. Sentences are split with the Punkt model of the prediction's
language. docs/development/factuality-metrics.md describes the method and
its limits.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..text_units import detect_language, split_sentences
from . import hf_models

MODEL = "manueldeprada/FactCC"
#: Pinned revision of the checkpoint (worker image bakes exactly this one).
REVISION = "c7b3148015d4ddc263f6e2acb2689e90ac061669"
MAX_LENGTH = 512
LABEL = "CORRECT"
#: Sentence results kept in ``details.sentences`` (long predictions keep
#: their mean over all sentences, but only this many entries are stored).
MAX_DETAILED_SENTENCES = 50


#: The warning a result carries when a text is not recognised as English.
NOT_ENGLISH_WARNING = (
    "FactCC's only checkpoint is an English BERT trained on CNN/DailyMail; on "
    "text that is not English its scores are unreliable. Use SummaC-ZS "
    "(summac_zs), the multilingual NLI consistency metric, for German text."
)


def compute(reference: str, prediction: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """FactCC of ``prediction`` (the claims) against ``reference`` (the
    source): ``{"value": mean P(CORRECT), "details": {...}}``."""
    import torch

    hf_models.require_pytorch("FactCC")
    if not reference.strip():
        raise ValueError("FactCC requires a non-empty reference text")
    if not prediction.strip():
        raise ValueError("FactCC requires a non-empty prediction text")
    languages = {
        "reference": detect_language(reference),
        "prediction": detect_language(prediction),
    }

    claims = split_sentences(prediction, "de" if languages["prediction"] == "de" else "en")
    tokenizer, model = hf_models.sequence_classifier(MODEL, REVISION)
    label_index = int(model.config.label2id[LABEL])

    source_tokens = len(tokenizer.tokenize(reference))
    results: List[Dict[str, Any]] = []
    source_truncated = False
    with torch.no_grad():
        for claim in claims:
            claim_tokens = len(tokenizer.tokenize(claim))
            # [CLS] source [SEP] claim [SEP]: three special tokens.
            room_for_source = MAX_LENGTH - 3 - claim_tokens
            if room_for_source < 1:
                raise ValueError(
                    f"A prediction sentence of {claim_tokens} tokens leaves no room for "
                    f"the source in FactCC's {MAX_LENGTH}-token input; no score was computed"
                )
            source_truncated = source_truncated or source_tokens > room_for_source
            inputs = tokenizer(
                reference,
                claim,
                max_length=MAX_LENGTH,
                truncation="only_first",
                return_tensors="pt",
            )
            probabilities = torch.softmax(model(**inputs).logits, dim=-1)[0]
            results.append({"sentence": claim, "p_correct": float(probabilities[label_index])})

    value = sum(r["p_correct"] for r in results) / len(results)
    return {
        "value": value,
        "details": {
            "model": MODEL,
            "revision": REVISION,
            "score": "mean over prediction sentences of P(CORRECT | reference, sentence)",
            "languages": languages,
            "warning": None
            if all(lang == "en" for lang in languages.values())
            else NOT_ENGLISH_WARNING,
            "sentence_count": len(results),
            "sentences": results[:MAX_DETAILED_SENTENCES],
            "max_length": MAX_LENGTH,
            "source_tokens": source_tokens,
            "source_truncated": source_truncated,
            "backend": "pytorch",
        },
    }


__all__ = ["MODEL", "NOT_ENGLISH_WARNING", "REVISION", "compute"]
