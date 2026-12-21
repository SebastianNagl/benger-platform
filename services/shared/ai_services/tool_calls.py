"""Multi-turn tool calling through the provider services.

A tool call is one more ``generate`` call: the caller passes the tools the
model may call (``tools``), optionally which one it must call
(``tool_choice``), and the conversation so far (``continuation``, which
may now hold tool calls and their results). Every provider service answers
in the same shape as a plain ``generate``, plus:

* ``tool_calls``: the calls the model asked for, ``[{"id", "name",
  "arguments"}]`` (``arguments`` a dict), empty when it answered in text;
* ``assistant_turn``: the model's turn as a ``continuation`` entry, to be
  sent back unchanged with the next call.

A turn goes through ``generate`` on purpose: whatever wraps a service's
``generate`` (a proxy that counts a job's calls and tokens and stops it at
its deadline, request capture, the retry and error handling of the
provider, the canned replies of the test mode) covers every tool-calling
turn the same way, and each turn's ``usage`` and ``metadata.cost_usd`` are
those of one call. :func:`run_tool_loop` runs the whole conversation.

The provider-neutral shapes (one per role in ``continuation``)::

    {"role": "user", "content": str}
    {"role": "assistant", "content": str,
     "tool_calls": [{"id": str, "name": str, "arguments": dict}],
     "provider_state": {...}}            # opaque, see below
    {"role": "tool", "tool_call_id": str, "name": str, "content": str,
     "is_error": bool}

A tool is ``{"name", "description", "parameters"}`` with ``parameters`` a
JSON Schema object. ``tool_choice`` is ``"auto"`` (the default),
``"required"`` (some tool), ``"none"`` or ``{"name": <tool>}``.

``provider_state`` holds what a provider needs back verbatim to continue
its own conversation: Anthropic's thinking blocks (with their signatures),
Gemini's parts (whose thought signatures Gemini 3 requires on a function
call it is sent back) and the output items of OpenAI's Responses API. It is
JSON, so a conversation can be stored; another provider ignores it and
reads the neutral fields.

See ``docs/development/tool-calling.md``.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .base_service import continuation_turns

logger = logging.getLogger(__name__)

#: Tool names every supported provider accepts: OpenAI and Anthropic allow
#: ``[a-zA-Z0-9_-]{1,64}``, Gemini wants a letter or underscore first.
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

#: The ``tool_choice`` values besides ``{"name": <tool>}``.
TOOL_CHOICES = ("auto", "required", "none")

#: What a tool-calling turn answers in test mode when it gives its final
#: answer (see :func:`canned_reply`).
CANNED_ANSWER = "Mock tool-calling answer for E2E testing."

_EMPTY_PARAMETERS: Dict[str, Any] = {"type": "object", "properties": {}}


@dataclass(frozen=True)
class ToolRequest:
    """The tool-calling part of one ``generate`` call, validated."""

    #: ``[{"name", "description", "parameters"}]``.
    tools: List[Dict[str, Any]]
    #: ``"auto"``, ``"required"``, ``"none"`` or ``{"name": <tool>}``.
    choice: Any
    #: The ``continuation`` turns in the neutral shapes.
    turns: List[Dict[str, Any]]

    @property
    def forced_name(self) -> Optional[str]:
        """The tool ``tool_choice`` names, if it names one."""
        return self.choice["name"] if isinstance(self.choice, dict) else None

    def metadata(self) -> Dict[str, Any]:
        """What the response metadata records of the request."""
        return {
            "tool_choice": self.choice,
            "tools_offered": [tool["name"] for tool in self.tools],
        }


# ------------------------------------------------------------------ request


def _normalized_tool(index: int, tool: Any) -> Dict[str, Any]:
    if not isinstance(tool, Mapping):
        raise ValueError(f"tools[{index}] must be a dict with a name")
    name = tool.get("name")
    if not isinstance(name, str) or not TOOL_NAME_PATTERN.match(name):
        raise ValueError(
            f"tools[{index}].name must match {TOOL_NAME_PATTERN.pattern}, got {name!r}"
        )
    description = tool.get("description") or ""
    if not isinstance(description, str):
        raise ValueError(f"tools[{index}].description must be a string")
    parameters = tool.get("parameters")
    if parameters is None:
        parameters = dict(_EMPTY_PARAMETERS)
    if not isinstance(parameters, Mapping) or parameters.get("type") != "object":
        raise ValueError(
            f"tools[{index}].parameters must be a JSON Schema with type 'object'"
        )
    return {"name": name, "description": description, "parameters": dict(parameters)}


def _normalized_choice(choice: Any, names: Sequence[str]) -> Any:
    if choice is None:
        return "auto"
    if isinstance(choice, str) and choice in TOOL_CHOICES:
        return choice
    if isinstance(choice, Mapping) and set(choice) == {"name"}:
        if choice["name"] not in names:
            raise ValueError(f"tool_choice names an unknown tool: {choice['name']!r}")
        return {"name": choice["name"]}
    raise ValueError(
        f"tool_choice must be one of {TOOL_CHOICES} or {{'name': <tool>}}, got {choice!r}"
    )


def _text(value: Any) -> str:
    """A turn's text: strings as they are, anything else as JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _normalized_call(where: str, call: Any) -> Dict[str, Any]:
    if not isinstance(call, Mapping):
        raise ValueError(f"{where} must be a dict")
    call_id, name = call.get("id"), call.get("name")
    if not isinstance(call_id, str) or not call_id:
        raise ValueError(f"{where}.id must be a non-empty string")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{where}.name must be a non-empty string")
    arguments = call.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise ValueError(f"{where}.arguments must be a dict")
    return {"id": call_id, "name": name, "arguments": dict(arguments)}


def _normalized_turns(turns: Any) -> List[Dict[str, Any]]:
    if turns is None:
        return []
    if not isinstance(turns, (list, tuple)):
        raise ValueError("continuation must be a list of turns")
    normalized: List[Dict[str, Any]] = []
    #: Calls of the last assistant turn not answered yet.
    open_calls: Dict[str, str] = {}
    for index, turn in enumerate(turns):
        where = f"continuation[{index}]"
        if not isinstance(turn, Mapping):
            raise ValueError(f"{where} must be a dict")
        role = turn.get("role")
        if role == "user":
            normalized.append({"role": "user", "content": _text(turn.get("content"))})
            open_calls = {}
        elif role == "assistant":
            calls = [
                _normalized_call(f"{where}.tool_calls[{i}]", call)
                for i, call in enumerate(turn.get("tool_calls") or [])
            ]
            entry: Dict[str, Any] = {
                "role": "assistant",
                "content": _text(turn.get("content")),
                "tool_calls": calls,
            }
            state = turn.get("provider_state")
            if isinstance(state, Mapping) and state:
                entry["provider_state"] = dict(state)
            normalized.append(entry)
            open_calls = {call["id"]: call["name"] for call in calls}
        elif role == "tool":
            call_id = turn.get("tool_call_id")
            if call_id not in open_calls:
                raise ValueError(
                    f"{where}.tool_call_id {call_id!r} answers no call of the "
                    "assistant turn before it"
                )
            name = turn.get("name") or open_calls[call_id]
            normalized.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": _text(turn.get("content")),
                    "is_error": bool(turn.get("is_error")),
                }
            )
            del open_calls[call_id]
        else:
            raise ValueError(f"{where}.role must be user, assistant or tool, got {role!r}")
    return normalized


def tool_request(kwargs: Mapping[str, Any]) -> Optional[ToolRequest]:
    """The validated tool request of a ``generate`` call's keyword
    arguments, or None for a call without ``tools`` (a plain call, whose
    ``continuation`` keeps its old meaning). A malformed request raises
    ValueError: it is the caller's bug, not a provider failure."""
    tools = kwargs.get("tools")
    if not tools:
        if kwargs.get("tool_choice") not in (None, "auto", "none"):
            raise ValueError("tool_choice needs tools")
        return None
    if not isinstance(tools, (list, tuple)):
        raise ValueError("tools must be a list")
    normalized = [_normalized_tool(i, tool) for i, tool in enumerate(tools)]
    names = [tool["name"] for tool in normalized]
    if len(set(names)) != len(names):
        raise ValueError(f"tool names must be unique, got {names}")
    return ToolRequest(
        tools=normalized,
        choice=_normalized_choice(kwargs.get("tool_choice"), names),
        turns=_normalized_turns(kwargs.get("continuation")),
    )


# ----------------------------------------------------------------- response


def parse_arguments(raw: Any) -> Dict[str, Any]:
    """A call's arguments as the provider sent them (a JSON string or an
    object) as a dict. Arguments that are no JSON object come back as
    ``{}`` plus the raw text under ``tool_call["arguments_error"]`` (see
    :func:`tool_call`)."""
    if isinstance(raw, Mapping):
        return dict(raw)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, dict):
        raise ValueError("the arguments are no JSON object")
    return parsed


def tool_call(call_id: Any, name: Any, arguments: Any) -> Dict[str, Any]:
    """One call in the neutral shape. Arguments the model wrote as invalid
    JSON are kept as text in ``arguments_error``, so the caller can tell the
    model instead of failing the turn."""
    call: Dict[str, Any] = {"id": str(call_id or ""), "name": str(name or "")}
    try:
        call["arguments"] = parse_arguments(arguments)
    except (TypeError, ValueError):
        call["arguments"] = {}
        call["arguments_error"] = _text(arguments)
    return call


def with_call_ids(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``calls`` with an id on each: a provider that names none (older
    Gemini models) gets ``call_<n>``, unique within the turn."""
    for index, call in enumerate(calls):
        if not call["id"]:
            call["id"] = f"call_{index + 1}"
    return calls


def response_fields(
    content: str,
    calls: List[Dict[str, Any]],
    provider_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The top-level response fields of a tool-calling turn:
    ``tool_calls`` and ``assistant_turn``."""
    turn: Dict[str, Any] = {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in calls
        ],
    }
    if provider_state:
        turn["provider_state"] = provider_state
    return {"tool_calls": calls, "assistant_turn": turn}


def provider_state_of(turn: Mapping[str, Any], key: str) -> Any:
    """What ``turn.provider_state`` holds under ``key`` (None without it)."""
    state = turn.get("provider_state")
    return state.get(key) if isinstance(state, Mapping) else None


# --------------------------------------------- OpenAI chat-completions format


def chat_tools(request: ToolRequest) -> List[Dict[str, Any]]:
    """``tools`` of a chat-completions request (OpenAI, DeepInfra, xAI,
    Mistral, Cohere v2, custom endpoints)."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        }
        for tool in request.tools
    ]


def chat_tool_choice(request: ToolRequest) -> Any:
    """``tool_choice`` of a chat-completions request."""
    if request.forced_name:
        return {"type": "function", "function": {"name": request.forced_name}}
    return request.choice


def chat_tool_fields(request: Optional[ToolRequest]) -> Dict[str, Any]:
    """The request fields a chat-completions call adds for tools (none for
    a plain call)."""
    if request is None:
        return {}
    return {"tools": chat_tools(request), "tool_choice": chat_tool_choice(request)}


def chat_turns(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The neutral turns as chat-completions messages."""
    messages: List[Dict[str, Any]] = []
    for turn in turns:
        if turn["role"] == "user":
            messages.append({"role": "user", "content": turn["content"]})
        elif turn["role"] == "assistant":
            message: Dict[str, Any] = {"role": "assistant", "content": turn["content"]}
            if turn["tool_calls"]:
                # An assistant message that only calls tools has no text.
                message["content"] = turn["content"] or None
                message["tool_calls"] = [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        },
                    }
                    for call in turn["tool_calls"]
                ]
            messages.append(message)
        else:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": turn["tool_call_id"],
                    "content": turn["content"],
                }
            )
    return messages


def chat_continuation(
    request: Optional[ToolRequest], kwargs: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    """The chat-completions messages after the first user prompt: the tool
    conversation of a tool-calling turn, else the plain ``continuation``
    (``base_service.continuation_turns``)."""
    if request is None:
        return continuation_turns(kwargs)
    return chat_turns(request.turns)


def chat_response_fields(
    request: Optional[ToolRequest], content: str, message: Any
) -> Dict[str, Any]:
    """:func:`response_fields` of a chat-completions answer message; none
    for a plain call."""
    if request is None:
        return {}
    return response_fields(content, chat_tool_calls(message))


def chat_tool_calls(message: Any) -> List[Dict[str, Any]]:
    """The calls of a chat-completions answer message (a dict or an SDK
    object), in the neutral shape."""
    raw = message.get("tool_calls") if isinstance(message, Mapping) else getattr(
        message, "tool_calls", None
    )
    calls = []
    for item in raw or []:
        function = _field(item, "function")
        calls.append(
            tool_call(_field(item, "id"), _field(function, "name"), _field(function, "arguments"))
        )
    return with_call_ids(calls)


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


class ChatToolCallDeltas:
    """The tool calls of a streamed chat completion, put together from the
    deltas: each call arrives under its ``index``, its id and name with the
    first delta and its arguments in pieces (OpenAI, custom endpoints) or
    whole (Mistral). A delta with another id, or a whole call, under an index
    that already holds a call starts a new call (Mistral sends parallel calls
    whole, each under index 0)."""

    def __init__(self) -> None:
        self._calls: List[Dict[str, Any]] = []
        self._by_index: Dict[int, Dict[str, Any]] = {}

    def add(self, deltas: Any) -> None:
        for position, delta in enumerate(deltas or []):
            index = _field(delta, "index")
            if not isinstance(index, int):
                index = position
            call_id = _field(delta, "id")
            function = _field(delta, "function")
            arguments = _field(function, "arguments")
            call = self._by_index.get(index)
            if (
                call is None
                or (call_id and call["id"] and call_id != call["id"])
                or (isinstance(arguments, Mapping) and call["name"])
            ):
                call = {"id": None, "name": None, "arguments": ""}
                self._calls.append(call)
                self._by_index[index] = call
            if call_id:
                call["id"] = call_id
            if _field(function, "name"):
                call["name"] = _field(function, "name")
            if isinstance(arguments, Mapping):
                call["arguments"] = dict(arguments)
            elif isinstance(arguments, str) and isinstance(call["arguments"], str):
                call["arguments"] += arguments

    def message_calls(self) -> Optional[List[Dict[str, Any]]]:
        """The calls in the shape of a non-streamed message's
        ``tool_calls``, None when the stream had none."""
        if not self._calls:
            return None
        return [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for call in self._calls
        ]


# --------------------------------------------------------- Anthropic format


def anthropic_tool_fields(request: ToolRequest) -> Dict[str, Any]:
    """``tools`` and ``tool_choice`` of a Messages API request."""
    choice: Dict[str, Any]
    if request.forced_name:
        choice = {"type": "tool", "name": request.forced_name}
    else:
        choice = {"type": {"auto": "auto", "required": "any", "none": "none"}[request.choice]}
    return {
        "tools": [
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": tool["parameters"],
            }
            for tool in request.tools
        ],
        "tool_choice": choice,
    }


def anthropic_turns(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The neutral turns as Messages API messages. The results of one
    assistant turn's calls go back in one user message, any user text after
    them in the same message (the API wants the roles to alternate). An
    assistant turn Anthropic answered carries its thinking blocks, which the
    API wants back before the ``tool_use`` blocks."""
    messages: List[Dict[str, Any]] = []

    def _user_blocks() -> List[Dict[str, Any]]:
        if messages and messages[-1]["role"] == "user" and isinstance(
            messages[-1]["content"], list
        ):
            return messages[-1]["content"]
        blocks: List[Dict[str, Any]] = []
        messages.append({"role": "user", "content": blocks})
        return blocks

    for turn in turns:
        if turn["role"] == "assistant":
            blocks = list(provider_state_of(turn, "anthropic_thinking") or [])
            if turn["content"]:
                blocks.append({"type": "text", "text": turn["content"]})
            blocks.extend(
                {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                for c in turn["tool_calls"]
            )
            messages.append({"role": "assistant", "content": blocks})
        elif turn["role"] == "tool":
            block: Dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": turn["tool_call_id"],
                "content": turn["content"],
            }
            if turn["is_error"]:
                block["is_error"] = True
            _user_blocks().append(block)
        elif messages and messages[-1]["role"] == "user" and isinstance(
            messages[-1]["content"], list
        ):
            if turn["content"]:
                messages[-1]["content"].append({"type": "text", "text": turn["content"]})
        else:
            messages.append({"role": "user", "content": turn["content"]})
    return messages


def anthropic_tool_calls(content_blocks: Any) -> List[Dict[str, Any]]:
    """The ``tool_use`` blocks of a message, in the neutral shape."""
    return with_call_ids(
        [
            tool_call(_field(b, "id"), _field(b, "name"), _field(b, "input"))
            for b in content_blocks or []
            if _field(b, "type") == "tool_use"
        ]
    )


def anthropic_provider_state(content_blocks: Any) -> Optional[Dict[str, Any]]:
    """The thinking blocks of a message that called tools, as JSON: the API
    wants them back, unchanged, with the tool results."""
    kept = []
    for block in content_blocks or []:
        if _field(block, "type") not in ("thinking", "redacted_thinking"):
            continue
        dump = getattr(block, "model_dump", None)
        kept.append(dump(mode="json", exclude_none=True) if callable(dump) else dict(block))
    return {"anthropic_thinking": kept} if kept else None


# ------------------------------------------------------------ Gemini format


def google_function_declarations(request: ToolRequest) -> List[Dict[str, Any]]:
    """The function declarations of a Gemini request (JSON Schema
    parameters, ``parameters_json_schema``)."""
    return [
        {
            "name": tool["name"],
            "description": tool["description"],
            "parameters_json_schema": tool["parameters"],
        }
        for tool in request.tools
    ]


def google_function_calling_mode(request: ToolRequest) -> Dict[str, Any]:
    """``function_calling_config`` of a Gemini request."""
    if request.forced_name:
        return {"mode": "ANY", "allowed_function_names": [request.forced_name]}
    return {"mode": {"auto": "AUTO", "required": "ANY", "none": "NONE"}[request.choice]}


def google_turns(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The neutral turns as Gemini contents. A model turn Gemini answered
    goes back as the parts it sent (their thought signatures included); the
    results of one turn's calls go back in one user content."""
    contents: List[Dict[str, Any]] = []
    previous = None
    for turn in turns:
        if turn["role"] == "assistant":
            parts = provider_state_of(turn, "google_parts")
            if not parts:
                parts = ([{"text": turn["content"]}] if turn["content"] else []) + [
                    {"function_call": {"id": c["id"], "name": c["name"], "args": c["arguments"]}}
                    for c in turn["tool_calls"]
                ]
            contents.append({"role": "model", "parts": list(parts)})
        elif turn["role"] == "tool":
            key = "error" if turn["is_error"] else "result"
            part = {
                "function_response": {
                    "id": turn["tool_call_id"],
                    "name": turn["name"],
                    "response": {key: turn["content"]},
                }
            }
            if previous == "tool":
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
        else:
            contents.append({"role": "user", "parts": [{"text": turn["content"]}]})
        previous = turn["role"]
    return contents


def google_tool_calls(parts: Any) -> List[Dict[str, Any]]:
    """The ``function_call`` parts of a Gemini answer, in the neutral
    shape."""
    calls = []
    for part in parts or []:
        call = _field(part, "function_call")
        if call is not None:
            calls.append(tool_call(_field(call, "id"), _field(call, "name"), _field(call, "args")))
    return with_call_ids(calls)


def google_provider_state(parts: Any, calls: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The parts of a Gemini answer that called functions, as JSON (bytes
    such as thought signatures in base64), with the call ids the neutral
    calls got: Gemini 3 wants each function call back with its signature."""
    if not calls:
        return None
    dumped = []
    index = 0
    for part in parts or []:
        dump = getattr(part, "model_dump", None)
        entry = dump(mode="json", exclude_none=True) if callable(dump) else dict(part)
        if isinstance(entry.get("function_call"), dict):
            entry["function_call"] = {**entry["function_call"], "id": calls[index]["id"]}
            index += 1
        dumped.append(entry)
    return {"google_parts": dumped}


# ---------------------------------------------- OpenAI Responses API format


def responses_tool_fields(request: ToolRequest) -> Dict[str, Any]:
    """``tools`` and ``tool_choice`` of a Responses API request."""
    choice: Any = request.choice
    if request.forced_name:
        choice = {"type": "function", "name": request.forced_name}
    return {
        "tools": [
            {
                "type": "function",
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
                # Strict mode would require every property and
                # additionalProperties: false of the caller's schema.
                "strict": False,
            }
            for tool in request.tools
        ],
        "tool_choice": choice,
    }


def responses_turns(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The neutral turns as Responses API input items. An assistant turn the
    Responses API answered goes back as its output items."""
    items: List[Dict[str, Any]] = []
    for turn in turns:
        if turn["role"] == "assistant":
            output = provider_state_of(turn, "openai_output")
            if output:
                items.extend(output)
                continue
            if turn["content"]:
                items.append({"role": "assistant", "content": turn["content"]})
            items.extend(
                {
                    "type": "function_call",
                    "call_id": c["id"],
                    "name": c["name"],
                    "arguments": json.dumps(c["arguments"], ensure_ascii=False),
                }
                for c in turn["tool_calls"]
            )
        elif turn["role"] == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": turn["tool_call_id"],
                    "output": turn["content"],
                }
            )
        else:
            items.append({"role": "user", "content": turn["content"]})
    return items


def responses_tool_calls(output: Any) -> List[Dict[str, Any]]:
    """The ``function_call`` output items of a response, in the neutral
    shape."""
    return with_call_ids(
        [
            tool_call(_field(item, "call_id"), _field(item, "name"), _field(item, "arguments"))
            for item in output or []
            if _field(item, "type") == "function_call"
        ]
    )


def responses_provider_state(output: Any) -> Optional[Dict[str, Any]]:
    """The output items of a response that called functions, as JSON
    input items for the next call (reasoning items included)."""
    if not any(_field(item, "type") == "function_call" for item in output or []):
        return None
    items = []
    for item in output or []:
        dump = getattr(item, "model_dump", None)
        items.append(dump(mode="json", exclude_none=True) if callable(dump) else dict(item))
    return {"openai_output": items}


# ------------------------------------------------------------ Cohere format


def cohere_tool_fields(request: ToolRequest) -> Dict[str, Any]:
    """``tools`` and ``tool_choice`` of a Cohere v2 chat request. Cohere
    knows only ``REQUIRED`` and ``NONE`` (no value is auto); a named tool is
    forced by offering only that tool, ``REQUIRED``."""
    tools = chat_tools(request)
    if request.forced_name:
        tools = [t for t in tools if t["function"]["name"] == request.forced_name]
        return {"tools": tools, "tool_choice": "REQUIRED"}
    fields: Dict[str, Any] = {"tools": tools}
    if request.choice == "required":
        fields["tool_choice"] = "REQUIRED"
    elif request.choice == "none":
        fields["tool_choice"] = "NONE"
    return fields


def cohere_turns(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The neutral turns as Cohere v2 messages: an assistant turn that calls
    tools carries its text as ``tool_plan``."""
    messages = []
    for message, turn in zip(chat_turns(turns), turns):
        if turn["role"] == "assistant" and turn["tool_calls"]:
            message.pop("content", None)
            if turn["content"]:
                message["tool_plan"] = turn["content"]
        messages.append(message)
    return messages


# --------------------------------------------------------------- test mode


def _canned_value(schema: Any) -> Any:
    if not isinstance(schema, Mapping):
        return "mock"
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind == "integer":
        return schema.get("minimum", 1)
    if kind == "number":
        return schema.get("minimum", 0.0)
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        return canned_arguments(schema)
    return "mock"


def canned_arguments(schema: Mapping[str, Any]) -> Dict[str, Any]:
    """Arguments that fill the required properties of ``schema``."""
    properties = schema.get("properties") or {}
    return {
        name: _canned_value(properties.get(name))
        for name in schema.get("required") or []
    }


def canned_reply(request: ToolRequest) -> Dict[str, Any]:
    """What a tool-calling turn answers in test mode (``E2E_TEST_MODE``):
    before any tool result, one call of the named tool (or the first one)
    with arguments that fill its required parameters; after a tool result,
    or with ``tool_choice`` ``"none"``, the final answer
    :data:`CANNED_ANSWER`. A loop therefore ends after two turns."""
    answered = any(turn["role"] == "tool" for turn in request.turns)
    if answered or request.choice == "none":
        return {"content": CANNED_ANSWER, "calls": [], "finish_reason": "stop"}
    name = request.forced_name or request.tools[0]["name"]
    tool = next(t for t in request.tools if t["name"] == name)
    call = {"id": "call_mock_1", "name": name, "arguments": canned_arguments(tool["parameters"])}
    return {"content": "", "calls": [call], "finish_reason": "tool_calls"}


def is_test_mode() -> bool:
    return os.getenv("E2E_TEST_MODE") == "true"


def canned_response(service: Any, request: ToolRequest, model_name: Any,
                    max_tokens: Any, temperature: Any) -> Dict[str, Any]:
    """The test mode's reply to a tool-calling turn, in the response shape
    of ``service``."""
    reply = canned_reply(request)
    logger.info(f"E2E Test Mode: canned tool-calling turn for {model_name}")
    return service._create_response_dict(
        content=reply["content"],
        model=model_name,
        usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        metadata={
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_time_ms": 100,
            "cost_usd": 0.0,
            "finish_reason": reply["finish_reason"],
            "truncated": False,
            "refusal": False,
            "error_type": None,
            "seed": None,
            "created_at": datetime.now().isoformat(),
            "e2e_test_mode": True,
            **request.metadata(),
            **service.get_invocation_provenance(),
        },
        success=True,
        error=None,
        **response_fields(reply["content"], reply["calls"]),
    )


# --------------------------------------------------------------------- loop


class ToolError(Exception):
    """Raised by a tool handler for a failure the model should read (bad
    arguments, nothing found): its message goes back as the tool's result,
    marked as an error."""


@dataclass
class Tool:
    """A tool for :func:`run_tool_loop`: its declaration and the handler
    that runs a call (``handler(arguments) -> result``; a result that is no
    string goes back as JSON)."""

    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Any]

    def declaration(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


@dataclass
class ToolLoopResult:
    """The end of a :func:`run_tool_loop` conversation."""

    #: ``"answer"`` (the model answered without calling a tool), ``"error"``
    #: (a call failed: ``responses[-1]`` is its error response) or
    #: ``"max_turns"`` (the model still called tools after the last turn).
    stop_reason: str
    #: The final answer (``""`` unless ``stop_reason`` is ``"answer"``).
    content: str
    #: The whole conversation after the first prompt, in the neutral shapes:
    #: it can be stored, or passed as ``continuation`` to go on.
    turns: List[Dict[str, Any]] = field(default_factory=list)
    #: The response of every call, in order.
    responses: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def usage(self) -> Dict[str, int]:
        """Tokens of all calls together."""
        total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for response in self.responses:
            usage = response.get("usage") if isinstance(response, dict) else None
            for key in total:
                value = (usage or {}).get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    total[key] += value
        return total

    @property
    def cost_usd(self) -> float:
        """``metadata.cost_usd`` of all calls together (calls whose
        provider reports none count 0)."""
        cost = 0.0
        for response in self.responses:
            value = ((response or {}).get("metadata") or {}).get("cost_usd")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cost += value
        return cost


def _run_call(tool: Optional[Tool], call: Dict[str, Any]) -> Dict[str, Any]:
    """The tool turn answering ``call``."""
    turn = {"role": "tool", "tool_call_id": call["id"], "name": call["name"]}
    if tool is None:
        return {**turn, "content": f"Unknown tool: {call['name']}", "is_error": True}
    if "arguments_error" in call:
        return {
            **turn,
            "content": "The arguments were not a valid JSON object: "
            + call["arguments_error"][:500],
            "is_error": True,
        }
    try:
        result = tool.handler(call["arguments"])
    except ToolError as exc:
        return {**turn, "content": str(exc) or type(exc).__name__, "is_error": True}
    except Exception as exc:  # a tool's bug must not end the conversation
        logger.warning(f"Tool {call['name']} failed: {type(exc).__name__}: {exc}")
        return {**turn, "content": f"The tool failed: {type(exc).__name__}", "is_error": True}
    return {**turn, "content": _text(result), "is_error": False}


def run_tool_loop(
    service: Any,
    prompt: str,
    tools: Sequence[Tool],
    *,
    model_name: str,
    system_prompt: str = "",
    tool_choice: Any = "auto",
    max_turns: int = 8,
    continuation: Optional[Sequence[Mapping[str, Any]]] = None,
    **generate_kwargs: Any,
) -> ToolLoopResult:
    """Talk with the model until it answers without calling a tool.

    Every turn is one ``service.generate`` call: pass the service as the
    caller's code resolves it (``user_aware_ai_service`` and any wrapper
    around it), so each turn is counted, billed, captured and stopped at a
    job's deadline like any other call. ``tool_choice`` applies to the first
    turn only; later turns are ``"auto"``, so a forced call cannot repeat
    forever. The calls of one turn run in order. A handler's failure goes
    back to the model as an error result (:class:`ToolError` with its
    message); a ``BaseException`` (a worker's time limit) ends the loop.

    ``generate_kwargs`` go to every call (``max_tokens``, ``temperature``,
    ``thinking_budget``, ...).
    """
    if max_turns < 1:
        raise ValueError("max_turns must be at least 1")
    if not tools:
        raise ValueError("tools must not be empty")
    by_name = {tool.name: tool for tool in tools}
    declarations = [tool.declaration() for tool in tools]
    turns: List[Dict[str, Any]] = [dict(turn) for turn in continuation or []]
    result = ToolLoopResult(stop_reason="max_turns", content="", turns=turns)
    choice = tool_choice
    for _ in range(max_turns):
        response = service.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            model_name=model_name,
            tools=declarations,
            tool_choice=choice,
            # A copy: the conversation grows after the call.
            continuation=list(turns),
            **generate_kwargs,
        )
        result.responses.append(response)
        if not response.get("success"):
            result.stop_reason = "error"
            return result
        turns.append(response["assistant_turn"])
        calls = response.get("tool_calls") or []
        if not calls:
            result.stop_reason = "answer"
            result.content = response.get("content") or ""
            return result
        for call in calls:
            turns.append(_run_call(by_name.get(call["name"]), call))
        choice = "auto"
    return result
