"""BERTScore and Semantic Similarity compute what their names claim, on the
text as stored; the withdrawn metrics are never computed.

Until core 2.119 ``SampleEvaluator._normalize_value`` lowercased every string
before the cased models saw it: on the German pair below that cut BERTScore
F1 from 0.377 to 0.304 and Semantic Similarity from 0.804 to 0.653. The real
models run here (the worker image bakes them, HF_HUB_OFFLINE=1) and every
score is compared with the reference implementation called directly on the
cased text. docs/development/semantic-metrics.md describes the methods.
"""

import numpy as np
import pytest
from ml_evaluation import sample_evaluator as se
from ml_evaluation.sample_evaluator import SampleEvaluator

REFERENCE = (
    "Der Käufer K hat gegen den Verkäufer V einen Anspruch auf Übergabe und "
    "Übereignung der Kaufsache gemäß § 433 Abs. 1 S. 1 BGB."
)
PREDICTION = (
    "K kann von V nach § 433 I 1 BGB verlangen, dass V ihm die Sache übergibt "
    "und das Eigentum daran verschafft."
)
# A Gutachten longer than both models' input windows.
LONG = " ".join(
    [
        "Fraglich ist, ob K gegen V einen Anspruch auf Schadensersatz statt der "
        "Leistung aus §§ 280 Abs. 1, 3, 281 Abs. 1 BGB hat."
    ]
    * 30
)


def evaluate(metrics, reference=REFERENCE, prediction=PREDICTION):
    evaluator = SampleEvaluator("cased", {"answer": {"type": "long_text"}}, {})
    return evaluator.evaluate_sample(
        task_id="t",
        field_name="answer",
        ground_truth=reference,
        prediction=prediction,
        metrics_to_compute=metrics,
        annotation_id="a",
    )


# ---------------------------------------------------------------------------
# Real models, cased German fixtures
# ---------------------------------------------------------------------------


def direct_bertscore(reference, candidate):
    from bert_score import score

    p, r, f = score(
        [candidate],
        [reference],
        model_type="bert-base-multilingual-cased",
        num_layers=9,
        lang="de",
        rescale_with_baseline=True,
        verbose=False,
    )
    return float(p[0]), float(r[0]), float(f[0])


def test_bertscore_is_bert_score_on_the_cased_text():
    row = evaluate(["bertscore"])
    result = row["metrics"]["bertscore"]
    p, r, f = direct_bertscore(REFERENCE, PREDICTION)
    assert result["value"] == pytest.approx(f, abs=1e-6)
    details = result["details"]
    assert details["precision"] == pytest.approx(p, abs=1e-6)
    assert details["recall"] == pytest.approx(r, abs=1e-6)
    assert details["f1"] == pytest.approx(f, abs=1e-6)
    assert details["hash"].startswith("bert-base-multilingual-cased_L9_no-idf_version=")
    assert details["hash"].endswith("-rescaled")
    assert details["truncated"] is False
    # The lowercased text scores clearly lower: the stored score is not it.
    lowered = direct_bertscore(REFERENCE.lower(), PREDICTION.lower())[2]
    assert f - lowered > 0.05
    # Rescaled BERTScore has no pass threshold.
    assert row["passed"] is None


def test_bertscore_flags_text_beyond_512_tokens():
    result = evaluate(["bertscore"], reference=LONG, prediction=PREDICTION)["metrics"]["bertscore"]
    details = result["details"]
    assert details["max_length"] == 512
    assert details["reference_tokens"] > 512
    assert details["truncated"] is True


def direct_cosine(model_name, reference, prediction):
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(model_name)
    a, b = model.encode([reference, prediction])
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def test_semantic_similarity_is_the_cosine_of_the_cased_text():
    row = evaluate(["semantic_similarity"])
    result = row["metrics"]["semantic_similarity"]
    model = "paraphrase-multilingual-MiniLM-L12-v2"
    expected = direct_cosine(model, REFERENCE, PREDICTION)
    assert result["value"] == pytest.approx(expected, abs=1e-5)
    assert result["details"]["model"] == model
    assert result["details"]["truncated"] is False
    lowered = direct_cosine(model, REFERENCE.lower(), PREDICTION.lower())
    assert expected - lowered > 0.05


def test_semantic_similarity_flags_text_beyond_its_window():
    details = evaluate(["semantic_similarity"], reference=LONG)["metrics"][
        "semantic_similarity"
    ]["details"]
    assert details["max_seq_length"] == 128
    assert details["reference_tokens"] > 128
    assert details["truncated"] is True


# ---------------------------------------------------------------------------
# Every dispatch route hands the cased-model metrics the stored text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("metric", ["bertscore", "semantic_similarity", "moverscore"])
@pytest.mark.parametrize("registry_hit", [True, False])
def test_every_route_passes_the_stored_text(metric, registry_hit, monkeypatch):
    seen = []

    def helper(self, gt, pred, parameters, **kwargs):
        seen.append((gt, pred))
        return {"value": 0.5, "method": metric, "details": {}, "error": None}

    helper_name = {
        "bertscore": "_bertscore_with_details",
        "semantic_similarity": "_semantic_similarity_with_details",
        "moverscore": "_moverscore_with_details",
    }[metric]
    monkeypatch.setattr(SampleEvaluator, helper_name, helper)
    if not registry_hit:
        import ml_evaluation

        monkeypatch.setattr(ml_evaluation.metric_registry, "get", lambda name: None)
    evaluator = SampleEvaluator("routes", {}, {})
    evaluator._compute_metric_with_details(metric, " Der Käufer ", "Die SACHE", "text", {})
    if registry_hit:
        # The scalar route reaches the helper only through the handler.
        evaluator._compute_metric(metric, " Der Käufer ", "Die SACHE", "text", {})
        assert seen == [(" Der Käufer ", "Die SACHE")] * 2
    else:
        assert seen == [(" Der Käufer ", "Die SACHE")]


def test_unbounded_scores_are_not_averaged_into_the_confidence():
    """Rescaled BERTScore and MoverScore can be negative: they are no 0-1
    confidence input, and a row with only them has no confidence."""
    evaluator = SampleEvaluator("confidence", {}, {})
    assert evaluator._calculate_confidence({"bertscore": -0.4, "accuracy": 0.6}) == pytest.approx(0.6)
    assert evaluator._calculate_confidence({"bertscore": -0.4}) is None
    assert evaluator._calculate_confidence({"moverscore": 0.3, "bertscore": 0.2}) is None
    assert evaluator._calculate_confidence({}) == 0.0


# ---------------------------------------------------------------------------
# Withdrawn and historical-only metrics are never computed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("metric", ["factcc", "qags", "coherence"])
def test_withdrawn_metrics_are_never_computed(metric, monkeypatch):
    def no_backend():
        pytest.fail("A withdrawn metric must not reach any model")

    monkeypatch.setattr(se, "_get_backend_selector", no_backend)
    evaluator = SampleEvaluator("withdrawn", {}, {})
    with pytest.raises(ValueError, match="withdrawn"):
        evaluator._compute_metric_with_details(metric, REFERENCE, PREDICTION, "text", {})
    with pytest.raises(ValueError, match="withdrawn"):
        evaluator._compute_metric(metric, REFERENCE, PREDICTION, "text", {})
    row = evaluate([metric])
    assert row["metrics"] == {metric: None}


@pytest.mark.parametrize(
    "metric", ["bertscore_lowercased_legacy", "semantic_similarity_lowercased_legacy"]
)
def test_lowercased_legacy_labels_are_never_computed(metric):
    evaluator = SampleEvaluator("legacy", {}, {})
    with pytest.raises(ValueError, match="only labels historical results"):
        evaluator._compute_metric_with_details(metric, REFERENCE, PREDICTION, "text", {})
