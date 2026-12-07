"""Saved metric parameters must affect the scores returned by the evaluator.

METEOR's persisted fixtures use hand-worked scores and exact token matches.
ROUGE and BLEU examples isolate their documented matching and smoothing rules.
These tests reject silently computing the default metric for a tuned config.
"""

import json
from pathlib import Path

import pytest
from nltk.translate.meteor_score import meteor_score

from ml_evaluation.sample_evaluator import SampleEvaluator


METEOR_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "meteor_parameters.json").read_text()
)["cases"]


@pytest.fixture
def evaluator():
    return SampleEvaluator(evaluation_id="saved-parameters", field_configs={})


@pytest.mark.parametrize("case", METEOR_CASES, ids=lambda case: case["name"])
def test_meteor_defaults_preserve_stored_scores(evaluator, case):
    reference, prediction = case["reference"], case["prediction"]
    # Pin both old NLTK behavior and the app's implicit and saved defaults to
    # the independently calculated stored score.
    assert meteor_score([reference.lower().split()], prediction.lower().split()) == pytest.approx(
        case["default_score"]
    )
    for parameters in (None, {}, {"alpha": 0.9, "beta": 3, "gamma": 0.5}):
        assert evaluator._compute_metric(
            "meteor", reference, prediction, "text", parameters
        ) == pytest.approx(case["default_score"])


@pytest.mark.parametrize(
    "case,override",
    [(case, override) for case in METEOR_CASES for override in case["overrides"]],
    ids=[
        f"{case['name']}-{','.join(override['parameters'])}"
        for case in METEOR_CASES for override in case["overrides"]
    ],
)
def test_meteor_saved_parameters_change_computed_score(evaluator, case, override):
    assert evaluator._compute_metric(
        "meteor", case["reference"], case["prediction"], "text", override["parameters"]
    ) == pytest.approx(override["score"])


@pytest.mark.parametrize(
    "parameters,expected",
    [
        ({"variant": "rouge1", "use_stemmer": False}, 1.0),
        ({"variant": "rouge2", "use_stemmer": False}, 0.0),
        ({"variant": "rougeL", "use_stemmer": False}, 0.5),
    ],
)
def test_rouge_saved_variant(evaluator, parameters, expected):
    assert evaluator._compute_metric(
        "rouge", "cat dog", "dog cat", "text", parameters
    ) == pytest.approx(expected)


@pytest.mark.parametrize("use_stemmer,expected", [(True, 1.0), (False, 0.0)])
def test_rouge_saved_stemming(evaluator, use_stemmer, expected):
    assert evaluator._compute_metric(
        "rouge", "dogs", "dog", "text", {"variant": "rouge1", "use_stemmer": use_stemmer}
    ) == pytest.approx(expected)


@pytest.mark.parametrize(
    "parameters,expected",
    [
        ({"max_order": 1, "smoothing": "method1"}, 1.0),
        # Reversed tokens: unigram precision 1, smoothed bigram precision .1 or .5.
        ({"max_order": 2, "smoothing": "method1"}, 0.31622776601683794),
        ({"max_order": 2, "smoothing": "method2"}, 0.7071067811865476),
        ({"max_order": 2, "smoothing": "method1", "weights": [1.0, 0.0]}, 1.0),
    ],
)
def test_bleu_saved_order_smoothing_and_weights(evaluator, parameters, expected):
    assert evaluator._compute_metric(
        "bleu", "cat dog", "dog cat", "text", parameters
    ) == pytest.approx(expected)
