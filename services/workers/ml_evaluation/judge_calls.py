"""The calls an overlay judge sends through the platform's judge (core 2.142).

An overlay judge that needs more than one call per answer (the rubric
overlay's two-pass judge on a solution graph: a route declaration, then the
binary requirement judge on the resolved route) gets its calls here, so
model, key, sampling settings, retries, output budget, metering and the
quote check stay the platform's. The functions take a judge
(:class:`~ml_evaluation.llm_judge_evaluator.LLMJudgeEvaluator`); an inline
judge (``evaluation/inline_judges.py``) gets one from the settings its
``compute`` receives with :func:`judge_for`. Each call is recorded in a
:class:`CallLedger`.

- :func:`judge_for`: a judge from an inline judge's ``compute`` settings
  (``ai_service``, ``judge_model``, ``temperature``, ``max_tokens``,
  ``thinking_budget``, ``reasoning_effort``, and ``max_output_tokens``, the
  model's recorded output limit, which a ``compute`` that takes it
  receives) and a seed; an inline judge
  run several times (``aggregated_runs``) gets its ``run_index`` and may add
  it to the seed so the runs are independent draws.

- :func:`structured_call`: one call with a strict JSON schema and the
  evaluator's system/sampling settings. A rate limit or timeout is retried
  with the evaluator's backoff, an answer cut off at the output budget gets
  one more attempt with twice the budget (at most the model's output limit),
  a refusal of that raised budget one more with the limit the provider
  states, and an answer that is no JSON object is asked once more. Returns the parsed object, or None when every
  attempt failed (the ledger says why).
- :func:`binary_sheet_judgment`: today's binary requirement judge
  (``configure_checklist(spec, "binary", "branch", "declared")``) on a sheet
  given as its checklist spec and rendered text, on a copy of the evaluator,
  so the caller's evaluator is not rebound. Returns the finalized judgment
  (the same dict an ``llm_judge_rubric`` call returns) or None on failure.
- :func:`quote_verifier`: the evidence check of the rubric judge over one
  answer, as a function of a quote.

The ledger's :meth:`CallLedger.call_metadata` sums tokens, cost and time over
every call, so the row the platform writes meters all of them.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

#: The numeric call fields a ledger sums over its calls.
_SUMMED = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "reasoning_tokens",
    "cost_usd",
    "response_time_ms",
)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


class CallLedger:
    """Every call one judgment sent, with its role (``pass1``, ``pass2``,
    ``reask``, ...), model, usage, cost and outcome."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def record(
        self, role: str, meta: Dict[str, Any], *, ok: bool, **extra: Any
    ) -> None:
        """Add one call: ``meta`` is its ``judge_output.call_metadata``."""
        entry = {
            "role": role,
            "ok": bool(ok),
            **{k: v for k, v in (meta or {}).items()},
        }
        entry.update(extra)
        self.calls.append(entry)

    def extend(self, other: "CallLedger") -> None:
        self.calls.extend(other.calls)

    def totals(self) -> Dict[str, Any]:
        """The summed numeric fields (absent where no call reported one) and
        the call counts."""
        out: Dict[str, Any] = {"calls": len(self.calls), "failed_calls": 0}
        for entry in self.calls:
            if not entry.get("ok"):
                out["failed_calls"] += 1
            for key in _SUMMED:
                value = _number(entry.get(key))
                if value is not None:
                    out[key] = out.get(key, 0) + value
        if "cost_usd" in out:
            out["cost_usd"] = round(out["cost_usd"], 8)
        return out

    def call_metadata(self, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """``_call_metadata`` for the row of the whole judgment: ``base``
        (for example the last pass-2 call's metadata), with the token counts,
        cost and time summed over every call, and the calls themselves."""
        totals = self.totals()
        out = dict(base or {})
        for key in _SUMMED:
            if key in totals:
                out[key] = totals[key]
        out["calls"] = [dict(c) for c in self.calls]
        out["call_count"] = totals["calls"]
        out["failed_calls"] = totals["failed_calls"]
        return out


def judge_for(
    *,
    ai_service: Any,
    judge_model: str,
    temperature: float = 0.0,
    max_tokens: Optional[int] = None,
    thinking_budget: Optional[int] = None,
    reasoning_effort: Optional[str] = None,
    seed: int = 42,
    max_output_tokens: Optional[int] = None,
) -> Any:
    """A judge with the given settings for :func:`structured_call` and
    :func:`binary_sheet_judgment`."""
    from .llm_judge_evaluator import LLMJudgeEvaluator

    return LLMJudgeEvaluator(
        ai_service=ai_service,
        judge_model=judge_model,
        temperature=temperature,
        max_tokens=max_tokens if max_tokens else 500,
        thinking_budget=thinking_budget,
        reasoning_effort=reasoning_effort,
        seed=seed,
        rubric_mode=True,
        max_output_tokens=max_output_tokens,
    )


def _parse_object(content: Any) -> Optional[Dict[str, Any]]:
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        return None
    from .llm_judge_evaluator import _extract_json_object

    parsed = _extract_json_object(content)
    return parsed if isinstance(parsed, dict) else None


def structured_call(
    evaluator: Any,
    *,
    system: str,
    user: str,
    schema: Dict[str, Any],
    role: str,
    ledger: CallLedger,
) -> Optional[Dict[str, Any]]:
    """One structured judge call with ``evaluator``'s model and settings;
    the parsed JSON object, or None (see the module doc for the retries)."""
    from judge_output import call_metadata

    from . import llm_judge_evaluator as lje

    max_tokens = evaluator.max_tokens
    escalated = False
    cut_budget: Optional[int] = None
    reparsed = False
    attempts = max(1, int(getattr(evaluator, "max_retries", 3) or 3))
    attempt = 0
    while attempt < attempts:
        attempt += 1
        kwargs: Dict[str, Any] = {"seed": getattr(evaluator, "seed", None)}
        if getattr(evaluator, "thinking_budget", None):
            kwargs["thinking_budget"] = evaluator.thinking_budget
        if getattr(evaluator, "reasoning_effort", None):
            kwargs["reasoning_effort"] = evaluator.reasoning_effort
        try:
            response = (
                evaluator.ai_service.generate_structured(
                    prompt=user,
                    system_prompt=system,
                    model_name=evaluator.judge_model,
                    json_schema=schema,
                    max_tokens=max_tokens,
                    temperature=evaluator.temperature,
                    **kwargs,
                )
                or {}
            )
        except Exception as exc:  # a provider bug must not escape the judgment
            ledger.record(
                role,
                {},
                ok=False,
                attempt=attempt,
                error_type="exception",
                error=f"{type(exc).__name__}: {exc}",
            )
            return None
        meta = call_metadata(response)
        if not response.get("success"):
            error_type = meta.get("error_type")
            refusal = str(response.get("error") or "")
            final = (response.get("metadata") or {}).get("retryable") is False
            ledger.record(
                role, meta, ok=False, attempt=attempt, error=response.get("error")
            )
            if cut_budget is not None and lje._BUDGET_REFUSAL.search(refusal):
                # The raised budget after a cut-off answer was refused: ask
                # once more with the limit the provider states, when that is
                # above the budget that was cut (as the platform judge does).
                stated = lje.stated_budget_limit(refusal)
                limit = getattr(evaluator, "max_output_tokens", None)
                if stated is not None and limit:
                    stated = min(stated, limit)
                if stated is not None and cut_budget < stated < max_tokens:
                    max_tokens = stated
                    cut_budget = None
                    attempts = max(attempts, attempt + 1)
                    continue
                return None
            if (
                error_type in lje.JUDGE_RETRY_ERROR_TYPES
                and not final
                and attempt < attempts
            ):
                lje._sleep(lje._judge_retry_backoff(attempt - 1))
                continue
            return None
        if meta.get("truncated") or meta.get("finish_reason") in (
            "length",
            "max_tokens",
        ):
            ledger.record(
                role,
                meta,
                ok=False,
                attempt=attempt,
                error_type="truncated",
                max_tokens=max_tokens,
            )
            raised = lje.escalated_judge_max_tokens(
                max_tokens, getattr(evaluator, "max_output_tokens", None)
            )
            if not escalated and raised and raised != max_tokens:
                escalated = True
                cut_budget = max_tokens
                max_tokens = raised
                attempts = max(attempts, attempt + 1)
                continue
            return None
        parsed = _parse_object(response.get("content"))
        if parsed is None:
            ledger.record(
                role, meta, ok=False, attempt=attempt, error_type="unparseable"
            )
            if not reparsed:
                reparsed = True
                attempts = max(attempts, attempt + 1)
                continue
            return None
        ledger.record(role, meta, ok=True, attempt=attempt, max_tokens=max_tokens)
        return parsed
    return None


def quote_verifier(prediction: Any) -> Callable[[Any], bool]:
    """The rubric judge's evidence check over ``prediction``: a function
    that says whether a quote is in the answer."""
    from .evidence_check import EvidenceIndex, verify_evidence

    index = EvidenceIndex(str(prediction or ""))

    def verify(quote: Any) -> bool:
        return (
            isinstance(quote, str)
            and bool(quote.strip())
            and bool(verify_evidence(quote, index))
        )

    return verify


def binary_sheet_judgment(
    evaluator: Any,
    *,
    checklist_spec: Dict[str, Any],
    rendered_text: str,
    context: str,
    ground_truth: str,
    prediction: str,
    task_data: Optional[Dict[str, Any]] = None,
    placement: Optional[str] = None,
    role: str = "pass2",
    ledger: Optional[CallLedger] = None,
) -> Optional[Dict[str, Any]]:
    """Today's binary requirement judge on the sheet ``checklist_spec`` /
    ``rendered_text`` (see the module doc); None when the spec cannot be
    scored or the call failed. The call's usage goes into ``ledger``."""
    judge = copy.copy(evaluator)
    judge.custom_criteria = {}
    judge.checklist = None
    judge.rubric_mode = True
    judge.margin_notes = False
    judge.rubric_placement = placement
    try:
        judge.configure_checklist(checklist_spec, "binary", "branch", "declared")
    except Exception as exc:
        logger.warning(
            "binary sheet judgment: the spec cannot be scored (%s: %s)",
            type(exc).__name__,
            exc,
        )
        if ledger is not None:
            ledger.record(
                role, {}, ok=False, error_type="checklist_spec", error=str(exc)
            )
        return None
    judge.rubric_binding = {
        "unit": "binary",
        "lane": "requirement",
        "spec_source": "given",
    }
    result = judge._evaluate_multidim_single_call(
        context=context,
        ground_truth=ground_truth,
        prediction=prediction,
        task_data={**(task_data or {}), "bewertungsbogen": rendered_text},
    )
    meta = dict((result or {}).get("_call_metadata") or {})
    usage = meta.get("usage_all_attempts") or {}
    # The evaluator's own retries: meter every attempt, not only the last.
    for key in (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cost_usd",
        "cached_input_tokens",
        "cache_write_input_tokens",
    ):
        if _number(usage.get(key)) is not None and usage.get("attempts"):
            meta[key] = usage[key]
    ok = bool(result) and not result.get("error")
    if ledger is not None:
        ledger.record(
            role,
            {k: v for k, v in meta.items() if k not in ("judge_retries",)},
            ok=ok,
            attempts=usage.get("attempts"),
        )
    return result if ok else None


__all__ = [
    "CallLedger",
    "binary_sheet_judgment",
    "judge_for",
    "quote_verifier",
    "structured_call",
]
