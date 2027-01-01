"""Approved commission penalties across repeated judge runs (core 2.143).

A penalty counts when at least two of the three requested runs trigger it
with a verified quote; a failed run never lowers the bar. A counted line
deducts only when a person approved it in advance for automatic practice
grades and it is a ``fixed`` line; otherwise it stays a proposal that
deducts nothing. The decisions go through ``apply_penalties`` unchanged.
"""

import pytest

from rubric_penalties import apply_penalties, decisions_from_runs, normalize_penalties

DOC = normalize_penalties({"version": 1, "lines": [
    {"key": "p1", "text": "Trennungsprinzip verkannt", "points": 5},
    {"key": "p2", "text": "Falsche Anspruchsgrundlage", "points": 3},
    {"key": "p3", "text": "Kardinalfehler", "knockout": True},
    {"key": "p4", "text": "Ungenaue Subsumtion", "points": 4, "mode": "up_to"},
]})


def hit(quote="Das Eigentum geht mit dem Kaufvertrag über", valid=True):
    return {"triggered": True, "quote": quote, "quote_valid": valid}


MISS = {"triggered": False, "quote": "", "quote_valid": False}


def test_two_of_three_verified_triggers_count():
    runs = [{"p1": hit(), "p2": hit()}, {"p1": hit(), "p2": MISS}, {"p1": MISS, "p2": MISS}]
    decisions = decisions_from_runs(DOC, runs, requested=3, approved={"p1", "p2"}, approved_by="signoff-1")
    assert set(decisions) == {"p1"}
    d = decisions["p1"]
    assert d["applied"] and d["source"] == "ai" and d["state"] == "confirmed"
    assert d["confirmed_by"] == "signoff-1" and d["evidence"].startswith("Das Eigentum")
    assert "2 von 3" in d["reason"]
    outcome = apply_penalties(DOC, decisions)
    assert outcome.penalty_points == 5 and outcome.proposals_pending == 0


def test_an_unverified_quote_does_not_count():
    runs = [{"p1": hit()}, {"p1": hit(valid=False)}, {"p1": hit(quote="")}]
    assert decisions_from_runs(DOC, runs, requested=3, approved={"p1"}, approved_by="s") == {}


def test_failed_runs_do_not_lower_the_bar():
    # One usable run of three: a single trigger never counts.
    assert decisions_from_runs(DOC, [{"p1": hit()}, None, None], requested=3,
                               approved={"p1"}, approved_by="s") == {}
    assert "p1" in decisions_from_runs(DOC, [{"p1": hit()}, {"p1": hit()}, None], requested=3,
                                       approved={"p1"}, approved_by="s")


def test_a_line_not_approved_is_only_proposed():
    runs = [{"p2": hit(), "p3": hit()}] * 3
    decisions = decisions_from_runs(DOC, runs, requested=3, approved={"p1"}, approved_by="s")
    assert {k: d["state"] for k, d in decisions.items()} == {"p2": "proposed", "p3": "proposed"}
    outcome = apply_penalties(DOC, decisions)
    # Proposals deduct nothing and fail nothing until a person confirms.
    assert outcome.penalty_points == 0 and not outcome.knockout and outcome.proposals_pending == 2


def test_an_up_to_line_waits_for_a_person_even_when_approved():
    runs = [{"p4": hit()}] * 3
    decisions = decisions_from_runs(DOC, runs, requested=3, approved={"p4"}, approved_by="s")
    assert decisions["p4"]["state"] == "proposed" and decisions["p4"]["points"] == 4
    assert apply_penalties(DOC, decisions).proposals_pending == 1


def test_no_approver_confirms_nothing_and_unknown_keys_are_ignored():
    runs = [{"p1": hit(), "px": hit()}] * 2
    decisions = decisions_from_runs(DOC, runs, requested=3, approved={"p1"})
    assert set(decisions) == {"p1"} and decisions["p1"]["state"] == "proposed"
    with pytest.raises(ValueError):
        decisions_from_runs(DOC, runs, requested=0)


def test_an_approved_cardinal_error_fails_the_answer():
    runs = [{"p3": hit()}] * 3
    outcome = apply_penalties(DOC, decisions_from_runs(DOC, runs, requested=3, approved={"p3"},
                                                       approved_by="s"))
    assert outcome.knockout is True
