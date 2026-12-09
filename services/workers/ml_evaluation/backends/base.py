"""
Base backend interfaces for evaluation metrics.

Allows switching between ONNX and PyTorch implementations based on platform.
"""

from abc import ABC, abstractmethod
from typing import List

import numpy as np


class EmbeddingBackend(ABC):
    """Abstract base for text embedding backends (a sentence-transformers
    model run on PyTorch or ONNX Runtime)."""

    model_name: str
    #: Stored in a result's ``details.backend`` ("pytorch" or "onnx").
    backend_id: str

    @abstractmethod
    def encode(self, texts: List[str]) -> np.ndarray:
        """
        Encode texts to embeddings.

        Args:
            texts: List of text strings to encode

        Returns:
            numpy array of shape [len(texts), embedding_dim]
        """

    @abstractmethod
    def is_available(self) -> bool:
        """Check if this backend is available."""

    @abstractmethod
    def _get_model(self):
        """The loaded ``SentenceTransformer``."""

    def max_seq_length(self) -> int:
        """Tokens the model reads; ``encode`` drops every token after it."""
        return int(self._get_model().max_seq_length)

    def token_count(self, text: str) -> int:
        """Tokens of ``text`` including special tokens, before truncation."""
        tokenizer = self._get_model().tokenizer
        return len(tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"])
