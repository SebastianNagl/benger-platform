"""
ONNX Runtime embedding backend (sentence-transformers ONNX support), used on
ARM64 or with BENGER_USE_ONNX. It runs the same sentence-transformers model
as the PyTorch backend.

BERTScore has no ONNX path: bertscore_impl.py refuses rather than substitute
another score. FactCC, QAGS and Coherence were withdrawn
(docs/development/semantic-metrics.md).

References:
- ONNX Runtime: https://onnxruntime.ai/
- Sentence Transformers ONNX: https://sbert.net/docs/sentence_transformer/usage/efficiency.html
"""

import logging
from typing import List, Optional

import numpy as np

from .base import EmbeddingBackend

logger = logging.getLogger(__name__)


class ONNXEmbeddingBackend(EmbeddingBackend):
    """
    ONNX-based embedding backend using sentence-transformers ONNX support.
    Works natively on ARM64.
    """

    backend_id = "onnx"

    def __init__(self, model_name: str = "paraphrase-multilingual-MiniLM-L12-v2"):
        self.model_name = model_name
        self._model = None
        self._onnx_available: Optional[bool] = None

    def is_available(self) -> bool:
        if self._onnx_available == None:
            try:
                import onnxruntime  # noqa: F401
                from sentence_transformers import SentenceTransformer  # noqa: F401

                self._onnx_available = True
            except ImportError:
                self._onnx_available = False
        return self._onnx_available

    def _get_model(self):
        if self._model == None:
            from sentence_transformers import SentenceTransformer

            # Use ONNX backend - native ARM64 support
            self._model = SentenceTransformer(self.model_name, backend="onnx")
            logger.info(f"Loaded ONNX embedding model: {self.model_name}")
        return self._model

    def encode(self, texts: List[str]) -> np.ndarray:
        """Encode texts to embeddings using ONNX model."""
        model = self._get_model()
        return model.encode(texts, convert_to_numpy=True)
