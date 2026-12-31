"""Celery entry point of the worker (``celery -A tasks``).

This module sets up the process (import paths, database and model imports, the
lazy AI services, the progress channel) and imports the tasks from the
``worker_tasks`` package, one module per task family. Every name that lived
here before is re-exported, so ``tasks.<name>`` stays the address tests,
extension overlays and ``send_task`` callers use; the registered task names and
their queues are pinned by ``tests/test_registered_tasks_snapshot.py``.
"""

import importlib
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple  # noqa: F401

import redis
from dotenv import load_dotenv
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError  # noqa: F401


# Logger konfigurieren (must be before database imports)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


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
from judge_output import CALL_METADATA_COLUMNS as _CALL_METADATA_COLUMNS  # noqa: E402, F401
from judge_output import scrub_control_chars as _scrub_control_chars  # noqa: E402, F401
from judge_output import strip_control_chars as _strip_control_chars  # noqa: E402, F401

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
    METRIC_MAX_TOKENS_FLOOR,  # noqa: F401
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
from celery.exceptions import SoftTimeLimitExceeded  # noqa: E402, F401
from worker_celery import app  # noqa: E402,F401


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


from celery_queues import HEAVY_LANE_TASK, SLOW_GRADING_TASK  # noqa: E402, F401
from celery_queues import queue_for as _queue_for  # noqa: E402, F401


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
import celery_queues as _celery_queues  # noqa: E402, F401
import extension_registry as _extension_registry  # noqa: E402
from worker_celery import apply_task_annotations  # noqa: E402, F401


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
    generate_llm_responses_impl,  # noqa: F401
    generate_response_impl,  # noqa: F401
)
from evaluation.orchestration import _run_immediate_config_job_impl  # noqa: E402, F401
from evaluation.judge_evaluator import _evaluate_llm_judge_single_impl  # noqa: E402, F401
from project.export_import_service import (  # noqa: E402
    export_project_impl,  # noqa: F401
    import_project_impl,  # noqa: F401
    _fail_escaped_job_impl,  # noqa: F401
    _fail_import_job_impl,  # noqa: F401
)


# ─────────────────────────────────────────────────────────────────────────────
# The tasks and helpers live in the ``worker_tasks`` package, one module per task
# family. They are imported here, after everything above they read through
# ``tasks.<name>`` is defined, and re-exported so ``tasks.<name>`` stays the one
# address for tests, overlays and ``celery -A tasks``.
# ─────────────────────────────────────────────────────────────────────────────
from worker_tasks.parameters import (  # noqa: E402,F401
    SYSTEM_DEFAULTS,
    _apply_metric_max_tokens_floor,
    _clamp_temperature_to_constraint,
    _resolve_param,
    clamp_temperature_to_constraint,
)
from worker_tasks.judge_rows import (  # noqa: E402,F401
    _build_multidim_judge_row_metrics,
    _call_metadata_without_columns,
    _get_insensitive,
    _judge_call_details,
    _judge_response_blob,
    _llm_judge_columns_from_result,
    _pop_judge_reasoning,
    get_insensitive,
)
from worker_tasks.extensions import (  # noqa: E402,F401
    _app_task_names,
    _check_extension_tasks_routed,
    _finalize_time_task_names,
    _register_extension_tasks,
)
from worker_tasks.config_match import (  # noqa: E402,F401
    _BENIGN_MATCH_REASONS,
    _CONFIG_MATCH_REASONS,
    _FAILURE_REASON_BUCKETS,
    _MATCH_REASON_HELP,
    _attach_subject_counts,
    _classify_config_match,
    _match_reason_help,
    _summarize_config_match,
)
from worker_tasks.grading_policy import (  # noqa: E402,F401
    _apply_batch_billing,
    _apply_batch_evaluation_policy,
    _batch_cell_billing_authorized,
    _get_batch_evaluation_policy_fn,
    _get_grading_dispatch_policy_fn,
    _hold_committed_gradings,
    _run_grading_finalize_hook,
    _stamp_immediate_grading_basis,
    _unpack_grading_dispatch_policy,
)
from worker_tasks.grading_notifications import (  # noqa: E402,F401
    _gap_fill_recipient_rows,
    _gap_filling_run_rows,
    _notify_batch_grading_received,
    _notify_evaluation_failed,
    _notify_immediate_grading_received,
    _released_recipient_rows,
    _settle_batch_rows,
    _settle_batch_rows_of_ended_run,
)
from worker_tasks.evaluation_run import (  # noqa: E402,F401
    DISPATCH_STAMP_ATTEMPTS,
    _fail_blocked_immediate_run,
    _get_provider_from_model,
    _immediate_eval_metadata,
    _mark_immediate_run_failed,
    _stamp_dispatched,
    run_evaluation,
    run_multi_field_evaluation,
)
from worker_tasks.immediate_grading import (  # noqa: E402,F401
    REGRADE_TIMED_OUT_TASK,
    SLOW_LANE_REGRADE_DELAY_SECONDS,
    _complete_immediate_run,
    _evaluate_llm_judge_single,
    _grading_timed_out,
    _hand_off_to_slow_lane,
    _job_judge_model,
    _record_grading_timeout,
    _report_missing_judge_keys,
    _run_immediate_config_job,
    _run_immediate_jobs_in_threads,
    _run_single_sample_evaluation,
    _settle_immediate_grading,
    close_retired_heavy_lane,
    regrade_timed_out_grading,
    run_single_sample_evaluation,
    run_single_sample_evaluation_slow,
)
from worker_tasks.evaluation_cells import (  # noqa: E402,F401
    CELL_TIMEOUT_RETRY_COUNTDOWNS,
    TIMEOUT_RETRIES_KEY,
    _CELL_ATTEMPT_LIMIT,
    _CELL_ATTEMPT_TTL_SECS,
    _CELL_FAILURE_DETAIL_CAP,
    _CELL_FAILURE_DETAIL_MAX_LEN,
    _build_sample_evaluator_for_cell,
    _bulk_upsert_task_evaluations,
    _bump_evaluation_counters,
    _bump_timeout_retries,
    _classify_cell_failure,
    _reconstruct_judge_evaluators_for_cell,
    _record_cell_attempt,
    _record_cell_failure_detail,
    _record_cell_failure_reason,
    _record_gradings_without_facts,
    _retry_cell_after_timeout,
    _run_accepts_rows,
    evaluate_annotation_cell,
    evaluate_generation_cell,
)
from worker_tasks.evaluation_finalize import (  # noqa: E402,F401
    _all_failed_message,
    _finalize_judge_runs_by_rows,
    _no_rows_reason,
    _settle_judge_runs_as_noop,
    _settle_run_outcome,
    finalize_evaluation_run,
)
from worker_tasks.maintenance_tasks import (  # noqa: E402,F401
    API_USAGE_CLEANUP_BATCH,
    MOVE_INLINE_TEXTS_BUDGET_SECONDS,
    REFRESH_TOKEN_CLEANUP_BATCH,
    REFRESH_TOKEN_KEEP_AFTER_EXPIRY_DAYS,
    _api_usage_retention_days,
    _send_batch_replays,
    build_delete_api_usage_batch,
    build_delete_refresh_token_batch,
    cleanup_api_key_usage_events,
    cleanup_expired_refresh_tokens,
    dispatch_waiting_gradings,
    move_inline_content_texts,
    purge_stale_wizard_drafts,
    reap_orphaned_evaluation_runs,
    recompute_aggregates,
    sweep_missing_immediate_evals,
    sweep_orphan_content_blobs,
    sweep_provider_batches,
)
from worker_tasks.mail_tasks import (  # noqa: E402,F401
    INVITATION_ERROR_MAX_CHARS,
    INVITATION_FANOUT_SPACING_SECONDS,
    _MAIL_DELIVERY_GUARANTEES,
    _record_invitation_email,
    _resolve_notification_brand_host,
    send_account_activation_task,
    send_account_link_confirmation_task,
    send_bulk_invitations_task,
    send_invitation_email_task,
    send_notification_batch_task,
)
from worker_tasks.generation_tasks import (  # noqa: E402,F401
    generate_classification_samples,
    generate_llm_responses,
    generate_response,
    generate_synthetic_data,
)
from worker_tasks.project_tasks import (  # noqa: E402,F401
    _fail_import_job,
    cleanup_project_data,
    export_project,
    get_supported_metrics,
    import_project,
    purge_project,
    update_report_annotations_async,
)
from worker_tasks.analysis_tasks import (  # noqa: E402,F401
    hash_analysis_frame,
    run_analysis,
    run_code_validation,
)
from worker_tasks.bug_report_tasks import (  # noqa: E402,F401
    deliver_bug_report,
    sweep_pending_bug_reports,
)


_register_extension_tasks()

if not _extension_registry.loaded():
    logger.info("Worker: community edition (no extension package loaded)")
else:
    # Master flags extension.<EXTENSION_ID> (core 2.42; idempotent, the
    # ml_evaluation import registers them too).
    import extension_activation as _extension_activation  # noqa: E402

    _extension_activation.register_master_flags(_extension_registry.loaded())
