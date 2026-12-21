# Tool calling through the model services

The provider services in `services/shared/ai_services/` can let a model call
tools over several turns. Code that needs this (an overlay's agentic flow,
for example) uses the services it already resolves through
`user_aware_ai_service`, so a tool conversation follows the same key rules,
billing, token counting, retries, request capture, job deadline and test-mode
replies as every other model call. Do not call a provider SDK directly for
tools: that bypasses all of these.

Supported: OpenAI (Chat Completions, and the Responses API for the `*-pro`
models), Anthropic, Google Gemini, DeepInfra, xAI, Mistral, Cohere and custom
OpenAI-compatible endpoints.

## One turn is one `generate` call

A tool-calling turn is an ordinary `generate` call with three extra keyword
arguments:

```python
response = service.generate(
    prompt="What does section 1 say?",
    system_prompt="You answer questions about statutes.",
    model_name="claude-sonnet-4-5",
    tools=[{
        "name": "lookup_statute",
        "description": "Return the text of a statute section.",
        "parameters": {                      # JSON Schema, type "object"
            "type": "object",
            "properties": {"section": {"type": "string"}},
            "required": ["section"],
        },
    }],
    tool_choice="auto",                      # "required", "none", {"name": ...}
    continuation=[],                         # the conversation so far
)
```

The response has the usual fields (`content`, `usage`, `metadata` with
`cost_usd`, `success`, `error`) plus:

- `tool_calls`: `[{"id", "name", "arguments"}]`, with `arguments` a dict.
  Empty when the model answered in text. Arguments the model wrote as invalid
  JSON come back as `{}` with the raw text in `arguments_error`.
- `assistant_turn`: the model's turn, ready to append to `continuation`.

`metadata` also records `tool_choice` and `tools_offered`. The next call
sends the whole conversation in `continuation`: the assistant turn, then one
`tool` turn per call:

```python
continuation = [
    response["assistant_turn"],
    {"role": "tool", "tool_call_id": call["id"], "name": call["name"],
     "content": "Section 1: ...", "is_error": False},
]
```

Turns in `continuation` have one of three shapes: `{"role": "user",
"content"}`, `{"role": "assistant", "content", "tool_calls",
"provider_state"}` and `{"role": "tool", "tool_call_id", "name", "content",
"is_error"}`. Each `tool` turn must answer a call of the assistant turn before
it. A malformed request raises `ValueError` before anything is sent.

`provider_state` is opaque JSON that a provider needs back unchanged: the
thinking blocks of an Anthropic turn, the parts of a Gemini turn (Gemini 3
refuses a function call sent back without its thought signature) and the
output items of a Responses API turn. Keep `assistant_turn` as it is; a
conversation stored as JSON can be continued later.

A call without `tools` behaves exactly as before: `continuation` keeps its
user and assistant turns, and the response has no `tool_calls` key.

## The loop helper

`ai_services.tool_calls.run_tool_loop` runs a conversation until the model
answers without calling a tool:

```python
from ai_services.tool_calls import Tool, ToolError, run_tool_loop

def lookup(arguments):
    text = statutes.get(arguments["section"])
    if text is None:
        raise ToolError("No such section.")   # goes back to the model
    return text                               # non-strings go back as JSON

result = run_tool_loop(
    service, prompt, [Tool("lookup_statute", "Return ...", schema, lookup)],
    model_name=model, system_prompt=system, max_turns=8, max_tokens=4000,
)
result.stop_reason   # "answer", "error" (responses[-1] failed) or "max_turns"
result.content       # the final answer
result.turns         # the conversation, to store or continue
result.usage, result.cost_usd   # all calls together
```

`tool_choice` applies to the first turn only; later turns are `"auto"`. Calls
of one turn run in order. A handler that raises `ToolError` or any other
`Exception` produces an error result for the model; a `BaseException` (a
worker's time limit) ends the loop.

## Counting, billing and deadlines

Because every turn goes through `generate`, a wrapper around a service's
`generate` (a job's call counter, its soft deadline, request capture) sees
each turn as one call with its own `usage`. Pass the service exactly as the
caller resolved and wrapped it; `run_tool_loop` calls nothing else on it.
Single-turn calls and their cost accounting are unchanged.

## Test mode

With `E2E_TEST_MODE=true` a tool-calling turn makes no request. Before any
tool result it calls the named tool (or the first one) with arguments that
fill the required parameters; after a tool result, or with `tool_choice`
`"none"`, it answers `CANNED_ANSWER`. A loop therefore ends after two turns.

## Provider notes

- Custom endpoints: tools go out as the OpenAI `tools` field (vLLM needs
  `--enable-auto-tool-choice` and a tool-call parser). An endpoint without
  tool support answers with its own HTTP error (vLLM: 400), which comes back
  as a failed response; `run_tool_loop` then stops with `stop_reason`
  `"error"`.
- Cohere has no `auto` value (none is sent) and no named choice: a named tool
  is forced by offering only that tool with `REQUIRED`.
- Anthropic rejects a forced tool (`"required"`, `{"name": ...}`) together
  with extended thinking; the error comes back as a failed response.
- Gemini models before Gemini 3 name no call id; the calls get `call_1`,
  `call_2`, ... and the replayed parts carry them.
- `generate_structured` takes no tools.
