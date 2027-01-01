# LLM cost: prompt caching, cache-aware pricing and the batch execution mode

Three things keep the cost of model calls down and the recorded `cost_usd`
right: the prompt builders put what stays the same before what changes, the
Anthropic service marks that start as cacheable, every call is priced with
its cache reads, cache writes and long-context tier, and evaluation and
generation runs can opt into the providers' Batch APIs.

## Cost of a call

Every provider service records the call's usage as `prompt_tokens` (all
input tokens, cached ones included), `completion_tokens`, `total_tokens`, and
when the provider reports them `reasoning_tokens`, `cached_input_tokens`
(read from the prompt cache) and `cache_write_input_tokens` (written to it).
`ai_services/usage_tokens.py` reads them from OpenAI (Chat Completions and
Responses API), Anthropic, Google and DeepInfra usage. Anthropic's own
`input_tokens` leaves the cached tokens out; the service adds them back so
`prompt_tokens` means the same for every provider.

`metadata.cost_usd` is `provider_capabilities.usage_cost` of that usage, from
the catalog prices in `services/shared/seeds/llm_models.yaml`
([llm-model-catalog.md](../llm-model-catalog.md)):

- plain input at `input_cost_per_million`, cache reads at
  `pricing.cached_input_cost_per_million`, cache writes at
  `pricing.cache_write_cost_per_million` (both default to the input price);
- the output the call generated, Gemini's thinking tokens included (they bill
  as output but are not part of its `completion_tokens`);
- above `pricing.long_context.threshold_tokens` input tokens the whole request
  at the long-context rates (OpenAI's GPT-5.4 and later above 272K, Gemini
  3.1 Pro above 200K, Claude Haiku 5.5 above 100K);
- half of all that for a call answered through a Batch API.

Every provider service records `cost_usd`; the base response builder prices
the answers of services that do not price themselves (OpenAI, Grok, Mistral,
Cohere). Judge rows keep `cost_usd`, `execution_mode` and the cache counts
in their `call_metadata`.

## Prompt caching

OpenAI, Gemini 2.5 and later, and DeepInfra cache identical prompt prefixes
on their own; Anthropic caches only up to the `cache_control` breakpoints a
request sets. Only a start that is the same from call to call can be a hit,
so:

- The platform's default judge templates (`SINGLE_EVALUATION_PROMPT`, the
  text, choices, span and numeric templates, the pairwise template) put the
  answer under assessment after the case, the reference, the criterion and
  the rubric; only the instructions follow it.
- The judges pass that start to the provider service as `cache_prefix`. They
  find it by rendering the template a second time with stand-ins for the
  answer and its fields (`ai_services/prompt_cache.invariant_prefix`), so a
  stored template is never changed and no answer text is ever part of it.
  Generation passes the instruction text before the first task field.
- The Anthropic service sends a long system prompt and the prefix as cached
  text blocks. The text sent is the same, split into blocks at the
  breakpoint, so the answer does not change. Prompts under about 1,000 tokens
  keep their plain shape (Anthropic would not cache them anyway).

What stays as it was, because published studies rely on it: stored project
templates (LEXam_DE, the EMNLP benchmark's Grundprinzipien prompts), the
fixed judge system prompt, the blocks the rubric lane appends after the
answer (Korrekturhinweise, closing rules), the Falllösung judge (in the
extension package) and the generation prompts.

## Batch execution mode

An evaluation run (`POST /api/evaluations/run`) or a generation job
(`POST /api/generation-tasks/projects/{id}/generate`) with
`"execution_mode": "batch"` sends its OpenAI and Anthropic calls through the
providers' Batch APIs, at half the price, answered within 24 hours. The
default is `realtime`. Batch mode never applies to a grading on submit, the
cells of submitted answers in a run, or a re-grade (`outdated_only`, which
refuses it); other providers in a batch run answer in real time.

How it runs (`services/shared/provider_batches.py`):

1. The cells and trials run as always. A provider call records its request
   as a `pending` row in `provider_batch_requests` instead of being sent; the
   cell skips that judge and finishes the rest, a trial ends there.
2. The beat sweep `tasks.sweep_provider_batches` (every two minutes, on the
   `maintenance` queue) submits the pending requests of a provider, key and
   model as one job, polls the jobs, and stores each answer or why there is
   none on its row.
3. Once every call of a cell or trial has ended, the sweep sends it again: a
   run's cells as one chord into `finalize_evaluation_run`, a job's trials
   one by one. Each call now reads its answer (or fails like a failed live
   call), and a call the cell makes only now is the next round.

The run stays `running` while a call waits; `finalize_evaluation_run` leaves
it running until no call of the run is open. A paused run keeps its answers
and its resume reads them; a cancelled run's waiting calls are not
submitted. Each answer records `execution_mode: "batch"` and
`provider_batch_id` in its metadata. The API key a call would have used is
stored encrypted with the request until the job is submitted, then on the
job until it has ended. A job the provider refuses for good (a revoked key,
a missing permission, an invalid request, an unknown model or file, an
OpenAI account out of credit) or whose stored key cannot be read fails its
calls like a failed live call; a rate limit, a server error or a lost
connection is tried again on the next sweep. A job's creation that got no
answer (a timeout, a lost connection) is looked up at the provider after 15
minutes instead: a job found there is read like any other, so no call is
paid for twice, and calls with no job go back to waiting. A lookup the
provider refuses for good (as above) fails the calls at once; calls whose
lookup keeps failing for another reason, or whose Anthropic job it cannot
tell apart from another job with the same request count, fail after 24
hours. A job holds at most 2,000
requests, 100 MB and an estimated 2,000,000 tokens (body bytes / 3 plus the
output limit). A job OpenAI fails over the organization's enqueued-token
limit (`token_limit_exceeded`) puts its calls back to waiting; they are
submitted again after 30 minutes, doubling each time, in jobs whose token
cap is halved with every such failure (down to one request per job), and
fail after five such tries. Anthropic reports a full queue as a rate limit on submission.
The waiting calls of a run that ended are canceled and its answers dropped,
so a resumed or retried run asks for them again.
Once a run has ended, its rows are dropped seven days after each call ended;
a running or paused run keeps all of them.
