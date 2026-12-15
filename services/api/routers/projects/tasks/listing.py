"""Read endpoints: list project tasks, next task, single task."""
from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)
from .blinding import (
    annotator_bound_fields_or_none_async,
    blind_task_data,
    blind_task_meta,
    revealed_task_ids_async,
    visible_data_keys_by_project_async,
    visible_keys_match,
)
from annotation_submission import tasks_closed_to
from project_window import task_schedule_payload
from routers.projects.deps import ProjectAccess, require_project_access
from sqlalchemy import exists
from services.member_privacy import NameMask, project_name_mask
from services.project_access import can_read_all_task_content_async


def listing_org_role(memberships, attachment_groups, user_groups=None):
    """The role the task listing scopes by: the best attachment role of the
    caller's active memberships over the project's attachments
    (``attachment_groups``: {org_id: group_id|None}; the group role decides
    on a grouped attachment, see ``org_groups.attachment_role``). ``None``
    when no attachment gives one (participants, public visitors)."""
    from services.project_access import _best_attachment_role

    return _best_attachment_role(memberships, attachment_groups, user_groups)


def annotator_sees_assigned_only(user_role, project) -> bool:
    """Whether the task listing narrows the caller to their open assignments:
    org ANNOTATORs on projects in manual / auto assignment mode."""
    return user_role in ["ANNOTATOR", "annotator"] and project.assignment_mode in [
        "manual",
        "auto",
    ]


@router.get("/{project_id}/tasks")
async def list_project_tasks(
    project_id: str,
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    only_labeled: Optional[bool] = None,
    only_unlabeled: Optional[bool] = None,
    only_assigned: Optional[bool] = None,  # Filter for assigned tasks
    exclude_my_annotations: Optional[bool] = None,  # Exclude tasks current user has annotated
    search: Optional[str] = Query(
        None,
        description="ILIKE match against the task's JSON data, title or task id.",
    ),
    date_from: Optional[str] = Query(
        None, description="ISO date; lower bound on Task.created_at."
    ),
    date_to: Optional[str] = Query(
        None, description="ISO date; upper bound on Task.created_at."
    ),
    sort_by: Optional[str] = Query(
        None,
        description=(
            "id | title | created | completed | annotations | generations. "
            "Overrides the project's randomize_task_order when set. Tasks "
            "without a title sort last, by their number."
        ),
    ),
    sort_order: str = Query("asc", pattern="^(asc|desc)$"),
    ids_only: bool = Query(
        False,
        description=(
            "When true, skip pagination + assignment enrichment and return "
            "only the matching task IDs. Used by the data tab's "
            "'select all matching' affordance so bulk operations can act on "
            "the full filtered set without paging through 50-row windows."
        ),
    ),
    ids_limit: int = Query(
        10_000,
        ge=1,
        le=100_000,
        description="Safety cap on the ids_only response.",
    ),
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
    access: ProjectAccess = Depends(require_project_access(allow_participant=True)),
):
    """
    List tasks in a project with role-based visibility

    Role-based access:
    - Superadmin/Admin: See all tasks
    - Contributor/Manager: See all tasks in their projects
    - Annotator: Only see tasks assigned to them (if assignment_mode is 'manual' or 'auto')
    """

    # Project existence + read access enforced by require_project_access
    # (404 "Project not found" / 403 "Access denied"). The loaded project is
    # reused below for assignment_mode / randomize_task_order / etc.
    project = access.project

    # Timed access window: hide the task list from the access group before the
    # window opens (editors exempt, attempted tier exempt). No-op when the
    # project has no window. With per-task windows the list opens once one
    # task is readable and shows the access group only the readable tasks
    # (and their own submissions).
    tier = await enforce_tasks_read_window_async(
        db, current_user, project, tier=access.tier, allow_attempted=True
    )
    window_clause = await task_window_filter_async(db, current_user, project)
    # Safe Exam Browser: outside SEB a non-editor lists only the tasks they
    # already submitted (the exam itself is handed out inside SEB).
    seb_ok = await seb_request_allowed_async(
        db, current_user, project, request, tier=tier
    )

    # Check user's role and apply visibility rules
    user_with_memberships = await get_user_with_memberships_async(db, current_user.id)

    # Determine user's role in the organization
    user_role = None
    if current_user.is_superadmin:
        user_role = "superadmin"
    elif user_with_memberships and user_with_memberships.organization_memberships:
        from org_groups import (
            get_attachment_group_map_async,
            get_user_group_context_async,
        )

        user_role = listing_org_role(
            user_with_memberships.organization_memberships,
            await get_attachment_group_map_async(db, project_id),
            await get_user_group_context_async(db, str(current_user.id)),
        )

    query = select(Task).where(Task.project_id == project_id)
    if window_clause is not None:
        query = query.where(window_clause)

    # Apply role-based filtering
    if tier == TIER_ATTEMPTED or not seb_ok:
        # Attempted tier (and SEB exams outside SEB): only the caller's own
        # submissions, whatever the assignment mode — no new work handed out.
        query = query.where(own_active_annotation_exists(current_user.id))
    elif annotator_sees_assigned_only(user_role, project):
        # Annotators only see tasks assigned to them
        query = query.join(
            TaskAssignment,
            and_(
                TaskAssignment.task_id == Task.id,
                TaskAssignment.user_id == current_user.id,
                TaskAssignment.status != "completed",  # Don't show completed assignments
            ),
        )
    elif only_assigned:
        # Show only tasks with assignments (for managers/admins)
        query = query.join(TaskAssignment)

    # Apply filters
    if only_labeled:
        query = query.where(Task.is_labeled == True)  # noqa: E712
    elif only_unlabeled:
        query = query.where(Task.is_labeled == False)  # noqa: E712

    # Exclude tasks the current user has already annotated
    if exclude_my_annotations:
        query = query.outerjoin(
            Annotation,
            and_(
                Annotation.task_id == Task.id,
                Annotation.completed_by == current_user.id,
                Annotation.was_cancelled == False,  # noqa: E712
                Annotation.result.isnot(None),
                func.length(func.cast(Annotation.result, String)) > 2,
            ),
        ).where(Annotation.id == None)  # noqa: E711
        # A task that would refuse this user's submission is not open to them.
        closed = tasks_closed_to(project, current_user.id)
        if closed is not None:
            query = query.where(Task.id.notin_(closed))

    # Exclude skipped tasks based on skip_queue setting
    skip_queue = getattr(project, 'skip_queue', 'requeue_for_others')
    if exclude_my_annotations and skip_queue != 'requeue_for_me':
        # Exclude tasks this user has skipped (requeue_for_others or ignore_skipped)
        my_skips = select(SkippedTask.task_id).where(
            SkippedTask.project_id == project_id,
            SkippedTask.skipped_by == current_user.id,
        )
        query = query.where(Task.id.notin_(my_skips))

    if skip_queue == 'ignore_skipped':
        # Exclude tasks that ANY user has skipped
        any_skips = select(SkippedTask.task_id).where(
            SkippedTask.project_id == project_id,
        )
        query = query.where(Task.id.notin_(any_skips))

    # Server-side search across the task's JSON payload + id. Mirrors the
    # client-side filter that AnnotationTab used to apply after loading every
    # task into memory.
    # Blinding decides more than the payload below: a blinded caller (org
    # ANNOTATOR or participant tier) must not be able to probe hidden keys
    # through the search filter, and must not receive the cross-user
    # enrichment (annotator identities, grader emails).
    _bound_fields = await annotator_bound_fields_or_none_async(db, current_user, project)

    # Server-side search across the task's JSON payload + id. For blinded
    # callers it runs ONLY over the visible (config-bound) top-level keys —
    # searching the raw JSON would be an extraction oracle over the blinded
    # Musterlösung (the match count reveals whether a guessed prefix occurs).
    if search:
        escaped = search.replace('%', r'\%').replace('_', r'\_')
        like = f"%{escaped}%"
        if _bound_fields is None:
            query = query.where(
                or_(
                    func.cast(Task.data, String).ilike(like),
                    Task.title.ilike(like),
                    func.cast(Task.id, String).ilike(like),
                )
            )
        else:
            data_keys = (
                await visible_data_keys_by_project_async(db, {project_id: _bound_fields})
            )[project_id]
            # The title is a label every reader sees, never blinded content.
            clauses = [func.cast(Task.id, String).ilike(like), Task.title.ilike(like)]
            if data_keys:
                clauses.append(visible_keys_match(Task.data, data_keys, like))
            query = query.where(or_(*clauses))

    # created_at range; tolerate either YYYY-MM-DD or full ISO.
    def _parse_date(raw: Optional[str]):
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None

    start_dt = _parse_date(date_from)
    end_dt = _parse_date(date_to)
    if start_dt is not None:
        query = query.where(Task.created_at >= start_dt)
    if end_dt is not None:
        query = query.where(Task.created_at <= end_dt)

    # Apply ordering. An explicit `sort_by` from the client takes precedence
    # over the project's randomize_task_order — list views need deterministic
    # ordering for pagination, the labeling cycle is the consumer that wants
    # randomization. Tie-break on Task.id so OFFSET pagination stays
    # total-stable when many rows share a sort key (see migration 044 thread:
    # batch-imported rows share an exact created_at).
    direction = (lambda c: c.desc() if sort_order == "desc" else c.asc())

    if sort_by == "title":
        # Untitled tasks last in either direction, in their numbered order.
        query = query.order_by(
            direction(Task.title).nulls_last(), Task.inner_id, Task.id
        )
    elif sort_by in {"id", "created", "completed", "annotations", "generations"}:
        sort_columns = {
            "id": Task.id,
            "created": Task.created_at,
            "completed": Task.is_labeled,
            "annotations": Task.total_annotations,
            "generations": None,  # handled below — needs a join
        }
        if sort_by == "generations":
            # LEFT JOIN aggregate so tasks without generations still appear.
            gen_count_subq = (
                select(
                    Generation.task_id.label("task_id"),
                    func.count(Generation.id).label("c"),
                )
                .group_by(Generation.task_id)
                .subquery()
            )
            query = query.outerjoin(
                gen_count_subq, gen_count_subq.c.task_id == Task.id
            ).order_by(direction(func.coalesce(gen_count_subq.c.c, 0)), Task.id)
        elif sort_by == "created":
            # Tasks created in one transaction (an import) share
            # created_at: their number breaks the tie, so they list in
            # their numbered order (as the next-task pick does).
            query = query.order_by(
                direction(Task.created_at), direction(Task.inner_id), Task.id
            )
        else:
            query = query.order_by(direction(sort_columns[sort_by]), Task.id)
    elif project.randomize_task_order:
        # hashtext (not md5) — md5() is unavailable on FIPS-restricted Postgres builds.
        query = query.order_by(
            func.hashtext(func.concat(Task.id, current_user.id)),
            Task.id,
        )
    else:
        query = query.order_by(Task.created_at, Task.inner_id, Task.id)

    # Get total count before pagination. Count over the filtered query as a
    # subquery (ordering stripped — irrelevant to the count and disallowed in
    # some scalar contexts) so all joins/filters above are preserved.
    count_stmt = select(func.count()).select_from(
        query.order_by(None).subquery()
    )
    total = (await db.execute(count_stmt)).scalar() or 0

    # `ids_only` short-circuit — used by the data tab's "select all matching"
    # bulk-operation flow. Skip the pagination, generation-counts, and
    # assignment-enrichment work below and just return the filtered IDs.
    # `ids_limit` caps the response so a 100k-task project can't blow up
    # the client.
    if ids_only:
        id_rows = (
            await db.execute(query.with_only_columns(Task.id).limit(ids_limit))
        ).all()
        return {
            "ids": [tid for (tid,) in id_rows],
            "total": total,
            "truncated": total > ids_limit,
        }

    # Pagination
    tasks = (
        await db.execute(
            query.offset((page - 1) * page_size).limit(page_size)
        )
    ).scalars().all()

    task_ids = [task.id for task in tasks]

    # Per-task generation counts + the distinct model ids that produced them.
    # The model list drives the per-task "all generations" modal (one tab per
    # model); the count stays the total Generation row count so the two agree.
    generation_counts: Dict[str, int] = {}
    generation_models_by_task: Dict[str, List[str]] = {tid: [] for tid in task_ids}
    if task_ids:
        gen_counts = (
            await db.execute(
                select(Generation.task_id, func.count(Generation.id))
                .where(Generation.task_id.in_(task_ids))
                .group_by(Generation.task_id)
            )
        ).all()
        generation_counts = {task_id: count for task_id, count in gen_counts}

        gen_model_rows = (
            await db.execute(
                select(Generation.task_id, Generation.model_id)
                .where(
                    Generation.task_id.in_(task_ids),
                    Generation.model_id.isnot(None),
                )
                .distinct()
            )
        ).all()
        for tid, mid in gen_model_rows:
            if mid and mid not in generation_models_by_task.setdefault(tid, []):
                generation_models_by_task[tid].append(mid)

    # The models' display names, so the modal's tabs name a custom model
    # ("Bienenelfe-1.1") instead of its random custom-<uuid> id.
    from models import LLMModel

    page_model_ids = {m for mids in generation_models_by_task.values() for m in mids}
    generation_model_names: Dict[str, str] = (
        {
            mid: name
            for mid, name in (
                await db.execute(
                    select(LLMModel.id, LLMModel.name).where(LLMModel.id.in_(page_model_ids))
                )
            ).all()
            if name
        }
        if page_model_ids
        else {}
    )

    # Bulk-fetch all assignments for the page + the users they reference. Two
    # IN queries replace the previous per-task and per-assignment lookups
    # (which scaled as page_size + page_size × ~5 assignees per task).
    assignments_by_task: Dict[str, List[TaskAssignment]] = {tid: [] for tid in task_ids}
    users_by_id: Dict[str, User] = {}
    # Distinct people who actually DID work on each task, kept separate from
    # assignments because they live on different structures: annotators =
    # who submitted an annotation (Annotation.completed_by); reviewers = who
    # reviewed one (Annotation.reviewed_by, set post-hoc by the review
    # workflow). Graders (Korrektur) stay inside `assignments` and are split
    # out client-side via the assignment `target_type`.
    annotators_by_task: Dict[str, List[str]] = {tid: [] for tid in task_ids}
    reviewers_by_task: Dict[str, List[str]] = {tid: [] for tid in task_ids}
    if task_ids:
        page_assignments = (
            await db.execute(
                select(TaskAssignment).where(TaskAssignment.task_id.in_(task_ids))
            )
        ).scalars().all()
        for assn in page_assignments:
            assignments_by_task.setdefault(assn.task_id, []).append(assn)

        annotator_rows = (
            await db.execute(
                select(Annotation.task_id, Annotation.completed_by)
                .where(
                    Annotation.task_id.in_(task_ids),
                    Annotation.completed_by.isnot(None),
                    Annotation.was_cancelled == False,  # noqa: E712
                    Annotation.result.isnot(None),
                    func.cast(Annotation.result, String) != "[]",
                )
                .distinct()
            )
        ).all()
        for tid, uid in annotator_rows:
            if uid and uid not in annotators_by_task.setdefault(tid, []):
                annotators_by_task[tid].append(uid)

        reviewer_rows = (
            await db.execute(
                select(Annotation.task_id, Annotation.reviewed_by)
                .where(
                    Annotation.task_id.in_(task_ids),
                    Annotation.reviewed_by.isnot(None),
                )
                .distinct()
            )
        ).all()
        for tid, uid in reviewer_rows:
            if uid and uid not in reviewers_by_task.setdefault(tid, []):
                reviewers_by_task[tid].append(uid)

        user_ids = {a.user_id for a in page_assignments if a.user_id}
        user_ids |= {uid for uids in annotators_by_task.values() for uid in uids}
        user_ids |= {uid for uids in reviewers_by_task.values() for uid in uids}
        if user_ids:
            user_rows = (
                await db.execute(select(User).where(User.id.in_(user_ids)))
            ).scalars().all()
            users_by_id = {u.id: u for u in user_rows}

    # LMS accounts appear by pseudonym, without email, unless the caller may
    # see real names on this project (D8). Blinded callers only get their
    # own rows below, which are never masked.
    name_mask = (
        await project_name_mask(
            db, users_by_id.values(), viewer=current_user, project_id=project_id
        )
        if users_by_id and _bound_fields is None
        else NameMask()
    )

    def _people(uids: List[str]) -> List[Dict[str, str]]:
        """Resolve a list of user ids to lightweight {id, name} dicts,
        skipping ids whose User row wasn't fetched (e.g. deleted user)."""
        people = []
        for uid in uids:
            resolved = users_by_id.get(uid)
            if resolved is not None:
                people.append({"id": uid, "name": name_mask.label(resolved)})
        return people

    # Annotator blinding (extended #56): reduce task.data to the label-config-
    # bound keys for annotator-tier users so unbound reference/gold keys
    # (musterloesung, ground_truth, …) never ship in the payload. Editor-tier
    # roles get the full data; reveal-enabled projects un-blind tasks the user
    # has already submitted. See tasks/blinding.py for the policy.
    _revealed_ids = (
        await revealed_task_ids_async(db, current_user, project, [t.id for t in tasks])
        if _bound_fields is not None
        else set()
    )

    # Every grading sheet of the page's tasks that is not archived (active
    # and candidates, e.g. a method's own sheet), for readers of all task
    # content: task.data["bewertungsbogen"] mirrors only the active one.
    rubrics_by_task: Optional[Dict[str, List[dict]]] = None
    if _bound_fields is None and await can_read_all_task_content_async(
        db, current_user, project
    ):
        from task_rubric_summaries import task_rubric_summaries_async

        rubrics_by_task = await task_rubric_summaries_async(db, [t.id for t in tasks])

    # Enrich tasks with assignment information
    result = []
    for task in tasks:
        task_dict = {
            "id": task.id,
            "inner_id": task.inner_id,
            "title": task.title,
            "data": (
                task.data
                if _bound_fields is None or task.id in _revealed_ids
                else blind_task_data(task.data, _bound_fields)
            ),
            # Blinded callers see the tags and public benchmark descriptors
            # only, never the audit log (edit before/after values).
            "meta": blind_task_meta(task.meta, _bound_fields),
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "is_labeled": task.is_labeled,
            "total_annotations": task.total_annotations,
            "cancelled_annotations": task.cancelled_annotations,
            "total_generations": generation_counts.get(task.id, 0),
            "generation_models": generation_models_by_task.get(task.id, []),
            "generation_model_names": {
                mid: generation_model_names[mid]
                for mid in generation_models_by_task.get(task.id, [])
                if mid in generation_model_names
            },
            "project_id": task.project_id,
            "llm_responses": getattr(task, "llm_responses", None),
            "llm_evaluations": getattr(task, "llm_evaluations", None),
            "assignments": [],
            # Who actually annotated / reviewed this task (distinct from the
            # assignment list above). Annotators come from completed_by,
            # reviewers from reviewed_by; both are [{id, name}].
            # Blinded callers see only THEMSELVES here: other students'
            # identities (and below, grader emails) are editor material.
            "annotators": _people(
                annotators_by_task.get(task.id, [])
                if _bound_fields is None
                else [u for u in annotators_by_task.get(task.id, []) if u == str(current_user.id)]
            ),
            "reviewers": _people(
                reviewers_by_task.get(task.id, [])
                if _bound_fields is None
                else [u for u in reviewers_by_task.get(task.id, []) if u == str(current_user.id)]
            ),
            # Keep tags for backward compatibility temporarily
            "tags": task.meta.get("tags", []) if task.meta else [],
            # The task's own schedule and the effective window / time limit.
            **task_schedule_payload(project, task),
        }
        if rubrics_by_task is not None:
            # [{id, title, status, review_state, source, generator_model_id,
            #   generator_model_name, total_points}], active first.
            task_dict["rubrics"] = rubrics_by_task.get(task.id, [])

        for assignment in assignments_by_task.get(task.id, []):
            if _bound_fields is not None and str(assignment.user_id) != str(current_user.id):
                # Non-editors only see their own assignment rows.
                continue
            assigned_user = users_by_id.get(assignment.user_id)
            if assigned_user is None:
                continue
            task_dict["assignments"].append(
                {
                    "id": assignment.id,
                    "user_id": assignment.user_id,
                    "user_name": name_mask.label(assigned_user),
                    "user_email": name_mask.email(assigned_user),
                    "status": assignment.status,
                    "priority": getattr(assignment, "priority", 0),
                    "due_date": getattr(assignment, "due_date", None),
                    "assigned_at": assignment.assigned_at,
                    # 'task' = annotator assignment; 'annotation'/'generation'
                    # = item-level Korrektur grader assignment. The client
                    # splits the "Assigned To" and "Graders" columns on this.
                    "target_type": getattr(assignment, "target_type", "task")
                    or "task",
                }
            )

        result.append(task_dict)

    # Return paginated response
    import math

    return {
        "items": result,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": math.ceil(total / page_size) if total > 0 else 0,
    }


def _window_where(clause) -> tuple:
    """``clause`` as extra ``where`` arguments (none when it is None)."""
    return () if clause is None else (clause,)


def _next_task_order(project, current_user) -> tuple:
    """ORDER BY of the next-task pick: per-user shuffled, or sequential by
    creation. Tasks created in one transaction share ``created_at``, so the
    task number and the id break ties (the pick was arbitrary before)."""
    if project.randomize_task_order:
        return (func.hashtext(func.concat(Task.id, current_user.id)), Task.id)
    return (Task.created_at, Task.inner_id, Task.id)


async def _nothing_left(db: AsyncSession, project_id: str, user_id, detail: str) -> dict:
    """/next answer when this user has no task left to take: ``remaining`` 0
    tells the project page not to offer a labeling page with nothing on it,
    and ``user_completed_tasks`` (tasks the user annotated) tells a user who
    is done apart from one who was given no work."""
    annotated = (
        await db.execute(
            select(func.count(Task.id)).where(
                Task.project_id == project_id,
                own_active_annotation_exists(user_id),
            )
        )
    ).scalar() or 0
    return {
        "detail": detail,
        "task": None,
        "remaining": 0,
        "user_completed_tasks": annotated,
    }


async def _sees_assigned_only(db: AsyncSession, current_user, project) -> bool:
    """Whether the task listing narrows this caller to their assignments,
    by the same role rule as ``list_project_tasks``."""
    if current_user.is_superadmin:
        return False
    user = await get_user_with_memberships_async(db, current_user.id)
    if not user or not user.organization_memberships:
        return False
    from org_groups import (
        get_attachment_group_map_async,
        get_user_group_context_async,
    )

    role = listing_org_role(
        user.organization_memberships,
        await get_attachment_group_map_async(db, project.id),
        await get_user_group_context_async(db, str(current_user.id)),
    )
    return annotator_sees_assigned_only(role, project)


@router.get("/{project_id}/next")
async def get_next_task(
    project_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get next task for current user to annotate - supports multi-user annotation

    Fixed Issue #254: Multi-user annotation bug where tasks were marked as completed globally.

    Changes:
    - Uses LEFT JOIN to filter out tasks already annotated by CURRENT USER only
    - Maintains backward compatibility with global is_labeled field for analytics
    - Returns user-specific completion metrics (user_completed_tasks field)
    - Enables multiple users to independently annotate the same tasks

    Returns:
        dict: Contains task, remaining tasks for user, user completion metrics
    """

    # Check if project uses task assignment
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        return {"detail": "Project not found", "task": None}

    tier = await get_project_access_tier_async(
        db, current_user, project_id, project=project
    )
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")
    if tier == TIER_ATTEMPTED:
        # Read-only submission: nothing new to hand out.
        return await _nothing_left(db, project_id, current_user.id, "No tasks available")

    # Timed access window: no next task to hand out before the window opens
    # (editors exempt). With per-task windows: none before the first task
    # opens, and only a task whose effective window takes answers now.
    await enforce_tasks_read_window_async(db, current_user, project, tier=tier)
    writable = await task_window_filter_async(db, current_user, project, write=True)
    # Safe Exam Browser: the next task is by definition unsubmitted content.
    # Outside SEB, a user with nothing left to do gets the normal "done"
    # answer instead of a 403.
    if not await seb_request_allowed_async(db, current_user, project, request, tier=tier):
        # The user's work: their assignments in manual/auto mode, else all tasks.
        own_work = [Task.project_id == project_id]
        if project.assignment_mode in ("manual", "auto"):
            own_work.append(
                exists().where(
                    TaskAssignment.task_id == Task.id,
                    TaskAssignment.user_id == str(current_user.id),
                )
            )
        total = (
            await db.execute(select(func.count(Task.id)).where(*own_work))
        ).scalar() or 0
        # Submitted or skipped: nothing left for this user on that task.
        finished = or_(
            own_active_annotation_exists(current_user.id),
            exists().where(
                SkippedTask.task_id == Task.id,
                SkippedTask.skipped_by == str(current_user.id),
            ),
        )
        done = (
            await db.execute(select(func.count(Task.id)).where(*own_work, finished))
        ).scalar() or 0
        if total and done >= total:
            return await _nothing_left(db, project_id, current_user.id, "No tasks available")
        await enforce_seb_async(db, current_user, project, request, tier=tier)

    # Find next task based on assignment mode
    if project.assignment_mode == "manual":
        # Manual mode: only return pre-assigned tasks
        assignment = (
            await db.execute(
                select(TaskAssignment)
                .join(Task)
                .where(
                    Task.project_id == project_id,
                    TaskAssignment.user_id == current_user.id,
                    TaskAssignment.status.in_(["assigned", "in_progress"]),
                    *_window_where(writable),
                )
                .order_by(
                    TaskAssignment.priority.desc(),
                    TaskAssignment.due_date.asc().nullsfirst(),
                    Task.created_at,
                )
            )
        ).scalars().first()

        if not assignment:
            if not await _sees_assigned_only(db, current_user, project):
                # The labeling page fills its queue from the task listing,
                # which offers this caller unassigned tasks too, so /next
                # cannot say nothing is left for them.
                return {"detail": "No more assigned tasks", "task": None}
            return await _nothing_left(db, project_id, current_user.id, "No more assigned tasks")

        next_task = (
            await db.execute(select(Task).where(Task.id == assignment.task_id))
        ).scalar_one_or_none()

        # Update assignment status to in_progress if it was assigned
        if assignment.status == "assigned":
            assignment.status = "in_progress"
            assignment.started_at = datetime.now()
            await db.commit()

    elif project.assignment_mode == "auto":
        # Auto mode (pull model): resume existing assignment or auto-assign on demand

        # Phase 1: Check for existing active assignment (resume in-progress work)
        # Exclude tasks the user has skipped (skip creates SkippedTask but
        # doesn't cancel the assignment, so we filter here)
        user_skipped_tasks = select(SkippedTask.task_id).where(
            SkippedTask.project_id == project_id,
            SkippedTask.skipped_by == current_user.id,
        )
        assignment = (
            await db.execute(
                select(TaskAssignment)
                .join(Task)
                .where(
                    Task.project_id == project_id,
                    TaskAssignment.user_id == current_user.id,
                    TaskAssignment.status.in_(["assigned", "in_progress"]),
                    TaskAssignment.task_id.notin_(user_skipped_tasks),
                    *_window_where(writable),
                )
                .order_by(
                    TaskAssignment.priority.desc(),
                    TaskAssignment.due_date.asc().nullsfirst(),
                    Task.created_at,
                )
            )
        ).scalars().first()

        if assignment:
            next_task = (
                await db.execute(select(Task).where(Task.id == assignment.task_id))
            ).scalar_one_or_none()
            if assignment.status == "assigned":
                assignment.status = "in_progress"
                assignment.started_at = datetime.now()
                await db.commit()
        else:
            # Phase 2: Auto-assign a new task on demand

            # Determine ordering: randomized per-user or sequential
            order_clauses = _next_task_order(project, current_user)

            # Build skip exclusion queries (same pattern as open mode)
            skip_queue = getattr(project, 'skip_queue', 'requeue_for_others')
            my_skips_query = None
            any_skips_query = None

            if skip_queue != 'requeue_for_me':
                my_skips_query = select(SkippedTask.task_id).where(
                    SkippedTask.project_id == project_id,
                    SkippedTask.skipped_by == current_user.id,
                )

            if skip_queue == 'ignore_skipped':
                any_skips_query = select(SkippedTask.task_id).where(
                    SkippedTask.project_id == project_id,
                )

            # Find candidate task: not annotated by this user
            # Use NOT IN subquery instead of outerjoin (FOR UPDATE requires no outer joins)
            user_annotated_tasks = select(Annotation.task_id).where(
                Annotation.completed_by == current_user.id,
                Annotation.task_id.in_(
                    select(Task.id).where(Task.project_id == project_id)
                ),
            )

            candidate_query = (
                select(Task)
                .where(
                    Task.project_id == project_id,
                    Task.id.notin_(user_annotated_tasks),
                    *_window_where(writable),
                )
            )

            # Enforce maximum_annotations: exclude tasks at the limit
            closed = tasks_closed_to(project, current_user.id)
            if closed is not None:
                candidate_query = candidate_query.where(Task.id.notin_(closed))

                # Also exclude tasks with enough active assignments (reserved slots)
                # Prevents wasteful double-assignment when users request /next sequentially
                tasks_at_max_assignments = (
                    select(TaskAssignment.task_id)
                    .join(Task)
                    .where(
                        Task.project_id == project_id,
                        TaskAssignment.status.in_(["assigned", "in_progress"]),
                    )
                    .group_by(TaskAssignment.task_id)
                    .having(func.count(TaskAssignment.id) >= project.maximum_annotations)
                )
                candidate_query = candidate_query.where(
                    Task.id.notin_(tasks_at_max_assignments)
                )

            # Apply skip exclusions
            if my_skips_query is not None:
                candidate_query = candidate_query.where(Task.id.notin_(my_skips_query))
            if any_skips_query is not None:
                candidate_query = candidate_query.where(Task.id.notin_(any_skips_query))

            # Concurrency-safe: SELECT FOR UPDATE SKIP LOCKED
            # If another transaction locks a row, skip it and take the next one
            candidate_task = (
                await db.execute(
                    candidate_query
                    .order_by(*order_clauses)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().first()

            if candidate_task:
                # Create assignment on the fly (self-assignment)
                new_assignment = TaskAssignment(
                    id=str(uuid.uuid4()),
                    task_id=candidate_task.id,
                    user_id=current_user.id,
                    assigned_by=current_user.id,
                    status="in_progress",
                    started_at=datetime.now(),
                )
                db.add(new_assignment)
                await db.commit()
                next_task = candidate_task
            else:
                next_task = None

    else:
        # Open mode - find any task the user hasn't annotated
        # Note: Annotation and sqlalchemy functions already imported at module level

        # Determine ordering: randomized per-user or sequential
        order_clauses = _next_task_order(project, current_user)

        # First, check if user has any tasks with drafts (incomplete annotations)
        # A draft has: draft field populated, result field empty
        task_with_draft = (
            await db.execute(
                select(Task)
                .join(Annotation, Annotation.task_id == Task.id)
                .where(
                    Task.project_id == project_id,
                    *_window_where(writable),
                    Annotation.completed_by == current_user.id,
                    Annotation.draft.isnot(None),
                    func.length(func.cast(Annotation.draft, String)) > 2,  # Not empty "[]"
                    or_(
                        Annotation.result.is_(None),
                        func.length(func.cast(Annotation.result, String)) <= 2,  # Empty "[]" or null
                    ),
                )
                .order_by(*order_clauses)
            )
        ).scalars().first()

        # Build skip exclusion queries based on skip_queue setting
        skip_queue = getattr(project, 'skip_queue', 'requeue_for_others')
        my_skips_query = None
        any_skips_query = None

        if skip_queue != 'requeue_for_me':
            my_skips_query = select(SkippedTask.task_id).where(
                SkippedTask.project_id == project_id,
                SkippedTask.skipped_by == current_user.id,
            )

        if skip_queue == 'ignore_skipped':
            any_skips_query = select(SkippedTask.task_id).where(
                SkippedTask.project_id == project_id,
            )

        if task_with_draft:
            # Return the task with draft to continue where user left off
            next_task = task_with_draft
        else:
            # No draft found, find any task the user hasn't annotated yet
            unannotated_query = (
                select(Task)
                .where(Task.project_id == project_id, *_window_where(writable))
                .outerjoin(
                    Annotation,
                    and_(
                        Annotation.task_id == Task.id,
                        Annotation.completed_by == current_user.id,
                    ),
                )
                .where(Annotation.id == None)  # User hasn't annotated this task  # noqa: E711
            )
            # Nor a task that would refuse this user's submission.
            closed = tasks_closed_to(project, current_user.id)
            if closed is not None:
                unannotated_query = unannotated_query.where(Task.id.notin_(closed))

            # Apply skip exclusions
            if my_skips_query is not None:
                unannotated_query = unannotated_query.where(Task.id.notin_(my_skips_query))
            if any_skips_query is not None:
                unannotated_query = unannotated_query.where(Task.id.notin_(any_skips_query))

            next_task = (
                await db.execute(unannotated_query.order_by(*order_clauses))
            ).scalars().first()

    if not next_task:
        return await _nothing_left(db, project_id, current_user.id, "No more tasks to label")

    # Calculate user-specific completion metrics
    total_tasks = (
        await db.execute(
            select(func.count()).select_from(Task).where(Task.project_id == project_id)
        )
    ).scalar() or 0

    # Count tasks completed by current user. Mirrors the original
    # join-then-count (counts Task×Annotation rows, not distinct tasks).
    user_completed_tasks = (
        await db.execute(
            select(func.count())
            .select_from(Task)
            .join(Annotation, Annotation.task_id == Task.id)
            .where(
                Task.project_id == project_id,
                Annotation.completed_by == current_user.id,
            )
        )
    ).scalar() or 0

    # Count tasks remaining for current user (tasks they haven't annotated)
    remaining_tasks = (
        await db.execute(
            select(func.count())
            .select_from(Task)
            .outerjoin(
                Annotation,
                and_(
                    Annotation.task_id == Task.id,
                    Annotation.completed_by == current_user.id,
                ),
            )
            .where(
                Task.project_id == project_id,
                Annotation.id == None,  # noqa: E711
            )
        )
    ).scalar() or 0

    current_position = user_completed_tasks + 1  # Position of current task (1-indexed)

    # Serialize task to dict (ORM objects don't auto-serialize in plain dicts)
    total_generations = (
        await db.execute(
            select(func.count(Generation.id)).where(Generation.task_id == next_task.id)
        )
    ).scalar() or 0
    # Annotator blinding (extended #56) — see tasks/blinding.py. get_next_task
    # serves tasks the user has NOT yet annotated, but the reveal check stays
    # for consistency (a no-op unless the project reveals after submit).
    _bound_fields = await annotator_bound_fields_or_none_async(db, current_user, project)
    _revealed_ids = (
        await revealed_task_ids_async(db, current_user, project, [next_task.id])
        if _bound_fields is not None
        else set()
    )
    task_dict = {
        "id": next_task.id,
        "inner_id": next_task.inner_id,
        "title": next_task.title,
        **task_schedule_payload(project, next_task),
        "data": (
            next_task.data
            if _bound_fields is None or next_task.id in _revealed_ids
            else blind_task_data(next_task.data, _bound_fields)
        ),
        "meta": blind_task_meta(next_task.meta, _bound_fields),
        "created_at": next_task.created_at,
        "updated_at": next_task.updated_at,
        "is_labeled": next_task.is_labeled,
        "total_annotations": next_task.total_annotations,
        "cancelled_annotations": next_task.cancelled_annotations,
        "total_generations": total_generations,
        "project_id": next_task.project_id,
    }

    return {
        "task": task_dict,
        "project_id": project_id,
        "remaining": remaining_tasks,
        "current_position": current_position,
        "total_tasks": total_tasks,
        "user_completed_tasks": user_completed_tasks,  # New field for user-specific tracking
    }


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: str,
    request: Request,
    current_user: AuthUser = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get specific task details"""

    task = (
        await db.execute(select(Task).where(Task.id == task_id))
    ).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    tier = await get_project_access_tier_async(db, current_user, task.project_id)
    if tier is None:
        raise HTTPException(status_code=403, detail="Access denied")

    # Enforce task assignment in manual/auto mode (Label Studio aligned: task is invisible)
    project = (
        await db.execute(select(Project).where(Project.id == task.project_id))
    ).scalar_one_or_none()
    if project and not await check_task_assigned_to_user_async(
        db, current_user, task_id, project
    ):
        raise HTTPException(status_code=404, detail="Task not found")

    # Timed access window: hide task data from the access group before the
    # task's effective window opens (editors exempt, attempted exempt).
    # Serves task.data below.
    if project is not None:
        tier = await enforce_task_read_window_async(
            db, current_user, project, task, tier=tier, allow_attempted=True
        )
    # Attempted tier: only the tasks the caller submitted exist for them.
    if tier == TIER_ATTEMPTED and not await user_attempted_task_async(
        db, current_user.id, task_id
    ):
        raise HTTPException(status_code=404, detail="Task not found")
    if project is not None:
        await enforce_seb_async(
            db, current_user, project, request, tier=tier, read_task_id=task_id
        )

    # Get generation count for this task
    total_generations = (
        await db.execute(
            select(func.count(Generation.id)).where(Generation.task_id == task_id)
        )
    ).scalar() or 0

    # Annotator blinding (extended #56) — see tasks/blinding.py.
    _bound_fields = (
        await annotator_bound_fields_or_none_async(db, current_user, project)
        if project is not None
        else None
    )
    _revealed_ids = (
        await revealed_task_ids_async(db, current_user, project, [task.id])
        if _bound_fields is not None
        else set()
    )

    # Return full task with meta field (Label Studio aligned)
    task_dict = {
        "id": task.id,
        "data": (
            task.data
            if _bound_fields is None or task.id in _revealed_ids
            else blind_task_data(task.data, _bound_fields)
        ),
        # Full metadata for editors; blinded callers get the tags and the
        # public benchmark descriptors only (never the audit log).
        "meta": blind_task_meta(task.meta, _bound_fields),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "is_labeled": task.is_labeled,
        "total_annotations": task.total_annotations,
        "cancelled_annotations": task.cancelled_annotations,
        "total_generations": total_generations,
        "project_id": task.project_id,
        "inner_id": task.inner_id,
        "title": task.title,
        "comment_count": task.comment_count,
        "unresolved_comment_count": task.unresolved_comment_count,
        "last_comment_updated_at": task.last_comment_updated_at,
        "comment_authors": task.comment_authors,
        "file_upload_id": task.file_upload_id,
        "created_by": task.created_by,
        "updated_by": task.updated_by,
        # Keep tags for backward compatibility temporarily (meta may be a
        # non-object JSON payload on imported rows; then there are no tags).
        "tags": task.meta.get("tags", []) if isinstance(task.meta, dict) else [],
        # The task's own schedule and the effective window / time limit.
        **(task_schedule_payload(project, task) if project is not None else {}),
    }

    return task_dict
