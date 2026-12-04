"""The catalog entry helpers of seeds/llm_models_loader and the runtime
overlay of ai_services/provider_capabilities.

* ``entry_errors``: the one validation of a catalog entry, used by the YAML
  loader and by the superadmin catalog API; the real YAML passes it.
* ``entries_to_yaml``: the export writes entries that load back unchanged,
  in the YAML's style.
* Provider spellings: the YAML spelling, the key and the registry names.
* The runtime overlay: models added through the API answer cost, seed
  support, reasoning knob and provider lookups after the YAML, an id the YAML
  lists always resolves from the YAML, and the copy refreshes after its TTL.
"""

from __future__ import annotations

import pytest
import yaml

from ai_services import provider_capabilities as pc
from seeds.llm_models_loader import (
    CATALOG_PROVIDERS,
    canonical_provider,
    entries_to_yaml,
    entry_errors,
    load_catalog,
    provider_key,
    validate_entry,
)


def _entry(**overrides):
    entry = {
        "id": "vendor/model-1",
        "name": "Model 1",
        "provider": "DeepInfra",
        "model_type": "chat",
        "capabilities": ["text-generation"],
        "is_active": True,
    }
    entry.update(overrides)
    return entry


class TestEntryErrors:
    def test_every_entry_of_the_real_yaml_is_valid(self):
        for model in load_catalog().models:
            assert entry_errors(model) == [], model["id"]

    def test_minimal_entry_is_valid(self):
        assert entry_errors(_entry()) == []

    @pytest.mark.parametrize(
        "entry,fragment",
        [
            ({"id": "x"}, "missing required fields"),
            (_entry(extra=1), "unknown fields: ['extra']"),
            (_entry(id=""), "'id' must be a non-empty string"),
            (_entry(id="a b"), "whitespace"),
            (_entry(id="custom-1"), "reserved 'custom-' prefix"),
            (_entry(name=""), "'name' must be a non-empty string"),
            (_entry(model_type=None), "'model_type' must be a non-empty string"),
            (_entry(description=3), "'description' must be a string"),
            (_entry(provider="OpenRouter"), "unknown provider"),
            (_entry(provider="Custom"), "unknown provider"),
            (_entry(capabilities="text-generation"), "'capabilities' must be a list"),
            (_entry(capabilities=[1]), "'capabilities' must be a list"),
            (_entry(is_active="yes"), "'is_active' must be true or false"),
            (_entry(input_cost_per_million=-0.1), "'input_cost_per_million' must be a number >= 0"),
            (_entry(output_cost_per_million=True), "'output_cost_per_million' must be a number >= 0"),
            (_entry(constraints=[]), "'constraints' must be a mapping"),
            ("not a mapping", "entry must be a mapping"),
        ],
    )
    def test_invalid_entries(self, entry, fragment):
        errors = entry_errors(entry)
        assert any(fragment in e for e in errors), errors

    def test_validate_entry_names_the_source(self):
        with pytest.raises(ValueError, match=r"^src: model 'custom-1': .*custom-"):
            validate_entry(_entry(id="custom-1"), "src")


class TestProviders:
    @pytest.mark.parametrize(
        "spelling,key",
        [
            ("DeepInfra", "deepinfra"),
            ("deepinfra", "deepinfra"),
            (" OpenAI ", "openai"),
            ("Grok (xAI)", "grok"),
            ("xai", "grok"),
            ("Mistral AI", "mistral"),
            ("mistralai", "mistral"),
            ("custom", None),
            ("openrouter", None),
            (None, None),
        ],
    )
    def test_provider_key(self, spelling, key):
        assert provider_key(spelling) == key

    def test_canonical_spelling_is_the_yaml_one(self):
        used = {m["provider"] for m in load_catalog().models}
        assert used <= set(CATALOG_PROVIDERS.values())
        assert canonical_provider("deepinfra") == "DeepInfra"
        assert canonical_provider("Grok (xAI)") == "Grok"
        assert canonical_provider("nope") is None

    def test_every_catalog_provider_has_capabilities_and_a_key_service(self):
        assert set(CATALOG_PROVIDERS) <= set(pc.PROVIDER_CAPABILITIES)


class TestEntriesToYaml:
    def test_the_whole_catalog_round_trips(self):
        models = load_catalog().models
        text = entries_to_yaml(models)
        assert yaml.safe_load(text)["models"] == models

    def test_yaml_style(self):
        text = entries_to_yaml(
            [_entry(constraints={"seed": {"supported": False}}, input_cost_per_million=0.5)]
        )
        assert text.startswith("models:\n  - id: vendor/model-1\n    name: Model 1\n")
        assert "    capabilities: [text-generation]\n" in text
        assert "    constraints:\n      seed:\n        supported: false\n" in text


class TestRuntimeOverlay:
    RUNTIME = {
        "zz-runtime": {
            **_entry(id="zz-runtime"),
            "input_cost_per_million": 1.0,
            "output_cost_per_million": 4.0,
            "constraints": {"seed": {"supported": True}},
            "default_config": {
                "reasoning_config": {
                    "parameter": "reasoning_effort",
                    "type": "select",
                    "values": ["low", "high"],
                    "default": "low",
                }
            },
        }
    }

    @pytest.fixture(autouse=True)
    def overlay(self, monkeypatch):
        calls = []

        def load():
            calls.append(1)
            return dict(self.RUNTIME)

        monkeypatch.setattr(pc, "_load_runtime_entries_from_db", load)
        pc.reload_capability_caches()
        yield calls
        pc.reload_capability_caches()

    def test_lookups_find_the_runtime_model(self):
        assert pc.get_model_cost("deepinfra", "zz-runtime") == pc.ModelCost(input=1.0, output=4.0)
        assert pc.get_model_cost("DeepInfra", "zz-runtime") is not None
        assert pc.get_model_cost("openai", "zz-runtime") is None
        assert pc.model_supports_seed("deepinfra", "zz-runtime") is True
        assert pc.model_reasoning_config("zz-runtime")["parameter"] == "reasoning_effort"
        assert pc.get_provider_from_model("zz-runtime") == "deepinfra"
        assert pc.get_provider_from_model("ZZ-RUNTIME") == "deepinfra"

    def test_the_yaml_wins_for_an_id_it_lists(self, monkeypatch):
        yaml_model = next(
            m for m in load_catalog().models if m.get("input_cost_per_million") is not None
        )
        shadow = {
            **self.RUNTIME["zz-runtime"],
            "id": yaml_model["id"],
            "provider": yaml_model["provider"],
            "input_cost_per_million": 999.0,
        }
        monkeypatch.setattr(pc, "_load_runtime_entries_from_db", lambda: {shadow["id"]: shadow})
        pc.reload_capability_caches()
        cost = pc.get_model_cost(yaml_model["provider"].lower(), yaml_model["id"])
        assert cost.input == float(yaml_model["input_cost_per_million"])

    def test_custom_ids_never_reach_the_overlay(self, overlay):
        assert pc.get_provider_from_model("custom-1234") == "custom"
        assert overlay == []

    def test_the_copy_refreshes_after_its_ttl(self, overlay, monkeypatch):
        pc.get_model_cost("deepinfra", "zz-runtime")
        pc.get_model_cost("deepinfra", "zz-runtime")
        assert len(overlay) == 1
        monkeypatch.setattr(pc, "_RUNTIME_ENTRIES_LOADED_AT", -1e9)
        pc.get_model_cost("deepinfra", "zz-runtime")
        assert len(overlay) == 2

    def test_an_unreadable_database_keeps_the_last_copy(self, monkeypatch):
        assert pc.get_model_cost("deepinfra", "zz-runtime") is not None

        def broken():
            raise RuntimeError("no database")

        monkeypatch.setattr(pc, "_load_runtime_entries_from_db", broken)
        monkeypatch.setattr(pc, "_RUNTIME_ENTRIES_LOADED_AT", -1e9)
        assert pc.get_model_cost("deepinfra", "zz-runtime") is not None

        pc.reload_capability_caches()
        assert pc.get_model_cost("deepinfra", "zz-runtime") is None
