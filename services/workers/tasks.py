import importlib
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import redis
from dotenv import load_dotenv
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError


# ─────────────────────────────────────────────────────────────────────────────
# System-wide parameter defaults — deepest fallback tier in the resolution
# chain. Anything missing from user_per_model / user_project / prompt_metadata
# / model.recommended_parameters falls back to these. Centralized so the
# "what's the deepest default for X" question has exactly one answer.
# ─────────────────────────────────────────────────────────────────────────────
SYSTEM_DEFAULTS: Dict[str, Any] = {
    "temperature": 0.0,    # deterministic by default for benchmark reproducibility
    "max_tokens": 1500,    # small enough to keep cost low when nobody overrides
    "seed": 42,            # historical default kept for back-compat
    "top_p": 1.0,
}

# METRIC_MAX_TOKENS_FLOOR (read by _apply_metric_max_tokens_floor at call
# time) is imported from model_defaults further down, once /shared is on
# sys.path: the worker image's PYTHONPATH is /app only.


def _apply_metric_max_tokens_floor(
    metric: Optional[str],
    value: Any,
    source: Optional[str],
    provenance: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Any:
    """Raise a default-tier ``max_tokens`` to the metric's floor (see above).

    ``source`` is the tier tag ``_resolve_param`` returned for the value;
    when ``provenance`` is given, the ``max_tokens`` entry is annotated with
    ``floored_for_metric`` / ``floored_from`` so the judge run records why
    the value differs from the tier resolution.
    """
    floor = METRIC_MAX_TOKENS_FLOOR.get(metric or "")
    if floor is None or source not in ("system", "recommended"):
        return value
    try:
        current = int(value) if value is not None else None
    except (TypeError, ValueError):
        return value
    if current is not None and current >= floor:
        return value
    if isinstance(provenance, dict) and isinstance(provenance.get("max_tokens"), dict):
        provenance["max_tokens"]["floored_for_metric"] = metric
        provenance["max_tokens"]["floored_from"] = value
        provenance["max_tokens"]["value"] = floor
    return floor


def clamp_temperature_to_constraint(
    temperature: Optional[float],
    parameter_constraints: Optional[Dict[str, Any]],
) -> Tuple[Optional[float], Optional[float]]:
    """Apply per-model temperature constraints AFTER tier resolution.

    Returns ``(clamped_value, clamped_from)`` where ``clamped_from`` is the
    pre-clamp value when clamping was applied, else None. Used by both the
    generation pipeline and the judge pipeline so they enforce the same
    constraint (e.g. Claude Opus 4.7 / GPT-5 series temperature=1.0
    required, DeepSeek-R1 min=0.6).
    """
    # Defensive: callers may pass a Mock or other non-dict object (e.g. from
    # tests that don't model the catalog row exactly). Treat anything that
    # doesn't look like a dict as "no constraints".
    if not parameter_constraints or not isinstance(parameter_constraints, dict):
        return temperature, None
    temp_config = parameter_constraints.get("temperature") or {}
    if not isinstance(temp_config, dict):
        return temperature, None
    # Fixed-temperature models: coerce to required_value.
    if not temp_config.get("supported", True):
        required = temp_config.get("required_value")
        if required is not None and temperature != required:
            return required, temperature
        return temperature, None
    # Range models: clamp to [min, max].
    pre = temperature
    min_temp = temp_config.get("min")
    max_temp = temp_config.get("max")
    if temperature is not None and min_temp is not None and temperature < min_temp:
        return min_temp, pre
    if temperature is not None and max_temp is not None and temperature > max_temp:
        return max_temp, pre
    return temperature, None


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_clamp_temperature_to_constraint = clamp_temperature_to_constraint


def _resolve_param(
    key: str,
    mode: str,                           # "generation" or "evaluation"
    model_recommended: Optional[Dict[str, Any]],   # model.recommended_parameters
    project_cfg: Optional[Dict[str, Any]],
    per_model_cfg: Optional[Dict[str, Any]],
    prompt_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, str, Any]:
    """Resolve a single param value through the priority tiers, returning
    (final_value, source_tag, recommended_at_trigger_time).

    Priority (highest → lowest):
        1. prompt_metadata[key]              source="prompt_metadata"
        2. per_model_cfg[key]                source="user_per_model"
        3. project_cfg[key]                  source="user_project"
        4. model_recommended[mode][key]      source="recommended"
        5. model_recommended["default"][key] source="recommended"
        6. SYSTEM_DEFAULTS[key]              source="system"

    `recommended_at_trigger_time` is the recommended value that WOULD have
    been used (mode-specific first, then default block) regardless of which
    tier ultimately won. Recorded in provenance so analysts can later spot
    "user overrode the recommendation by 0.3" without re-reading the YAML
    at the point in time the run fired. Returns None if the model has no
    recommendation for this key in either block.

    Constraint clamping (`parameter_constraints.required_value`,
    `min`/`max`) is applied by the caller AFTER this helper returns — those
    are guardrails, not part of the precedence chain.
    """
    rec_default = (model_recommended or {}).get("default") or {}
    rec_mode = (model_recommended or {}).get(mode) or {}
    recommended_at_trigger = rec_mode.get(key, rec_default.get(key))

    if prompt_meta and key in prompt_meta:
        return (prompt_meta[key], "prompt_metadata", recommended_at_trigger)
    if per_model_cfg and key in per_model_cfg:
        return (per_model_cfg[key], "user_per_model", recommended_at_trigger)
    if project_cfg and key in project_cfg:
        return (project_cfg[key], "user_project", recommended_at_trigger)
    if key in rec_mode:
        return (rec_mode[key], "recommended", recommended_at_trigger)
    if key in rec_default:
        return (rec_default[key], "recommended", recommended_at_trigger)
    return (SYSTEM_DEFAULTS.get(key), "system", recommended_at_trigger)


# Logger konfigurieren (must be before database imports)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def get_insensitive(d: dict, key: str, default=""):
    """Get a value from dict with case-insensitive key lookup. Prefers exact match."""
    if key in d:
        return d[key]
    lower = key.lower()
    for k in d:
        if k.lower() == lower:
            return d[k]
    return default


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_get_insensitive = get_insensitive


def _pop_judge_reasoning(result: Optional[dict]) -> Optional[str]:
    """Move the judge model's reasoning out of a judge ``result`` dict.

    The evaluator puts the reasoning text the judge's provider returned
    (``response["reasoning"]``) under ``_raw_reasoning``. It belongs in the
    ``task_evaluations.raw_reasoning`` column, not in the metrics blob the
    score readers parse, so the row builders pop it here, next to the
    ``_judge_prompts_used`` pop. ``None`` when the judge returned none.
    """
    if not isinstance(result, dict):
        return None
    reasoning = result.pop("_raw_reasoning", None)
    if not isinstance(reasoning, str) or not reasoning:
        return None
    return _strip_control_chars(reasoning)


def _llm_judge_columns_from_result(result: Optional[dict]) -> dict:
    """Phase 6.6: pull the eight academic-rigor column values + raw_output
    out of an LLM-judge ``result`` dict (which carries ``_call_metadata``
    and ``_raw_output`` after the evaluator change).

    Returns a kwargs dict suitable for splatting into the ``TaskEvaluation``
    constructor. Empty dict for non-LLM-judge results so deterministic
    metrics keep writing a row with NULL columns.
    """
    if not result or not isinstance(result, dict):
        return {}
    call_meta = result.get("_call_metadata") or {}
    if not isinstance(call_meta, dict):
        return {}
    return {
        "seed": call_meta.get("seed"),
        "finish_reason": call_meta.get("finish_reason"),
        "truncated": bool(call_meta.get("truncated", False)),
        "refusal": bool(call_meta.get("refusal", False)),
        "error_type": call_meta.get("error_type"),
        "latency_ms": call_meta.get("response_time_ms"),
        "input_tokens": call_meta.get("input_tokens"),
        "output_tokens": call_meta.get("output_tokens"),
        "raw_output": _strip_control_chars(result.get("_raw_output")),
    }


def _call_metadata_without_columns(meta):
    """``meta`` without the keys the row's columns hold
    (``judge_output.CALL_METADATA_COLUMNS``; ``error_type`` and every key no
    column holds stay); anything but a dict unchanged."""
    if isinstance(meta, dict):
        return {k: v for k, v in meta.items() if k not in _CALL_METADATA_COLUMNS}
    return meta


def _judge_response_blob(result: Optional[dict]):
    """The judge ``result`` as stored whole in a row's metrics (under
    ``<metric>_response`` or ``<metric>_details`` of a single-score judge).

    The same rule as :func:`_judge_call_details`: when
    ``_llm_judge_columns_from_result`` of it fills the row's columns, the raw
    answer and the column-held call keys live only there. The blob keeps its
    ``_call_metadata`` object, which marks it as a judge result
    (``judge_output.with_call_columns``, migration 203). The caller's
    ``result`` is not changed.
    """
    if not isinstance((result or {}).get("_call_metadata"), dict) or not (
        _llm_judge_columns_from_result(result)
    ):
        return result
    blob = {k: v for k, v in result.items() if k != "_raw_output"}
    blob["_call_metadata"] = _call_metadata_without_columns(blob["_call_metadata"])
    return blob


def _judge_call_details(multidim: Optional[dict]) -> dict:
    """The ``raw_output`` / ``call_metadata`` part of a judge row's ``details``.

    Every row builder also writes ``_llm_judge_columns_from_result`` of the
    same result into the row's columns. When that fills them, the raw answer
    lives only in ``task_evaluations.raw_output`` and ``details.call_metadata``
    keeps only the keys no column holds (temperature, retries, provider,
    billing ids, ``error_type``). Storing both copied the 10-30 KB judge
    answer into the metrics blob of nearly every judge row, which every score
    reader then de-TOASTed. A result that yields no columns (none, or a
    malformed ``_call_metadata``) keeps both in ``details`` as before.
    """
    src = multidim if isinstance(multidim, dict) else {}
    meta = src.get("_call_metadata", {})
    if not _llm_judge_columns_from_result(src):
        return {
            "raw_output": _strip_control_chars(src.get("_raw_output", "")),
            "call_metadata": meta,
        }
    return {"call_metadata": _call_metadata_without_columns(meta)}


def _build_multidim_judge_row_metrics(
    multidim: Optional[dict],
    metric: str,
    error_msg: Optional[str],
) -> tuple[dict, Optional[float]]:
    """Build the canonical ``TaskEvaluation.metrics`` dict for a multi-dim LLM judge row.

    Mirrors the shape produced by the immediate-eval path in
    ``_evaluate_llm_judge_single`` so bulk-eval and immediate-eval rows
    are queryable with the same JSON path. Returns ``(metrics_dict, normalized_value)``
    where ``normalized_value`` is in ``[0, 1]`` (total_score / total_max)
    or ``None`` on error / missing scores.

    For error cases the metrics blob still carries the metric key with
    ``value=None`` and the ``error`` message, so downstream consumers
    (``_row_has_score`` / ``_row_is_terminal_error``) treat it as a
    terminal failure instead of an unscored row.
    """
    if not multidim or multidim.get("error") or "scores" not in multidim:
        return (
            {
                metric: {
                    "value": None,
                    "method": metric,
                    "details": {
                        **_judge_call_details(multidim),
                        # A judge that found the inputs not evaluable says why.
                        **(
                            {"assessment": _scrub_control_chars(multidim["assessment"])}
                            if isinstance((multidim or {}).get("assessment"), dict)
                            else {}
                        ),
                    },
                    "error": _strip_control_chars(
                        error_msg
                        or (multidim or {}).get("error_message")
                        or "multi-dim LLM judge produced no scores"
                    ),
                },
            },
            None,
        )

    total = float(multidim.get("total_score") or 0.0)
    total_max = float(multidim.get("total_max") or 0.0)
    normalized = total / total_max if total_max > 0 else 0.0
    details = {
        "scores": _scrub_control_chars(multidim["scores"]),
        "total_score": total,
        "total_max": total_max,
        "overall_assessment": _strip_control_chars(
            multidim.get("overall_assessment", "")
        ),
        **_judge_call_details(multidim),
    }
    # Notes the rubric judge set through an overlay (ml_evaluation.judge_notes),
    # anchored to passages of the answer.
    if multidim.get("annotations") is not None:
        details["annotations"] = _scrub_control_chars(multidim["annotations"])
    # A sheet graded per requirement (ml_evaluation.checklist_scoring): how it
    # was scored (unit, totals of every reading, the path counted at each
    # Weichenstellung) and the judge's findings beside the points (status,
    # review reasons, error chains, improvements). The requirement marks
    # themselves are part of ``scores``.
    for key in ("checklist", "assessment"):
        if isinstance(multidim.get(key), dict):
            details[key] = _scrub_control_chars(multidim[key])
    # llm_judge_rubric provenance: which task_rubrics row produced the
    # criteria this row was scored against.
    if multidim.get("rubric_id"):
        details["rubric_id"] = multidim["rubric_id"]
    # ... and, for a sheet that carries a solution graph, the immutable
    # graph revision (task_rubric_graphs) it was graded with.
    if multidim.get("graph_revision_id"):
        details["graph_revision_id"] = multidim["graph_revision_id"]
    metrics: dict = {
        metric: {
            "value": float(normalized),
            "method": metric,
            "details": details,
            "error": None,
        },
        "raw_score": float(normalized),
    }
    # Notenpunkte from the rubric's Notenschlüssel (stamped by the cell path
    # via rubric_structure.grade_for_rubric): nested under details AND as the
    # <metric>_grade_points / <metric>_passed siblings, mirroring the
    # falloesung row shape so the report snapshot, score history and exam
    # cards read one shape.
    grade_points = multidim.get("grade_points")
    if isinstance(grade_points, (int, float)) and not isinstance(grade_points, bool):
        details["grade_points"] = grade_points
        metrics[f"{metric}_grade_points"] = float(grade_points)
    if isinstance(multidim.get("passed"), bool):
        details["passed"] = multidim["passed"]
        metrics[f"{metric}_passed"] = 1.0 if multidim["passed"] else 0.0
    if multidim.get("grade_scale_source"):
        details["grade_scale_source"] = multidim["grade_scale_source"]
    # The key table the grade was computed with, so a pinned replay can
    # grade with exactly it (cell_evaluator._stamp_rubric_grade).
    for key in (
        "grade_scale_used",
        "grade_scale_sha256",
        "grade_scale_replayed",
        "grade_scale_replay_reason",
    ):
        if key in multidim:
            details[key] = multidim[key]
    return metrics, float(normalized)


# Add current directory to Python path for imports
current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

# Add /shared to sys.path early so top-level imports like `report_models`
# resolve; in a source checkout it is services/shared. Same as worker_celery.py.
_shared_dir = (
    "/shared"
    if os.path.exists("/shared")
    else os.path.join(os.path.dirname(current_dir), "shared")
)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

# The missing-only helpers live with the shared evaluation planner, which the
# cost estimate uses too; re-exported here for the cell evaluators
# (``tasks._normalize_field_key``) and the tests that import them from tasks.
from evaluation_planning import (  # noqa: E402,F401
    UNGRADEABLE_ERROR_TYPE,
    _normalize_field_key,
    _pred_field_matches,
    _reconstruct_expected_keys,
    _row_has_score,
    _row_is_terminal_error,
)

# Control-character cleaning of judge text (shared with every judge).
from judge_output import CALL_METADATA_COLUMNS as _CALL_METADATA_COLUMNS  # noqa: E402
from judge_output import scrub_control_chars as _scrub_control_chars  # noqa: E402
from judge_output import strip_control_chars as _strip_control_chars  # noqa: E402

# Per-metric floors on the DEFAULT max_tokens. A Bewertungsbogen judge
# (llm_judge_rubric) answers with one JSON object carrying a reason per step —
# 40-100 steps for a real Korrekturbogen — which the 1500-token system default
# (or a small catalog recommendation) truncates mid-document. The floor only
# lifts values that came from the "system" / "recommended" tiers; an explicit
# metric_parameters.max_tokens (user tier) always wins. The numbers (measured;
# the rubric, Falllösung and feedback judges) live in model_defaults so the
# metric registry and the extension lanes set the same budgets;
# RUBRIC_JUDGE_MAX_TOKENS is re-exported here for worker callers.
from model_defaults import (  # noqa: E402
    METRIC_MAX_TOKENS_FLOOR,
    RUBRIC_JUDGE_MAX_TOKENS,  # noqa: F401  re-export
)

# Import database and models at top level to avoid import issues in worker processes
try:
    from database import SessionLocal

    # Prompt import removed in Issue #759 - use generation_structure instead
    from models import LLMModel as DBLLMModel
    # Same table as `generations` — formerly the worker had a separate
    # LLMResponse class definition mapping to the same __tablename__, but
    # with /shared/models.py canonical, the API's `Generation` class is
    # the single definition. The DBLLMResponse alias is preserved so
    # callsites below don't have to change.
    from models import Generation as DBLLMResponse
    # Eagerly register project_models on the Base metadata BEFORE importing
    # report_models, so SQLAlchemy can resolve the `relationship("Project")`
    # back-reference declared on ProjectReport. Without this, the first
    # `db.query(DBProjectReport)` call (line ~1888 in generate_llm_responses)
    # raises InvalidRequestError: "expression 'Project' failed to locate a
    # name" because the worker's lazy project_models imports inside other
    # task bodies hadn't run yet.
    import project_models  # noqa: F401 — side-effect import
    from report_models import ProjectReport as DBProjectReport  # /shared — single source of truth
    from models import ResponseGeneration as DBResponseGeneration

    # DBTask removed - old task system cleanup
    # Note: project_models imported below to avoid circular imports
    # Note: DefaultConfigService removed (Issue #759)
    # Prompts are now defined inline or via generation_structure
    # The worker's own notification_service (next to this file). The API's
    # module of the same name must not shadow it: services/api was put on
    # sys.path here, which is /api (absent) in the worker image but the real
    # API folder in a source checkout, where the import below then failed.
    try:
        from models import NotificationType
        from notification_service import NotificationService, notify_task_completed

        HAS_NOTIFICATION_SERVICE = True
    except ImportError as _notif_imp_err:
        # Log loudly (not silently) so a real import bug in prod shows
        # up in worker logs instead of silently returning empty
        # notification lists — which is what hid the worker
        # NotificationService email-dispatch gap until 2026-05-19.
        logger.error(
            "❌ notification_service not importable — worker will accept "
            "create_notification calls but return [] and emit no events. "
            "Reason: %s",
            _notif_imp_err,
            exc_info=True,
        )

        def notify_task_completed(*args, **kwargs):
            return {"status": "mock", "notification_sent": False}

        class NotificationService:
            @staticmethod
            def create_notification(*args, **kwargs):
                return []

        class NotificationType:
            EVALUATION_COMPLETED = "evaluation_completed"
            EVALUATION_FAILED = "evaluation_failed"
            LLM_GENERATION_COMPLETED = "llm_generation_completed"

        HAS_NOTIFICATION_SERVICE = False

    # NOTE: Label Studio and annotation storage services removed
    # Using native annotation system now

    # Native annotation system in use

    # Import GenerationStructureParser for safe field interpolation (Issue #507, #519)
    try:
        from generation_structure_parser import GenerationStructureParser  # noqa: F401  (availability probe)

        HAS_GENERATION_PARSER = True
        logger.info("✅ GenerationStructureParser imported successfully")
    except ImportError as e:
        logger.warning(f"⚠️ GenerationStructureParser not available: {e}")
        HAS_GENERATION_PARSER = False

    # Bind ResponseParser at module scope so the generation service's
    # ``tasks.ResponseParser(...)`` call resolves. The original top-level
    # ``from response_parser import ResponseParser`` was dropped when the parse
    # logic moved into ``generation/llm_generation_service.py`` during the tasks.py
    # decomposition — which SILENTLY broke ALL structured-output parsing: every
    # ``tasks.ResponseParser(...)`` raised AttributeError, swallowed by the
    # service's ``except Exception`` as ``parse_status="failed"`` / a per-row
    # "module 'tasks' has no attribute 'ResponseParser'" error.
    from response_parser import ResponseParser  # noqa: F401

    HAS_DATABASE = True
    logger.info("✅ Database and models imported successfully")
except ImportError as e:
    # In any non-test environment a worker without SessionLocal can't do
    # its job — every task body would hit a Mock that returns None / []
    # and pretend success. Log CRITICAL with stack so the gap is obvious;
    # also refuse to start in production/staging/demo where the only correct
    # response is "fix it and redeploy", not "limp along returning mocks".
    if os.getenv("ENVIRONMENT", "").lower() in ("production", "staging", "demo"):
        logger.critical(
            "❌ Failed to import database/models in production — refusing to start. %s",
            e,
            exc_info=True,
        )
        raise
    logger.critical(
        "❌ Failed to import database/models — falling back to in-memory mocks. "
        "Every task will return success-shaped data without touching the DB. "
        "Reason: %s",
        e,
        exc_info=True,
    )

    # Mock classes for testing
    class SessionLocal:
        def __init__(self):
            pass

        def query(self, model):
            return MockQuery()

        def commit(self):
            pass

        def close(self):
            pass

    class MockQuery:
        def filter(self, *args):
            return self

        def first(self):
            return None

        def all(self):
            return []

    class DBResponseGeneration:
        pass

    class DBLLMResponse:
        pass

    # DBPrompt mock removed in Issue #759 - use generation_structure instead

    class DBLLMModel:
        pass

    class DBProjectReport:
        pass

    HAS_DATABASE = False

# AI provider services load on first use. Their SDKs (openai, anthropic,
# google-genai, ...) cost about 3.5 CPU-seconds and 100 MiB per process, which
# beat and every `celery call` / `celery inspect` paid on start although they
# never call a model. Worker pools that do call models preload them in the main
# process before forking (worker_celery.PreloadAIServices), so the children
# share one copy and a production worker whose SDKs fail to import refuses to
# start, as before.
_AI_SERVICE_ATTRS = {
    "OpenAIService": "ai_services.openai_service",
    "AnthropicService": "ai_services.anthropic_service",
    "GoogleService": "ai_services.google_service",
    "DeepInfraService": "ai_services.deepinfra_service",
    "user_aware_ai_service": "ai_services.user_aware_ai_service",
}


def __getattr__(name):
    if name == "HAS_AI_SERVICES":
        try:
            __getattr__("user_aware_ai_service")
            value = True
        except ImportError as e:
            logger.critical(
                "❌ Failed to import AI services — generation/evaluation tasks "
                "cannot call any model. Reason: %s",
                e,
                exc_info=True,
            )
            value = False
    elif name in _AI_SERVICE_ATTRS:
        value = getattr(importlib.import_module(_AI_SERVICE_ATTRS[name]), name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value

# Native annotation system configuration
# See Issue #108 and ADR-001 for migration details

try:
    from ml_evaluation import evaluator_registry
except ImportError:

    class MockEvaluatorRegistry:
        def get_supported_task_types(self):
            return ["qa", "qa_reasoning"]

        def get_supported_metrics(self, task_type):
            return ["accuracy", "precision", "recall"]

    evaluator_registry = MockEvaluatorRegistry()

# Umgebungsvariablen laden
load_dotenv()


def extract_label_config_fields(label_config: str) -> List[str]:
    """
    Extract annotation field names from Label Studio XML config.
    These field names should match the output field names from LLM responses.

    Controls inside a <Repeater> are left out: they answer as a list of
    objects under the block's own key (see label_config_repeater). One
    source with the API's preview of the appended instruction
    (``generation_fidelity.label_config_answer_fields``).
    """
    from generation_fidelity import label_config_answer_fields

    return label_config_answer_fields(label_config)


# The Celery app + its config live in worker_celery so task modules can import
# `app` without importing all of tasks.py (breaks the cell_evaluator import
# cycle). The worker is still launched as `celery -A tasks`: re-exporting `app`
# here keeps the -A target and all `tasks.*` registered names unchanged.
from celery.exceptions import SoftTimeLimitExceeded  # noqa: E402
from worker_celery import app  # noqa: E402,F401


def _mark_immediate_run_failed(
    db,
    evaluation_record_id: str,
    message: str,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Flip a stuck immediate-eval run to ``failed``.

    Every error path used to leave the row on ``running``. That is not a cosmetic
    detail: the frontend poller keeps spinning until its own 540s ceiling and
    only then soft-fails, AND ``existing_immediate_run`` treats ``running`` as
    in-flight, so the hourly sweep never retries the annotation either. The
    dispatch path in shared/immediate_eval_dispatch.py already guards this same
    case; this is the worker-side half.

    Best-effort by construction — it runs while handling another exception, so a
    failure here must never mask the original error.

    ``extra_metadata`` is merged into ``eval_metadata`` (e.g. the
    ``billing_block`` of a grading the dispatch policy refused).
    """
    try:
        # Imported here, not at module scope: tasks.py keeps model + SQLAlchemy
        # imports lazy so `from tasks import app` stays ~1.7s and pulls no ML
        # (guarded by tests/test_tasks_import_lightness.py).
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        stuck = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == evaluation_record_id)
            .first()
        )
        if stuck and stuck.status == "running":
            stuck.status = "failed"
            meta = dict(stuck.eval_metadata or {})
            meta["error"] = message[:500]
            if extra_metadata:
                meta.update(extra_metadata)
            stuck.eval_metadata = meta
            flag_modified(stuck, "eval_metadata")
            db.commit()
            # Settle the run's judge_runs too (rows>0 → completed, else
            # failed) so a failed immediate run never strands children on
            # 'running' — same best-effort contract as the parent flip.
            _finalize_judge_runs_by_rows(db, evaluation_record_id)
    except Exception as exc:  # pragma: no cover - defensive
        # Deliberately no rollback here: every caller has already rolled back
        # before calling this, and closes the session immediately afterwards in
        # its `finally`. Rolling back again would just add a confusing second
        # call on a session that is about to be discarded.
        logger.warning(
            "Could not mark immediate run %s failed: %s", evaluation_record_id, exc
        )


def _fail_blocked_immediate_run(
    db,
    evaluation_record_id: str,
    message: str,
    *,
    extra_metadata: Dict[str, Any],
    new_run_fields: Dict[str, Any],
) -> None:
    """Record an immediate run the grading dispatch policy refused as failed.

    The policy runs on the task session without a savepoint. When one of its
    queries fails, it still answers with a fail-closed block
    (``billing_check_failed``), but the transaction is aborted. So roll back
    first: the dispatchers commit the run as ``running`` before they queue
    the task, and :func:`_mark_immediate_run_failed` re-reads it. Without the
    rollback that write failed silently and the run stayed ``running``
    forever, which every retry path treats as in flight.

    The rollback also drops a run row this task only flushed (no dispatcher
    pre-created it). That row is written again, already failed, so the
    refusal stays visible.
    """
    try:
        db.rollback()
    except Exception as rollback_err:  # pragma: no cover - defensive
        logger.warning(
            "Rollback before marking blocked run %s failed: %s",
            evaluation_record_id,
            rollback_err,
        )
    try:
        from models import EvaluationRun

        exists = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == evaluation_record_id)
            .first()
            is not None
        )
        if not exists:
            meta = dict(new_run_fields.get("eval_metadata") or {})
            meta.update(extra_metadata)
            meta["error"] = message[:500]
            db.add(
                EvaluationRun(
                    id=evaluation_record_id,
                    project_id=new_run_fields["project_id"],
                    model_id="immediate",
                    evaluation_type_ids=new_run_fields.get("evaluation_type_ids")
                    or [],
                    status="failed",
                    created_by=new_run_fields.get("created_by") or "system",
                    eval_metadata=meta,
                    metrics={},
                )
            )
            db.commit()
            return
    except Exception as exc:
        logger.warning(
            "Could not record blocked immediate run %s: %s", evaluation_record_id, exc
        )
        try:
            db.rollback()
        except Exception:
            pass
        return
    _mark_immediate_run_failed(
        db, evaluation_record_id, message, extra_metadata=extra_metadata
    )


# ---- Progress pub/sub (workers → API WebSocket clients) ---------------------
#
# Per-cell evaluation and per-row generation commits broadcast on a
# project-scoped Redis channel. The API-side WS handlers
# (routers/evaluations/ws.py, routers/generation.py) subscribe to that
# channel and forward each message as a `tick` to the connected browser,
# which then re-fetches the cell/row view. This replaces the prior
# 2-second `count(*)` polling loop on the API side and gives the user
# near-instant cell-by-cell feedback.
#
# Failure is best-effort: a Redis hiccup must never fail the underlying
# DB commit. The publisher uses a lazy, process-local client built from
# the Celery broker URL (already resolved above).
_progress_redis_client: Optional["redis.Redis"] = None


def _get_progress_redis():
    """Return a lazily-built Redis client for progress publishing.

    Reuses the Celery broker URL so worker pods need no additional config
    or secret. Returns `None` if redis is unavailable for any reason —
    callers must tolerate this and proceed (the commit path is more
    important than the broadcast).
    """
    global _progress_redis_client
    if _progress_redis_client is not None:
        return _progress_redis_client
    try:
        _progress_redis_client = redis.Redis.from_url(
            app.conf.broker_url,
            socket_timeout=2,
            socket_connect_timeout=2,
            decode_responses=True,
        )
        return _progress_redis_client
    except Exception as e:
        logger.warning(f"progress redis client init failed: {e}")
        return None


def _publish_progress(channel: str, payload: Dict[str, Any]) -> None:
    """Publish a progress event on `channel`. No-op on any error."""
    client = _get_progress_redis()
    if client is None:
        return
    try:
        client.publish(channel, json.dumps(payload))
    except Exception as e:
        logger.warning(f"progress publish to {channel} failed: {e}")


def _extract_field_value_from_annotation(annotation_results: List[Dict], field_name: str) -> Any:
    """Extract value for a specific field from annotation results."""
    from annotation_utils import extract_field_value
    return extract_field_value(annotation_results, field_name)


def _extract_field_value_from_parsed_annotation(
    parsed_annotation: List[Dict], field_name: str
) -> Any:
    """Extract value for a specific field from parsed_annotation (Label Studio format)."""
    from annotation_utils import extract_field_value
    return extract_field_value(parsed_annotation, field_name)


@app.task(name="tasks.get_supported_metrics")
def get_supported_metrics(task_type: str = None) -> Dict[str, Any]:
    """
    Get supported metrics for a task type or all task types.

    Args:
        task_type: Specific task type (optional)

    Returns:
        Dictionary with supported metrics
    """
    try:
        if task_type:
            metrics = evaluator_registry.get_supported_metrics(task_type)
            return {"status": "success", "task_type": task_type, "metrics": metrics}
        else:
            # Get metrics for all supported task types
            all_metrics = {}
            for task_type in evaluator_registry.get_supported_task_types():
                all_metrics[task_type] = evaluator_registry.get_supported_metrics(task_type)

            return {
                "status": "success",
                "supported_task_types": evaluator_registry.get_supported_task_types(),
                "metrics_by_task_type": all_metrics,
            }

    except Exception as e:
        logger.error(f"Error getting supported metrics: {str(e)}")
        return {"status": "error", "message": str(e)}


@app.task(name="tasks.cleanup_project_data")
def cleanup_project_data(project_id: str) -> Dict[str, Any]:
    """Clean up project data from Redis (updated for project-based system)."""
    try:
        # Use test Redis database (db=1) when testing
        if os.getenv("TESTING") == "true":
            redis_url = "redis://localhost:6379/1"
        else:
            redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        r = redis.from_url(redis_url)

        # Clean up project data (updated for new project-based system)
        keys_to_delete = [
            f"project:{project_id}",  # New project-based key format
            f"task:{project_id}",  # Legacy key format for backward compatibility
        ]

        deleted_keys = 0
        for key in keys_to_delete:
            result = r.delete(key)
            deleted_keys += result

        logger.info(f"Cleaned up project data for {project_id}")
        return {"status": "success", "project_id": project_id, "deleted_keys": deleted_keys}
    except Exception as e:
        logger.error(f"Error cleaning up project data: {str(e)}")
        return {"status": "error", "project_id": project_id, "message": str(e)}


@app.task(name="tasks.generate_synthetic_data")
def generate_synthetic_data(task_id: str, num_samples: int = 10) -> Dict[str, Any]:
    """Generate synthetic data for a task."""
    try:
        # This would normally use a real LLM to generate data
        synthetic_data = []

        for i in range(num_samples):
            synthetic_data.append(
                {
                    "text": f"Generated legal text sample {i + 1} for task {task_id}",
                    "label": "contract" if i % 2 == 0 else "agreement",
                }
            )

        logger.info(f"Generated {num_samples} synthetic samples for task {task_id}")
        return {
            "status": "success",
            "task_id": task_id,
            "generated_count": num_samples,
            "data": synthetic_data,
        }

    except Exception as e:
        logger.error(f"Error generating synthetic data: {str(e)}")
        return {"status": "error", "task_id": task_id, "message": str(e)}


# Evaluation processing happens via run_evaluation().


# Additional functions for performance tests
def generate_classification_samples(num_samples: int = 100) -> List[Dict[str, Any]]:
    """Generate classification samples for performance testing."""
    import random

    samples = []
    categories = ["contract", "agreement", "legal_opinion", "judgment", "statute"]

    for i in range(num_samples):
        samples.append(
            {
                "id": i,
                "text": f"Legal document sample {i + 1} with some complex legal language and terminology.",
                "category": random.choice(categories),
                "confidence": random.uniform(0.6, 0.95),
            }
        )

    return samples


@app.task(name="tasks.generate_llm_responses")
def generate_llm_responses(
    generation_id: str,
    config_data: dict,
    model_id: str,
    user_id: str,
    structure_key: str = None,
    organization_id: str = None,
    run_index: int = 0,
) -> Dict[str, Any]:
    return generate_llm_responses_impl(
        generation_id,
        config_data,
        model_id,
        user_id,
        structure_key,
        organization_id,
        run_index,
    )


# digest.process_all_digests and digest.send_test_digest tasks were
# removed here — the underlying email-digest feature was deleted at the
# User model level (see models.py around line 223), so both tasks could
# only ever AttributeError at runtime. The matching beat schedule entry,
# the digest_service.py module, and the celery-beat scheduler container
# in docker-compose are all gone too. Reviving needs the User columns
# (enable_email_digest, digest_frequency, digest_time, digest_days,
# last_digest_sent) plus a digest.html email template (also missing).


# Email tasks for invitation system

# Seconds between the queued mails of one bulk invite, see
# send_bulk_invitations_task.
INVITATION_FANOUT_SPACING_SECONDS = 0.5

# Mail tasks ack LATE (the message stays on the queue until the task returns)
# and are requeued when their worker dies. The default early ack drops an
# in-flight mail silently: the 2026-09-17 OOM kill of the mail pod could have
# swallowed an invitation with no retry and no error anywhere. Redelivery can
# send one mail twice, which is harmless here (the invitation link is the same
# token) and far better than an invitation that never arrives. The heavy
# evaluation tasks already run this way.
_MAIL_DELIVERY_GUARANTEES = {"acks_late": True, "reject_on_worker_lost": True}


# Keeps a pathological provider message from bloating the row. The prefix is
# what an admin needs; the tail never carries the useful part.
INVITATION_ERROR_MAX_CHARS = 500


def _record_invitation_email(
    invitation_id: str,
    *,
    attempt: bool = False,
    sent: bool = False,
    error: Optional[str] = None,
) -> None:
    """Write the invitation-mail delivery state onto the invitation row.

    The mail worker used to leave no durable trace of a send: the log line
    scrolled away and the Celery result expired after a day, so an OOM-killed
    worker looked exactly like a delivered invitation. This stamps the
    outcome on ``invitations`` so the admin UI can show it and the resend
    endpoint has something to gate on.

    Never raises. Bookkeeping is strictly secondary to the mail: an exception
    here would be caught by the task's ``autoretry_for=(Exception,)`` and
    resend a message the mail provider already accepted.

    Args:
        invitation_id: row to stamp.
        attempt: this call starts a send attempt (bumps the counter and the
            last-attempt clock).
        sent: the mail provider accepted the message (stamps ``email_sent_at`` and
            clears the last error).
        error: failure reason to store. Ignored when ``sent`` is true.
    """
    if not HAS_DATABASE or not invitation_id:
        return

    from datetime import datetime, timezone

    db = None
    try:
        from models import Invitation

        db = SessionLocal()
        invitation = (
            db.query(Invitation).filter(Invitation.id == invitation_id).first()
        )
        if invitation is None:
            # Cancelled mid-flight, or a synthetic id from a probe send.
            logger.warning(
                f"Invitation {invitation_id} not found; skipping mail bookkeeping"
            )
            return

        now = datetime.now(timezone.utc)
        if attempt:
            invitation.email_attempts = (invitation.email_attempts or 0) + 1
            invitation.email_last_attempt_at = now
        if sent:
            invitation.email_sent_at = now
            invitation.email_last_error = None
        elif error is not None:
            invitation.email_last_error = error[:INVITATION_ERROR_MAX_CHARS]
        db.commit()
    except Exception as e:
        logger.error(
            f"Failed to record invitation mail state for {invitation_id}: {e}"
        )
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass


@app.task(
    name="emails.send_invitation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_invitation_email_task(
    self,
    invitation_id: str,
    to_email: str,
    inviter_name: str,
    organization_name: str,
    invitation_url: str,
    role: str,
    host: str = None,
) -> Dict[str, Any]:
    """
    Send organization invitation email via Celery

    Args:
        invitation_id: ID of the invitation record
        to_email: Recipient email
        inviter_name: Name of person sending invitation
        organization_name: Organization name
        invitation_url: URL to accept invitation
        role: Role being offered

    Returns:
        Dictionary with send status. The full address is neither logged nor
        returned: the Celery result is logged on success.
    """
    from account_activation import mask_email

    recipient_hint = mask_email(to_email)
    logger.info(f"Sending invitation email for invitation {invitation_id} ({organization_name})")

    # Stamp the attempt before the send. A worker killed mid-send then still
    # leaves a visible "attempted, never confirmed" state behind.
    _record_invitation_email(invitation_id, attempt=True)

    try:
        from email_service import email_service
        from mailer.mail_client import build_mail_client
        from sendgrid_client import SendGridClient

        client = build_mail_client(SendGridClient)

        from mailer.branding import resolve_email_brand

        brand = resolve_email_brand(host)

        subject, html_body = email_service.build_invitation_email(
            organization_name=organization_name,
            inviter_name=inviter_name,
            role=role,
            invitation_url=invitation_url,
            brand_name=brand.name,
            brand_tagline=brand.tagline,
            language=brand.default_language,
        )

        result = client.send_message(
            to=[to_email],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )

        if result.get("status") == "success":
            logger.info(f"Invitation email sent successfully for invitation {invitation_id}")
            _record_invitation_email(invitation_id, sent=True)
            return {
                "status": "success",
                "invitation_id": invitation_id,
                "recipient_hint": recipient_hint,
                "organization": organization_name,
                "message_id": result.get("message_id", "unknown"),
            }

        # Differentiate retryable vs permanent mail provider failures. Without
        # this every 400 (malformed recipient), 401 (bad API key), 403
        # (suspended account), etc. burned three full 60s-spaced retries
        # via autoretry_for=(Exception,) + max_retries=3, occupying the
        # rate-limited (30/m) emails queue. 429 stays retryable — that's
        # the provider asking us to back off.
        status_code = result.get("status_code")
        error_msg = result.get("error", "Unknown mail provider error")
        if status_code is not None and 400 <= status_code < 500 and status_code != 429:
            logger.error(
                f"Permanent mail provider {status_code} for invitation {invitation_id}; "
                f"not retrying: {error_msg}"
            )
            _record_invitation_email(
                invitation_id, error=f"Mail provider {status_code}: {error_msg}"
            )
            return {
                "status": "failed_permanent",
                "invitation_id": invitation_id,
                "recipient_hint": recipient_hint,
                "status_code": status_code,
                "error": error_msg,
            }

        logger.error(
            f"Retryable mail provider failure for invitation {invitation_id} "
            f"(status_code={status_code}): {error_msg}"
        )
        _record_invitation_email(
            invitation_id, error=f"Mail provider {status_code}: {error_msg} (retrying)"
        )
        raise RuntimeError(f"Mail provider error: {error_msg}")

    except RuntimeError:
        # Already classified as retryable above — the error is recorded there.
        raise
    except Exception as e:
        logger.error(f"Error sending invitation email for invitation {invitation_id}: {str(e)}")
        _record_invitation_email(
            invitation_id, error=f"{type(e).__name__}: {e} (retrying)"
        )
        raise


@app.task(
    name="emails.send_account_activation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_account_activation_task(
    self,
    user_id: str,
    host: str = None,
    target_email: str = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Send the "Konto aktivieren" mail to a passwordless (LTI) account.

    Single writer for activation-token minting — both the auto path (first
    LTI provisioning) and the fallback path (sub-only account entered an
    address) enqueue this task. The eligibility guard makes double-fires
    no-ops and refuses activated accounts; the token is committed BEFORE the
    send so a delivered link always exists in the DB. ``target_email`` (the
    fallback path) parks in ``pending_activation_email`` and is adopted only
    when the link is clicked. The full address is neither logged nor returned:
    the Celery result is logged on success.
    """
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    from account_activation import (
        ACTIVATION_TOKEN_EXPIRY,
        activation_eligibility,
        build_activation_link,
        current_or_new_activation_token,
        mail_language_for,
        mask_email,
    )
    from email_service import email_service
    from mailer.branding import resolve_email_brand
    from mailer.mail_client import build_mail_client
    from models import User as DBUser
    from sendgrid_client import SendGridClient

    # Addresses are stored lowercased (as signup and LMS provisioning do), so
    # reset and login, which match exactly, find the account again.
    target_email = target_email.strip().lower() if target_email else target_email
    db = SessionLocal()
    try:
        user = db.execute(
            sa_select(DBUser).where(DBUser.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            logger.warning(f"Activation mail: user {user_id} not found; skipping")
            return {"status": "skipped", "reason": "user_not_found"}

        skip = activation_eligibility(user, target_email=target_email)
        if skip is not None:
            logger.info(f"Activation mail for {user_id} skipped: {skip}")
            return {"status": "skipped", "reason": skip}

        if target_email:
            taken = db.execute(
                sa_select(DBUser.id).where(
                    sa_func.lower(DBUser.email) == target_email,
                    DBUser.id != user.id,
                )
            ).first()
            if taken is not None:
                logger.warning(
                    f"Activation mail for {user_id}: target email taken; aborting"
                )
                return {"status": "skipped", "reason": "email_taken"}

        token = current_or_new_activation_token(
            user, pending_email=target_email, force=force
        )
        recipient = target_email or user.email
        recipient_hint = mask_email(recipient)
        # The user's language, German by default (not the host brand's).
        language = mail_language_for(user)
        # Commit before sending: a link that reaches a mailbox must resolve.
        db.commit()

        brand = resolve_email_brand(host)
        subject, html_body = email_service.build_account_activation_email(
            activation_url=build_activation_link(brand, token),
            brand_name=brand.name,
            frontend_host=brand.frontend_url.split("://", 1)[-1],
            language=language,
            expiry_days=ACTIVATION_TOKEN_EXPIRY.days,
        )

        result = build_mail_client(SendGridClient).send_message(
            to=[recipient],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )

        if result.get("status") == "success":
            logger.info(f"Activation email sent to {recipient_hint} (user {user_id})")
            return {
                "status": "success",
                "user_id": user_id,
                "recipient_hint": recipient_hint,
                "message_id": result.get("message_id", "unknown"),
            }

        # Same permanent-vs-retryable split as the invitation task: 4xx
        # (except 429) must not burn three retries on the rate-limited queue.
        status_code = result.get("status_code")
        error_msg = result.get("error", "Unknown mail provider error")
        if status_code is not None and 400 <= status_code < 500 and status_code != 429:
            logger.error(
                f"Permanent mail provider {status_code} for activation mail to "
                f"{recipient_hint} (user {user_id}); not retrying: {error_msg}"
            )
            return {
                "status": "failed_permanent",
                "user_id": user_id,
                "recipient_hint": recipient_hint,
                "status_code": status_code,
                "error": error_msg,
            }

        logger.error(
            f"Retryable mail provider failure for activation mail to {recipient_hint} "
            f"(user {user_id}, status_code={status_code}): {error_msg}"
        )
        raise RuntimeError(f"Mail provider error: {error_msg}")
    except RuntimeError:
        raise
    except Exception as e:
        logger.error(f"Error sending activation email for user {user_id}: {str(e)}")
        raise
    finally:
        db.close()


@app.task(
    name="emails.send_account_link_confirmation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_account_link_confirmation_task(
    self,
    user_id: str,
    token: str,
    host: str = None,
    connection_name: str = None,
    organization_name: str = None,
) -> Dict[str, Any]:
    """Mail the link that confirms linking an LMS sign-in to an account.

    The extended overlay queues this when someone who started an LMS
    activity chooses the email proof for the existing account at the LMS
    address (owner decision D6). It mints and stores ``token`` itself; this
    task only delivers the link to the account's own address.

    ``host`` is the connection's brand host (never a browser header); it
    picks sender, link host and brand name. The mail goes out in the user's
    language, German by default. ``account_link_mail_eligibility`` is checked
    again here, so an account that became ineligible after the request (for
    example a superadmin, or an address that is no longer proven) gets no
    mail. Neither the token nor the full address is logged or returned: the
    Celery result is logged on success.
    """
    from sqlalchemy import select as sa_select

    from account_activation import (
        ACCOUNT_LINK_TOKEN_EXPIRY,
        account_link_mail_eligibility,
        build_account_link_url,
        clean_display_name,
        mail_language_for,
        mask_email,
    )
    from email_service import email_service
    from mailer.branding import resolve_email_brand
    from mailer.mail_client import build_mail_client
    from models import User as DBUser
    from sendgrid_client import SendGridClient

    if not token:
        logger.warning(f"Account link mail for {user_id} skipped: missing token")
        return {"status": "skipped", "reason": "missing_token"}

    db = SessionLocal()
    try:
        user = db.execute(
            sa_select(DBUser).where(DBUser.id == user_id)
        ).scalar_one_or_none()
        skip = account_link_mail_eligibility(user)
        if skip is not None:
            logger.info(f"Account link mail for {user_id} skipped: {skip}")
            return {"status": "skipped", "reason": skip}
        recipient = user.email
        language = mail_language_for(user)
    finally:
        # Nothing is written: release the connection before the network call.
        db.close()

    recipient_hint = mask_email(recipient)
    try:
        brand = resolve_email_brand(host)
        subject, html_body = email_service.build_account_link_confirmation_email(
            confirm_url=build_account_link_url(brand.frontend_url, token),
            connection_name=clean_display_name(connection_name),
            organization_name=clean_display_name(organization_name),
            brand_name=brand.name,
            frontend_host=brand.frontend_url.split("://", 1)[-1],
            language=language,
            expiry_hours=int(ACCOUNT_LINK_TOKEN_EXPIRY.total_seconds() // 3600),
        )

        result = build_mail_client(SendGridClient).send_message(
            to=[recipient],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )
    except Exception as e:
        logger.error(
            f"Error sending account link mail for user {user_id}: "
            f"{type(e).__name__}"
        )
        raise

    if result.get("status") == "success":
        logger.info(f"Account link mail sent to {recipient_hint} (user {user_id})")
        return {
            "status": "success",
            "user_id": user_id,
            "recipient_hint": recipient_hint,
            "message_id": result.get("message_id", "unknown"),
        }

    # Same permanent-vs-retryable split as the activation task: 4xx (except
    # 429) must not burn three retries on the rate-limited queue.
    status_code = result.get("status_code")
    error_msg = result.get("error", "Unknown mail provider error")
    if status_code is not None and 400 <= status_code < 500 and status_code != 429:
        logger.error(
            f"Permanent mail provider {status_code} for account link mail to "
            f"{recipient_hint} (user {user_id}); not retrying: {error_msg}"
        )
        return {
            "status": "failed_permanent",
            "user_id": user_id,
            "recipient_hint": recipient_hint,
            "status_code": status_code,
            "error": error_msg,
        }

    logger.error(
        f"Retryable mail provider failure for account link mail to {recipient_hint} "
        f"(user {user_id}, status_code={status_code}): {error_msg}"
    )
    raise RuntimeError(f"Mail provider error: {error_msg}")


@app.task(name="emails.send_bulk_invitations", **_MAIL_DELIVERY_GUARANTEES)
def send_bulk_invitations_task(invitations_data: List[Dict]) -> Dict[str, Any]:
    """
    Send multiple invitation emails with rate limiting

    Args:
        invitations_data: List of invitation dictionaries with email details

    Returns:
        Dictionary with bulk send statistics
    """
    logger.info(f"📨 Processing bulk invitations: {len(invitations_data)} recipients")

    sent = 0
    failed = 0
    results = []

    for idx, invitation in enumerate(invitations_data):
        try:
            # Queue individual invitation with progressive delay to avoid overwhelming mail server
            result = send_invitation_email_task.apply_async(
                args=[
                    invitation.get('invitation_id'),
                    invitation.get('to_email'),
                    invitation.get('inviter_name'),
                    invitation.get('organization_name'),
                    invitation.get('invitation_url'),
                    invitation.get('role'),
                ],
                kwargs={'host': invitation.get('host')},
                # Spread the batch so a course launch does not arrive as one
                # spike. 0.5 s matches the 120/m rate limit in
                # celery_queues.task_annotations, so neither brake idles the
                # other: 300 invitations go out in ~2.5 min. It was 2 s, which
                # pinned a 300-address launch to 10 min no matter what the rate
                # limit allowed.
                countdown=idx * INVITATION_FANOUT_SPACING_SECONDS,
            )
            sent += 1
            results.append(
                {
                    "invitation_id": invitation.get('invitation_id'),
                    "task_id": result.id,
                    "status": "queued",
                }
            )
            logger.info(
                f"📮 Queued invitation {sent}/{len(invitations_data)} "
                f"for invitation {invitation.get('invitation_id')}"
            )

        except Exception as e:
            logger.error(
                f"❌ Failed to queue invitation {invitation.get('invitation_id')}: {e}"
            )
            failed += 1
            results.append(
                {
                    "invitation_id": invitation.get('invitation_id'),
                    "status": "failed",
                    "error": str(e),
                }
            )

    logger.info(f"✅ Bulk invitation processing complete: {sent} queued, {failed} failed")

    return {"sent": sent, "failed": failed, "total": len(invitations_data), "results": results}


def _resolve_notification_brand_host(db, user, notification_type, data) -> Optional[str]:
    """Extension hook: the host whose brand a notification email carries.

    The extended edition knows which recipients use the student product and
    returns its host for them, so the email comes from that brand and links
    there. Community edition, or no opinion: None, which resolves to the
    BenGER brand. Never raises: a failing hook must not drop the email.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs(
        "get_notification_brand_host_fn"
    ):
        try:
            brand_host_fn = getter()
            if brand_host_fn is None:
                continue
            host = brand_host_fn(db, user, notification_type, data)
        except Exception as hook_err:  # defensive: branding must not drop the email
            logger.error(
                f"notification brand hook of {package} failed for user "
                f"{getattr(user, 'id', None)}: {hook_err}"
            )
            try:
                db.rollback()
            except Exception:
                pass
            continue
        if host is not None:
            return host
    return None


@app.task(
    name="emails.send_notification_batch",
    autoretry_for=(OperationalError, DBAPIError),
    retry_kwargs={"max_retries": 3, "countdown": 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_notification_batch_task(notification_data: List[Dict]) -> Dict[str, Any]:
    """Send a batch of in-app-notification emails.

    Replaces the prior pattern in `notification_service.create_notification`
    where `asyncio.create_task(_send_email_notifications(db, ...))` ran the
    sync `requests.post` SendGrid call on the API event loop and reused the
    request-scoped DB session in a fire-and-forget task. Both were
    catastrophic under fan-out (notify_project_created → every org member +
    every superadmin); see 2026-05-18 postmortem.

    Owns its own DB session. Per-recipient SendGrid failures (4xx/5xx) are
    swallowed and counted as `failed` so one bad address doesn't tank the
    whole batch. Task-level retry is narrowed to transient DB errors
    (OperationalError / DBAPIError) — previously `autoretry_for=(Exception,)`
    would burn 3 retries × 60s on any non-DB outer failure
    (ImportError, SendGrid client init crash, …) that no amount of
    retrying would ever fix.
    """
    if not notification_data:
        return {"sent": 0, "failed": 0, "skipped": 0}

    sent = failed = skipped = 0
    db = SessionLocal()
    try:
        from email_service import email_service
        from mailer.branding import is_student_locked_host, resolve_email_brand
        from mailer.notification_links import (
            evaluation_received_path,
            is_submission_notice_type,
        )
        from models import Notification, User
        try:
            from email_validation import is_valid_email
        except ImportError:
            def is_valid_email(e: str) -> bool:
                return "@" in (e or "") and "." in (e or "")

        for notif_dict in notification_data:
            try:
                user = db.query(User).filter(User.id == notif_dict["user_id"]).first()
                if not user or not user.email:
                    skipped += 1
                    continue

                if not is_valid_email(user.email):
                    logger.warning(f"Skipping notification for user {user.id} - invalid email")
                    skipped += 1
                    continue

                if HAS_NOTIFICATION_SERVICE and not NotificationService._user_wants_channel(
                    db, user.id, notif_dict["type"], "email"
                ):
                    skipped += 1
                    continue

                # A grading or returned-submission email links to a page
                # behind login. An account without a password (LTI-provisioned,
                # or never activated) cannot sign in there directly, so it only
                # gets the in-app notification.
                if is_submission_notice_type(notif_dict["type"]) and not getattr(
                    user, "hashed_password", None
                ):
                    skipped += 1
                    continue

                # Hydrate a minimal Notification ORM object — only the
                # attributes the template path reads. We pass an unattached
                # instance, never add it to the session.
                notif = Notification(
                    id=notif_dict.get("id"),
                    user_id=notif_dict["user_id"],
                    type=notif_dict["type"],
                    title=notif_dict.get("title", ""),
                    message=notif_dict.get("message", ""),
                    data=notif_dict.get("data") or {},
                )

                # Brand (From identity, link host) per recipient. Grading
                # notifications also get a link to the page that shows the
                # grading: the student exam page on the student surface,
                # My Tasks otherwise.
                notif_data = notif_dict.get("data") or {}
                brand_host = _resolve_notification_brand_host(
                    db, user, notif_dict["type"], notif_data
                )
                brand = resolve_email_brand(brand_host)
                email_context = {"user_name": getattr(user, "name", None)}
                if is_submission_notice_type(notif_dict["type"]):
                    student_surface = is_student_locked_host(brand_host) or (
                        getattr(user, "preferred_ui_mode", None) == "student"
                    )
                    path = evaluation_received_path(notif_data, student_surface)
                    if path:
                        email_context["action_url"] = brand.frontend_url.rstrip("/") + path

                # `send_notification_email` is `async` but the underlying
                # SendGrid call is sync. Run via asyncio.run on the worker
                # process — Celery doesn't have an event loop by default.
                import asyncio as _aio
                ok = _aio.run(
                    email_service.send_notification_email(
                        user_email=user.email,
                        notification=notif,
                        context=email_context,
                        brand=brand,
                    )
                )
                if ok:
                    sent += 1
                else:
                    failed += 1
            except Exception as e:
                logger.error(
                    f"Notification email failed for {notif_dict.get('user_id')}: {e}"
                )
                failed += 1
    finally:
        db.close()

    logger.info(
        f"📬 send_notification_batch: {sent} sent, {failed} failed, {skipped} skipped"
    )
    return {"sent": sent, "failed": failed, "skipped": skipped, "total": len(notification_data)}


# Label Studio tasks removed - using native annotation system

# NOTE: Label Studio sync function removed - using native annotation system


# Acks late and requeues on worker loss, like the evaluation cells: a pod
# OOM-killed or evicted mid-call would otherwise drop the trial silently and
# leave its ResponseGeneration `running` forever. Redelivery is safe because
# generate_response_impl skips a generation that is already completed,
# stopped, cancelled or paused. The `generation` queue's hard time limit
# (2100s, shared/celery_queues.py) stays well below the Redis broker
# visibility_timeout (7200s, worker_celery.py), so a slow but healthy call is
# never redelivered while it is still running.
#
# A trial for a custom (BYOM) model first takes one of the model's request
# slots (generation/endpoint_slots.py, llm_models.max_concurrent_requests).
# With all taken it goes back to the queue for a few seconds rather than
# sending its request into the provider's queue, where the wait would count
# toward this task's time limit. The retry keeps the task id, so stop and
# supersede still revoke it, and does not count against any retry budget.
@app.task(
    name="tasks.generate_response",
    bind=True,
    max_retries=None,
    acks_late=True,
    reject_on_worker_lost=True,
)
def generate_response(
    self,
    generation_id: str,
    project_id: str,
    task_id: str,
    model_id: str,
    structure_key: str = None,
    force_rerun: bool = False,
    organization_id: str = None,
    run_index: int = 0,
    execution_mode: str = "realtime",
) -> Dict[str, Any]:
    """One trial of a generation job. ``execution_mode`` ``batch``: its
    OpenAI and Anthropic calls go through the providers' Batch APIs
    (``provider_batches``); the trial ends at the first call that waits for
    its batch job and the sweep sends it again once that call has
    answered."""
    import celery_queues
    import provider_batches
    from generation import endpoint_slots

    try:
        slot = endpoint_slots.acquire_for_job(
            model_id,
            self.request.id,
            redis_client_factory=_get_progress_redis,
            session_factory=SessionLocal,
            # Outlives the hard limit, so a killed job's slot frees by expiry.
            lease_seconds=celery_queues.time_limits_for("tasks.generate_response")[1] + 60,
        )
    except endpoint_slots.EndpointBusy as busy:
        logger.debug(f"⏳ {busy}")
        raise self.retry(countdown=busy.retry_in)
    def _generate():
        return generate_response_impl(
            generation_id,
            project_id,
            task_id,
            model_id,
            structure_key,
            force_rerun,
            organization_id,
            run_index,
        )

    try:
        if not provider_batches.is_batch_mode(execution_mode):
            return _generate()
        redispatch = {
            "task": "tasks.generate_response",
            "args": [
                generation_id, project_id, task_id, model_id, structure_key,
                force_rerun, organization_id, run_index,
            ],
            "kwargs": {"execution_mode": execution_mode},
        }
        try:
            with provider_batches.batch_scope(
                "generation", generation_id, f"trial:{run_index}", redispatch
            ):
                return _generate()
        except provider_batches.BatchPending:
            return {
                "status": "batch_pending",
                "generation_id": generation_id,
                "model_id": model_id,
                "run_index": run_index,
            }
    finally:
        if slot is not None:
            slot.release()


# =============================================================================
# Evaluation Task (Issue #763)
# =============================================================================


DISPATCH_STAMP_ATTEMPTS = 3


def _stamp_dispatched(db, evaluation, evaluation_id, dispatched_at) -> bool:
    """Merge ``dispatched_at`` into the run's current metadata once its chord
    is published. The cells are live by then, so a database error here must
    not fail the run: it is retried, then logged."""
    from sqlalchemy.orm.attributes import flag_modified

    from orphaned_evaluation_runs import DISPATCHED_KEY

    for attempt in range(1, DISPATCH_STAMP_ATTEMPTS + 1):
        try:
            db.refresh(evaluation, with_for_update=True)
            evaluation.eval_metadata = {
                **(evaluation.eval_metadata or {}),
                DISPATCHED_KEY: dispatched_at,
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()
            return True
        except SQLAlchemyError:
            logger.warning(
                f"[evaluation {evaluation_id}] could not stamp {DISPATCHED_KEY} "
                f"(attempt {attempt}/{DISPATCH_STAMP_ATTEMPTS})",
                exc_info=True,
            )
            try:
                db.rollback()
            except SQLAlchemyError:
                logger.warning(
                    f"[evaluation {evaluation_id}] rollback failed", exc_info=True
                )
    logger.error(
        f"[evaluation {evaluation_id}] its chord is published but "
        f"{DISPATCHED_KEY} could not be stored; the orphaned-run reaper will "
        "treat it as undispatched once its orchestrator lease has passed."
    )
    return False


@app.task(name="tasks.run_evaluation")
def run_evaluation(
    evaluation_id: str,
    project_id: str,
    evaluation_configs: List[Dict[str, Any]],
    batch_size: int = 100,
    label_config_version: Optional[str] = None,
    evaluate_missing_only: bool = False,
    organization_id: Optional[str] = None,
    task_ids: Optional[List[str]] = None,
    model_ids: Optional[List[str]] = None,
    annotator_user_ids: Optional[List[str]] = None,
    structure_keys: Optional[List[str]] = None,
    outdated_only: bool = False,
    execution_mode: str = "realtime",
) -> Dict[str, Any]:
    """
    Run evaluation based on configured field mappings.

    This task processes evaluations where users configure N:M mappings between
    prediction fields (from LLM generations) and reference fields (from annotations).

    Args:
        evaluation_id: Database ID of Evaluation record
        project_id: Project to evaluate
        evaluation_configs: List of evaluation configurations, each containing:
            - id: Config identifier
            - metric: Metric name (bleu, rouge, bertscore, etc.)
            - prediction_fields: List of fields containing predictions
            - reference_fields: List of fields containing ground truth
            - metric_parameters: Optional dict of metric-specific parameters
            - enabled: Whether this config is active
        batch_size: Number of samples to process per batch
        label_config_version: Optional version filter for generations
        outdated_only: A re-grade: grade only the cells whose current row
            rests on an older grading basis (``grading_basis``), and write
            the rows of submitted answers as drafts a teacher releases.
        execution_mode: ``batch`` sends the OpenAI and Anthropic judge calls
            of the model-generation cells through the providers' Batch APIs
            (``provider_batches``); the cells of submitted answers always
            grade in real time.

    Returns:
        Dictionary with evaluation results and statistics
    """
    version_filter_msg = (
        f" (label_config_version={label_config_version})" if label_config_version else ""
    )
    logger.info(
        f"🎯 Starting evaluation for project {project_id}, "
        f"evaluation {evaluation_id}{version_filter_msg}"
    )
    # E3: surface scope filters at the start of the run so debugging
    # "why did this score only N cells" needs only the log, not the
    # eval_metadata blob. Cheap (just lengths), fires once per run.
    if task_ids or model_ids or annotator_user_ids or structure_keys:
        logger.info(
            f"[evaluation {evaluation_id}] scope filters active: "
            f"task_ids={len(task_ids) if task_ids else 0}, "
            f"model_ids={len(model_ids) if model_ids else 0}, "
            f"annotator_user_ids={len(annotator_user_ids) if annotator_user_ids else 0}, "
            f"structure_keys={len(structure_keys) if structure_keys else 0}"
        )

    try:
        from datetime import datetime

        db = SessionLocal()

        try:
            # Import models here to avoid circular imports
            from models import EvaluationRun, Generation
            from project_models import Annotation, Project, Task

            # Update evaluation status to running
            evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if not evaluation:
                return {
                    "status": "error",
                    "message": f"Evaluation {evaluation_id} not found",
                    "evaluation_id": evaluation_id,
                }

            # Entry guard (issue #198): never flip a terminal or paused run
            # back to 'running'. Covers (a) a pause/cancel landing while the
            # orchestrator message sat in the queue and (b) broker-level
            # redelivery of the orchestrator after the run already finished.
            # Resume/retry flip the run to 'pending' before re-dispatching,
            # so legitimate re-runs pass this guard.
            if evaluation.status in ("completed", "failed", "cancelled", "paused"):
                logger.info(
                    f"run_evaluation: eval {evaluation_id} is '{evaluation.status}' "
                    "at orchestrator entry; skipping dispatch."
                )
                return {
                    "status": "skipped",
                    "reason": f"status_{evaluation.status}",
                    "evaluation_id": evaluation_id,
                }

            # The start, from the database clock like `dispatched_at`, is
            # this orchestrator's lease: a run still undispatched once the
            # hard time limit has passed since then lost its worker process
            # (OOM kill, hard limit), and the beat reaper fails it
            # (shared/orphaned_evaluation_runs.py).
            from sqlalchemy import func as _sql_func
            from sqlalchemy.orm.attributes import flag_modified

            from orphaned_evaluation_runs import DISPATCHED_KEY, STARTED_KEY

            evaluation.status = "running"
            evaluation.eval_metadata = {
                **(evaluation.eval_metadata or {}),
                STARTED_KEY: db.query(_sql_func.clock_timestamp()).scalar().isoformat(),
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()

            # Load project (soft-deleted projects don't run queued jobs).
            project = db.query(Project).filter(Project.id == project_id).first()
            if project is not None and getattr(project, "deleted_at", None) is not None:
                project = None
            if not project:
                evaluation.status = "failed"
                evaluation.error_message = f"Project {project_id} not found"
                db.commit()
                _notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": f"Project {project_id} not found",
                    "evaluation_id": evaluation_id,
                }

            # Filter enabled configs. A metric of a feature flag that is off
            # for the run's owner (text_pattern, variant_experiments, core
            # 2.69) does not run.
            from feature_flags.worker import flag_enabled_or_default
            from metric_filters import without_flagged_metrics

            enabled_configs = without_flagged_metrics(
                [c for c in evaluation_configs if c.get("enabled", True)],
                lambda name: flag_enabled_or_default(db, evaluation.created_by, name),
            )
            # The project's release mode decides, for every config alike,
            # whether its gradings of submitted answers (first gradings and
            # re-gradings) are released or wait for a teacher
            # (grading_basis.apply_release_mode).
            from grading_basis import apply_release_mode, project_release_mode

            enabled_configs = apply_release_mode(
                enabled_configs, project_release_mode(project, enabled_configs)
            )
            if not enabled_configs:
                evaluation.status = "failed"
                evaluation.error_message = "No enabled evaluation configurations"
                db.commit()
                _notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No enabled evaluation configurations",
                    "evaluation_id": evaluation_id,
                }

            # Billing (extended edition): the policy may name the org whose
            # keys this run spends, or refuse the run when that org cannot
            # pay. A refused run fails with the reason before any judge run.
            (
                organization_id,
                batch_billing_block,
                batch_billing_authorized,
            ) = _apply_batch_billing(
                db,
                evaluation=evaluation,
                project=project,
                organization_id=organization_id,
                configs=enabled_configs,
            )
            if batch_billing_block:
                return {
                    "status": "blocked",
                    "evaluation_id": evaluation_id,
                    "block": batch_billing_block,
                }

            # Probe the task set up-front so we can short-circuit before
            # creating any EvaluationJudgeRun rows. Avoids leaving orphan
            # judge_runs behind when the project has no tasks at all.
            _probe_tasks_query = db.query(Task).filter(Task.project_id == project_id)
            if task_ids:
                _probe_tasks_query = _probe_tasks_query.filter(Task.id.in_(task_ids))
            _probe_tasks_count = _probe_tasks_query.limit(1).all()
            if not _probe_tasks_count:
                evaluation.status = "failed"
                evaluation.error_message = "No tasks found in project"
                db.commit()
                _notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No tasks found in project",
                    "evaluation_id": evaluation_id,
                }

            # ── Resolve judge config to (judge_model_id, run_index) pairs ──
            # The `metric_parameters.judges` shape (migration 042) is a list of
            # `{judge_model_id, runs}` entries: supports same-model multi-run
            # AND judge ensembles under one schema. Migration 042 backfilled
            # any pre-existing `judge_model` keys to this shape; the soft
            # fallback below covers projects whose evaluation_config wasn't
            # touched since the migration ran.
            #
            # For each (config, judge_model, run_index) we:
            #   1. Insert one `EvaluationJudgeRun` row (status=running).
            #   2. Instantiate one `LLMJudgeEvaluator` scoped to that judge.
            #   3. Stash both in `judge_runs_by_config[config_id]` so the
            #      per-task loop can iterate and emit one TaskEvaluation per
            #      judge_run.
            # At the end of evaluation we walk the list and mark each judge_run
            # `completed`/`failed`; the parent EvaluationRun status is then
            # aggregated from these children.
            from model_defaults import DEFAULT_JUDGE_MODEL_ID
            from models import EvaluationJudgeRun
            import uuid as _uuid_judge

            # Shared with the cost estimate, so both read a config's judges
            # the same way.
            from evaluation_planning import resolve_judges as _resolve_judges

            # Cache (judge_model_id, run_index) -> judge_run_id within this
            # evaluation so multiple metrics that share the same judge reuse
            # the same EvaluationJudgeRun row instead of colliding on the
            # uq_evaluation_judge_runs unique constraint.
            _judge_run_cache: Dict[tuple, str] = {}

            def _create_judge_run(judge_model_id: Optional[str], run_index: int,
                                  params_snapshot: Optional[Dict[str, Any]]) -> str:
                cache_key = (judge_model_id, run_index)
                if cache_key in _judge_run_cache:
                    return _judge_run_cache[cache_key]
                existing = db.query(EvaluationJudgeRun).filter(
                    EvaluationJudgeRun.evaluation_id == evaluation_id,
                    EvaluationJudgeRun.judge_model_id == judge_model_id,
                    EvaluationJudgeRun.run_index == run_index,
                ).first()
                if existing:
                    # Reusing a judge_run a prior cancel left terminal
                    # (status='failed'/'cancelled') — e.g. a missing-only resume
                    # into the same EvaluationRun. Revive it to 'running' so it
                    # reflects the in-progress regrade and the finalizer
                    # reconciles it from produced rows rather than carrying a
                    # stale terminal status into this run.
                    if existing.status in ("failed", "cancelled"):
                        existing.status = "running"
                        existing.error_message = None
                        existing.completed_at = None
                        existing.started_at = datetime.now()
                        db.commit()
                    _judge_run_cache[cache_key] = existing.id
                    return existing.id
                jr_id = str(_uuid_judge.uuid4())
                jr = EvaluationJudgeRun(
                    id=jr_id,
                    evaluation_id=evaluation_id,
                    judge_model_id=judge_model_id,
                    run_index=run_index,
                    status="running",
                    started_at=datetime.now(),
                    metric_parameters_snapshot=params_snapshot or None,
                )
                db.add(jr)
                db.commit()
                _judge_run_cache[cache_key] = jr_id
                return jr_id

            # judge_runs_by_config[config_id] = list of dicts with keys:
            #   judge_model_id, run_index, judge_run_id, evaluator (or None)
            #
            # Order matters — preserves the user-configured judges list so the
            # UI's "first judge" / "second judge" labelling stays stable.
            judge_runs_by_config: Dict[str, List[Dict[str, Any]]] = {}
            # Legacy single-judge dicts kept for guard logic + backwards-compat
            # in code paths that haven't been ported to iterate `judge_runs_by_config`
            # yet (e.g. annotation-evaluation and immediate-eval paths). They
            # always point at the FIRST judge_run for the config.
            llm_judge_evaluators: Dict[str, Any] = {}
            llm_judge_run_ids: Dict[str, str] = {}
            default_judge_run_id: Optional[str] = None

            for config in enabled_configs:
                metric = config.get("metric", "")
                if metric.startswith("llm_judge_"):
                    config_id = config.get("id", "unknown")
                    # `or {}`: the key is often PRESENT with a null value
                    # (EvaluationConfigItem.metric_parameters is Optional and
                    # serializes as None) — a plain dict default only covers
                    # the absent-key case and `_resolve_judges(None)` crashed
                    # the whole orchestrator (AttributeError on .get).
                    params = config.get("metric_parameters") or {}
                    judges_list = _resolve_judges(params)

                    triggered_by = (
                        evaluation.eval_metadata.get("triggered_by")
                        if evaluation.eval_metadata
                        else None
                    )
                    if not triggered_by:
                        logger.warning(
                            f"LLM judge config {config_id} has no triggered_by user - skipping"
                        )
                        continue

                    judge_runs_by_config.setdefault(config_id, [])

                    # One EvaluationJudgeRun + one evaluator per (judge, run).
                    for judge_entry in judges_list:
                        judge_model = judge_entry.get("judge_model_id") or DEFAULT_JUDGE_MODEL_ID
                        runs = max(1, int(judge_entry.get("runs", 1) or 1))
                        # Tiered parameter resolution for judges (mode='evaluation').
                        # Pulls model.recommended_parameters from the catalog so
                        # the judge call honors provider-recommended defaults
                        # when metric_parameters doesn't pin a value. Snapshots
                        # the same _param_provenance shape into the judge_run
                        # for academic-rigor traceability.
                        judge_model_obj = (
                            db.query(DBLLMModel).filter(DBLLMModel.id == judge_model).first()
                        )
                        judge_recommended = (
                            getattr(judge_model_obj, "recommended_parameters", None) or None
                        )
                        for run_index in range(runs):
                            judge_provenance: Dict[str, Dict[str, Any]] = {}

                            def _resolve_judge(key: str, fallback_default: Any = None):
                                value, source, rec_at_trigger = _resolve_param(
                                    key=key,
                                    mode="evaluation",
                                    model_recommended=judge_recommended,
                                    project_cfg=None,        # eval defaults are per-config
                                    per_model_cfg=params,    # metric_parameters wins
                                )
                                if value is None and fallback_default is not None:
                                    value = fallback_default
                                judge_provenance[key] = {
                                    "value": value,
                                    "source": source,
                                    "recommended_at_trigger": rec_at_trigger,
                                }
                                return value

                            judge_temp = _resolve_judge("temperature", 0.0)
                            judge_max_tokens = _apply_metric_max_tokens_floor(
                                metric,
                                _resolve_judge("max_tokens", 500),
                                (judge_provenance.get("max_tokens") or {}).get("source"),
                                judge_provenance,
                            )
                            judge_seed_base = _resolve_judge("seed", 42)
                            # Apply per-model temperature constraint (e.g. Opus
                            # 4.7 requires 1.0, GPT-5 forces 1.0, DeepSeek-R1
                            # min 0.6). Mirror of the generation-side clamp so
                            # the judge call respects the same hard limits.
                            judge_constraints = (
                                getattr(judge_model_obj, "parameter_constraints", None) or None
                            )
                            judge_temp, _temp_clamped_from = clamp_temperature_to_constraint(
                                judge_temp, judge_constraints
                            )
                            if _temp_clamped_from is not None and "temperature" in judge_provenance:
                                judge_provenance["temperature"]["clamped_from"] = _temp_clamped_from
                                judge_provenance["temperature"]["value"] = judge_temp
                            judge_seed = int(judge_seed_base or 42) + run_index
                            # Record the actual seed sent to the judge in
                            # provenance, plus the pre-perturbation base
                            # so an analyst can see the multi-run offset.
                            if "seed" in judge_provenance and run_index > 0:
                                judge_provenance["seed"]["value"] = judge_seed
                                judge_provenance["seed"]["multi_run_offset"] = run_index
                                judge_provenance["seed"]["pre_perturbation"] = judge_seed_base

                            jr_id = _create_judge_run(
                                judge_model_id=judge_model,
                                run_index=run_index,
                                params_snapshot={
                                    **params,
                                    "_resolved_judge": judge_model,
                                    "_run_index": run_index,
                                    "_param_provenance": judge_provenance,
                                },
                            )
                            evaluator = None
                            init_failure = "judge initialization failed"
                            try:
                                from ml_evaluation.llm_judge_evaluator import create_llm_judge_for_user

                                provider = _get_provider_from_model(judge_model)
                                evaluator = create_llm_judge_for_user(
                                    db=db,
                                    user_id=triggered_by,
                                    provider=provider,
                                    judge_model=judge_model,
                                    temperature=judge_temp,
                                    max_tokens=judge_max_tokens,
                                    criteria=params.get("dimensions"),
                                    custom_criteria=params.get("custom_criteria"),
                                    custom_prompt_template=params.get("custom_prompt_template"),
                                    answer_type=params.get("answer_type"),
                                    field_mappings=params.get("field_mappings"),
                                    score_scale=params.get("score_scale", "1-5"),
                                    reasoning_effort=params.get("reasoning_effort"),
                                    organization_id=organization_id,
                                    seed=judge_seed,
                                    project_id=project_id,
                                    org_billing_authorized=batch_billing_authorized,
                                )
                                e2e_test_mode = os.environ.get("E2E_TEST_MODE") == "true"
                                if not (evaluator.ai_service or e2e_test_mode):
                                    logger.warning(
                                        f"LLM judge for config {config_id} judge {judge_model} run {run_index} has no AI service - judge_run will be marked failed"
                                    )
                                    evaluator = None
                                else:
                                    key_source = f"org {organization_id}" if organization_id else f"user {triggered_by}"
                                    mode = " (mock/E2E)" if not evaluator.ai_service else ""
                                    logger.info(
                                        f"Initialized LLM judge for config {config_id} model {judge_model} run {run_index} (key via {key_source}){mode}"
                                    )
                            except Exception as init_err:
                                from model_availability import InactiveModelError

                                if isinstance(init_err, InactiveModelError):
                                    # A retired judge: no mock stands in, and
                                    # the judge run says why it failed.
                                    init_failure = str(init_err)
                                    logger.error(
                                        f"LLM judge for config {config_id} run {run_index}: {init_err}"
                                    )
                                elif os.environ.get("E2E_TEST_MODE") == "true":
                                    from ml_evaluation.llm_judge_evaluator import LLMJudgeEvaluator

                                    evaluator = LLMJudgeEvaluator(
                                        criteria=params.get("dimensions") if params else None,
                                        score_scale="0-1",
                                    )
                                    logger.info(
                                        f"Using mock LLM judge for E2E test config {config_id} {judge_model} run {run_index} (init failed: {init_err})"
                                    )
                                else:
                                    logger.error(
                                        f"Failed to initialize LLM judge for config {config_id} {judge_model} run {run_index}: {init_err}"
                                    )

                            if evaluator is None:
                                # Mark this judge_run failed up front so the
                                # parent aggregator sees the truth.
                                _jr = db.query(EvaluationJudgeRun).filter(
                                    EvaluationJudgeRun.id == jr_id
                                ).first()
                                if _jr:
                                    _jr.status = "failed"
                                    _jr.error_message = init_failure
                                    _jr.completed_at = datetime.now()
                                    db.commit()

                            # Stash the construction kwargs alongside the
                            # in-memory evaluator. Sub-tasks (post-fan-out)
                            # need to re-instantiate the evaluator per worker
                            # process via `create_llm_judge_for_user` — they
                            # can't be passed the already-built evaluator
                            # instance (not picklable across Celery). The
                            # orchestrator is the one place all the param
                            # resolution (`_resolve_judge`, temperature
                            # clamping, per-run seed perturbation) happens;
                            # stashing the resolved kwargs here threads the
                            # decision through to sub-tasks unchanged.
                            judge_evaluator_kwargs = {
                                "judge_model": judge_model,
                                "provider": provider,
                                "temperature": judge_temp,
                                "max_tokens": judge_max_tokens,
                                "criteria": params.get("dimensions"),
                                "custom_criteria": params.get("custom_criteria"),
                                "custom_prompt_template": params.get("custom_prompt_template"),
                                "answer_type": params.get("answer_type"),
                                "field_mappings": params.get("field_mappings"),
                                "score_scale": params.get("score_scale", "1-5"),
                                "thinking_budget": params.get("thinking_budget"),
                                "reasoning_effort": params.get("reasoning_effort"),
                                "seed": judge_seed,
                            }
                            judge_runs_by_config[config_id].append({
                                "judge_model_id": judge_model,
                                "run_index": run_index,
                                "judge_run_id": jr_id,
                                "evaluator": evaluator,
                                "judge_evaluator_kwargs": judge_evaluator_kwargs,
                            })

                    # Populate legacy single-judge maps from the first
                    # successfully-initialized judge_run for backwards-compat
                    # with code paths that still index by config_id (the guard
                    # at the top of the per-task loop, the annotation-eval and
                    # immediate-eval paths). Skips configs whose every judge
                    # failed to init — the guard then writes a terminal-error
                    # row instead of silently corrupting the run.
                    for entry in judge_runs_by_config.get(config_id, []):
                        if entry["evaluator"] is not None:
                            llm_judge_evaluators[config_id] = entry["evaluator"]
                            llm_judge_run_ids[config_id] = entry["judge_run_id"]
                            break
                else:
                    if default_judge_run_id is None:
                        default_judge_run_id = _create_judge_run(
                            judge_model_id=None,
                            run_index=0,
                            params_snapshot=None,
                        )

            # ── Work-unit enumeration ───────────────────────────────────────────
            #
            # Replaces the prior in-process loop that did the actual evaluation
            # work. The orchestrator now ONLY enumerates what's left to do
            # (tasks × generations and tasks × annotations after applying
            # scope filters + `evaluate_missing_only` skip set), then
            # dispatches one Celery sub-task per cell via a chord. Cell
            # sub-tasks run in parallel across the worker pool; the chord
            # callback (`finalize_evaluation_run`) aggregates child statuses
            # and computes the final metrics dict exactly once when every
            # header sub-task has finished.

            # What to grade comes from the shared planner, which the cost
            # estimate also prices (services/shared/evaluation_planning.py):
            # the run's tasks, each config's side, and one cell per subject
            # left after the scope filters and the missing-only skip set.
            # Every task of the project is planned; this used to load at most
            # batch_size * 10 tasks in no fixed order, so larger projects
            # (EKK 27.06: 3273 tasks) were graded only partly per run.
            from evaluation_planning import plan_evaluation

            plan = plan_evaluation(
                db,
                project_id,
                enabled_configs,
                task_ids=task_ids,
                model_ids=model_ids,
                annotator_user_ids=annotator_user_ids,
                structure_keys=structure_keys,
                label_config_version=label_config_version,
                missing_only=evaluate_missing_only,
                outdated_only=outdated_only,
            )
            run_task_ids = plan.task_ids

            if not run_task_ids:
                evaluation.status = "failed"
                evaluation.error_message = "No tasks found in project"
                db.commit()
                _notify_evaluation_failed(db, evaluation)
                return {
                    "status": "error",
                    "message": "No tasks found in project",
                    "evaluation_id": evaluation_id,
                }

            logger.info(f"Loaded {len(run_task_ids)} tasks for evaluation enumeration")
            if annotator_user_ids:
                logger.info(
                    f"[evaluation {evaluation_id}] annotator_user_ids filter active "
                    f"({len(annotator_user_ids)} ids); annotation pool reduced from "
                    f"{plan.ann_pre_filter} to {plan.ann_pool_scoped}"
                )

            config_sides = plan.config_sides
            classifier_unavailable = plan.classifier_unavailable
            gen_cells = plan.gen_cells
            ann_cells = plan.ann_cells
            gen_pool_scoped = plan.gen_pool_scoped
            ann_pool_scoped = plan.ann_pool_scoped
            ann_pre_filter = plan.ann_pre_filter
            generation_filters_active = plan.generation_filters_active
            has_human_config = any(s["human_fields"] for s in config_sides)
            has_llm_config = any(s["llm_fields"] for s in config_sides)

            # Fit IDF over the project field's whole corpus, pooled across
            # systems, then add the cells whose stored MoverScore rests on
            # another IDF, so the field's current scores share one IDF.
            # Resume reuses the frozen weights. A failing config fails alone.
            from evaluation_run_models import MOVERSCORE_CORPORA_KEY

            moverscore_corpora = (evaluation.eval_metadata or {}).get(MOVERSCORE_CORPORA_KEY)
            if any(c.get("metric") == "moverscore" for c in enabled_configs):
                from evaluation.moverscore_corpus import (
                    corpus_plan,
                    plan_rescoring,
                    prepare_run_corpora,
                )

                corpus_scope = corpus_plan(db, project_id, enabled_configs)
                if moverscore_corpora is None:
                    moverscore_corpora = prepare_run_corpora(db, corpus_scope, enabled_configs)
                plan_rescoring(db, project_id, plan, corpus_scope, moverscore_corpora, enabled_configs)

            # ── Build serialized judge_run_ids_by_config for Celery kwargs ────
            # The full `judge_runs_by_config` dict (built upstream during judge
            # setup, lines 2516-2724) carries non-serializable `evaluator`
            # instances. Sub-tasks reconstruct evaluators per-process via
            # `_reconstruct_judge_evaluators_for_cell` — orchestrator only
            # needs to pass the IDs they should attach to.
            judge_run_ids_by_config_serializable = {
                cid: [
                    {
                        "judge_model_id": e.get("judge_model_id"),
                        "run_index": e.get("run_index"),
                        "judge_run_id": e.get("judge_run_id"),
                        # Threaded through to sub-tasks so each worker process
                        # can re-instantiate the LLMJudgeEvaluator without
                        # redoing param resolution. See orchestrator's
                        # judge-init block for the source of these values.
                        "judge_evaluator_kwargs": e.get("judge_evaluator_kwargs"),
                    }
                    for e in entries
                ]
                for cid, entries in judge_runs_by_config.items()
            }

            # Persist dispatch metadata so finalize can find judge_run IDs
            # when building the `judges_by_config` summary.
            cells_dispatched = len(gen_cells) + len(ann_cells)
            # A resume or retry dispatches only the cells left; the run's
            # progress counts the cells it graded before against its total.
            from models import TaskEvaluation

            dispatched_gen_ids = {gen_id for _t, gen_id, _d in gen_cells}
            dispatched_ann_ids = {ann_id for _t, ann_id, _d in ann_cells}
            graded_gen_ids = set()
            graded_ann_ids = set()
            for graded_gen_id, graded_ann_id in (
                db.query(TaskEvaluation.generation_id, TaskEvaluation.annotation_id)
                .filter(TaskEvaluation.evaluation_id == evaluation_id)
                .distinct()
            ):
                if graded_gen_id is not None:
                    graded_gen_ids.add(graded_gen_id)
                if graded_ann_id is not None:
                    graded_ann_ids.add(graded_ann_id)
            cells_graded_before_dispatch = len(graded_gen_ids - dispatched_gen_ids) + len(
                graded_ann_ids - dispatched_ann_ids
            )
            dispatched_at = db.query(_sql_func.clock_timestamp()).scalar().isoformat()

            # Raw pool counts distinguish "the filters excluded everything"
            # from "there was nothing there". Only queried when a side
            # produced no subject, so the happy path costs nothing.
            gen_pool_raw = 0
            ann_pool_raw = 0
            if has_llm_config and gen_pool_scoped == 0:
                gen_pool_raw = (
                    db.query(Generation)
                    .filter(Generation.task_id.in_(run_task_ids))
                    .count()
                )
            if has_human_config and ann_pool_scoped == 0:
                ann_pool_raw = (
                    db.query(Annotation)
                    .filter(Annotation.task_id.in_(run_task_ids))
                    .count()
                )

            match_records = []
            for side in config_sides:
                reason = _classify_config_match(
                    side,
                    gen_cells=gen_cells,
                    ann_cells=ann_cells,
                    gen_pool_scoped=gen_pool_scoped,
                    gen_pool_raw=gen_pool_raw,
                    ann_pool_scoped=ann_pool_scoped,
                    ann_pool_raw=ann_pool_raw,
                    ann_pre_filter=ann_pre_filter,
                    # A re-grade with nothing outdated left is "already
                    # graded" too: every cell rests on the current basis.
                    missing_only=evaluate_missing_only or outdated_only,
                    generation_filters_active=generation_filters_active,
                    annotator_filter_active=bool(annotator_user_ids),
                    classifier_unavailable=classifier_unavailable,
                )
                match_records.append({**side, "reason": reason})

            # What the run's tasks hold on EACH side, so a config that matched
            # nothing can say what it could have graded instead. The scoped
            # pools above are 0 for a side this run never enumerated, which
            # made a model-side run over an exam log `ann_pool=0` although the
            # exam had answers. Counted only when some config matched nothing,
            # so the happy path runs no extra query.
            subject_counts = None
            if any(r["reason"] is not None for r in match_records):
                subject_counts = {
                    "generations": (
                        db.query(Generation)
                        .filter(Generation.task_id.in_(run_task_ids))
                        .count()
                    ),
                    "answers": (
                        db.query(Annotation)
                        .filter(
                            Annotation.task_id.in_(run_task_ids),
                            Annotation.was_cancelled == False,  # noqa: E712
                        )
                        .count()
                    ),
                }
                for rec in match_records:
                    if rec["reason"] is None:
                        continue
                    logger.warning(
                        f"[evaluation {evaluation_id}] config "
                        f"{rec['config_id']} ({rec['metric']}) matched 0 "
                        f"cells: {rec['reason']} (human={rec['human_fields']}, "
                        f"llm={rec['llm_fields']}, "
                        f"generations={subject_counts['generations']}, "
                        f"answers={subject_counts['answers']})"
                    )
                _attach_subject_counts(match_records, subject_counts)

            evaluation.eval_metadata = {
                **{
                    key: value
                    for key, value in (evaluation.eval_metadata or {}).items()
                    if key != DISPATCHED_KEY
                },
                MOVERSCORE_CORPORA_KEY: moverscore_corpora or {},
                "cells_dispatched": cells_dispatched,
                "cells_graded_before_dispatch": cells_graded_before_dispatch,
                "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                "gen_cells_dispatched": len(gen_cells),
                "ann_cells_dispatched": len(ann_cells),
                "match_by_config": {r["config_id"]: r for r in match_records},
                "configs_matched": sum(1 for r in match_records if r["reason"] is None),
                "configs_unmatched": sum(
                    1 for r in match_records if r["reason"] is not None
                ),
                # Cells the missing-only skip removed. The UI already renders
                # this when non-zero; nothing wrote it until now, which is part
                # of why a legitimate no-op looked identical to a broken run.
                "samples_skipped": max(0, gen_pool_scoped - len(gen_cells))
                + max(0, ann_pool_scoped - len(ann_cells)),
            }
            flag_modified(evaluation, "eval_metadata")
            db.commit()

            # Nothing dispatched. Two very different situations used to land
            # here and both reported success: everything was already graded
            # (legitimate), or the configuration asks for something that
            # cannot exist (a misconfiguration nobody was told about).
            if cells_dispatched == 0:
                should_fail, diagnostic = _summarize_config_match(
                    match_records, subject_counts=subject_counts
                )
                evaluation.completed_at = datetime.now()
                evaluation.samples_evaluated = 0
                evaluation.metrics = {}
                from evaluation_run_models import label_run_from_rows
                label_run_from_rows(db, evaluation)
                eval_meta_after = evaluation.eval_metadata or {}
                eval_meta_after.update({
                    DISPATCHED_KEY: dispatched_at,
                    "samples_passed": 0,
                    "samples_failed": 0,
                    "pass_rate": 0,
                    "any_judge_failed": False,
                })

                if should_fail:
                    evaluation.status = "failed"
                    evaluation.error_message = diagnostic
                    # Claiming results exist when none do is what made the
                    # empty results panel look like a rendering problem.
                    evaluation.has_sample_results = False
                    eval_meta_after["note"] = (
                        "no cells matched the evaluation configuration"
                    )
                    # Children were created `running` and never settled; a
                    # terminal parent with running children is exactly the
                    # drift `_finalize_judge_runs_by_rows` exists to kill.
                    try:
                        _finalize_judge_runs_by_rows(db, evaluation_id)
                    except Exception:  # pragma: no cover - defensive
                        logger.warning(
                            f"[evaluation {evaluation_id}] could not settle "
                            f"judge runs after a zero-match run",
                            exc_info=True,
                        )
                else:
                    evaluation.status = "completed"
                    evaluation.has_sample_results = True
                    eval_meta_after["note"] = (
                        "no cells to dispatch (missing-only short-circuit)"
                    )
                    _settle_judge_runs_as_noop(db, evaluation_id)

                evaluation.eval_metadata = eval_meta_after
                flag_modified(evaluation, "eval_metadata")
                db.commit()

                if should_fail:
                    logger.error(
                        f"❌ Eval {evaluation_id} matched nothing: {diagnostic}"
                    )
                    _notify_evaluation_failed(db, evaluation)
                    return {
                        "status": "error",
                        "message": diagnostic,
                        "evaluation_id": evaluation_id,
                        "cells_dispatched": 0,
                        "samples_evaluated": 0,
                    }

                logger.info(
                    f"Eval {evaluation_id} short-circuited: 0 cells to dispatch "
                    f"(every config already fully evaluated)"
                )
                return {
                    "status": "success",
                    "evaluation_id": evaluation_id,
                    "cells_dispatched": 0,
                    "samples_evaluated": 0,
                }

            # ── Chord dispatch ────────────────────────────────────────────────
            # One Celery sub-task per cell, all dispatched to the dedicated
            # `evaluation` queue. The chord callback `finalize_evaluation_run`
            # runs exactly once after every header sub-task finishes (success
            # or failure — chord doesn't gate on success).
            from celery import chord

            triggered_by = (
                evaluation.eval_metadata.get("triggered_by")
                if evaluation.eval_metadata else None
            )

            # A re-grade cell runs only the configs it re-grades; in a review
            # project it writes its answer rows as drafts, in an immediate
            # one they replace the visible grading (grading_basis.stamp_rows).
            regrade_kwargs = {"regrade": True} if outdated_only else {}
            # Batch execution applies to the model-generation cells only:
            # a submitted answer (an exam, a solver) is never graded late.
            import provider_batches

            batch_kwargs = (
                {"execution_mode": provider_batches.BATCH}
                if provider_batches.is_batch_mode(execution_mode)
                else {}
            )
            header_sigs = []
            for (cell_task_id, cell_gen_id, cell_already_done) in gen_cells:
                header_sigs.append(
                    evaluate_generation_cell.signature(
                        kwargs={
                            "evaluation_id": evaluation_id,
                            "task_id": cell_task_id,
                            "generation_id": cell_gen_id,
                            "project_id": project_id,
                            "configs_for_cell": plan.configs_for_cell(cell_gen_id, enabled_configs),
                            "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                            "default_judge_run_id": default_judge_run_id,
                            "organization_id": organization_id,
                            "triggered_by_user_id": triggered_by,
                            "label_config_version": label_config_version,
                            "already_evaluated_field_keys": cell_already_done,
                            **regrade_kwargs,
                            **batch_kwargs,
                        },
                    )
                )
            for (cell_task_id, cell_ann_id, cell_already_done) in ann_cells:
                header_sigs.append(
                    evaluate_annotation_cell.signature(
                        kwargs={
                            "evaluation_id": evaluation_id,
                            "task_id": cell_task_id,
                            "annotation_id": cell_ann_id,
                            "project_id": project_id,
                            "configs_for_cell": plan.configs_for_cell(cell_ann_id, enabled_configs),
                            "judge_run_ids_by_config": judge_run_ids_by_config_serializable,
                            "default_judge_run_id": default_judge_run_id,
                            "organization_id": organization_id,
                            "triggered_by_user_id": triggered_by,
                            "already_evaluated_field_keys": cell_already_done,
                            **regrade_kwargs,
                        },
                    )
                )

            # Final cancel check just before chord dispatch. The
            # orchestrator's setup phase (judge_run creation, work-unit
            # enumeration, missing-only preload) can run for ~25 s on a
            # ZJS-scale eval; an admin or operator hitting Cancel during
            # that window should stop us BEFORE we fan out 6940 sub-tasks
            # that each immediately short-circuit on their own
            # parent-status check. Saves Celery message churn + worker
            # CPU for no useful work.
            db.refresh(evaluation)
            if evaluation.status in ("cancelled", "failed", "completed", "paused"):
                logger.info(
                    f"Eval {evaluation_id} reached status "
                    f"'{evaluation.status}' during orchestrator setup; "
                    "skipping chord dispatch."
                )
                return {
                    "status": "cancelled_before_dispatch",
                    "evaluation_id": evaluation_id,
                    "current_status": evaluation.status,
                    "cells_would_have_dispatched": cells_dispatched,
                }

            callback_sig = finalize_evaluation_run.signature(
                kwargs={"evaluation_id": evaluation_id},
            )

            chord_result = chord(header_sigs)(callback_sig)

            _stamp_dispatched(db, evaluation, evaluation_id, dispatched_at)

            logger.info(
                f"✅ Dispatched {len(header_sigs)} eval cell sub-tasks for evaluation "
                f"{evaluation_id} (gen: {len(gen_cells)}, ann: {len(ann_cells)}); "
                f"chord callback id={chord_result.id}"
            )

            return {
                "status": "dispatched",
                "evaluation_id": evaluation_id,
                "project_id": project_id,
                "cells_dispatched": cells_dispatched,
                "gen_cells": len(gen_cells),
                "ann_cells": len(ann_cells),
                "chord_id": chord_result.id,
            }

        finally:
            db.close()

    except Exception as e:
        logger.error(f"Error in run_evaluation: {e}", exc_info=True)

        # Update evaluation status to failed
        try:
            db = SessionLocal()
            from datetime import datetime

            from models import EvaluationRun

            evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if evaluation:
                evaluation.status = "failed"
                evaluation.error_message = str(e)
                evaluation.completed_at = datetime.now()
                db.commit()

                _notify_evaluation_failed(db, evaluation, str(e))

            db.close()
        except Exception as update_error:
            logger.error(f"Failed to update evaluation status: {update_error}")

        return {
            "status": "error",
            "message": str(e),
            "evaluation_id": evaluation_id,
        }


# Backward-compatible alias so in-flight Celery messages with the old task name still work
run_multi_field_evaluation = app.task(name="tasks.run_multi_field_evaluation")(run_evaluation)


def _get_provider_from_model(model_id: str) -> str:
    """Determine LLM provider from model ID."""
    from ai_services.provider_capabilities import get_provider_from_model
    return get_provider_from_model(model_id)


# =============================================================================
# Immediate Falllösung Evaluation Task
# =============================================================================


def _immediate_eval_metadata():
    """Return standard eval_metadata and metrics for immediate EvaluationRun records."""
    return {
        "metrics": {"llm_judge_falloesung": True},
        "eval_metadata": {
            "evaluation_type": "llm_judge",
            "evaluation_configs": [{
                "id": "immediate_llm_judge_falloesung",
                "metric": "llm_judge_falloesung",
                "display_name": "LLM Judge Falllösung",
                "enabled": True,
            }],
        },
    }


# Phase 5: Falllösung Celery task + persistence helpers moved to
# benger-extended/benger_extended/workers/falloesung_tasks.py.
# Registered into this Celery app via
# benger_extended.workers.register_tasks(app) at worker startup
# (see worker bootstrap at the bottom of this file).


# =============================================================================
# Unified Single-Sample Evaluation Task
# =============================================================================


def _get_grading_dispatch_policy_fn():
    """Extension hook: per-grading dispatch policy (extended edition only).

    The extended edition can re-route which org's API key a grading resolves
    against and override judge models per grading (e.g. subscription-tier
    models) — and that policy must see EVERY dispatch path (client-fired
    immediate eval, the annotation-submit hook, timer auto-submit, the
    recovery sweep), which all funnel through run_single_sample_evaluation.
    Community edition: returns None (no-op). The first package (in
    BENGER_EXTENSIONS order) that provides the getter owns the policy.
    """
    import extension_registry

    return extension_registry.first_worker_attr(
        "get_grading_dispatch_policy_fn", call=True
    )


def _unpack_grading_dispatch_policy(result):
    """``(org_id, configs, org_billing_authorized, billing_block)`` from a
    dispatch-policy result.

    The tuple grew over time; every length is still accepted:
      * 2: ``(org_id, configs)`` (oldest packages): not authorized, no block;
      * 3: adds the policy-asserted consumer-billing authorization (an
        entitled non-member on an org-pays project);
      * 4: adds the billing block (CORE 2.20): None, or why this grading must
        not run (normalized to a dict with at least ``reason``).
    Anything else raises, and the caller keeps the dispatched values.
    """
    if not isinstance(result, (tuple, list)) or len(result) not in (2, 3, 4):
        raise ValueError(f"unexpected grading dispatch policy result: {result!r}")
    org_id, configs = result[0], result[1]
    authorized = bool(result[2]) if len(result) >= 3 else False
    block = None
    if len(result) == 4 and result[3]:
        from immediate_eval_dispatch import normalize_billing_block

        block = normalize_billing_block(result[3])
    return org_id, configs, authorized, block


def _get_batch_evaluation_policy_fn():
    """The batch billing policy callable, or None (community edition, or no
    package with the hook). The first package (in BENGER_EXTENSIONS order)
    that provides the getter owns the policy."""
    import extension_registry

    return extension_registry.first_worker_attr(
        "get_batch_evaluation_policy_fn", call=True
    )


def _apply_batch_evaluation_policy(
    db, *, project, user_id, organization_id, configs, evaluation_id
):
    """Extension hook: ``(organization_id, billing_block, org_billing_authorized)``
    for a batch run.

    The extended edition may bill a batch run to another organization (for
    an exam an LMS activity points at, the connection's organization) or
    refuse it when that organization cannot pay. The third element lets a
    starter who is not a member of that organization spend its keys; it is
    derived by the policy from database state, never read from a payload.
    The policy may return the older 2-tuple (not authorized). Community
    edition, a package without the hook, a failing hook or an unexpected
    result: the dispatched organization, no block, not authorized.
    """
    try:
        policy_fn = _get_batch_evaluation_policy_fn()
        if policy_fn is None or not user_id:
            return organization_id, None, False
        result = policy_fn(
            db,
            project=project,
            user_id=str(user_id),
            organization_id=organization_id,
            configs=configs,
        )
        if not isinstance(result, (tuple, list)) or len(result) not in (2, 3):
            raise ValueError(f"unexpected batch evaluation policy result: {result!r}")
        from immediate_eval_dispatch import normalize_billing_block

        authorized = bool(result[2]) if len(result) == 3 else False
        block = normalize_billing_block(result[1])
        return result[0], block, authorized and block is None
    except Exception as policy_err:
        logger.error(
            f"[evaluation {evaluation_id}] batch billing policy failed: {policy_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return organization_id, None, False


def _batch_cell_billing_authorized(
    db, *, project_id, user_id, organization_id, configs
) -> bool:
    """Inside one evaluation cell: may the batch starter spend the keys of
    ``organization_id``?

    Re-runs the batch billing policy in this process (the flag never travels
    in the task payload). True only when the policy still names the same
    organization, refuses nothing and grants the authorization.
    """
    if not (project_id and user_id and organization_id):
        return False
    if _get_batch_evaluation_policy_fn() is None:
        return False
    try:
        from project_models import Project

        project = db.query(Project).filter(Project.id == str(project_id)).first()
    except Exception as lookup_err:
        logger.warning(
            f"Sub-task: project lookup for the billing check failed: {lookup_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return False
    if project is None:
        return False
    # Savepoint: a failed query inside the policy (answered with a
    # fail-closed block) must not leave the cell's session aborted. A failed
    # RELEASE rolls back to the savepoint and raises; either way the answer
    # is "not authorized", which is the fail-closed one. (The orchestrator
    # must not do this: a lost block there would bill the dispatched org.)
    try:
        with db.begin_nested():
            org_id, block, authorized = _apply_batch_evaluation_policy(
                db,
                project=project,
                user_id=user_id,
                organization_id=organization_id,
                configs=configs,
                evaluation_id=f"cell of project {project_id}",
            )
    except Exception as policy_err:
        logger.warning(
            f"Sub-task: billing check for project {project_id} failed: {policy_err}"
        )
        return False
    return bool(authorized and block is None and org_id == organization_id)


def _apply_batch_billing(db, *, evaluation, project, organization_id, configs):
    """Run the batch billing hook for ``evaluation`` (started by its
    ``triggered_by`` user).

    Returns ``(organization_id, billing_block, org_billing_authorized)``. On
    a block the run is already marked failed (``billing_blocked:<reason>``,
    the block under ``eval_metadata.billing_block``) and committed; the
    caller stops.
    """
    from datetime import datetime, timezone

    from sqlalchemy.orm.attributes import flag_modified

    triggered_by = (evaluation.eval_metadata or {}).get("triggered_by")
    org_id, block, authorized = _apply_batch_evaluation_policy(
        db,
        project=project,
        user_id=triggered_by,
        organization_id=organization_id,
        configs=configs,
        evaluation_id=evaluation.id,
    )
    if not block:
        return org_id, None, authorized

    reason = block.get("reason") or "blocked"
    message = f"billing_blocked:{reason}"[:500]
    logger.warning(
        f"[evaluation {evaluation.id}] refused by the billing policy: {reason}"
    )
    # The policy may have left the transaction aborted (a failed query
    # answers ``billing_check_failed``). The caller committed ``running``
    # before the policy ran, so nothing is lost; ``evaluation`` reloads.
    try:
        db.rollback()
    except Exception as rollback_err:  # pragma: no cover - defensive
        logger.warning(
            f"[evaluation {evaluation.id}] rollback before the block failed: "
            f"{rollback_err}"
        )
    now = datetime.now(timezone.utc)
    meta = dict(evaluation.eval_metadata or {})
    meta["billing_block"] = {**block, "checked_at": now.isoformat()}
    meta["error"] = message
    evaluation.eval_metadata = meta
    flag_modified(evaluation, "eval_metadata")
    evaluation.status = "failed"
    evaluation.error_message = message
    evaluation.completed_at = now
    db.commit()
    _notify_evaluation_failed(db, evaluation)
    return organization_id, block, False


def _run_grading_finalize_hook(evaluation_run_id: str, success: bool) -> None:
    """Extension hook: settle the grading's metered-billing ledger row.

    Called once the run is terminal. Path-B dispatches (submit hook, timer
    auto-submit, sweep) have no status poller, so the worker is the only
    place that reliably observes completion. The extended implementation
    opens its own DB session and never raises. Community edition: no-op.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs("get_grading_finalize_fn"):
        try:
            finalize_fn = getter()
            if finalize_fn is None:
                continue
            finalize_fn(evaluation_run_id, success)
        except Exception as finalize_err:  # defensive: billing must not kill evals
            logger.error(
                f"[SingleSampleEval] grading finalize hook of {package} failed for "
                f"{evaluation_run_id}: {finalize_err}"
            )


def _stamp_immediate_grading_basis(task_evals, configs) -> None:
    """Record on each row of an immediate grading the grading scheme its
    config graded it on and, for a config that holds its grading on submit
    (a project in review mode, ``grading_basis.holds_first_grading``), the
    held draft review
    (``grading_basis.stamp_grading_basis(..., on_submit=True)``).

    Each config job already stores the held draft with its own row
    (``evaluation.orchestration``); this is the final pass over the run's
    rows once they are all in, and the failure handlers apply it to the rows
    committed before a run failed (:func:`_hold_committed_gradings`). A row
    that already has a review keeps it. Each row of a submitted answer
    without an origin gets ``grading_origin = "submit"`` (core 2.101). Never
    raises: a missing fingerprint only makes the row count as current until
    the next grading; a failed stamp is logged as an error.
    """
    try:
        from sqlalchemy.orm.attributes import flag_modified

        from grading_basis import ORIGIN_SUBMIT, stamp_grading_basis

        by_id = {str(c.get("id")): c for c in configs or [] if c.get("id")}
        for row in task_evals or []:
            if (
                getattr(row, "annotation_id", None)
                and not getattr(row, "generation_id", None)
                and getattr(row, "grading_origin", None) is None
            ):
                row.grading_origin = ORIGIN_SUBMIT
            config = by_id.get(str(row.evaluation_config_id))
            if config is None:
                continue
            stamped = stamp_grading_basis(row.metrics, config, on_submit=True)
            if stamped is not row.metrics:
                row.metrics = stamped
                flag_modified(row, "metrics")
    except Exception as stamp_err:  # defensive: a stamp must not fail the grading
        logger.error(f"[SingleSampleEval] grading basis stamp failed: {stamp_err}")


def _hold_committed_gradings(db, evaluation_run_id: str, configs) -> None:
    """Apply :func:`_stamp_immediate_grading_basis` to the rows a run already
    committed and commit it: the rows of a failed run (so a held grading
    stays a draft), and the rows the interactive lane wrote while the
    evaluation lane still grades the semantic metrics."""
    try:
        from models import TaskEvaluation

        rows = (
            db.query(TaskEvaluation)
            .filter(TaskEvaluation.evaluation_id == evaluation_run_id)
            .all()
        )
        _stamp_immediate_grading_basis(rows, configs)
        db.commit()
    except Exception as hold_err:
        logger.error(
            f"[SingleSampleEval] held drafts of failed run {evaluation_run_id} "
            f"not stored: {hold_err}"
        )
        db.rollback()


def _notify_immediate_grading_received(
    db, evaluation_run_id: str, project_id: str, task_id: str, annotation_id: Optional[str]
) -> None:
    """Tell the annotator their immediate AI grading is ready (opt-in type).

    Called only for a successful grading, and only when the run wrote at
    least one TaskEvaluation row the annotator can see: a run that graded
    nothing has nothing to show, and a feedback-only result held back for
    the teacher (``metric_filters.row_awaits_release``) is announced by its
    release, not here. Never raises.
    """
    if not annotation_id:
        return
    try:
        from metric_filters import row_awaits_release
        from models import TaskEvaluation
        from notification_service import (
            annotator_ids_for_annotations,
            notify_evaluation_received,
        )

        rows = (
            db.query(TaskEvaluation.metrics)
            .filter(TaskEvaluation.evaluation_id == evaluation_run_id)
            .all()
        )
        if not any(not row_awaits_release(metrics) for (metrics,) in rows):
            return
        notify_evaluation_received(
            db,
            source="immediate",
            project_id=project_id,
            recipient_ids=annotator_ids_for_annotations(db, [annotation_id]),
            task_id=task_id,
            evaluation_id=evaluation_run_id,
        )
    except Exception as notif_err:  # defensive: notifications must not kill evals
        logger.error(
            f"[SingleSampleEval] grading notification failed for "
            f"{evaluation_run_id}: {notif_err}"
        )


def _notify_evaluation_failed(db, evaluation, error_message: Optional[str] = None) -> None:
    """Tell the user who started a batch evaluation run that it failed.

    Called at every place a batch run turns ``failed``, after the status is
    committed. ``data`` carries the variables of the localized
    ``notifications.content.evaluation_failed`` texts (project_name,
    error_message); the frontend shows the notification as an error toast.
    Immediate (per-submission) gradings have their own
    surface and never come here. Never raises.
    """
    try:
        meta = evaluation.eval_metadata or {}
        recipient = meta.get("triggered_by") or getattr(evaluation, "created_by", None)
        if not recipient or not HAS_NOTIFICATION_SERVICE:
            return
        from project_models import Project

        project = db.query(Project).filter(Project.id == evaluation.project_id).first()
        error = (error_message or evaluation.error_message or "").strip() or "unknown error"
        project_title = project.title if project else str(evaluation.project_id)
        NotificationService.create_notification(
            db=db,
            user_ids=[recipient],
            notification_type=NotificationType.EVALUATION_FAILED,
            title="Evaluation Failed",
            message=f"Evaluation failed for {project_title}: {error[:200]}",
            data={
                "project_id": evaluation.project_id,
                "evaluation_id": evaluation.id,
                "error": error,
                "error_message": error[:300],
                "project_name": project_title,
            },
        )
        logger.info(f"📬 Created failure notification for user {recipient}")
    except Exception as notif_err:
        logger.error(f"Failed to create failure notification: {notif_err}")


def _notify_batch_grading_received(db, evaluation) -> None:
    """Tell the annotators a completed batch run graded their annotations.

    One notification per annotator per run (opt-in type). The user who
    started the run (``triggered_by``, else the run's ``created_by``) already
    gets EVALUATION_COMPLETED and is left out. When anyone is left, the
    ``annotators_notified`` marker is committed before sending, so a
    redelivered or re-finalized run cannot notify twice; a run with nobody to
    tell (generation-only benchmarks) stays unmarked. A row that waits for a
    release (``metric_filters.details_await_release``: a score-less feedback
    row, ``details.feedback_only``, core 2.41, or any row whose review has a
    status, such as a re-graded row's draft, core 2.84; in a metric blob or a flat
    ``<metric>_details`` sibling) counts only when the judge released it at
    write time (``details.review.status = "released"`` and
    ``details.review.released_by = "judge"``). Any other such row, a draft
    or a row a teacher released later, tells nobody here: the overlay's
    release path announces a teacher's release, so a run resumed after one
    cannot notify a second time.

    A re-grade (``eval_metadata.regrade``, whose rows an immediate project
    releases at write time, ``grading_basis.regrade_release_review``) and a
    grading on submit (``evaluation_type = "immediate"``) follow that row
    rule. A plain batch run ("start evaluation", research runs) tells only
    the annotators whose grade it gave: the rows of the run its finalize
    marked ``grading_origin = "gap_fill"`` that do not wait for a teacher
    (a review project's gap fill is announced by its release;
    :func:`_settle_batch_rows`: a
    plain batch row never replaces another grade, and a research or other
    tier config fills nothing; :func:`_gap_fill_recipient_rows`, core
    2.101). Never raises.
    """
    try:
        meta = evaluation.eval_metadata or {}
        if meta.get("annotators_notified"):
            return

        from sqlalchemy.orm.attributes import flag_modified

        from notification_service import notify_evaluation_received

        if meta.get("regrade") or meta.get("evaluation_type") == "immediate":
            rows = _released_recipient_rows(db, evaluation)
        else:
            rows = _gap_fill_recipient_rows(db, evaluation)
        started_by = meta.get("triggered_by") or evaluation.created_by
        recipients = sorted(
            {str(row[0]) for row in rows} - ({str(started_by)} if started_by else set())
        )
        if not recipients:
            return

        evaluation.eval_metadata = {**meta, "annotators_notified": True}
        flag_modified(evaluation, "eval_metadata")
        db.commit()

        notify_evaluation_received(
            db,
            source="batch",
            project_id=evaluation.project_id,
            recipient_ids=recipients,
            evaluation_id=evaluation.id,
        )
    except Exception as notif_err:  # defensive: notifications must not fail the run
        logger.error(
            f"finalize_evaluation_run: annotator notification failed for "
            f"{getattr(evaluation, 'id', None)}: {notif_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass


def _released_recipient_rows(db, evaluation) -> List[tuple]:
    """``(completed_by,)`` of every annotation the run graded with a row its
    student may see by the row rule of :func:`_notify_batch_grading_received`."""
    from sqlalchemy import text as _text

    return db.execute(
        _text(
            """
            SELECT DISTINCT a.completed_by
            FROM task_evaluations te
            JOIN annotations a ON a.id = te.annotation_id
            WHERE te.evaluation_id = :eid AND a.completed_by IS NOT NULL
              AND NOT COALESCE(
                CASE WHEN jsonb_typeof(te.metrics) = 'object' THEN EXISTS (
                  SELECT 1
                  FROM jsonb_each(te.metrics) m,
                  LATERAL (
                    SELECT CASE
                      WHEN jsonb_typeof(m.value) <> 'object' THEN NULL
                      WHEN right(m.key, 8) = '_details' THEN m.value
                      ELSE m.value -> 'details'
                    END AS d
                  ) x
                  WHERE jsonb_typeof(x.d) = 'object'
                    AND (
                      x.d ->> 'feedback_only' = 'true'
                      OR x.d -> 'review' ->> 'status' IS NOT NULL
                    )
                    AND NOT COALESCE(
                      x.d -> 'review' ->> 'status' = 'released'
                      AND x.d -> 'review' ->> 'released_by' = 'judge',
                      false
                    )
                ) END,
                false
              )
            """
        ),
        {"eid": evaluation.id},
    ).all()


def _gap_filling_run_rows(db, evaluation) -> tuple:
    """``(run_ids, gap_ids)`` of a plain batch run: the ids of its rows of a
    submitted answer, and those of them that fill a gap
    (``evaluation_methods.gap_filling_row_ids`` over every row of their
    answers, with the method selection the API stored at dispatch,
    ``eval_metadata.method_answer``, and the tier selection of now). Only
    :func:`_settle_batch_rows` asks this."""
    from evaluation_methods import gap_filling_row_ids
    from models import TaskEvaluationMetricKeys as MK
    from project_models import Annotation, Project

    run_rows = (
        db.query(MK.task_evaluation_id, MK.annotation_id)
        .filter(
            MK.evaluation_id == evaluation.id,
            MK.annotation_id.isnot(None),
            MK.generation_id.is_(None),
        )
        .all()
    )
    if not run_rows:
        return set(), set()
    run_ids = {str(row_id) for row_id, _ in run_rows}
    annotation_ids = sorted({str(annotation_id) for _, annotation_id in run_rows})
    project = db.query(Project).filter(Project.id == evaluation.project_id).first()
    method_answer = (evaluation.eval_metadata or {}).get("method_answer")
    gap_ids: set = set()
    for i in range(0, len(annotation_ids), 1000):
        cell_rows = (
            db.query(
                MK.task_evaluation_id.label("id"),
                MK.task_id,
                MK.annotation_id,
                MK.generation_id,
                MK.field_name,
                MK.evaluation_config_id,
                MK.metrics_lite.label("metrics"),
                MK.created_at,
                MK.review_status,
                MK.has_result,
                MK.gap_fill_only,
                MK.grading_origin,
                Annotation.completed_by,
            )
            .join(Annotation, Annotation.id == MK.annotation_id)
            .filter(
                MK.annotation_id.in_(annotation_ids[i : i + 1000]),
                MK.generation_id.is_(None),
            )
            .all()
        )
        gap_ids |= gap_filling_row_ids(db, project, cell_rows, run_ids, method_answer)
    return run_ids, gap_ids


def _gap_fill_recipient_rows(db, evaluation) -> List[tuple]:
    """``(completed_by,)`` of every annotation a plain batch run gave its
    grade by filling a gap: its rows :func:`_settle_batch_rows` marked
    ``grading_origin = "gap_fill"`` that do not wait for a teacher. A held
    gap fill of a review project is nobody's grade until the teacher
    releases it, and that release announces it (core 2.103)."""
    from sqlalchemy import not_

    from current_scores import sql_awaits_release
    from grading_basis import ORIGIN_GAP_FILL
    from models import TaskEvaluationMetricKeys as MK
    from project_models import Annotation

    return (
        db.query(Annotation.completed_by)
        .join(MK, MK.annotation_id == Annotation.id)
        .filter(
            MK.evaluation_id == evaluation.id,
            MK.grading_origin == ORIGIN_GAP_FILL,
            not_(sql_awaits_release(MK.review_status, MK.metrics_lite)),
            Annotation.completed_by.isnot(None),
        )
        .distinct()
        .all()
    )


def _settle_batch_rows(db, evaluation) -> None:
    """Decide once which answer rows of a plain batch run filled a gap
    (:func:`_gap_filling_run_rows`) and store it: such a row gets
    ``grading_origin = "gap_fill"`` and is the student's grade from then on;
    every other ``batch`` row of the run loses the judge's write-time release
    (``grading_basis.batch_release_review``), so it is never released,
    announced or shown to a student (core 2.101). In a review project the
    gap-filling row stays a held draft: it is its cell's waiting draft, and
    the teacher's release makes it the grade (core 2.103). A re-grade run and a
    grading on submit are left alone, so is a row whose review is anything
    else (a writer's own review, a held draft, a teacher's release). Runs in
    the caller's transaction, holding a per-project advisory lock until it
    ends, so two runs of one project settle one after the other and the
    second sees the first one's ``gap_fill`` rows."""
    meta = evaluation.eval_metadata or {}
    if meta.get("regrade") or meta.get("evaluation_type") == "immediate":
        return
    from sqlalchemy import text as _text
    from sqlalchemy.orm.attributes import flag_modified

    from grading_basis import ORIGIN_BATCH, ORIGIN_GAP_FILL, withdraw_batch_release
    from models import TaskEvaluation

    db.execute(
        _text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"settle_batch_rows:{evaluation.project_id}"},
    )
    run_ids, gap_ids = _gap_filling_run_rows(db, evaluation)
    ids = sorted(run_ids)
    for i in range(0, len(ids), 1000):
        rows = (
            db.query(TaskEvaluation)
            .filter(
                TaskEvaluation.id.in_(ids[i : i + 1000]),
                TaskEvaluation.grading_origin == ORIGIN_BATCH,
            )
            .all()
        )
        for row in rows:
            if str(row.id) in gap_ids:
                row.grading_origin = ORIGIN_GAP_FILL
                continue
            withdrawn = withdraw_batch_release(row.metrics)
            if withdrawn is not row.metrics:
                row.metrics = withdrawn
                flag_modified(row, "metrics")


def _settle_batch_rows_of_ended_run(db, evaluation_id: str) -> None:
    """:func:`_settle_batch_rows` for a run that ended
    without its normal completion (cancelled, or a finalize that crashed),
    committed. Never raises."""
    try:
        from models import EvaluationRun

        evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
        if evaluation is not None:
            _settle_batch_rows(db, evaluation)
            db.commit()
    except Exception as withdraw_err:
        logger.error(
            f"batch rows of run {evaluation_id} not settled: {withdraw_err}"
        )
        db.rollback()


def _complete_immediate_run(
    db,
    dispatch_eval_id: str,
    eligible_configs: List[Dict[str, Any]],
    *,
    graded: bool,
    skipped_configs: List[Dict[str, Any]],
    annotation_id: Optional[str],
) -> bool:
    """End a grading on submit once all its methods have written their rows:
    settle its judge runs, set the run's status from them
    (:func:`_settle_run_outcome`: failed when every row is an error row),
    stamp the grading basis on its rows and roll their scores up into
    ``EvaluationRun.metrics``.

    ``graded`` False: no config found an answer, the run stays completed and
    records ``nothing_to_grade`` with ``skipped_configs``. Called by
    ``run_single_sample_evaluation``, and by :func:`close_retired_heavy_lane`
    for a run of an older release.

    A run cancelled meanwhile keeps its ``cancelled`` status and the judge
    runs the cancel settled; returns False then, else True. The run is
    checked twice, each time locked: before its judge runs are settled, and
    again before its status is set, since settling the judge runs commits
    and so releases the first lock.
    """
    from models import EvaluationRun, TaskEvaluation
    from task_rubric_resolution import RUBRIC_MISSING

    if not _run_accepts_rows(db, dispatch_eval_id):
        db.rollback()
        return False

    # Settle the judge_run children from their produced rows BEFORE the
    # parent flips terminal — the immediate path used to skip this
    # entirely, stranding every immediate grading's judge_runs at
    # 'running' with NULL completed_at/samples_evaluated forever.
    any_child_completed, _any_child_failed, child_runs = _finalize_judge_runs_by_rows(
        db, dispatch_eval_id
    )

    eval_run = (
        db.query(EvaluationRun)
        .filter(EvaluationRun.id == dispatch_eval_id)
        .with_for_update()
        .first()
    )
    if eval_run is not None and eval_run.status == "cancelled":
        db.rollback()
        return False
    if eval_run:
        from datetime import datetime as _dt_now

        if graded:
            _settle_run_outcome(db, eval_run, any_child_completed, child_runs)
        else:
            eval_run.status = "completed"
        eval_run.completed_at = _dt_now.now()

        if not graded:
            # Nothing to grade: no config found an answer (empty
            # submission, missing field, or model-only configs). Say so
            # on the run instead of finishing silently. It stays
            # `completed`, so the results modal lists the methods as
            # skipped rather than as a failed grading.
            eval_run.samples_evaluated = 0
            skip_reasons = {c.get("reason") for c in skipped_configs}
            eval_run.eval_metadata = {
                **(eval_run.eval_metadata or {}),
                "nothing_to_grade": {
                    # Every config waited for a sheet: say so, the
                    # grading is not empty, it is not possible yet.
                    "reason": (
                        RUBRIC_MISSING
                        if skip_reasons == {RUBRIC_MISSING}
                        else "no_prediction_value"
                    ),
                    "skipped_configs": skipped_configs,
                },
            }
            logger.warning(
                "[SingleSampleEval] run %s annotation %s: nothing to grade, "
                "all %d config(s) skipped",
                dispatch_eval_id,
                annotation_id,
                len(skipped_configs),
            )

        # Aggregate TaskEvaluation scores into EvaluationRun.metrics
        # so the comparison table on /evaluations can display them.
        # Re-query in this session — the rows were written by the worker
        # threads' sessions and committed.
        task_evals = db.query(TaskEvaluation).filter(
            TaskEvaluation.evaluation_id == dispatch_eval_id
        ).all()
        _stamp_immediate_grading_basis(task_evals, eligible_configs)

        if task_evals:
            # `f"{field_name}|{metric_name}"` is the key shape the
            # /evaluations comparison table already parses for batch runs,
            # so it renders immediate runs with no extra parser. Note this
            # rollup is a lossy SUMMARY, not byte-parity with batch: batch
            # encodes the config id into field_name, so two configs grading
            # the same field with the same metric stay distinct there,
            # whereas here they average into one bucket. The per-config
            # breakdown is preserved in the TaskEvaluation rows (and surfaced
            # per-method by the modal); this map is only the headline number
            # for the comparison table.
            from run_metrics_aggregate import aggregate_run_metrics

            aggregated = aggregate_run_metrics(
                ((te.field_name, te.metrics) for te in task_evals), immediate=True
            )

            eval_run.metrics = aggregated
            eval_run.samples_evaluated = len(task_evals)
            # Unlocks the per-sample drill-down on the eval detail page
            # (frontend gates the samples fetch on this flag) — batch
            # finalization sets it, the immediate path never did.
            eval_run.has_sample_results = True

            # Normalize eval_metadata to include evaluation_configs with full structure
            if eval_run.eval_metadata and "configs" in eval_run.eval_metadata and "evaluation_configs" not in eval_run.eval_metadata:
                eval_run.eval_metadata = {
                    **eval_run.eval_metadata,
                    "evaluation_configs": [
                        {
                            "id": c.get("metric", ""),
                            "metric": c.get("metric", ""),
                            "display_name": c.get("display_name", c.get("metric", "")),
                            "prediction_fields": [],
                            "reference_fields": [],
                            "enabled": True,
                        }
                        for c in eval_run.eval_metadata["configs"]
                    ],
                }

        db.commit()
    return True


def _settle_immediate_grading(
    db,
    dispatch_eval_id: str,
    results: List[Any],
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    *,
    graded: bool,
) -> None:
    """Settle a grading on submit once (the extension's finalize hook) and,
    when it succeeded, tell the student it arrived.

    A run that graded nothing is not a successful grading: the finalize
    hook voids a metered ledger row (no charge, a claimed free slot is
    released) and no "grade received" notice goes out. A grading whose
    semantic metrics still run on the evaluation lane is settled by the
    lane that graded its other methods, as soon as their results are in;
    the evaluation lane settles it only when it had no other method.
    """
    grading_succeeded = graded and not any(
        isinstance(r, dict) and r.get("status") == "error" for r in results
    )
    _run_grading_finalize_hook(dispatch_eval_id, grading_succeeded)
    if grading_succeeded:
        _notify_immediate_grading_received(
            db, dispatch_eval_id, project_id, task_id, annotation_id
        )


def _job_judge_model(job: Dict[str, Any]) -> Optional[str]:
    """The judge model a config job of a grading on submit calls, if any."""
    params = job.get("metric_params") or {}
    judges = params.get("judges")
    if isinstance(judges, list) and judges and isinstance(judges[0], dict):
        if judges[0].get("judge_model_id"):
            return judges[0]["judge_model_id"]
    if params.get("judge_model"):
        return params["judge_model"]
    if str(job.get("metric_type") or "").startswith("llm_judge_"):
        from model_defaults import DEFAULT_JUDGE_MODEL_ID

        return DEFAULT_JUDGE_MODEL_ID
    return None


def _report_missing_judge_keys(
    db,
    dispatch_eval_id: str,
    jobs: List[Dict[str, Any]],
    results: List[Any],
    project,
    task_id: str,
) -> None:
    """When judges of a grading on submit failed because no API key resolved
    for them, mark the run (``judge_key_missing``) and tell the project owner
    once per project and judge per outage. A judge that graded successfully
    ends its outage, so a later one is reported again.

    The run is left alone by the hourly sweep when every failed method of a
    run that graded nothing failed for that reason. Never raises: the
    grading is settled already.
    """
    from immediate_eval_dispatch import (
        missing_judge_key_model,
        notify_missing_judge_key,
        record_missing_judge_key,
        resolve_judge_key_outage,
        unmark_judge_key_notified,
    )
    from models import EvaluationRun

    try:
        missing: List[str] = []
        succeeded = set()
        other_errors = False
        for job, result in zip(jobs, results):
            status = result.get("status") if isinstance(result, dict) else None
            if status == "completed" and _job_judge_model(job):
                succeeded.add(_job_judge_model(job))
            if status != "error":
                continue
            model = missing_judge_key_model(result.get("error"), _job_judge_model(job))
            if model is None:
                other_errors = True
            else:
                missing.append(model)
        if succeeded:
            try:
                resolve_judge_key_outage(db, dispatch_eval_id, succeeded)
            except Exception:
                logger.exception(
                    "[SingleSampleEval] closing the key outage of %s on run %s failed",
                    sorted(succeeded),
                    dispatch_eval_id,
                )
                db.rollback()
        if not missing:
            return
        db.expire_all()
        run = db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        only_cause = run is not None and run.status == "failed" and not other_errors
        new = record_missing_judge_key(db, dispatch_eval_id, missing, only_cause=only_cause)
        logger.warning(
            "[SingleSampleEval] run %s: no API key for judge(s) %s (only cause: %s)",
            dispatch_eval_id,
            sorted(set(missing)),
            only_cause,
        )
        if project is None:
            return
        for model in new:
            try:
                delivered = notify_missing_judge_key(db, project, model, task_id=task_id)
            except Exception:
                logger.exception(
                    "[SingleSampleEval] missing-key notice for %s on project %s raised",
                    model,
                    getattr(project, "id", None),
                )
                delivered = False
            if delivered:
                continue
            logger.warning(
                "[SingleSampleEval] missing-key notice for %s on project %s was not "
                "stored; the sweep retries the answer and the notice",
                model,
                getattr(project, "id", None),
            )
            try:
                db.rollback()
                unmark_judge_key_notified(db, dispatch_eval_id, model)
            except Exception:
                logger.exception(
                    "[SingleSampleEval] unmarking the notice for %s on run %s failed",
                    model,
                    dispatch_eval_id,
                )
                db.rollback()
    except Exception:
        logger.exception(
            "[SingleSampleEval] recording the missing judge keys of run %s failed",
            dispatch_eval_id,
        )
        try:
            db.rollback()
        except Exception:
            pass


from celery_queues import HEAVY_LANE_TASK, SLOW_GRADING_TASK  # noqa: E402
from celery_queues import queue_for as _queue_for  # noqa: E402

#: Task that grades an answer again on the slow lane after its grading timed
#: out.
REGRADE_TIMED_OUT_TASK = "tasks.regrade_timed_out_grading"
#: Seconds before an answer whose grading timed out on the slow lane is
#: graded again: time for an overloaded endpoint to recover. A quick-lane
#: timeout is regraded at once, since the slow lane alone may be enough.
SLOW_LANE_REGRADE_DELAY_SECONDS = 600


@app.task(name="tasks.run_single_sample_evaluation", bind=True)
def run_single_sample_evaluation(
    self,
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Grade one answer on submit, on the quick lane (``interactive``, 420 s).

    A grading whose judge's request timeout the quick lane cannot hold
    (``immediate_eval_dispatch.slow_judge_models``) is handed to
    :func:`run_single_sample_evaluation_slow` under the same run id instead
    (:func:`_hand_off_to_slow_lane`). The shared dispatch already sends those
    there, and an answer whose last grading timed out too; this catches a
    dispatcher that sent the quick task anyway."""
    return _run_single_sample_evaluation(
        evaluation_record_id=evaluation_record_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        evaluation_configs=evaluation_configs,
        annotation_results=annotation_results,
        task_data=task_data,
        organization_id=organization_id,
        user_id=user_id,
    )


@app.task(
    name=SLOW_GRADING_TASK,
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def run_single_sample_evaluation_slow(
    self,
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Grade one answer on submit on the slow lane: its own queue with the
    evaluation queue's long limits (``celery_queues.SLOW_GRADING_TASK``), so
    a judge's calls are bounded by the model's own request timeout (up to
    ``MAX_REQUEST_TIMEOUT_SECONDS``) and the longest streamed answer, not by
    the quick lane's 390 s.

    ``acks_late``: a grading longer than a worker's shutdown grace comes
    back after the worker is lost. A message whose run has finished
    meanwhile (``immediate_eval_dispatch.reap_lost_immediate_runs`` failed
    it, and the sweep grades the answer again) grades nothing."""
    return _run_single_sample_evaluation(
        evaluation_record_id=evaluation_record_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        evaluation_configs=evaluation_configs,
        annotation_results=annotation_results,
        task_data=task_data,
        organization_id=organization_id,
        user_id=user_id,
        lane="slow",
    )


def _hand_off_to_slow_lane(db, kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Send a grading on the quick lane whose judge's request timeout does
    not fit it to the slow lane, under the same run (``eval_metadata.lane``).
    Returns the task result when it did, None to grade here. Any failure
    grades here: a lookup or a broker hiccup must not lose the grading."""
    from immediate_eval_dispatch import (
        LANE_KEY,
        LANE_SLOW,
        SLOW_LANE_REASON_KEY,
        _dispatch_task,
        judge_model_ids,
        slow_judge_models,
    )

    if not judge_model_ids(kwargs["evaluation_configs"]):
        return None
    try:
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        slow = slow_judge_models(db, kwargs["evaluation_configs"])
        if not slow:
            return None
        reason = {"slow_judge_models": slow}
        run = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == kwargs["evaluation_record_id"])
            .first()
        )
        if run is not None:
            meta = dict(run.eval_metadata or {})
            meta[LANE_KEY] = LANE_SLOW
            meta[SLOW_LANE_REASON_KEY] = reason
            run.eval_metadata = meta
            flag_modified(run, "eval_metadata")
            db.commit()
        _dispatch_task(
            SLOW_GRADING_TASK, kwargs, _queue_for(SLOW_GRADING_TASK)
        )
        logger.info(
            "[SingleSampleEval] run %s handed to the slow lane: %s",
            kwargs["evaluation_record_id"],
            reason,
        )
        return {
            "status": "handed_off",
            "evaluation_record_id": kwargs["evaluation_record_id"],
            "lane": LANE_SLOW,
        }
    except Exception as exc:  # noqa: BLE001 - grade on the quick lane instead
        logger.warning(
            "[SingleSampleEval] slow-lane check failed for run %s, grading here: %s",
            kwargs.get("evaluation_record_id"),
            exc,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return None


def _grading_timed_out(db, dispatch_eval_id: str) -> bool:
    """Whether a judge call of the grading ran into a time limit: one of its
    rows records a timeout (``call_deadline.is_timeout_error``)."""
    from ai_services.call_deadline import is_timeout_error
    from models import TaskEvaluation

    rows = (
        db.query(TaskEvaluation.error_type, TaskEvaluation.error_message)
        .filter(
            TaskEvaluation.evaluation_id == dispatch_eval_id,
            TaskEvaluation.error_message.isnot(None),
        )
        .all()
    )
    return any(is_timeout_error(row[0], row[1]) for row in rows)


def _record_grading_timeout(
    db,
    dispatch_eval_id: str,
    *,
    lane: str,
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    only_if_rows_timed_out: bool = False,
) -> None:
    """Mark a finished grading that timed out (``eval_metadata.timed_out``)
    and queue its regrade on the slow lane (:func:`regrade_timed_out_grading`),
    which grades the configs still without a grade and nothing when there is
    none (``immediate_eval_dispatch.timed_out_configs``): at once after a quick-lane
    timeout, after :data:`SLOW_LANE_REGRADE_DELAY_SECONDS` after a slow-lane
    one, so the retry runs well within the hour without waiting for the
    hourly sweep (which stays the backstop). ``only_if_rows_timed_out``: a
    grading that ran to its end, marked only when one of its rows records a
    timeout (:func:`_grading_timed_out`). Best-effort: the grading is
    settled already."""
    try:
        from immediate_eval_dispatch import LANE_QUICK, TIMED_OUT_KEY, _dispatch_task
        from models import EvaluationRun
        from sqlalchemy.orm.attributes import flag_modified

        if only_if_rows_timed_out and not _grading_timed_out(db, dispatch_eval_id):
            return
        run = db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        if run is None:
            return
        meta = dict(run.eval_metadata or {})
        meta[TIMED_OUT_KEY] = True
        run.eval_metadata = meta
        flag_modified(run, "eval_metadata")
        db.commit()
        if not annotation_id:
            return
        delay = 0 if lane == LANE_QUICK else SLOW_LANE_REGRADE_DELAY_SECONDS
        _dispatch_task(
            REGRADE_TIMED_OUT_TASK,
            {
                "project_id": str(project_id),
                "task_id": str(task_id),
                "annotation_id": str(annotation_id),
            },
            _queue_for(REGRADE_TIMED_OUT_TASK),
            countdown=delay,
        )
        logger.info(
            "[SingleSampleEval] run %s timed out on the %s lane; regrade on the "
            "slow lane queued in %d s",
            dispatch_eval_id,
            lane,
            delay,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[SingleSampleEval] could not record the timeout of run %s: %s",
            dispatch_eval_id,
            exc,
        )
        try:
            db.rollback()
        except Exception:
            pass


@app.task(name=REGRADE_TIMED_OUT_TASK, bind=True)
def regrade_timed_out_grading(
    self, project_id: str, task_id: str, annotation_id: str
) -> Dict[str, Any]:
    """Grade an answer again after its grading timed out.

    ``ensure_immediate_evaluation_outcome`` sends it to the slow lane, since
    its last grading timed out (``grading_lane``), grades only the configs
    of a partly graded answer still without a grade, and skips it when it
    was graded or is in flight meanwhile. Nothing is dispatched once
    ``SLOW_LANE_MAX_TIMEOUTS`` slow gradings of the answer timed out."""
    from immediate_eval_dispatch import (
        SLOW_LANE_MAX_TIMEOUTS,
        TIMEOUT_RETRY_TRIGGER,
        ensure_immediate_evaluation_outcome,
        slow_lane_timeout_counts,
    )
    from project_models import Annotation, Project, Task

    db = SessionLocal()
    try:
        project = (
            db.query(Project)
            .filter(Project.id == project_id, Project.deleted_at.is_(None))
            .first()
        )
        task = db.query(Task).filter(Task.id == task_id).first()
        annotation = db.query(Annotation).filter(Annotation.id == annotation_id).first()
        if project is None or task is None or annotation is None:
            return {"status": "skipped", "reason": "not_found"}
        if (
            slow_lane_timeout_counts(db, project.id, [annotation]).get(
                str(annotation.id), 0
            )
            >= SLOW_LANE_MAX_TIMEOUTS
        ):
            return {"status": "skipped", "reason": "slow_lane_timeouts"}
        outcome = ensure_immediate_evaluation_outcome(
            db, project, task, annotation, trigger=TIMEOUT_RETRY_TRIGGER
        )
        return {"status": outcome.status, "evaluation_record_id": outcome.run_id}
    except Exception as exc:  # noqa: BLE001 - the hourly sweep is the backstop
        logger.warning(
            "regrade_timed_out_grading: annotation %s failed: %s", annotation_id, exc
        )
        db.rollback()
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


def _run_single_sample_evaluation(
    evaluation_record_id: str,
    project_id: str,
    task_id: str,
    annotation_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_results: Dict[str, Any],
    task_data: Dict[str, Any],
    organization_id: Optional[str] = None,
    user_id: Optional[str] = None,
    lane: str = "quick",
) -> Dict[str, Any]:
    """
    Run evaluation for a single annotation against configured metrics via Celery.

    This is the unified immediate evaluation task that replaces both the synchronous
    compute_metric_value() approximations and the specialized run_immediate_falloesung task.
    All metrics use real implementations (NLTK BLEU, rouge-score, bert-score, etc.).

    Args:
        evaluation_record_id: UUID for the TaskEvaluation record
        project_id: Project ID
        task_id: Task ID
        annotation_id: Annotation ID
        evaluation_configs: List of evaluation config dicts with metric, prediction_fields, reference_fields
        annotation_results: Dict mapping from_name -> extracted annotation value
        task_data: Task data dict for reference field lookup
        organization_id: Organization ID for API key resolution
        user_id: User ID for API key resolution
    """
    import uuid
    from datetime import datetime, timezone

    db = SessionLocal()
    try:
        if lane == "slow":
            from immediate_eval_dispatch import IN_FLIGHT_RUN_STATUSES
            from models import EvaluationRun

            status = (
                db.query(EvaluationRun.status)
                .filter(EvaluationRun.id == evaluation_record_id)
                .scalar()
            )
            if status is not None and status not in IN_FLIGHT_RUN_STATUSES:
                logger.info(
                    "[SingleSampleEval] run %s is %s already; nothing to grade",
                    evaluation_record_id,
                    status,
                )
                return {
                    "status": "skipped",
                    "reason": "run_finished",
                    "evaluation_record_id": evaluation_record_id,
                }
        if lane == "quick":
            handed_off = _hand_off_to_slow_lane(
                db,
                dict(
                    evaluation_record_id=evaluation_record_id,
                    project_id=project_id,
                    task_id=task_id,
                    annotation_id=annotation_id,
                    evaluation_configs=evaluation_configs,
                    annotation_results=annotation_results,
                    task_data=task_data,
                    organization_id=organization_id,
                    user_id=user_id,
                ),
            )
            if handed_off is not None:
                return handed_off

        from app_version import app_version
        from models import EvaluationRun
        from project_models import Project

        # Phase 6.4: snapshot the project's schema state at run-start so
        # historical evaluations stay reproducible even if label_config or
        # evaluation_config is edited later. Without this, a paper citing
        # a benchmark score has no way to reconstruct which schema
        # produced the number.
        project_for_snapshot = (
            db.query(Project).filter(Project.id == project_id).first()
        )
        # The project's release mode decides, for every config alike,
        # whether this grading is released or waits for a teacher
        # (grading_basis.apply_release_mode); the failure handlers below hold
        # committed rows with the same configs.
        if project_for_snapshot is not None:
            from grading_basis import apply_release_mode, project_release_mode

            evaluation_configs = apply_release_mode(
                evaluation_configs,
                project_release_mode(project_for_snapshot, evaluation_configs),
            )
        run_provenance: Dict[str, Any] = {}
        if project_for_snapshot is not None:
            run_provenance = {
                "label_config_version": getattr(
                    project_for_snapshot, "label_config_version", None
                ),
                "evaluation_config_snapshot": project_for_snapshot.evaluation_config,
                # The deployed image tag (shared/app_version.py); None in
                # tests and bare local runs. WORKER_IMAGE_TAG, read here
                # before, was set by no deployment, so every run said
                # "unknown".
                "app_version": app_version(),
                "spacy_de_model_version": "de_core_news_md@3.7.0",
            }

        # The one rule for what a grading on submit runs
        # (immediate_eval_dispatch.immediate_configs): every automatic method
        # except human Korrektur and a metric whose feature flag is off for
        # the submitter. The dispatcher lists the same configs; a run listed
        # by another path loses the ones left out here (below), so the
        # polling endpoint's completion detection stays exact.
        from immediate_eval_dispatch import immediate_configs

        eligible_configs = immediate_configs(db, user_id, evaluation_configs)

        # Per-dispatch EvaluationRun. The API pre-creates this row at dispatch
        # (so polling finds the expected method list immediately); get-or-create
        # here so the worker is robust whether or not it already exists. The
        # worker additionally stamps run_provenance (worker image tag, schema
        # snapshot) which the API can't know.
        from immediate_eval_dispatch import GRADING_STARTED_KEY
        from sqlalchemy.orm.attributes import flag_modified

        run_provenance[GRADING_STARTED_KEY] = datetime.now(timezone.utc).isoformat()
        dispatch_eval_id = evaluation_record_id
        configs_meta = [
            {
                "id": c.get("id", c.get("metric", "")),
                "metric": c.get("metric", ""),
                "display_name": c.get("display_name", c.get("metric", "")),
            }
            for c in eligible_configs
        ]
        eval_run = (
            db.query(EvaluationRun).filter(EvaluationRun.id == dispatch_eval_id).first()
        )
        if eval_run is None:
            eval_run = EvaluationRun(
                id=dispatch_eval_id,
                project_id=project_id,
                model_id="immediate",
                evaluation_type_ids=[c.get("metric", "") for c in eligible_configs],
                status="running",
                created_by=user_id or "system",
                eval_metadata={
                    "evaluation_type": "immediate",
                    "expected_config_count": len(eligible_configs),
                    "configs": configs_meta,
                    **run_provenance,
                },
                metrics={},
            )
            db.add(eval_run)
            db.flush()
        else:
            # Pre-created by the API — fold in worker-only provenance and make
            # sure the expected-config list is present for completion detection.
            meta = dict(eval_run.eval_metadata or {})
            meta.update(run_provenance)
            meta.setdefault("evaluation_type", "immediate")
            if not meta.get("configs"):
                meta["configs"] = configs_meta
                meta["expected_config_count"] = len(eligible_configs)
            else:
                # A listed method this grading does not run (e.g. a metric of
                # a feature flag that is off for the submitter) is no method
                # of this run: the modal would show it as skipped for a
                # reason it never had.
                run_ids = {c["id"] for c in configs_meta}
                listed = [
                    c
                    for c in meta["configs"]
                    if isinstance(c, dict) and (c.get("id") or c.get("metric")) in run_ids
                ]
                if len(listed) != len(meta["configs"]):
                    meta["configs"] = listed
                    meta["expected_config_count"] = len(listed)
            eval_run.eval_metadata = meta
            eval_run.status = "running"
            flag_modified(eval_run, "eval_metadata")
            db.flush()

        # Extension hook: grading dispatch policy (see helper above). Runs
        # BEFORE judge runs / jobs are built so an overridden judge model is
        # what actually grades AND what EvaluationJudgeRun.judge_model_id
        # records. On policy failure we log and keep the dispatched values —
        # a metered grading then fails loud on key resolution rather than
        # silently spending the wrong key.
        _policy_fn = _get_grading_dispatch_policy_fn()
        org_billing_authorized = False
        billing_block = None
        if _policy_fn is not None:
            try:
                _policy_res = _policy_fn(
                    db,
                    project=project_for_snapshot,
                    user_id=user_id,
                    organization_id=organization_id,
                    configs=eligible_configs,
                    evaluation_run_id=dispatch_eval_id,
                    eval_metadata=eval_run.eval_metadata or {},
                )
                (
                    organization_id,
                    eligible_configs,
                    org_billing_authorized,
                    billing_block,
                ) = _unpack_grading_dispatch_policy(_policy_res)
            except Exception as policy_err:  # defensive — see comment above
                logger.error(
                    f"[SingleSampleEval] grading dispatch policy failed for "
                    f"{dispatch_eval_id}: {policy_err}"
                )

        if billing_block:
            # The policy refused this grading (e.g. nobody may pay for it).
            # Fail the run with the reason instead of grading on some other
            # key: no judge runs, no jobs. The finalize hook still runs, like
            # on every other failure, so a claimed slot is released.
            reason = billing_block.get("reason") or "blocked"
            logger.warning(
                "[SingleSampleEval] grading %s blocked by the dispatch policy: %s",
                dispatch_eval_id,
                reason,
            )
            _fail_blocked_immediate_run(
                db,
                dispatch_eval_id,
                f"billing_blocked:{reason}",
                extra_metadata={
                    **run_provenance,
                    "billing_block": {
                        **billing_block,
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                    },
                },
                new_run_fields={
                    "project_id": project_id,
                    "evaluation_type_ids": [
                        c.get("metric", "") for c in eligible_configs
                    ],
                    "created_by": user_id or "system",
                    "eval_metadata": {
                        "evaluation_type": "immediate",
                        "expected_config_count": len(eligible_configs),
                        "configs": configs_meta,
                    },
                },
            )
            _run_grading_finalize_hook(dispatch_eval_id, False)
            return {
                "status": "blocked",
                "evaluation_record_id": evaluation_record_id,
                "block": billing_block,
            }

        # Every TaskEvaluation row needs a judge_run_id (NOT NULL since
        # migration 043). CRITICAL: the unique constraint uq_task_evaluations_cell
        # keys on (evaluation_id, judge_run_id, generation_id, annotation_id,
        # field_name, created_by). Immediate eval writes a BARE field_name and
        # all configs grade the SAME annotation, so every config here shares
        # (annotation_id, field_name) — the ONLY field left to differentiate
        # rows is judge_run_id. So each config gets its OWN judge_run with a
        # distinct run_index; sharing one catch-all judge_run would make the
        # 2nd+ config on a field collide and silently drop. (Batch eval instead
        # encodes the config id into field_name; immediate keeps the bare name
        # so the modal can group by the real field.)
        from models import EvaluationJudgeRun

        # Per-dispatch cache so a config resolved once (or revisited on a retry
        # within the same dispatch) reuses the judge_run it already created
        # instead of issuing a second INSERT.
        _judge_run_by_idx: Dict[int, str] = {}

        def _get_or_create_judge_run_for_config(cfg: Dict[str, Any], idx: int) -> str:
            if idx in _judge_run_by_idx:
                return _judge_run_by_idx[idx]
            params = cfg.get("metric_parameters") or {}
            judge_model = params.get("judge_model")
            judges = params.get("judges")
            if isinstance(judges, list) and judges:
                judge_model = judges[0].get("judge_model_id") or judge_model

            # run_index doubles as a per-config disambiguator: each config gets a
            # distinct (evaluation_id, judge_model_id, run_index), hence a
            # distinct judge_run_id — what keeps the per-row
            # uq_task_evaluations_cell from colliding across configs. Look first
            # for a judge_run a prior dispatch already created for THIS config
            # (a resume reuses the same dispatch_eval_id), so we don't violate
            # uq_evaluation_judge_runs by re-inserting the same triple.
            existing = db.query(EvaluationJudgeRun).filter(
                EvaluationJudgeRun.evaluation_id == dispatch_eval_id,
                EvaluationJudgeRun.judge_model_id == judge_model,
                EvaluationJudgeRun.run_index == idx,
            ).first()
            if existing:
                # See _create_judge_run: revive a judge_run a prior cancel left
                # terminal so a resume regrades into a 'running' row, not a stale
                # 'failed'/'cancelled' one the finalizer would misread.
                if existing.status in ("failed", "cancelled"):
                    existing.status = "running"
                    existing.error_message = None
                    existing.completed_at = None
                    existing.started_at = datetime.now()
                    db.commit()
                _judge_run_by_idx[idx] = existing.id
                return existing.id

            # LLM-judge configs capture the same _param_provenance snapshot as
            # run_evaluation (academic-rigor traceability). Deterministic
            # metrics have no judge model, so they skip that resolution and
            # store judge_model_id=NULL.
            snapshot = None
            if judge_model:
                judge_model_obj = (
                    db.query(DBLLMModel).filter(DBLLMModel.id == judge_model).first()
                )
                judge_recommended = (
                    getattr(judge_model_obj, "recommended_parameters", None) or None
                )
                judge_provenance: Dict[str, Dict[str, Any]] = {}
                for _k in ("temperature", "max_tokens", "seed"):
                    value, source, rec_at_trigger = _resolve_param(
                        key=_k,
                        mode="evaluation",
                        model_recommended=judge_recommended,
                        project_cfg=None,
                        per_model_cfg=params,
                    )
                    judge_provenance[_k] = {
                        "value": value,
                        "source": source,
                        "recommended_at_trigger": rec_at_trigger,
                    }
                # The two post-resolution steps the bulk lane records too
                # (run_evaluation), so the snapshot shows what the judge is
                # actually sent: the per-metric max_tokens floor and the
                # per-model temperature constraint. The immediate compute
                # (_evaluate_llm_judge_single_impl) applies the same two.
                _apply_metric_max_tokens_floor(
                    cfg.get("metric"),
                    judge_provenance["max_tokens"]["value"],
                    judge_provenance["max_tokens"]["source"],
                    judge_provenance,
                )
                judge_constraints = (
                    getattr(judge_model_obj, "parameter_constraints", None) or None
                )
                _clamped_temp, _temp_clamped_from = clamp_temperature_to_constraint(
                    judge_provenance["temperature"]["value"], judge_constraints
                )
                if _temp_clamped_from is not None:
                    judge_provenance["temperature"]["clamped_from"] = _temp_clamped_from
                    judge_provenance["temperature"]["value"] = _clamped_temp
                snapshot = dict(params)
                snapshot["_param_provenance"] = judge_provenance

            jr = EvaluationJudgeRun(
                id=str(uuid.uuid4()),
                evaluation_id=dispatch_eval_id,
                judge_model_id=judge_model,  # None for deterministic metrics
                run_index=idx,
                status="running",
                started_at=datetime.now(),
                metric_parameters_snapshot=snapshot,
            )
            db.add(jr)
            db.flush()
            _judge_run_by_idx[idx] = jr.id
            return jr.id

        # ---- Resolve each config into a self-contained job (main session) ----
        #
        # Everything that needs THIS session (judge_run get-or-create, which
        # races under parallelism) is done here, serially, before fan-out.
        # Prediction/reference resolution needs no DB, so it happens here too.
        # `prediction_fields` carries a literal field name, a
        # `human:<field>` / `model:<field>` prefix, or the bulk selectors
        # `__all_human__` / `__all_model__`. The shared resolver is the same
        # one the dispatcher uses to decide whether there is anything to
        # grade, so the two cannot disagree. Model-side selectors never
        # resolve: single-sample immediate eval has no model generations.
        from immediate_eval_dispatch import resolve_human_prediction_field
        from task_rubric_resolution import (
            RUBRIC_MISSING,
            is_rubric_judge,
            resolve_grading_rubric,
        )

        jobs: List[Dict[str, Any]] = []
        skipped_configs: List[Dict[str, Any]] = []
        rubric_task = None
        for idx, eval_cfg in enumerate(eligible_configs):
            metric_type = eval_cfg.get("metric", "")
            pred_fields = eval_cfg.get("prediction_fields", [])
            ref_fields = eval_cfg.get("reference_fields", [])
            metric_params = eval_cfg.get("metric_parameters") or {}

            # A sheet judge without a usable Bewertungsbogen would only write
            # an error row (the judge raises NoUsableRubricError). The shared
            # dispatch already holds such configs; this catches runs that
            # were dispatched another way, or a sheet that went away since.
            if is_rubric_judge(eval_cfg):
                if rubric_task is None:
                    from project_models import Task as _RubricTask

                    rubric_task = (
                        db.query(_RubricTask).filter(_RubricTask.id == task_id).first()
                    )
                if (
                    rubric_task is None
                    or resolve_grading_rubric(db, rubric_task, metric_params) is None
                ):
                    logger.warning(
                        "[SingleSampleEval] Skipping %s - no usable Bewertungsbogen "
                        "for task %s",
                        metric_type,
                        task_id,
                    )
                    skipped_configs.append({
                        "id": eval_cfg.get("id", metric_type),
                        "metric": metric_type,
                        "prediction_fields": list(pred_fields or []),
                        "reason": RUBRIC_MISSING,
                    })
                    continue

            prediction_field, prediction_value = resolve_human_prediction_field(
                eval_cfg, annotation_results
            )
            reference_value = None

            from metric_filters import task_data_value

            for rf in ref_fields:
                reference_value = task_data_value(task_data, rf)
                if reference_value is not None:
                    break

            if prediction_value is None:
                logger.warning(f"[SingleSampleEval] Skipping {metric_type} - no prediction value")
                skipped_configs.append({
                    "id": eval_cfg.get("id", metric_type),
                    "metric": metric_type,
                    "prediction_fields": list(pred_fields or []),
                    "reason": "no_prediction_value",
                })
                continue

            # Each config gets its OWN judge_run (distinct run_index) so the
            # per-row uq_task_evaluations_cell stays unique even though every
            # config grades the same annotation+field. Created here in the main
            # session (committed before fan-out) so worker threads resolve the FK.
            judge_run_id = _get_or_create_judge_run_for_config(eval_cfg, idx)

            jobs.append({
                "metric_type": metric_type,
                "metric_params": metric_params,
                # The selector that resolved, not the config's first one:
                # a config listing ``__all_model__`` first graded the answer
                # field, and the row says so (shared/current_scores.py keys
                # older rows by that field too).
                "field_name": prediction_field or (pred_fields[0] if pred_fields else "field"),
                "prediction_value": prediction_value,
                "reference_value": reference_value,
                "judge_run_id": judge_run_id,
                "evaluation_config_id": eval_cfg.get("id"),
                "record_id": str(uuid.uuid4()),
            })

        # Commit the setup rows (EvaluationRun, default + per-config judge_runs)
        # so the worker threads' own sessions can resolve them as FK targets.
        db.commit()

        # ---- Fan out: each job computes + persists in its OWN session on a
        # worker thread. LLM judges are I/O-bound, so wall-clock ≈ slowest
        # job, not the sum — which keeps a multi-method submit inside the
        # frontend's poll budget. No job loads an embedding model: the
        # semantic and factuality metrics are batch only
        # (metric_filters.BATCH_ONLY_METRICS, left out by immediate_configs). ----
        results = []
        if jobs:
            results = _run_immediate_jobs_in_threads(
                jobs,
                dispatch_eval_id=dispatch_eval_id,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                organization_id=organization_id,
                user_id=user_id,
                task_data=task_data,
                org_billing_authorized=org_billing_authorized,
            )

        if not _complete_immediate_run(
            db,
            dispatch_eval_id,
            eligible_configs,
            graded=bool(jobs),
            skipped_configs=skipped_configs,
            annotation_id=annotation_id,
        ):
            _hold_committed_gradings(db, dispatch_eval_id, eligible_configs)
            _run_grading_finalize_hook(dispatch_eval_id, False)
            return {
                "status": "cancelled",
                "evaluation_record_id": evaluation_record_id,
                "results": results,
            }
        _settle_immediate_grading(
            db, dispatch_eval_id, results, project_id, task_id, annotation_id,
            graded=bool(jobs),
        )
        _report_missing_judge_keys(
            db, dispatch_eval_id, jobs, results, project_for_snapshot, task_id
        )
        if jobs:
            _record_grading_timeout(
                db,
                dispatch_eval_id,
                lane=lane,
                project_id=project_id,
                task_id=task_id,
                annotation_id=annotation_id,
                only_if_rows_timed_out=True,
            )

        return {
            "status": "completed",
            "evaluation_record_id": evaluation_record_id,
            "results": results,
        }

    except SoftTimeLimitExceeded:
        # The soft time limit fired (celery_queues: 420s on the quick lane);
        # the hard kill is 60s out. Do the minimum and get out: flag the row
        # so the frontend's 2s poller reports a real failure inside its 540s
        # ceiling, and have the answer graded again on the slow lane.
        logger.error(
            "[SingleSampleEval] soft time limit exceeded for run %s (%s lane)",
            evaluation_record_id,
            lane,
        )
        db.rollback()
        _hold_committed_gradings(db, evaluation_record_id, evaluation_configs)
        _mark_immediate_run_failed(
            db, evaluation_record_id, "Evaluation timed out"
        )
        _run_grading_finalize_hook(evaluation_record_id, False)
        _record_grading_timeout(
            db,
            evaluation_record_id,
            lane=lane,
            project_id=project_id,
            task_id=task_id,
            annotation_id=annotation_id,
        )
        return {"status": "error", "message": "Evaluation timed out"}
    except Exception as e:
        logger.error(f"[SingleSampleEval] Task failed: {e}")
        db.rollback()
        _hold_committed_gradings(db, evaluation_record_id, evaluation_configs)
        _mark_immediate_run_failed(db, evaluation_record_id, str(e))
        _run_grading_finalize_hook(evaluation_record_id, False)
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.task(name=HEAVY_LANE_TASK, bind=True)
def close_retired_heavy_lane(
    self,
    evaluation_record_id: str,
    evaluation_configs: List[Dict[str, Any]],
    annotation_id: Optional[str] = None,
    settled: bool = False,
    **_: Any,
) -> Dict[str, Any]:
    """Close a grading on submit whose semantic metrics an older release
    handed to the evaluation lane (``eval_metadata["heavy_lane"]``).

    Until core 2.118 the on-submit worker queued the semantic and factuality
    metrics of a grading here, and the run stayed open until they were in.
    They are batch only now (``metric_filters.BATCH_ONLY_METRICS``), so a
    message still queued when 2.118 is deployed computes nothing: each of
    its metrics without a row gets an error row saying so, and the run is
    completed with the rows it has. ``settled``: the interactive lane already
    settled the grading and told the student; otherwise it is settled as
    failed. A run no longer in flight is left alone. Remove this task once
    no deployment can hold such a message.
    """
    from immediate_eval_dispatch import (
        HEAVY_LANE_RETIRED,
        lock_in_flight_run,
        write_heavy_lane_error_rows,
    )

    db = SessionLocal()
    try:
        run = lock_in_flight_run(db, evaluation_record_id)
        if run is None:
            return {"status": "skipped", "evaluation_record_id": evaluation_record_id}
        write_heavy_lane_error_rows(db, run, HEAVY_LANE_RETIRED)
        _complete_immediate_run(
            db,
            run.id,
            evaluation_configs,
            graded=True,
            skipped_configs=[],
            annotation_id=annotation_id,
        )
        if not settled:
            _run_grading_finalize_hook(run.id, False)
        return {"status": "closed", "evaluation_record_id": evaluation_record_id}
    finally:
        db.close()


# Phase 5: _evaluate_falloesung_single moved to
# benger-extended/benger_extended/workers/falloesung_tasks.evaluate_falloesung_single
# and dispatched via the metric registry hook. See the
# llm_judge_falloesung branch in run_single_sample_evaluation above.


def _run_immediate_jobs_in_threads(
    jobs: List[Dict[str, Any]], **job_kwargs: Any
) -> List[Dict[str, Any]]:
    """Run the config jobs of one grading on submit side by side, one thread
    each (at most 8), and return their results in job order.

    Two things keep a slow or hanging judge from leaving the run ``running``
    for good, as Bewertungsbogen gradings on a custom endpoint did in
    production (hours, until someone cancelled them):

    - Each job runs in a copy of the task's context, so the provider-call
      deadline the worker sets for the task (``worker_celery`` task_prerun,
      ``ai_services.call_deadline``) caps its calls too. A new thread starts
      with an empty context, so before this the jobs' calls ran on their
      clients' own limits (a custom endpoint: 300 s per attempt and one
      retry), past the task's 420 s soft limit.
    - When the soft limit fires anyway, ``SoftTimeLimitExceeded`` (raised in
      this thread, which waits for the jobs) is no job's error: it propagates,
      and the pool is left without waiting for the jobs still running, so the
      task's handler marks the run failed before the hard kill. Waiting for
      them, as leaving a ``with ThreadPoolExecutor()`` block does, ran into the
      hard kill, which ends the process before anything is recorded.
    """
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=min(len(jobs), 8))
    finished = False
    try:
        futures = [
            pool.submit(
                contextvars.copy_context().run,
                _run_immediate_config_job,
                job=job,
                **job_kwargs,
            )
            for job in jobs
        ]
        results = []
        for fut in futures:
            try:
                results.append(fut.result())
            except SoftTimeLimitExceeded:
                raise
            except Exception as e:  # defensive — the job fn catches its own
                logger.error(f"[SingleSampleEval] config job crashed: {e}")
                results.append({"status": "error", "error": str(e)})
        finished = True
        return results
    finally:
        pool.shutdown(wait=finished, cancel_futures=not finished)


def _run_immediate_config_job(
    *,
    job: Dict[str, Any],
    dispatch_eval_id: str,
    project_id: str,
    task_id: str,
    annotation_id: Optional[str],
    organization_id: Optional[str],
    user_id: Optional[str],
    task_data: Dict[str, Any],
    org_billing_authorized: bool = False,
) -> Dict[str, Any]:
    return _run_immediate_config_job_impl(
        job=job,
        dispatch_eval_id=dispatch_eval_id,
        project_id=project_id,
        task_id=task_id,
        annotation_id=annotation_id,
        organization_id=organization_id,
        user_id=user_id,
        task_data=task_data,
        org_billing_authorized=org_billing_authorized,
    )


def _evaluate_llm_judge_single(
    db, record_id, immediate_eval_id, project_id, task_id,
    annotation_id, user_id, field_name, metric_type, prediction,
    reference, metric_params, organization_id,
    judge_run_id: Optional[str] = None,
    evaluation_config_id: Optional[str] = None,
    org_billing_authorized: bool = False,
):
    return _evaluate_llm_judge_single_impl(
        db, record_id, immediate_eval_id, project_id, task_id,
        annotation_id, user_id, field_name, metric_type, prediction,
        reference, metric_params, organization_id,
        judge_run_id=judge_run_id,
        evaluation_config_id=evaluation_config_id,
        org_billing_authorized=org_billing_authorized,
    )


# =============================================================================
# Worker bootstrap: register the extension packages' Celery tasks
# =============================================================================
#
# Phase 5 of the academic-rigor overhaul. An extension package ships
# additional Celery tasks (e.g. tasks.run_immediate_falloesung) and metric
# handlers (llm_judge_falloesung). They register themselves into THIS Celery
# app through `<package>.workers.register_tasks(app)`. The registry
# (/shared/extension_registry.py) decides which packages load, in which
# order, and runs the version handshake the API's extensions.py runs, so a
# mismatched package surfaces loudly at startup, not in a silent dispatch
# error during evaluation. Community edition (no package): a clean no-op.
import celery_queues as _celery_queues  # noqa: E402
import extension_registry as _extension_registry  # noqa: E402
from worker_celery import apply_task_annotations  # noqa: E402


def _app_task_names(celery_app) -> set:
    """Names of the tasks on ``celery_app``, bound or still pending.

    Before the app is finalized ``@app.task`` leaves a proxy in
    ``app._pending`` instead of a task in ``app._tasks``; its name is read
    from the decorator's arguments so the app is not finalized early.
    """
    names = set(celery_app._tasks)
    for proxy in list(celery_app._pending):
        if proxy.__evaluated__():
            continue
        fun = object.__getattribute__(proxy, "_Proxy__args")[0]
        kwargs = object.__getattribute__(proxy, "_Proxy__kwargs")
        names.add(kwargs.get("name") or celery_app.gen_task_name(fun.__name__, fun.__module__))
    return names


def _finalize_time_task_names() -> set:
    """Names any app gains when it is finalized: Celery's built-in tasks and
    every shared task connected so far, read from a throwaway app."""
    from celery import Celery

    probe = Celery("extension-task-probe", set_as_current=False)
    probe.finalize()
    return set(probe._tasks)


def _check_extension_tasks_routed(package: str, task_names) -> None:
    """Every task ``package`` registers must be routed by its get_task_queues().

    An unrouted task would fall back to the default queue with that queue's
    time limits. A required package refuses to start; an optional one logs.
    """
    unrouted = sorted(
        name for name in task_names if _celery_queues.task_owner(name) != package
    )
    if not unrouted:
        return
    _celery_queues.note_unrouted_extension_tasks(package, unrouted)
    message = (
        f"Extension package {package} registers Celery tasks its get_task_queues() "
        f"does not route: {unrouted}"
    )
    if _extension_registry.is_required(package):
        raise RuntimeError(
            f"{message}. {_extension_registry.requirement_source(package)} is set: "
            "refusing to start."
        )
    logger.error("%s; they fall back to %r.", message, _celery_queues.DEFAULT_QUEUE)


def _register_extension_tasks() -> None:
    """Load the extension packages and register their tasks onto ``app``."""
    for ext in _extension_registry.load_all():
        ext_workers = _extension_registry.worker_module(ext.name, strict=True)
        register_tasks = getattr(ext_workers, "register_tasks", None)
        if register_tasks is None:
            continue
        before = _app_task_names(app) | _finalize_time_task_names()
        with _extension_registry.owner(ext.name):
            register_tasks(app)
        _check_extension_tasks_routed(ext.name, _app_task_names(app) - before)
        logger.info("Worker: %s Celery tasks registered", ext.name)
        # NOTE: register_metric_handlers is wired through
        # ml_evaluation/__init__.py at module-import time (Phase 1) so
        # the registry is already populated by the time the worker
        # starts dispatching. We do NOT re-register here; that would
        # replace the handler with itself and emit a noisy warning.
    # The packages' get_task_queues() names joined the routing table during
    # load_all(); rebuild the annotations so a package task that sets no time
    # limit of its own gets its queue's limits (its own limits always win).
    apply_task_annotations()


_register_extension_tasks()
if not _extension_registry.loaded():
    logger.info("Worker: community edition (no extension package loaded)")
else:
    # Master flags extension.<EXTENSION_ID> (core 2.42; idempotent, the
    # ml_evaluation import registers them too).
    import extension_activation as _extension_activation  # noqa: E402

    _extension_activation.register_master_flags(_extension_registry.loaded())


# =============================================================================
# Per-cell evaluation fan-out (Phase 4 of the eval-parallelization refactor)
#
# `tasks.run_evaluation` is an ORCHESTRATOR. It does the heavy setup
# (status flip, project load, judge_run pre-creation, sample_evaluator
# preparation), enumerates the work units (one per task×generation and
# one per task×annotation), and dispatches each as a per-cell Celery
# sub-task via `chord(group(...))(finalize_evaluation_run)`. Cell
# sub-tasks run in parallel across the worker pool. The chord callback
# `finalize_evaluation_run` aggregates child judge-run statuses, recomputes
# the metrics dict from `TaskEvaluation` rows, and sets the parent's
# terminal status — exactly once when every header sub-task has finished.
#
# Concurrency hazards and their mitigations:
#   * `EvaluationJudgeRun` UQ races → orchestrator pre-creates all
#     judge_run rows before dispatch; sub-tasks never call _create_judge_run.
#   * Evaluator cache thrashing → each sub-task instantiates its own
#     `LLMJudgeEvaluator` per process; `SampleEvaluator` global model
#     caches in `ml_evaluation/sample_evaluator.py` are process-local
#     so the first cell per worker pays the load cost and the rest are free.
#   * `evaluate_missing_only` double-eval → orchestrator pre-filters
#     `configs_for_cell` against the existing-evaluations set; the partial
#     unique index from migration 049 plus `_bulk_upsert_task_evaluations`
#     (which only replaces a retryable error row) at insert time is the
#     defense-in-depth against concurrent triggers.
#   * `samples_evaluated` lost updates → SQL `UPDATE ... SET col = col + :n`
#     from each sub-task; Postgres serializes on the row.
#   * Parent status finalization race → Celery chord callback fires
#     exactly once after every sub-task terminates (success or failure).
# =============================================================================


def _reconstruct_judge_evaluators_for_cell(
    *,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    triggered_by_user_id: str,
    organization_id: Optional[str],
    db,
    project_id: Optional[str] = None,
) -> tuple:
    """Per-sub-task reconstruction of LLMJudgeEvaluator instances.

    Mirrors the orchestrator's judge-evaluator init block (formerly at
    `tasks.py` ~lines 2641-2661) but operates with judge_run_ids the
    orchestrator already created (no `_create_judge_run` calls — those
    happen exactly once in the orchestrator). Each call constructs fresh
    instances in the sub-task's process; safe to call from multiple
    workers concurrently because there's no shared state.

    Returns (judge_runs_by_config, llm_judge_evaluators) where:
      - judge_runs_by_config[cid] = list of {judge_model_id, run_index,
        judge_run_id, evaluator, init_error} dicts (evaluator may be None if
        init failed for that judge; init_error then says why)
      - llm_judge_evaluators[cid] = the FIRST initialized evaluator for
        the config (for the legacy guard branches that still consult it
        in scalar form)
    """
    from ml_evaluation.llm_judge_evaluator import create_llm_judge_for_user

    judge_runs_by_config: Dict[str, List[Dict[str, Any]]] = {}
    llm_judge_evaluators: Dict[str, Any] = {}
    billing_authorized = None  # derived once, on the first judge

    for config in configs_for_cell:
        metric = config.get("metric", "")
        if not metric.startswith("llm_judge_"):
            continue
        config_id = config.get("id", "unknown")
        entries = judge_run_ids_by_config.get(config_id, []) or []
        judge_runs_by_config.setdefault(config_id, [])

        for entry in entries:
            judge_model_id = entry["judge_model_id"]
            run_index = entry["run_index"]
            judge_run_id = entry["judge_run_id"]
            # The orchestrator stashed the fully-resolved construction
            # kwargs at trigger time (`_resolve_judge` chain, temperature
            # clamp, seed perturbation). Sub-tasks just unpack them; we
            # never recompute or re-resolve here so a divergence between
            # orchestrator + sub-task param logic is impossible.
            construct_kwargs = entry.get("judge_evaluator_kwargs") or {}
            if billing_authorized is None:
                billing_authorized = _batch_cell_billing_authorized(
                    db,
                    project_id=project_id,
                    user_id=triggered_by_user_id,
                    organization_id=organization_id,
                    configs=configs_for_cell,
                )

            init_error = None
            try:
                evaluator = create_llm_judge_for_user(
                    db=db,
                    user_id=triggered_by_user_id,
                    organization_id=organization_id,
                    project_id=project_id,
                    org_billing_authorized=billing_authorized,
                    **construct_kwargs,
                )
                # The factory returns a service-less evaluator instead of
                # raising when the user has no key or access (the orchestrator
                # applies the same rule); its calls would only fail with a
                # generic message, so the cell's error row says why instead.
                if not (
                    evaluator.ai_service
                    or os.environ.get("E2E_TEST_MODE") == "true"
                ):
                    raise RuntimeError(
                        f"no AI service available for judge {judge_model_id}: "
                        "the triggering user or organization has no access to it "
                        "or no API key stored for it"
                    )
            except Exception as init_err:
                logger.warning(
                    f"Sub-task: failed to init judge {judge_model_id} run {run_index} "
                    f"for config {config_id}: {init_err}"
                )
                evaluator = None
                # The error row of the cell says why, not just that the judge
                # is "not initialized".
                init_error = str(init_err)[:300] or type(init_err).__name__

            judge_runs_by_config[config_id].append({
                "judge_model_id": judge_model_id,
                "run_index": run_index,
                "judge_run_id": judge_run_id,
                "evaluator": evaluator,
                "init_error": init_error,
            })
            if evaluator is not None and config_id not in llm_judge_evaluators:
                llm_judge_evaluators[config_id] = evaluator

    return judge_runs_by_config, llm_judge_evaluators


def _build_sample_evaluator_for_cell(
    evaluation_id: str,
    configs_for_cell: List[Dict[str, Any]],
):
    """Per-sub-task SampleEvaluator construction.

    Lifted from the orchestrator's `field_configs` / `metric_parameters`
    build at `tasks.py` ~lines 2796-2812. Each sub-task builds its own
    instance, but the underlying transformer model caches in
    `sample_evaluator.py` are module-level, so only the first sub-task
    per worker process actually loads BERTScore/MoverScore/etc. weights.
    """
    from metric_filters import graded_reference_fields
    from ml_evaluation.sample_evaluator import SampleEvaluator

    field_configs: Dict[str, Dict[str, str]] = {}
    metric_parameters: Dict[str, Dict[str, Any]] = {}
    for config in configs_for_cell:
        config_id = config.get("id", "unknown")
        metric = config.get("metric", "")
        params = config.get("metric_parameters") or {}
        for pred_field in config.get("prediction_fields", []):
            for ref_field in graded_reference_fields(config):
                field_key = f"{config_id}|{pred_field}|{ref_field}"
                field_configs[field_key] = {"type": "text"}
                if params:
                    metric_parameters[field_key] = {metric: params}
    return SampleEvaluator(evaluation_id, field_configs, metric_parameters)


# 7-day TTL covers even pathologically slow evals (concurrency=1 with
# 90s LLM judge timeouts compounding); a 1-day TTL would expire mid-run
# and let a poison cell reset to "first attempt" exactly when it should
# be bailed.
_CELL_ATTEMPT_TTL_SECS = 7 * 86400
_CELL_ATTEMPT_LIMIT = 3

# Whitelist of failure-reason buckets the classifier can emit. Anything
# off this list lands in `"other"` so a misbehaving LLM SDK emitting
# one new exception class per call can't grow `failures_by_reason`
# unboundedly inside the parent's JSON column.
_FAILURE_REASON_BUCKETS = frozenset({
    "rate_limit",
    "timeout",
    "content_policy",
    "quota_exceeded",
    "poison_cell_max_attempts",
    "other",
})


# Why an evaluation config matched no subject to grade. Same whitelist-only
# discipline as the failure buckets above: an unrecognised situation lands in
# `"other"` rather than leaking free text into `eval_metadata`.
#
# The split that matters is BENIGN vs blocking. "Everything was already
# graded" is a legitimate no-op; every other reason means the run asked for
# something that cannot exist, which is a misconfiguration an operator has to
# see. The old code conflated the two and reported both as success.
_CONFIG_MATCH_REASONS = frozenset({
    "all_cells_already_evaluated",
    "manual_metric",
    "no_prediction_fields",
    "no_generations",
    "generation_filters_excluded_all",
    "no_annotations",
    "all_annotations_cancelled",
    "annotator_filter_excluded_all",
    "classifier_unavailable",
    "side_not_selected",
    "other",
})

# The only reasons that must NOT fail a run.
_BENIGN_MATCH_REASONS = frozenset({
    "all_cells_already_evaluated",
    "manual_metric",
    "side_not_selected",
})


def _classify_config_match(
    side,
    *,
    gen_cells,
    ann_cells,
    gen_pool_scoped,
    gen_pool_raw,
    ann_pool_scoped,
    ann_pool_raw,
    ann_pre_filter,
    missing_only,
    generation_filters_active,
    annotator_filter_active,
    classifier_unavailable,
):
    """Why did this config contribute no cell? ``None`` when it did.

    Cells are built per SUBJECT (a generation or an annotation) and every cell
    carries the whole config list, so "this config produced no cell" really
    means "the side this config grades held no subject". Which side that is
    comes from ``eval_field_classification.classify_pred_fields``.

    Precedence is deliberate and ordered, so the reported reason is the most
    actionable one rather than whichever check ran first.
    """
    if classifier_unavailable:
        return "classifier_unavailable"

    metric = (side.get("metric") or "").strip()
    if metric.startswith("korrektur_"):
        # Human grading is a person filling a form, never dispatched.
        return "manual_metric"

    wants_human = bool(side.get("human_fields"))
    wants_llm = bool(side.get("llm_fields"))
    if not wants_human and not wants_llm:
        # The run left out the only side this config grades.
        if side.get("side_not_selected"):
            return "side_not_selected"
        return "no_prediction_fields"

    # Matched if EITHER side produced a cell.
    if (wants_llm and gen_cells) or (wants_human and ann_cells):
        return None

    # A config naming both sides reports the generation reason; an ambiguous
    # merge of two reasons would be less useful than a definite one.
    if wants_llm:
        if gen_pool_scoped > 0:
            # Subjects existed and every one was filtered out as done. Only
            # missing-only mode builds that skip set; under a forced rerun
            # zero cells can only mean a real mismatch.
            return "all_cells_already_evaluated" if missing_only else "other"
        if generation_filters_active and gen_pool_raw > 0:
            return "generation_filters_excluded_all"
        return "no_generations"

    if ann_pool_scoped > 0:
        return "all_cells_already_evaluated" if missing_only else "other"
    if annotator_filter_active and ann_pre_filter > 0:
        return "annotator_filter_excluded_all"
    if ann_pool_raw > 0:
        return "all_annotations_cancelled"
    return "no_annotations"


#: Operator-facing text per reason. `{label}` is the config's display name.
_MATCH_REASON_HELP = {
    "no_generations": (
        "grades model generations and this project has none. Generate "
        "responses first, or point the evaluation at a 'human:' field."
    ),
    "generation_filters_excluded_all": (
        "grades model generations, and this run's model / prompt-structure "
        "filters excluded every one of them."
    ),
    "no_annotations": (
        "grades human annotations and this project has none. Submit an "
        "annotation first, or point the evaluation at a 'model:' field."
    ),
    "all_annotations_cancelled": (
        "grades human annotations and every annotation on these tasks is "
        "cancelled."
    ),
    "annotator_filter_excluded_all": (
        "grades human annotations, and this run's annotator filter excluded "
        "every one of them."
    ),
    "no_prediction_fields": (
        "has no prediction field configured, so there is nothing to grade."
    ),
    "side_not_selected": (
        "grades only the side this run left out (no models or no annotators "
        "selected)."
    ),
    "classifier_unavailable": (
        "could not be classified: the shared field-classification module "
        "failed to import, so the worker cannot tell which side to grade."
    ),
    "other": "matched no subject to grade.",
}


def _match_reason_help(reason, subject_counts=None):
    """Operator-facing text for one match ``reason``.

    With ``subject_counts`` ({"generations": int, "answers": int} over the
    run's tasks), the two side-mismatch reasons say what the OTHER side holds
    and which selector would grade it. On prod an exam's judge aimed at
    '__all_model__' was told only that there were no generations, never that
    the exam had submitted answers it could have graded. Every other reason,
    and a call without counts, keeps the general text.
    """
    counts = subject_counts or {}
    generations = counts.get("generations")
    answers = counts.get("answers")
    have_counts = isinstance(generations, int) and isinstance(answers, int)
    if reason == "no_generations" and have_counts:
        if answers > 0:
            return (
                f"grades model generations and this project has none. It has "
                f"{answers} submitted answer(s): to grade them, point the "
                f"evaluation at a 'human:' field such as 'human:loesung', or at "
                f"'__all_human__'."
            )
        return (
            "grades model generations, and this project has no model "
            "generations and no submitted answers yet, so there is nothing to "
            "grade on either side."
        )
    if reason == "no_annotations" and have_counts:
        if generations > 0:
            return (
                f"grades human annotations and this project has none. It has "
                f"{generations} model generation(s): to grade them, point the "
                f"evaluation at a 'model:<field>' field or at '__all_model__'."
            )
        return (
            "grades human annotations, and this project has no submitted "
            "answers and no model generations yet, so there is nothing to "
            "grade on either side."
        )
    return _MATCH_REASON_HELP.get(reason, _MATCH_REASON_HELP["other"])


def _attach_subject_counts(records, subject_counts):
    """Store the run's subject counts on every config that matched nothing.

    The run page phrases each unmatched config's reason in the reader's
    language and names what the other side holds ("it has 3 submitted
    answers"). The English ``error_message`` already carries that; this puts
    the numbers into ``eval_metadata.match_by_config`` as data. Additive:
    existing keys stay, matched configs get nothing, ``None`` counts are a
    no-op. Mutates and returns ``records``.
    """
    if not subject_counts:
        return records
    counts = {
        "generations": int(subject_counts.get("generations") or 0),
        "annotations": int(subject_counts.get("answers") or 0),
    }
    for rec in records:
        if rec.get("reason") is not None:
            rec["subject_counts"] = dict(counts)
    return records


def _summarize_config_match(records, subject_counts=None):
    """``(should_fail, error_message)`` for a run that dispatched no cell.

    Fails when ANY config carries a blocking reason. The message names the
    configs and says what to do, in the spirit of the rubric-resolution error:
    state what was missing and how to fix it, not just that something was.
    ``subject_counts`` ({"generations": int, "answers": int} over the run's
    tasks) lets the side-mismatch reasons name what the other side holds.
    """
    blocking = [
        r
        for r in records
        # `reason is None` means the config DID match; only an actual reason
        # can block. Without this guard a matched config counted as blocking.
        if r.get("reason") is not None
        and r.get("reason") not in _BENIGN_MATCH_REASONS
    ]
    if not blocking:
        return False, ""

    parts = []
    for rec in blocking[:2]:
        label = rec.get("display_name") or rec.get("config_id") or rec.get("metric")
        reason = rec.get("reason") or "other"
        help_text = _match_reason_help(reason, subject_counts)
        fields = rec.get("human_fields", []) + rec.get("llm_fields", [])
        selectors = ", ".join(repr(f) for f in fields) or "none"
        parts.append(
            f"'{label}' ({rec.get('metric')}) - {reason}: "
            f"prediction field {selectors} {help_text}"
        )
    if len(blocking) > 2:
        parts.append(f"[+{len(blocking) - 2} more]")

    message = (
        f"no cells matched the evaluation configuration "
        f"({len(records) - len(blocking)} of {len(records)} configs matched "
        f"any cell): " + "; ".join(parts)
    )
    return True, message[:500]


def _record_cell_attempt(evaluation_id: str, cell_key: str) -> int:
    """Per-cell attempt counter in Redis, used as a poison-cell guard.

    With `acks_late=True` + `reject_on_worker_lost=True` on the cell
    sub-tasks, a cell that deterministically crashes the worker (e.g.
    deterministic OOM on a 50KB generation with all embedding metrics)
    would be redelivered indefinitely — `max_retries` only counts
    explicit `self.retry()` calls, not broker-level redeliveries. This
    counter caps that loop: after `_CELL_ATTEMPT_LIMIT` redeliveries
    the sub-task records the failure reason and short-circuits, the
    chord still completes, and the parent run finalizes without
    burning unbounded LLM/judge quota.

    Falls back to "first attempt" on Redis error rather than blocking
    the eval; a Redis outage shouldn't fail-open into burning quota
    long-term, but during the outage we'd rather process normally.
    """
    try:
        client = redis.from_url(app.conf.broker_url)
        key = f"benger:cell_attempts:{evaluation_id}:{cell_key}"
        n = client.incr(key)
        client.expire(key, _CELL_ATTEMPT_TTL_SECS)
        return int(n)
    except Exception as ex:
        logger.warning(f"_record_cell_attempt redis error: {ex}; treating as first attempt")
        return 1


def _record_cell_failure_reason(
    db, evaluation_id: str, reason: str, detail: Optional[str] = None
) -> None:
    """Increment `eval_metadata.failures_by_reason[reason]` so the UI
    can surface *why* cells silently failed (rate-limit, judge timeout,
    poison cell, etc.) instead of just `samples_failed=N` with no
    breakdown.

    Two nested `jsonb_set` calls are required, NOT one: Postgres'
    `create_missing=true` only creates the *leaf* key — it cannot create a
    missing intermediate parent. A single `jsonb_set(.., {failures_by_reason,
    <reason>}, .., true)` against an eval_metadata that has no
    `failures_by_reason` key is a SILENT NO-OP (it returns the input
    unchanged), so the FIRST failure of any kind was never recorded. The
    inner `jsonb_set` seeds the parent object (`failures_by_reason` ←
    COALESCE(existing, '{}')) so the outer one can then set the leaf.

    ``detail`` is the concrete message behind the bucket (the exception
    text); it is kept with `_record_cell_failure_detail`.

    Skips entirely when the parent is already terminal, mirroring the
    `_bump_evaluation_counters` guard."""
    from sqlalchemy import text as _text

    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = (
                 jsonb_set(
                   -- Ensure the failures_by_reason parent object exists first;
                   -- jsonb_set can't auto-create a missing intermediate path.
                   jsonb_set(
                     COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                     ARRAY['failures_by_reason'],
                     COALESCE(eval_metadata::jsonb->'failures_by_reason', '{}'::jsonb),
                     true
                   ),
                   ARRAY['failures_by_reason', :reason],
                   to_jsonb(
                     COALESCE(
                       (eval_metadata::jsonb->'failures_by_reason'->>:reason)::int,
                       0
                     ) + 1
                   ),
                   true
                 )
               )::json
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {"evaluation_id": evaluation_id, "reason": reason},
    )
    if detail:
        _record_cell_failure_detail(db, evaluation_id, detail)


def _record_gradings_without_facts(db, evaluation_id: str, count: int) -> None:
    """Add ``count`` to ``eval_metadata.gradings_without_facts``: gradings
    whose judge saw no case facts although the task carried a facts-like
    field (``case_facts.missing_facts_fields``). The run view shows it so a
    judge graded blind is noticed (the ZJS Fälle failure). Not limited to
    open runs: a grading on submit writes into a run that stays completed."""
    from sqlalchemy import text as _text

    from case_facts import GRADINGS_WITHOUT_FACTS_KEY

    if count <= 0:
        return
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = jsonb_set(
                 COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                 ARRAY[:key],
                 to_jsonb(COALESCE((eval_metadata::jsonb->>:key)::int, 0) + :n)
               )::json
             WHERE id = :evaluation_id
            """
        ),
        {"evaluation_id": evaluation_id, "key": GRADINGS_WITHOUT_FACTS_KEY, "n": count},
    )


# How many distinct cell messages a run keeps, and how long each may be.
_CELL_FAILURE_DETAIL_CAP = 5
_CELL_FAILURE_DETAIL_MAX_LEN = 300


def _record_cell_failure_detail(db, evaluation_id: str, detail: str) -> None:
    """Keep the message of a cell that failed or graded nothing in
    `eval_metadata.failure_details` (a bounded list of distinct strings).

    `failures_by_reason` only counts buckets; the finalizer needs the words
    to tell the user why a judge run ended with no rows. Bounded like that
    column so a run with thousands of failing cells cannot grow the JSON.
    Skips a terminal parent like `_record_cell_failure_reason`."""
    from sqlalchemy import text as _text

    text = _strip_control_chars(" ".join(str(detail).split()))[:_CELL_FAILURE_DETAIL_MAX_LEN]
    if not text:
        return
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET eval_metadata = jsonb_set(
                 COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                 ARRAY['failure_details'],
                 CASE
                   WHEN jsonb_array_length(
                          COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                        ) < :cap
                    AND NOT (
                          COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                          @> to_jsonb(CAST(:detail AS text))
                        )
                   THEN COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                        || to_jsonb(CAST(:detail AS text))
                   ELSE COALESCE(eval_metadata::jsonb->'failure_details', '[]'::jsonb)
                 END,
                 true
               )::json
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {
            "evaluation_id": evaluation_id,
            "detail": text,
            "cap": _CELL_FAILURE_DETAIL_CAP,
        },
    )


def _classify_cell_failure(exc: BaseException) -> str:
    """Bucket a cell exception into one of `_FAILURE_REASON_BUCKETS`.

    Whitelist-only — unknown exception types map to `"other"` rather
    than leak their class name into `eval_metadata.failures_by_reason`,
    which would let a misbehaving SDK grow the JSON object unboundedly.

    Exception-name match is anchored on substring (`endswith` /
    suffix) so `EnumerateError` doesn't false-positive into
    `rate_limit` just because "rate" appears inside "enumerate".
    """
    cls_name = type(exc).__name__
    cls_lower = cls_name.lower()
    msg = str(exc).lower()
    # Known LLM-provider error class names typically end with the
    # canonical suffix (RateLimitError, TimeoutError, ContentPolicyViolationError).
    if (
        cls_lower.endswith("ratelimiterror")
        or cls_lower.endswith("ratelimit")
        or "rate limit" in msg
        or "rate_limit" in msg
        or "429" in msg
    ):
        return "rate_limit"
    if cls_lower.endswith("timeouterror") or cls_lower.endswith("timeout"):
        return "timeout"
    if "content" in msg and ("policy" in msg or "filter" in msg):
        return "content_policy"
    if "quota" in msg and ("exceeded" in msg or "limit" in msg):
        return "quota_exceeded"
    return "other"


def _bulk_upsert_task_evaluations(
    db, rows: List[Dict[str, Any]]
) -> Tuple[int, int, int, int]:
    """Insert TaskEvaluation rows against the partial unique index
    `uq_task_evaluations_cell` (migration 049). On a conflict the new row
    replaces the existing one only when that row is a failed, unscored
    error row: a retry or resume regrades into the same run and judge run,
    so its rows carry the key of the attempt that hit a rate limit or a
    timeout. Any other conflict is dropped.

    Returns `(rows_added, passed, failed, rows_written)`. The first three
    are the parent counter deltas, derived from `RETURNING` so the caller
    bumps by what really landed, not by what it requested. A replaced row
    was counted once already as a failed sample, so it adds no row and
    moves its count from failed to passed when the regrade passed.
    `rows_written` counts inserted plus replaced rows: a replaced row that
    failed again changes no counter but is still new work to report. On a
    Celery message redelivery, all rows hit conflict and `(0, 0, 0, 0)` is
    returned: the redelivered task contributes nothing to
    `samples_evaluated` / `samples_passed` / `samples_failed`, eliminating
    the double-bump race that an unconditional `samples_evaluated += N`
    would have on retry.

    UUID PKs are generated fresh per insert so PK collisions are
    statistically impossible.
    """
    if not rows:
        return (0, 0, 0, 0)
    from collections import defaultdict
    from sqlalchemy import and_, func, literal_column, not_
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    import content_blobs
    from evaluation_planning import _SCORED_METRICS_SQL, _TERMINAL_ERROR_SQL
    from models import TaskEvaluation

    # The texts go to content_blobs; the rows carry their references.
    rows = content_blobs.externalize_rows(
        db.connection(), rows, content_blobs.TASK_EVALUATION_FIELDS
    )

    table = TaskEvaluation.__table__
    sentinel = literal_column("'00000000-0000-0000-0000-000000000000'")
    cell_key = [
        table.c.evaluation_id,
        table.c.judge_run_id,
        func.coalesce(table.c.generation_id, sentinel),
        func.coalesce(table.c.annotation_id, sentinel),
        table.c.field_name,
        func.coalesce(table.c.created_by, sentinel),
    ]
    replaceable = and_(
        table.c.error_message.isnot(None),
        not_(func.coalesce(table.c.passed, False)),
        not_(literal_column(_SCORED_METRICS_SQL)),
        not_(literal_column(_TERMINAL_ERROR_SQL)),
    )

    # The cell sub-task's `sample_results` mixes rows from
    # `SampleEvaluator.evaluate_sample()` (which return full payloads
    # incl. `confidence_score`/`processing_time_ms`) with hand-built
    # error/judge dicts that omit those keys. Two Postgres failure
    # modes if we pass mixed shapes to one multi-row INSERT:
    #
    #   1. SQLAlchemy uses the FIRST row's key set as the column
    #      list and rejects later rows that drop a column with:
    #        "INSERT value for column X is explicitly rendered as a
    #         bound parameter in the VALUES clause; a Python-side
    #         value or SQL expression is required"
    #
    #   2. If we union-fill missing keys with None to satisfy (1),
    #      we override Postgres' server defaults for NOT NULL columns
    #      like `truncated` (server_default=false) and `refusal`
    #      (server_default=false). The explicit NULL fails the
    #      NOT NULL constraint.
    #
    # Fix: group rows by their column keyset, then one multi-row
    # INSERT per group. Each group has a consistent column list,
    # server defaults still apply to columns NO row in the group
    # provides, and the conflict handling + `RETURNING` work per-group.
    groups = defaultdict(list)
    seen_keys = set()
    for r in rows:
        key = tuple(
            r.get(c)
            for c in (
                "evaluation_id", "judge_run_id", "generation_id",
                "annotation_id", "field_name", "created_by",
            )
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        groups[tuple(sorted(r.keys()))].append(r)

    n_added = n_passed = n_failed = n_written = 0
    for _, group_rows in groups.items():
        stmt = pg_insert(table).values(group_rows)
        stmt = (
            stmt.on_conflict_do_update(
                index_elements=cell_key,
                index_where=table.c.evaluation_id.isnot(None),
                set_={
                    **{
                        c.name: stmt.excluded[c.name]
                        for c in table.columns
                        if c.name not in ("id", "created_at")
                    },
                    "created_at": func.now(),
                },
                where=replaceable,
            )
            .returning(table.c.passed, literal_column("(xmax = 0)").label("inserted"))
        )
        for r in db.execute(stmt).fetchall():
            n_written += 1
            if not r.inserted:
                # The replaced row was a failed error row.
                n_failed -= 1
            else:
                n_added += 1
            n_passed += 1 if r.passed is True else 0
            n_failed += 1 if r.passed is False else 0
    return (n_added, n_passed, n_failed, n_written)


def _run_accepts_rows(db, evaluation_id: str) -> bool:
    """Whether a cell may still write its rows into run ``evaluation_id``:
    not once the run was cancelled.

    A cell checks its run's status when it starts, but its judge calls take
    minutes, and a run cancelled meanwhile kept getting rows (prod: rows
    written 8 and 17 minutes after the cancel, one of which became the
    student's grade). Called right before the cell's rows are written, it
    locks the run row until the cell commits, so a cancel either lands
    before the check (no rows) or waits for the cell (its rows were written
    before the cancel and are kept, as the cancel promises). The counter
    bump that follows locks the same row in the same transaction, so this
    adds no other lock. A paused run still takes rows: a resume skips the
    work they already did.
    """
    from models import EvaluationRun

    status = (
        db.query(EvaluationRun.status)
        .filter(EvaluationRun.id == evaluation_id)
        .with_for_update()
        .scalar()
    )
    return status != "cancelled"


def _bump_evaluation_counters(
    db,
    *,
    evaluation_id: str,
    samples_evaluated: int,
    samples_passed: int,
    samples_failed: int,
) -> None:
    """Atomic SQL UPDATE that bumps the parent EvaluationRun's counters.

    Postgres serializes row-level UPDATEs on `id = :evaluation_id`, so
    concurrent sub-task bumps don't lose updates. `samples_passed` and
    `samples_failed` live inside the `eval_metadata` blob; bump them
    with `jsonb_set` + `coalesce` so a missing key starts from 0. The
    column is typed `json` (legacy), and Postgres 18 with FIPS-enforced
    OpenSSL refuses implicit `json`↔`jsonb` coercion — so cast
    explicitly: `eval_metadata::jsonb` for the read side, then
    `(... )::json` to write back.
    """
    from sqlalchemy import text as _text

    if samples_evaluated == 0 and samples_passed == 0 and samples_failed == 0:
        return
    # The `status NOT IN ('completed','failed','cancelled')` filter is
    # the TOCTOU guard for finalize: once the chord callback marks the
    # parent terminal, any late sub-task bump (e.g. from a Celery
    # message redelivery after the chord backend's barrier released)
    # becomes a no-op (rowcount=0) instead of clobbering the finalized
    # counters or resurrecting `eval_metadata`. Also covers the
    # admin-cancels-mid-run case — once status='cancelled' lands, no
    # further per-cell work mutates the parent row.
    db.execute(
        _text(
            """
            UPDATE evaluation_runs
               SET samples_evaluated = COALESCE(samples_evaluated, 0) + :n,
                   eval_metadata = (
                       jsonb_set(
                           jsonb_set(
                               COALESCE(eval_metadata::jsonb, '{}'::jsonb),
                               '{samples_passed}',
                               to_jsonb(COALESCE((eval_metadata->>'samples_passed')::int, 0) + :p)
                           ),
                           '{samples_failed}',
                           to_jsonb(COALESCE((eval_metadata->>'samples_failed')::int, 0) + :f)
                       )
                   )::json,
                   has_sample_results = true
             WHERE id = :evaluation_id
               AND status NOT IN ('completed', 'failed', 'cancelled')
            """
        ),
        {
            "n": samples_evaluated,
            "p": samples_passed,
            "f": samples_failed,
            "evaluation_id": evaluation_id,
        },
    )


#: Seconds before the first and the second retry of a cell whose judge calls
#: timed out: a minute for a passing overload, then five more for an endpoint
#: that needs longer to recover. Their count is the cell tasks' max_retries.
CELL_TIMEOUT_RETRY_COUNTDOWNS = (60, 300)
#: ``eval_metadata`` key counting a batch run's timeout retries for the UI:
#: ``cells`` retried at least once, ``pending`` waiting for or running a
#: retry, ``recovered`` graded by one, ``failed`` still timed out after the
#: last.
TIMEOUT_RETRIES_KEY = "timeout_retries"


def _bump_timeout_retries(
    db, evaluation_id: str, *, cells: int = 0, pending: int = 0,
    recovered: int = 0, failed: int = 0,
) -> None:
    """Add to the run's ``eval_metadata.timeout_retries`` counters in one
    atomic UPDATE (cells of one run retry concurrently). Like the other
    counters, a terminal run is left alone. Best-effort: the counters only
    inform the UI."""
    from sqlalchemy import text as _text

    try:
        db.execute(
            _text(
                """
                UPDATE evaluation_runs
                   SET eval_metadata = (
                     COALESCE(eval_metadata::jsonb, '{}'::jsonb)
                     || jsonb_build_object(
                          'timeout_retries',
                          jsonb_build_object(
                            'cells', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'cells')::int, 0) + :cells,
                            'pending', GREATEST(COALESCE((eval_metadata::jsonb->'timeout_retries'->>'pending')::int, 0) + :pending, 0),
                            'recovered', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'recovered')::int, 0) + :recovered,
                            'failed', COALESCE((eval_metadata::jsonb->'timeout_retries'->>'failed')::int, 0) + :failed
                          )
                        )
                   )::json
                 WHERE id = :evaluation_id
                   AND status NOT IN ('completed', 'failed', 'cancelled')
                """
            ),
            {
                "evaluation_id": evaluation_id,
                "cells": cells,
                "pending": pending,
                "recovered": recovered,
                "failed": failed,
            },
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "could not count a timeout retry of evaluation %s: %s", evaluation_id, exc
        )
        db.rollback()


def _retry_cell_after_timeout(task, evaluation_id: str, result: Any) -> Any:
    """Retry a batch cell whose judge calls ran out of time.

    The cell body returns the ``[judge_run_id, field_key]`` pairs whose rows
    record a timeout (``timed_out_pairs``). While retries are left, the cell
    is sent again after :data:`CELL_TIMEOUT_RETRY_COUNTDOWNS` and then calls
    only those judges; their new rows replace the error rows
    (``_bulk_upsert_task_evaluations``), the cell's other rows stand. The
    chord callback waits for the retried cell. Counted in
    :data:`TIMEOUT_RETRIES_KEY` so the run shows the retry while it is
    pending and how it ended."""
    if not isinstance(result, dict):
        return result
    retries = task.request.retries or 0
    is_retry = retries > 0
    status = result.get("status")
    pairs = result.get("timed_out_pairs") or []
    if not is_retry and not (pairs and status == "ok"):
        return result
    db = SessionLocal()
    try:
        if pairs and status == "ok" and retries < len(CELL_TIMEOUT_RETRY_COUNTDOWNS):
            if not is_retry:
                _bump_timeout_retries(db, evaluation_id, cells=1, pending=1)
            logger.info(
                "evaluation %s: %d judge call(s) of a cell timed out; retry %d in %d s",
                evaluation_id,
                len(pairs),
                retries + 1,
                CELL_TIMEOUT_RETRY_COUNTDOWNS[retries],
            )
            raise task.retry(
                countdown=CELL_TIMEOUT_RETRY_COUNTDOWNS[retries],
                kwargs={**(task.request.kwargs or {}), "retry_pairs": pairs},
            )
        if is_retry:
            if status == "skipped":
                # Paused or cancelled meanwhile: the retry did not run.
                _bump_timeout_retries(db, evaluation_id, pending=-1)
            elif status == "ok" and not pairs:
                _bump_timeout_retries(db, evaluation_id, pending=-1, recovered=1)
            else:
                _bump_timeout_retries(db, evaluation_id, pending=-1, failed=1)
        return result
    finally:
        db.close()


@app.task(
    name="tasks.evaluate_generation_cell",
    bind=True,
    max_retries=len(CELL_TIMEOUT_RETRY_COUNTDOWNS),
    acks_late=True,
    reject_on_worker_lost=True,
)
def evaluate_generation_cell(
    self,
    evaluation_id: str,
    task_id: str,
    generation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    label_config_version: Optional[str] = None,
    already_evaluated_field_keys: Optional[List[str]] = None,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
    execution_mode: str = "realtime",
    batch_round: int = 0,
) -> Dict[str, Any]:
    """Grade one model generation of a batch run (see the cell body,
    ``evaluation.cell_evaluator``). ``retry_pairs``: a timeout retry
    (:func:`_retry_cell_after_timeout`) or a batch round calls only these
    judges. ``execution_mode`` ``batch``: the cell's OpenAI and Anthropic
    judge calls go through the providers' Batch APIs (``provider_batches``);
    the sweep sends the cell again with ``batch_round`` + 1 once they have
    answered."""
    from evaluation.cell_evaluator import evaluate_generation_cell_impl
    import provider_batches

    def _grade():
        return evaluate_generation_cell_impl(self, evaluation_id, task_id, generation_id, project_id, configs_for_cell, judge_run_ids_by_config, default_judge_run_id, organization_id, triggered_by_user_id, label_config_version, already_evaluated_field_keys, regrade=regrade, retry_pairs=retry_pairs, batch_round=batch_round)

    if provider_batches.is_batch_mode(execution_mode):
        redispatch = {
            "task": "tasks.evaluate_generation_cell",
            "kwargs": {
                "evaluation_id": evaluation_id,
                "task_id": task_id,
                "generation_id": generation_id,
                "project_id": project_id,
                "configs_for_cell": configs_for_cell,
                "judge_run_ids_by_config": judge_run_ids_by_config,
                "default_judge_run_id": default_judge_run_id,
                "organization_id": organization_id,
                "triggered_by_user_id": triggered_by_user_id,
                "label_config_version": label_config_version,
                "already_evaluated_field_keys": already_evaluated_field_keys,
                "regrade": regrade,
                "retry_pairs": retry_pairs,
                "execution_mode": execution_mode,
                "batch_round": batch_round,
            },
        }
        try:
            with provider_batches.batch_scope(
                "evaluation", evaluation_id, f"gen:{generation_id}", redispatch
            ):
                result = _grade()
        except provider_batches.BatchPending:
            # A call outside the judges' deferral (the cell defers judge
            # by judge): the whole cell waits for the sweep.
            return {"status": "batch_pending", "evaluation_id": evaluation_id,
                    "generation_id": generation_id}
    else:
        result = _grade()
    return _retry_cell_after_timeout(self, evaluation_id, result)


@app.task(
    name="tasks.evaluate_annotation_cell",
    bind=True,
    max_retries=len(CELL_TIMEOUT_RETRY_COUNTDOWNS),
    acks_late=True,
    reject_on_worker_lost=True,
)
def evaluate_annotation_cell(
    self,
    evaluation_id: str,
    task_id: str,
    annotation_id: str,
    project_id: str,
    configs_for_cell: List[Dict[str, Any]],
    judge_run_ids_by_config: Dict[str, List[Dict[str, Any]]],
    default_judge_run_id: str,
    organization_id: Optional[str],
    triggered_by_user_id: str,
    already_evaluated_field_keys: Optional[List[str]] = None,
    regrade: bool = False,
    retry_pairs: Optional[List[List[str]]] = None,
) -> Dict[str, Any]:
    """Grade one submitted answer of a batch run (see the cell body,
    ``evaluation.cell_evaluator``). ``retry_pairs``: a timeout retry
    (:func:`_retry_cell_after_timeout`) calls only these judges."""
    from evaluation.cell_evaluator import evaluate_annotation_cell_impl
    result = evaluate_annotation_cell_impl(self, evaluation_id, task_id, annotation_id, project_id, configs_for_cell, judge_run_ids_by_config, default_judge_run_id, organization_id, triggered_by_user_id, already_evaluated_field_keys, regrade=regrade, retry_pairs=retry_pairs)
    return _retry_cell_after_timeout(self, evaluation_id, result)


def _settle_judge_runs_as_noop(db, evaluation_id: str):
    """Close this run's judge_runs for a legitimate no-op.

    A missing-only run with nothing left to grade still created its
    EvaluationJudgeRun children as ``running``, and the old short-circuit
    returned without touching them: a ``completed`` parent over ``running``
    children, forever.

    NOT ``_finalize_judge_runs_by_rows``. That derives status from row count,
    and on a no-op every child has zero rows (the rows belong to the earlier
    run that did the work), so it would mark them all failed and contradict a
    correct ``completed`` parent.
    """
    from datetime import datetime

    from models import EvaluationJudgeRun

    (
        db.query(EvaluationJudgeRun)
        .filter(
            EvaluationJudgeRun.evaluation_id == evaluation_id,
            EvaluationJudgeRun.status.notin_(("completed", "failed", "cancelled")),
        )
        .update(
            {
                "status": "completed",
                "samples_evaluated": 0,
                "completed_at": datetime.now(),
                "error_message": None,
            },
            synchronize_session=False,
        )
    )
    db.commit()


def _no_rows_reason(meta: Optional[Dict[str, Any]]) -> str:
    """Why a judge run ended with no rows, in the words the cells recorded.

    The concrete messages of the cells that failed or graded nothing
    (`failure_details`) come first; then the bucket counts of
    `failures_by_reason`. A run whose cells recorded nothing keeps the old
    sentence, now saying so."""
    meta = meta or {}
    details = [
        d.strip()
        for d in (meta.get("failure_details") or [])
        if isinstance(d, str) and d.strip()
    ]
    if details:
        return "no rows produced: " + "; ".join(details[:3])
    buckets = meta.get("failures_by_reason") or {}
    if isinstance(buckets, dict) and buckets:
        return "no rows produced; cells failed: " + ", ".join(
            f"{reason} x{count}" for reason, count in sorted(buckets.items())
        )
    return "no rows produced: no cell wrote a result or recorded a reason"


def _all_failed_message(child_runs) -> str:
    """The run-level message when every judge run failed: the first concrete
    reason of its judge runs, so the notification and the run page say more
    than "all judge_runs failed"."""
    reasons: List[str] = []
    for child in child_runs:
        reason = (child.error_message or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
    if not reasons:
        return "all judge_runs failed"
    return ("all judge_runs failed: " + "; ".join(reasons[:2]))[:1000]


def _settle_run_outcome(db, evaluation, any_child_completed: bool, child_runs) -> None:
    """Set a graded run's status from its settled judge runs
    (:func:`_finalize_judge_runs_by_rows`) and record how many of its rows
    are error rows (``eval_metadata.samples_errored``, the error badge on
    /runs).

    The run is completed when a judge run graded a row, else failed with
    the reason of its judge runs. Shared by the batch chord callback and
    the grading on submit, so a run whose rows are all error rows never
    shows as completed on either path.
    """
    from models import TaskEvaluation
    from sqlalchemy import or_

    evaluation.status = "completed" if any_child_completed else "failed"
    if not any_child_completed:
        evaluation.error_message = (
            "no judge_run produced any rows"
            if not child_runs
            else _all_failed_message(child_runs)
        )
    samples_errored = (
        db.query(TaskEvaluation)
        .filter(
            TaskEvaluation.evaluation_id == evaluation.id,
            or_(
                TaskEvaluation.error_type.isnot(None),
                TaskEvaluation.error_message.isnot(None),
            ),
        )
        .count()
    )
    evaluation.eval_metadata = {
        **(evaluation.eval_metadata or {}),
        "samples_errored": samples_errored,
    }


def _finalize_judge_runs_by_rows(db, evaluation_id: str):
    """Settle every EvaluationJudgeRun of a run from the rows it produced.

    Derives each judge_run's terminal status from its TaskEvaluation row
    count, never from its current status field — that field can be stale. A
    missing-only resume into the SAME EvaluationRun (the supported way to
    continue a cancelled run) reuses the cancelled attempt's judge_run,
    which the cancel left marked 'failed'. The resume then grades every
    cell under that very row. An early skip on status=='failed' would
    strand it as failed and flip the whole parent to 'failed' despite a
    complete, valid grade. Row count is authoritative: rows>0 means it
    graded; rows==0 means it produced nothing (covers the legitimate
    up-front "no AI service" failure, which never writes any rows). Error
    rows, which only record why a pair was not graded (an ``ungradeable``
    pair, a judge answer cut off at its budget, a failed call), do not
    count as grading: a judge run with nothing else ends failed with the
    first such row's reason, and a run whose judge runs all ended so is
    failed, not completed.

    Shared by the batch chord callback and the immediate single-sample
    path — the latter previously never revisited its 'running' judge_run
    rows at all, stranding every immediate grading's bookkeeping.

    Commits. Returns (any_completed, any_failed, child_runs).
    """
    from datetime import datetime as _dt

    from models import EvaluationJudgeRun, EvaluationRun, TaskEvaluation

    child_runs = db.query(EvaluationJudgeRun).filter(
        EvaluationJudgeRun.evaluation_id == evaluation_id
    ).all()
    run_meta = (
        db.query(EvaluationRun.eval_metadata)
        .filter(EvaluationRun.id == evaluation_id)
        .scalar()
    )
    any_child_failed = False
    any_child_completed = False
    for child in child_runs:
        child_rows = db.query(TaskEvaluation).filter(
            TaskEvaluation.judge_run_id == child.id
        ).count()
        # Error rows (a truncated or failed judge call, an ``ungradeable``
        # pair) record why a grading is missing; only a row without an
        # error graded anything.
        graded_rows = db.query(TaskEvaluation).filter(
            TaskEvaluation.judge_run_id == child.id,
            TaskEvaluation.error_type.is_(None),
            TaskEvaluation.error_message.is_(None),
        ).count()
        child.samples_evaluated = child_rows
        child.completed_at = _dt.now()
        if graded_rows > 0:
            child.status = "completed"
            child.error_message = None
            any_child_completed = True
        elif child_rows > 0:
            child.status = "failed"
            child.error_message = (
                db.query(TaskEvaluation.error_message)
                .filter(TaskEvaluation.judge_run_id == child.id)
                .order_by(TaskEvaluation.created_at, TaskEvaluation.id)
                .limit(1)
                .scalar()
            )
            any_child_failed = True
        else:
            child.status = "failed"
            child.error_message = child.error_message or _no_rows_reason(run_meta)
            any_child_failed = True
    db.commit()
    return any_child_completed, any_child_failed, child_runs


@app.task(
    name="tasks.finalize_evaluation_run",
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def finalize_evaluation_run(
    self,
    _sub_task_results: Any,
    evaluation_id: str,
    batch_replay_group: Optional[str] = None,
) -> Dict[str, Any]:
    """Chord callback — runs exactly once after every cell sub-task finishes.

    Aggregates per-judge_run statuses from `TaskEvaluation` row counts,
    recomputes the `metrics` dict (mean of per-cell primary values), sets
    the parent `EvaluationRun.status` (`completed` if any judge produced
    rows, `failed` otherwise), and fires the report-section update and
    user notification — both of which used to live at the end of the
    monolithic `run_evaluation`.

    Idempotent: re-entry on a terminal evaluation is a no-op (chord
    callbacks can be redelivered if the worker dies).

    The leading `_sub_task_results` positional is the Celery chord
    convention — header sub-task return values are passed as the first
    arg; we don't consume them (we read from DB).

    A run in execution_mode ``batch`` stays running while a judge call
    waits for its provider batch job or for the replay of its cell
    (``provider_batches.has_open_requests``): the sweep sends those cells
    as another chord into this callback, with ``batch_replay_group``
    naming the calls that chord's cells have read.
    """
    from datetime import datetime as _dt
    from sqlalchemy import text as _text

    db = SessionLocal()
    try:
        from models import EvaluationRun

        evaluation = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
        if not evaluation:
            logger.warning(f"finalize_evaluation_run: eval {evaluation_id} not found")
            return {"status": "skipped", "reason": "evaluation_not_found"}

        import provider_batches

        provider_batches.settle_replay_group(db, evaluation_id, batch_replay_group)

        if evaluation.status in ("completed", "failed", "cancelled"):
            if evaluation.status == "cancelled":
                _settle_batch_rows_of_ended_run(db, evaluation_id)
            logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} already terminal "
                f"({evaluation.status}); no-op"
            )
            return {"status": "noop", "reason": "already_terminal",
                    "evaluation_id": evaluation_id, "current_status": evaluation.status}

        # Paused is NOT terminal but must also no-op (issue #198): when an
        # operator pauses mid-run, the in-flight cells skip themselves and
        # the chord still drains into this callback. Marking the run
        # completed/failed here would silently end the pause. Leave the run
        # 'paused' with its partial task_evaluations; the resume endpoint
        # re-dispatches missing-only and THAT run's chord finalizes.
        if evaluation.status == "paused":
            logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} is paused; "
                "leaving partial results for resume"
            )
            return {"status": "noop", "reason": "paused",
                    "evaluation_id": evaluation_id, "current_status": "paused"}

        if provider_batches.has_open_requests(db, "evaluation", evaluation_id):
            logger.info(
                f"finalize_evaluation_run: eval {evaluation_id} waits for provider "
                "batch jobs; the sweep finalizes it once their cells are graded"
            )
            return {"status": "noop", "reason": "batch_pending",
                    "evaluation_id": evaluation_id, "current_status": evaluation.status}

        # Walk EvaluationJudgeRun children — row-derived statuses (see the
        # helper's docstring for the resume-into-cancelled-run rationale).
        any_child_completed, any_child_failed, child_runs = (
            _finalize_judge_runs_by_rows(db, evaluation_id)
        )

        # Recompute aggregate metrics from TaskEvaluation rows. Replaces the
        # orchestrator's per-iteration `aggregate_metrics` accumulator; one
        # SQL pass instead of in-memory state-sharing between sub-tasks. The
        # rule is shared with the Notenschlüssel recompute, which rewrites
        # rows after the fact and has to refresh this aggregate the same way.
        from run_metrics_aggregate import aggregate_run_metrics

        rows = db.execute(
            _text(
                """
                SELECT field_name, metrics
                FROM task_evaluations
                WHERE evaluation_id = :eid
                """
            ),
            {"eid": evaluation_id},
        ).all()
        final_metrics = aggregate_run_metrics(rows)

        # Re-read parent counter (incrementally bumped by sub-tasks).
        db.refresh(evaluation)
        samples_evaluated_total = int(evaluation.samples_evaluated or 0)
        meta = evaluation.eval_metadata or {}
        samples_passed_total = int(meta.get("samples_passed", 0) or 0)
        samples_failed_total = int(meta.get("samples_failed", 0) or 0)

        _settle_run_outcome(db, evaluation, any_child_completed, child_runs)
        # samples_failed is the sub-tasks' running counter, an error row
        # included, and later regrades bump it by deltas on that basis, so it
        # stays as it is. An error row holds no grade: the failed grades
        # (samples_failed_graded) and the pass rate leave it out.
        samples_errored_total = int(
            (evaluation.eval_metadata or {}).get("samples_errored", 0) or 0
        )
        samples_failed_graded = max(0, samples_failed_total - samples_errored_total)
        samples_graded_total = samples_passed_total + samples_failed_graded
        evaluation.completed_at = _dt.now()
        evaluation.metrics = final_metrics
        evaluation.has_sample_results = True

        # judges_by_config summary — see ex-`tasks.py:3914-3934`.
        child_status_by_id = {c.id: c for c in child_runs}
        judge_models_summary: Dict[str, List[Dict[str, Any]]] = {}
        for cid, entries in (meta.get("judge_run_ids_by_config") or {}).items():
            judge_models_summary[cid] = [
                {
                    "judge_model_id": e["judge_model_id"],
                    "run_index": e["run_index"],
                    "judge_run_id": e["judge_run_id"],
                    "status": (
                        child_status_by_id[e["judge_run_id"]].status
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                    "samples_evaluated": (
                        child_status_by_id[e["judge_run_id"]].samples_evaluated
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                    "error_message": (
                        child_status_by_id[e["judge_run_id"]].error_message
                        if e["judge_run_id"] in child_status_by_id
                        else None
                    ),
                }
                for e in entries
            ]

        evaluation.eval_metadata = {
            **(evaluation.eval_metadata or {}),
            "samples_passed": samples_passed_total,
            "samples_failed": samples_failed_total,
            "samples_failed_graded": samples_failed_graded,
            "pass_rate": (
                samples_passed_total / samples_graded_total
                if samples_graded_total > 0 else 0
            ),
            "any_judge_failed": any_child_failed,
            **({"judges_by_config": judge_models_summary} if judge_models_summary else {}),
        }
        # Label the run with the models its rows graded: dispatch only knows
        # the models in scope, so a run over several requested models of
        # which one had work left stayed "unknown".
        from evaluation_run_models import label_run_from_rows
        label_run_from_rows(db, evaluation)
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(evaluation, "eval_metadata")
        _settle_batch_rows(db, evaluation)
        db.commit()

        # Event-driven recompute removed: leaderboards refresh on a fixed
        # 12:00 + 00:00 CEST schedule (see app.conf.beat_schedule above).
        # Users see a static "updated twice daily" hint on the page so the
        # contract is explicit. Reintroduce a send_task here if a future
        # surface needs sub-12h freshness — but coalesce via the Redis lock
        # the recompute task already takes.

        # Report section update — lifted from ex-`tasks.py:3956-3958`.
        # report_service lives in /shared so both API and workers import it
        # via top-level name. The previous code hacked services/api/ onto
        # sys.path from the worker container at runtime, but the worker
        # image has no api/ sibling, so the import always failed and the
        # report's evaluation section silently never auto-refreshed.
        try:
            from report_service import update_report_evaluation_section

            update_report_evaluation_section(db, evaluation.project_id)
            logger.info(f"✅ Updated report evaluation section for project {evaluation.project_id}")
        except Exception as e:
            logger.error(f"Failed to update report evaluation section: {e}")

        # Notification — lifted from ex-`tasks.py:3970-3995`.
        try:
            triggered_by = (
                evaluation.eval_metadata.get("triggered_by")
                if evaluation.eval_metadata
                else None
            )
            if evaluation.status == "failed":
                # A failed run used to go out as EVALUATION_COMPLETED titled
                # "Evaluation Failed" (green icon, success toast).
                _notify_evaluation_failed(db, evaluation)
            elif triggered_by:
                from project_models import Project

                project = (
                    db.query(Project).filter(Project.id == evaluation.project_id).first()
                )
                NotificationService.create_notification(
                    db=db,
                    user_ids=[triggered_by],
                    notification_type=NotificationType.EVALUATION_COMPLETED,
                    title="Evaluation Completed",
                    message=(
                        f"Evaluation completed: {samples_evaluated_total} samples evaluated, "
                        f"pass rate {samples_passed_total/samples_graded_total:.1%}"
                        + (
                            f", {samples_errored_total} not graded (error)"
                            if samples_errored_total
                            else ""
                        )
                        if evaluation.status == "completed" and samples_graded_total > 0
                        else f"Evaluation {evaluation.status}"
                    ),
                    data={
                        "project_id": evaluation.project_id,
                        "evaluation_id": evaluation_id,
                        "samples_evaluated": samples_evaluated_total,
                        "samples_errored": samples_errored_total,
                        "pass_rate": (
                            samples_passed_total / samples_graded_total
                            if samples_graded_total > 0 else 0
                        ),
                        # For the localized text (notification_texts):
                        # the pass rate as a whole percent, only when
                        # something was graded.
                        "project_title": (
                            project.title if project else str(evaluation.project_id)
                        ),
                        **(
                            {
                                "pass_rate_percent": str(
                                    round(100 * samples_passed_total / samples_graded_total)
                                )
                            }
                            if evaluation.status == "completed" and samples_graded_total > 0
                            else {}
                        ),
                    },
                )
        except Exception as notif_err:
            logger.error(f"Failed to create completion notification: {notif_err}")

        if evaluation.status == "completed":
            _notify_batch_grading_received(db, evaluation)

        logger.info(
            f"✅ finalize_evaluation_run: eval {evaluation_id} → {evaluation.status} "
            f"({samples_evaluated_total} samples, {samples_errored_total} errored, "
            f"{samples_passed_total/samples_graded_total:.2%} pass rate)"
            if samples_graded_total > 0
            else f"✅ finalize_evaluation_run: eval {evaluation_id} → {evaluation.status} (0 samples)"
        )

        return {
            "status": "success",
            "evaluation_id": evaluation_id,
            "final_status": evaluation.status,
            "samples_evaluated": samples_evaluated_total,
            "samples_passed": samples_passed_total,
            "samples_failed": samples_failed_total,
            "metrics": final_metrics,
        }
    except Exception as e:
        logger.error(f"finalize_evaluation_run failed for {evaluation_id}: {e}", exc_info=True)
        # Last-ditch: mark eval failed so it doesn't sit in 'running' forever.
        try:
            db.rollback()
            from models import EvaluationRun
            ev = db.query(EvaluationRun).filter(EvaluationRun.id == evaluation_id).first()
            if ev and ev.status not in ("completed", "failed", "cancelled"):
                from datetime import datetime as _dt2
                ev.status = "failed"
                ev.error_message = f"finalize_evaluation_run crashed: {str(e)[:500]}"
                ev.completed_at = _dt2.now()
                db.commit()
                _notify_evaluation_failed(db, ev)
        except Exception:
            pass
        _settle_batch_rows_of_ended_run(db, evaluation_id)
        return {"status": "error", "evaluation_id": evaluation_id, "error": str(e)}
    finally:
        db.close()


@app.task(name="tasks.recompute_aggregates", bind=True)
def recompute_aggregates(self):
    """Refresh the precomputed leaderboard + project-summary tables.

    Runs hourly via beat (see `app.conf.beat_schedule`) and can be triggered
    ad-hoc. Coalesces concurrent runs with a Redis lock so a burst of triggers
    collapses to a single execution.

    The heavy SQL lives in `services/shared/aggregate_summaries.py`; this is
    the Celery entry point. The leaderboard part aggregates in Postgres and
    only pulls per-(model, metric) summary rows, so worker memory does not
    grow with the task_evaluations table. Before 2026-09-17 it pulled every
    metric value into Python: at 390k task_evaluations a run took ~460 s and
    got the 1 GiB aux worker OOM-killed.
    """
    # aggregate_summaries lives in /shared (moved 2026-05-20 — see module
    # docstring). Worker has /shared on sys.path via the early bootstrap
    # block in this file; before the move this import resolved to a
    # nonexistent `services/` package and the task silently ModuleNotFound'd
    # on every beat, leaving project_summaries empty in every environment.
    from datetime import datetime as _dt

    from aggregate_summaries import (
        recompute_llm_leaderboard_scores,
        recompute_project_summaries,
    )

    lock_key = "lock:recompute_aggregates"
    lock_ttl_seconds = 600  # 10 min — generous ceiling on a normal run

    try:
        rc = redis.from_url(app.conf.broker_url)
    except Exception as exc:
        logger.warning(
            "recompute_aggregates: redis unavailable for coalescing lock (%s); "
            "proceeding without dedup",
            exc,
        )
        rc = None

    have_lock = False
    if rc is not None:
        # SET NX EX -- only this caller proceeds if no other run is in flight.
        have_lock = bool(rc.set(lock_key, "1", nx=True, ex=lock_ttl_seconds))
        if not have_lock:
            logger.info("recompute_aggregates: another run holds the lock; skipping")
            return {"status": "skipped", "reason": "another_run_in_progress"}

    db = SessionLocal()
    try:
        started = _dt.now()
        ps_upserts = recompute_project_summaries(db)
        lls_upserts = recompute_llm_leaderboard_scores(db)
        elapsed = (_dt.now() - started).total_seconds()
        logger.info(
            "recompute_aggregates: project_summaries=%d llm_leaderboard_scores=%d elapsed=%.1fs",
            ps_upserts,
            lls_upserts,
            elapsed,
        )
        return {
            "status": "success",
            "project_summaries_upserted": ps_upserts,
            "llm_leaderboard_scores_upserted": lls_upserts,
            "elapsed_seconds": elapsed,
        }
    except Exception as exc:
        logger.error("recompute_aggregates failed: %s", exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()
        if rc is not None and have_lock:
            try:
                rc.delete(lock_key)
            except Exception:
                pass


#: Rows per DELETE statement of the usage retention task.
API_USAGE_CLEANUP_BATCH = 10000


def _api_usage_retention_days() -> int:
    try:
        days = int(os.getenv("API_USAGE_RETENTION_DAYS", "400"))
    except ValueError:
        days = 400
    return max(days, 1)


def build_delete_api_usage_batch(cutoff, batch_size: int):
    """One bounded DELETE of usage events older than ``cutoff`` (oldest
    ids first, so a long backlog is worked off in short transactions)."""
    from sqlalchemy import delete, select

    from models import ApiKeyUsageEvent

    victims = (
        select(ApiKeyUsageEvent.id)
        .where(ApiKeyUsageEvent.created_at < cutoff)
        .order_by(ApiKeyUsageEvent.id)
        .limit(batch_size)
        .scalar_subquery()
    )
    return delete(ApiKeyUsageEvent).where(ApiKeyUsageEvent.id.in_(victims))


@app.task(name="tasks.cleanup_api_key_usage_events", bind=True)
def cleanup_api_key_usage_events(self, retention_days: Optional[int] = None):
    """Daily retention for ``api_key_usage_events`` (access-key request log).

    Deletes rows older than ``API_USAGE_RETENTION_DAYS`` (default 400) in
    batches of ``API_USAGE_CLEANUP_BATCH``, committing after each batch.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    days = retention_days or _api_usage_retention_days()
    cutoff = _dt.now(timezone.utc) - timedelta(days=days)
    db = SessionLocal()
    deleted = 0
    try:
        while True:
            result = db.execute(build_delete_api_usage_batch(cutoff, API_USAGE_CLEANUP_BATCH))
            db.commit()
            count = result.rowcount or 0
            deleted += count
            if count < API_USAGE_CLEANUP_BATCH:
                break
        logger.info(
            "cleanup_api_key_usage_events: deleted %d row(s) older than %s", deleted, cutoff
        )
        return {"deleted": deleted, "cutoff": cutoff.isoformat(), "retention_days": days}
    except Exception as e:
        db.rollback()
        logger.error(f"cleanup_api_key_usage_events failed: {e}")
        raise
    finally:
        db.close()


#: Rows per DELETE statement of the session token retention task.
REFRESH_TOKEN_CLEANUP_BATCH = 10000
#: An expired refresh token is kept this long, then deleted with the browser
#: and client address it recorded. A rotated token is only needed to spot its
#: reuse while it could still be presented, i.e. until it expires.
REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS = 1


def build_delete_refresh_token_batch(cutoff, batch_size: int):
    """One bounded DELETE of refresh tokens that expired before ``cutoff``."""
    from sqlalchemy import delete, select

    from models import RefreshToken

    victims = (
        select(RefreshToken.id)
        .where(RefreshToken.expires_at < cutoff)
        .order_by(RefreshToken.expires_at)
        .limit(batch_size)
        .scalar_subquery()
    )
    return delete(RefreshToken).where(RefreshToken.id.in_(victims))


@app.task(name="tasks.cleanup_expired_refresh_tokens", bind=True)
def cleanup_expired_refresh_tokens(self):
    """Daily retention for ``refresh_tokens`` (sign-in sessions).

    Each row records the browser and the client address of a session. An
    expired one can no longer sign anybody in, so it is deleted a day after
    its expiry (``REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS``), in batches of
    ``REFRESH_TOKEN_CLEANUP_BATCH``, committing after each batch. Before this
    task existed nothing deleted them.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    cutoff = _dt.now(timezone.utc) - timedelta(days=REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS)
    db = SessionLocal()
    deleted = 0
    try:
        while True:
            result = db.execute(
                build_delete_refresh_token_batch(cutoff, REFRESH_TOKEN_CLEANUP_BATCH)
            )
            db.commit()
            count = result.rowcount or 0
            deleted += count
            if count < REFRESH_TOKEN_CLEANUP_BATCH:
                break
        logger.info(
            "cleanup_expired_refresh_tokens: deleted %d token(s) expired before %s",
            deleted,
            cutoff,
        )
        return {"deleted": deleted, "cutoff": cutoff.isoformat()}
    except Exception as e:
        db.rollback()
        logger.error(f"cleanup_expired_refresh_tokens failed: {e}")
        raise
    finally:
        db.close()


@app.task(name="tasks.reap_orphaned_evaluation_runs", bind=True)
def reap_orphaned_evaluation_runs(self) -> Dict[str, Any]:
    """Fail batch runs whose orchestrator was killed before it dispatched.

    A killed ``run_evaluation`` (OOM kill, hard time limit) runs no handler
    and is not redelivered, so its run stayed ``running`` forever
    (shared/orphaned_evaluation_runs.py). Each run this fails is settled
    like a run whose finalize crashed: its judge runs from their rows, its
    batch rows, and a failure notification.
    """
    from orphaned_evaluation_runs import reap

    db = SessionLocal()
    try:
        runs = reap(db)
        for run in runs:
            try:
                _finalize_judge_runs_by_rows(db, run.id)
            except Exception:
                db.rollback()
                logger.exception(f"judge runs of orphaned run {run.id} not settled")
            _settle_batch_rows_of_ended_run(db, run.id)
            _notify_evaluation_failed(db, run)
        return {"failed": [run.id for run in runs]}
    finally:
        db.close()


def _send_batch_replays(run_kind: str, run_id: str, items: List[Dict[str, Any]], group: str) -> None:
    """Send the cells or trials whose provider batch calls have all ended
    again (``provider_batches.redispatch_ended``): an evaluation run's cells
    as one chord into ``finalize_evaluation_run`` (which settles
    ``group``), a generation's trials one by one."""
    if run_kind == "evaluation":
        from celery import chord

        header = [app.signature(item["task"], kwargs=item.get("kwargs") or {}) for item in items]
        chord(header)(
            finalize_evaluation_run.signature(
                kwargs={"evaluation_id": run_id, "batch_replay_group": group}
            )
        )
        return
    for item in items:
        app.send_task(item["task"], args=item.get("args") or [], kwargs=item.get("kwargs") or {})


@app.task(name="tasks.sweep_provider_batches", bind=True)
def sweep_provider_batches(self) -> Dict[str, Any]:
    """Beat sweep of the batch execution mode (``provider_batches.sweep``):
    read the provider batch jobs that ended, send their cells and trials
    again, submit the calls that wait, drop old rows."""
    import provider_batches

    db = SessionLocal()
    try:
        return provider_batches.sweep(db, _send_batch_replays)
    finally:
        db.close()


@app.task(name="tasks.sweep_missing_immediate_evals", bind=True)
def sweep_missing_immediate_evals(self, min_age_minutes: int = 15):
    """Hourly server-side backstop for the client-fired KI-Votum.

    Immediate evaluation is normally produced on submit (the on_annotation_created
    hook, the strict-timer auto-submit worker, or the client POST). This sweep is
    the last safety net: it scans every immediate-eval project and re-dispatches a
    grade for any annotation that still has none (lost client POST, worker crash,
    etc.). Idempotent — ``ensure_immediate_evaluation`` skips annotations that
    already carry a grade or an in-flight run. ``min_age_minutes`` skips very
    recent submits (via the scan cutoff) so an in-flight client eval isn't raced.

    A grading the billing policy refuses keeps its one blocked run (the check
    only refreshes it) and is dispatched on the first sweep after the block
    is lifted; ``blocked`` counts those annotations.

    ``scan_ungraded`` leaves out annotations with nothing to grade (empty
    answer, no graded field), so they are never dispatched. An annotation
    whose earlier sweep runs all ended without a grade (a judge outage) is
    retried up to ``SWEEP_MAX_ATTEMPTS`` times; ``capped`` counts the ones
    past that. A manual retrigger is not affected by the cap.

    An annotation whose newest grading failed only because no API key
    resolved for its judges is not retried (``key_missing`` counts them):
    retrying cannot succeed until someone adds a key, and the project owner
    was notified when the grading failed.

    An annotation whose last grading timed out is retried on the slow lane
    (``immediate_eval_dispatch.grading_lane``), with the judge's own time
    limits, a partly graded one only for the configs still without a grade;
    once ``SLOW_LANE_MAX_TIMEOUTS`` gradings on the slow lane timed out, it
    is left alone (``timed_out`` counts those).

    First it fails the gradings whose worker was lost
    (``immediate_eval_dispatch.reap_lost_immediate_runs``, ``lost`` counts
    them), so their answers are graded again in the same pass.
    """
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    from immediate_eval_dispatch import (
        OUTCOME_BLOCKED,
        OUTCOME_DISPATCHED,
        SLOW_LANE_MAX_TIMEOUTS,
        SWEEP_MAX_ATTEMPTS,
        SWEEP_TRIGGER,
        ensure_immediate_evaluation_outcome,
        judge_key_missing_annotations,
        reap_lost_immediate_runs,
        scan_ungraded,
        slow_lane_timeout_counts,
        sweep_attempt_counts,
    )
    from project_models import Project

    db = SessionLocal()
    cutoff = _dt.now(timezone.utc) - timedelta(minutes=min_age_minutes)
    scanned_projects = dispatched = blocked = capped = key_missing = timed_out = 0
    try:
        lost_runs = reap_lost_immediate_runs(db)
        for run_id in lost_runs:
            try:
                _finalize_judge_runs_by_rows(db, run_id)
            except Exception:
                db.rollback()
                logger.exception(f"judge runs of lost immediate run {run_id} not settled")
            _run_grading_finalize_hook(run_id, False)
        projects = (
            db.query(Project)
            .filter(
                Project.immediate_evaluation_enabled == True,  # noqa: E712
                Project.deleted_at.is_(None),
            )
            .all()
        )
        for project in projects:
            candidates, _partials = scan_ungraded(db, project, cutoff=cutoff)
            if not candidates:
                continue
            scanned_projects += 1
            attempts = sweep_attempt_counts(db, project.id)
            candidate_ids = [a.id for a, _t in candidates]
            no_key = judge_key_missing_annotations(db, project.id, candidate_ids)
            slow_timeouts = slow_lane_timeout_counts(
                db, project.id, [a for a, _t in candidates]
            )
            for annotation, task in candidates:
                if str(annotation.id) in no_key:
                    key_missing += 1
                    continue
                if slow_timeouts.get(str(annotation.id), 0) >= SLOW_LANE_MAX_TIMEOUTS:
                    timed_out += 1
                    continue
                if attempts.get(str(annotation.id), 0) >= SWEEP_MAX_ATTEMPTS:
                    capped += 1
                    continue
                try:
                    # cutoff already applied in scan_ungraded → no min-age here.
                    outcome = ensure_immediate_evaluation_outcome(
                        db, project, task, annotation,
                        trigger=SWEEP_TRIGGER,
                    )
                    if outcome.status == OUTCOME_DISPATCHED:
                        dispatched += 1
                    elif outcome.status == OUTCOME_BLOCKED:
                        blocked += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "sweep_missing_immediate_evals: annotation %s failed: %s",
                        annotation.id, exc,
                    )
                    db.rollback()
        logger.info(
            "sweep_missing_immediate_evals: projects_with_gaps=%d dispatched=%d "
            "blocked=%d capped=%d key_missing=%d timed_out=%d lost=%d",
            scanned_projects, dispatched, blocked, capped, key_missing, timed_out,
            len(lost_runs),
        )
        return {
            "status": "success",
            "projects_with_gaps": scanned_projects,
            "dispatched": dispatched,
            "blocked": blocked,
            "capped": capped,
            "key_missing": key_missing,
            "timed_out": timed_out,
            "lost": len(lost_runs),
        }
    except Exception as exc:
        logger.error("sweep_missing_immediate_evals failed: %s", exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


@app.task(name="tasks.dispatch_waiting_gradings", bind=True)
def dispatch_waiting_gradings(self, task_id: str):
    """Grade the answers of a task that waited for its Bewertungsbogen.

    Queued by ``immediate_eval_dispatch.queue_waiting_gradings`` once a sheet
    of the task became usable (the extended edition does it when a sheet is
    confirmed). The hourly sweep stays the backstop if this never runs.
    """
    from immediate_eval_dispatch import dispatch_waiting_gradings as _dispatch_waiting

    db = SessionLocal()
    try:
        return {"status": "success", **_dispatch_waiting(db, task_id)}
    except Exception as exc:
        logger.error("dispatch_waiting_gradings(%s) failed: %s", task_id, exc, exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


@app.task(name="tasks.update_report_annotations_async", bind=True)
def update_report_annotations_async(self, project_id: str):
    """Refresh a project's report annotation section off the request thread.

    The API dispatches this on every POST /annotations. Without coalescing,
    a 20-annotator burst yields 20 identical-shape COUNT + GROUP BY recomputes
    — wasteful and queue-saturating. We use the leader/follower pattern:

    * Leader: SETNX a per-project Redis lock; if we get it, run the compute.
    * Follower: if we can't get the lock, set a `pending` flag and return.
    * Tail check: the leader inspects the `pending` flag on its way out;
      if set, re-enqueue itself once so the most recent submit is reflected.

    Result: at most one in-flight recompute per project, with a guaranteed
    final run that observes the latest submitted state. Bounded queue
    pressure regardless of submit rate.
    """
    from report_service import update_report_annotations_section

    lock_key = f"lock:report_annotations:{project_id}"
    pending_key = f"pending:report_annotations:{project_id}"
    lock_ttl_seconds = 60  # generous ceiling on a single-project recompute

    try:
        rc = redis.from_url(app.conf.broker_url)
    except Exception as exc:
        logger.warning(
            "update_report_annotations_async: redis unavailable (%s); "
            "proceeding without coalescing",
            exc,
        )
        rc = None

    have_lock = False
    if rc is not None:
        have_lock = bool(rc.set(lock_key, "1", nx=True, ex=lock_ttl_seconds))
        if not have_lock:
            # Another task holds the lock for this project. Record that a
            # newer event arrived so the holder re-runs on its way out.
            try:
                rc.set(pending_key, "1", ex=lock_ttl_seconds * 2)
            except Exception:
                pass
            return {"status": "skipped", "project_id": project_id}

    db = SessionLocal()
    try:
        update_report_annotations_section(db, project_id)
        result: dict = {"status": "ok", "project_id": project_id}
    except Exception as exc:
        logger.error("update_report_annotations_async failed: %s", exc)
        result = {"status": "error", "project_id": project_id, "error": str(exc)}
    finally:
        db.close()

    if rc is not None and have_lock:
        try:
            # Tail check: did a follower mark this project dirty while we ran?
            # If so, fire one more pass so the latest submit is reflected.
            had_pending = bool(rc.delete(pending_key))
        except Exception:
            had_pending = False
        try:
            rc.delete(lock_key)
        except Exception:
            pass
        if had_pending:
            try:
                app.send_task(
                    "tasks.update_report_annotations_async",
                    args=[project_id],
                )
            except Exception as exc:
                logger.warning(
                    "update_report_annotations_async: re-enqueue failed: %s", exc
                )

    return result


# ─────────────────────────────────────────────────────────────────────────────
# Async project export → object storage (issue #158)
#
# The synchronous GET /export streamed the whole project through the API
# request thread; on the Benchathon project (~400MB of JSON) that OOMKilled
# the benger-api pod (exit 137, both replicas). This task moves the bulk data
# plane off the request path: it streams the same export generator
# chunk-by-chunk into object storage as a multipart upload, so worker peak RAM
# is bounded by one ~8MB part plus one generator batch regardless of project
# size. The client later downloads via a presigned URL (see the
# /exports/{job_id}/download endpoint), bypassing the API and the browser-RAM
# Blob entirely.
# ─────────────────────────────────────────────────────────────────────────────

@app.task(
    name="tasks.export_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def export_project(self, job_id: str, method_answer: Any = None) -> Dict[str, Any]:
    try:
        return export_project_impl(self, job_id, method_answer=method_answer)
    except Exception as exc:
        # The body handles its own failures; this catches what raises before
        # its try (a lazy import, the session), which would leave the job
        # pending for good and its poller spinning (rubric e2e D01).
        return _fail_escaped_job_impl("export", job_id, exc)


@app.task(
    name="tasks.import_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def import_project(
    self,
    job_id: str,
    model_id_map: Optional[Dict[str, str]] = None,
    mode: Optional[str] = None,
    dry_run: bool = False,
    reimport: bool = False,
) -> Dict[str, Any]:
    try:
        return import_project_impl(
            self,
            job_id,
            model_id_map=model_id_map,
            mode=mode,
            dry_run=dry_run,
            reimport=reimport,
        )
    except Exception as exc:
        # See export_project: a failure before the body's own try (such as an
        # ImportError of a stale worker) still marks the job failed.
        return _fail_escaped_job_impl("import", job_id, exc)


def _fail_import_job(db, job_id: str, message: str) -> Optional[bool]:
    return _fail_import_job_impl(db, job_id, message)


# Creation-wizard drafts nobody changed for 30 days (wizard_drafts.
# WIZARD_DRAFT_RETENTION) are discarded like the wizard's "Discard draft":
# deleted_at is stamped and the batched purge below is queued. Discarded
# drafts whose purge never finished get it queued again. Daily, via beat.
@app.task(name="tasks.purge_stale_wizard_drafts", bind=True)
def purge_stale_wizard_drafts(self) -> Dict[str, Any]:
    from wizard_drafts import purge_stale_wizard_drafts as sweep

    db = SessionLocal()
    try:
        result = sweep(
            db, lambda job_id: app.send_task("tasks.purge_project", args=[job_id])
        )
        logger.info(
            "purge_stale_wizard_drafts: %d discarded, %d purge(s) queued",
            len(result["stamped"]),
            len(result["purge_queued"]),
        )
        return result
    except Exception:
        db.rollback()
        logger.exception("purge_stale_wizard_drafts failed")
        raise
    finally:
        db.close()


# Irreversible purge of a soft-deleted project (superadmin action). A large
# project needs minutes (the task_evaluations TOAST dominates), which the API's
# 15 s statement timeout never allowed, so the API queues this job and the
# shared runner deletes in short batches, recording progress on the job row.
@app.task(
    name="tasks.purge_project",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def purge_project(self, job_id: str) -> Dict[str, Any]:
    from project_purge import run_project_purge_job

    db = SessionLocal()
    try:
        result = run_project_purge_job(db, job_id)
    finally:
        db.close()
    # The texts only the purged rows referenced go with them.
    try:
        app.send_task("tasks.sweep_orphan_content_blobs")
    except Exception:
        logger.warning("purge_project %s: could not queue the content blob sweep", job_id)
    return result


# The texts rows written before migration 210 still hold inline move into
# content_blobs (content_blobs.move_inline_texts): every ten minutes via beat,
# a no-op once the partial indexes of those rows are empty. A run stops after
# its budget and the next one goes on; two runs at once only split the rows
# (each batch skips the rows another holds).
MOVE_INLINE_TEXTS_BUDGET_SECONDS = 300


@app.task(name="tasks.move_inline_content_texts", bind=True)
def move_inline_content_texts(self) -> Dict[str, Any]:
    import content_blobs

    db = SessionLocal()
    try:
        moved = content_blobs.move_inline_texts(db, budget_seconds=MOVE_INLINE_TEXTS_BUDGET_SECONDS)
    except Exception:
        db.rollback()
        logger.exception("move_inline_content_texts failed")
        raise
    finally:
        db.close()
    if any(moved.values()):
        logger.info("move_inline_content_texts: moved %s", moved)
    return {"moved": moved}


# Stored texts no row references any more (content_blobs.sweep_orphans):
# daily via beat, and after every project purge.
@app.task(name="tasks.sweep_orphan_content_blobs", bind=True)
def sweep_orphan_content_blobs(self) -> Dict[str, Any]:
    import content_blobs

    db = SessionLocal()
    try:
        deleted = content_blobs.sweep_orphans(db)
    except Exception:
        db.rollback()
        logger.exception("sweep_orphan_content_blobs failed")
        raise
    finally:
        db.close()
    if deleted:
        logger.info("sweep_orphan_content_blobs: deleted %d unreferenced text(s)", deleted)
    return {"deleted": deleted}


# One analysis run of a variant experiment (services/shared/analysis): the
# frame of the run's spec over the project's generations, every estimand,
# the estimates. Minutes and CPU-bound, so its own `analysis` queue. The body
# is idempotent for a redelivered message (a finished run is left alone, a
# run a dead worker left `running` is recomputed), and the numeric stack is
# imported inside it, so `import tasks` stays light.
@app.task(
    name="tasks.run_analysis",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def run_analysis(self, run_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.service import run_analysis_impl

        return run_analysis_impl(run_id, session_factory=SessionLocal)
    except Exception as exc:
        from analysis_jobs.service import fail_escaped_run

        return fail_escaped_run(run_id, exc, session_factory=SessionLocal)


# The frame hash of an analysis spec without the analysis
# (analysis_jobs.frame_hash): the same frame read as tasks.run_analysis, only
# its content hash is kept. Same queue and idempotence as the run.
@app.task(
    name="tasks.hash_analysis_frame",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def hash_analysis_frame(self, check_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.frame_hash import hash_frame_impl

        return hash_frame_impl(check_id, session_factory=SessionLocal)
    except Exception as exc:
        from analysis_jobs.frame_hash import fail_escaped_hash

        return fail_escaped_hash(check_id, exc, session_factory=SessionLocal)


# A code validation (analysis_jobs.coding): the automatic codes of a coding
# project's tasks against its human codes. Idempotent like run_analysis.
@app.task(
    name="tasks.run_code_validation",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def run_code_validation(self, validation_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.coding import run_code_validation_impl

        return run_code_validation_impl(validation_id, session_factory=SessionLocal)
    except Exception as exc:
        from analysis_jobs.coding import fail_escaped_validation

        return fail_escaped_validation(validation_id, exc, session_factory=SessionLocal)


# In-app problem reports (services/shared/bug_reports.py): one attempt to
# create the report's issue. Transient errors (network, 5xx, rate limits)
# retry with back-off up to MAX_DELIVERY_RETRIES times; the report records
# the issue URL or the last error. Without a configured target the report is
# only kept (status ``stored``).
@app.task(
    name="tasks.deliver_bug_report",
    bind=True,
    acks_late=True,
    max_retries=None,
)
def deliver_bug_report(self, report_id: str) -> Dict[str, Any]:
    import bug_reports

    retries = self.request.retries or 0
    db = SessionLocal()
    try:
        outcome = bug_reports.deliver_report(
            db, report_id, final=retries >= bug_reports.MAX_DELIVERY_RETRIES
        )
    except Exception:
        db.rollback()
        logger.exception("deliver_bug_report %s failed", report_id)
        raise
    finally:
        db.close()
    if outcome.retry:
        raise self.retry(countdown=bug_reports.retry_countdown(retries))
    return {"report_id": report_id, "status": outcome.state, "error": outcome.error}


# Pending problem reports untouched for an hour (their first send was lost)
# are queued again. Hourly, via beat.
@app.task(name="tasks.sweep_pending_bug_reports", bind=True)
def sweep_pending_bug_reports(self) -> Dict[str, Any]:
    import bug_reports

    db = SessionLocal()
    try:
        queued = bug_reports.requeue_stale(
            db, lambda report_id: app.send_task("tasks.deliver_bug_report", args=[report_id])
        )
    finally:
        db.close()
    if queued:
        logger.info("sweep_pending_bug_reports: %d delivery(ies) queued again", len(queued))
    return {"queued": queued}


# ─────────────────────────────────────────────────────────────────────────────
# Extracted implementations (structural decomposition of this module).
#
# These submodules `import tasks` and reach back into this module's globals
# (SessionLocal, logger, monkeypatched helpers, …) at call time, so the
# decorated wrappers above stay the public Celery surface while the bodies
# live in cohesive submodules. Imported at the bottom — after `app`,
# `SessionLocal`, and every helper the bodies reference is defined — so the
# circular `import tasks` inside each submodule resolves against a fully
# initialized module object. Top-level package names (`generation`,
# `evaluation`, `project`) resolve because `services/workers/` is on sys.path.
# ─────────────────────────────────────────────────────────────────────────────
from generation.llm_generation_service import (  # noqa: E402
    generate_llm_responses_impl,
    generate_response_impl,
)
from evaluation.orchestration import _run_immediate_config_job_impl  # noqa: E402
from evaluation.judge_evaluator import _evaluate_llm_judge_single_impl  # noqa: E402
from project.export_import_service import (  # noqa: E402
    export_project_impl,
    import_project_impl,
    _fail_escaped_job_impl,
    _fail_import_job_impl,
)
