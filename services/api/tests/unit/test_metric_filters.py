"""Coverage for the shared metric-key noise filter.

`metric_filters.metric_key_is_real` is the single source of truth used by
the projects-list tally, the leaderboard aggregator, and the worker
recompute path. Drift between these would silently drop or double-count
metrics in tiles.
"""

from __future__ import annotations

import json
from pathlib import Path

from metric_filters import (
    GRADE_POINT_LIFT_BASES,
    blob_awaits_release,
    details_await_release,
    metric_awaits_release,
    metric_key_counts_as_evaluation,
    metric_key_is_real,
    row_awaits_release,
)


class TestNoiseSuffixes:
    def test_real_metric_keys_pass(self):
        for k in ("accuracy", "bleu", "rouge", "llm_judge_falloesung"):
            assert metric_key_is_real(k) == True, k  # noqa: E712

    def test_noise_suffix_keys_filtered(self):
        for k in (
            "accuracy_details",
            "bleu_raw",
            "accuracy_passed",
            "bleu_grade_points",
            "rouge_response",
        ):
            assert metric_key_is_real(k) == False, k  # noqa: E712

    def test_excluded_keys_filtered(self):
        assert metric_key_is_real("raw_score") == False  # noqa: E712
        assert metric_key_is_real("error") == False  # noqa: E712

    def test_empty_or_none_filtered(self):
        assert metric_key_is_real(None) == False  # noqa: E712
        assert metric_key_is_real("") == False  # noqa: E712


class TestRegisteredOverrides:
    def test_llm_judge_falloesung_grade_points_passes(self):
        # Even though the key ends in `_grade_points` (normally a noise
        # suffix), it's a registered displayable sub-metric and must reach
        # the leaderboard aggregator.
        assert metric_key_is_real("llm_judge_falloesung_grade_points") == True  # noqa: E712

    def test_llm_judge_rubric_grade_points_passes(self):
        # The Bewertungsbogen judge writes the same companion next to its
        # rubric score. Without the override a rubric-graded project shows
        # n/a in the Notenpunkte column although every row carries the value.
        assert metric_key_is_real("llm_judge_rubric_grade_points") == True  # noqa: E712

    def test_other_grade_points_keys_still_filtered(self):
        # Override is explicit; unknown `*_grade_points` keys stay filtered.
        assert metric_key_is_real("accuracy_grade_points") == False  # noqa: E712
        assert metric_key_is_real("bleu_grade_points") == False  # noqa: E712


class TestCountsAsEvaluation:
    """`metric_key_counts_as_evaluation` feeds the evaluation tiles. A
    Notenpunkte twin is a second view of its judge call, not a second
    evaluation: counting it showed 49 evaluations on a project with 25."""

    def test_base_metrics_count(self):
        for k in (
            "accuracy",
            "llm_judge_falloesung",
            "llm_judge_rubric",
            "korrektur_falloesung",
            "korrektur_custom",
        ):
            assert metric_key_counts_as_evaluation(k) is True, k

    def test_registered_notenpunkte_twins_do_not_count(self):
        for k in (
            "llm_judge_falloesung_grade_points",
            "llm_judge_rubric_grade_points",
        ):
            # Still a real, displayable metric for the leaderboard column ...
            assert metric_key_is_real(k) is True, k
            # ... but never an evaluation of its own.
            assert metric_key_counts_as_evaluation(k) is False, k

    def test_noise_keys_do_not_count(self):
        for k in (
            "raw_score",
            "error",
            "llm_judge_rubric_passed",
            "korrektur_custom_grade_points",
            "accuracy_details",
            None,
            "",
        ):
            assert metric_key_counts_as_evaluation(k) is False, k

    def test_exact_prod_row_counts_once(self):
        # Key set of an immediate Bewertungsbogen judge row as stored in prod.
        row_keys = [
            "raw_score",
            "llm_judge_rubric",
            "llm_judge_rubric_grade_points",
            "llm_judge_rubric_passed",
        ]
        assert sum(metric_key_counts_as_evaluation(k) for k in row_keys) == 1


class TestGradePointLiftBases:
    def test_bases_are_the_registered_twins_without_suffix(self):
        # The leaderboard SQL lifts `details.grade_points` for exactly these
        # bases; deriving them keeps the SQL and the override list in step.
        assert set(GRADE_POINT_LIFT_BASES) == {
            "llm_judge_falloesung",
            "llm_judge_rubric",
        }
        for base in GRADE_POINT_LIFT_BASES:
            assert metric_key_is_real(f"{base}_grade_points") is True


class TestRowAwaitsRelease:
    @staticmethod
    def _feedback(review=None):
        details = {"feedback_only": True}
        if review is not None:
            details["review"] = review
        return {"llm_judge_feedback": {"value": None, "details": details}}

    def test_a_held_back_feedback_row_waits(self):
        assert row_awaits_release(self._feedback()) is True
        assert row_awaits_release(self._feedback({"status": "draft"})) is True

    def test_a_released_feedback_row_does_not_wait(self):
        assert row_awaits_release(self._feedback({"status": "released"})) is False

    def test_scored_and_odd_rows_do_not_wait(self):
        assert row_awaits_release({"exact_match": 1.0}) is False
        assert row_awaits_release({"llm_judge_falloesung": {"value": 0.7, "details": {}}}) is False
        assert row_awaits_release({}) is False
        assert row_awaits_release(None) is False

    def test_a_regraded_score_row_waits_until_released(self):
        draft = {"status": "draft", "reason": "regrade"}
        unified = {"llm_judge_rubric": {"value": 0.6, "details": {"review": draft}}}
        assert row_awaits_release(unified) is True
        assert row_awaits_release(
            {"llm_judge_rubric": {"value": 0.6, "details": {"review": {"status": "released"}}}}
        ) is False

    def test_a_flat_row_waits_through_its_details_sibling(self):
        draft = {"status": "draft", "reason": "regrade"}
        flat = {"llm_judge_custom": 0.6, "llm_judge_custom_details": {"review": draft}}
        assert row_awaits_release(flat) is True
        assert metric_awaits_release(flat, "llm_judge_custom") is True
        stamped = {"llm_judge_custom": 0.6, "llm_judge_custom_details": {"scheme_fingerprint": "x"}}
        assert row_awaits_release(stamped) is False


class TestReleasePredicates:
    def test_details_await_release(self):
        assert details_await_release({"review": {"status": "draft"}}) is True
        # A review without a status is no release state, unless the result
        # is feedback-only (which waits until a release).
        assert details_await_release({"review": {}}) is False
        assert details_await_release({"feedback_only": True, "review": {}}) is True
        assert details_await_release({"feedback_only": True}) is True
        assert details_await_release({"feedback_only": True, "review": {"status": "released"}}) is False
        assert details_await_release({"rubric_id": "r"}) is False
        assert details_await_release(None) is False

    def test_blob_awaits_release(self):
        draft_score = {"value": 0.6, "details": {"review": {"status": "draft"}}}
        assert blob_awaits_release(draft_score) is True
        assert blob_awaits_release({"value": None, "details": {"feedback_only": True}}) is True
        assert blob_awaits_release({"value": 0.6, "details": {"review": {"status": "released"}}}) is False


def _contract(name: str) -> Path:
    """services/shared/contracts/... in a checkout, /shared/contracts/... in
    the Docker test runner (which mounts services/shared at /shared)."""
    parents = Path(__file__).resolve().parents
    candidates = [parents[3] / "shared"] if len(parents) > 3 else []
    candidates.append(Path("/shared"))
    for shared in candidates:
        file = shared / "contracts" / name
        if file.is_file():
            return file
    raise AssertionError(f"contract {name} not found: mount services/shared at /shared")


def test_semantic_and_factuality_metrics_are_batch_only():
    """No metric of the Semantic or Factuality group runs in a grading on
    submit; the frontend registry mirrors the set through the shared
    contract."""
    from metric_filters import (
        BATCH_ONLY_METRICS,
        FACTUALITY_METRICS,
        SEMANTIC_METRICS,
        is_immediate_eligible,
    )

    contract = json.loads(
        _contract("batch_only_metrics/metrics.json").read_text(encoding="utf-8")
    )["metrics"]
    assert len(contract) == len(set(contract))
    assert set(contract) == BATCH_ONLY_METRICS == SEMANTIC_METRICS | FACTUALITY_METRICS
    assert SEMANTIC_METRICS == {
        "bertscore",
        "moverscore",
        "semantic_similarity",
        "word_mover_legacy",
        "bertscore_lowercased_legacy",
        "semantic_similarity_lowercased_legacy",
    }
    assert FACTUALITY_METRICS == {
        "factcc",
        "summac_zs",
        "qags",
        "coherence",
        "factcc_legacy",
        "qags_legacy",
        "coherence_legacy",
    }
    for metric in sorted(BATCH_ONLY_METRICS):
        assert not is_immediate_eligible(metric), metric


def test_other_automatic_metrics_are_immediate_eligible():
    """Deterministic metrics and LLM judges still run on submit; a person's
    Korrektur never does."""
    from metric_filters import is_immediate_eligible

    for metric in ("bleu", "rouge", "exact_match", "accuracy", "llm_judge_custom", "text_pattern"):
        assert is_immediate_eligible(metric), metric
    assert not is_immediate_eligible("korrektur_falloesung")
    assert not is_immediate_eligible("")
    assert not is_immediate_eligible(None)


def test_historical_labels_only_label_historical_results():
    from metric_filters import (
        HISTORICAL_METRICS,
        historical_metric_message,
        is_historical_metric,
    )

    assert HISTORICAL_METRICS == {
        "word_mover_legacy",
        "bertscore_lowercased_legacy",
        "semantic_similarity_lowercased_legacy",
        "factcc_legacy",
        "qags_legacy",
        "coherence_legacy",
    }
    for metric in HISTORICAL_METRICS:
        assert is_historical_metric(metric)
    for metric in ("moverscore", "bertscore", "semantic_similarity", "factcc", "summac_zs", None):
        assert not is_historical_metric(metric)
    # Each refusal names the metric the label stands for.
    assert historical_metric_message("word_mover_legacy").endswith(
        "select 'moverscore' instead"
    )
    assert historical_metric_message("bertscore_lowercased_legacy").endswith(
        "select 'bertscore' instead"
    )
    assert historical_metric_message(
        "semantic_similarity_lowercased_legacy"
    ).endswith("select 'semantic_similarity' instead")
    assert historical_metric_message("factcc_legacy").endswith("select 'factcc' instead")
    assert historical_metric_message("coherence_legacy").endswith("select 'coherence' instead")


def test_grade_bearing_rows_are_judges_korrektur_and_human_runs():
    """A student's grade comes from the LLM judge or the human Korrektur
    (owner's rule), never from a lexical or semantic metric."""
    from metric_filters import config_has_grade_bearing_metric, row_is_grade_bearing

    assert row_is_grade_bearing({"llm_judge_custom": 0.55, "raw_score": 0.55})
    assert row_is_grade_bearing({"korrektur_falloesung": {"value": 0.7}})
    assert row_is_grade_bearing({"anything": {"value": 0.7}}, run_model_id="human")
    assert not row_is_grade_bearing({"bertscore": {"value": 0.91}})
    assert not row_is_grade_bearing({"bleu": {"value": 0.3}, "raw_score": 0.3})
    assert not row_is_grade_bearing(None)

    judge = {"id": "a", "metric": "llm_judge_custom"}
    bert = {"id": "b", "metric": "bertscore"}
    assert config_has_grade_bearing_metric({"evaluation_configs": [bert, judge]})
    assert not config_has_grade_bearing_metric({"evaluation_configs": [bert]})
    assert not config_has_grade_bearing_metric(
        {"evaluation_configs": [bert, {**judge, "enabled": False}]}
    )
    assert config_has_grade_bearing_metric({"multi_field_evaluations": [bert, judge]})
    assert not config_has_grade_bearing_metric({"multi_field_evaluations": [bert]})
    assert not config_has_grade_bearing_metric(None)


def test_historical_labels_never_run_and_are_never_ranked():
    """The legacy ids of the lowercased BERTScore and Semantic Similarity
    results and of the earlier FactCC, QAGS and Coherence implementations only
    label historical results: no grading on submit dispatches them, and no
    cross-project leaderboard ranks them. The fixed metrics stay ranked."""
    from metric_filters import (
        CROSS_PROJECT_EXCLUDED_METRICS,
        HISTORICAL_METRICS,
        RELABELLED_LEGACY_METRICS,
        is_immediate_eligible,
    )

    assert RELABELLED_LEGACY_METRICS == {
        "bertscore": "bertscore_lowercased_legacy",
        "semantic_similarity": "semantic_similarity_lowercased_legacy",
        "factcc": "factcc_legacy",
        "qags": "qags_legacy",
        "coherence": "coherence_legacy",
    }
    for metric in HISTORICAL_METRICS:
        assert not is_immediate_eligible(metric)
        assert metric in CROSS_PROJECT_EXCLUDED_METRICS
    assert "moverscore" in CROSS_PROJECT_EXCLUDED_METRICS
    for metric in (
        "bertscore",
        "semantic_similarity",
        "factcc",
        "summac_zs",
        "qags",
        "coherence",
        "bleu",
    ):
        assert metric not in CROSS_PROJECT_EXCLUDED_METRICS


def test_imported_results_of_earlier_implementations_are_told_apart_by_their_details():
    """Exports carry no core version: a current result records what produced
    it in its details (the bert_score hash, the sentence-transformers window,
    the FactCC checkpoint revision, the QAGS question model, the entity graph's
    edge count), an earlier one never did. Only the earlier ones move to the
    legacy ids; a failed (None) result stays."""
    from metric_filters import is_current_result, relabel_legacy_results

    cased_bert = {"value": 0.4, "method": "bertscore", "details": {"backend": "bert_score", "hash": "h"}}
    cased_sem = {"value": -0.1, "details": {"max_seq_length": 128, "truncated": True}}
    old_bert = {"value": 0.3, "method": "bertscore", "details": {"backend": "onnx", "lang": "de"}}
    assert is_current_result("bertscore", cased_bert)
    assert is_current_result("semantic_similarity", cased_sem)
    assert not is_current_result("bertscore", old_bert)
    assert not is_current_result("bertscore", 0.3)
    assert not is_current_result("semantic_similarity", {"value": 0.6, "details": {"backend": "pytorch"}})
    assert is_current_result("bleu", 0.2)

    new_factcc = {"value": 0.9, "method": "factcc", "details": {"revision": "c7b3148"}}
    old_factcc = {"value": 0.2, "method": "factcc", "details": {"registered_via": "_LegacyMetricHandler"}}
    new_qags = {"value": 0.8, "details": {"qg_model": "lmqg/mt5-base-dequad-qg"}}
    old_qags = {"value": 1.0, "details": {"min_answer_overlap": 0.5}}
    new_coherence = {"value": 4.2, "details": {"edge_count": 7}}
    old_coherence = {"value": 0.34, "details": {"method_requested": "hybrid"}}
    assert is_current_result("factcc", new_factcc)
    assert not is_current_result("factcc", old_factcc)
    assert is_current_result("qags", new_qags)
    assert not is_current_result("qags", old_qags)
    assert is_current_result("coherence", new_coherence)
    assert not is_current_result("coherence", old_coherence)
    assert is_current_result("summac_zs", {"value": 0.5})

    metrics, moved = relabel_legacy_results(
        {
            "bertscore": old_bert,
            "semantic_similarity": cased_sem,
            "factcc": old_factcc,
            "coherence": new_coherence,
            "bleu": 0.2,
        }
    )
    assert moved == ["bertscore", "factcc"]
    assert metrics == {
        "bertscore_lowercased_legacy": {**old_bert, "method": "bertscore_lowercased_legacy"},
        "semantic_similarity": cased_sem,
        "factcc_legacy": {**old_factcc, "method": "factcc_legacy"},
        "coherence": new_coherence,
        "bleu": 0.2,
    }
    assert relabel_legacy_results(metrics) == (metrics, [])
    assert relabel_legacy_results({"bertscore": None}) == ({"bertscore": None}, [])


def test_run_records_move_only_the_metrics_named():
    from metric_filters import relabel_legacy_record

    record = {
        "answer|bertscore": 0.4,
        "answer|factcc": 0.2,
        "evaluation_configs": [{"id": "f", "metric": "factcc", "display_name": "FactCC"}],
    }
    assert relabel_legacy_record(record, {"factcc"}) == {
        "answer|bertscore": 0.4,
        "answer|factcc_legacy": 0.2,
        "evaluation_configs": [
            {
                "id": "f",
                "metric": "factcc_legacy",
                "display_name": "FactCC, earlier implementation (legacy)",
            }
        ],
    }
    assert relabel_legacy_record(record)["answer|bertscore_lowercased_legacy"] == 0.4


def test_a_config_with_relabelled_results_moves_to_a_new_id():
    from metric_filters import move_relabelled_selection

    saved = {
        "evaluation_configs": [
            {"id": "b", "metric": "bertscore"},
            {"id": "s", "metric": "semantic_similarity"},
            {"id": "x", "metric": "bleu"},
            {"id": "t", "metric": "bertscore"},
            {"id": "t-cased", "metric": "bertscore"},
            {"id": "f", "metric": "factcc"},
            {"id": "q", "metric": "qags"},
            {"id": "c", "metric": "coherence"},
        ]
    }
    moved = move_relabelled_selection(saved, {"b", "x", "t", "f", "q", "c"})
    assert [c["id"] for c in moved["evaluation_configs"]] == [
        "b-cased",
        "s",
        "x",
        "t",
        "t-cased",
        "f-kryscinski2020",
        "q-wang2020",
        "c-entitygraph",
    ]
    assert move_relabelled_selection(saved, set()) is saved


def test_factcc_configs_lose_the_summac_method():
    from metric_filters import without_factcc_method

    saved = {
        "evaluation_configs": [
            {"id": "f", "metric": "factcc", "metric_parameters": {"method": "summac", "x": 1}},
            {"id": "o", "metric": "bleu", "metric_parameters": {"method": "keep"}},
        ]
    }
    cleaned = without_factcc_method(saved)
    assert cleaned["evaluation_configs"][0]["metric_parameters"] == {"x": 1}
    assert cleaned["evaluation_configs"][1]["metric_parameters"] == {"method": "keep"}
    assert without_factcc_method(cleaned) == cleaned


def test_coherence_grades_the_prediction_alone():
    from metric_filters import graded_reference_fields, is_reference_free

    assert is_reference_free("coherence")
    assert graded_reference_fields(
        {"metric": "coherence", "reference_fields": ["task.a", "task.b"]}
    ) == [""]
    assert not is_reference_free("summac_zs")


def test_run_metric_scores_reads_only_a_dict():
    from metric_values import run_metric_scores

    assert run_metric_scores({"bleu": 0.4}) == {"bleu": 0.4}
    assert run_metric_scores(["bertscore", "word_mover_legacy"]) == {}
    assert run_metric_scores(None) == {}
