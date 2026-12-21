"""
Shared AI services module.
Contains base implementations of AI service integrations used by both API and Workers.

Every name below is loaded on first use (PEP 562). The provider services pull
in their SDKs (openai, anthropic, google-genai, cohere, mistral, aiohttp,
cryptography), which cost about 3.5 CPU-seconds and 100 MiB per process. Celery
beat, the CLI (``celery call``, ``celery inspect``) and pools that never call a
model import this package only for its light helpers, so they no longer pay for
the SDKs. Worker pools that do call models preload them before forking (see
``worker_celery``), so their children share one copy.
"""

import importlib
import sys
import types

# Exported name -> submodule that defines it.
_EXPORTS = {
    "BaseAIService": "base_service",
    "Attachment": "attachments",
    "UnsupportedAttachmentError": "attachments",
    "generate_with_attachments": "attachments",
    "service_supports_attachments": "attachments",
    # Multi-turn tool calling (see tool_calls)
    "Tool": "tool_calls",
    "ToolError": "tool_calls",
    "ToolLoopResult": "tool_calls",
    "ToolCallsUnsupportedError": "tool_calls",
    "run_tool_loop": "tool_calls",
    "OpenAIService": "openai_service",
    "AnthropicService": "anthropic_service",
    "GoogleService": "google_service",
    "DeepInfraService": "deepinfra_service",
    "GrokService": "grok_service",
    "MistralService": "mistral_service",
    "CohereService": "cohere_service",
    "user_aware_ai_service": "user_aware_ai_service",
    "generate_json_schema_from_label_config": "schema_generator",
    "generate_format_instructions": "schema_generator",
    "extract_field_names": "schema_generator",
    # Provider capabilities
    "PROVIDER_CAPABILITIES": "provider_capabilities",
    "StructuredOutputMethod": "provider_capabilities",
    "get_provider_capability": "provider_capabilities",
    "supports_feature": "provider_capabilities",
    "get_structured_output_method": "provider_capabilities",
    "get_model_cost": "provider_capabilities",
    "get_temperature_range": "provider_capabilities",
    "get_all_providers": "provider_capabilities",
    "get_providers_with_guaranteed_json": "provider_capabilities",
    "get_providers_with_seed_support": "provider_capabilities",
    "calculate_cost": "provider_capabilities",
    "get_provider_summary": "provider_capabilities",
    # Response validation
    "ResponseValidator": "response_validator",
    "ValidationResult": "response_validator",
    "validate_structured_response": "response_validator",
}

# The provider services and the resolver that builds them: the modules whose
# import loads the provider SDKs. ``preload_providers`` imports exactly these.
PROVIDER_MODULES = (
    "openai_service",
    "anthropic_service",
    "google_service",
    "deepinfra_service",
    "grok_service",
    "mistral_service",
    "cohere_service",
    "openai_compatible_service",
    "user_aware_ai_service",
)

__all__ = list(_EXPORTS)

# No module __dir__ listing the lazy names: tools that walk dir() of every loaded
# module and getattr each name (freezegun does on every start) would import all
# the SDKs. dir() shows what is loaded; __all__ names everything.


def __getattr__(name):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module_name}", __name__), name)
    globals()[name] = value
    return value


_RESOLVER = "user_aware_ai_service"
_NO_OVERRIDE = object()
_resolver_override = _NO_OVERRIDE


class _AIServicesModule(types.ModuleType):
    """The per-user resolver instance shares its name with the submodule that
    defines it, and importing a submodule binds it on the package. This
    property keeps ``ai_services.user_aware_ai_service`` the instance however
    the submodule gets imported."""

    @property
    def user_aware_ai_service(self):
        if _resolver_override is not _NO_OVERRIDE:
            return _resolver_override
        submodule = importlib.import_module(f".{_RESOLVER}", __name__)
        return getattr(submodule, _RESOLVER)

    @user_aware_ai_service.setter
    def user_aware_ai_service(self, value):
        global _resolver_override
        if value is sys.modules.get(f"{__name__}.{_RESOLVER}"):
            return
        _resolver_override = value

    @user_aware_ai_service.deleter
    def user_aware_ai_service(self):
        global _resolver_override
        _resolver_override = _NO_OVERRIDE


sys.modules[__name__].__class__ = _AIServicesModule


def preload_providers():
    """Import every provider service and its SDK now instead of on first use.

    Raises ImportError when one of them cannot be imported.
    """
    for module_name in PROVIDER_MODULES:
        importlib.import_module(f".{module_name}", __name__)
