"""Latency of live gradings under load: the harness of the load test.

A live practice grade must reach the student soon after submitting, also
when a whole exam group submits at once. The budget the campaign registers
is 50 concurrent submissions with the 95th percentile of the time from
submitting to the stored grading under 45 s
(:data:`DEFAULT_SUBMISSIONS`, :data:`DEFAULT_BUDGET_S`).

Two ways to measure it, one harness:

- In CI (``tests/integration/test_live_grading_load_e2e.py``) the gradings
  run through the real worker task on the test Postgres, with a stub judge
  endpoint that answers after a fixed delay, on a pool of worker slots the
  size of the production quick lane (:func:`run_with_slots`).
- In a rehearsal against a deployment with the real judge, synthetic
  students submit (``scripts/load_test_annotation.py``, the burst user) and
  ``scripts/load_test_live_grading.py`` reads what happened from the
  database: per answer, the time from its submission to the end of its
  grading on submit (:func:`submission_latencies`).

:func:`summarize` turns the latencies into the report both print: count,
completed, failed, p50, p95, max and whether p95 is within the budget.
:func:`required_slots` says how many worker slots a given time per grading
needs to stay within the budget (the production quick lane has 4: pool
``fast`` of ``infra/helm/benger/values.yaml``, 2 replicas of 2 forks).
Percentiles use the nearest-rank rule (the smallest value with at least
``q`` percent of the values at or below it), so p95 of 50 latencies is the
48th smallest.
"""

from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

#: The registered load: concurrent submissions and the p95 budget (seconds).
DEFAULT_SUBMISSIONS = 50
DEFAULT_BUDGET_S = 45.0


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """The nearest-rank ``q``-th percentile (0 < q <= 100) of ``values``, or
    None for no values."""
    if not values:
        return None
    if not 0 < q <= 100:
        raise ValueError("q must be in (0, 100]")
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


@dataclass
class Outcome:
    """One submission: seconds from its submission to its stored grading
    (None when it never finished), and whether the grading succeeded."""

    key: str
    latency_s: Optional[float]
    ok: bool
    detail: str = ""


@dataclass
class LoadReport:
    submissions: int
    completed: int
    failed: int
    p50_s: Optional[float]
    p95_s: Optional[float]
    max_s: Optional[float]
    budget_s: float
    within_budget: bool
    failures: List[Dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "submissions": self.submissions,
            "completed": self.completed,
            "failed": self.failed,
            "p50_s": self.p50_s,
            "p95_s": self.p95_s,
            "max_s": self.max_s,
            "budget_s": self.budget_s,
            "within_budget": self.within_budget,
            "failures": self.failures,
        }


def summarize(outcomes: Sequence[Outcome], budget_s: float = DEFAULT_BUDGET_S) -> LoadReport:
    """The report of ``outcomes``. A failed or unfinished grading counts
    against the budget as an infinitely late one: the student got no grade,
    so it can never make p95 look better."""
    latencies = [
        o.latency_s if (o.ok and o.latency_s is not None) else math.inf for o in outcomes
    ]
    finished = [o.latency_s for o in outcomes if o.ok and o.latency_s is not None]
    p95 = percentile(latencies, 95)
    return LoadReport(
        submissions=len(outcomes),
        completed=len(finished),
        failed=len(outcomes) - len(finished),
        p50_s=_finite(percentile(latencies, 50)),
        p95_s=_finite(p95),
        max_s=max(finished) if finished else None,
        budget_s=budget_s,
        within_budget=p95 is not None and p95 <= budget_s,
        failures=[
            {"key": o.key, "detail": o.detail} for o in outcomes if not (o.ok and o.latency_s is not None)
        ],
    )


def _finite(value: Optional[float]) -> Optional[float]:
    return None if value is None or math.isinf(value) else value


def required_slots(
    submissions: int, job_s: float, budget_s: float = DEFAULT_BUDGET_S, q: float = 95
) -> Optional[int]:
    """The fewest worker slots with which ``submissions`` answers arriving at
    once, each graded in ``job_s`` seconds, have their ``q``-th percentile
    within ``budget_s``; None when one job alone exceeds the budget. On
    ``s`` slots the ``k``-th answer ends after ``ceil(k / s)`` jobs, so the
    nearest-rank percentile answer ``r = ceil(q / 100 * submissions)`` needs
    ``ceil(r / s) <= floor(budget_s / job_s)``."""
    if submissions < 1 or job_s <= 0:
        raise ValueError("submissions and job_s must be positive")
    waves = math.floor(budget_s / job_s)
    if waves < 1:
        return None
    rank = max(1, math.ceil(q / 100 * submissions))
    return math.ceil(rank / waves)


def run_with_slots(
    jobs: Sequence[Callable[[], Any]],
    *,
    slots: int,
    keys: Optional[Sequence[str]] = None,
    ok: Callable[[Any], bool] = lambda result: True,
    clock: Callable[[], float] = time.monotonic,
) -> List[Outcome]:
    """Run ``jobs`` as if they all arrived at once at a worker pool of
    ``slots`` slots (the quick lane's forks across its pods): each job's
    latency is the time from the common start to its end, queueing
    included. ``ok`` tells whether a job's result is a successful grading; a
    job that raises is a failed one. Outcomes come back in job order."""
    if slots < 1:
        raise ValueError("slots must be at least 1")
    keys = list(keys) if keys is not None else [str(i) for i in range(len(jobs))]
    outcomes: List[Optional[Outcome]] = [None] * len(jobs)
    start = clock()
    lock = threading.Lock()

    def one(index: int) -> None:
        try:
            result = jobs[index]()
            success = bool(ok(result))
            detail = "" if success else f"result: {result!r}"[:300]
        except Exception as exc:  # a crashed grading is a failed one
            success, detail = False, f"{type(exc).__name__}: {exc}"[:300]
        end = clock()
        with lock:
            outcomes[index] = Outcome(keys[index], end - start, success, detail)

    with ThreadPoolExecutor(max_workers=slots, thread_name_prefix="load-slot") as pool:
        for future in [pool.submit(one, i) for i in range(len(jobs))]:
            future.result()
    return [o for o in outcomes if o is not None]


def submission_latencies(db, project_id: str, since: datetime, until: Optional[datetime] = None) -> List[Outcome]:
    """Per answer submitted to ``project_id`` in ``[since, until)``: the time
    from the answer's submission (``annotations.created_at``) to the end of
    its newest grading on submit (the ``immediate`` evaluation run whose
    ``eval_metadata.annotation_id`` names it; ``completed_at``). An answer
    without a finished grading is an outcome without latency; a run that did
    not complete is a failed one."""
    from models import EvaluationRun
    from project_models import Annotation

    query = db.query(Annotation.id, Annotation.created_at).filter(
        Annotation.project_id == project_id, Annotation.created_at >= since
    )
    if until is not None:
        query = query.filter(Annotation.created_at < until)
    submitted = {str(aid): created for aid, created in query.all()}
    if not submitted:
        return []
    runs = (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.project_id == project_id,
            EvaluationRun.model_id == "immediate",
            EvaluationRun.created_at >= since,
        )
        .all()
    )
    newest: Dict[str, Any] = {}
    for run in runs:
        meta = run.eval_metadata if isinstance(run.eval_metadata, dict) else {}
        aid = str(meta.get("annotation_id") or "")
        if aid in submitted and (aid not in newest or run.created_at > newest[aid].created_at):
            newest[aid] = run
    outcomes: List[Outcome] = []
    for aid, created in sorted(submitted.items(), key=lambda item: item[1]):
        run = newest.get(aid)
        if run is None:
            outcomes.append(Outcome(aid, None, False, "no grading on submit"))
        elif run.status != "completed" or run.completed_at is None:
            outcomes.append(Outcome(aid, None, False, f"grading {run.status}"))
        else:
            outcomes.append(Outcome(aid, (run.completed_at - created).total_seconds(), True))
    return outcomes


__all__ = [
    "DEFAULT_BUDGET_S",
    "DEFAULT_SUBMISSIONS",
    "LoadReport",
    "Outcome",
    "percentile",
    "required_slots",
    "run_with_slots",
    "submission_latencies",
    "summarize",
]
