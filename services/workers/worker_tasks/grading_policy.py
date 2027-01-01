"""Grading dispatch and batch billing policy hooks, and the grading basis stamps of an immediate run.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import tasks


# Phase 5: Falllösung Celery task + persistence helpers moved to
# benger-extended/benger_extended/workers/falloesung_tasks.py.
# Registered into this Celery app via
# benger_extended.workers.register_tasks(app) at worker startup
# (see worker bootstrap at the bottom of this file).


# =============================================================================
# Unified Single-Sample Evaluation Task
# =============================================================================


def _get_grading_dispatch_policy_fn():
    """Extension hook: per-grading dispatch policy (extended edition only).

    The extended edition can re-route which org's API key a grading resolves
    against and override judge models per grading (e.g. subscription-tier
    models) — and that policy must see EVERY dispatch path (client-fired
    immediate eval, the annotation-submit hook, timer auto-submit, the
    recovery sweep), which all funnel through run_single_sample_evaluation.
    Community edition: returns None (no-op). The first package (in
    BENGER_EXTENSIONS order) that provides the getter owns the policy.
    """
    import extension_registry

    return extension_registry.first_worker_attr(
        "get_grading_dispatch_policy_fn", call=True
    )


def _unpack_grading_dispatch_policy(result):
    """``(org_id, configs, org_billing_authorized, billing_block)`` from a
    dispatch-policy result.

    The tuple grew over time; every length is still accepted:
      * 2: ``(org_id, configs)`` (oldest packages): not authorized, no block;
      * 3: adds the policy-asserted consumer-billing authorization (an
        entitled non-member on an org-pays project);
      * 4: adds the billing block (CORE 2.20): None, or why this grading must
        not run (normalized to a dict with at least ``reason``).
    Anything else raises, and the caller keeps the dispatched values.
    """
    if not isinstance(result, (tuple, list)) or len(result) not in (2, 3, 4):
        raise ValueError(f"unexpected grading dispatch policy result: {result!r}")
    org_id, configs = result[0], result[1]
    authorized = bool(result[2]) if len(result) >= 3 else False
    block = None
    if len(result) == 4 and result[3]:
        from immediate_eval_dispatch import normalize_billing_block

        block = normalize_billing_block(result[3])
    return org_id, configs, authorized, block


def _get_batch_evaluation_policy_fn():
    """The batch billing policy callable, or None (community edition, or no
    package with the hook). The first package (in BENGER_EXTENSIONS order)
    that provides the getter owns the policy."""
    import extension_registry

    return extension_registry.first_worker_attr(
        "get_batch_evaluation_policy_fn", call=True
    )


def _apply_batch_evaluation_policy(
    db, *, project, user_id, organization_id, configs, evaluation_id
):
    """Extension hook: ``(organization_id, billing_block, org_billing_authorized)``
    for a batch run.

    The extended edition may bill a batch run to another organization (for
    an exam an LMS activity points at, the connection's organization) or
    refuse it when that organization cannot pay. The third element lets a
    starter who is not a member of that organization spend its keys; it is
    derived by the policy from database state, never read from a payload.
    The policy may return the older 2-tuple (not authorized). Community
    edition, a package without the hook, a failing hook or an unexpected
    result: the dispatched organization, no block, not authorized.
    """
    try:
        policy_fn = _get_batch_evaluation_policy_fn()
        if policy_fn is None or not user_id:
            return organization_id, None, False
        result = policy_fn(
            db,
            project=project,
            user_id=str(user_id),
            organization_id=organization_id,
            configs=configs,
        )
        if not isinstance(result, (tuple, list)) or len(result) not in (2, 3):
            raise ValueError(f"unexpected batch evaluation policy result: {result!r}")
        from immediate_eval_dispatch import normalize_billing_block

        authorized = bool(result[2]) if len(result) == 3 else False
        block = normalize_billing_block(result[1])
        return result[0], block, authorized and block is None
    except Exception as policy_err:
        tasks.logger.error(
            f"[evaluation {evaluation_id}] batch billing policy failed: {policy_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return organization_id, None, False


def _batch_cell_billing_authorized(
    db, *, project_id, user_id, organization_id, configs
) -> bool:
    """Inside one evaluation cell: may the batch starter spend the keys of
    ``organization_id``?

    Re-runs the batch billing policy in this process (the flag never travels
    in the task payload). True only when the policy still names the same
    organization, refuses nothing and grants the authorization.
    """
    if not (project_id and user_id and organization_id):
        return False
    if _get_batch_evaluation_policy_fn() is None:
        return False
    try:
        from project_models import Project

        project = db.query(Project).filter(Project.id == str(project_id)).first()
    except Exception as lookup_err:
        tasks.logger.warning(
            f"Sub-task: project lookup for the billing check failed: {lookup_err}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return False
    if project is None:
        return False
    # Savepoint: a failed query inside the policy (answered with a
    # fail-closed block) must not leave the cell's session aborted. A failed
    # RELEASE rolls back to the savepoint and raises; either way the answer
    # is "not authorized", which is the fail-closed one. (The orchestrator
    # must not do this: a lost block there would bill the dispatched org.)
    try:
        with db.begin_nested():
            org_id, block, authorized = _apply_batch_evaluation_policy(
                db,
                project=project,
                user_id=user_id,
                organization_id=organization_id,
                configs=configs,
                evaluation_id=f"cell of project {project_id}",
            )
    except Exception as policy_err:
        tasks.logger.warning(
            f"Sub-task: billing check for project {project_id} failed: {policy_err}"
        )
        return False
    return bool(authorized and block is None and org_id == organization_id)


def _apply_batch_billing(db, *, evaluation, project, organization_id, configs):
    """Run the batch billing hook for ``evaluation`` (started by its
    ``triggered_by`` user).

    Returns ``(organization_id, billing_block, org_billing_authorized)``. On
    a block the run is already marked failed (``billing_blocked:<reason>``,
    the block under ``eval_metadata.billing_block``) and committed; the
    caller stops.
    """
    from datetime import datetime, timezone

    from sqlalchemy.orm.attributes import flag_modified

    triggered_by = (evaluation.eval_metadata or {}).get("triggered_by")
    org_id, block, authorized = _apply_batch_evaluation_policy(
        db,
        project=project,
        user_id=triggered_by,
        organization_id=organization_id,
        configs=configs,
        evaluation_id=evaluation.id,
    )
    if not block:
        return org_id, None, authorized

    reason = block.get("reason") or "blocked"
    message = f"billing_blocked:{reason}"[:500]
    tasks.logger.warning(
        f"[evaluation {evaluation.id}] refused by the billing policy: {reason}"
    )
    # The policy may have left the transaction aborted (a failed query
    # answers ``billing_check_failed``). The caller committed ``running``
    # before the policy ran, so nothing is lost; ``evaluation`` reloads.
    try:
        db.rollback()
    except Exception as rollback_err:  # pragma: no cover - defensive
        tasks.logger.warning(
            f"[evaluation {evaluation.id}] rollback before the block failed: "
            f"{rollback_err}"
        )
    now = datetime.now(timezone.utc)
    meta = dict(evaluation.eval_metadata or {})
    meta["billing_block"] = {**block, "checked_at": now.isoformat()}
    meta["error"] = message
    evaluation.eval_metadata = meta
    flag_modified(evaluation, "eval_metadata")
    evaluation.status = "failed"
    evaluation.error_message = message
    evaluation.completed_at = now
    db.commit()
    tasks._notify_evaluation_failed(db, evaluation)
    return organization_id, block, False


def _run_grading_finalize_hook(evaluation_run_id: str, success: bool) -> None:
    """Extension hook: settle the grading's metered-billing ledger row.

    Called once the run is terminal. Path-B dispatches (submit hook, timer
    auto-submit, sweep) have no status poller, so the worker is the only
    place that reliably observes completion. The extended implementation
    opens its own DB session and never raises. Community edition: no-op.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs("get_grading_finalize_fn"):
        try:
            finalize_fn = getter()
            if finalize_fn is None:
                continue
            finalize_fn(evaluation_run_id, success)
        except Exception as finalize_err:  # defensive: billing must not kill evals
            tasks.logger.error(
                f"[SingleSampleEval] grading finalize hook of {package} failed for "
                f"{evaluation_run_id}: {finalize_err}"
            )


def _stamp_immediate_grading_basis(task_evals, configs) -> None:
    """Record on each row of an immediate grading the grading scheme its
    config graded it on and, for a config that holds its grading on submit
    (a project in review mode, ``grading_basis.holds_first_grading``), the
    held draft review
    (``grading_basis.stamp_grading_basis(..., on_submit=True)``).

    Each config job already stores the held draft with its own row
    (``evaluation.orchestration``); this is the final pass over the run's
    rows once they are all in, and the failure handlers apply it to the rows
    committed before a run failed (:func:`_hold_committed_gradings`). A row
    that already has a review keeps it. Each row of a submitted answer
    without an origin gets ``grading_origin = "submit"`` (core 2.101). Never
    raises: a missing fingerprint only makes the row count as current until
    the next grading; a failed stamp is logged as an error.
    """
    try:
        from sqlalchemy.orm.attributes import flag_modified

        from grading_basis import ORIGIN_SUBMIT, stamp_grading_basis

        by_id = {str(c.get("id")): c for c in configs or [] if c.get("id")}
        for row in task_evals or []:
            if (
                getattr(row, "annotation_id", None)
                and not getattr(row, "generation_id", None)
                and getattr(row, "grading_origin", None) is None
            ):
                row.grading_origin = ORIGIN_SUBMIT
            config = by_id.get(str(row.evaluation_config_id))
            if config is None:
                continue
            stamped = stamp_grading_basis(row.metrics, config, on_submit=True)
            if stamped is not row.metrics:
                row.metrics = stamped
                flag_modified(row, "metrics")
    except Exception as stamp_err:  # defensive: a stamp must not fail the grading
        tasks.logger.error(f"[SingleSampleEval] grading basis stamp failed: {stamp_err}")


def _hold_committed_gradings(db, evaluation_run_id: str, configs) -> None:
    """Apply :func:`_stamp_immediate_grading_basis` to the rows a run already
    committed and commit it: the rows of a failed run (so a held grading
    stays a draft), and the rows the interactive lane wrote while the
    evaluation lane still grades the semantic metrics."""
    try:
        from models import TaskEvaluation

        rows = (
            db.query(TaskEvaluation)
            .filter(TaskEvaluation.evaluation_id == evaluation_run_id)
            .all()
        )
        _stamp_immediate_grading_basis(rows, configs)
        db.commit()
    except Exception as hold_err:
        tasks.logger.error(
            f"[SingleSampleEval] held drafts of failed run {evaluation_run_id} "
            f"not stored: {hold_err}"
        )
        db.rollback()
