"""
PyTorch embedding backend (sentence-transformers), used on x86_64.

Reference: Reimers & Gurevych (2019) "Sentence-BERT: Sentence Embeddings using
Siamese BERT-Networks". BERTScore runs through bert_score directly
(bertscore_impl.py); FactCC, QAGS and Coherence were withdrawn
(docs/development/semantic-metrics.md).
"""

import logging
from typing import List, Optional

import numpy as np

from .base import EmbeddingBackend

logger = logging.getLogger(__name__)


class TorchEmbeddingBackend(EmbeddingBackend):
    """
    PyTorch-based embedding backend using sentence-transformers.
    Optimal performance on x86_64.
    """

    backend_id = "pytorch"

    def __init__(self, model_name: str = "paraphrase-multilingual-MiniLM-L12-v2"):
        self.model_name = model_name
        self._model = None
        self._torch_available: Optional[bool] = None

    def is_available(self) -> bool:
        if self._torch_available == None:
            try:
                import torch  # noqa: F401
                from sentence_transformers import SentenceTransformer  # noqa: F401

                self._torch_available = True
            except ImportError:
                self._torch_available = False
        return self._torch_available

    def _get_model(self):
        if self._model == None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
            logger.info(f"Loaded PyTorch embedding model: {self.model_name}")
        return self._model

    def encode(self, texts: List[str]) -> np.ndarray:
        """Encode texts to embeddings using PyTorch model."""
        model = self._get_model()
        return model.encode(texts, convert_to_numpy=True)
