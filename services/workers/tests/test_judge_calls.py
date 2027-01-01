"""The calls an overlay judge sends through the platform's judge (core 2.142).

``ml_evaluation.judge_calls`` gives a multi-call judge (the two-pass judge on
a solution graph) a structured call with the evaluator's retries and output
budget, today's binary requirement judge on a given sheet, the evidence check
as a quote function and a ledger that meters every call of a judgment.
The provider is a mock; the expected states and totals come from the
binary unit's rules (``checklist_scoring``: points from met requirements
with a verified quote only).
"""

import json
from unittest.mock import MagicMock

from ml_evaluation.judge_calls import (
    CallLedger,
    binary_sheet_judgment,
    judge_for,
    quote_verifier,
    structured_call,
)

ANSWER = (
    "Die öffentliche Sicherheit umfasst die Unversehrtheit der Rechtsordnung. "
    "Hier droht ein Schaden für die Gesundheit der Anwohner."
)
Q_DEFINITION = "Die öffentliche Sicherheit umfasst die Unversehrtheit der Rechtsordnung"
Q_DAMAGE = "Hier droht ein Schaden für die Gesundheit der Anwohner"
SCHEMA = {
    "type": "object",
    "properties": {"decisions": {"type": "object"}},
    "required": ["decisions"],
}


def _ok(content, *, input_tokens=100, output_tokens=20, cost=0.002, finish="stop"):
    return {
        "success": True,
        "content": content if isinstance(content, str) else json.dumps(content),
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        "metadata": {"finish_reason": finish, "cost_usd": cost, "response_time_ms": 40},
    }


def _judge(*responses):
    judge = judge_for(
        ai_service=MagicMock(), judge_model="gpt-5.6-luna", max_tokens=800
    )
    judge.ai_service.generate_structured.side_effect = list(responses)
    return judge


class TestStructuredCall:
    def test_one_call_returns_the_parsed_object_and_meters_it(self):
        judge = _judge(_ok({"decisions": {"E1": {}}}))
        ledger = CallLedger()
        out = structured_call(
            judge, system="S", user="U", schema=SCHEMA, role="pass1", ledger=ledger
        )
        assert out == {"decisions": {"E1": {}}}
        kwargs = judge.ai_service.generate_structured.call_args.kwargs
        assert kwargs["system_prompt"] == "S" and kwargs["prompt"] == "U"
        assert (
            kwargs["json_schema"] == SCHEMA and kwargs["model_name"] == "gpt-5.6-luna"
        )
        assert kwargs["max_tokens"] == 800 and kwargs["temperature"] == 0.0
        assert ledger.totals() == {
            "calls": 1,
            "failed_calls": 0,
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "cost_usd": 0.002,
            "response_time_ms": 40,
        }

    def test_a_rate_limit_is_retried(self):
        limited = {
            "success": False,
            "error": "429",
            "usage": {},
            "metadata": {"error_type": "rate_limit"},
        }
        judge = _judge(limited, _ok({"decisions": {}}))
        ledger = CallLedger()
        assert structured_call(
            judge, system="S", user="U", schema=SCHEMA, role="pass1", ledger=ledger
        ) == {"decisions": {}}
        assert [c["ok"] for c in ledger.calls] == [False, True]

    def test_a_final_provider_error_is_not_retried(self):
        final = {
            "success": False,
            "error": "429",
            "usage": {},
            "metadata": {"error_type": "rate_limit", "retryable": False},
        }
        judge = _judge(final, _ok({"decisions": {}}))
        assert (
            structured_call(
                judge,
                system="S",
                user="U",
                schema=SCHEMA,
                role="pass1",
                ledger=CallLedger(),
            )
            is None
        )
        assert judge.ai_service.generate_structured.call_count == 1

    def test_a_cut_off_answer_gets_twice_the_budget_once(self):
        judge = _judge(_ok('{"decis', finish="length"), _ok({"decisions": {}}))
        ledger = CallLedger()
        assert structured_call(
            judge, system="S", user="U", schema=SCHEMA, role="pass1", ledger=ledger
        ) == {"decisions": {}}
        budgets = [
            c.kwargs["max_tokens"]
            for c in judge.ai_service.generate_structured.call_args_list
        ]
        assert budgets == [800, 1600]
        assert ledger.calls[0]["error_type"] == "truncated"

    def test_a_refused_raised_budget_is_asked_with_the_stated_limit(self):
        refused = {
            "success": False,
            "error": "max_tokens is too large: 1600 > 1200",
            "usage": {},
            "metadata": {"error_type": "invalid_request", "retryable": False},
        }
        judge = _judge(_ok('{"decis', finish="length"), refused, _ok({"decisions": {}}))
        judge.max_output_tokens = 1500
        assert structured_call(
            judge,
            system="S",
            user="U",
            schema=SCHEMA,
            role="pass1",
            ledger=CallLedger(),
        ) == {"decisions": {}}
        budgets = [
            c.kwargs["max_tokens"]
            for c in judge.ai_service.generate_structured.call_args_list
        ]
        # Doubled within the recorded limit, then the provider's stated limit.
        assert budgets == [800, 1500, 1200]

    def test_a_refused_budget_without_a_usable_limit_fails(self):
        refused = {
            "success": False,
            "error": "max_tokens is too large",
            "usage": {},
            "metadata": {"error_type": "invalid_request"},
        }
        judge = _judge(_ok('{"decis', finish="length"), refused, _ok({"decisions": {}}))
        assert (
            structured_call(
                judge,
                system="S",
                user="U",
                schema=SCHEMA,
                role="pass1",
                ledger=CallLedger(),
            )
            is None
        )
        assert judge.ai_service.generate_structured.call_count == 2

    def test_an_answer_that_is_no_object_is_asked_once_more(self):
        judge = _judge(
            _ok("kein JSON"), _ok("immer noch keins"), _ok({"decisions": {}})
        )
        ledger = CallLedger()
        assert (
            structured_call(
                judge, system="S", user="U", schema=SCHEMA, role="pass1", ledger=ledger
            )
            is None
        )
        assert judge.ai_service.generate_structured.call_count == 2
        assert ledger.totals()["failed_calls"] == 2

    def test_a_raising_provider_is_a_failed_call(self):
        judge = judge_for(ai_service=MagicMock(), judge_model="m")
        judge.ai_service.generate_structured.side_effect = RuntimeError("socket closed")
        ledger = CallLedger()
        assert (
            structured_call(
                judge, system="S", user="U", schema=SCHEMA, role="pass1", ledger=ledger
            )
            is None
        )
        assert ledger.calls[0]["error_type"] == "exception"


class TestLedger:
    def test_call_metadata_sums_every_call_and_lists_them(self):
        ledger = CallLedger()
        ledger.record(
            "pass1",
            {"input_tokens": 100, "output_tokens": 10, "cost_usd": 0.001},
            ok=True,
        )
        ledger.record(
            "pass2",
            {"input_tokens": 300, "output_tokens": 50, "cost_usd": 0.004},
            ok=True,
        )
        ledger.record("reask", {"input_tokens": 20}, ok=False)
        meta = ledger.call_metadata({"finish_reason": "stop"})
        assert meta["input_tokens"] == 420 and meta["output_tokens"] == 60
        assert meta["cost_usd"] == 0.005 and meta["finish_reason"] == "stop"
        assert meta["call_count"] == 3 and meta["failed_calls"] == 1
        assert [c["role"] for c in meta["calls"]] == ["pass1", "pass2", "reask"]

    def test_ledgers_of_several_runs_combine(self):
        first, second = CallLedger(), CallLedger()
        first.record("pass1", {"input_tokens": 1}, ok=True)
        second.record("pass1", {"input_tokens": 2}, ok=True)
        first.extend(second)
        assert first.totals()["input_tokens"] == 3


def test_quote_verifier_uses_the_evidence_check():
    verify = quote_verifier(ANSWER)
    assert verify(Q_DEFINITION)
    # The evidence check is strict on negations: a negated quote is not shown.
    assert not verify(
        "Die öffentliche Sicherheit umfasst nicht die Unversehrtheit der Rechtsordnung"
    )
    assert not verify("") and not verify(None)


def _spec():
    def bullet(i, points):
        return {
            "key": f"k_S1__b{i}",
            "id": None,
            "text": f"A{i}",
            "share": points / 4.0,
            "punkte": points,
            "massstab": "richtig",
            "element": None,
        }

    return {
        "version": 1,
        "total_points": 4.0,
        "order": ["s01_sicherheit"],
        "steps": {
            "s01_sicherheit": {
                "step_id": "S1",
                "name": "Öffentliche Sicherheit",
                "max_score": 4.0,
                "keine_punkte": "nichts",
                "anforderungen": [bullet(1, 1.5), bullet(2, 2.5)],
                "weichenstellung": None,
            }
        },
        "loesungsweg_steps": {},
        "weichenstellungen": [],
    }


def _binary_answer(second_quote):
    return {
        "scores": {
            "s01_sicherheit": {
                "anforderungen": {
                    "b1": {"evidence": Q_DEFINITION, "status": "erfuellt", "grund": ""},
                    "b2": {"evidence": second_quote, "status": "erfuellt", "grund": ""},
                },
                "abweichender_weg": False,
                "fehlplatziert": False,
                "reason": "r",
            }
        },
        "overall_assessment": "ok",
        "assessment_status": "scored",
        "work_products": [],
        "supplementary_reviews": [],
        "error_chains": [],
        "review_reasons": [],
        "improvements": [],
    }


class TestBinarySheetJudgment:
    def test_points_come_from_met_requirements_with_a_verified_quote(self):
        evaluator = _judge(_ok(_binary_answer("steht so nicht in der Bearbeitung")))
        before = (evaluator.checklist, evaluator.custom_criteria)
        ledger = CallLedger()
        result = binary_sheet_judgment(
            evaluator,
            checklist_spec=_spec(),
            rendered_text="BOGEN DER ROUTE",
            context="SV",
            ground_truth="ML",
            prediction=ANSWER,
            ledger=ledger,
        )
        # b1 (1.5 BE) is met and quoted; b2's quote is not in the answer.
        assert result["total_score"] == 1.5 and result["total_max"] == 4.0
        assert ledger.calls[0]["role"] == "pass2" and ledger.calls[0]["ok"] is True
        assert ledger.calls[0]["input_tokens"] == 100
        prompt = evaluator.ai_service.generate_structured.call_args.kwargs["prompt"]
        assert "BOGEN DER ROUTE" in prompt
        # The caller's evaluator is not rebound.
        assert (evaluator.checklist, evaluator.custom_criteria) == before

    def test_every_attempt_of_a_retried_pass_is_metered(self):
        cut = _ok(
            '{"scores": {"s01_sicherheit": {"anforderungen": {',
            cost=0.003,
            finish="length",
        )
        cut["metadata"]["truncated"] = True
        evaluator = _judge(cut, _ok(_binary_answer(Q_DAMAGE), cost=0.006))
        ledger = CallLedger()
        result = binary_sheet_judgment(
            evaluator,
            checklist_spec=_spec(),
            rendered_text="B",
            context="SV",
            ground_truth="ML",
            prediction=ANSWER,
            ledger=ledger,
        )
        assert result["total_score"] == 4.0
        assert evaluator.ai_service.generate_structured.call_count == 2
        entry = ledger.calls[0]
        assert entry["input_tokens"] == 200 and entry["output_tokens"] == 40
        assert entry["cost_usd"] == 0.009

    def test_an_unscorable_spec_sends_no_call(self):
        evaluator = _judge(_ok(_binary_answer(Q_DAMAGE)))
        ledger = CallLedger()
        broken = _spec()
        broken["order"] = ["s99_fehlt"]
        assert (
            binary_sheet_judgment(
                evaluator,
                checklist_spec=broken,
                rendered_text="B",
                context="SV",
                ground_truth="ML",
                prediction=ANSWER,
                ledger=ledger,
            )
            is None
        )
        evaluator.ai_service.generate_structured.assert_not_called()
        assert ledger.calls[0]["error_type"] == "checklist_spec"

    def test_a_failed_call_returns_none(self):
        failed = {
            "success": False,
            "error": "boom",
            "usage": {},
            "metadata": {"error_type": "server"},
        }
        evaluator = _judge(failed, failed, failed)
        ledger = CallLedger()
        assert (
            binary_sheet_judgment(
                evaluator,
                checklist_spec=_spec(),
                rendered_text="B",
                context="SV",
                ground_truth="ML",
                prediction=ANSWER,
                ledger=ledger,
            )
            is None
        )
        assert ledger.calls[0]["ok"] is False


def test_judge_for_keeps_the_settings_of_the_inline_judge():
    service = MagicMock()
    judge = judge_for(
        ai_service=service,
        judge_model="m",
        temperature=0.3,
        max_tokens=None,
        thinking_budget=2000,
        reasoning_effort="high",
        seed=45,
    )
    assert (judge.ai_service, judge.judge_model, judge.temperature) == (
        service,
        "m",
        0.3,
    )
    assert (
        judge.max_tokens,
        judge.thinking_budget,
        judge.reasoning_effort,
        judge.seed,
    ) == (500, 2000, "high", 45)
