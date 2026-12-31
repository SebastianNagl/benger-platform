"""Parameter resolution for generation and judge calls: the system defaults, the tier chain and the model's constraints.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict, Optional, Tuple

from model_defaults import METRIC_MAX_TOKENS_FLOOR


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
# time) is imported from model_defaults at the top of this module. That is
# safe only because tasks.py puts /shared on sys.path before it imports
# worker_tasks.parameters: the worker image's PYTHONPATH is /app only.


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
