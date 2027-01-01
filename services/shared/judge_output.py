"""Cleaning and annotating what an AI judge returns (core 2.134).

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

Column copies
    A judge row keeps the raw answer and part of the call metadata in its own
    columns (:data:`CALL_METADATA_COLUMNS`), so the metrics blob no longer
    repeats them. :func:`with_call_columns` puts them back into a row's
    metrics for the views that show the judge's whole answer.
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
    # What the call cost at the catalog's prices (prompt-cache reads and
    # writes and the Batch API discount included) and how it ran
    # ("batch" through a provider's Batch API).
    "cost_usd",
    "execution_mode",
)

#: Prompt-cache token counts of a call's usage (``ai_services.usage_tokens``)
#: a grading records beside the three token counts when the call reported
#: them.
CACHE_USAGE_KEYS = ("cached_input_tokens", "cache_write_input_tokens")


#: The call metadata keys a judge row also stores as columns, with the
#: column of each (``task_evaluations``, migration 040). ``error_type`` has a
#: column too but stays in the blob: the missing-only retry check reads it
#: from there (``evaluation_planning._error_is_retryable``).
CALL_METADATA_COLUMNS = {
    "seed": "seed",
    "finish_reason": "finish_reason",
    "truncated": "truncated",
    "refusal": "refusal",
    "response_time_ms": "latency_ms",
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
}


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
    ``total_tokens`` from ``response["usage"]``, plus the
    :data:`CACHE_USAGE_KEYS` it reports) and the :data:`CALL_METADATA_KEYS`
    present in ``response["metadata"]``."""
    meta = response.get("metadata") or {}
    usage = response.get("usage") or {}
    out: Dict[str, Any] = {
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }
    for key in CACHE_USAGE_KEYS:
        if key in usage:
            out[key] = usage[key]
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


def with_call_columns(metrics: Any, row: Any) -> Any:
    """``metrics`` of the judge row ``row`` with the raw answer and the call
    metadata its columns hold put back where the blob used to repeat them:
    ``<metric>.details.raw_output`` / ``.call_metadata`` beside a
    ``call_metadata``, and ``_raw_output`` / ``_call_metadata`` of each judge
    answer stored whole (a blob with a ``_call_metadata`` object, under
    ``<metric>_response`` or ``<metric>_details``). A value still in the blob wins. Rows with
    no call column filled, and anything but a dict, are returned unchanged."""
    columns = {key: getattr(row, col, None) for key, col in CALL_METADATA_COLUMNS.items()}
    raw = getattr(row, "raw_output", None)
    if not isinstance(metrics, dict) or (
        raw is None
        and all(
            columns[k] is None
            for k in ("seed", "finish_reason", "response_time_ms", "input_tokens", "output_tokens")
        )
    ):
        return metrics

    def restore(blob: Dict[str, Any], raw_key: str, meta_key: str) -> Dict[str, Any]:
        out = {**blob, raw_key: blob.get(raw_key, raw if raw is not None else "")}
        if isinstance(blob.get(meta_key), dict):
            out[meta_key] = {**columns, **blob[meta_key]}
        return out

    out = {}
    for key, blob in metrics.items():
        if not isinstance(blob, dict):
            out[key] = blob
        elif isinstance(blob.get("_call_metadata"), dict):
            out[key] = restore(blob, "_raw_output", "_call_metadata")
        elif isinstance(blob.get("details"), dict) and "call_metadata" in blob["details"]:
            out[key] = {**blob, "details": restore(blob["details"], "raw_output", "call_metadata")}
        else:
            out[key] = blob
    return out
