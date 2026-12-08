"""Evaluation run dispatch endpoint (POST /run)."""
from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)
# ``_stdjson`` is underscore-prefixed so the ``import *`` above skips it;
# the idempotency dispatch_hash in run_evaluation needs it explicitly.
from ._common import _stdjson  # noqa: F401
from evaluation_run_models import run_model_label
from model_availability import (
    configured_judge_model_ids,
    inactive_models_message,
    inactive_official_model_ids,
)
from models import User as DBUser
from routers.evaluations.results.method_selection import method_answer_sync
from services.usage_limits import check_active_runs_sync


def _translate_annotator_model_ids(db, project_id, model_ids, annotator_user_ids):
    """Translate synthetic ``annotator:<display>`` model ids into annotator_user_ids.

    Results grids identify human-annotator cells with a synthetic
    ``annotator:<display>`` model id (see results/by_task_model.py); the per-cell
    "Neuevaluierung" button forwards that id in ``model_ids``. Those aren't LLM
    models, so the caller's model_ids scope check would 400 them. Resolve each
    display back to the annotator's user id the same way the grid builds it
    (pseudonym when ``use_pseudonym``, else name/username), fold them into
    ``annotator_user_ids``, and strip them from ``model_ids``. Returns the
    ``(model_ids, annotator_user_ids)`` pair (each ``None`` when it empties out).

    Raises 400 if a supplied display matches no annotator on the project — better
    a clear error than a silent unscoped re-eval of the whole project.
    """
    annotator_model_ids = [
        m for m in (model_ids or []) if m.startswith("annotator:")
    ]
    if not annotator_model_ids:
        return model_ids, annotator_user_ids

    wanted_displays = {m.split(":", 1)[1] for m in annotator_model_ids}
    annotator_rows = (
        db.query(
            DBUser.id,
            DBUser.username,
            DBUser.name,
            DBUser.pseudonym,
            DBUser.use_pseudonym,
        )
        .join(Annotation, Annotation.completed_by == DBUser.id)
        .join(Task, Annotation.task_id == Task.id)
        .filter(
            Task.project_id == project_id,
            Annotation.was_cancelled == False,  # noqa: E712
        )
        .distinct()
    )
    resolved_ids = {
        r.id
        for r in annotator_rows
        if (
            r.pseudonym if (r.use_pseudonym and r.pseudonym) else (r.name or r.username)
        )
        in wanted_displays
    }
    if not resolved_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "annotator display(s) not found on this project: "
                f"{sorted(wanted_displays)}"
            ),
        )

    new_annotator_ids = list({*(annotator_user_ids or []), *resolved_ids}) or None
    new_model_ids = [m for m in model_ids if not m.startswith("annotator:")] or None
    return new_model_ids, new_annotator_ids


def _evaluated_model_ids(db, project_id: str, model_ids) -> List[str]:
    """The models whose generations a run grades: the requested ones, or
    without a model filter every model with generations on the project. An
    empty list deselects the model side (annotators only)."""
    if model_ids is not None:
        return list(dict.fromkeys(model_ids))
    rows = (
        db.query(DBLLMResponse.model_id, func.count(DBLLMResponse.id))
        .join(
            DBResponseGeneration,
            DBLLMResponse.generation_id == DBResponseGeneration.id,
        )
        .filter(DBResponseGeneration.project_id == project_id)
        .filter(DBLLMResponse.parse_status == "success")
        .group_by(DBLLMResponse.model_id)
        .order_by(func.count(DBLLMResponse.id).desc(), DBLLMResponse.model_id)
        .all()
    )
    return [model_id for model_id, _count in rows if model_id]


def _run_model_label(evaluated_model_ids: List[str]) -> str:
    """``EvaluationRun.model_id`` at dispatch: the one model a run grades,
    else ``"unknown"``, the neutral value every per-model view already
    skips (see ``evaluation_run_models``). The run's finalization relabels it
    from the generations its rows graded. A run used to carry the project's
    most common generation model, so a run restricted to another model was
    labelled (and merged) as that one."""
    return run_model_label(evaluated_model_ids)


def _store_configs_if_unconfigured(db, user, project_id: str, evaluation_configs) -> None:
    """Save a run's configs as the project's evaluation configs when the
    project has none, so a run started through the API with inline configs
    shows on the evaluations page (which lists the project's configs).
    Only for callers who may edit the evaluation config (the edit gate of
    PUT .../evaluation-config); a launcher without edit rights leaves it
    untouched. Best effort: a refused or failed save never fails the
    started run."""
    from sqlalchemy.orm.attributes import flag_modified

    import extensions
    from routers.evaluations.config import (
        merge_evaluation_config,
        validate_evaluation_config_write,
    )
    from grade_scale_history import apply_grade_scale_write
    from task_rubric_service import sheet_default_grade_scale_sync
    from task_rubric_service import remirror_project_rubrics_sync, rubric_mirrors_changed

    def _configured(project) -> bool:
        stored = project.evaluation_config or {}
        return bool(stored.get("evaluation_configs") or stored.get("multi_field_evaluations"))

    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if (
            project is None
            or _configured(project)
            or not auth_service.check_project_access(
                user, project, Permission.PROJECT_EDIT, db
            )
        ):
            db.rollback()
            return
        project = (
            db.query(Project)
            .filter(Project.id == project_id)
            .populate_existing()
            .with_for_update()
            .one()
        )
        if _configured(project):
            db.rollback()
            return
        stored = project.evaluation_config or {}
        body = {"evaluation_configs": [c.dict() for c in evaluation_configs]}
        merged = merge_evaluation_config(stored, body)
        validate_evaluation_config_write(body, merged)
        # A marked project's first grading-sheet method brings the 40 % key,
        # recorded in the key's trail, as on PUT .../evaluation-config.
        merged = apply_grade_scale_write(
            stored,
            sheet_default_grade_scale_sync(db, project.id, stored, merged, body),
            actor_id=str(user.id),
        )
        merged["label_config_version"] = project.label_config_version
        project.evaluation_config = merged
        # As PUT .../evaluation-config does after a save.
        extensions.run_after_eval_config_save(db, project, merged)
        flag_modified(project, "evaluation_config")
        if rubric_mirrors_changed(stored, project.evaluation_config):
            remirror_project_rubrics_sync(db, project.id, project.evaluation_config)
        db.commit()
    except Exception as e:  # noqa: BLE001 - the run is already started
        db.rollback()
        logger.warning(
            f"[evaluation run {project_id}] could not save the run's configs on "
            f"the project: {e}"
        )


def _can_launch_evaluation(db, user, project_id: str) -> bool:
    """Who may start an evaluation run: the same rule the app applies to its
    "run evaluation" controls, an effective project role of CONTRIBUTOR or
    higher (creator, superadmin, org admins and contributors through an
    eligible attachment, and a public project's CONTRIBUTOR visitors).
    ANNOTATORs never launch runs, also not through an access key, because a
    run spends judge budget.
    """
    return check_project_write_access(db, user, project_id)


@router.post("/run", response_model=EvaluationRunResponse)
def run_evaluation(
    http_request: Request,
    request: EvaluationRunRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Run evaluation with N:M field mapping support.

    Supports multiple prediction fields evaluated against multiple reference fields
    with different metrics per combination.
    """
    try:
        # Verify project exists
        project = db.query(Project).filter(Project.id == request.project_id).first()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{request.project_id}' not found",
            )

        # Check access permissions (read gate first, so a caller without
        # access still 403s the way every other project endpoint does).
        if not auth_service.check_project_access(
            current_user, project, Permission.PROJECT_VIEW, db
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to run evaluations on this project",
            )

        # Launch gate. PROJECT_VIEW admits every signed-in user of a PUBLIC
        # project (public_role=ANNOTATOR included), and a batch run spends the
        # org's / creator's judge budget. Only an effective CONTRIBUTOR or
        # higher may launch (see _can_launch_evaluation); ANNOTATORs, org
        # members and public visitors alike, may not.
        if not _can_launch_evaluation(db, current_user, request.project_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Only contributors or admins can run evaluations on this "
                    "project"
                ),
            )

        # Timed access window: the access group can only run evaluations while
        # the window is open (editors exempt). The launch gate above still
        # admits public CONTRIBUTOR visitors, who are not editors, so this
        # gate is load-bearing here. No-op without a window.
        enforce_project_write_window(db, current_user, project)

        # Organization context for API key resolution (Issue #1180): the
        # default rule, or the payer the caller picked among their options.
        # Only a CONTRIBUTOR or higher in an org may spend its keys
        # (min_role); an ANNOTATOR membership falls back to personal keys.
        if request.billing_organization_id:
            from org_resolution import BillingOrgNotAllowed, resolve_dispatch_org_for_project

            try:
                organization_id = resolve_dispatch_org_for_project(
                    db,
                    current_user,
                    project,
                    request.billing_organization_id,
                    min_role="CONTRIBUTOR",
                )
            except BillingOrgNotAllowed as e:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
        else:
            organization_id = resolve_user_org_for_project(
                current_user, project, db, min_role="CONTRIBUTOR"
            )

        # Validate evaluation configs
        if not request.evaluation_configs:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No evaluation configurations provided",
            )

        # A metric that only labels historical results is never computed
        # again, so a run naming one is refused (422).
        from routers.evaluations.config import reject_historical_metric

        for config in request.evaluation_configs:
            reject_historical_metric(config.metric)

        # A metric of a feature flag that is off for the caller (text_pattern,
        # variant_experiments, core 2.75) does not run; its stored config stays.
        # Neither does a withdrawn metric (FactCC, QAGS, Coherence:
        # metric_filters.WITHDRAWN_METRICS), whose stored config stays too and
        # is shown as no longer running.
        from metric_filters import is_computed_metric
        from services.evaluation.config import metric_flag_on

        enabled_configs = [
            c
            for c in request.evaluation_configs
            if c.enabled and metric_flag_on(c.metric) and is_computed_metric(c.metric)
        ]
        if not enabled_configs:
            withdrawn = sorted(
                {
                    c.metric
                    for c in request.evaluation_configs
                    if c.enabled and not is_computed_metric(c.metric)
                }
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "No enabled evaluation configurations"
                    + (
                        f": {', '.join(withdrawn)} no longer run (withdrawn metrics)"
                        if withdrawn
                        else ""
                    )
                ),
            )

        # The results grid forwards synthetic `annotator:<display>` model ids from
        # the per-cell "Neuevaluierung" button; translate them into
        # annotator_user_ids so the scope check below doesn't 400 them as unknown
        # LLM models.
        request.model_ids, request.annotator_user_ids = _translate_annotator_model_ids(
            db, request.project_id, request.model_ids, request.annotator_user_ids
        )

        # Scope-filter validation (issue #69). Reject silent no-ops where the
        # user supplies ids that don't correspond to anything on this project
        # — a silent zero-result run is worse than a 400 because it looks
        # like the worker hung. Same treatment for model_ids (existing gap).
        # An empty list deselects that side ("model generations only" sends
        # annotator_user_ids=[]); deselecting both leaves nothing to grade.
        if request.model_ids == [] and request.annotator_user_ids == []:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Select at least one model or one annotator",
            )

        if request.annotator_user_ids:
            valid_annotator_ids = {
                uid for (uid,) in db.query(Annotation.completed_by)
                .join(Task, Annotation.task_id == Task.id)
                .filter(
                    Task.project_id == request.project_id,
                    Annotation.was_cancelled == False,  # noqa: E712
                )
                .distinct()
            }
            invalid_annotators = [
                uid for uid in request.annotator_user_ids if uid not in valid_annotator_ids
            ]
            if invalid_annotators:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "annotator_user_ids contains ids without annotations on "
                        f"this project: {invalid_annotators}"
                    ),
                )

        if request.model_ids:
            valid_model_ids = {
                mid for (mid,) in db.query(DBLLMResponse.model_id)
                .join(
                    DBResponseGeneration,
                    DBLLMResponse.generation_id == DBResponseGeneration.id,
                )
                .filter(DBResponseGeneration.project_id == request.project_id)
                .distinct()
            }
            invalid_models = [
                mid for mid in request.model_ids if mid not in valid_model_ids
            ]
            if invalid_models:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "model_ids contains ids without generations on "
                        f"this project: {invalid_models}"
                    ),
                )

        if request.structure_keys:
            valid_structure_keys = {
                sk for (sk,) in db.query(DBResponseGeneration.structure_key)
                .filter(
                    DBResponseGeneration.project_id == request.project_id,
                    DBResponseGeneration.structure_key.isnot(None),
                )
                .distinct()
            }
            invalid_keys = [
                k for k in request.structure_keys if k not in valid_structure_keys
            ]
            if invalid_keys:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "structure_keys contains keys without generations on "
                        f"this project: {invalid_keys}"
                    ),
                )

        # Split configs into human-graded vs LLM-driven. Human-graded
        # metrics (e.g. korrektur_falloesung) have no worker; each writes
        # into a singleton ongoing EvaluationRun per (project, metric).
        # See services.evaluation.human_eval_runs.
        human_configs = [c for c in enabled_configs if is_human_graded_metric(c.metric)]
        llm_configs = [c for c in enabled_configs if not is_human_graded_metric(c.metric)]

        # Ensure the singleton run exists for every distinct human metric in
        # the request. Idempotent — re-clicking Run returns the same row.
        human_run_ids: List[str] = []
        for metric in {c.metric for c in human_configs}:
            human_run = get_or_create_human_eval_run(
                db, request.project_id, metric, current_user.id
            )
            human_run_ids.append(human_run.id)
        if human_run_ids:
            db.commit()

        # All-human request: nothing to dispatch to Celery. Return the
        # singleton's id as the evaluation_id so the frontend can navigate
        # straight to the ongoing human run.
        if not llm_configs:
            primary_human_id = human_run_ids[0]
            return EvaluationRunResponse(
                evaluation_id=primary_human_id,
                project_id=request.project_id,
                status="ongoing",
                message=(
                    "Human grading queue is ongoing "
                    f"({len(human_configs)} human-graded metric(s))"
                ),
                evaluation_configs_count=len(enabled_configs),
                task_id=None,
                started_at=datetime.now(),
                human_eval_run_ids=human_run_ids,
            )

        # Retired judge models (model_availability): refused before a run is
        # created, so a saved config naming one is reported here instead of
        # failing every cell at the provider.
        retired_judges = inactive_official_model_ids(
            db, (j for c in llm_configs for j in configured_judge_model_ids(c.metric_parameters))
        )
        if retired_judges:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=inactive_models_message(retired_judges),
            )

        # Create evaluation record
        # Extract unique metrics from enabled configs as evaluation_type_ids
        evaluation_type_ids = list(set(c.metric for c in llm_configs))

        evaluated_model_ids = _evaluated_model_ids(db, request.project_id, request.model_ids)
        evaluated_model_id = _run_model_label(evaluated_model_ids)

        # (H) Top-level seed propagation: when the request carries a
        # top-level seed and a config doesn't already pin its own seed in
        # metric_parameters, inject the run-level seed there. Per-config
        # `metric_parameters.seed` wins for backward-compat (override of
        # override). This keeps the worker's _resolve_param tier list
        # unchanged while letting the trigger thread one seed across all
        # judges in the run.
        def _with_run_seed(cfg_dict: dict) -> dict:
            if request.seed == None:  # noqa: E711
                return cfg_dict
            params = dict(cfg_dict.get("metric_parameters") or {})
            if "seed" not in params:
                params["seed"] = request.seed
                cfg_dict = {**cfg_dict, "metric_parameters": params}
            return cfg_dict

        dispatched_configs = [_with_run_seed(c.dict()) for c in llm_configs]

        # Idempotency guard: if the same user just dispatched an
        # evaluation against this project with the SAME config payload
        # that's still in-flight, return that run's id instead of
        # spawning a duplicate. Without this, a double-click on the
        # "Run" button dispatched two chord-fan-outs that processed
        # every cell twice — at ZJS Fälle scale that silently doubled
        # the LLM bill. 30s window covers the accidental-double-click
        # case without blocking legitimate sequential re-triggers.
        #
        # Hash includes the config payload + scope filters so two
        # legitimate distinct evals on the same project (e.g. BLEU on
        # tasks 1-10 then ROUGE on tasks 11-20) don't collapse into
        # one. Uses sha1 over a stable JSON serialization; hash lands
        # in `eval_metadata.dispatch_hash` for lookup.
        from datetime import timedelta as _td
        dispatch_payload = {
            "configs": dispatched_configs,
            "task_ids": request.task_ids or [],
            # None (no filter) and [] (side deselected) are different runs.
            "model_ids": request.model_ids,
            "annotator_user_ids": request.annotator_user_ids,
            "structure_keys": request.structure_keys or [],
            "force_rerun": request.force_rerun,
            "outdated_only": request.outdated_only,
        }
        dispatch_hash = hashlib.sha1(
            _stdjson.dumps(dispatch_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        # `datetime.now(timezone.utc)` matches the timezone-aware
        # `created_at` column (`DateTime(timezone=True)`); a naive
        # `datetime.now()` would compare local-clock-as-if-UTC and
        # silently break the 30s window on any non-UTC host.
        # Filter the hash match in Python rather than SQL: the column
        # is mapped as the generic `JSON` type (not `JSONB`), so the
        # SQLAlchemy `.astext` accessor isn't available. The 30s window
        # bounds the candidate set to a handful of rows per user/project,
        # so a Python-side scan is cheaper than adding a JSON index +
        # custom dialect SQL just for this lookup.
        recent_candidates = (
            db.query(DBEvaluationRun)
            .filter(
                DBEvaluationRun.project_id == request.project_id,
                DBEvaluationRun.created_by == current_user.id,
                DBEvaluationRun.status.in_(("pending", "running")),
                DBEvaluationRun.created_at >= datetime.now(timezone.utc) - _td(seconds=30),
            )
            .order_by(DBEvaluationRun.created_at.desc())
            .all()
        )
        recent_inflight = next(
            (
                r for r in recent_candidates
                if (r.eval_metadata or {}).get("dispatch_hash") == dispatch_hash
            ),
            None,
        )
        if recent_inflight is not None:
            return EvaluationRunResponse(
                evaluation_id=recent_inflight.id,
                project_id=request.project_id,
                status="already_running",
                message=(
                    "An evaluation by this user is already in flight on "
                    f"this project (id {recent_inflight.id}, status "
                    f"{recent_inflight.status}); returning that run instead "
                    "of dispatching a duplicate."
                ),
                evaluation_configs_count=len(enabled_configs),
                task_id=None,
                started_at=recent_inflight.created_at,
                human_eval_run_ids=human_run_ids,
            )

        check_active_runs_sync(db, current_user)  # MAX_ACTIVE_RUNS_PER_USER

        evaluation = DBEvaluationRun(
            id=str(uuid.uuid4()),
            project_id=request.project_id,
            model_id=evaluated_model_id,
            evaluation_type_ids=evaluation_type_ids,
            metrics={},
            status="pending",
            created_at=datetime.now(timezone.utc),
            created_by=current_user.id,
            samples_evaluated=0,
            eval_metadata={
                "evaluation_type": "evaluation",
                "triggered_by": current_user.id,
                # Stable hash of the dispatch payload — used by the
                # idempotency lookup to distinguish two legitimately
                # different in-flight evals from a double-click on the
                # same one.
                "dispatch_hash": dispatch_hash,
                "evaluation_configs": dispatched_configs,
                "batch_size": request.batch_size,
                "label_config_version": request.label_config_version,
                "evaluated_model_id": evaluated_model_id,  # Track model in metadata
                # Every model whose generations the run plans to grade; the
                # graded ones land in evaluated_model_ids once it is done.
                "planned_model_ids": evaluated_model_ids,
                "force_rerun": request.force_rerun,
                # A re-grade (shared/grading_basis.py): only the outdated
                # cells, the answers' rows written as drafts to release.
                "outdated_only": request.outdated_only,
                "regrade": request.outdated_only,
                "organization_id": organization_id,
                "task_ids": request.task_ids,
                "model_ids": request.model_ids,
                "annotator_user_ids": request.annotator_user_ids,
                "structure_keys": request.structure_keys,
                # (H) Run-level seed snapshotted on eval_metadata even when
                # it's None, for unambiguous post-hoc reproducibility.
                "_top_level_seed": request.seed,
                # Side-effect: human-graded singletons that were ensured for
                # this request, for traceability from the LLM run back to
                # the parallel ongoing human runs.
                "human_eval_run_ids": human_run_ids,
                # Which config of a method group is a student's official one
                # (evaluation_methods): the worker's gap-fill rule reads it.
                "method_answer": method_answer_sync(db, project),
            },
        )

        db.add(evaluation)
        db.commit()
        _store_configs_if_unconfigured(
            db, current_user, request.project_id, request.evaluation_configs
        )

        # Dispatch Celery task. Using `kwargs=` instead of `args=` keeps the
        # call site robust to future parameter additions on
        # `tasks.run_evaluation`: a positional list silently mis-binds when
        # the worker signature is reordered, whereas kwargs are matched by
        # name. (D1: previously this was a 10-element positional list.)
        try:
            task = celery_app.send_task(
                "tasks.run_evaluation",
                kwargs={
                    "evaluation_id": evaluation.id,
                    "project_id": request.project_id,
                    "evaluation_configs": dispatched_configs,
                    "batch_size": request.batch_size,
                    "label_config_version": request.label_config_version,
                    "evaluate_missing_only": not request.force_rerun,
                    "organization_id": organization_id,
                    "task_ids": request.task_ids,
                    "model_ids": request.model_ids,
                    "annotator_user_ids": request.annotator_user_ids,
                    "structure_keys": request.structure_keys,
                    **({"outdated_only": True} if request.outdated_only else {}),
                },
            )

            # Update evaluation with task ID
            evaluation.eval_metadata["celery_task_id"] = task.id
            from sqlalchemy.orm.attributes import flag_modified

            flag_modified(evaluation, "eval_metadata")
            db.commit()

            logger.info(
                f"Dispatched evaluation task {task.id} for project {request.project_id}"
            )

        except Exception as e:
            logger.error(f"Failed to dispatch evaluation task: {str(e)}")
            evaluation.status = "failed"
            evaluation.error_message = f"Failed to dispatch task: {str(e)}"
            db.commit()
            raise

        return EvaluationRunResponse(
            evaluation_id=evaluation.id,
            project_id=request.project_id,
            status="started",
            message=f"Evaluation started with {len(enabled_configs)} configurations",
            evaluation_configs_count=len(enabled_configs),
            task_id=task.id if "task" in locals() else None,
            started_at=evaluation.created_at,
            human_eval_run_ids=human_run_ids,
        )

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start evaluation: {str(e)}",
        )

