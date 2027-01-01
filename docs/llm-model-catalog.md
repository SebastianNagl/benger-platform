# LLM model catalog

Every model the platform offers is a catalog model: a row of `llm_models`
with `is_official = true`. It lists in every model picker, the cost estimate
prices it, and generation, LLM judges and grading-sheet generation call it
with the user's or the organization's stored key of its provider. A catalog
model comes from one of two sources:

| Source | Where it is written | When it applies |
|---|---|---|
| `yaml` | `services/shared/seeds/llm_models.yaml` (plus an overlay package's YAML) | with the release that ships it: the seed runs at API start, or on `POST /api/admin/llm-models/reseed` |
| `api` | `POST /api/admin/llm-models/models` (superadmin) | at once, without a release |

The YAML stays the single source of truth for what the platform ships. The
API covers the time between a provider releasing a model and the next
catalog release: a superadmin adds the model, the organization's existing
provider key pays for it, and the next catalog PR moves the entry into the
YAML.

User-registered models ("Custom", `POST /api/custom-models/`) are a
different thing: they call an OpenAI-compatible endpoint of their own with a
credential stored for that model, never an organization's provider key.

## Catalog entry

An entry has the same fields whether it is written in the YAML or sent to
the API, and both go through the same validation
(`seeds/llm_models_loader.entry_errors`):

| Field | Required | Notes |
|---|---|---|
| `id` | yes | the provider's API model id, sent as `model` with every call (for example `Qwen/Qwen4-35B-A3B`); no whitespace; the prefix `custom-` is reserved for user-registered models |
| `name` | yes | display name in the pickers |
| `description` | no | one line: release, context window, deprecation notes |
| `provider` | yes | `OpenAI`, `Anthropic`, `Google`, `Grok`, `Mistral`, `Cohere` or `DeepInfra`, spelled exactly so (`deepinfra` or `xai` is refused); calls spend the key of this provider |
| `model_type` | yes | `chat` |
| `capabilities` | yes | list, for example `[text-generation, reasoning, multimodal]` |
| `is_active` | yes | `false` hides the model and refuses new runs; results keep their model |
| `input_cost_per_million`, `output_cost_per_million` | no | USD per million tokens, used by the cost estimate and the cost recorded per generation |
| `pricing` | no | prices beside the base ones, with `source` and `retrieved`: `cached_input_cost_per_million` (input read from the provider's prompt cache), `cache_write_cost_per_million` (input written to it, Anthropic's 5-minute price), and `long_context` (`threshold_tokens`, `input_multiplier`, `output_multiplier`: above the threshold the provider bills the whole request at the higher rates). Without a price, cache reads and writes bill as plain input. The cost of every call (`provider_capabilities.calculate_cost`) uses them, and the Batch API discount (50 % on OpenAI and Anthropic) on top |
| `default_config` | no | for example `reasoning_config`, the thinking control of the picker |
| `constraints` | no | parameter constraints (`temperature`, `max_tokens`, `seed.supported`, `unsupported_params`, ...), see [model-parameter-constraints.md](model-parameter-constraints.md). `max_tokens.max` is the provider's documented output limit per request: a generation asking for more is refused, judges clamp to it and a cut-off answer is raised at most to it, so it must be a positive integer and the entry's `max_tokens` default and every `recommended_parameters` mode must fit under it; without it the limit is unknown |
| `recommended_parameters` | no | provider-recommended values with `provenance` |

Any other field is refused.

## Adding a model through the API

All routes need a superadmin: a browser session or a personal access key of
a superadmin with the scope `admin:platform` (any other caller gets `403`).
Every change is written to the API log: the model, the action (`create`,
`update`, `deactivate`, `reactivate`), the user, whether it came through a
session or an access key (key prefix only) and the changed field names.

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/admin/llm-models/models` | every catalog model with its `source`; filters `source=api\|yaml`, `is_active`, `provider` (one of the spellings above) |
| `POST` | `/api/admin/llm-models/models` | add a model (body: a catalog entry); `201` |
| `GET` | `/api/admin/llm-models/models/{model_id}` | one model; ids may contain a slash |
| `PATCH` | `/api/admin/llm-models/models/{model_id}` | change fields of a model added through the API; `{"is_active": false}` deactivates it, `true` reactivates it; `null` clears an optional field |
| `GET` | `/api/admin/llm-models/export` | the models added through the API as YAML entries (`model_id=` to pick some) |

Errors: `422 invalid_catalog_entry` with the list of `errors`, `409
model_exists` (with the `source` of the existing row), `409
model_in_yaml_catalog` (the YAML lists the id but has not been seeded yet:
reseed), `409 catalog_model_managed_by_yaml` (a YAML model is changed in the
YAML) and `404 model_not_found`.

Example: add a DeepInfra model that the organizations' stored DeepInfra keys
then pay for.

```bash
curl -X POST "$BENGER/api/admin/llm-models/models" \
  -H "Authorization: Bearer $BENGER_KEY" -H "Content-Type: application/json" \
  -d '{
    "id": "example-org/Example-Model-35B",
    "name": "Example Model 35B",
    "description": "Open-weight MoE, 35B / 3B active, 1M context",
    "provider": "DeepInfra",
    "capabilities": ["text-generation", "reasoning"],
    "input_cost_per_million": 0.2,
    "output_cost_per_million": 1.2,
    "constraints": {"seed": {"supported": true}}
  }'
```

The API process sees a change at once; workers and other API processes read
the models added through the API from the database and refresh their copy
within a minute (`ai_services/provider_capabilities.py`), so start a run on a
new model a minute after adding it.

## Precedence with the YAML

- A reseed (startup or `POST /reseed`) never changes or deactivates a model
  added through the API while the YAML does not list its id. The reseed
  response counts them in `api_added_models`.
- The API refuses ids the YAML lists and changes only the models it added.
- Once the YAML lists the same id, the next seed writes the YAML entry over
  the row and it becomes a YAML model (`source: yaml`). That is how a model
  moves into the catalog for good: `GET /export`, paste each entry at its
  place in its provider's block of the YAML (newest and most capable first),
  open the catalog PR.
- The drift check (`scripts/check_model_catalog_drift.py`, the Model Catalog
  Drift workflow and `make check-model-drift`) lists models added through the
  API under `api_added` and does not count them as drift.
- Models added through the API are listed after the YAML models in the
  pickers until they move into the YAML.

## Keeping the YAML current

When a provider releases, reprices or retires models, update the YAML
against the provider's official model list and pricing page (and DeepInfra's
`https://api.deepinfra.com/v1/openai/models`), and record the date checked
in the entry's `recommended_parameters.provenance.retrieved`. Never delete an
entry: set `is_active: false` and name the replacement in the description,
and add a migration that points saved model references at the replacement
(see migrations 161, 162 and 180), since the platform refuses inactive
models.
