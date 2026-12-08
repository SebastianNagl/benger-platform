"""
Tests for the semantic metrics with their real models.

Tests MoverScore, BERTScore and Semantic Similarity. Embeddings use the
platform-aware backends (ONNX on ARM64, PyTorch on x86_64); BERTScore runs
only on the bert_score package (PyTorch); POT EMD on all platforms. The
withdrawn FactCC, QAGS and Coherence are never computed
(test_semantic_cased_metrics.py).

Scientific Rigor: All tests verify mathematical correctness with known expected values.
"""

import os
import platform
import sys

import pytest

# Add path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Platform detection
IS_ARM64 = platform.machine().lower() in ('arm64', 'aarch64')


class TestMoverScoreBackendAware:
    """Test MoverScore with platform-appropriate backend.

    Reference: Zhao et al. (2019) "MoverScore: Text Generation Evaluating with
    Contextualized Embeddings and Earth Mover Distance"
    """

    def test_moverscore_perfect_match(self):
        """Test MoverScore returns high score for identical text."""
        from ml_evaluation.backends.selector import backend_selector

        computer = backend_selector.get_moverscore_computer()

        reference = "The contract is legally binding."
        candidate = "The contract is legally binding."

        scores = computer.compute_moverscore(
            [reference, "Ein anderer rechtlicher Sachverhalt."],
            [candidate, "Eine unabhängige Antwort."]
        )
        assert scores[0] > 0.9, f"Perfect match should be > 0.9, got {scores[0]}"

    def test_moverscore_different_text(self):
        """Test MoverScore returns lower score for unrelated text."""
        from ml_evaluation.backends.selector import backend_selector

        computer = backend_selector.get_moverscore_computer()

        reference = "Legal proceedings require documentation."
        candidate = "The weather is sunny today."

        scores = computer.compute_moverscore(
            [reference, "Ein anderer rechtlicher Sachverhalt."],
            [candidate, "Eine unabhängige Antwort."]
        )
        assert scores[0] < 0.8, f"Different text should be < 0.8, got {scores[0]}"

    def test_moverscore_semantic_similarity(self):
        """Test MoverScore captures semantic similarity in paraphrases."""
        from ml_evaluation.backends.selector import backend_selector

        computer = backend_selector.get_moverscore_computer()

        reference = "The lawyer argued the case."
        similar = "The attorney presented legal arguments."
        different = "The weather forecast predicts rain."

        from evaluation.moverscore_corpus import corpus_key, freeze_corpora

        key = corpus_key("paraphrase", "task.reference")
        corpus = {"references": [reference, "A different legal case."], "hypotheses": [similar, different]}
        options = {"idf_context": freeze_corpora({key: corpus}, [{"id": "paraphrase"}])[key]}
        score_similar = computer.compute_moverscore([reference], [similar], **options)[0]
        score_different = computer.compute_moverscore([reference], [different], **options)[0]

        assert (
            score_similar > score_different
        ), f"Paraphrase ({score_similar}) should score higher than unrelated ({score_different})"

    def test_moverscore_german_legal_text(self):
        """Test MoverScore with German legal text."""
        from ml_evaluation.backends.selector import backend_selector

        computer = backend_selector.get_moverscore_computer()

        reference = "Der Vertrag ist gemäß § 433 BGB rechtlich bindend."
        candidate = "Der Vertrag ist gemäß § 433 BGB rechtlich bindend."

        scores = computer.compute_moverscore(
            [reference, "Ein anderer rechtlicher Sachverhalt."],
            [candidate, "Eine unabhängige Antwort."]
        )
        assert scores[0] > 0.9, f"Perfect German match should be > 0.9, got {scores[0]}"


class TestBERTScoreBackendAware:
    """BERTScore (Zhang et al., 2020) through the bert_score package.

    The default is bert_score's own choice for German: multilingual cased
    BERT, layer 9, baseline-rescaled, no IDF. workers-base bakes only that
    model and runs with HF_HUB_OFFLINE=1.
    """

    def test_bertscore_perfect_match(self):
        """Identical text scores F1 1.0 after rescaling."""
        from ml_evaluation.backends import bertscore_impl

        text = "Der Vertrag ist nach § 433 BGB wirksam geschlossen."
        result = bertscore_impl.compute(text, text, {})
        assert result["value"] == pytest.approx(1.0, abs=1e-5)

    def test_bertscore_different_text(self):
        """Unrelated text scores near or below the rescaling baseline."""
        from ml_evaluation.backends import bertscore_impl

        result = bertscore_impl.compute(
            "Das Wetter in München ist heute sonnig.",
            "Der Käufer schuldet dem Verkäufer den Kaufpreis.",
            {},
        )
        assert result["value"] < 0.2


class TestSemanticSimilarityBackendAware:
    """Test semantic similarity with platform-appropriate backend."""

    def test_semantic_similarity_perfect_match(self):
        """Test semantic similarity returns ~1.0 for identical text."""
        import numpy as np
        from ml_evaluation.backends.selector import backend_selector

        backend = backend_selector.get_embedding_backend()

        text = "The contract is valid."
        emb1 = backend.encode([text])[0]
        emb2 = backend.encode([text])[0]

        similarity = np.dot(emb1, emb2) / (np.linalg.norm(emb1) * np.linalg.norm(emb2))
        assert similarity > 0.99, f"Perfect match should be ~1.0, got {similarity}"

    def test_semantic_similarity_different_text(self):
        """Test semantic similarity returns lower score for unrelated text."""
        import numpy as np
        from ml_evaluation.backends.selector import backend_selector

        backend = backend_selector.get_embedding_backend()

        text1 = "Legal proceedings require documentation."
        text2 = "The weather is sunny today."

        emb1 = backend.encode([text1])[0]
        emb2 = backend.encode([text2])[0]

        similarity = np.dot(emb1, emb2) / (np.linalg.norm(emb1) * np.linalg.norm(emb2))
        assert similarity < 0.8, f"Different text should be < 0.8, got {similarity}"


class TestBackendSelection:
    """Test that backend selection works correctly."""

    def test_backend_selector_singleton(self):
        """Test BackendSelector is a singleton."""
        from ml_evaluation.backends.selector import BackendSelector

        s1 = BackendSelector()
        s2 = BackendSelector()
        assert s1 is s2

    def test_platform_detection(self):
        """Test platform is correctly detected."""
        from ml_evaluation.backends.selector import IS_ARM64 as SELECTOR_IS_ARM64

        expected = platform.machine().lower() in ('arm64', 'aarch64')
        assert SELECTOR_IS_ARM64 == expected

    def test_embedding_backend_matches_platform(self):
        """Embedding backend selection follows the platform/env contract on
        every arch — runs everywhere, no skip. The selection mirrors
        ``BackendSelector._should_use_onnx``: ARM64 → ONNX, x86_64 → PyTorch,
        with ``BENGER_USE_ONNX`` forcing ONNX on x86 and ``BENGER_USE_PYTORCH``
        overriding both. Asserting the branch this container actually takes
        (rather than skipping off-ARM64) is what gives the path real coverage.
        """
        import os

        from ml_evaluation.backends.selector import backend_selector

        force_pytorch = os.environ.get("BENGER_USE_PYTORCH", "").lower() in (
            "true",
            "1",
            "yes",
        )
        force_onnx = os.environ.get("BENGER_USE_ONNX", "").lower() in (
            "true",
            "1",
            "yes",
        )
        expect_onnx = (not force_pytorch) and (IS_ARM64 or force_onnx)

        backend = backend_selector.get_embedding_backend()

        if expect_onnx:
            from ml_evaluation.backends.onnx_backend import ONNXEmbeddingBackend

            assert isinstance(backend, ONNXEmbeddingBackend), (
                f"Expected ONNX embedding backend (arm64={IS_ARM64}, "
                f"force_onnx={force_onnx}), got {type(backend).__name__}"
            )
        else:
            from ml_evaluation.backends.torch_backend import TorchEmbeddingBackend

            assert isinstance(backend, TorchEmbeddingBackend), (
                f"Expected PyTorch embedding backend (arm64={IS_ARM64}, "
                f"force_pytorch={force_pytorch}), got {type(backend).__name__}"
            )


class TestSampleEvaluatorIntegration:
    """Integration tests for SampleEvaluator with semantic/factuality metrics."""

    def test_sample_evaluator_moverscore_validation(self):
        """Test SampleEvaluator validates MoverScore inputs."""
        from ml_evaluation.sample_evaluator import SampleEvaluator

        evaluator = SampleEvaluator(
            evaluation_id="test", field_configs={"test_field": {"answer_type": "text"}}
        )

        with pytest.raises(ValueError, match="non-empty"):
            evaluator._compute_semantic_metric("moverscore", "", "some text", {})

        with pytest.raises(ValueError, match="non-empty"):
            evaluator._compute_semantic_metric("moverscore", "some text", "", {})

    def test_sample_evaluator_semantic_similarity(self):
        """Test SampleEvaluator semantic similarity metric."""
        from ml_evaluation.sample_evaluator import SampleEvaluator

        evaluator = SampleEvaluator(
            evaluation_id="test", field_configs={"test_field": {"answer_type": "text"}}
        )

        # Perfect match should be ~1.0
        score = evaluator._compute_semantic_metric(
            "semantic_similarity", "The contract is valid.", "The contract is valid.", {}
        )
        assert score > 0.95, f"Perfect match should be ~1.0, got {score}"

        # Different text should be lower
        score_diff = evaluator._compute_semantic_metric(
            "semantic_similarity", "Legal proceedings.", "Weather forecast.", {}
        )
        assert score_diff < score, "Different text should score lower"
