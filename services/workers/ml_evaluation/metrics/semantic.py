"""Semantic-similarity metric-family computations.

Covers bertscore / moverscore / semantic_similarity. Extracted from
``SampleEvaluator``.

The lazy-loaders (``_get_backend_selector`` / ``_get_sentence_transformer``),
the ``IS_ARM64`` flag, ``bert_score_compute`` and ``st_util`` are imported
*lazily* from ``..sample_evaluator`` inside the function body so that tests
which patch them on ``ml_evaluation.sample_evaluator`` take effect and so we
read the same module-level singletons the orchestrator uses.
"""

from typing import Any

import numpy as np


def bertscore_options(parameters: dict[str, Any]) -> dict[str, Any]:
    """Pass explicit model controls through without changing library defaults."""
    return {
        key: parameters[key]
        for key in ("model_type", "num_layers")
        if key in parameters
    }


def moverscore_computer(parameters, *, legacy=False):
    from ..sample_evaluator import _get_backend_selector

    selector = _get_backend_selector()
    if legacy:
        return selector.get_legacy_word_mover_computer()
    model = parameters.get("model_name")
    revision = parameters.get("revision")
    return (selector.get_moverscore_computer(model, revision)
            if model is not None or revision is not None else selector.get_moverscore_computer())


def moverscore_options(parameters, *, legacy=False):
    options = {"n_gram": parameters.get("n_gram", 1),
               "remove_subwords": parameters.get("remove_subwords", True)}
    if not legacy:
        for key in ("stop_words", "idf_reference_texts", "idf_hypothesis_texts", "idf_context"):
            if key in parameters:
                options[key] = parameters[key]
    return options


def compute_semantic_metric(
    ev, metric_name: str, gt: Any, pred: Any, parameters: dict[str, Any] | None = None
) -> float:
    """
    Compute semantic similarity metrics using neural models.
    NO FALLBACKS - All models must be available for scientific rigor.

    Args:
        metric_name: One of 'bertscore', 'moverscore', 'semantic_similarity'
        gt: Ground truth text
        pred: Predicted text
        parameters: Optional metric-specific parameters
            - lang: Language code for BERTScore (default: 'de')
            - model_type / num_layers: Native BERTScore model controls;
              rejected by the pooled ONNX backend.
            - n_gram / remove_subwords: MoverScore n-gram and WordPiece controls.

    Returns:
        Similarity score. Paper MoverScore can be negative (1 - squared-distance EMD).

    Raises:
        RuntimeError: If required dependencies are not available
    """
    from ..sample_evaluator import (
        IS_ARM64,
        _get_backend_selector,
        _get_sentence_transformer,
        bert_score_compute,
    )

    if parameters is None:
        parameters = {}

    gt_str = str(gt)
    pred_str = str(pred)

    if metric_name == "bertscore":
        # BERTScore - Use backend selector for platform compatibility
        lang = parameters.get("lang", "de")  # Default to German
        options = bertscore_options(parameters)

        if IS_ARM64:
            # Use ONNX backend on ARM64
            selector = _get_backend_selector()
            backend = selector.get_bertscore_backend()
            _precision, _recall, F1 = backend.compute([pred_str], [gt_str], lang=lang, **options)
            return float(F1)
        else:
            # Use original bert-score library on x86_64 for best accuracy
            _precision, _recall, F1 = bert_score_compute(
                [pred_str], [gt_str], lang=lang, rescale_with_baseline=True,
                verbose=False, **options
            )
            return float(F1.mean().item())

    elif metric_name in ("moverscore", "word_mover_legacy"):
        # Contextual paper MoverScore, or the separately named historical metric.
        if not gt_str or not gt_str.strip():
            raise ValueError("MoverScore requires non-empty ground truth text")
        if not pred_str or not pred_str.strip():
            raise ValueError("MoverScore requires non-empty prediction text")
        if len(gt_str.strip()) < 3 or len(pred_str.strip()) < 3:
            raise ValueError("MoverScore requires text longer than 3 characters")

        legacy = metric_name == "word_mover_legacy"
        computer = moverscore_computer(parameters, legacy=legacy)
        scores = computer.compute_moverscore(
            [gt_str], [pred_str], **moverscore_options(parameters, legacy=legacy)
        )
        return float(scores[0]) if scores else 0.0

    elif metric_name == "semantic_similarity":
        # Semantic similarity - Use backend selector for platform compatibility
        if IS_ARM64:
            # Use ONNX backend on ARM64
            selector = _get_backend_selector()
            backend = selector.get_embedding_backend()
            emb_gt = backend.encode([gt_str])[0]
            emb_pred = backend.encode([pred_str])[0]
            # Compute cosine similarity
            similarity = np.dot(emb_gt, emb_pred) / (
                np.linalg.norm(emb_gt) * np.linalg.norm(emb_pred) + 1e-9
            )
            return max(0.0, float(similarity))
        else:
            # Use sentence-transformers on x86_64
            model = _get_sentence_transformer()
            if model is None:
                raise RuntimeError(
                    "Sentence transformer model could not be loaded. "
                    "Ensure sentence-transformers package is installed."
                )
            emb_gt = model.encode(gt_str, convert_to_tensor=True)
            emb_pred = model.encode(pred_str, convert_to_tensor=True)
            # Read st_util off the module now: _get_sentence_transformer()
            # sets it on first load, after the import above bound None.
            from .. import sample_evaluator

            similarity = sample_evaluator.st_util.cos_sim(emb_gt, emb_pred).item()
            return max(0.0, similarity)

    raise ValueError(f"Unknown semantic metric: {metric_name}")
