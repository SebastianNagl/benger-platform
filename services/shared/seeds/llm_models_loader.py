"""Loader for the LLM model catalog YAML.

This is the single source of truth for the llm_models table content.
The seed function in database.py and the cost lookup in
shared.ai_services.provider_capabilities both consume this loader's output,
so a single edit to llm_models.yaml propagates to both.

Extension hook: every extension package (``BENGER_EXTENSIONS``, default
``benger_extended``) that exposes ``get_llm_models_yaml_path()`` contributes
a YAML whose entries are merged on top of the platform list, in package
order (an entry with the same ``id`` overrides the earlier source). The
loader works without the app (the drift-check script): it reads the
configured package names itself and imports each package directly.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)

PLATFORM_YAML = Path(__file__).parent / "llm_models.yaml"

REQUIRED_FIELDS = {"id", "name", "provider", "model_type", "capabilities", "is_active"}

#: Every field a catalog entry may carry, in the order the YAML writes them.
#: ``constraints`` is stored in the ``parameter_constraints`` column.
ENTRY_FIELDS = (
    "id",
    "name",
    "description",
    "provider",
    "model_type",
    "capabilities",
    "is_active",
    "input_cost_per_million",
    "output_cost_per_million",
    "pricing",
    "default_config",
    "constraints",
    "recommended_parameters",
)

#: Providers a catalog entry may name: the provider key (the one the API-key
#: services and ``PROVIDER_CAPABILITIES`` use) and the spelling the YAML
#: writes, the only one an entry may use. A model's calls spend its
#: organization's or user's key of that provider, so a provider outside this
#: list could never run.
CATALOG_PROVIDERS: Dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "grok": "Grok",
    "mistral": "Mistral",
    "cohere": "Cohere",
    "deepinfra": "DeepInfra",
}

_DICT_FIELDS = ("pricing", "default_config", "constraints", "recommended_parameters")
_COST_FIELDS = ("input_cost_per_million", "output_cost_per_million")

#: Prices a ``pricing`` mapping may carry beside the base prices, in USD per
#: million tokens (see ``provider_capabilities.ModelCost``).
PRICING_PRICE_FIELDS = ("cached_input_cost_per_million", "cache_write_cost_per_million")
#: Fields of ``pricing.long_context``: above ``threshold_tokens`` input tokens
#: the provider bills every input token type times ``input_multiplier`` and
#: the output times ``output_multiplier``.
LONG_CONTEXT_FIELDS = ("threshold_tokens", "input_multiplier", "output_multiplier")
PRICING_FIELDS = PRICING_PRICE_FIELDS + ("long_context", "source", "retrieved")


@dataclass
class CatalogLoadResult:
    models: List[Dict[str, Any]]
    content_hash: str
    sources: List[str] = field(default_factory=list)


def _load_yaml_file(path: Path) -> Dict[str, Any]:
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict) or "models" not in data:
        raise ValueError(f"{path}: missing top-level 'models' list")
    if not isinstance(data["models"], list):
        raise ValueError(f"{path}: 'models' must be a list")
    return data


def entry_errors(model: Any) -> List[str]:
    """Every reason a catalog entry is invalid (empty when it is valid).

    The one validation of a catalog entry: the YAML loader applies it to
    every file entry and the superadmin catalog API to every entry it
    writes, so a model added at runtime is exactly as valid as one in
    llm_models.yaml.
    """
    if not isinstance(model, dict):
        return ["entry must be a mapping"]
    errors: List[str] = []
    missing = REQUIRED_FIELDS - model.keys()
    if missing:
        errors.append(f"missing required fields: {sorted(missing)}")
    unknown = set(model) - set(ENTRY_FIELDS)
    if unknown:
        errors.append(f"unknown fields: {sorted(unknown)}")
    model_id = model.get("id")
    if "id" in model:
        if not isinstance(model_id, str) or not model_id.strip():
            errors.append("'id' must be a non-empty string")
        elif model_id != model_id.strip() or any(c.isspace() for c in model_id):
            errors.append("'id' must not contain whitespace")
        elif model_id.startswith("custom-"):
            # The "custom-" id namespace is reserved for user-registered
            # BYOM rows (generated PKs, migration 080). A catalog entry there
            # could collide with a user's model or get swept by the
            # official-only deactivation pass.
            errors.append(f"model id {model_id!r} uses the reserved 'custom-' prefix")
    for key in ("name", "model_type"):
        if key in model and (not isinstance(model[key], str) or not model[key].strip()):
            errors.append(f"'{key}' must be a non-empty string")
    if model.get("description") is not None and not isinstance(model["description"], str):
        errors.append("'description' must be a string")
    if "provider" in model and model["provider"] not in CATALOG_PROVIDERS.values():
        errors.append(
            f"unknown provider {model['provider']!r}; one of {sorted(CATALOG_PROVIDERS.values())}"
        )
    if "capabilities" in model:
        caps = model["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) and c for c in caps):
            errors.append("'capabilities' must be a list of strings")
    if "is_active" in model and not isinstance(model["is_active"], bool):
        errors.append("'is_active' must be true or false")
    for key in _COST_FIELDS:
        value = model.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            errors.append(f"'{key}' must be a number >= 0")
    for key in _DICT_FIELDS:
        if model.get(key) is not None and not isinstance(model[key], dict):
            errors.append(f"'{key}' must be a mapping")
    if isinstance(model.get("pricing"), dict):
        errors.extend(_pricing_errors(model["pricing"]))
    if isinstance(model.get("constraints"), dict):
        errors.extend(_output_limit_errors(model))
    return errors


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _output_limit_errors(model: Dict[str, Any]) -> List[str]:
    """Why the output limit of an entry is invalid (empty when it is valid).

    ``constraints.max_tokens.max`` is the provider's documented maximum of
    output tokens per request. The generation API refuses a request above it,
    the judges clamp to it and the rubric generator raises a truncated answer
    up to it, so it must be a positive integer, and the entry's own
    ``max_tokens`` defaults and recommendations for every mode must fit under it.
    """
    max_tokens = model["constraints"].get("max_tokens")
    if not isinstance(max_tokens, dict) or max_tokens.get("max") is None:
        return []
    limit = max_tokens["max"]
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        return ["'constraints.max_tokens.max' must be an integer > 0"]
    errors: List[str] = []
    defaults = [("constraints.max_tokens.default", max_tokens.get("default"))]
    recommended = model.get("recommended_parameters")
    if isinstance(recommended, dict):
        for mode, params in recommended.items():
            if mode != "provenance" and isinstance(params, dict):
                defaults.append((f"recommended_parameters.{mode}.max_tokens", params.get("max_tokens")))
    for name, value in defaults:
        if _is_number(value) and value > limit:
            errors.append(f"'{name}' ({value}) exceeds 'constraints.max_tokens.max' ({limit})")
    return errors


def _pricing_errors(pricing: Dict[str, Any]) -> List[str]:
    """Why a ``pricing`` mapping is invalid (empty when it is valid)."""
    errors: List[str] = []
    unknown = set(pricing) - set(PRICING_FIELDS)
    if unknown:
        errors.append(f"unknown pricing fields: {sorted(unknown)}")
    for key in PRICING_PRICE_FIELDS:
        value = pricing.get(key)
        if value is not None and (not _is_number(value) or value < 0):
            errors.append(f"'pricing.{key}' must be a number >= 0")
    for key in ("source", "retrieved"):
        value = pricing.get(key)
        if value is not None and not isinstance(value, str):
            errors.append(f"'pricing.{key}' must be a string")
    long_context = pricing.get("long_context")
    if long_context is None:
        return errors
    if not isinstance(long_context, dict):
        return errors + ["'pricing.long_context' must be a mapping"]
    unknown = set(long_context) - set(LONG_CONTEXT_FIELDS)
    if unknown:
        errors.append(f"unknown pricing.long_context fields: {sorted(unknown)}")
    threshold = long_context.get("threshold_tokens")
    if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold <= 0:
        errors.append("'pricing.long_context.threshold_tokens' must be an integer > 0")
    for key in ("input_multiplier", "output_multiplier"):
        value = long_context.get(key)
        if value is not None and (not _is_number(value) or value <= 0):
            errors.append(f"'pricing.long_context.{key}' must be a number > 0")
    return errors


def validate_entry(model: Dict[str, Any], source: str) -> None:
    """Raise ``ValueError`` naming the source when the entry is invalid."""
    errors = entry_errors(model)
    if errors:
        model_id = model.get("id") if isinstance(model, dict) else None
        raise ValueError(f"{source}: model {model_id!r}: " + "; ".join(errors))


def entry_from_row(row: Any) -> Dict[str, Any]:
    """The catalog entry (YAML shape) of an ``llm_models`` row.

    Fields without a value are left out, like in the YAML; ``constraints``
    comes from the ``parameter_constraints`` column.
    """
    entry: Dict[str, Any] = {}
    for key in ENTRY_FIELDS:
        column = "parameter_constraints" if key == "constraints" else key
        value = getattr(row, column, None)
        if value is None and key not in REQUIRED_FIELDS:
            continue
        entry[key] = value
    return entry


class _CatalogDumper(yaml.SafeDumper):
    """Writes entries the way llm_models.yaml does: nested mappings as
    blocks, lists of scalars inline, list items indented under their key."""

    def increase_indent(self, flow: bool = False, indentless: bool = False):
        return super().increase_indent(flow, False)


def _represent_list(dumper: yaml.SafeDumper, data: list):
    flow = all(not isinstance(item, (dict, list)) for item in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


_CatalogDumper.add_representer(list, _represent_list)


def entries_to_yaml(entries: List[Dict[str, Any]]) -> str:
    """A ``models:`` YAML document of catalog entries, ready to paste into
    llm_models.yaml (each entry goes to its place in its provider's block)."""
    ordered = [{k: e[k] for k in ENTRY_FIELDS if k in e} for e in entries]
    return yaml.dump(
        {"models": ordered},
        Dumper=_CatalogDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=4096,
    )


def _extension_package_names() -> List[str]:
    """The configured extension packages, in order (``BENGER_EXTENSIONS``)."""
    try:
        from extension_registry import configured_names
    except ImportError:  # /shared not on sys.path (bare script run)
        return ["benger_extended"]
    return configured_names()


def _extension_yaml_path(package_name: str) -> Optional[Path]:
    """Resolve the model YAML path of one package, if it provides one."""
    try:
        ext = importlib.import_module(package_name)
    except ImportError:
        return None
    getter = getattr(ext, "get_llm_models_yaml_path", None)
    if not getter:
        return None
    try:
        path = getter()
    except Exception:
        logger.exception("%s.get_llm_models_yaml_path() raised; ignoring", package_name)
        return None
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        logger.warning("%s declared %s but it does not exist; ignoring", package_name, p)
        return None
    return p


def _extension_yaml_paths() -> List[Path]:
    """The extension packages' model YAMLs, in package order."""
    paths: List[Path] = []
    for name in _extension_package_names():
        path = _extension_yaml_path(name)
        if path is not None and path not in paths:
            paths.append(path)
    return paths


def load_catalog() -> CatalogLoadResult:
    """Load and merge the model catalog.

    Returns a CatalogLoadResult with the merged model list and a content
    hash that callers can use to gate "did anything change since last seed".
    """
    sources: List[str] = []
    raw_chunks: List[bytes] = []
    by_id: Dict[str, Dict[str, Any]] = {}

    for path in [PLATFORM_YAML, *_extension_yaml_paths()]:
        sources.append(str(path))
        raw_chunks.append(path.read_bytes())
        data = _load_yaml_file(path)
        for m in data["models"]:
            validate_entry(m, str(path))
            by_id[m["id"]] = m  # later sources override

    if not by_id:
        raise RuntimeError(f"No models found in {PLATFORM_YAML}")

    models = list(by_id.values())
    h = hashlib.sha256(b"\n--\n".join(raw_chunks)).hexdigest()
    return CatalogLoadResult(models=models, content_hash=h, sources=sources)
