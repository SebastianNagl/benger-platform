"""Shared, idempotent server-side dispatch of immediate ("KI-Votum") evaluations.

Immediate evaluation grades a single annotation right after it is submitted.
Historically it was fired ONLY by the client — the labeling page POSTs
``/immediate`` then polls. If that POST never landed (tab closed on a
strict-timer auto-submit, a network blip, or a server-side auto-submit that
never reaches the browser at all), the annotation got no grade and nothing ever
retried it.

``ensure_immediate_evaluation`` is the single, idempotent entry point that every
server-side trigger calls so a grade is produced for *every* submit:
  * ``on_annotation_created`` hook  — manual + client-present auto-submit,
  * ``auto_submit_expired_timer`` worker — absent-student timer expiry,
  * the ``/immediate`` endpoint — get-or-create; the present student polls it,
  * the hourly ``sweep_missing_immediate_evals`` beat task — backstop,
  * the ``recover_missing_immediate_evals`` CLI — one-off backfill.

Exactly-once per annotation: a dispatch is skipped when the annotation already
carries a real score of a :func:`graded_metrics` metric OR a non-failed
immediate ``EvaluationRun`` already references it (matched via the ``annotation_id`` stamped into
``eval_metadata``). Returns the ``EvaluationRun`` id (existing or new), or
``None`` when the project has no eligible immediate config or the annotation
has no answer any config can grade. Strictly additive —
only INSERTs an ``EvaluationRun`` and dispatches a Celery task.

Blocked gradings: the extended edition can refuse a grading before dispatch
(optional hook ``benger_extended.workers.get_grading_block_fn``, e.g. when no
one may pay for it). Such a grading gets ONE failed immediate run carrying
``eval_metadata.billing_block`` (reason, ``checked_at``) and no Celery task;
later attempts refresh that run instead of adding rows. Once the hook stops
blocking, the next attempt dispatches normally and stamps
``billing_block.superseded_by`` on the old run. The hourly sweep therefore
costs one lookup per blocked annotation until the block is lifted.

Held sheet judges: a Bewertungsbogen judge (``llm_judge_rubric``) on a task
without a usable sheet (``task_rubric_resolution``) is not dispatched, so it
writes no error row. The other configs of the grading still run (the held
ones are listed in ``eval_metadata.held_configs``). When nothing else is left
to grade, the grading is recorded as blocked with reason ``rubric_missing``
(same mechanism as a billing block, so the hourly sweep retries it without
the attempt cap), and :func:`dispatch_waiting_gradings` grades the waiting
answers of a task as soon as its sheet is usable.

Missing judge keys: a grading whose judges failed only because no API key
resolved for them in the project's scope is marked ``judge_key_missing``
(:func:`record_missing_judge_key`). The project owner gets one in-app notice
per project and judge per outage (:func:`notify_missing_judge_key`; a
grading that succeeds with the judge ends the outage), and the hourly
sweep does not retry the answer, since that cannot succeed until someone
adds a key; a manual retrigger still dispatches it.

Slow models: a grading whose judge is a custom model with a request
timeout longer than the quick lane leaves its calls (``grading_lane``), or
an answer whose last grading timed out, runs as
``celery_queues.SLOW_GRADING_TASK`` on its own queue with the evaluation
queue's long limits, so the judge's calls are bounded by the model's own
limits instead of the quick lane's. A grading that times out on the quick
lane is graded again on the slow lane right away
(``tasks.regrade_timed_out_grading``); one that times out on the slow lane
is graded again ten minutes later, and the hourly sweep retries on the slow
lane as well, until :data:`SLOW_LANE_MAX_TIMEOUTS` slow gradings of the
answer timed out. A partly graded answer grades again only the configs
still without a grade (:func:`timed_out_configs`). A grading whose worker
was lost counts as timed out (:func:`reap_lost_immediate_runs`).

This module lives in ``/shared`` so the api (hook, endpoint, CLI) and the
workers (auto-submit, sweep) import the same logic. It avoids importing any
api-only module at top level — the Celery dispatch is resolved lazily so it
works in both the api and worker processes.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import celery_queues
from metric_filters import (
    is_grade_bearing_metric,
    is_immediate_eligible,
    without_flagged_metrics,
)
from models import EvaluationRun, TaskEvaluation
from project_models import Annotation, Project, Task
from task_rubric_resolution import RUBRIC_MISSING, is_rubric_judge, split_held_rubric_judges

logger = logging.getLogger(__name__)

BILLING_BLOCK_KEY = "billing_block"

#: ``eval_metadata`` key listing the sheet judges a dispatched run left out.
HELD_CONFIGS_KEY = "held_configs"

#: Trigger stamped on runs that :func:`dispatch_waiting_gradings` starts.
RUBRIC_READY_TRIGGER = "rubric_ready"


def _select_immediate_configs(db, user_id, configs, project=None):
    """Extension hook: let the extended edition narrow the dispatched configs
    for one grading (e.g. pick the billing-tier judge from a free/paid pair).

    ``project`` gives the selector the billing context (e.g. an org that
    covers the grading picks the paid judge regardless of the solver's tier).

    Community edition has no such hook → returns ``configs`` unchanged. This
    makes tier-selection uniform across every server-side trigger that funnels
    through ``ensure_immediate_evaluation`` (submit hook, timer auto-submit,
    recovery sweep), so the expected-config list written below already reflects
    the single config that will run. Best-effort — never breaks dispatch.
    """
    if not configs or user_id is None:
        return configs
    import extension_registry

    # A package refused at the handshake runs no code (a direct import would
    # still find it). Billing selection is ALWAYS-gated: the runtime switch
    # does not change which judge a grading uses.
    if extension_registry.is_refused("benger_extended"):
        return configs
    try:
        from benger_extended.billing.policy import select_tier_config

        return select_tier_config(db, user_id, configs, project=project)
    except ImportError:
        return configs
    except Exception:
        logger.exception("immediate-eval config selector failed; keeping all configs")
        return configs


# --------------------------------------------------------------------------- #
# Eligibility + annotation-shape helpers (lifted from the recovery CLI so the
# script and the live path share one definition).
# --------------------------------------------------------------------------- #
def eligible_configs(project) -> list:
    """Enabled, immediate-eligible evaluation configs for a project.

    The submitter's feature flags are applied per grading on top
    (:func:`immediate_configs`). Does NOT expand
    the ``selected_methods`` shorthand (that derivation lives in an api-only
    module); callers that need it — currently only the endpoint — compute their
    own config list and pass it via ``configs=``.
    """
    cfg = project.evaluation_config or {}
    configs = cfg.get("evaluation_configs") or cfg.get("multi_field_evaluations") or []
    return [
        c
        for c in configs
        if c.get("enabled", True) and is_immediate_eligible(c.get("metric", ""))
    ]


def immediate_configs(db, user_id, configs) -> list:
    """The configs among ``configs`` that a grading on submit of ``user_id``
    runs: the immediate-eligible ones (``metric_filters.is_immediate_eligible``)
    without those whose metric belongs to a feature flag that is off for
    ``user_id`` (``metric_filters.without_flagged_metrics``, e.g.
    ``text_pattern``).

    The one rule for what a grading on submit lists and runs. The
    dispatcher stamps exactly these configs on the run it creates, the worker
    runs exactly these (and unlists any other a run lists), and the extended
    edition's ``/immediate`` endpoint selects through it too, so the results
    modal never shows a method the worker does not run. ``configs`` are the
    project's enabled configs; their order is kept. A flag that cannot be
    read answers with its registered default
    (``feature_flags.worker.flag_enabled_or_default``).
    """
    from feature_flags.worker import flag_enabled_or_default

    eligible = [c for c in configs or [] if is_immediate_eligible(c.get("metric", ""))]
    return without_flagged_metrics(
        eligible, lambda name: flag_enabled_or_default(db, user_id, name)
    )


def eligible_metrics(configs) -> set:
    return {c.get("metric", "") for c in configs}


def graded_metrics(configs) -> set:
    """The metrics of ``configs`` whose real score makes an answer count as
    graded, so that no attempt grades it again.

    The grade-bearing ones (``metric_filters.is_grade_bearing_metric``: an
    LLM judge) when ``configs`` have one, the rule of a student's score: a
    failed judge is retried even when a lexical row is in. Without one, any
    of them.
    """
    elig = eligible_metrics(configs)
    grade = {m for m in elig if is_grade_bearing_metric(m)}
    return grade or elig


def row_has_real_score_for(metrics, elig_metrics: set) -> bool:
    """True if a TaskEvaluation.metrics blob carries a non-error grading for
    any eligible metric.

    A written feedback-only result (``details.feedback_only``, core 2.41)
    counts even though its ``value`` stays null until a teacher releases it:
    the grading is done and only waits for its release. ``evaluation_planning``
    applies the same rule to "missing only" re-runs. Without it the hourly
    sweep took every held-back draft for ungraded and graded it again each
    hour until its attempt cap.
    """
    if not isinstance(metrics, dict):
        return False
    for m in elig_metrics:
        if m not in metrics:
            continue
        v = metrics[m]
        if isinstance(v, dict):
            if v.get("error"):
                continue
            if v.get("value") is not None:
                return True
            details = v.get("details")
            if isinstance(details, dict) and details.get("feedback_only") is True:
                return True
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            return True
    return False


def parse_annotation_results(annotation) -> dict:
    """annotation.result (Label-Studio regions) -> {from_name: value}. Identical
    shape handling to the ``/immediate`` endpoint."""
    out: dict = {}
    res = annotation.result
    if not (res and isinstance(res, list)):
        return out
    for region in res:
        if not isinstance(region, dict):
            continue
        from_name = region.get("from_name")
        if not from_name:
            continue
        value = region.get("value", {})
        region_type = region.get("type", "")
        if isinstance(value, str):
            out[from_name] = value
            continue
        if isinstance(value, dict) and "markdown" in value:
            out[from_name] = value["markdown"]
            continue
        if region_type == "textarea":
            texts = value.get("text", [])
            out[from_name] = "\n".join(texts) if isinstance(texts, list) else str(texts)
        elif region_type == "choices":
            choices = value.get("choices", [])
            out[from_name] = choices[0] if len(choices) == 1 else choices
        elif region_type == "rating":
            out[from_name] = value.get("rating")
        elif "text" in value:
            texts = value["text"]
            out[from_name] = "\n".join(texts) if isinstance(texts, list) else str(texts)
        else:
            for v in value.values():
                if v:
                    out[from_name] = v if isinstance(v, str) else str(v)
                    break
    return out


def _has_answer(value) -> bool:
    """True if a parsed annotation value is something a metric can grade.

    Whitespace-only text counts as empty. Numbers count (a rating of 0 is an
    answer), booleans and empty containers do not.
    """
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (int, float)):
        return True
    return bool(value)


def resolve_human_prediction(config, annotation_results: dict):
    """The annotation value ``config`` grades, or None if there is none.

    ``annotation_results`` is the ``{from_name: value}`` map from
    :func:`parse_annotation_results`. ``prediction_fields`` entries may be a
    bare field name, ``human:<field>``, ``__all_human__`` (every non-empty
    field, joined), or a model-side selector (``model:<field>``,
    ``__all_model__``). Immediate evaluation grades one human submission and
    has no model generations, so model-side selectors never resolve.

    Single source for the worker (which skips a config without a value) and
    the dispatcher (which does not dispatch when no config has one).
    """
    return resolve_human_prediction_field(config, annotation_results)[1]


def resolve_human_prediction_field(config, annotation_results: dict):
    """``(selector, value)`` of the answer ``config`` grades, else
    ``(None, None)``.

    ``selector`` is the ``prediction_fields`` entry that resolved, as the
    config spells it: the grading row records it as its field, so a config
    that lists a model-side selector first (``["__all_model__",
    "human:loesung"]``) labels the row with the answer field it graded.
    """
    results = annotation_results or {}
    for pf in (config or {}).get("prediction_fields") or []:
        if not isinstance(pf, str):
            continue
        if pf.startswith("model:") or pf == "__all_model__":
            continue
        if pf == "__all_human__":
            parts = [f"{k}: {v}" for k, v in results.items() if _has_answer(v)]
            value = "\n\n".join(parts) if parts else None
        else:
            key = pf.split(":", 1)[1] if pf.startswith("human:") else pf
            value = results.get(key)
        if _has_answer(value):
            return pf, value
    return None, None


def gradable_configs(configs, annotation_results: dict) -> list:
    """The configs that find an answer to grade in ``annotation_results``.

    Empty when the submission is empty, lacks the graded field, or every
    config reads model generations only. Dispatching then produces a run
    with no grade, so callers treat that as "nothing to grade".
    """
    return [
        c for c in configs or []
        if resolve_human_prediction(c, annotation_results) is not None
    ]


def resolve_org(db, project, user_id) -> Optional[str]:
    """Org to attribute the run to. Thin delegate kept for its importers —
    ``org_resolution.resolve_dispatch_org_for_project`` is the single source
    of truth (active membership wins; superadmins get the first-org fallback;
    ordinary non-members resolve to ``None`` → personal key)."""
    from org_resolution import resolve_dispatch_org_for_project

    return resolve_dispatch_org_for_project(db, user_id, project)


# --------------------------------------------------------------------------- #
# Idempotency lookups.
# --------------------------------------------------------------------------- #
def graded_run_id(db, annotation_id, elig_metrics: set) -> Optional[str]:
    """If the annotation already has a real eligible-metric grade, return the
    EvaluationRun id that produced it (so callers can surface the existing
    result), else None."""
    rows = (
        db.query(TaskEvaluation.evaluation_id, TaskEvaluation.metrics)
        .filter(TaskEvaluation.annotation_id == annotation_id)
        .all()
    )
    for run_id, m in rows:
        if row_has_real_score_for(m, elig_metrics):
            return str(run_id) if run_id else None
    return None


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_graded_run_id = graded_run_id


def _recent_blocked_annotations(db, project_id, recent) -> list:
    """The ``recent`` annotations whose newest immediate run is an open
    billing block (the grading was already attempted and refused)."""
    if not recent:
        return []
    wanted = {str(a.id) for a in recent}
    submitters = {str(a.completed_by) for a in recent if a.completed_by}
    if not submitters:
        return []
    runs = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.created_by.in_(submitters),
        )
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
        .all()
    )
    seen: set = set()
    blocked: set = set()
    for (meta,) in runs:
        if not isinstance(meta, dict):
            continue
        aid = str(meta.get("annotation_id") or "")
        if aid not in wanted or aid in seen:
            continue
        seen.add(aid)  # only the newest run of the annotation decides
        if _open_block(meta) is not None:
            blocked.add(aid)
    return [a for a in recent if str(a.id) in blocked]


def scan_ungraded(db, project, *, cutoff=None):
    """Find annotations on ``project`` that have no eligible immediate grade.

    Returns ``(candidates, partials)`` where:
      * ``candidate``  = ``(annotation, task)`` with ZERO eligible real-score rows,
      * ``partial``    = ``(annotation, present_metrics, missing_metrics)``,
        reported only (re-dispatching risks duplicating the present metric).
        A partly graded annotation whose last grading timed out is a
        candidate instead: its regrade grades only the configs still
        without a grade (:func:`timed_out_configs`).

    ``cutoff`` (a tz-aware datetime) excludes submits newer than it so an
    in-flight client eval isn't raced. A newer submit whose latest immediate
    run is an open billing block is kept: its grading already ran once and
    was refused, so there is nothing to race, and the sweep dispatches it as
    soon as the block is lifted. Shared by the recovery CLI and the hourly
    sweep so both agree on what "ungraded" means.

    An annotation with nothing to grade (see :func:`gradable_configs`) is
    not a candidate. A run for it would finish without a grade, so the
    sweep would dispatch it again every hour, forever. Only
    :func:`graded_metrics` grade. A sheet judge held on a task without a
    usable Bewertungsbogen (``split_held_rubric_judges``) grades nothing
    there, so on that task the rows of the other methods count, as in
    :func:`ensure_immediate_evaluation`.
    """
    cfgs = eligible_configs(project)
    if not cfgs:
        return [], []

    q = db.query(Annotation).filter(
        Annotation.project_id == project.id,
        Annotation.was_cancelled == False,  # noqa: E712
        Annotation.result.isnot(None),
    )
    if cutoff is not None:
        anns = q.filter(Annotation.created_at < cutoff).all()
        recent = q.filter(Annotation.created_at >= cutoff).all()
        anns.extend(_recent_blocked_annotations(db, project.id, recent))
    else:
        anns = q.all()
    if not anns:
        return [], []

    tasks_by_id = {
        t.id: t
        for t in db.query(Task).filter(Task.id.in_({a.task_id for a in anns})).all()
    }
    if any(is_rubric_judge(c) for c in cfgs):
        review_required = bool(getattr(project, "rubric_review_required", False))
        cfgs_by_task = {
            task_id: split_held_rubric_judges(
                db, task, cfgs, review_required=review_required
            )[0]
            for task_id, task in tasks_by_id.items()
        }
    else:
        cfgs_by_task = {}
    timed_out_ids = last_grading_timed_out_ids(db, project.id, anns)
    candidates, partials = [], []
    for a in anns:
        task_cfgs = cfgs_by_task.get(a.task_id, cfgs)
        elig = graded_metrics(task_cfgs)
        rows = (
            db.query(TaskEvaluation.metrics)
            .filter(TaskEvaluation.annotation_id == a.id)
            .all()
        )
        present = set()
        for (m,) in rows:
            if row_has_real_score_for(m, elig):
                if isinstance(m, dict):
                    present |= {k for k in m.keys() if k in elig}
        if not present:
            if not gradable_configs(cfgs, parse_annotation_results(a)):
                continue
            task = tasks_by_id.get(a.task_id)
            if task is not None:
                candidates.append((a, task))
        elif str(a.id) in timed_out_ids and ungraded_configs(db, a.id, task_cfgs):
            task = tasks_by_id.get(a.task_id)
            if task is not None:
                candidates.append((a, task))
        elif present < elig:
            partials.append((a, present, elig - present))
    return candidates, partials


# A run only blocks a new attempt while it is genuinely still in flight.
# A run that FINISHED (completed/cancelled/paused) without producing a real
# grade must not block: callers check ``graded_run_id`` first, so reaching
# here with a finished run means the attempt ended without a usable grade —
# the errored-grading case. Treating those as in-flight (status != 'failed')
# pinned the annotation forever: the retrigger endpoint answered "already in
# progress" and the hourly sweep skipped it, so a transient judge outage was
# unrecoverable without hand-editing the row.
IN_FLIGHT_RUN_STATUSES = ("pending", "queued", "running")

# How often the hourly sweep retries one annotation whose sweep runs all
# ended without a grade (a transient judge outage, a revoked key). After that
# the sweep leaves it alone; a manual retrigger still works because it does
# not go through this cap. Billing-blocked runs do not count: a blocked
# grading keeps one run and is retried until the block is lifted. A grading
# whose judge has no key at all is not retried (judge_key_missing_annotations).
SWEEP_TRIGGER = "sweep_missing_immediate_evals"
SWEEP_MAX_ATTEMPTS = 6


def sweep_attempt_counts(db, project_id) -> dict:
    """``{annotation_id: n}``: finished sweep runs per annotation of a project.

    Callers only look up annotations without a grade, so every counted run
    is a sweep attempt that produced none.
    """
    rows = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status.notin_(IN_FLIGHT_RUN_STATUSES),
            EvaluationRun.eval_metadata["trigger"].as_string() == SWEEP_TRIGGER,
        )
        .all()
    )
    counts: dict = {}
    for (meta,) in rows:
        if not isinstance(meta, dict) or meta.get(BILLING_BLOCK_KEY):
            continue
        aid = str(meta.get("annotation_id") or "")
        if aid:
            counts[aid] = counts.get(aid, 0) + 1
    return counts


# --------------------------------------------------------------------------- #
# Which lane grades an answer: the quick one, or the slow one for slow models.
# --------------------------------------------------------------------------- #
QUICK_GRADING_TASK = "tasks.run_single_sample_evaluation"
SLOW_GRADING_TASK = celery_queues.SLOW_GRADING_TASK
#: ``eval_metadata`` key: the lane a grading was dispatched on.
LANE_KEY = "lane"
LANE_QUICK = "quick"
LANE_SLOW = "slow"
#: ``eval_metadata`` key: why a grading runs on the slow lane
#: (``slow_judge_models`` with their ids, or ``previous_timeout``).
SLOW_LANE_REASON_KEY = "slow_lane_reason"
#: ``eval_metadata`` key the worker sets on a grading that ran into a time
#: limit (its own, or one of its judge calls').
TIMED_OUT_KEY = "timed_out"
#: Trigger of the regrade the worker queues when a grading times out on the
#: quick lane.
TIMEOUT_RETRY_TRIGGER = "timeout_retry"
#: The retry state's reason for an answer whose gradings timed out.
MODEL_TIMEOUT = "model_timeout"
#: Gradings of one answer on the slow lane that may time out before nothing
#: retries it any more (the retry state is then ``exhausted``, reason
#: :data:`MODEL_TIMEOUT`). The slow lane gives the judge its own limits, so
#: one that still runs out of time there is not helped by many more tries.
SLOW_LANE_MAX_TIMEOUTS = 2


def grading_task(lane: str) -> str:
    """The Celery task that grades on ``lane``."""
    return SLOW_GRADING_TASK if lane == LANE_SLOW else QUICK_GRADING_TASK


def quick_lane_call_seconds() -> float:
    """Seconds the quick lane leaves a grading's judge calls: its soft time
    limit less the wrap-up time (``call_deadline.seconds_before_soft_limit``)."""
    from ai_services.call_deadline import seconds_before_soft_limit

    soft, _hard = celery_queues.time_limits_for(QUICK_GRADING_TASK)
    return seconds_before_soft_limit(soft)


def judge_model_ids(configs) -> set:
    """The judge models the configs of a grading call."""
    ids: set = set()
    for cfg in configs or []:
        params = (cfg or {}).get("metric_parameters") or {}
        judges = params.get("judges")
        if isinstance(judges, list):
            ids.update(
                str(j["judge_model_id"])
                for j in judges
                if isinstance(j, dict) and j.get("judge_model_id")
            )
        if params.get("judge_model"):
            ids.add(str(params["judge_model"]))
    return ids


def slow_judge_models(db, configs) -> list:
    """Ids of the custom judge models of ``configs`` whose request timeout
    does not fit the quick lane (:func:`quick_lane_call_seconds`): a single
    silent stretch of such a model may last longer than the quick lane lets
    the whole grading run."""
    from ai_services.call_deadline import custom_model_request_timeout
    from models import LLMModel

    ids = judge_model_ids(configs)
    if not ids:
        return []
    rows = db.query(LLMModel).filter(LLMModel.id.in_(sorted(ids))).all()
    budget = quick_lane_call_seconds()
    return sorted(
        str(row.id)
        for row in rows
        if row.base_url and custom_model_request_timeout(row) > budget
    )


def _finished_runs_meta(db, project_id, annotations) -> list:
    """``eval_metadata`` of the finished immediate runs of the annotations,
    newest first. Blocked runs are left out: they never graded. Keyed by
    the submitters' ``created_by`` like :func:`existing_immediate_run`, so a
    lookup for one answer reads that student's runs, not the project's."""
    ids = sorted({str(a.id) for a in annotations})
    if not ids:
        return []
    submitters = sorted({str(a.completed_by) for a in annotations})
    rows = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.created_by.in_(submitters),
            EvaluationRun.status.notin_(IN_FLIGHT_RUN_STATUSES),
            EvaluationRun.eval_metadata["annotation_id"].as_string().in_(ids),
        )
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
        .all()
    )
    return [
        meta for (meta,) in rows
        if isinstance(meta, dict) and not meta.get(BILLING_BLOCK_KEY)
    ]


def last_grading_timed_out_ids(db, project_id, annotations) -> set:
    """Ids of the annotations whose newest finished grading timed out, in
    one query for all of them."""
    newest: dict = {}
    for meta in _finished_runs_meta(db, project_id, annotations):
        newest.setdefault(str(meta.get("annotation_id") or ""), meta)
    return {aid for aid, meta in newest.items() if meta.get(TIMED_OUT_KEY)}


def last_grading_timed_out(db, project_id, annotation) -> bool:
    """Whether the newest finished grading of the answer timed out."""
    return str(annotation.id) in last_grading_timed_out_ids(db, project_id, [annotation])


def slow_lane_timeout_counts(db, project_id, annotations) -> dict:
    """``{annotation_id: n}``: gradings on the slow lane that timed out."""
    counts: dict = {}
    for meta in _finished_runs_meta(db, project_id, annotations):
        if meta.get(LANE_KEY) == LANE_SLOW and meta.get(TIMED_OUT_KEY):
            aid = str(meta.get("annotation_id") or "")
            counts[aid] = counts.get(aid, 0) + 1
    return counts


def ungraded_configs(db, annotation_id, configs) -> list:
    """The configs of ``configs`` that grade (:func:`graded_metrics`) and
    have no real score of their own for the answer yet. A row is a config's
    by its ``evaluation_config_id``; a row without one counts for every
    config of its metric."""
    grade = graded_metrics(configs)
    rows = (
        db.query(TaskEvaluation.evaluation_config_id, TaskEvaluation.metrics)
        .filter(TaskEvaluation.annotation_id == annotation_id)
        .all()
    )
    scored_ids: set = set()
    scored_metrics: set = set()
    for config_id, metrics in rows:
        for metric in grade:
            if row_has_real_score_for(metrics, {metric}):
                if config_id:
                    scored_ids.add(str(config_id))
                else:
                    scored_metrics.add(metric)
    return [
        c
        for c in configs
        if c.get("metric", "") in grade
        and c.get("metric", "") not in scored_metrics
        and str(c.get("id") or "") not in scored_ids
    ]


def timed_out_configs(db, project_id, annotation, configs) -> list:
    """The configs of a partly graded answer to grade again because its last
    grading timed out: those still without a grade
    (:func:`ungraded_configs`). Empty when the last grading did not time
    out, so a config that failed for another reason is not retried."""
    if not last_grading_timed_out(db, project_id, annotation):
        return []
    return ungraded_configs(db, annotation.id, configs)


#: ``eval_metadata`` key: when the worker started the grading (UTC, ISO).
GRADING_STARTED_KEY = "grading_started_at"
#: ``eval_metadata`` key of a grading whose worker was lost
#: (:func:`reap_lost_immediate_runs`).
WORKER_LOST_KEY = "worker_lost"
#: Covers the moment between a grading's start and its stamp, and a beat
#: tick that fires a little early.
LOST_RUN_GRACE = timedelta(minutes=5)
LOST_RUN_MESSAGE = (
    "The grading worker stopped before the grading finished (it was "
    "restarted or ran out of memory); the answer is graded again."
)


def grading_lease(lane) -> timedelta:
    """How long after its start a grading on ``lane`` can still be alive:
    its task's hard time limit and :data:`LOST_RUN_GRACE`."""
    return timedelta(seconds=celery_queues.time_limits_for(grading_task(lane))[1]) + LOST_RUN_GRACE


def _grading_lost(meta, now: datetime) -> bool:
    if not isinstance(meta, dict):
        return False
    try:
        started = datetime.fromisoformat(str(meta.get(GRADING_STARTED_KEY) or ""))
    except ValueError:
        return False
    if started.tzinfo is None:
        return False
    return now - started > grading_lease(meta.get(LANE_KEY))


def reap_lost_immediate_runs(db) -> list:
    """Fail the immediate runs still in flight past their lane's
    :func:`grading_lease`: their worker was killed (a rollout past its
    grace, an OOM kill), no handler ran, and the run would count as in
    flight forever. Each is re-checked under a row lock and marked
    ``timed_out`` and :data:`WORKER_LOST_KEY`, so the hourly sweep grades
    the answer again on the slow lane, within ``SLOW_LANE_MAX_TIMEOUTS``.
    A run whose worker has not started it yet has no start stamp and is
    left alone. Returns the ids of the runs it failed."""
    from sqlalchemy.orm.attributes import flag_modified

    now = datetime.now(timezone.utc)
    candidates = [
        run_id
        for run_id, meta in db.query(EvaluationRun.id, EvaluationRun.eval_metadata).filter(
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status.in_(IN_FLIGHT_RUN_STATUSES),
        )
        if _grading_lost(meta, now)
    ]
    db.rollback()
    reaped = []
    for run_id in candidates:
        run = (
            db.query(EvaluationRun)
            .filter(EvaluationRun.id == run_id)
            .with_for_update()
            .first()
        )
        if (
            run is None
            or run.status not in IN_FLIGHT_RUN_STATUSES
            or not _grading_lost(run.eval_metadata, now)
        ):
            db.rollback()
            continue
        meta = dict(run.eval_metadata or {})
        meta[TIMED_OUT_KEY] = True
        meta[WORKER_LOST_KEY] = True
        meta["error"] = LOST_RUN_MESSAGE
        run.eval_metadata = meta
        flag_modified(run, "eval_metadata")
        run.status = "failed"
        run.error_message = LOST_RUN_MESSAGE
        run.completed_at = now
        db.commit()
        logger.error(
            "[immediate-eval] run %s failed: started at %s on the %s lane and "
            "never finished; its worker was lost",
            run_id,
            meta.get(GRADING_STARTED_KEY),
            meta.get(LANE_KEY) or LANE_QUICK,
        )
        reaped.append(str(run_id))
    return reaped


def grading_lane(db, project_id, annotation, configs) -> tuple:
    """``(lane, reason)`` for a grading of the answer with ``configs``.

    The slow lane when a judge is a custom model whose request timeout does
    not fit the quick lane (reason ``{"slow_judge_models": [...]}``), or when
    the answer's last grading timed out (``{"previous_timeout": True}``);
    else the quick lane, with reason None."""
    slow = slow_judge_models(db, configs)
    if slow:
        return LANE_SLOW, {"slow_judge_models": slow}
    if annotation is not None and last_grading_timed_out(db, project_id, annotation):
        return LANE_SLOW, {"previous_timeout": True}
    return LANE_QUICK, None


def existing_immediate_run(db, project_id, annotation):
    """An immediate EvaluationRun still IN FLIGHT for this annotation, else
    None. ``eval_metadata`` is a generic JSON column, so we filter in
    Python over the submitter's own immediate runs (a handful — keyed by
    ``created_by`` to keep the scan cheap during a large exam)."""
    runs = (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.created_by == str(annotation.completed_by),
            EvaluationRun.status.in_(IN_FLIGHT_RUN_STATUSES),
        )
        .order_by(EvaluationRun.created_at.desc())
        .limit(50)
        .all()
    )
    aid = str(annotation.id)
    for r in runs:
        meta = r.eval_metadata or {}
        if isinstance(meta, dict) and str(meta.get("annotation_id")) == aid:
            return r
    return None


# Old private spelling, kept for the extended overlay (tests/contracts/overlay_imports.json).
_existing_immediate_run = existing_immediate_run


# --------------------------------------------------------------------------- #
# Runs that handed their semantic metrics to the retired evaluation lane.
# --------------------------------------------------------------------------- #
#: ``eval_metadata`` key of a run that handed its semantic metrics to
#: ``celery_queues.HEAVY_LANE_TASK``. Until core 2.118 a grading on submit
#: ran the semantic and factuality metrics on the evaluation lane; they are
#: batch only now (``metric_filters.BATCH_ONLY_METRICS``). The key stays on
#: those runs, and a hand-off still queued when 2.118 was deployed is closed
#: with it (``tasks.close_retired_heavy_lane``).
HEAVY_LANE_KEY = "heavy_lane"

#: The error a semantic metric of such a run gets when its hand-off is closed.
HEAVY_LANE_RETIRED = "Semantic metrics no longer run on submit; batch evaluation grades them"


def _heavy_lane(run) -> dict:
    meta = run.eval_metadata if isinstance(run.eval_metadata, dict) else {}
    lane = meta.get(HEAVY_LANE_KEY)
    return lane if isinstance(lane, dict) else {}


def lock_in_flight_run(db, run_id):
    """The immediate run ``run_id``, re-read and locked (``SELECT ... FOR
    UPDATE``) until the session's next commit or rollback, when it is still
    in flight; else None, with the session rolled back.

    ``tasks.close_retired_heavy_lane`` takes it before it completes or
    settles the run, so a redelivered message never finishes a run twice.
    """
    run = (
        db.query(EvaluationRun)
        .filter(EvaluationRun.id == str(run_id))
        .populate_existing()
        .with_for_update()
        .first()
    )
    if run is None or run.status not in IN_FLIGHT_RUN_STATUSES:
        db.rollback()
        return None
    return run


def heavy_lane_job_has_row(db, run_id, judge_run_id) -> bool:
    """Whether the semantic job of ``judge_run_id`` already wrote its row."""
    return (
        db.query(TaskEvaluation.id)
        .filter(
            TaskEvaluation.evaluation_id == str(run_id),
            TaskEvaluation.judge_run_id == judge_run_id,
        )
        .first()
        is not None
    )


def write_heavy_lane_error_rows(db, run, message: str) -> int:
    """An error row with ``message`` for each semantic metric ``run`` handed
    to the retired evaluation lane that has no row yet (the minimal error row
    of a failed method on submit), so every listed method ends with a row.
    Flushes without committing, so a caller holding
    :func:`lock_in_flight_run` keeps the lock until its own commit; returns
    how many rows it wrote."""
    from grading_basis import ORIGIN_SUBMIT

    lane = _heavy_lane(run)
    written = 0
    for job in lane.get("jobs") or []:
        judge_run_id = job.get("judge_run_id") if isinstance(job, dict) else None
        if not judge_run_id or heavy_lane_job_has_row(db, run.id, judge_run_id):
            continue
        metric = job.get("metric_type") or ""
        db.add(
            TaskEvaluation(
                id=str(uuid.uuid4()),
                evaluation_id=str(run.id),
                judge_run_id=judge_run_id,
                evaluation_config_id=job.get("evaluation_config_id"),
                task_id=lane.get("task_id"),
                annotation_id=lane.get("annotation_id"),
                generation_id=None,
                field_name=job.get("field_name") or "field",
                answer_type="text",
                ground_truth="",
                prediction="",
                metrics={
                    metric: {"value": None, "method": metric, "details": {}, "error": message}
                },
                error_message=message,
                passed=False,
                grading_origin=ORIGIN_SUBMIT,
            )
        )
        written += 1
    db.flush()
    return written


# --------------------------------------------------------------------------- #
# Blocked gradings (billing policy refused the grading before dispatch).
# --------------------------------------------------------------------------- #
def normalize_billing_block(block) -> Optional[dict]:
    """A billing block as a dict with at least ``reason``, or None.

    Accepts what a policy may return: None/empty (not blocked), a dict
    (``code``, ``reason``, providers, ...), or a bare reason string.
    """
    if not block:
        return None
    if isinstance(block, dict):
        out = dict(block)
        out["reason"] = str(out.get("reason") or out.get("code") or "blocked")
        return out
    return {"reason": str(block)}


def _grading_block(db, project, user_id, configs) -> Optional[dict]:
    """Extension hook: why this grading must not be dispatched, else None.

    Community edition (or no package with the hook): None. Every package's
    hook is asked in BENGER_EXTENSIONS order and the first block wins. A
    failing hook is logged and treated as "not blocked"; the worker's
    dispatch policy still gets the final say. Each hook runs inside a
    savepoint so a failed query cannot poison the caller's session.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs("get_grading_block_fn"):
        try:
            block_fn = getter()
            if block_fn is None:
                continue
            with db.begin_nested():
                block = block_fn(db, project=project, user_id=user_id, configs=configs)
        except Exception:
            logger.exception(
                "grading block hook of %s failed for project %s; dispatching normally",
                package,
                getattr(project, "id", None),
            )
            continue
        block = normalize_billing_block(block)
        if block is not None:
            return block
    return None


def _open_block(meta) -> Optional[dict]:
    """The run's billing block if it is still the current one."""
    if not isinstance(meta, dict):
        return None
    block = meta.get(BILLING_BLOCK_KEY)
    if isinstance(block, dict) and not block.get("superseded_by"):
        return block
    return None


def latest_blocked_run(db, project_id, annotation):
    """The current blocked immediate run of ``annotation``, else None.

    Same scan pattern as ``existing_immediate_run``: the submitter's failed
    immediate runs, newest first, matched on the stamped ``annotation_id``;
    a run whose block was superseded by a later dispatch does not count.
    """
    runs = (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.created_by == str(annotation.completed_by),
            EvaluationRun.status == "failed",
        )
        .order_by(EvaluationRun.created_at.desc())
        .limit(50)
        .all()
    )
    aid = str(annotation.id)
    for r in runs:
        meta = r.eval_metadata or {}
        if (
            isinstance(meta, dict)
            and str(meta.get("annotation_id")) == aid
            and _open_block(meta) is not None
        ):
            return r
    return None


def _run_metadata(annotation, cfgs, trigger: str) -> dict:
    return {
        "evaluation_type": "immediate",
        "trigger": trigger,
        # annotation_id makes get-or-create race-free across hook/endpoint/worker.
        "annotation_id": str(annotation.id),
        "expected_config_count": len(cfgs),
        "configs": [
            {
                "id": c.get("id", c.get("metric", "")),
                "metric": c.get("metric", ""),
                "display_name": c.get("display_name", c.get("metric", "")),
            }
            for c in cfgs
        ],
    }


def record_blocked_immediate_run(
    db,
    project,
    annotation,
    *,
    user_id=None,
    configs=None,
    block,
    trigger: str = "annotation_submit",
) -> str:
    """Record that ``annotation`` cannot be graded yet; return the run id.

    Refreshes the current blocked run (new reason, ``checked_at``) when one
    exists, otherwise inserts a failed immediate ``EvaluationRun`` with the
    usual metadata plus ``billing_block``. Never dispatches. Commits.

    The run always belongs to the annotation's submitter, whatever
    ``user_id`` the caller passes: ``latest_blocked_run`` finds it by that
    owner, so repeated attempts refresh one row instead of adding more.
    """
    from sqlalchemy.orm.attributes import flag_modified

    block = normalize_billing_block(block) or {"reason": "blocked"}
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    message = f"billing_blocked:{block['reason']}"[:500]

    existing = latest_blocked_run(db, project.id, annotation)
    if existing is not None:
        meta = dict(existing.eval_metadata or {})
        previous = meta.get(BILLING_BLOCK_KEY) or {}
        meta[BILLING_BLOCK_KEY] = {
            **block,
            "first_blocked_at": previous.get("first_blocked_at")
            or previous.get("checked_at")
            or now_iso,
            "checked_at": now_iso,
        }
        meta["error"] = message
        existing.eval_metadata = meta
        existing.error_message = message
        flag_modified(existing, "eval_metadata")
        db.commit()
        return str(existing.id)

    cfgs = configs if configs is not None else eligible_configs(project)
    run_id = str(uuid.uuid4())
    meta = _run_metadata(annotation, cfgs, trigger)
    meta[BILLING_BLOCK_KEY] = {
        **block,
        "first_blocked_at": now_iso,
        "checked_at": now_iso,
    }
    meta["error"] = message
    db.add(
        EvaluationRun(
            id=run_id,
            project_id=str(project.id),
            model_id="immediate",
            evaluation_type_ids=[c.get("metric", "") for c in cfgs],
            status="failed",
            created_by=str(annotation.completed_by or user_id),
            eval_metadata=meta,
            metrics={},
            error_message=message,
            completed_at=now,
        )
    )
    db.commit()
    return run_id


# --------------------------------------------------------------------------- #
# Held sheet judges (no usable Bewertungsbogen yet).
# --------------------------------------------------------------------------- #
def held_configs_metadata(held) -> list:
    """``eval_metadata.held_configs``: the sheet judges a grading left out."""
    return [
        {
            "id": c.get("id", c.get("metric", "")),
            "metric": c.get("metric", ""),
            "display_name": c.get("display_name", c.get("metric", "")),
            "reason": RUBRIC_MISSING,
        }
        for c in held or []
    ]


def rubric_missing_block(task, held) -> dict:
    """The block of a grading that waits for the task's sheet."""
    return {
        "code": RUBRIC_MISSING,
        "reason": RUBRIC_MISSING,
        "task_id": str(task.id),
        "held_configs": held_configs_metadata(held),
    }


def split_held_configs(db, project, task, configs):
    """``(kept, held)`` of ``configs`` for one grading of ``task``.

    For dispatchers that build their own run (the extended ``/immediate``
    endpoint): the same rule :func:`ensure_immediate_evaluation` applies.
    """
    return split_held_rubric_judges(
        db,
        task,
        configs,
        review_required=bool(getattr(project, "rubric_review_required", False)),
    )


def _waiting_annotation_ids(db, project_id) -> set:
    """Annotations of a project whose newest immediate run is a held
    (``rubric_missing``) grading."""
    runs = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status == "failed",
            EvaluationRun.eval_metadata[BILLING_BLOCK_KEY]["reason"].as_string()
            == RUBRIC_MISSING,
        )
        .all()
    )
    out: set = set()
    for (meta,) in runs:
        if _open_block(meta) is not None:
            aid = str((meta or {}).get("annotation_id") or "")
            if aid:
                out.add(aid)
    return out


def dispatch_waiting_gradings(db, task_id, *, trigger: str = RUBRIC_READY_TRIGGER) -> dict:
    """Grade the answers of ``task_id`` that wait for its sheet.

    Call after a sheet of the task became usable (confirmed and active).
    Every waiting answer goes through :func:`ensure_immediate_evaluation_outcome`
    again, so the usual rules hold: an answer that got a grade meanwhile is
    left alone, a sheet that is still missing keeps the answer waiting, a
    billing block is recorded instead of a dispatch. Commits per answer; a
    failing answer is logged and does not stop the others. The hourly sweep
    stays the backstop. Returns counts (``waiting``, ``dispatched``,
    ``blocked``, ``other``, ``failed``).
    """
    counts = {"waiting": 0, "dispatched": 0, "blocked": 0, "other": 0, "failed": 0}
    task = db.query(Task).filter(Task.id == str(task_id)).first()
    if task is None:
        return counts
    project = db.query(Project).filter(Project.id == task.project_id).first()
    if (
        project is None
        or getattr(project, "deleted_at", None) is not None
        or not getattr(project, "immediate_evaluation_enabled", False)
    ):
        return counts
    waiting = _waiting_annotation_ids(db, project.id)
    if not waiting:
        return counts
    annotations = (
        db.query(Annotation)
        .filter(
            Annotation.id.in_(waiting),
            Annotation.task_id == task.id,
            Annotation.was_cancelled == False,  # noqa: E712
        )
        .order_by(Annotation.created_at)
        .all()
    )
    counts["waiting"] = len(annotations)
    for annotation in annotations:
        try:
            outcome = ensure_immediate_evaluation_outcome(
                db, project, task, annotation, trigger=trigger
            )
        except Exception:
            logger.exception(
                "[immediate-eval] waiting grading of annotation %s failed", annotation.id
            )
            db.rollback()
            counts["failed"] += 1
            continue
        if outcome.status == OUTCOME_DISPATCHED:
            counts["dispatched"] += 1
        elif outcome.status == OUTCOME_BLOCKED:
            counts["blocked"] += 1
        else:
            counts["other"] += 1
    logger.info("[immediate-eval] waiting gradings of task %s: %s", task.id, counts)
    return counts


DISPATCH_WAITING_TASK = "tasks.dispatch_waiting_gradings"


def queue_waiting_gradings(task_id) -> None:
    """Queue :func:`dispatch_waiting_gradings` for ``task_id`` on a worker.

    For request handlers (the confirm of a sheet), so the request does not
    wait for every answer of a large exam. Call after the commit that made
    the sheet usable.
    """
    _dispatch_task(
        DISPATCH_WAITING_TASK,
        {"task_id": str(task_id)},
        celery_queues.queue_for(DISPATCH_WAITING_TASK),
    )


# --------------------------------------------------------------------------- #
# Gradings whose judge has no API key in the project's scope.
# --------------------------------------------------------------------------- #
#: ``eval_metadata`` key of an immediate run whose judge found no API key:
#: ``judge_models`` (the judges without one), ``only_cause`` (every failed
#: method of the run failed for that, so retrying cannot help until a key is
#: added), ``detected_at``, ``notified`` (the judges whose missing key
#: this run reported to the project owner) and ``resolved`` (those of them a
#: later grading of the project succeeded with, which ends that outage).
JUDGE_KEY_MISSING_KEY = "judge_key_missing"

#: ``grading_retry_state`` reason of an answer the sweep leaves alone
#: because its judge has no key.
JUDGE_KEY_MISSING = "judge_key_missing"

#: The errors a judge raises when no key resolves for it: the extended
#: edition's judges (``No API key found for judge model 'm'``) and the
#: platform's LLM judge (``No AI service available for LLM judge (openai)``).
_JUDGE_KEY_MISSING_ERRORS = (
    re.compile(r"No API key found for judge model ['\"](?P<model>[^'\"]+)['\"]"),
    re.compile(r"No AI service available for LLM judge \("),
)


def missing_judge_key_model(error, judge_model: Optional[str] = None) -> Optional[str]:
    """The judge model whose key is missing when ``error`` (an exception or
    its text) says no API key resolved for the judge, else None.

    The model comes from the message when it names one, else from
    ``judge_model`` (the config's judge); a missing-key error naming neither
    still counts, as ``"unknown"``.
    """
    text = str(error or "")
    for pattern in _JUDGE_KEY_MISSING_ERRORS:
        match = pattern.search(text)
        if match is None:
            continue
        named = match.groupdict().get("model")
        return named or judge_model or "unknown"
    return None


def _notified_judge_models(db, project_id) -> set:
    """Judges whose missing key was reported for ``project_id`` and no
    grading of the project has succeeded with since (an open outage)."""
    rows = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.eval_metadata[JUDGE_KEY_MISSING_KEY].as_string().isnot(None),
        )
        .all()
    )
    notified: set = set()
    for (meta,) in rows:
        marker = meta.get(JUDGE_KEY_MISSING_KEY) if isinstance(meta, dict) else None
        if isinstance(marker, dict):
            resolved = {str(m) for m in marker.get("resolved") or []}
            notified.update(
                str(m) for m in marker.get("notified") or [] if str(m) not in resolved
            )
    return notified


def resolve_judge_key_outage(db, run_id: str, judge_models) -> None:
    """A grading on immediate run ``run_id`` succeeded with ``judge_models``,
    so their key resolves again: close the project's open notices for them,
    and a later outage of the same judge is reported anew. Commits when it
    changed anything."""
    from sqlalchemy.orm.attributes import flag_modified

    models = {str(m) for m in judge_models if m}
    run = db.query(EvaluationRun).filter(EvaluationRun.id == run_id).first()
    if run is None or not models:
        return
    marked = (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.project_id == str(run.project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.eval_metadata[JUDGE_KEY_MISSING_KEY].as_string().isnot(None),
        )
        .all()
    )
    changed = False
    for other in marked:
        marker = (other.eval_metadata or {}).get(JUDGE_KEY_MISSING_KEY)
        if not isinstance(marker, dict):
            continue
        resolved = [str(m) for m in marker.get("resolved") or []]
        closing = sorted(
            {str(m) for m in marker.get("notified") or []} & models - set(resolved)
        )
        if not closing:
            continue
        meta = dict(other.eval_metadata)
        meta[JUDGE_KEY_MISSING_KEY] = {**marker, "resolved": resolved + closing}
        other.eval_metadata = meta
        flag_modified(other, "eval_metadata")
        changed = True
    if changed:
        db.commit()


def record_missing_judge_key(
    db, run_id: str, judge_models, *, only_cause: bool
) -> list:
    """Mark immediate run ``run_id`` as failed for want of a judge key and
    return the judges the project owner has not been told about yet.

    Those are stamped on the run as ``notified`` in the same transaction,
    under a per-project lock, so concurrent gradings of one project report
    each judge once: the owner gets one notice per project and judge per
    outage (until a grading with that judge succeeds again,
    :func:`resolve_judge_key_outage`), not one per submission or sweep.
    Commits.
    """
    from sqlalchemy import text as sql_text
    from sqlalchemy.orm.attributes import flag_modified

    models = sorted({str(m) for m in judge_models if m})
    run = db.query(EvaluationRun).filter(EvaluationRun.id == run_id).first()
    if run is None or not models:
        return []
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            sql_text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
            {"k": f"{JUDGE_KEY_MISSING_KEY}:{run.project_id}"},
        )
    new = [m for m in models if m not in _notified_judge_models(db, run.project_id)]
    meta = dict(run.eval_metadata or {})
    meta[JUDGE_KEY_MISSING_KEY] = {
        "judge_models": models,
        "only_cause": bool(only_cause),
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "notified": new,
    }
    run.eval_metadata = meta
    flag_modified(run, "eval_metadata")
    db.commit()
    return new


def unmark_judge_key_notified(db, run_id: str, judge_model: str) -> None:
    """Take ``judge_model`` off the judges run ``run_id`` reported to the
    project owner, after the notice could not be sent, and clear the run's
    ``only_cause`` so the sweep retries the answer (within its attempt cap)
    and each retry tries the notice again. Commits."""
    from sqlalchemy.orm.attributes import flag_modified

    run = db.query(EvaluationRun).filter(EvaluationRun.id == run_id).first()
    marker = (run.eval_metadata or {}).get(JUDGE_KEY_MISSING_KEY) if run else None
    if not isinstance(marker, dict) or judge_model not in (marker.get("notified") or []):
        return
    meta = dict(run.eval_metadata)
    meta[JUDGE_KEY_MISSING_KEY] = {
        **marker,
        "only_cause": False,
        "notified": [m for m in marker["notified"] if m != judge_model],
    }
    run.eval_metadata = meta
    flag_modified(run, "eval_metadata")
    db.commit()


def notify_missing_judge_key(db, project, judge_model: str, *, task_id=None) -> bool:
    """Tell the owner (creator) of ``project`` in-app that its gradings on
    submit fail because ``judge_model`` has no API key in the project's
    scope. Uses the ``model_api_key_invalid`` type, so the owner's
    preference for that type decides the channels.

    Returns False when the owner wants the in-app notice but none was
    stored (the notification service swallows its own commit failure)."""
    from mailer.notification_service import NotificationService
    from models import NotificationType

    owner = getattr(project, "created_by", None)
    if not owner:
        return True
    title = getattr(project, "title", None) or str(project.id)
    created = NotificationService.create_notification(
        db=db,
        user_ids=[str(owner)],
        notification_type=NotificationType.MODEL_API_KEY_INVALID,
        title=f"Grading on submit stopped: no API key for {judge_model}",
        message=(
            f"Submissions in project '{title}' are not being graded: no API key "
            f"of the provider of the judge model {judge_model} is available in "
            "this project's scope."
        ),
        data={
            "text_key": JUDGE_KEY_MISSING,
            "project_id": str(project.id),
            "project_title": title,
            "task_id": str(task_id) if task_id else None,
            "judge_model": judge_model,
            "action_required": "add_api_key",
        },
    )
    return bool(created) or not NotificationService._user_wants_channel(
        db, str(owner), NotificationType.MODEL_API_KEY_INVALID, "in_app"
    )


def _newest_run_markers(db, project_id, annotation_ids) -> dict:
    """``{annotation_id: eval_metadata}`` of the newest finished immediate
    run on ``project_id`` of each annotation in ``annotation_ids``."""
    ids = sorted({str(a) for a in annotation_ids})
    if not ids:
        return {}
    rows = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project_id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status.notin_(IN_FLIGHT_RUN_STATUSES),
            EvaluationRun.eval_metadata["annotation_id"].as_string().in_(ids),
        )
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
        .all()
    )
    newest: dict = {}
    for (meta,) in rows:
        if not isinstance(meta, dict):
            continue
        aid = str(meta.get("annotation_id") or "")
        if aid and aid not in newest:
            newest[aid] = meta
    return newest


def _key_missing_only(meta) -> bool:
    marker = meta.get(JUDGE_KEY_MISSING_KEY) if isinstance(meta, dict) else None
    return isinstance(marker, dict) and bool(marker.get("only_cause"))


def judge_key_missing_annotations(db, project_id, annotation_ids) -> set:
    """Annotations among ``annotation_ids`` of ``project_id`` whose newest
    immediate run failed only
    because its judges had no API key. The sweep does not retry them: that
    cannot succeed until someone adds a key, and the owner was told. A
    manual retrigger still dispatches them."""
    return {
        aid for aid, meta in _newest_run_markers(db, project_id, annotation_ids).items()
        if _key_missing_only(meta)
    }


# --------------------------------------------------------------------------- #
# Will anything grade this answer again?
# --------------------------------------------------------------------------- #
RETRY_HELD = "held"
RETRY_SWEEP = "retrying"
RETRY_EXHAUSTED = "exhausted"
RETRY_NONE = "none"


def grading_retry_state(db, project, annotation) -> dict:
    """Whether an answer without a grade will still be graded by itself.

    ``state``:

    - ``held``: the newest immediate run is an open block (``reason`` says
      why, e.g. ``rubric_missing``); the sweep retries it until the block is
      lifted, without the attempt cap;
    - ``retrying``: the sweep will try again (``attempts`` of
      ``max_attempts`` used; ``reason`` ``model_timeout`` when the last
      grading timed out, so the next one runs on the slow lane);
    - ``exhausted``: the sweep stopped after ``max_attempts``, or, with
      ``reason`` ``model_timeout``, after :data:`SLOW_LANE_MAX_TIMEOUTS`
      gradings on the slow lane timed out; only a manual retrigger grades it
      now;
    - ``none``: nothing grades it automatically (no immediate grading on the
      project, the project is deleted, the sweep skips the answer because
      no configured grader has anything in it to grade, or, with ``reason``
      ``judge_key_missing``, its newest grading failed only because no API
      key resolved for its judges).

    Says nothing about an answer that already has a grade; callers ask only
    for ungraded ones.
    """
    state = {
        "state": RETRY_NONE,
        "reason": None,
        "attempts": 0,
        "max_attempts": SWEEP_MAX_ATTEMPTS,
    }
    if (
        project is None
        or getattr(project, "deleted_at", None) is not None
        or not getattr(project, "immediate_evaluation_enabled", False)
    ):
        return state
    cfgs = immediate_configs(db, annotation.completed_by, eligible_configs(project))
    if not cfgs or not gradable_configs(cfgs, parse_annotation_results(annotation)):
        return state
    blocked = latest_blocked_run(db, project.id, annotation)
    if blocked is not None:
        block = _open_block(blocked.eval_metadata) or {}
        state.update(state=RETRY_HELD, reason=block.get("reason"))
        return state
    newest = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project.id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status.notin_(IN_FLIGHT_RUN_STATUSES),
            EvaluationRun.eval_metadata["annotation_id"].as_string() == str(annotation.id),
        )
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
        .first()
    )
    if newest is not None and _key_missing_only(newest[0]):
        state["reason"] = JUDGE_KEY_MISSING
        return state
    if slow_lane_timeout_counts(db, project.id, [annotation]).get(
        str(annotation.id), 0
    ) >= SLOW_LANE_MAX_TIMEOUTS:
        state.update(state=RETRY_EXHAUSTED, reason=MODEL_TIMEOUT)
        return state
    if newest is not None and isinstance(newest[0], dict) and newest[0].get(TIMED_OUT_KEY):
        state["reason"] = MODEL_TIMEOUT
    attempts = (
        db.query(EvaluationRun.eval_metadata)
        .filter(
            EvaluationRun.project_id == str(project.id),
            EvaluationRun.model_id == "immediate",
            EvaluationRun.status.notin_(IN_FLIGHT_RUN_STATUSES),
            EvaluationRun.eval_metadata["trigger"].as_string() == SWEEP_TRIGGER,
            EvaluationRun.eval_metadata["annotation_id"].as_string() == str(annotation.id),
        )
        .all()
    )
    used = sum(
        1 for (meta,) in attempts if isinstance(meta, dict) and not meta.get(BILLING_BLOCK_KEY)
    )
    state["attempts"] = used
    state["state"] = RETRY_EXHAUSTED if used >= SWEEP_MAX_ATTEMPTS else RETRY_SWEEP
    return state


# --------------------------------------------------------------------------- #
# Portable Celery dispatch (api: send_task_safe; worker: worker_celery.app).
# --------------------------------------------------------------------------- #
def _dispatch_task(task_name: str, kwargs: dict, queue: str, countdown: int = 0):
    options = {"countdown": countdown} if countdown else {}
    try:
        from celery_client import send_task_safe  # api process

        return send_task_safe(task_name, kwargs=kwargs, queue=queue, **options)
    except Exception:
        pass
    try:
        from worker_celery import app as _app  # worker process

        return _app.send_task(task_name, kwargs=kwargs, queue=queue, **options)
    except Exception:
        from celery import current_app

        return current_app.send_task(task_name, kwargs=kwargs, queue=queue, **options)


# --------------------------------------------------------------------------- #
# The single entry point.
# --------------------------------------------------------------------------- #
OUTCOME_NO_CONFIGS = "no_configs"
OUTCOME_GRADED = "graded"
OUTCOME_IN_FLIGHT = "in_flight"
OUTCOME_TOO_RECENT = "too_recent"
OUTCOME_BLOCKED = "blocked"
OUTCOME_DISPATCHED = "dispatched"
OUTCOME_NOTHING_TO_GRADE = "nothing_to_grade"


@dataclass(frozen=True)
class EnsureOutcome:
    """What ``ensure_immediate_evaluation`` did for one annotation."""

    run_id: Optional[str]
    status: str


def ensure_immediate_evaluation(
    db,
    project,
    task,
    annotation,
    *,
    user_id=None,
    configs=None,
    trigger: str = "annotation_submit",
    min_age_minutes: int = 0,
) -> Optional[str]:
    """Idempotently ensure an immediate evaluation exists for ``annotation``.

    Returns the EvaluationRun id (existing grade's run, an in-flight run, a
    blocked run, or a newly-dispatched one), or ``None`` when there is nothing
    eligible to grade, no answer to grade, or (with ``min_age_minutes`` set)
    the submit is too recent to act on.
    """
    return ensure_immediate_evaluation_outcome(
        db,
        project,
        task,
        annotation,
        user_id=user_id,
        configs=configs,
        trigger=trigger,
        min_age_minutes=min_age_minutes,
    ).run_id


def ensure_immediate_evaluation_outcome(
    db,
    project,
    task,
    annotation,
    *,
    user_id=None,
    configs=None,
    trigger: str = "annotation_submit",
    min_age_minutes: int = 0,
) -> EnsureOutcome:
    """:func:`ensure_immediate_evaluation`, also saying which branch ran."""
    cfgs = configs if configs is not None else eligible_configs(project)
    # Only what the worker runs is listed and dispatched (feature flags of
    # the submitter included).
    cfgs = immediate_configs(db, user_id or getattr(annotation, "completed_by", None), cfgs)
    # Narrow a free/paid judge pair to the solver's tier BEFORE the expected
    # list is stamped, so all server-side triggers agree on the one config that
    # runs (community: no-op). ``user_id`` falls back to the annotation author.
    cfgs = _select_immediate_configs(
        db, user_id or getattr(annotation, "completed_by", None), cfgs, project=project
    )
    if not cfgs:
        return EnsureOutcome(None, OUTCOME_NO_CONFIGS)
    # Already graded → never re-dispatch; surface the grading run. A partly
    # graded answer whose last grading timed out grades only the configs
    # still without a grade, and keeps its real scores.
    graded = graded_run_id(db, annotation.id, graded_metrics(cfgs))
    if graded is not None:
        cfgs = timed_out_configs(db, project.id, annotation, cfgs)
        if not cfgs:
            return EnsureOutcome(graded, OUTCOME_GRADED)
    elig = eligible_metrics(cfgs)

    # A run is already in flight for this annotation → attach to it.
    existing = existing_immediate_run(db, project.id, annotation)
    if existing is not None:
        return EnsureOutcome(str(existing.id), OUTCOME_IN_FLIGHT)

    # No config finds an answer (empty submission, missing field, or only
    # model-side configs): a run would finish without a grade. Don't start
    # one. The /immediate endpoint still dispatches its own run when a
    # student asks, so the results modal shows the methods as skipped.
    annotation_results = parse_annotation_results(annotation)
    if not gradable_configs(cfgs, annotation_results):
        logger.info(
            "[immediate-eval] nothing to grade annotation=%s trigger=%s",
            annotation.id,
            trigger,
        )
        return EnsureOutcome(None, OUTCOME_NOTHING_TO_GRADE)

    # Sweep/backfill only: don't race an in-flight client eval on a fresh submit.
    if min_age_minutes:
        created = getattr(annotation, "created_at", None)
        if created is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=min_age_minutes)
            try:
                if created > cutoff:
                    return EnsureOutcome(None, OUTCOME_TOO_RECENT)
            except TypeError:
                # naive vs aware datetime — be permissive and proceed.
                pass

    user = str(user_id or annotation.completed_by)

    # A sheet judge without a usable Bewertungsbogen would only write an
    # error row. Leave it out; when nothing else is left to grade, hold the
    # whole grading until the sheet is there.
    all_cfgs = cfgs
    cfgs, held = split_held_rubric_judges(
        db,
        task,
        cfgs,
        review_required=bool(getattr(project, "rubric_review_required", False)),
    )
    if held and not gradable_configs(cfgs, annotation_results):
        run_id = record_blocked_immediate_run(
            db,
            project,
            annotation,
            user_id=user,
            configs=all_cfgs,
            block=rubric_missing_block(task, held),
            trigger=trigger,
        )
        logger.info(
            "[immediate-eval] held run=%s annotation=%s trigger=%s reason=%s",
            run_id,
            annotation.id,
            trigger,
            RUBRIC_MISSING,
        )
        return EnsureOutcome(run_id, OUTCOME_BLOCKED)
    if held and graded is None:
        graded = graded_run_id(db, annotation.id, graded_metrics(cfgs))
        if graded is not None:
            return EnsureOutcome(graded, OUTCOME_GRADED)

    # Billing may refuse the grading (extended edition). Keep one failed run
    # with the reason instead of dispatching a task that cannot run.
    block = _grading_block(db, project, user, cfgs)
    if block is not None:
        run_id = record_blocked_immediate_run(
            db,
            project,
            annotation,
            user_id=user,
            configs=cfgs,
            block=block,
            trigger=trigger,
        )
        logger.info(
            "[immediate-eval] blocked run=%s annotation=%s trigger=%s reason=%s",
            run_id,
            annotation.id,
            trigger,
            block.get("reason"),
        )
        return EnsureOutcome(run_id, OUTCOME_BLOCKED)

    eval_record_id = str(uuid.uuid4())
    meta = _run_metadata(annotation, cfgs, trigger)
    if held:
        meta[HELD_CONFIGS_KEY] = held_configs_metadata(held)
    lane, lane_reason = grading_lane(db, project.id, annotation, cfgs)
    meta[LANE_KEY] = lane
    if lane_reason:
        meta[SLOW_LANE_REASON_KEY] = lane_reason
    prior_block = latest_blocked_run(db, project.id, annotation)
    if prior_block is not None:
        from sqlalchemy.orm.attributes import flag_modified

        prior_meta = dict(prior_block.eval_metadata or {})
        prior_meta[BILLING_BLOCK_KEY] = {
            **(prior_meta.get(BILLING_BLOCK_KEY) or {}),
            "superseded_by": eval_record_id,
        }
        prior_block.eval_metadata = prior_meta
        flag_modified(prior_block, "eval_metadata")
    db.add(
        EvaluationRun(
            id=eval_record_id,
            project_id=str(project.id),
            model_id="immediate",
            evaluation_type_ids=[c.get("metric", "") for c in cfgs],
            status="running",
            created_by=user,
            eval_metadata=meta,
            metrics={},
        )
    )
    db.commit()

    try:
        _dispatch_task(
            grading_task(lane),
            {
                "evaluation_record_id": eval_record_id,
                "project_id": str(project.id),
                "task_id": str(task.id),
                "annotation_id": str(annotation.id),
                "evaluation_configs": [dict(c) for c in cfgs],
                "annotation_results": annotation_results,
                "task_data": task.data or {},
                "organization_id": resolve_org(db, project, annotation.completed_by),
                "user_id": user,
            },
            # Sourced from the routing table rather than hardcoded, but still
            # passed explicitly: the last fallback below goes through
            # `celery.current_app`, which in a bare worker/script context may
            # carry no task_routes at all.
            celery_queues.queue_for(grading_task(lane)),
        )
    except Exception:
        # The run row is already committed as "running". If the dispatch itself
        # failed (broker down), leaving it "running" would make
        # `existing_immediate_run` treat it as in-flight forever and block the
        # hourly sweep from ever retrying this annotation. Flip it to "failed"
        # so recovery picks it up, then re-raise for the caller to log.
        try:
            stuck = (
                db.query(EvaluationRun)
                .filter(EvaluationRun.id == eval_record_id)
                .first()
            )
            if stuck is not None:
                stuck.status = "failed"
                stuck.error_message = "immediate-eval dispatch failed"
                db.commit()
        except Exception:
            db.rollback()
        raise

    logger.info(
        "[immediate-eval] dispatched run=%s annotation=%s trigger=%s lane=%s metrics=%s",
        eval_record_id,
        annotation.id,
        trigger,
        lane,
        sorted(elig),
    )
    return EnsureOutcome(eval_record_id, OUTCOME_DISPATCHED)
