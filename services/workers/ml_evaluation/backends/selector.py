"""
Automatic backend selection based on platform and availability.

Selects ONNX backends on ARM64, PyTorch backends on x86_64.
"""

import logging
import os
import platform
from typing import Dict, Optional

from .base import EmbeddingBackend

logger = logging.getLogger(__name__)

IS_ARM64 = platform.machine().lower() in ('arm64', 'aarch64')

#: Semantic Similarity's default sentence-transformers model.
DEFAULT_EMBEDDING_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"


class BackendSelector:
    """
    Selects optimal backend for the current platform.

    On ARM64: Uses ONNX Runtime (embeddings)
    On x86_64: Uses PyTorch (embeddings); ONNX if BENGER_USE_ONNX set
    """

    _instance = None

    def __new__(cls):
        if cls._instance == None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._embedding_backends: Dict[str, EmbeddingBackend] = {}
        self._moverscore_computer = None

        self._initialized = True
        logger.info(f"BackendSelector initialized for platform: {platform.machine()}")

    def _should_use_onnx(self) -> bool:
        """Check if ONNX should be preferred."""
        # Allow forcing PyTorch backend (bypasses ONNX export which has JIT issues)
        if os.environ.get("BENGER_USE_PYTORCH", "").lower() in ("true", "1", "yes"):
            logger.info("BENGER_USE_PYTORCH set - using PyTorch backend")
            return False
        if IS_ARM64:
            return True
        # Allow forcing ONNX on x86_64 for testing
        return os.environ.get("BENGER_USE_ONNX", "").lower() in ("true", "1", "yes")

    def get_embedding_backend(self, model_name: Optional[str] = None) -> EmbeddingBackend:
        """The embedding backend for a sentence-transformers model, one per
        model name and worker process (ONNX Runtime when preferred and
        installed, else PyTorch)."""
        model_name = model_name or DEFAULT_EMBEDDING_MODEL
        backend = self._embedding_backends.get(model_name)
        if backend is not None:
            return backend

        if self._should_use_onnx():
            from .onnx_backend import ONNXEmbeddingBackend

            backend = ONNXEmbeddingBackend(model_name)
            if backend.is_available():
                self._embedding_backends[model_name] = backend
                logger.info("Using ONNX embedding backend for %s", model_name)
                return backend

        from .torch_backend import TorchEmbeddingBackend

        backend = TorchEmbeddingBackend(model_name)
        if backend.is_available():
            self._embedding_backends[model_name] = backend
            logger.info("Using PyTorch embedding backend for %s", model_name)
            return backend

        raise RuntimeError("No embedding backend available. Install sentence-transformers.")

    def get_moverscore_computer(self, model_name=None, revision=None):
        """Faithful MoverScore always uses native contextual PyTorch."""
        from .moverscore_impl import DEFAULT_MODEL, DEFAULT_REVISION, MoverScoreComputer

        if model_name in (None, DEFAULT_MODEL) and revision in (None, DEFAULT_REVISION):
            if self._moverscore_computer is None:
                self._moverscore_computer = MoverScoreComputer()
            return self._moverscore_computer
        if not hasattr(self, "_moverscore_models"):
            self._moverscore_models = {}
        key = (model_name, revision)
        if key not in self._moverscore_models:
            self._moverscore_models[key] = MoverScoreComputer(model_name or DEFAULT_MODEL, revision=revision)
        return self._moverscore_models[key]



# Global singleton instance
backend_selector = BackendSelector()
