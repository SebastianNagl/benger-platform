"""Prompt caching: marking the invariant start of a prompt as cacheable.

Providers bill input tokens they read from a prompt cache at a fraction of
the input price (``usage_tokens``, ``provider_capabilities.calculate_cost``).
OpenAI, Google (Gemini 2.5 and later) and DeepInfra cache identical prompt
prefixes on their own; Anthropic caches only up to the ``cache_control``
breakpoints a request sets. Either way only a prefix that is the same from
call to call can be a hit, so the prompt builders put what stays the same
(system prompt, case, reference solution, rubric) before what changes with
every call (the answer under assessment).

A caller that knows which start of its prompt stays the same across calls
passes it as ``cache_prefix`` (:data:`CACHE_PREFIX_KWARG`) to a provider
service's ``generate`` / ``generate_structured``; :func:`invariant_prefix`
finds it from two renderings of the same template. Services that cache on
their own ignore it. The Anthropic service turns it into breakpoints
(:func:`anthropic_system`, :func:`anthropic_user_content`): the text sent is
exactly the same, only split into content blocks at the breakpoint, so the
answer of the model does not change.

A breakpoint makes Anthropic write the prefix to its cache (1.25x the input
price for the 5-minute cache) and later calls with the same prefix read it
(0.025x-0.1x). Below a model's minimum cacheable length (512 to 4,096
tokens) Anthropic ignores the breakpoint without an error or a charge; the
services set one only from :data:`MIN_CACHE_PREFIX_CHARS` on, so a short
prompt keeps its plain-string shape.
"""

from typing import Any, Dict, List, Optional, Union

#: Keyword argument of the provider services' ``generate`` and
#: ``generate_structured`` that carries the invariant start of ``prompt``.
CACHE_PREFIX_KWARG = "cache_prefix"

#: Shortest text worth a breakpoint: about 1,000 tokens of German or English
#: prose, the minimum of most Claude models (larger ones need 2,048-4,096
#: tokens and skip shorter prefixes on their own).
MIN_CACHE_PREFIX_CHARS = 4096

#: The 5-minute cache. A judge run grades the answers of a task one after
#: another, well within it; the 1-hour cache would double the write price.
EPHEMERAL = {"type": "ephemeral"}

#: Stands in for every value that changes from one call to the next when
#: :func:`invariant_prefix` renders a template a second time.
VARYING_SENTINEL = "\u0000varying\u0000"


def invariant_prefix(rendered: str, rendered_with_sentinels: str) -> Optional[str]:
    """The start of ``rendered`` that stays the same from call to call.

    ``rendered_with_sentinels`` is the same template rendered with
    :data:`VARYING_SENTINEL` for every value that changes between calls (the
    answer under assessment and its fields). The two renderings agree up to
    the first varying value; the prefix ends at the last line break before
    it, so it is the same for every answer. ``None`` when nothing before the
    first varying value ends a line.
    """
    if not rendered or not rendered_with_sentinels:
        return None
    limit = min(len(rendered), len(rendered_with_sentinels))
    i = 0
    while i < limit and rendered[i] == rendered_with_sentinels[i]:
        i += 1
    cut = rendered.rfind("\n", 0, i)
    if cut <= 0:
        return None
    return rendered[: cut + 1]


def sentinel_values(values: Dict[str, Any], varying: List[Any]) -> Dict[str, Any]:
    """``values`` with :data:`VARYING_SENTINEL` for every value that is one
    of ``varying`` (the answer and its fields), however the template names
    it."""
    varying_set = [v for v in varying if v not in (None, "")]
    return {
        key: (VARYING_SENTINEL if any(value == v for v in varying_set) else value)
        for key, value in values.items()
    }


def _block(text: str, cached: bool = False) -> Dict[str, Any]:
    block: Dict[str, Any] = {"type": "text", "text": text}
    if cached:
        block["cache_control"] = dict(EPHEMERAL)
    return block


def anthropic_system(system_prompt: str) -> Union[str, List[Dict[str, Any]]]:
    """The ``system`` field of a Messages request: a long system prompt as a
    cached text block (it is the same for every call of a run), a short one
    as the plain string."""
    if system_prompt and len(system_prompt) >= MIN_CACHE_PREFIX_CHARS:
        return [_block(system_prompt, cached=True)]
    return system_prompt


def anthropic_user_content(
    prompt: str, cache_prefix: Optional[str], system_prompt: str = ""
) -> Union[str, List[Dict[str, Any]]]:
    """The content of the first user message: ``prompt`` split into a
    cached block holding ``cache_prefix`` and a block with the rest, when
    the prefix starts the prompt, is followed by text, and together with
    the system prompt (which the cache covers too) reaches
    :data:`MIN_CACHE_PREFIX_CHARS`; else the plain prompt."""
    if (
        isinstance(cache_prefix, str)
        and cache_prefix
        and prompt.startswith(cache_prefix)
        and len(prompt) > len(cache_prefix)
        and len(system_prompt or "") + len(cache_prefix) >= MIN_CACHE_PREFIX_CHARS
    ):
        return [_block(cache_prefix, cached=True), _block(prompt[len(cache_prefix):])]
    return prompt


def cache_prefix_kwargs(system_prompt: str, cache_prefix: Optional[str]) -> Dict[str, str]:
    """``{"cache_prefix": prefix}`` for a provider call when the prefix,
    together with the system prompt, is long enough to be cached; else
    nothing, so the call of a short prompt is sent exactly as before."""
    if cache_prefix and len(system_prompt or "") + len(cache_prefix) >= MIN_CACHE_PREFIX_CHARS:
        return {CACHE_PREFIX_KWARG: cache_prefix}
    return {}
