"""
Provider Capabilities Registry for Multi-Provider AI Service Architecture.

Centralized configuration of AI provider capabilities including:
- Structured output methods and strictness
- Determinism support (seed parameters)
- Temperature ranges
- Cost tracking per model
"""

import logging
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class StructuredOutputMethod(str, Enum):
    """Methods for generating structured JSON output."""
    JSON_SCHEMA = "json_schema"  # Native JSON schema (OpenAI)
    TOOL_USE = "tool_use"  # Function/tool calling (Anthropic)
    JSON_MODE = "json_mode"  # JSON mode without schema enforcement
    PROMPT_BASED = "prompt_based"  # Schema in prompt only


@dataclass
class StructuredOutputCapability:
    """Structured output capability for a provider."""
    method: StructuredOutputMethod
    strict_mode: bool  # Whether schema is strictly enforced
    guaranteed: bool  # Whether valid JSON is guaranteed


@dataclass
class DeterminismCapability:
    """Determinism support for a provider."""
    seed_support: bool
    recommended_seed: Optional[int] = 42


@dataclass
class TemperatureCapability:
    """Temperature range for a provider."""
    min_value: float
    max_value: float
    default: float


@dataclass
class ModelCost:
    """Cost per million tokens for a model (the catalog's prices).

    ``cached_input`` and ``cache_write`` are the prices of input tokens read
    from and written to the provider's prompt cache (``pricing`` in
    llm_models.yaml); ``None`` bills them as plain input, which is what a
    provider without a cache price charges. Above
    ``long_context_threshold_tokens`` input tokens (cached ones included)
    the provider bills the whole request at the long-context rates: every
    input price times ``long_context_input_multiplier`` and the output price
    times ``long_context_output_multiplier``.
    """
    input: float  # USD per million input tokens
    output: float  # USD per million output tokens
    cached_input: Optional[float] = None  # USD per million cache-read tokens
    cache_write: Optional[float] = None  # USD per million cache-write tokens
    long_context_threshold_tokens: Optional[int] = None
    long_context_input_multiplier: float = 1.0
    long_context_output_multiplier: float = 1.0


# Provider capabilities registry
PROVIDER_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    "openai": {
        "display_name": "OpenAI",
        "structured_output": {
            "method": StructuredOutputMethod.JSON_SCHEMA,
            "strict_mode": True,
            "guaranteed": True,
        },
        "determinism": {
            "seed_support": True,
            "recommended_seed": 42,
        },
        "temperature": {
            "min": 0.0,
            "max": 2.0,
            "default": 0.0,
        },
    },
    "anthropic": {
        "display_name": "Anthropic",
        "structured_output": {
            "method": StructuredOutputMethod.TOOL_USE,
            "strict_mode": True,
            "guaranteed": True,
        },
        "determinism": {
            "seed_support": False,
            "recommended_seed": None,
        },
        "temperature": {
            "min": 0.0,
            "max": 1.0,
            "default": 0.0,
        },
    },
    "google": {
        "display_name": "Google",
        "structured_output": {
            "method": StructuredOutputMethod.JSON_MODE,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            "seed_support": False,
            "recommended_seed": None,
        },
        "temperature": {
            "min": 0.0,
            "max": 2.0,
            "default": 0.0,
        },
    },
    "deepinfra": {
        "display_name": "DeepInfra",
        "structured_output": {
            "method": StructuredOutputMethod.PROMPT_BASED,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            # Phase 6.6 (#7): most DeepInfra-hosted models run on vLLM
            # or SGLang backends which honor the OpenAI-compatible
            # ``seed`` parameter. The default is True; the few hosted
            # families that don't (Kimi K2.x, MiniMax) carry an explicit
            # ``constraints.seed.supported: false`` per-model override
            # in services/shared/seeds/llm_models.yaml.
            "seed_support": True,
            "recommended_seed": 42,
        },
        "temperature": {
            "min": 0.0,
            "max": 2.0,
            "default": 0.0,
        },
    },
    "grok": {
        "display_name": "Grok (xAI)",
        "structured_output": {
            "method": StructuredOutputMethod.JSON_MODE,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            "seed_support": True,  # OpenAI-compatible API supports seed
            "recommended_seed": 42,
        },
        "temperature": {
            "min": 0.0,
            "max": 2.0,
            "default": 0.0,
        },
    },
    "mistral": {
        "display_name": "Mistral AI",
        "structured_output": {
            "method": StructuredOutputMethod.JSON_MODE,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            "seed_support": True,  # Mistral supports random_seed parameter
            "recommended_seed": 42,
        },
        "temperature": {
            "min": 0.0,
            "max": 1.0,
            "default": 0.0,
        },
    },
    "cohere": {
        "display_name": "Cohere",
        "structured_output": {
            "method": StructuredOutputMethod.JSON_MODE,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            "seed_support": True,  # Cohere supports seed parameter
            "recommended_seed": 42,
        },
        "temperature": {
            "min": 0.0,
            "max": 1.0,
            "default": 0.0,
        },
    },
    "custom": {
        # User-registered BYOM endpoints (OpenAI-compatible). Conservative
        # provider-level defaults: the actual per-model behavior comes from
        # the DB row (parameter_constraints.seed.supported drives seed in
        # OpenAICompatibleService; pricing comes from the row's per-million
        # rates, never the YAML cost cache).
        "display_name": "Custom",
        "structured_output": {
            "method": StructuredOutputMethod.PROMPT_BASED,
            "strict_mode": False,
            "guaranteed": False,
        },
        "determinism": {
            "seed_support": False,
            "recommended_seed": None,
        },
        "temperature": {
            "min": 0.0,
            "max": 2.0,
            "default": 0.0,
        },
    },
}


def get_provider_capability(provider: str, capability: str) -> Optional[Dict[str, Any]]:
    """
    Get a specific capability for a provider.

    Args:
        provider: Provider name (e.g., 'openai', 'anthropic')
        capability: Capability key (e.g., 'structured_output', 'determinism')

    Returns:
        Capability dict or None if not found
    """
    provider_data = PROVIDER_CAPABILITIES.get(provider.lower())
    if not provider_data:
        return None
    return provider_data.get(capability)


def supports_feature(provider: str, feature: str) -> bool:
    """
    Check if a provider supports a specific feature.

    Args:
        provider: Provider name
        feature: Feature to check (e.g., 'seed', 'json_schema', 'tool_use')

    Returns:
        True if feature is supported
    """
    provider_lower = provider.lower()
    provider_data = PROVIDER_CAPABILITIES.get(provider_lower)
    if not provider_data:
        return False

    if feature == "seed":
        return provider_data.get("determinism", {}).get("seed_support", False)
    elif feature == "json_schema":
        structured = provider_data.get("structured_output", {})
        return structured.get("method") == StructuredOutputMethod.JSON_SCHEMA
    elif feature == "tool_use":
        structured = provider_data.get("structured_output", {})
        return structured.get("method") == StructuredOutputMethod.TOOL_USE
    elif feature == "json_mode":
        structured = provider_data.get("structured_output", {})
        return structured.get("method") in [
            StructuredOutputMethod.JSON_SCHEMA,
            StructuredOutputMethod.JSON_MODE
        ]
    elif feature == "guaranteed_json":
        structured = provider_data.get("structured_output", {})
        return structured.get("guaranteed", False)

    return False


def get_structured_output_method(provider: str) -> Optional[StructuredOutputMethod]:
    """
    Get the structured output method for a provider.

    Args:
        provider: Provider name

    Returns:
        StructuredOutputMethod enum value or None
    """
    structured = get_provider_capability(provider, "structured_output")
    if structured:
        return structured.get("method")
    return None


_COST_CACHE: Optional[Dict[str, Dict[str, "ModelCost"]]] = None


def _load_costs_from_catalog() -> Dict[str, Dict[str, "ModelCost"]]:
    """Build {provider_lower: {model_id: ModelCost}} from llm_models.yaml."""
    # Imported lazily so that this module remains usable when the loader
    # path resolution differs (e.g., tests that monkeypatch sys.path).
    from seeds.llm_models_loader import load_catalog

    catalog = load_catalog()
    by_provider: Dict[str, Dict[str, ModelCost]] = {}
    for m in catalog.models:
        cost = _cost_of_entry(m)
        if cost is None:
            continue
        provider = (m["provider"] or "").lower()
        by_provider.setdefault(provider, {})[m["id"]] = cost
    return by_provider


def reload_capability_caches() -> None:
    """Clear the in-memory cost, seed-support and provider caches so the next
    lookup re-reads the YAML. Called after `POST /api/admin/llm-models/reseed`
    to make hotfix YAML edits visible without a process restart, and after
    every change through the catalog API (models added at runtime)."""
    global _COST_CACHE, _SEED_SUPPORT_CACHE, _PROVIDER_BY_MODEL_CACHE
    global _REASONING_CONFIG_CACHE, _RUNTIME_ENTRIES
    _COST_CACHE = None
    _SEED_SUPPORT_CACHE = None
    _PROVIDER_BY_MODEL_CACHE = None
    _REASONING_CONFIG_CACHE = None
    _RUNTIME_ENTRIES = None


# Catalog models a superadmin added at runtime through the catalog API
# (``llm_models.added_via_api``, routers/llm_models_admin.py). They live only
# in the database, so the lookups below consult them after the YAML: an id
# the YAML lists always resolves from the YAML. Each process keeps the rows
# for _RUNTIME_ENTRIES_TTL_SECONDS (the API process that changes one clears
# its copy at once), so a worker sees a new or changed model within a minute.
_RUNTIME_ENTRIES_TTL_SECONDS = 60.0
_RUNTIME_ENTRIES: Optional[Dict[str, Dict[str, Any]]] = None
_RUNTIME_ENTRIES_LOADED_AT = 0.0


def _load_runtime_entries_from_db() -> Dict[str, Dict[str, Any]]:
    """{model_id: catalog entry} of every model added through the catalog API."""
    from database import SessionLocal
    from models import LLMModel
    from seeds.llm_models_loader import entry_from_row

    db = SessionLocal()
    try:
        rows = (
            db.query(LLMModel)
            .filter(LLMModel.is_official.is_(True), LLMModel.added_via_api.is_(True))
            .all()
        )
        return {row.id: entry_from_row(row) for row in rows}
    finally:
        db.close()


def runtime_catalog_entries() -> Dict[str, Dict[str, Any]]:
    """The catalog entries of models added at runtime, keyed by id.

    Never raises: without a reachable database (unit tests, scripts) the
    previous copy, or nothing, is used until the next refresh.
    """
    global _RUNTIME_ENTRIES, _RUNTIME_ENTRIES_LOADED_AT
    now = time.monotonic()
    if (
        _RUNTIME_ENTRIES is not None
        and now - _RUNTIME_ENTRIES_LOADED_AT < _RUNTIME_ENTRIES_TTL_SECONDS
    ):
        return _RUNTIME_ENTRIES
    try:
        entries = _load_runtime_entries_from_db()
    except Exception:
        logger.debug("Catalog models added via the API could not be read", exc_info=True)
        entries = _RUNTIME_ENTRIES if _RUNTIME_ENTRIES is not None else {}
    _RUNTIME_ENTRIES = entries
    _RUNTIME_ENTRIES_LOADED_AT = now
    return entries


def _runtime_entry(model_id: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(model_id, str):
        return None
    entries = runtime_catalog_entries()
    entry = entries.get(model_id)
    if entry is None:
        lowered = model_id.lower()
        entry = next((e for i, e in entries.items() if i.lower() == lowered), None)
    return entry


def _cost_of_entry(entry: Dict[str, Any]) -> Optional["ModelCost"]:
    if entry.get("input_cost_per_million") is None or entry.get("output_cost_per_million") is None:
        return None
    pricing = entry.get("pricing") if isinstance(entry.get("pricing"), dict) else {}
    long_context = (
        pricing.get("long_context") if isinstance(pricing.get("long_context"), dict) else {}
    )

    def _price(key: str) -> Optional[float]:
        value = pricing.get(key)
        return float(value) if value is not None else None

    threshold = long_context.get("threshold_tokens")
    return ModelCost(
        input=float(entry["input_cost_per_million"]),
        output=float(entry["output_cost_per_million"]),
        cached_input=_price("cached_input_cost_per_million"),
        cache_write=_price("cache_write_cost_per_million"),
        long_context_threshold_tokens=int(threshold) if threshold is not None else None,
        long_context_input_multiplier=float(long_context.get("input_multiplier", 1.0)),
        long_context_output_multiplier=float(long_context.get("output_multiplier", 1.0)),
    )


def _seed_support_of_entry(entry: Dict[str, Any]) -> Optional[bool]:
    seed_block = (entry.get("constraints") or {}).get("seed") or {}
    if "supported" in seed_block:
        return bool(seed_block["supported"])
    return None


def _reasoning_config_of_entry(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rc = (entry.get("default_config") or {}).get("reasoning_config")
    if isinstance(rc, dict) and isinstance(rc.get("parameter"), str):
        return dict(rc)
    return None


# Backward-compat alias — the function used to be called `reload_cost_cache`
# back when it only cleared the cost cache. Phase 6.6 added the seed-support
# cache to the same flush path; the more accurate name is now
# `reload_capability_caches`. Old callers keep working until removed.
reload_cost_cache = reload_capability_caches


# Phase 6.6 (#7): per-model seed support, sourced from the YAML's
# ``constraints.seed.supported`` per model. None entry = "no per-model
# override; fall back to provider-level". Lazy-loaded the same way the
# cost cache is.
_SEED_SUPPORT_CACHE: Optional[Dict[str, bool]] = None


def _load_seed_support_from_catalog() -> Dict[str, bool]:
    """Build {model_id: supports_seed} from llm_models.yaml.

    Only models with an explicit ``constraints.seed.supported`` entry
    appear; absence means "use provider-level default".
    """
    from seeds.llm_models_loader import load_catalog

    catalog = load_catalog()
    out: Dict[str, bool] = {}
    for m in catalog.models:
        supported = _seed_support_of_entry(m)
        if supported is not None:
            out[m["id"]] = supported
    return out


def model_supports_seed(provider: str, model_name: str) -> bool:
    """Return True iff this specific model accepts the OpenAI-compatible
    ``seed`` parameter at the API layer.

    Lookup order:
      1. Per-model override in the YAML (``constraints.seed.supported``).
         This is the only place to express "this DeepInfra-hosted model
         supports seed even though DeepInfra-the-provider's default is
         conservative", and vice versa.
      2. The same override of a model added through the catalog API.
      3. Provider-level default in PROVIDER_CAPABILITIES.

    Callers (worker + AI services) use this to decide whether to forward
    the per-run seed to the API or set it to None. Pre-existing call
    sites that always passed seed=42 keep working: providers that don't
    support seed simply won't include it in api_params.
    """
    global _SEED_SUPPORT_CACHE
    if _SEED_SUPPORT_CACHE is None:
        try:
            _SEED_SUPPORT_CACHE = _load_seed_support_from_catalog()
        except Exception:
            # YAML unavailable (e.g. unit tests with no seed file on
            # the import path) — fall back to provider-level only.
            _SEED_SUPPORT_CACHE = {}

    if model_name in _SEED_SUPPORT_CACHE:
        return _SEED_SUPPORT_CACHE[model_name]
    entry = _runtime_entry(model_name)
    supported = _seed_support_of_entry(entry) if entry else None
    if supported is not None:
        return supported
    return supports_feature(provider, "seed")


# Per-model reasoning knob declarations (``default_config.reasoning_config``)
# from llm_models.yaml, keyed by model id. Lazy-loaded like the caches above.
_REASONING_CONFIG_CACHE: Optional[Dict[str, Dict[str, Any]]] = None


def _load_reasoning_configs_from_catalog() -> Dict[str, Dict[str, Any]]:
    from seeds.llm_models_loader import load_catalog

    out: Dict[str, Dict[str, Any]] = {}
    for m in load_catalog().models:
        rc = _reasoning_config_of_entry(m)
        if rc is not None:
            out[m["id"]] = rc
    return out


def model_reasoning_config(model_name: str) -> Optional[Dict[str, Any]]:
    """The catalog's ``default_config.reasoning_config`` for a model, or None.

    Provider services that send a reasoning knob only for models declaring
    it (DeepInfra) read the declaration here; it is the same one the model
    picker renders its control from. A declaration that belongs to a
    feature flag (``catalog_flags``) counts only while the flag is on for
    the job or caller (``feature_flags.scope.scoped_flag``).
    """
    global _REASONING_CONFIG_CACHE
    if _REASONING_CONFIG_CACHE is None:
        try:
            _REASONING_CONFIG_CACHE = _load_reasoning_configs_from_catalog()
        except Exception:
            _REASONING_CONFIG_CACHE = {}
    rc = _REASONING_CONFIG_CACHE.get(model_name)
    if rc is None:
        entry = _runtime_entry(model_name)
        rc = _reasoning_config_of_entry(entry) if entry else None
    if rc is None:
        return None
    from catalog_flags import reasoning_config_for
    from feature_flags.scope import scoped_flag

    if reasoning_config_for(rc, scoped_flag) is None:
        return None
    return dict(rc)


def get_model_cost(provider: str, model_name: str) -> Optional[ModelCost]:
    """Get cost information for a specific model.

    Costs are sourced from `services/shared/seeds/llm_models.yaml` (the same
    file the seed function loads), then from the models added through the
    catalog API. The result is cached in-process; call
    `reload_capability_caches()` after editing the YAML in a long-running
    process to clear both this cache and the seed-support cache.
    """
    global _COST_CACHE
    if _COST_CACHE is None:
        _COST_CACHE = _load_costs_from_catalog()

    provider_costs = _COST_CACHE.get(provider.lower()) or {}

    if model_name in provider_costs:
        return provider_costs[model_name]

    entry = _runtime_entry(model_name)
    if entry is not None and (entry.get("provider") or "").lower() == provider.lower():
        cost = _cost_of_entry(entry)
        if cost is not None:
            return cost

    # Prefix match for snapshot suffixes (e.g. "claude-3-5-sonnet" -> "claude-3-5-sonnet-20241022")
    model_lower = model_name.lower()
    for key, cost in provider_costs.items():
        if model_lower.startswith(key.lower()):
            return cost
    return None


def get_temperature_range(provider: str) -> Optional[TemperatureCapability]:
    """
    Get temperature range for a provider.

    Args:
        provider: Provider name

    Returns:
        TemperatureCapability dataclass or None
    """
    temp_data = get_provider_capability(provider, "temperature")
    if temp_data:
        return TemperatureCapability(
            min_value=temp_data["min"],
            max_value=temp_data["max"],
            default=temp_data["default"]
        )
    return None


def get_all_providers() -> List[str]:
    """Get list of all registered providers."""
    return list(PROVIDER_CAPABILITIES.keys())


def get_providers_with_guaranteed_json() -> List[str]:
    """Get list of providers that guarantee valid JSON output."""
    return [
        provider for provider in PROVIDER_CAPABILITIES
        if supports_feature(provider, "guaranteed_json")
    ]


def get_providers_with_seed_support() -> List[str]:
    """Get list of providers that support seed for determinism."""
    return [
        provider for provider in PROVIDER_CAPABILITIES
        if supports_feature(provider, "seed")
    ]


#: Provider spellings a catalog may use that are neither a registry key nor a
#: registry display name. Keys and display names are matched directly and
#: case-insensitively; this covers only the remaining short forms.
_CATALOG_PROVIDER_ALIASES: Dict[str, str] = {
    "xai": "grok",
    "x.ai": "grok",
    "mistralai": "mistral",
}

#: {model_id: provider_key} from llm_models.yaml, loaded once. ``None`` means
#: not loaded yet; an empty dict means the catalog could not be read, and every
#: lookup then falls through to the model-id heuristics.
_PROVIDER_BY_MODEL_CACHE: Optional[Dict[str, str]] = None


def _normalize_catalog_provider(name: Any) -> Optional[str]:
    """The PROVIDER_CAPABILITIES key for a catalog provider name, or None.

    The catalog records providers as display names ("OpenAI", "DeepInfra",
    "Grok"); the registry and the API-key services use lowercase keys.
    """
    value = str(name or "").strip().lower()
    if not value:
        return None
    if value in PROVIDER_CAPABILITIES:
        return value
    for key, data in PROVIDER_CAPABILITIES.items():
        if str(data.get("display_name") or "").strip().lower() == value:
            return key
    return _CATALOG_PROVIDER_ALIASES.get(value)


def _load_provider_by_model_from_catalog() -> Dict[str, str]:
    """Build {model_id: provider_key} from llm_models.yaml and its overlay.

    Each id is also stored lowercased (without overriding an exact id), so a
    caller that passes an id in a different case still finds its row.
    """
    from seeds.llm_models_loader import load_catalog

    mapping: Dict[str, str] = {}
    for model in load_catalog().models:
        provider = _normalize_catalog_provider(model.get("provider"))
        if provider is None:
            logger.warning(
                "llm_models catalog: model %r names unknown provider %r; its "
                "provider falls back to the model-id heuristics",
                model.get("id"),
                model.get("provider"),
            )
            continue
        model_id = str(model["id"])
        mapping[model_id] = provider
        mapping.setdefault(model_id.lower(), provider)
    return mapping


def _provider_from_catalog(model_id: str) -> Optional[str]:
    """The catalog's provider for ``model_id``, or None when it is not listed.

    Never raises. An unreadable catalog is logged once and cached as empty,
    so every lookup falls back to the heuristics instead of failing a call.
    """
    global _PROVIDER_BY_MODEL_CACHE
    if _PROVIDER_BY_MODEL_CACHE is None:
        try:
            _PROVIDER_BY_MODEL_CACHE = _load_provider_by_model_from_catalog()
        except Exception:
            logger.warning(
                "llm_models catalog could not be loaded; resolving providers "
                "from model-id heuristics only",
                exc_info=True,
            )
            _PROVIDER_BY_MODEL_CACHE = {}
    if not isinstance(model_id, str):
        return None
    provider = _PROVIDER_BY_MODEL_CACHE.get(model_id) or _PROVIDER_BY_MODEL_CACHE.get(
        model_id.lower()
    )
    if provider is not None:
        return provider
    if model_id.lower().startswith("custom-"):
        return None
    entry = _runtime_entry(model_id)
    return _normalize_catalog_provider(entry.get("provider")) if entry else None


def get_provider_from_model(model_id: str) -> str:
    """Determine the LLM provider, and so the API key a call spends, for a model.

    Returns the lowercase provider key matching PROVIDER_CAPABILITIES keys.

    Resolution order:
      1. The model catalog (llm_models.yaml, then the models added through
         the catalog API), which records every official model's provider
         explicitly. The id heuristics below cannot tell a
         DeepInfra-hosted model whose id contains "gpt" or "mistral" from the
         vendor's own model, and would spend the wrong provider's key on it.
      2. For ids the catalog does not list: user-registered ``custom-`` ids,
         then the substring heuristics, then 'openai'.
    """
    catalog_provider = _provider_from_catalog(model_id)
    if catalog_provider is not None:
        return catalog_provider

    model_lower = model_id.lower()

    # BYOM: generated PKs of user-registered models. Without this branch a
    # custom id would fall through every heuristic below and silently
    # misroute to 'openai' (wrong provider, wrong billing).
    if model_lower.startswith("custom-"):
        return "custom"

    if "gpt" in model_lower or "o1" in model_lower or "o3" in model_lower or "o4" in model_lower:
        return "openai"
    if "claude" in model_lower:
        return "anthropic"
    if "gemini" in model_lower or "bard" in model_lower:
        return "google"
    if "grok" in model_lower:
        return "grok"
    if (
        "mistral" in model_lower
        or "ministral" in model_lower
        or "codestral" in model_lower
        or "devstral" in model_lower
        or "magistral" in model_lower
    ):
        return "mistral"
    if "command" in model_lower or "cohere" in model_lower or "aya" in model_lower:
        return "cohere"
    if (
        "deepinfra" in model_lower
        or "llama" in model_lower
        or "gemma" in model_lower
        or "qwen" in model_lower
        or "qwq" in model_lower
        or "kimi" in model_lower
        or "deepseek" in model_lower
        or "mixtral" in model_lower
        or "minimax" in model_lower
        or "glm" in model_lower
        or "zai-org" in model_lower
        or "stepfun-ai" in model_lower
        or "nvidia/" in model_lower
        or "nemotron" in model_lower
    ):
        return "deepinfra"
    return "openai"


#: What a provider's Batch API charges relative to its synchronous API, on
#: every token type (cache reads and writes included). OpenAI: "50% cost
#: discount compared to synchronous APIs"
#: (https://developers.openai.com/api/docs/guides/batch); Anthropic: "All
#: usage is charged at 50 percent of the standard API prices", and cache
#: multipliers stack with it
#: (https://platform.claude.com/docs/en/about-claude/pricing), both read
#: 2026-12-31.
BATCH_COST_MULTIPLIER: Dict[str, float] = {"openai": 0.5, "anthropic": 0.5}


def calculate_cost(
    provider: str,
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cached_input_tokens: int = 0,
    cache_write_input_tokens: int = 0,
    batch: bool = False,
) -> Optional[float]:
    """
    Calculate the cost of one provider call from the catalog's prices.

    Args:
        provider: Provider name
        model_name: Model name
        input_tokens: All input tokens of the call, the ones read from or
            written to the prompt cache included
        output_tokens: Output tokens billed, reasoning included
        cached_input_tokens: Input tokens read from the prompt cache,
            billed at the model's cached-input price
        cache_write_input_tokens: Input tokens written to the prompt cache,
            billed at the model's cache-write price
        batch: The call ran through the provider's Batch API, billed at
            :data:`BATCH_COST_MULTIPLIER` of the synchronous prices

    Returns:
        Cost in USD or None if cost info not available
    """
    model_cost = get_model_cost(provider, model_name)
    if not model_cost:
        return None

    cached = max(int(cached_input_tokens or 0), 0)
    written = max(int(cache_write_input_tokens or 0), 0)
    total_input = max(int(input_tokens or 0), cached + written)
    uncached = total_input - cached - written

    input_rate = model_cost.input
    cached_rate = model_cost.cached_input if model_cost.cached_input is not None else input_rate
    write_rate = model_cost.cache_write if model_cost.cache_write is not None else input_rate
    output_rate = model_cost.output
    threshold = model_cost.long_context_threshold_tokens
    if threshold is not None and total_input > threshold:
        input_multiplier = model_cost.long_context_input_multiplier
        input_rate *= input_multiplier
        cached_rate *= input_multiplier
        write_rate *= input_multiplier
        output_rate *= model_cost.long_context_output_multiplier

    cost = (
        uncached * input_rate
        + cached * cached_rate
        + written * write_rate
        + max(int(output_tokens or 0), 0) * output_rate
    ) / 1_000_000
    if batch:
        cost *= BATCH_COST_MULTIPLIER.get(provider.lower(), 1.0)
    return cost


def usage_cost(
    provider: str, model_name: str, usage: Optional[Dict[str, Any]], *, batch: bool = False
) -> Optional[float]:
    """:func:`calculate_cost` of a call's normalized usage (the ``usage``
    dict every provider service returns): ``prompt_tokens`` as the input,
    the output the call generated against ``max_tokens``
    (``base_service.effective_output_tokens``, so Gemini's thinking tokens,
    billed as output but left out of its ``completion_tokens``, count), and
    the prompt-cache counts of ``usage_tokens``. ``None`` when the catalog
    has no price for the model."""
    from .base_service import effective_output_tokens
    from .usage_tokens import CACHE_WRITE_INPUT_KEY, CACHED_INPUT_KEY

    usage = usage if isinstance(usage, dict) else {}
    return calculate_cost(
        provider,
        model_name,
        usage.get("prompt_tokens") or 0,
        effective_output_tokens(usage) or 0,
        cached_input_tokens=usage.get(CACHED_INPUT_KEY) or 0,
        cache_write_input_tokens=usage.get(CACHE_WRITE_INPUT_KEY) or 0,
        batch=batch,
    )


def get_provider_summary(provider: str) -> Optional[Dict[str, Any]]:
    """
    Get a summary of provider capabilities for UI display.

    Args:
        provider: Provider name

    Returns:
        Summary dict with display-friendly information
    """
    provider_data = PROVIDER_CAPABILITIES.get(provider.lower())
    if not provider_data:
        return None

    structured = provider_data.get("structured_output", {})
    determinism = provider_data.get("determinism", {})

    return {
        "provider": provider,
        "display_name": provider_data.get("display_name", provider.title()),
        "structured_output_method": structured.get("method", StructuredOutputMethod.PROMPT_BASED).value,
        "guaranteed_json": structured.get("guaranteed", False),
        "strict_schema": structured.get("strict_mode", False),
        "seed_support": determinism.get("seed_support", False),
        "temperature_range": f"{provider_data.get('temperature', {}).get('min', 0.0)}-{provider_data.get('temperature', {}).get('max', 1.0)}",
    }


# Reasoning-effort values OpenAI's Chat Completions API accepts, per model
# family (verified against the live API 2026-09-14: gpt-5-mini rejects
# "none", gpt-5.4-mini rejects "minimal"). The catalog carries no
# reasoning_config for these chat models, so the family is read from the
# id, the same way the services already pick the GPT-5 / o-series
# temperature override.
_GPT5_BASE_EFFORTS = frozenset({"minimal", "low", "medium", "high"})
_GPT5_POINT_EFFORTS = frozenset({"none", "low", "medium", "high"})
_O_SERIES_EFFORTS = frozenset({"low", "medium", "high"})
# GPT-6 (verified against the live Chat Completions API 2026-10-07; the
# model pages also list "max", which this endpoint rejects): gpt-6-sol and
# gpt-6-luna take none..xhigh, gpt-6-astra and gpt-6.1-sol low..xhigh.
# gpt-6.1-terra takes none..xhigh and gpt-6.2-astra / gpt-6.2-sol reject
# "none" (model pages, 2026-11-26).
_GPT6_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
_GPT6_WITH_NONE_EFFORTS = _GPT6_EFFORTS | {"none"}
_GPT6_WITH_NONE = ("gpt-6-sol", "gpt-6-luna", "gpt-6.1-terra")


def is_openai_gpt5_or_later(model_name: Optional[str]) -> bool:
    """GPT-5 and GPT-6 families: reasoning models on the Chat Completions
    API that take ``max_completion_tokens`` and reject temperature/top_p/
    penalties/seed."""
    m = (model_name or "").lower()
    return "gpt-5" in m or m.startswith("gpt-6")


def openai_reasoning_efforts(model_name: Optional[str]) -> frozenset:
    """``reasoning_effort`` values an OpenAI chat model accepts; empty if none.

    * ``gpt-5``, ``gpt-5-mini``, ``gpt-5-nano`` (and dated snapshots):
      minimal / low / medium / high
    * ``gpt-5.1`` and later point releases (``gpt-5.4-mini`` …):
      none / low / medium / high
    * o-series (``o1``, ``o3``, ``o3-mini``, ``o4-mini``): low / medium / high
    * GPT-6: low / medium / high / xhigh, plus none for ``gpt-6-sol``,
      ``gpt-6-luna`` and ``gpt-6.1-terra``
    * ``*-pro`` tiers (Responses API, separate code path), ``*-chat*``
      variants and every non-reasoning model: empty
    """
    m = (model_name or "").lower()
    if not m or m.endswith("-pro") or "chat" in m:
        return frozenset()
    if m.startswith(("o1", "o3", "o4")):
        return _O_SERIES_EFFORTS
    if m == "gpt-5" or m.startswith("gpt-5-"):
        return _GPT5_BASE_EFFORTS
    if m.startswith("gpt-5."):
        return _GPT5_POINT_EFFORTS
    if m.startswith(_GPT6_WITH_NONE):
        return _GPT6_WITH_NONE_EFFORTS
    if m.startswith("gpt-6"):
        return _GPT6_EFFORTS
    return frozenset()
