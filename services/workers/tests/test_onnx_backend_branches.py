"""
Branch-coverage tests for ml_evaluation/backends/onnx_backend.py.

The ONNX embedding backend wraps a downloaded sentence-transformers model. We
DO NOT download or run a real model here: ``is_available()`` is tested by
pre-seeding the cached ``_onnx_available`` flag, and a MagicMock model is
injected onto the lazy-loaded attribute so ``encode`` and the truncation
helpers run through their control flow. BERTScore has no ONNX backend
(bertscore_impl refuses on ONNX hosts); FactCC, QAGS and Coherence were
withdrawn.
"""

import os
import sys
from unittest.mock import MagicMock

import numpy as np

# Ensure workers root is importable (mirrors conftest / deep_coverage)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ============================================================================
# ONNXEmbeddingBackend
# ============================================================================


class TestONNXEmbeddingBackend:
    def _backend(self):
        from ml_evaluation.backends.onnx_backend import ONNXEmbeddingBackend

        return ONNXEmbeddingBackend()

    def test_init_defaults(self):
        b = self._backend()
        assert b.model_name == "paraphrase-multilingual-MiniLM-L12-v2"
        assert b._model is None
        assert b._onnx_available is None

    def test_init_custom_model_name(self):
        from ml_evaluation.backends.onnx_backend import ONNXEmbeddingBackend

        b = ONNXEmbeddingBackend("my-custom-model")
        assert b.model_name == "my-custom-model"

    def test_is_available_returns_bool(self):
        b = self._backend()
        b._onnx_available = None
        result = b.is_available()
        assert isinstance(result, bool)

    def test_is_available_caches_true(self):
        b = self._backend()
        b._onnx_available = True
        assert b.is_available() is True

    def test_is_available_caches_false(self):
        b = self._backend()
        b._onnx_available = False
        assert b.is_available() is False

    def test_get_model_caches_injected(self):
        """If a model is already set, _get_model returns it without reloading."""
        b = self._backend()
        sentinel = MagicMock()
        b._model = sentinel
        assert b._get_model() is sentinel

    def test_encode_delegates_to_model(self):
        b = self._backend()
        mock_model = MagicMock()
        mock_model.encode.return_value = np.array([[0.1, 0.2, 0.3]])
        b._model = mock_model

        out = b.encode(["hello world"])
        mock_model.encode.assert_called_once_with(["hello world"], convert_to_numpy=True)
        assert out.shape == (1, 3)


    def test_backend_id_is_stored_in_details(self):
        assert self._backend().backend_id == "onnx"

    def test_truncation_helpers_read_the_model(self):
        """max_seq_length and the untruncated, cased token count come from the
        loaded model and its tokenizer."""
        b = self._backend()
        mock_model = MagicMock()
        mock_model.max_seq_length = 128
        mock_model.tokenizer.return_value = {"input_ids": [0, 11, 12, 13, 2]}
        b._model = mock_model

        assert b.max_seq_length() == 128
        assert b.token_count("Der Käufer K") == 5
        mock_model.tokenizer.assert_called_once_with(
            "Der Käufer K", add_special_tokens=True, truncation=False
        )
