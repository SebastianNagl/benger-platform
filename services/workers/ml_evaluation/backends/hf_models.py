"""Process-wide cache of the pinned Hugging Face models of the factuality
metrics (FactCC, SummaC-ZS, QAGS) and the spaCy pipeline of QAGS and
Coherence.

Every model is loaded at a pinned revision, on the CPU and in float32, as
its authors evaluated it. The worker image bakes each revision and runs with
``HF_HUB_OFFLINE=1``, so a missing model fails loudly instead of downloading.

Memory: one computation of SummaC-ZS or QAGS peaks at about 2.5 GB of
private memory (the float16 mDeBERTa checkpoint is upcast to float32; mT5's
beam search over a 250k vocabulary), and a cell runs every metric of its
run. Two rules keep a 6 GiB worker pod with two forks (Helm
``workers.concurrency``) from being OOM-killed, which the first end-to-end
run of core 2.120 was:

- :func:`exclusive` lets one fork of a pod compute FactCC, SummaC-ZS or QAGS
  at a time. PyTorch already spreads one computation over every core, so
  this costs little throughput.
- When it ends, :func:`release` drops the models, so a fork never holds the
  models of several metrics next to its embedding models. Reloading takes
  seconds against minutes of compute.

float32 checkpoints are memory-mapped by ``transformers`` and so shared
between forks as page cache.

These metrics run only on PyTorch: ONNX Runtime has no validated path for
them, so a worker that prefers ONNX (ARM64 hosts, or ``BENGER_USE_ONNX``)
refuses them unless ``BENGER_USE_PYTORCH=1`` is set, as BERTScore does.
"""

from __future__ import annotations

import contextlib
import fcntl
import gc
import logging
import os
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterator, Tuple

_cache: Dict[Tuple[str, ...], Any] = {}
_lock = threading.Lock()
logger = logging.getLogger(__name__)

#: Shared by the forks of one worker pod (one container, one /tmp).
LOCK_PATH = os.path.join(tempfile.gettempdir(), "benger-factuality-models.lock")


class MetricUnavailable(RuntimeError):
    """The host cannot compute the metric faithfully; nothing was scored."""


def require_pytorch(metric_label: str) -> None:
    """Raise :class:`MetricUnavailable` when the worker prefers ONNX."""
    from .selector import backend_selector

    if backend_selector._should_use_onnx():
        raise MetricUnavailable(
            f"{metric_label} is computed only on PyTorch; this worker prefers ONNX, "
            "which has no validated path for it. Set BENGER_USE_PYTORCH=1 to run it. "
            "No substitute score was computed."
        )


def cached(key: Tuple[str, ...], load: Callable[[], Any]) -> Any:
    """``load()`` once per ``key`` and process."""
    value = _cache.get(key)
    if value is not None:
        return value
    with _lock:
        value = _cache.get(key)
        if value is None:
            value = load()
            _cache[key] = value
    return value


def release() -> None:
    """Drop the cached Hugging Face models and hand their memory back to the
    system. spaCy pipelines (a few hundred MB, shared by QAGS and Coherence)
    stay cached."""
    with _lock:
        for key in [key for key in _cache if key[0] != "spacy"]:
            del _cache[key]
    gc.collect()
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # pragma: no cover - not glibc
        pass


@contextlib.contextmanager
def exclusive(metric_label: str) -> Iterator[None]:
    """Compute ``metric_label`` while no other fork of this pod computes a
    neural factuality metric, and release the models afterwards. The lock
    is an ``flock``, so a fork that dies drops it, and Celery's time limits
    still interrupt a fork waiting for it."""
    with open(LOCK_PATH, "a") as handle:
        started = time.monotonic()
        fcntl.flock(handle, fcntl.LOCK_EX)
        waited = time.monotonic() - started
        if waited >= 1:
            logger.info("%s waited %.0f s for another fork's factuality models", metric_label, waited)
        try:
            yield
        finally:
            release()
            fcntl.flock(handle, fcntl.LOCK_UN)


def sequence_classifier(name: str, revision: str):
    """``(tokenizer, model)`` of a sequence-pair classifier, in eval mode."""

    def load():
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(name, revision=revision)
        model = AutoModelForSequenceClassification.from_pretrained(name, revision=revision)
        return tokenizer, model.eval()

    return cached(("classifier", name, revision), load)


def seq2seq(name: str, revision: str):
    """``(tokenizer, model)`` of a sequence-to-sequence model, in eval mode."""

    def load():
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(name, revision=revision)
        model = AutoModelForSeq2SeqLM.from_pretrained(name, revision=revision)
        return tokenizer, model.eval()

    return cached(("seq2seq", name, revision), load)


def question_answering(name: str, revision: str):
    """A ``question-answering`` pipeline of an extractive QA model."""

    def load():
        from transformers import AutoModelForQuestionAnswering, AutoTokenizer, pipeline

        tokenizer = AutoTokenizer.from_pretrained(name, revision=revision)
        model = AutoModelForQuestionAnswering.from_pretrained(name, revision=revision)
        return pipeline("question-answering", model=model.eval(), tokenizer=tokenizer, device=-1)

    return cached(("qa", name, revision), load)


#: The German spaCy pipeline (pinned as a wheel in pyproject.toml).
SPACY_GERMAN = "de_core_news_md"


def spacy_german():
    """``de_core_news_md`` with tagger, morphology, lemmatizer, parser and
    NER (QAGS reads entities and noun chunks, Coherence the dependency
    roles and lemmas)."""

    def load():
        import spacy

        return spacy.load(SPACY_GERMAN)

    return cached(("spacy", SPACY_GERMAN), load)


def spacy_version(nlp) -> str:
    return f"{nlp.meta.get('lang')}_{nlp.meta.get('name')}-{nlp.meta.get('version')}"


__all__ = [
    "MetricUnavailable",
    "SPACY_GERMAN",
    "cached",
    "exclusive",
    "question_answering",
    "release",
    "require_pytorch",
    "seq2seq",
    "sequence_classifier",
    "spacy_german",
    "spacy_version",
]
