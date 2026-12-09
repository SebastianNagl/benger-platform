"""BERTScore (Zhang et al., ICLR 2020) through the authors' ``bert_score`` package.

The score is computed by ``bert_score.BERTScorer`` on the text exactly as it
is stored (the cased model sees cased text), with the model, layer, baseline
and IDF choice explicit. No other method is ever reported under the name
BERTScore: when the backend selector prefers ONNX (ARM64 hosts, or
``BENGER_USE_ONNX``) and ``BENGER_USE_PYTORCH`` does not override it, the
computation is refused, because ONNX has no validated BERTScore path.

See docs/development/semantic-metrics.md for the method, defaults and limits.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Tuple

#: Defaults: BERTScore's own choice for German (bert_score.utils.lang2model
#: and model2layers): multilingual cased BERT, layer 9, scores rescaled with
#: the published German Common Crawl baseline, no IDF weighting.
DEFAULT_LANG = "de"
DEFAULT_MODEL = "bert-base-multilingual-cased"
DEFAULT_RESCALE = True
#: IDF is fitted over a reference corpus; one sample is no corpus, so the
#: platform always scores without it (``no-idf`` in the hash).
IDF = False

_scorers: Dict[Tuple[str, int, str, bool], Any] = {}
_lock = threading.Lock()


class BERTScoreUnavailable(RuntimeError):
    """The host cannot compute BERTScore faithfully; nothing was scored."""


def _onnx_preferred() -> bool:
    from .selector import backend_selector

    return backend_selector._should_use_onnx()


def resolve_options(parameters: Dict[str, Any]) -> Dict[str, Any]:
    """The explicit scorer options for saved ``metric_parameters``."""
    from bert_score.utils import model2layers

    model_type = parameters.get("model_type") or DEFAULT_MODEL
    num_layers = parameters.get("num_layers")
    if num_layers is None:
        if model_type not in model2layers:
            raise ValueError(
                f"BERTScore has no default layer for model {model_type!r}; "
                "set num_layers explicitly"
            )
        num_layers = model2layers[model_type]
    return {
        "model_type": model_type,
        "num_layers": int(num_layers),
        "lang": parameters.get("lang") or DEFAULT_LANG,
        "rescale_with_baseline": bool(
            parameters.get("rescale_with_baseline", DEFAULT_RESCALE)
        ),
    }


def get_scorer(options: Dict[str, Any]):
    """One ``BERTScorer`` per option set and worker process: the model is
    loaded once, not per sample."""
    key = (
        options["model_type"],
        options["num_layers"],
        options["lang"],
        options["rescale_with_baseline"],
    )
    scorer = _scorers.get(key)
    if scorer is not None:
        return scorer
    with _lock:
        scorer = _scorers.get(key)
        if scorer is None:
            from bert_score import BERTScorer

            scorer = BERTScorer(
                model_type=options["model_type"],
                num_layers=options["num_layers"],
                lang=options["lang"],
                rescale_with_baseline=options["rescale_with_baseline"],
                idf=IDF,
                device="cpu",
            )
            _scorers[key] = scorer
    return scorer


def _token_count(tokenizer, text: str) -> int:
    """Subword tokens of ``text`` including special tokens, before the
    truncation ``bert_score.utils.sent_encode`` applies (same stripping and
    RoBERTa/GPT-2 prefix space)."""
    from transformers import GPT2Tokenizer, RobertaTokenizer

    sent = text.strip()
    if not sent:
        return len(tokenizer.build_inputs_with_special_tokens([]))
    extra = (
        {"add_prefix_space": True}
        if isinstance(tokenizer, (GPT2Tokenizer, RobertaTokenizer))
        else {}
    )
    return len(tokenizer.encode(sent, add_special_tokens=True, truncation=False, **extra))


def compute(reference: str, candidate: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """BERTScore of ``candidate`` against ``reference``.

    Returns ``{"value": F1, "details": {...}}`` with precision, recall, F1,
    the ``bert_score`` hash and whether either text was cut at the model's
    maximum input length (only the first ``max_length`` tokens are scored).
    """
    if _onnx_preferred():
        raise BERTScoreUnavailable(
            "BERTScore is computed only by the bert_score package on PyTorch; "
            "this worker prefers ONNX, which has no faithful BERTScore path. "
            "Set BENGER_USE_PYTORCH=1 to run it. No substitute score was computed."
        )
    options = resolve_options(parameters)
    scorer = get_scorer(options)
    # BERTScorer.score keeps no state between calls without IDF, so threads
    # of one worker process can share the scorer.
    precision, recall, f1 = scorer.score([candidate], [reference], verbose=False)
    tokenizer = scorer._tokenizer
    max_length = int(tokenizer.model_max_length)
    reference_tokens = _token_count(tokenizer, reference)
    candidate_tokens = _token_count(tokenizer, candidate)
    p, r, f = float(precision[0]), float(recall[0]), float(f1[0])
    return {
        "value": f,
        "details": {
            "precision": p,
            "recall": r,
            "f1": f,
            "hash": scorer.hash,
            "model_type": options["model_type"],
            "num_layers": options["num_layers"],
            "lang": options["lang"],
            "idf": IDF,
            "rescale_with_baseline": options["rescale_with_baseline"],
            "max_length": max_length,
            "reference_tokens": reference_tokens,
            "candidate_tokens": candidate_tokens,
            "truncated": reference_tokens > max_length or candidate_tokens > max_length,
            "backend": "bert_score",
        },
    }
