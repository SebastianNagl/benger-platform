"""Semantic-similarity metric-family computations.

Covers bertscore / moverscore / semantic_similarity. Extracted from
``SampleEvaluator``. Every metric here reads the text as stored (its handler
sets ``wants_raw_values``): the models are cased, and lowercasing changes
what they compute. Method, models and limits:
docs/development/semantic-metrics.md and docs/development/moverscore.md.

``_get_backend_selector`` is imported *lazily* from ``..sample_evaluator``
inside the function bodies so that tests which patch it on
``ml_evaluation.sample_evaluator`` take effect.
"""

from typing import Any

import numpy as np


def bertscore(reference: str, candidate: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """BERTScore (Zhang et al., 2020) via ``bert_score``: ``{"value": F1,
    "details": {precision, recall, f1, hash, truncated, ...}}``."""
    from ..backends import bertscore_impl

    return bertscore_impl.compute(reference, candidate, parameters)


def semantic_similarity(reference: str, prediction: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """Cosine similarity of the two texts' sentence-transformers embeddings
    (Reimers & Gurevych, 2019). ``parameters["model"]`` names the model
    (default ``paraphrase-multilingual-MiniLM-L12-v2``). The model reads only
    its first ``max_seq_length`` tokens; ``details.truncated`` says when a
    text was longer."""
    from ..backends.selector import DEFAULT_EMBEDDING_MODEL
    from ..sample_evaluator import _get_backend_selector

    model_name = parameters.get("model") or DEFAULT_EMBEDDING_MODEL
    backend = _get_backend_selector().get_embedding_backend(model_name)
    emb_ref, emb_pred = backend.encode([reference, prediction])
    similarity = float(
        np.dot(emb_ref, emb_pred)
        / (np.linalg.norm(emb_ref) * np.linalg.norm(emb_pred) + 1e-12)
    )
    max_length = backend.max_seq_length()
    reference_tokens = backend.token_count(reference)
    prediction_tokens = backend.token_count(prediction)
    return {
        "value": similarity,
        "details": {
            "model": model_name,
            "backend": backend.backend_id,
            "max_seq_length": max_length,
            "reference_tokens": reference_tokens,
            "prediction_tokens": prediction_tokens,
            "truncated": reference_tokens > max_length or prediction_tokens > max_length,
        },
    }


def moverscore_computer(parameters):
    from ..sample_evaluator import _get_backend_selector

    selector = _get_backend_selector()
    model = parameters.get("model_name")
    revision = parameters.get("revision")
    return (selector.get_moverscore_computer(model, revision)
            if model is not None or revision is not None else selector.get_moverscore_computer())


def moverscore_options(parameters):
    options = {"n_gram": parameters.get("n_gram", 1),
               "remove_subwords": parameters.get("remove_subwords", True)}
    for key in ("stop_words", "idf_context"):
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
            - lang / model_type / num_layers: BERTScore controls
              (bertscore_impl.resolve_options); scores are always rescaled.
            - model: Semantic Similarity's sentence-transformers model.
            - n_gram / remove_subwords: MoverScore n-gram and WordPiece controls.

    Returns:
        Similarity score. Paper MoverScore can be negative (1 - squared-distance EMD).

    Raises:
        RuntimeError: If required dependencies are not available
    """
    if parameters is None:
        parameters = {}

    gt_str = str(gt)
    pred_str = str(pred)

    if metric_name == "bertscore":
        return float(bertscore(gt_str, pred_str, parameters)["value"])

    elif metric_name == "moverscore":
        # Contextual paper MoverScore (Zhao et al., 2019).
        if not gt_str or not gt_str.strip():
            raise ValueError("MoverScore requires non-empty ground truth text")
        if not pred_str or not pred_str.strip():
            raise ValueError("MoverScore requires non-empty prediction text")
        if len(gt_str.strip()) < 3 or len(pred_str.strip()) < 3:
            raise ValueError("MoverScore requires text longer than 3 characters")

        computer = moverscore_computer(parameters)
        scores = computer.compute_moverscore(
            [gt_str], [pred_str], **moverscore_options(parameters)
        )
        return float(scores[0]) if scores else 0.0

    elif metric_name == "semantic_similarity":
        return float(semantic_similarity(gt_str, pred_str, parameters)["value"])

    raise ValueError(f"Unknown semantic metric: {metric_name}")
