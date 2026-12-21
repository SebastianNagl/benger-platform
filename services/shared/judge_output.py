"""Cleaning and annotating what an AI judge returns (core 2.132).

Shared by the platform's judges and every overlay judge, in the api and the
workers alike, so this module imports nothing from the platform.

Control characters
    Raw control characters must never reach persisted judge text: everything
    below 0x20 except tab, newline and carriage return, plus DEL. Judge output
    carries them two ways, as literal bytes in the raw completion and as
    ``\\u000X`` escapes that strict ``json.loads`` decodes into real control
    characters in the parsed dict. Either form lands in JSONB and leaks into
    CSV exports and strict JSON clients. :func:`strip_control_chars` cleans one
    string, :func:`scrub_control_chars` every string of a structure.

Call metadata
    :data:`CALL_METADATA_KEYS` are the ``response["metadata"]`` fields of an
    AI service response that a grading records next to its token counts
    (:func:`call_metadata`), so the persisted shape is the same for every
    judge. :func:`attach_call_metadata` stores them, with the cleaned raw
    text, on a parsed judge result for the code that persists it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

#: Metadata fields of an AI service response a grading records. Flat and
#: explicit, so the persisted shape is predictable for research exports.
CALL_METADATA_KEYS = (
    "seed",
    "finish_reason",
    "truncated",
    "refusal",
    "error_type",
    "response_time_ms",
    "temperature",
    "requested_temperature",
    "actual_temperature",
    "temperature_coerced",
    "max_tokens",
    "retry_attempts",
    "retry_count",
    "provider_route",
    "provider_name",
    "billed_user_id",
    "billed_organization_id",
    "reasoning_effort",
)


def strip_control_chars(text: Optional[str]) -> Optional[str]:
    """``text`` without raw control characters (tab, newline and carriage
    return stay); anything but a string is returned unchanged."""
    if not isinstance(text, str):
        return text
    return CONTROL_CHARS.sub("", text)


def scrub_control_chars(obj: Any) -> Any:
    """``obj`` with :func:`strip_control_chars` applied to every string in
    it, through nested dicts and lists."""
    if isinstance(obj, str):
        return strip_control_chars(obj)
    if isinstance(obj, dict):
        return {k: scrub_control_chars(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub_control_chars(v) for v in obj]
    return obj


def call_metadata(response: Dict[str, Any]) -> Dict[str, Any]:
    """The token counts (``input_tokens``, ``output_tokens``,
    ``total_tokens`` from ``response["usage"]``) and the
    :data:`CALL_METADATA_KEYS` present in ``response["metadata"]``."""
    meta = response.get("metadata") or {}
    usage = response.get("usage") or {}
    out: Dict[str, Any] = {
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }
    for key in CALL_METADATA_KEYS:
        if key in meta:
            out[key] = meta[key]
    return out


def attach_call_metadata(
    parsed: Dict[str, Any], response: Dict[str, Any], raw_content: Optional[str]
) -> None:
    """Store :func:`call_metadata` of ``response`` under ``_call_metadata``
    and the cleaned raw completion under ``_raw_output`` on the parsed judge
    result ``parsed``, where the code that persists the grading reads them."""
    parsed["_call_metadata"] = call_metadata(response)
    parsed["_raw_output"] = strip_control_chars(raw_content)
