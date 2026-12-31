"""Prompt-cache token counts in a provider call's usage.

Every provider service reports a call's usage as ``prompt_tokens`` (all input
tokens of the call, read from a cache or not), ``completion_tokens`` and
``total_tokens``. Providers that cache prompt prefixes also say how many of
the input tokens came from the cache and, for Anthropic, how many were
written to it. Both are billed at other rates than plain input, so the cost
of a call (``provider_capabilities.usage_cost``) needs them:

* ``cached_input_tokens``: input tokens read from the provider's prompt
  cache.
* ``cache_write_input_tokens``: input tokens written to the cache by this
  call (Anthropic's ``cache_control`` breakpoints; DeepInfra's opt-in
  retention).

Where the providers report them:

* OpenAI Chat Completions, DeepInfra and other OpenAI-compatible APIs:
  ``usage.prompt_tokens_details.cached_tokens`` (DeepInfra's retention adds
  ``cache_write_tokens`` there). ``prompt_tokens`` includes them.
* OpenAI Responses API: ``usage.input_tokens_details.cached_tokens``;
  ``input_tokens`` includes them.
* Anthropic Messages API: ``usage.cache_read_input_tokens`` and
  ``usage.cache_creation_input_tokens``. Unlike the others, Anthropic's
  ``input_tokens`` counts only the tokens after the last cache breakpoint,
  so :func:`anthropic_input_tokens` adds the two back to give the call's
  whole input as ``prompt_tokens``.
* Google Gemini: ``usage_metadata.cached_content_token_count``;
  ``prompt_token_count`` includes it.

The functions read dicts and SDK objects alike. A count is added to the
usage only when it is above zero, so the usage of a call that read nothing
from a cache keeps exactly the keys it had before caching was counted.
"""

from typing import Any, Dict, Optional, Tuple

from .reasoning import _field

CACHED_INPUT_KEY = "cached_input_tokens"
CACHE_WRITE_INPUT_KEY = "cache_write_input_tokens"


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def cache_token_counts(raw_usage: Any) -> Tuple[int, int]:
    """``(cached_input_tokens, cache_write_input_tokens)`` a provider reports
    in a call's raw usage; ``(0, 0)`` when it reports neither."""
    if raw_usage is None:
        return 0, 0
    cached = None
    written = None
    for details_name in ("prompt_tokens_details", "input_tokens_details"):
        details = _field(raw_usage, details_name)
        if details is None:
            continue
        cached = cached if cached is not None else _count(_field(details, "cached_tokens"))
        written = (
            written if written is not None else _count(_field(details, "cache_write_tokens"))
        )
    if cached is None:
        cached = _count(_field(raw_usage, "cache_read_input_tokens"))
    if cached is None:
        cached = _count(_field(raw_usage, "cached_content_token_count"))
    if written is None:
        written = _count(_field(raw_usage, "cache_creation_input_tokens"))
    return max(cached or 0, 0), max(written or 0, 0)


def anthropic_input_tokens(raw_usage: Any) -> int:
    """All input tokens of an Anthropic call: the uncached ``input_tokens``
    plus the tokens read from and written to the prompt cache."""
    uncached = _count(_field(raw_usage, "input_tokens")) or 0
    cached, written = cache_token_counts(raw_usage)
    return uncached + cached + written


def with_cache_tokens(counts: Dict[str, Any], raw_usage: Any) -> Dict[str, Any]:
    """``counts`` plus the call's cache token counts that are above zero."""
    cached, written = cache_token_counts(raw_usage)
    if cached:
        counts[CACHED_INPUT_KEY] = cached
    if written:
        counts[CACHE_WRITE_INPUT_KEY] = written
    return counts
