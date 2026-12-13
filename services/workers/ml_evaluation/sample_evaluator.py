"""
Per-Sample Evaluation Utility

Evaluates individual samples and stores detailed per-sample results for drill-down analysis.
Issue #763: Per-sample evaluation results and visualization dashboard

SCIENTIFIC RESEARCH PLATFORM - All metrics use established, citable implementations.
NO FALLBACKS - All required dependencies must be installed.

Implements all 44 metrics from EvaluationMethodSelector:
- Classification: exact_match, accuracy, precision, recall, f1, cohen_kappa, confusion_matrix
- Multi-label: jaccard, hamming_loss, subset_accuracy, token_f1
- Regression: mae, rmse, mape, r2, correlation
- Ranking: weighted_kappa, spearman_correlation, kendall_tau, ndcg, map
- Lexical: bleu, rouge, meteor, chrf, edit_distance
- Semantic: bertscore, moverscore, semantic_similarity
- Factuality: factcc, summac_zs, qags; discourse: coherence
- Structured: json_accuracy, schema_validation, field_accuracy
- Span: span_exact_match, iou, partial_match, boundary_accuracy
- Hierarchical: hierarchical_f1, path_accuracy, lca_accuracy
"""

import logging
import platform
import time
import uuid
from typing import Any, Dict, List, Optional

# Platform detection for backend selection
IS_ARM64 = platform.machine().lower() in ('arm64', 'aarch64')

# NLTK imports - REQUIRED for BLEU and METEOR
import nltk

# =============================================================================
# REQUIRED DEPENDENCIES - All imports must succeed for scientific rigor
# =============================================================================


NLTK_AVAILABLE = True
try:
    nltk.data.find('corpora/wordnet')
except LookupError:
    nltk.download('wordnet', quiet=True)
    nltk.download('omw-1.4', quiet=True)

# Catch both LookupError (not found) and BadZipFile (corrupted data)
import zipfile


def _ensure_nltk_data(resource: str, packages: list):
    """Ensure NLTK data is available, downloading if missing or corrupted."""
    try:
        nltk.data.find(resource)
    except (LookupError, zipfile.BadZipFile, Exception):
        for pkg in packages:
            nltk.download(pkg, quiet=True)


_ensure_nltk_data('tokenizers/punkt', ['punkt'])
_ensure_nltk_data('tokenizers/punkt_tab', ['punkt_tab'])

# ROUGE / SacreBLEU / scikit-learn / scipy / jsonschema availability markers.
# The concrete imports now live in the per-metric modules that actually use
# them (post-decomposition); these flags stay as the module-level capability
# assertions other code historically branched on.
ROUGE_AVAILABLE = True
SACREBLEU_AVAILABLE = True
SKLEARN_AVAILABLE = True
SCIPY_AVAILABLE = True
JSONSCHEMA_AVAILABLE = True

# Heavy ML libs (bert_score, sentence-transformers, transformers, torch,
# spaCy) are imported LAZILY, never at module top: every neural metric loads
# them inside its backend module (backends/bertscore_impl.py,
# backends/torch_backend.py, backends/moverscore_impl.py and the factuality
# backends through backends/hf_models.py). Rationale: `import tasks` must stay
# cheap (~1.7s, no ML). The beat scheduler and the api import the Celery app
# but never compute neural metrics; an eager ~7s/500Mi ML load here overruns
# the beat's 384Mi memory limit and the worker probes, and slows every deploy
# (guarded by tests/test_tasks_import_lightness.py).
BERTSCORE_AVAILABLE = True

# Backend selector for platform-aware metric computation (MoverScore via POT)
_backend_selector = None


def _get_backend_selector():
    """Lazy load backend selector for platform-aware metric computation."""
    global _backend_selector
    if _backend_selector is None:
        from .backends.selector import backend_selector

        _backend_selector = backend_selector
    return _backend_selector


logger = logging.getLogger(__name__)

#: Metrics without a pass rule: their rows carry ``passed = None`` and count
#: toward neither passed nor failed samples. MoverScore (1 - EMD) and
#: baseline-rescaled BERTScore can be negative and have no defined pass
#: threshold; FactCC, SummaC-ZS, QAGS and Coherence define none in their
#: papers (SummaC-ZS spans -1..1, Coherence is unbounded above).
NO_PASS_RULE_METRICS = frozenset(
    {"moverscore", "bertscore", "factcc", "summac_zs", "qags", "coherence"}
)

#: Metrics whose models read cased text: they always receive the values as
#: stored, never the lowercased comparison form of ``_normalize_value``, on
#: every dispatch route (their handlers also set ``wants_raw_values``).
#: Lowercasing German text changes what these models compute, and the
#: factuality metrics' language check, sentence splitter and parser read
#: casing too.
RAW_TEXT_METRICS = frozenset(
    {"bertscore", "semantic_similarity", "moverscore", "factcc", "summac_zs", "qags", "coherence"}
)


def _refuse_uncomputed(metric_name: str) -> None:
    """Raise for a metric id that only labels historical results
    (``metric_filters.HISTORICAL_METRICS``). The API never dispatches one;
    this keeps a stale caller from computing it anyway."""
    from metric_filters import HISTORICAL_METRICS, historical_metric_message

    if metric_name in HISTORICAL_METRICS:
        raise ValueError(historical_metric_message(metric_name))


# Per-metric-family computation modules. Each function takes the evaluator
# instance (``ev``) as its first parameter; the thin method shims on
# ``SampleEvaluator`` below delegate into them. The metrics modules only
# lazy-import back from this module inside their function bodies, so these
# top-of-file imports do not create a load-time import cycle.
from .metrics import (  # noqa: E402
    classification as _m_classification,
    factuality as _m_factuality,
    hierarchical as _m_hierarchical,
    lexical as _m_lexical,
    ranking as _m_ranking,
    semantic as _m_semantic,
    span as _m_span,
    structured as _m_structured,
)


class SampleEvaluator:
    """
    Evaluates individual samples and creates detailed per-sample result records.

    This class bridges the gap between aggregate evaluation metrics and per-sample
    performance tracking, enabling drill-down analysis and visualization.
    """

    def __init__(
        self,
        evaluation_id: str,
        field_configs: Dict[str, Any],
        metric_parameters: Optional[Dict[str, Dict[str, Any]]] = None,
    ):
        """
        Initialize sample evaluator.

        Args:
            evaluation_id: ID of the parent evaluation
            field_configs: Dict mapping field names to their evaluation configuration
            metric_parameters: Optional dict mapping field_name -> {metric_name -> parameters}
        """
        self.evaluation_id = evaluation_id
        self.field_configs = field_configs
        self.metric_parameters = metric_parameters or {}

    def evaluate_sample(
        self,
        task_id: str,
        field_name: str,
        ground_truth: Any,
        prediction: Any,
        metrics_to_compute: List[str],
        generation_id: Optional[str] = None,
        annotation_id: Optional[str] = None,
        parse_status: Optional[str] = None,
        allow_unparsed: bool = False,
        task_data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate a single sample and return detailed results.

        Args:
            task_id: ID of the task being evaluated
            field_name: Name of the field being evaluated
            ground_truth: Ground truth value
            prediction: Predicted value
            metrics_to_compute: List of metrics to compute
            generation_id: Optional ID of the generation that produced the prediction
            annotation_id: Optional ID of the annotation that produced the prediction
                (for human annotation evaluation — skips parse_status check)
            parse_status: Optional parse status of the generation (for LLM responses)
            allow_unparsed: If True, allows evaluation of generations with failed parse status
                (useful when using raw response_content for LLM Judge evaluations)
            task_data: The task's data, for handlers that read it
                (``uses_task_data``, e.g. text pattern literals)

        Returns:
            Dictionary containing per-sample results ready for database storage

        Raises:
            ValueError: If attempting to evaluate unparsed generation without allow_unparsed=True
        """
        start_time = time.time()
        # A metric without a pass rule leaves ``passed`` unset (None).
        has_pass_rule = any(m not in NO_PASS_RULE_METRICS for m in metrics_to_compute)

        # Verify that generation has been successfully parsed (unless allow_unparsed is set)
        # Skip check for annotation-based evaluation (annotations are always valid)
        if generation_id is not None and annotation_id is None and parse_status != "success" and not allow_unparsed:
            error_msg = (
                f"Cannot evaluate generation {generation_id} with parse_status='{parse_status}'. "
                "Only generations with parse_status='success' can be evaluated. "
                "Please ensure the generation response has been parsed before evaluation."
            )
            logger.error(error_msg)
            raise ValueError(error_msg)

        try:
            # Get field configuration
            field_config = self.field_configs.get(field_name, {})
            answer_type = field_config.get("type", "unknown")

            # Compute metrics for this sample
            sample_metrics = {}
            passed = True if has_pass_rule else None
            # A metric without a pass rule cannot signal failure through
            # passed, so its failure becomes an error row with the cause
            # (for example FactCC refusing German text).
            no_rule_errors = []

            for metric_name in metrics_to_compute:
                try:
                    # Get parameters for this metric
                    field_params = self.metric_parameters.get(field_name, {})
                    metric_params = field_params.get(metric_name, {})

                    # Phase 2: persist the rich result dict so audit-trail
                    # consumers see provenance (sub-method used, backend,
                    # fallback reasons). Bare-float consumers extract the
                    # number via ml_evaluation.extract_value at read time.
                    # task_data only when there is some, so overrides of
                    # _compute_metric_with_details with the older signature
                    # keep working.
                    extra = {"task_data": task_data} if task_data is not None else {}
                    metric_result = self._compute_metric_with_details(
                        metric_name,
                        ground_truth,
                        prediction,
                        answer_type,
                        metric_params,
                        **extra,
                    )
                    sample_metrics[metric_name] = metric_result

                    # Check if this metric indicates failure
                    # (e.g., exact_match = 0, or score below threshold)
                    primary_value = metric_result.get("value")
                    if isinstance(primary_value, dict):
                        primary_key = metric_result.get("primary_metric_key") or next(
                            iter(primary_value), None
                        )
                        primary_value = (
                            primary_value.get(primary_key)
                            if primary_key
                            else None
                        )
                    if (metric_name not in NO_PASS_RULE_METRICS
                            and self._is_failure_metric(metric_name, primary_value)):
                        passed = False

                except Exception as e:
                    logger.warning(
                        f"Failed to compute metric {metric_name} for sample {task_id}: {e}"
                    )
                    sample_metrics[metric_name] = None
                    if metric_name in NO_PASS_RULE_METRICS:
                        no_rule_errors.append(f"{metric_name}: {e}")

            processing_time_ms = int((time.time() - start_time) * 1000)

            # Calculate confidence score based on metrics
            confidence_score = self._calculate_confidence(sample_metrics)

            return {
                "id": str(uuid.uuid4()),
                "evaluation_id": self.evaluation_id,
                "task_id": task_id,
                "generation_id": generation_id,
                "field_name": field_name,
                "answer_type": answer_type,
                "ground_truth": self._serialize_value(ground_truth),
                "prediction": self._serialize_value(prediction),
                "metrics": sample_metrics,
                "passed": False if no_rule_errors else passed,
                "confidence_score": confidence_score,
                "error_message": "; ".join(no_rule_errors) or None,
                "processing_time_ms": processing_time_ms,
            }

        except Exception as e:
            logger.error(f"Error evaluating sample {task_id}: {e}")
            processing_time_ms = int((time.time() - start_time) * 1000)

            return {
                "id": str(uuid.uuid4()),
                "evaluation_id": self.evaluation_id,
                "task_id": task_id,
                "generation_id": generation_id,
                "field_name": field_name,
                "answer_type": "error",
                "ground_truth": self._serialize_value(ground_truth),
                "prediction": self._serialize_value(prediction),
                "metrics": {},
                "passed": False if has_pass_rule else None,
                "confidence_score": 0.0,
                "error_message": str(e),
                "processing_time_ms": processing_time_ms,
            }

    def _compute_metric(
        self,
        metric_name: str,
        ground_truth: Any,
        prediction: Any,
        answer_type: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> float:
        """
        Compute a single metric for a sample.

        Args:
            metric_name: Name of the metric to compute
            ground_truth: Ground truth value
            prediction: Predicted value
            answer_type: Type of answer being evaluated
            parameters: Optional metric-specific parameters (uses defaults if None)

        Returns:
            Metric value as float
        """
        if parameters is None:
            parameters = {}
        _refuse_uncomputed(metric_name)

        # Normalize values for comparison (not for the cased-model metrics)
        if metric_name in RAW_TEXT_METRICS:
            gt, pred = ground_truth, prediction
        else:
            gt = self._normalize_value(ground_truth, answer_type)
            pred = self._normalize_value(prediction, answer_type)

        # Phase 4: registry-first dispatch.
        #
        # If a handler is registered for this metric (platform built-in or
        # extended-registered via `register_metric_handlers`), let it own
        # the computation. Handlers return the standard result dict;
        # this method preserves its legacy ``-> float`` signature by
        # extracting the primary value via ``extract_value``.
        #
        # Adapters use ``_compute_metric_legacy`` to reach the if/elif
        # chain below directly (no recursion).
        from . import extract_value, metric_registry

        _handler = metric_registry.get(metric_name)
        if _handler is not None:
            # Core 2.42: a handler of a package that is inactive for this
            # task's caller/project is not run (raises ExtensionInactive,
            # which the cell turns into an error result).
            metric_registry.ensure_owner_active(metric_name)
            if getattr(_handler, "wants_raw_values", False):
                gt, pred = ground_truth, prediction
            try:
                _result = _handler.compute(gt, pred, answer_type, parameters)
                _value = extract_value(_result)
                return float(_value if _value is not None else 0.0)
            except NotImplementedError:
                # Some handlers (e.g. extended Falllösung) are presence
                # flags only — the real compute happens in a different
                # call site. Fall through to the legacy chain below; if
                # the metric isn't there either, the bottom branch raises.
                pass

        return self._compute_metric_legacy(
            metric_name, gt, pred, answer_type, parameters
        )

    def _compute_metric_legacy(
        self,
        metric_name: str,
        gt: Any,
        pred: Any,
        answer_type: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> float:
        """Direct dispatch into the if/elif chain — no registry lookup.

        Used by :class:`builtin_handlers._LegacyMetricHandler` to wrap
        bare-float compute paths into the standard registry shape without
        recursing through ``_compute_metric``.
        """
        if parameters is None:
            parameters = {}

        # ===== EXACT MATCH =====
        if metric_name == "exact_match":
            return 1.0 if gt == pred else 0.0

        # ===== CLASSIFICATION METRICS =====
        elif metric_name == "accuracy":
            return 1.0 if gt == pred else 0.0

        elif metric_name == "precision":
            return self._compute_classification_metric("precision", gt, pred, parameters)

        elif metric_name == "recall":
            return self._compute_classification_metric("recall", gt, pred, parameters)

        elif metric_name == "f1":
            return self._compute_classification_metric("f1", gt, pred, parameters)

        elif metric_name == "cohen_kappa":
            return self._compute_classification_metric("cohen_kappa", gt, pred, parameters)

        elif metric_name == "confusion_matrix":
            # For single sample, return 1.0 if correct, 0.0 if not
            return 1.0 if gt == pred else 0.0

        # ===== MULTI-LABEL/SET METRICS =====
        elif metric_name == "jaccard":
            return self._compute_set_metric("jaccard", gt, pred)

        elif metric_name == "hamming_loss":
            return self._compute_set_metric("hamming_loss", gt, pred)

        elif metric_name == "subset_accuracy":
            return self._compute_set_metric("subset_accuracy", gt, pred)

        elif metric_name == "token_f1":
            return self._compute_token_f1(gt, pred)

        # ===== REGRESSION METRICS =====
        elif metric_name in ["mae", "rmse", "mape"]:
            return self._compute_numeric_metric(metric_name, gt, pred)

        elif metric_name == "r2":
            return self._compute_numeric_metric("r2", gt, pred)

        elif metric_name == "correlation":
            return self._compute_numeric_metric("correlation", gt, pred)

        # ===== RANKING METRICS =====
        elif metric_name == "weighted_kappa":
            return self._compute_ranking_metric("weighted_kappa", gt, pred, parameters)

        elif metric_name == "spearman_correlation":
            return self._compute_ranking_metric("spearman", gt, pred, parameters)

        elif metric_name == "kendall_tau":
            return self._compute_ranking_metric("kendall", gt, pred, parameters)

        elif metric_name == "ndcg":
            return self._compute_ranking_metric("ndcg", gt, pred, parameters)

        elif metric_name == "map":
            return self._compute_ranking_metric("map", gt, pred, parameters)

        # ===== TEXT SIMILARITY METRICS =====
        elif metric_name in ["bleu", "rouge", "edit_distance", "meteor", "chrf"]:
            return self._compute_text_similarity(metric_name, gt, pred, parameters)

        # ===== SEMANTIC SIMILARITY METRICS =====
        elif metric_name == "bertscore":
            return self._compute_semantic_metric("bertscore", gt, pred, parameters)

        elif metric_name == "moverscore":
            return self._compute_semantic_metric("moverscore", gt, pred, parameters)

        elif metric_name == "semantic_similarity":
            return self._compute_semantic_metric("semantic_similarity", gt, pred, parameters)

        # ===== FACTUALITY & COHERENCE METRICS =====
        elif metric_name in _m_factuality.FACTUALITY_METRIC_IDS:
            return float(self._factuality_with_details(metric_name, gt, pred, parameters)["value"])

        # ===== STRUCTURED DATA METRICS =====
        elif metric_name == "json_accuracy":
            return self._compute_structured_metric("json_accuracy", gt, pred, parameters)

        elif metric_name == "schema_validation":
            return self._compute_structured_metric("schema_validation", gt, pred, parameters)

        # ===== SPAN/SEQUENCE METRICS =====
        elif metric_name == "span_exact_match":
            return self._compute_span_metric("exact_match", gt, pred)

        elif metric_name == "iou":
            return self._compute_span_metric("iou", gt, pred)

        # ===== HIERARCHICAL METRICS =====
        elif metric_name == "hierarchical_f1":
            return self._compute_hierarchical_metric("hierarchical_f1", gt, pred, parameters)

        # ===== SPECIALIZED NLP METRICS =====
        elif metric_name == "field_accuracy":
            return self._compute_field_accuracy(gt, pred, parameters)

        elif metric_name == "partial_match":
            return self._compute_partial_match(gt, pred, parameters)

        elif metric_name == "boundary_accuracy":
            return self._compute_boundary_accuracy(gt, pred, parameters)

        elif metric_name == "path_accuracy":
            return self._compute_path_accuracy(gt, pred, parameters)

        elif metric_name == "lca_accuracy":
            return self._compute_lca_accuracy(gt, pred, parameters)

        # Korrektur (Standard Falllösung / Classic) is HUMAN-graded. The
        # actual score is written by the API when a corrector submits;
        # the worker only sees the metric name in the dispatch loop and
        # has nothing to compute. Returning 0/1 from "exact match" was
        # nonsensical and pollutes logs. Treat as a no-op (NaN-safe 0).
        elif metric_name.startswith("korrektur_"):
            logger.debug(
                f"Metric {metric_name} is human-graded; worker dispatch is a no-op"
            )
            return 0.0

        # Phase 6.6: fail loud on unknown metrics. Previously this branch
        # silently fell back to exact-match scoring, which is exactly the
        # kind of unobservable benchmark corruption the academic-rigor
        # overhaul is eliminating: a typo in evaluation_config silently
        # produced a 0/1 number instead of erroring. Surfacing the error
        # at run time means a misconfigured project fails clearly and
        # visibly, not in a paper.
        else:
            raise ValueError(
                f"Unknown metric: {metric_name!r}. No handler is registered "
                "for this metric and no built-in branch exists. If this is "
                "an extended-only metric (e.g. llm_judge_falloesung), check "
                "that benger_extended is loaded and register_metric_handlers "
                "fired at worker startup."
            )

    # ------------------------------------------------------------------
    # Phase 2: dict-returning entry point with full provenance.
    # ------------------------------------------------------------------
    #
    # Callers that want the audit trail (the ones persisting into
    # ``TaskEvaluation.metrics``) call ``_compute_metric_with_details``;
    # callers that only need a number stay on ``_compute_metric``.
    #
    # The model-backed metrics (FactCC, SummaC-ZS, QAGS, Coherence,
    # MoverScore, BERTScore, Semantic Similarity) get dedicated helpers
    # below that record the models, revisions, backend and truncation
    # behind the score.
    #
    # Other metrics fall through to ``_compute_metric`` and have their
    # bare-float result wrapped in the standard shape with
    # ``details: {"legacy_path": True}``. Phase 4 walks each into a
    # registered handler so the wrapper goes away.
    def _compute_metric_with_details(
        self,
        metric_name: str,
        ground_truth: Any,
        prediction: Any,
        answer_type: str,
        parameters: Optional[Dict[str, Any]] = None,
        task_data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if parameters is None:
            parameters = {}
        _refuse_uncomputed(metric_name)

        if metric_name in RAW_TEXT_METRICS:
            gt, pred = ground_truth, prediction
        else:
            gt = self._normalize_value(ground_truth, answer_type)
            pred = self._normalize_value(prediction, answer_type)

        # 1. Registry first — handlers own their full result dict.
        from . import metric_registry

        handler = metric_registry.get(metric_name)
        if handler is not None:
            # Core 2.42: an inactive owning package yields a feature_disabled
            # result instead of a computed value.
            disabled = metric_registry.disabled_result(metric_name)
            if disabled is not None:
                disabled["method"] = metric_name
                return disabled
            # A handler that sets ``wants_raw_values`` sees the values as
            # stored (a regex code must not see lower-cased text); one that
            # sets ``uses_task_data`` also receives the task's data.
            if getattr(handler, "wants_raw_values", False):
                gt, pred = ground_truth, prediction
            if getattr(handler, "uses_task_data", False):
                return handler.compute(gt, pred, answer_type, parameters, task_data=task_data)
            return handler.compute(gt, pred, answer_type, parameters)

        # 2. Korrektur metrics are human-graded; never compute in worker.
        if metric_name.startswith("korrektur_"):
            return {
                "value": 0.0,
                "method": metric_name,
                "details": {
                    "human_graded": True,
                    "skipped": True,
                    "reason": (
                        "Korrektur metrics are written by the API at human-grade "
                        "time, not computed by the worker."
                    ),
                },
                "error": None,
            }

        # 3. Targeted provenance helpers for known silent-fallback metrics.
        if metric_name in _m_factuality.FACTUALITY_METRIC_IDS:
            return self._factuality_with_details(metric_name, gt, pred, parameters)
        if metric_name == "moverscore":
            return self._moverscore_with_details(gt, pred, parameters)
        if metric_name == "bertscore":
            return self._bertscore_with_details(gt, pred, parameters)
        if metric_name == "semantic_similarity":
            return self._semantic_similarity_with_details(gt, pred, parameters)

        # 4. Fall through to the legacy if/elif chain via the registry
        # adapter. Phase 4 registers a handler for every platform metric;
        # the registry path above should normally take it. This branch
        # is a safety net for any metric that's not yet in the registry
        # (none today, but the explicit fallback keeps the contract).
        legacy_value = self._compute_metric_legacy(
            metric_name, gt, pred, answer_type, parameters
        )
        return {
            "value": float(legacy_value) if legacy_value is not None else 0.0,
            "method": metric_name,
            "details": {
                "legacy_path": True,
                "parameters_applied": dict(parameters) if parameters else {},
            },
            "error": None,
        }

    # ---- Provenance helpers (Phase 2 in-place annotation) -----------

    def _factuality_with_details(
        self, metric_name: str, gt: Any, pred: Any, parameters: Dict[str, Any]
    ) -> Dict[str, Any]:
        """FactCC, SummaC-ZS, QAGS or Coherence on the text as stored, with
        the models, revisions, language and truncation in ``details``
        (metrics/factuality.py)."""
        return _m_factuality.compute(metric_name, gt, pred, parameters)

    def _moverscore_with_details(
        self, gt: Any, pred: Any, parameters: Dict[str, Any]
    ) -> Dict[str, Any]:
        """MoverScore with audit trail. The prior code returned 0.0 silently
        when the backend produced an empty result, indistinguishable from
        a genuine 0. Now we surface the empty-output case explicitly."""
        gt_str = str(gt)
        pred_str = str(pred)
        if not gt_str.strip():
            raise ValueError("MoverScore requires non-empty ground truth text")
        if not pred_str.strip():
            raise ValueError("MoverScore requires non-empty prediction text")
        if len(gt_str.strip()) < 3 or len(pred_str.strip()) < 3:
            raise ValueError("MoverScore requires text longer than 3 characters")

        n_gram = parameters.get("n_gram", 1)
        remove_subwords = parameters.get("remove_subwords", True)

        from .backends.moverscore_impl import DEFAULT_MODEL, REFERENCE_COMMIT
        from .metrics.semantic import moverscore_computer, moverscore_options

        computer = moverscore_computer(parameters)
        scores = computer.compute_moverscore(
            [gt_str], [pred_str], **moverscore_options(parameters)
        )
        details = {
            "n_gram": n_gram, "remove_subwords": remove_subwords,
            "backend_returned_scores": bool(scores),
            "model_name": parameters.get("model_name", DEFAULT_MODEL),
            "model_revision": getattr(computer, "revision", None),
            "checkpoint_sha256": getattr(computer, "checkpoint_sha256", None),
            "reference_commit": REFERENCE_COMMIT,
            "layers": "last-five-normalized-min-mean-max",
            "distance": "squared-euclidean",
            "stop_words": parameters.get("stop_words", []),
            "idf_corpus": parameters.get("idf_context", {}).get("provenance"),
            "idf_version": parameters.get("idf_context", {}).get("idf_version"),
        }
        return {
            "value": float(scores[0]) if scores else 0.0,
            "method": "moverscore",
            "details": details,
            "error": None if scores else "MoverScore backend returned no scores",
        }

    def _bertscore_with_details(
        self, gt: Any, pred: Any, parameters: Dict[str, Any]
    ) -> Dict[str, Any]:
        """BERTScore (Zhang et al., 2020) by the bert_score package on the
        text as stored: precision, recall, F1, the bert_score hash and the
        truncation flag in ``details`` (backends/bertscore_impl.py)."""
        import platform as _platform

        result = _m_semantic.bertscore(str(gt), str(pred), parameters)
        return {
            "value": result["value"],
            "method": "bertscore",
            "details": {**result["details"], "host_arch": _platform.machine()},
            "error": None,
        }

    def _semantic_similarity_with_details(
        self, gt: Any, pred: Any, parameters: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Cosine similarity of sentence-transformers embeddings of the text
        as stored, with the model, backend and truncation flag in
        ``details``."""
        import platform as _platform

        result = _m_semantic.semantic_similarity(str(gt), str(pred), parameters)
        return {
            "value": result["value"],
            "method": "semantic_similarity",
            "details": {**result["details"], "host_arch": _platform.machine()},
            "error": None,
        }

    def _compute_text_similarity(
        self, metric_name: str, gt: str, pred: str, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute text similarity metrics with configurable parameters.

        Args:
            metric_name: Name of the metric
            gt: Ground truth text
            pred: Predicted text
            parameters: Optional metric-specific parameters

        Returns:
            Similarity score (0.0-1.0)
        """
        return _m_lexical.compute_text_similarity(self, metric_name, gt, pred, parameters)

    def _compute_numeric_metric(self, metric_name: str, gt: Any, pred: Any) -> float:
        """Compute numeric evaluation metrics including r2 and correlation"""
        return _m_classification.compute_numeric_metric(self, metric_name, gt, pred)

    def _compute_classification_metric(
        self, metric_name: str, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute classification metrics for single sample.
        For single samples, these are binary (correct/incorrect).
        True metrics are computed at aggregate level.
        """
        return _m_classification.compute_classification_metric(
            self, metric_name, gt, pred, parameters
        )

    def _compute_set_metric(self, metric_name: str, gt: Any, pred: Any) -> float:
        """
        Compute set-based metrics for multi-label classification.
        Handles list/set comparisons.
        """
        return _m_classification.compute_set_metric(self, metric_name, gt, pred)

    def _to_set(self, value: Any) -> set:
        """Convert a value to a set for comparison"""
        return _m_classification.to_set(self, value)

    def _compute_token_f1(self, gt: Any, pred: Any) -> float:
        """
        Compute token-level F1 score.
        Treats text as bag of tokens and computes F1.
        """
        return _m_classification.compute_token_f1(self, gt, pred)

    def _compute_ranking_metric(
        self, metric_name: str, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute ranking metrics.
        For single samples, these are approximations - true metrics computed at aggregate level.
        """
        return _m_ranking.compute_ranking_metric(self, metric_name, gt, pred, parameters)

    def _to_list(self, value: Any) -> List[Any]:
        """Convert a value to a list for ranking comparisons"""
        return _m_ranking.to_list(self, value)

    def _compute_semantic_metric(
        self, metric_name: str, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute semantic similarity metrics using neural models.
        NO FALLBACKS - All models must be available for scientific rigor.

        Args:
            metric_name: One of 'bertscore', 'moverscore', 'semantic_similarity'
            gt: Ground truth text
            pred: Predicted text
            parameters: Optional metric-specific parameters
                - lang: Language code for BERTScore (default: 'de')
                - model_type / num_layers: Native BERTScore model controls;
                  rejected by the pooled ONNX backend.
                - n_gram / remove_subwords: MoverScore n-gram and WordPiece controls.

        Returns:
            Similarity score (0.0-1.0)

        Raises:
            RuntimeError: If required dependencies are not available
        """
        return _m_semantic.compute_semantic_metric(self, metric_name, gt, pred, parameters)

    def _compute_structured_metric(
        self, metric_name: str, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute structured data metrics for JSON and schema validation.
        """
        return _m_structured.compute_structured_metric(self, metric_name, gt, pred, parameters)

    def _parse_json(self, value: Any) -> Optional[Any]:
        """Parse a value as JSON"""
        return _m_structured.parse_json(self, value)

    def _json_field_accuracy(self, gt_json: Any, pred_json: Any) -> float:
        """Calculate field-level accuracy for JSON structures"""
        return _m_structured.json_field_accuracy(self, gt_json, pred_json)

    def _compute_span_metric(self, metric_name: str, gt: Any, pred: Any) -> float:
        """
        Compute span-based metrics for sequence labeling.
        Handles start/end positions for text spans.
        """
        return _m_span.compute_span_metric(self, metric_name, gt, pred)

    def _parse_spans(self, value: Any) -> List[Dict[str, Any]]:
        """Parse span information from various formats, preserving labels when present."""
        return _m_span.parse_spans(self, value)

    def _spans_label_compatible(self, gt_span: Dict[str, Any], pred_span: Dict[str, Any]) -> bool:
        """Check if two spans have compatible labels.

        Returns True if labels overlap or if either side has no labels
        (backwards compatible with position-only data).
        """
        return _m_span.spans_label_compatible(self, gt_span, pred_span)

    def _optimal_span_matching(
        self,
        gt_spans: List[Dict[str, Any]],
        pred_spans: List[Dict[str, Any]],
        score_fn,
    ) -> float:
        """Optimal bipartite matching between GT and pred spans using Hungarian algorithm.

        Uses scipy.optimize.linear_sum_assignment for optimal assignment.
        Only matches spans with compatible labels.

        Args:
            gt_spans: Ground truth spans
            pred_spans: Predicted spans
            score_fn: Function(span1, span2) -> float score (higher is better)

        Returns:
            Total score across optimal matches
        """
        return _m_span.optimal_span_matching(self, gt_spans, pred_spans, score_fn)

    def _span_iou(self, span1: Dict[str, Any], span2: Dict[str, Any]) -> float:
        """Calculate IoU for two spans"""
        return _m_span.span_iou(self, span1, span2)

    def _compute_hierarchical_metric(
        self, metric_name: str, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Compute hierarchical classification metrics.
        Handles tree-structured label hierarchies.
        """
        return _m_hierarchical.compute_hierarchical_metric(self, metric_name, gt, pred, parameters)

    def _parse_hierarchy_path(self, value: Any) -> List[str]:
        """Parse a hierarchical label path"""
        return _m_hierarchical.parse_hierarchy_path(self, value)

    def _levenshtein_distance(self, s1: str, s2: str) -> int:
        """Compute Levenshtein distance between two strings"""
        return _m_hierarchical.levenshtein_distance(self, s1, s2)

    def _normalize_value(self, value: Any, answer_type: str) -> Any:
        """Normalize a value for comparison based on answer type"""
        if isinstance(value, str):
            return value.strip().lower()
        elif isinstance(value, (list, dict)):
            return str(value)
        return value

    def _serialize_value(self, value: Any) -> Dict[str, Any]:
        """Serialize a value for JSON storage"""
        if isinstance(value, (str, int, float, bool, type(None))):
            return {"value": value, "type": type(value).__name__}
        elif isinstance(value, (list, dict)):
            return {"value": value, "type": type(value).__name__}
        else:
            return {"value": str(value), "type": "string"}

    def _is_failure_metric(self, metric_name: str, metric_value: Optional[float]) -> bool:
        """Determine if a metric value indicates failure"""
        if metric_value is None:
            return True

        # Binary metrics (0 = fail, 1 = pass) - threshold at 0.5
        if metric_name in [
            "exact_match",
            "accuracy",
            "precision",
            "recall",
            "f1",
            "subset_accuracy",
            "confusion_matrix",
            "span_exact_match",
        ]:
            return metric_value < 0.5

        # Similarity/agreement metrics (threshold at 0.7)
        if metric_name in [
            "bleu",
            "rouge",
            "edit_distance",
            "meteor",
            "chrf",
            "semantic_similarity",
            "jaccard",
            "token_f1",
            "json_accuracy",
            "iou",
            "hierarchical_f1",
            "field_accuracy",
            "partial_match",
            "boundary_accuracy",
            "path_accuracy",
            "lca_accuracy",
        ]:
            return metric_value < 0.7

        # Correlation/agreement metrics (threshold at 0.6)
        if metric_name in [
            "cohen_kappa",
            "weighted_kappa",
            "correlation",
            "spearman_correlation",
            "kendall_tau",
            "r2",
        ]:
            return metric_value < 0.6

        # Ranking metrics (threshold at 0.5)
        if metric_name in ["ndcg", "map"]:
            return metric_value < 0.5

        # Schema validation (binary)
        if metric_name == "schema_validation":
            return metric_value < 1.0

        # Error metrics (higher is worse)
        if metric_name in ["mae", "rmse", "mape", "hamming_loss"]:
            return metric_value > 0.3

        # Default: don't mark as failure unless clearly wrong
        return False

    def _calculate_confidence(self, metrics: Dict[str, Any]) -> Optional[float]:
        """Calculate overall confidence score from metrics.

        Phase 2/4: ``metrics`` values are now the rich dict shape
        (``{value, method, details, error}``); extract the bare float so
        ``sum()``/threshold logic keeps working.

        The 0-1 confidence ignores the metrics without a pass rule
        (:data:`NO_PASS_RULE_METRICS`): rescaled BERTScore and MoverScore are
        unbounded below. A row with only those has no confidence (None).
        """
        from ml_evaluation.handlers import extract_value as _extract

        # Normalize dict-shaped entries to bare floats. Drop None/extraction-failures.
        normalized: Dict[str, Optional[float]] = {}
        for k, v in metrics.items():
            if v is None:
                normalized[k] = None
                continue
            if isinstance(v, (int, float)):
                normalized[k] = float(v)
                continue
            extracted = _extract(v)
            normalized[k] = float(extracted) if extracted is not None else None
        metrics = normalized
        valid_metrics = [v for v in metrics.values() if v is not None]

        if not valid_metrics:
            return 0.0
        bounded = {k: v for k, v in metrics.items() if k not in NO_PASS_RULE_METRICS}
        valid_metrics = [v for v in bounded.values() if v is not None]
        if not valid_metrics:
            return None
        metrics = bounded

        # Metrics where higher is better (0-1 scale)
        positive_metrics = [
            # Classification
            "exact_match",
            "accuracy",
            "precision",
            "recall",
            "f1",
            # Multi-label
            "jaccard",
            "subset_accuracy",
            "token_f1",
            # Regression (normalized)
            "r2",
            "correlation",
            # Ranking
            "weighted_kappa",
            "spearman_correlation",
            "kendall_tau",
            "ndcg",
            "map",
            # Text similarity
            "bleu",
            "rouge",
            "edit_distance",
            "meteor",
            "chrf",
            # Semantic. BERTScore (baseline-rescaled) and MoverScore (1 - EMD)
            # are unbounded below, so they are not averaged in here.
            "semantic_similarity",
            # Structured
            "json_accuracy",
            "schema_validation",
            "field_accuracy",
            # Span
            "span_exact_match",
            "iou",
            "partial_match",
            "boundary_accuracy",
            # Hierarchical
            "hierarchical_f1",
            "path_accuracy",
            "lca_accuracy",
            # Agreement
            "cohen_kappa",
        ]

        # Metrics where lower is better (need to invert)
        error_metrics = ["mae", "rmse", "mape", "hamming_loss"]

        # Semantic Similarity is stored as the raw cosine (-1..1); a negative
        # cosine enters this 0-1 average as 0.
        clamped_to_unit = {"semantic_similarity"}

        positive_values = []
        for m in positive_metrics:
            if m in metrics and metrics[m] is not None:
                value = metrics[m]
                if m in clamped_to_unit:
                    value = max(0.0, min(1.0, value))
                positive_values.append(value)

        # Invert error metrics (1 - normalized_error)
        for m in error_metrics:
            if m in metrics and metrics[m] is not None:
                # Normalize error to 0-1 range and invert
                error_val = metrics[m]
                if m == "mape":
                    # MAPE is percentage, cap at 100%
                    normalized = max(0.0, 1.0 - min(error_val, 100.0) / 100.0)
                else:
                    # For mae, rmse, hamming_loss - assume typical range 0-1
                    normalized = max(0.0, 1.0 - min(error_val, 1.0))
                positive_values.append(normalized)

        if positive_values:
            return sum(positive_values) / len(positive_values)

        # Fallback: average of all valid metrics
        return sum(valid_metrics) / len(valid_metrics)

    def _compute_field_accuracy(
        self, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        JSON field-level comparison with nested support.
        For STRUCTURED_TEXT annotation type.

        Compares JSON fields between prediction and ground truth with support for
        nested objects and path matching. Returns accuracy as percentage of matching fields.

        Args:
            gt: Ground truth JSON (dict/string)
            pred: Predicted JSON (dict/string)
            parameters: Optional parameters
                - ignore_keys: List of keys to ignore in comparison (default: [])
                - strict_types: If True, enforce type matching (default: False)

        Returns:
            Accuracy score (0.0-1.0) representing percentage of matching fields
        """
        return _m_structured.compute_field_accuracy(self, gt, pred, parameters)

    def _compare_json_fields(
        self, gt_obj: Any, pred_obj: Any, ignore_keys: set, strict_types: bool, path: str = ""
    ) -> float:
        """Recursively compare JSON fields with path tracking"""
        return _m_structured.compare_json_fields(
            self, gt_obj, pred_obj, ignore_keys, strict_types, path
        )

    def _compute_partial_match(
        self, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Fuzzy span matching with partial credit.
        For SPAN_SELECTION annotation type.

        Calculates partial overlap between spans with partial credit based on
        character-level overlap. Not just binary match.

        Args:
            gt: Ground truth span(s)
            pred: Predicted span(s)
            parameters: Optional parameters
                - min_overlap: Minimum overlap to consider (default: 0.0)
                - mode: 'best' or 'average' matching (default: 'best')

        Returns:
            Score (0.0-1.0) based on character-level overlap
        """
        return _m_structured.compute_partial_match(self, gt, pred, parameters)

    def _calculate_span_overlap(self, span1: Dict[str, Any], span2: Dict[str, Any]) -> float:
        """
        Calculate character-level overlap between two spans.

        Returns overlap ratio relative to the ground truth span length.
        """
        return _m_span.calculate_span_overlap(self, span1, span2)

    def _compute_boundary_accuracy(
        self, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Boundary-only comparison for spans.
        For SPAN_SELECTION annotation type.

        Only compares start/end positions:
        - Score 0.5 for matching start OR end
        - Score 1.0 for matching both start AND end

        Args:
            gt: Ground truth span(s)
            pred: Predicted span(s)
            parameters: Optional parameters
                - tolerance: Boundary tolerance in characters (default: 0)
                - mode: 'strict' or 'lenient' matching (default: 'strict')

        Returns:
            Score (0.0-1.0) based on boundary matching
        """
        return _m_span.compute_boundary_accuracy(self, gt, pred, parameters)

    def _calculate_boundary_score(
        self, gt_span: Dict[str, Any], pred_span: Dict[str, Any], tolerance: int
    ) -> float:
        """
        Calculate boundary matching score between two spans.

        Returns:
            0.0: No boundaries match
            0.5: One boundary matches (start OR end)
            1.0: Both boundaries match (start AND end)
        """
        return _m_span.calculate_boundary_score(self, gt_span, pred_span, tolerance)

    def _compute_path_accuracy(
        self, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Full hierarchical path matching.
        For TAXONOMY annotation type.

        Compares full path from root to leaf with support for level weights.
        Deeper matches are worth more.

        Args:
            gt: Ground truth path (e.g., "Law > Civil > Contract > Breach")
            pred: Predicted path
            parameters: Optional parameters
                - level_weights: List of weights for each level (default: linear increasing)
                - normalize: If True, normalize score by max possible (default: True)

        Returns:
            Score (0.0-1.0) based on hierarchical path matching
        """
        return _m_hierarchical.compute_path_accuracy(self, gt, pred, parameters)

    def _compute_lca_accuracy(
        self, gt: Any, pred: Any, parameters: Optional[Dict[str, Any]] = None
    ) -> float:
        """
        Lowest Common Ancestor proximity scoring.
        For TAXONOMY annotation type.

        Finds LCA in taxonomy tree and scores based on proximity to actual node.
        Closer LCA = higher score.

        Args:
            gt: Ground truth path
            pred: Predicted path
            parameters: Optional parameters
                - decay_rate: How quickly score decreases with distance (default: 0.5)
                - min_score: Minimum score for any common ancestor (default: 0.1)

        Returns:
            Score (0.0-1.0) based on LCA proximity
        """
        return _m_hierarchical.compute_lca_accuracy(self, gt, pred, parameters)
