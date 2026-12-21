"""Which routes an access key may call, and with which scopes.

``/api/v1`` is the small, versioned contract; its routes declare their
scopes themselves (``routers/v1/_deps.require_scope``). Every other route
of the app (the "full API", the same endpoints the browser uses) is open to
access keys only through the rule table below. ``middleware/key_gate.py``
looks up the matched route's rule for every request that carries a key.

Deny by default, like v1:

* A rule with ``scopes=None`` (:func:`never`) keeps keys out of a route
  (login, password, sign-up, LTI launches, SEB, test seeding, billing).
* Every platform route must resolve to a rule; :func:`assert_key_routes_covered`
  fails startup otherwise. Overlay packages declare rules for their own
  routes through the optional package attribute ``get_key_route_rules()``
  (core 2.45); an overlay route without a rule is closed to keys and logged.
* Rules only open a route. The handler's own checks (project roles, org
  admin, superadmin) still run for the key's user.

Rules match the route template (``/api/projects/{project_id}/tasks``), not
the raw path, with ``fnmatch`` patterns (``*`` also spans ``/``). The first
matching rule of the route's owner wins, so specific rules come first.

Project-restricted keys (a project list, or a group) may call a route only
when it names its project: a path parameter from :data:`PROJECT_PARAMS`
(resolved by ``middleware/key_gate.py``), or a query/body field listed in
the rule's ``bind``. Rules for account-level routes that touch no project
data carry ``neutral=True`` and stay open to restricted keys. A route that
returns or changes data of the user's projects (names, ids, counts, scores,
notification texts, files) is not neutral, even when it is the user's own
data: a restricted key would otherwise read its other projects through it.
A neutral rule may still bind an optional project filter, so a restricted
key that names a project gets only a project of its own.

Routes that return task content need ``tasks:read_reference``: unlike
v1, the full API does not blind reference solutions.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

PLATFORM_OWNER = "platform"
V1_PREFIX = "/api/v1"

READ_METHODS = frozenset({"GET"})
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ALL_METHODS = READ_METHODS | WRITE_METHODS

#: Path parameters that name (or lead to) a project. ``middleware/key_gate``
#: resolves each to its project id; overlays add more for their own routes
#: through :func:`register_project_param`.
PROJECT_PARAMS: Dict[str, str] = {
    "project_id": "project",
    "task_id": "task",
    "annotation_id": "annotation",
    "evaluation_id": "evaluation_run",
    "generation_id": "response_generation",
    "report_id": "report",
    "analysis_run_id": "analysis_run",
    "code_validation_id": "code_validation",
    "trial_id": "generation_trial",
    "listing_id": "marketplace_listing",
    "session_id": "human_evaluation_session",
}


@dataclass(frozen=True)
class KeyRule:
    pattern: str
    methods: frozenset
    #: Scopes the key needs (all of them); ``()`` = any authenticated key,
    #: ``None`` = never for keys.
    scopes: Optional[Tuple[str, ...]]
    neutral: bool = False
    #: Extra project bindings: ``"query:<name>"`` or ``"body:<name>"`` (a
    #: string or a list of project ids in the JSON body).
    bind: Tuple[str, ...] = ()
    note: str = ""

    @property
    def allowed(self) -> bool:
        return self.scopes is not None

    def matches(self, method: str, template: str) -> bool:
        return method in self.methods and fnmatchcase(template, self.pattern)


def _methods(methods) -> frozenset:
    if methods in (None, "*"):
        return ALL_METHODS
    if isinstance(methods, str):
        if methods == "read":
            return READ_METHODS
        if methods == "write":
            return WRITE_METHODS
        return frozenset({methods.upper()})
    return frozenset(m.upper() for m in methods)


def allow(
    pattern: str,
    *scopes: str,
    methods="*",
    neutral: bool = False,
    bind: Sequence[str] = (),
    note: str = "",
) -> KeyRule:
    return KeyRule(pattern, _methods(methods), tuple(scopes), neutral, tuple(bind), note)


def never(pattern: str, methods="*", note: str = "") -> KeyRule:
    return KeyRule(pattern, _methods(methods), None, False, (), note)


def area(
    pattern: str,
    read: Sequence[str],
    write: Sequence[str],
    *,
    neutral: bool = False,
    bind: Sequence[str] = (),
) -> List[KeyRule]:
    """GET needs ``read``, every other method ``write``."""
    return [
        allow(pattern, *read, methods="read", neutral=neutral, bind=bind),
        allow(pattern, *write, methods="write", neutral=neutral, bind=bind),
    ]


def _flatten(items) -> List[KeyRule]:
    out: List[KeyRule] = []
    for item in items:
        if isinstance(item, KeyRule):
            out.append(item)
        else:
            out.extend(item)
    return out


REF = "tasks:read_reference"

# --------------------------------------------------------------------------- #
# Platform rules (first match wins)
# --------------------------------------------------------------------------- #

PLATFORM_RULES: List[KeyRule] = _flatten(
    [
        # -- probes: the gate lets keys through without checking them ------- #
        allow("/", methods="read", neutral=True),
        allow("/health", methods="read", neutral=True),
        allow("/healthz", methods="read", neutral=True),
        # -- never: sessions, credentials, onboarding, test/debug ---------- #
        allow("/api/auth/me", "account:read", methods="read", neutral=True),
        allow("/api/auth/me/contexts", "account:read", methods="read", neutral=True),
        allow(
            "/api/auth/me/exam-layout", "account:write", methods="PUT", neutral=True
        ),
        allow("/api/auth/me/ui-mode", "account:write", methods="PUT", neutral=True),
        allow("/api/auth/profile", "account:read", methods="read", neutral=True),
        allow("/api/auth/profile-history", "account:read", methods="read", neutral=True),
        allow("/api/auth/*-profile-status", "account:read", methods="read", neutral=True),
        never(
            "/api/auth/*",
            note="login, tokens, password, sign-up, verification and the profile "
            "update (it changes the e-mail address) stay browser-only",
        ),
        never("/api/test/*", note="test seeding"),
        never("/api/debug/*"),
        never("/performance/*"),
        never("/health/*", note="diagnostics; /health and /healthz accept keys"),
        never("/api/invitations/accept/*", note="accepting joins an account"),
        never("/api/invitations/token/*"),
        never("/api/invitations/validate/*"),
        never(
            "/api/invite-links*",
            note="invite links let people join organizations and groups: "
            "created, revoked and redeemed in the browser only",
        ),
        never("/api/notifications/test*"),
        never("/api/notifications/*/test"),
        never("/api/notifications/test/*"),
        # -- access keys --------------------------------------------------- #
        allow("/api/access-keys/availability", methods="read", neutral=True),
        allow("/api/access-keys/scopes", methods="read", neutral=True),
        # Key lists and usage events name the projects of every key, and an
        # update re-scopes a key to other projects. A restricted key already
        # cannot create keys (routers/access_keys._grant_context); it does
        # not manage them either.
        allow(
            "/api/users/me/access-keys*",
            "keys:manage",
            note="the owner's keys with their project lists and usage",
        ),
        allow(
            "/api/organizations/{org_id}/access-keys*",
            "keys:manage",
            note="the organization's keys with their project lists and usage",
        ),
        allow(
            "/api/admin/access-keys*",
            "keys:manage",
            "admin:platform",
            note="every key with its project list and usage",
        ),
        # -- superadmin ----------------------------------------------------- #
        # LTI connections are organization settings (neutral), except where
        # they list or change the projects their activities point at.
        allow(
            "/api/admin/lti/registrations/{registration_id}/resource-links",
            "org:read",
            methods="read",
            note="the linked projects with titles and task counts",
        ),
        allow(
            "/api/admin/lti/grade-syncs",
            "org:read",
            methods="read",
            bind=("query:project_id",),
            note="grade syncs with project titles",
        ),
        allow(
            "/api/admin/lti/grade-syncs/{grade_sync_id}/retry",
            "org:manage",
            methods="POST",
            note="one grade sync with its project",
        ),
        allow(
            "/api/admin/lti/registrations/{registration_id}/grade-syncs/resend-all",
            "org:manage",
            methods="POST",
            note="resends the grades of every linked project",
        ),
        allow(
            "/api/admin/lti/registrations/{registration_id}",
            "org:manage",
            methods=("PUT", "DELETE"),
            note="re-syncs, unlinks and detaches the linked projects",
        ),
        allow(
            "/api/admin/lti/events",
            "org:read",
            methods="read",
            note="history entries list the projects a change re-synced, unlinked or detached",
        ),
        allow(
            "/api/admin/lti/registrations/{registration_id}/events",
            "org:read",
            methods="read",
            note="history entries list the projects a change re-synced, unlinked or detached",
        ),
        area("/api/admin/lti*", ["org:read"], ["org:manage"], neutral=True),
        # Superadmin reads and writes over project data name their project
        # through an optional filter: a restricted key must give one.
        allow(
            "/api/admin/grading-feedback/export",
            "admin:platform",
            methods="read",
            bind=("query:project_id",),
            note="grading feedback of every project",
        ),
        allow(
            "/api/admin/evaluation-runs/relabel",
            "admin:platform",
            methods="POST",
            bind=("body:project_id",),
            note="evaluation runs of every project",
        ),
        allow(
            "/api/admin/rubric-generation-jobs",
            "admin:platform",
            methods="read",
            bind=("query:project_id",),
            note="rubric generation jobs of every project",
        ),
        allow("/api/admin/*", "admin:platform", neutral=True),
        allow("/api/feature-flags/me", methods="read", neutral=True),
        allow("/api/ext/feature-flags/me", methods="read", neutral=True),
        allow("/api/feature-flags*", "admin:platform", neutral=True),
        allow("/api/ext/feature-flags*", "admin:platform", neutral=True),
        allow("/api/organizations/manage/*", "admin:platform", neutral=True),
        allow("/api/users", "admin:platform", methods="read", neutral=True),
        allow("/api/users/{user_id}*", "admin:platform", neutral=True),
        allow("/storage/cdn/invalidate", "admin:platform", neutral=True),
        allow("/storage/health", "files:read", "admin:platform", methods="read", neutral=True),
        allow("/storage/cdn/health", "files:read", "admin:platform", methods="read", neutral=True),
        # Deleting an organization is superadmin only (the handler refuses
        # everyone else), before the organization area below.
        allow(
            "/api/organizations/{organization_id}",
            "org:manage",
            "admin:platform",
            methods="DELETE",
            neutral=True,
        ),
        # -- account -------------------------------------------------------- #
        # Notification texts name the project they come from (a grading in
        # a project, a new project of the organization). The counts, the
        # preferences and marking as read stay neutral.
        # The list answers with and without the trailing slash; both forms
        # need this rule, or the slashless one falls to the neutral area
        # below and a project-restricted key reads every project's texts.
        allow(
            "/api/notifications",
            "account:read",
            methods="read",
            note="notification texts with project titles and ids",
        ),
        allow(
            "/api/notifications/",
            "account:read",
            methods="read",
            note="notification texts with project titles and ids",
        ),
        allow("/api/notifications/groups", "account:read", methods="read"),
        allow("/api/notifications/stream", "account:read", methods="read"),
        area(
            "/api/notifications*",
            ["account:read"],
            ["account:write"],
            neutral=True,
        ),
        allow(
            "/api/users/api-keys/billing-options",
            "models:read",
            methods="read",
            bind=("query:project_id",),
        ),
        allow(
            "/api/users/api-keys/available-models",
            "models:read",
            methods="read",
            neutral=True,
            bind=("query:project_id",),
        ),
        area(
            "/api/users/api-keys*",
            ["models:read"],
            ["models:manage"],
            neutral=True,
        ),
        allow(
            "/api/shares/discover",
            "projects:read",
            methods="read",
            note="every listed share, and which of them the user joined",
        ),
        # A share token opens its one project to whoever holds it, key or not.
        area("/api/shares/{token}*", ["projects:read"], ["account:write"], neutral=True),
        area(
            "/api/projects/{project_id}/participation",
            ["account:read"],
            ["account:write"],
        ),
        # The personal student reads aggregate the caller's data over all
        # their projects and name none, so they are not neutral: a
        # project-restricted key is refused, as on the other cross-project
        # lists. One rule per route, so a new route needs its own decision.
        allow(
            "/api/student/score-history",
            "results:read",
            methods="read",
            note="project ids, titles and scores of every graded attempt",
        ),
        allow(
            "/api/student/retention",
            "results:read",
            methods="read",
            note="flashcard reviews of every deck",
        ),
        allow(
            "/api/student/activity",
            "results:read",
            methods="read",
            note="flashcard reviews and the exam projects submitted to, per day",
        ),
        allow(
            "/api/dashboard/stats",
            "results:read",
            methods="read",
            note="counts over every project the user reaches, or their own answers",
        ),
        allow("/api/defaults/*", "projects:read", methods="read", neutral=True),
        # -- organizations -------------------------------------------------- #
        area(
            "/api/organizations/{org_id}/api-keys*",
            ["models:read"],
            ["models:manage"],
            neutral=True,
        ),
        area(
            "/api/organizations/{organization_id}/custom-models*",
            ["models:read"],
            ["models:manage"],
            neutral=True,
        ),
        allow(
            "/api/organizations/{org_id}/storage-connections/{conn_id}/objects",
            "org:read",
            "files:read",
            methods="read",
            note="the objects in the organization's bucket, import files of any project",
        ),
        area(
            "/api/organizations/{org_id}/storage-connections*",
            ["org:read"],
            ["org:manage"],
            neutral=True,
        ),
        area(
            "/api/invitations/organizations/{organization_id}/invitations*",
            ["org:read"],
            ["org:manage"],
            neutral=True,
        ),
        area("/api/invitations/{invitation_id}*", ["org:read"], ["org:manage"], neutral=True),
        area("/api/organizations*", ["org:read"], ["org:manage"], neutral=True),
        # -- models ---------------------------------------------------------- #
        area("/api/custom-models*", ["models:read"], ["models:manage"], neutral=True),
        allow("/api/llm_models/public/*", "models:read", methods="read", neutral=True),
        allow(
            "/api/llm-models/cost-estimate",
            "runs:read",
            methods="POST",
            bind=("body:project_id",),
        ),
        # -- compliance records (CORE 2.57) --------------------------------- #
        # Keys reach compliance data through the overlay's /api/v1 routes.
        never("/api/compliance/*", note="compliance records: browser sessions only"),
        # -- problem reports ------------------------------------------------ #
        never("/api/bug-reports*", note="problem reports: browser sessions only"),
        # -- marketplace (vendor listings) ----------------------------------- #
        # A listing leads to its project (``listing_id``). The catalogue, the
        # purchases, the grading wallets and queues list many projects.
        allow(
            "/api/marketplace/listings",
            "projects:write",
            methods="POST",
            bind=("body:project_id",),
        ),
        area("/api/marketplace/listings/{listing_id}", ["projects:read"], ["projects:write"]),
        allow(
            "/api/marketplace/vendor/account",
            "projects:read",
            methods="read",
            neutral=True,
            note="the vendor status of an organization",
        ),
        area("/api/marketplace*", ["projects:read"], ["projects:write"]),
        # -- files ----------------------------------------------------------- #
        # The user's uploads may belong to tasks of any of their projects:
        # reading or deleting a stored file is not neutral. Text extraction
        # stores nothing, and a new upload names its task when it has one.
        allow("/api/files/extract-text", "files:write", methods="POST", neutral=True),
        allow(
            "/api/files/upload",
            "files:write",
            methods="POST",
            neutral=True,
            bind=("query:task_id",),
        ),
        allow("/api/files/", "files:read", methods="read", bind=("query:task_id",)),
        area("/api/files*", ["files:read"], ["files:write"]),
        allow("/storage/upload-url", "files:write", methods="POST", neutral=True),
        allow("/storage/download-url/{file_id}", "files:read", methods="read"),
        allow("/storage/file/{file_id}", "files:write", methods="DELETE"),
        area("/storage/*", ["files:read"], ["files:write"], neutral=True),
        # -- leaderboards, reports ------------------------------------------ #
        # The default model leaderboard and its statistics are the public
        # ones anonymous visitors see too (public and trusted projects); an
        # explicit project filter is bound. A model's details aggregate every
        # project for a signed-in user, and its per-project view lists the
        # user's projects by title, so neither is neutral.
        allow(
            "/api/leaderboards/statistics",
            "results:read",
            methods="read",
            neutral=True,
            bind=("query:project_ids",),
        ),
        allow(
            "/api/leaderboards/llm-models",
            "results:read",
            methods="read",
            neutral=True,
            bind=("query:project_ids",),
        ),
        allow(
            "/api/leaderboards/llm-models/*/projects",
            "results:read",
            methods="read",
            note="the model's scores in every project the user reaches, by title",
        ),
        allow(
            "/api/leaderboards/llm-models/*",
            "results:read",
            methods="read",
            bind=("query:project_ids",),
            note="the model's scores over every project unless filtered",
        ),
        allow(
            "/api/reports",
            "results:read",
            methods="read",
            note="published reports of every project of the user's organizations",
        ),
        allow("/api/reports/{report_id}/data", "results:read", methods="read"),
        # -- generation ------------------------------------------------------ #
        allow("/api/runs", "runs:read", methods="read", bind=("query:project_id",)),
        allow("/api/runs/generations/{generation_id}", "runs:read", methods="read"),
        allow(
            "/api/runs/generations/{generation_id}/trials/{trial_id}/request",
            "runs:read",
            methods="read",
        ),
        allow("/api/runs/trials/{trial_id}/request", "runs:read", methods="read"),
        allow("/api/generation/parse-metrics", "runs:read", methods="read"),
        allow("/api/generation/status/{generation_id}", "runs:read", methods="read"),
        area("/api/generation/{generation_id}*", ["runs:read"], ["runs:write"]),
        allow(
            "/api/generation-tasks/generation-result",
            "runs:read",
            REF,
            methods="read",
            bind=("query:task_id",),
        ),
        area("/api/generation-tasks/projects/{project_id}/*", ["runs:read"], ["runs:write"]),
        # -- evaluation ------------------------------------------------------ #
        allow(
            "/api/evaluations/run",
            "evaluations:run",
            methods="POST",
            bind=("body:project_id",),
        ),
        allow(
            "/api/evaluations/validate-config",
            "evaluations:read",
            methods="POST",
            bind=("query:project_id",),
        ),
        allow("/api/evaluations/evaluation-types*", "evaluations:read", methods="read", neutral=True),
        allow("/api/evaluations/supported-metrics", "evaluations:read", methods="read", neutral=True),
        allow("/api/evaluations/sample-result", "results:read", REF, methods="read"),
        allow("/api/evaluations/", "evaluations:read", methods="read", bind=("query:project_id",)),
        allow(
            "/api/evaluations/export/{project_id}", "exports:read", "results:read", REF,
            methods="POST",
        ),
        allow(
            "/api/evaluations/projects/{project_id}/statistics",
            "results:read",
            methods="POST",
        ),
        allow(
            "/api/evaluations/projects/{project_id}/annotator-agreement",
            "annotations:read",
            methods="read",
        ),
        # Sessions are loaded by id (``session_id`` in the path, query or
        # body), which the gate resolves to the session's project.
        allow(
            "/api/evaluations/human/next-item",
            "annotations:read",
            REF,
            methods="read",
            bind=("query:session_id",),
            note="the next task of a session, with its task data",
        ),
        area(
            "/api/evaluations/human/*",
            ["annotations:read"],
            ["annotations:write"],
            bind=("query:project_id", "body:project_id", "body:session_id", "body:task_id"),
        ),
        allow("/api/evaluations/{evaluation_id}/samples", "results:read", REF, methods="read"),
        allow("/api/evaluations/*/results*", "results:read", methods="read"),
        allow("/api/evaluations/results/{project_id}", "results:read", methods="read"),
        allow("/api/evaluations/significance/{project_id}", "results:read", methods="read"),
        allow("/api/evaluations/{evaluation_id}/*", "results:read", methods="read"),
        allow("/api/evaluations/run/results/*", "results:read", methods="read"),
        area("/api/evaluations/run/{evaluation_id}/*", ["evaluations:read"], ["evaluations:run"]),
        area("/api/evaluations/projects/{project_id}/*", ["evaluations:read"], ["evaluations:run"]),
        allow("/api/evaluations/evaluation/status/{evaluation_id}", "evaluations:read", methods="read"),
        allow("/api/evaluations/stream/{evaluation_id}", "evaluations:read", methods="read"),
        # -- analysis runs of variant experiments ---------------------------- #
        allow("/api/analysis/engine", "results:read", methods="read", neutral=True),
        allow("/api/analysis/specs/validate", "results:read", methods="POST", neutral=True),
        allow(
            "/api/analysis-runs/{analysis_run_id}/frame",
            "exports:read",
            "results:read",
            REF,
            methods="read",
            note="the frame carries task data (gold) and parsed answers",
        ),
        allow("/api/analysis-runs/{analysis_run_id}*", "results:read", methods="read"),
        # -- codes: coding projects and code validations --------------------- #
        allow(
            "/api/code-validations/{code_validation_id}",
            "results:read",
            methods="read",
            note="per-task codes only with full read access to the task content",
        ),
        # -- legacy data API (tasks.py) -------------------------------------- #
        allow("/api/data/export", "exports:read", REF, methods="POST"),
        allow("/api/data/", REF, methods="read"),
        allow("/api/data/*", "tasks:write", methods="write"),
        allow("/api/task-rubrics/parse", "tasks:write", methods="POST", neutral=True),
        # The rubric judge's per-requirement prompts: fixed platform texts.
        allow("/api/judge-prompts/rubric-requirements", "evaluations:read", methods="read", neutral=True),
        # -- projects: collection-level ------------------------------------- #
        allow("/api/projects/", "projects:read", methods="read"),
        allow("/api/projects/", "projects:write", methods="POST"),
        # Creation-wizard drafts (CORE 2.55) are the browser wizard's working
        # copy of a project that is not finished yet; keys create projects.
        never("/api/projects/wizard-drafts", note="creation-wizard drafts"),
        allow(
            "/api/projects/bulk-export*",
            "exports:read",
            REF,
            methods="POST",
            bind=("body:project_ids",),
        ),
        # Restoring and purging deleted projects is superadmin only.
        allow(
            "/api/projects/bulk-restore",
            "projects:write",
            "admin:platform",
            methods="POST",
            bind=("body:project_ids",),
        ),
        allow(
            "/api/projects/bulk-purge",
            "projects:write",
            "admin:platform",
            methods="POST",
            bind=("body:project_ids",),
        ),
        allow("/api/projects/bulk-*", "projects:write", methods="POST", bind=("body:project_ids",)),
        area("/api/projects/project-imports*", ["projects:read"], ["projects:write", "tasks:write"]),
        allow("/api/projects/tasks/bulk-metadata", "tasks:write", methods="PATCH"),
        allow("/api/projects/tasks/{task_id}", REF, methods="read"),
        area("/api/projects/tasks/{task_id}/annotations", ["annotations:read"], ["annotations:write"]),
        allow("/api/projects/tasks/{task_id}/metadata", "tasks:write", methods="PATCH"),
        allow("/api/projects/annotations/{annotation_id}", "annotations:write", methods="PATCH"),
        allow("/api/projects/annotations/{annotation_id}/withdraw", "annotations:write", methods="POST"),
        # -- projects: one project ------------------------------------------ #
        never("/api/projects/{project_id}/wizard-draft*", note="creation-wizard drafts"),
        area(
            "/api/projects/{project_id}/exports*",
            ["exports:read", REF],
            ["exports:read", REF],
        ),
        area("/api/projects/{project_id}/imports*", ["projects:read"], ["projects:write", "tasks:write"]),
        area("/api/projects/{project_id}/cloud-imports", ["projects:read"], ["projects:write", "tasks:write"]),
        area("/api/projects/{project_id}/generation-config*", ["runs:read"], ["runs:write"]),
        allow("/api/projects/{project_id}/generation-status", "runs:read", methods="read"),
        # Re-parse of stored answers rewrites their parse result: superadmin
        # only (the handler requires it too), before the read rule below.
        allow("/api/projects/{project_id}/generations/reparse", "admin:platform", methods="POST"),
        # Superadmin only as well (restore, purge and its job, the stats
        # recalculation), before the project area at the end.
        allow("/api/projects/{project_id}/restore", "projects:write", "admin:platform", methods="POST"),
        allow("/api/projects/{project_id}/purge", "projects:write", "admin:platform", methods="DELETE"),
        allow(
            "/api/projects/{project_id}/purge-jobs/{job_id}",
            "projects:read",
            "admin:platform",
            methods="read",
        ),
        allow(
            "/api/projects/{project_id}/recalculate-stats",
            "projects:write",
            "admin:platform",
            methods="POST",
        ),
        allow("/api/projects/{project_id}/generations/*", "runs:read", methods="read"),
        area("/api/projects/{project_id}/analysis-runs", ["results:read"], ["evaluations:run"]),
        area("/api/projects/{project_id}/analysis-lookups*", ["results:read"], ["evaluations:run"]),
        area("/api/projects/{project_id}/analysis-frame-hashes*", ["results:read"], ["evaluations:run"]),
        # A coding project copies answers into a new project.
        area(
            "/api/projects/{project_id}/coding-projects",
            ["projects:read"],
            ["projects:write", "tasks:write", REF],
        ),
        allow("/api/projects/{project_id}/coding", "projects:read", methods="read"),
        area("/api/projects/{project_id}/code-validations", ["results:read"], ["evaluations:run"]),
        allow("/api/projects/{project_id}/cohort-leaderboard", "results:read", methods="read"),
        allow("/api/projects/{project_id}/completion-stats", "results:read", methods="read"),
        allow("/api/projects/{project_id}/grading-feedback/*", "results:read", methods="read"),
        area("/api/projects/{project_id}/report*", ["results:read"], ["projects:write"]),
        area("/api/projects/{project_id}/shares*", ["projects:read"], ["projects:write"]),
        area("/api/projects/{project_id}/task-rubrics*", [REF], ["tasks:write"]),
        # A variant design tells which tasks are twins: reading it needs the
        # reference scope, like the full task content. The check only reads.
        allow("/api/projects/{project_id}/variant-designs/{key}/check", REF, methods="POST"),
        allow(
            "/api/projects/{project_id}/variant-designs/{key}/units*",
            REF,
            "results:read",
            methods="read",
            note="a unit view carries task data and the answers",
        ),
        area("/api/projects/{project_id}/variant-designs*", [REF], ["projects:write"]),
        area("/api/projects/{project_id}/srs/*", ["annotations:read"], ["annotations:write"]),
        allow(
            "/api/projects/{project_id}/questionnaire-responses*",
            "annotations:read",
            methods="read",
        ),
        # Answering a questionnaire, and asking whether one is due, is
        # annotation work; its settings fall to the project rule below.
        allow(
            "/api/projects/{project_id}/questionnaires/{trigger}/responses",
            "annotations:write",
            methods="POST",
        ),
        allow(
            "/api/projects/{project_id}/questionnaires/{trigger}/status",
            "annotations:read",
            methods="read",
        ),
        allow("/api/projects/{project_id}/my-tasks", REF, methods="read"),
        allow("/api/projects/{project_id}/next", REF, methods="read"),
        allow("/api/projects/{project_id}/tasks/bulk-export", "exports:read", REF, methods="POST"),
        area(
            "/api/projects/{project_id}/tasks/{task_id}/checkpoint*",
            ["annotations:read"],
            ["annotations:write"],
        ),
        allow("/api/projects/{project_id}/tasks/{task_id}/draft", "annotations:write", methods="PUT"),
        allow("/api/projects/{project_id}/tasks/{task_id}/skip", "annotations:write", methods="POST"),
        area("/api/projects/{project_id}/tasks/{task_id}/assignments*", ["tasks:read"], ["tasks:write"]),
        area("/api/projects/{project_id}/tasks*", [REF], ["tasks:write"]),
        allow("/api/projects/{project_id}/task-fields", "projects:read", methods="read"),
        allow("/api/projects/{project_id}/label-config/*", "projects:read", methods="read"),
        area("/api/projects/{project_id}*", ["projects:read"], ["projects:write"]),
    ]
)

_overlay_rules: Dict[str, List[KeyRule]] = {}


def register_overlay_rules(owner: str, rules: Iterable) -> None:
    """Rules an overlay package declares for its own routes. Entries are
    :class:`KeyRule` objects or dicts ``{pattern, scopes, methods?,
    neutral?, bind?}`` (``scopes: null`` = never)."""
    parsed: List[KeyRule] = []
    for item in rules or ():
        if isinstance(item, KeyRule):
            parsed.append(item)
            continue
        if not isinstance(item, dict) or "pattern" not in item or "scopes" not in item:
            raise ValueError(f"Invalid key route rule from {owner}: {item!r}")
        scopes = item.get("scopes")
        parsed.append(
            KeyRule(
                pattern=str(item["pattern"]),
                methods=_methods(item.get("methods", "*")),
                scopes=None if scopes is None else tuple(scopes),
                neutral=bool(item.get("neutral", False)),
                bind=tuple(item.get("bind") or ()),
                note=str(item.get("note") or ""),
            )
        )
    _overlay_rules[owner] = parsed


def unregister_overlay_rules(owner: str) -> None:
    _overlay_rules.pop(owner, None)


_overlay_params: Dict[str, Dict[str, str]] = {}


def register_project_param(name: str, kind: str, owner: str) -> None:
    """Teach the gate that path parameter ``name`` of ``owner``'s routes
    leads to a project via resolver ``kind`` (``middleware/key_gate``).
    Per owner, so an overlay's ``file_id`` never changes how platform
    routes with the same parameter name resolve."""
    _overlay_params.setdefault(owner, {})[name] = kind


def unregister_project_params(owner: str) -> None:
    _overlay_params.pop(owner, None)


def project_params_for(owner: str) -> Dict[str, str]:
    """The parameter map for ``owner``'s routes: the platform's, plus the
    owner's own (which cannot override a platform name)."""
    if owner == PLATFORM_OWNER or owner not in _overlay_params:
        return PROJECT_PARAMS
    return {**_overlay_params[owner], **PROJECT_PARAMS}


def rules_for(owner: str) -> List[KeyRule]:
    if owner == PLATFORM_OWNER:
        return PLATFORM_RULES
    return _overlay_rules.get(owner, [])


def resolve_rule(owner: str, method: str, template: str) -> Optional[KeyRule]:
    for rule in rules_for(owner):
        if rule.matches(method, template):
            return rule
    return None


# --------------------------------------------------------------------------- #
# Route index
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class IndexedRoute:
    template: str
    method: str
    owner: str
    rule: Optional[KeyRule]
    regex: "re.Pattern"
    convertors: dict


def _owner_of(endpoint, packages: Sequence[Tuple[str, str]]) -> str:
    module = getattr(endpoint, "__module__", "") or ""
    for name, module_prefix in packages:
        if module == module_prefix or module.startswith(module_prefix + "."):
            return name
    return PLATFORM_OWNER


def _package_modules() -> List[Tuple[str, str]]:
    try:
        from extensions import _packages
    except Exception:  # pragma: no cover - extensions not importable
        return []
    out = []
    for name, package in _packages():
        out.append((name, getattr(package, "__name__", name)))
    return out


def _iter_api_routes(app):
    from fastapi.routing import APIRoute

    try:
        from fastapi.routing import iter_route_contexts
    except ImportError:  # pragma: no cover - older FastAPI flattens itself
        for route in app.routes:
            if isinstance(route, APIRoute):
                yield route, route.path, route.methods
        return
    for context in iter_route_contexts(app.routes):
        original = context.original_route
        if isinstance(original, APIRoute):
            yield original, context.path, getattr(context, "methods", None) or original.methods


def build_index(app) -> List[IndexedRoute]:
    """Every HTTP API route outside ``/api/v1`` with its rule, in routing
    order."""
    from starlette.routing import compile_path

    packages = _package_modules()
    index: List[IndexedRoute] = []
    for original, path, methods in _iter_api_routes(app):
        if path == V1_PREFIX or path.startswith(V1_PREFIX + "/"):
            continue
        owner = _owner_of(original.endpoint, packages)
        regex, _fmt, convertors = compile_path(path)
        for method in sorted((methods or set()) - {"HEAD", "OPTIONS"}):
            index.append(
                IndexedRoute(
                    template=path,
                    method=method,
                    owner=owner,
                    rule=resolve_rule(owner, method, path),
                    regex=regex,
                    convertors=convertors,
                )
            )
    return index


def match(index: Sequence[IndexedRoute], method: str, path: str):
    """``(IndexedRoute, path_params)`` of the first route matching
    ``method`` and ``path``, or ``(None, None)``."""
    method = "GET" if method == "HEAD" else method
    for entry in index:
        if entry.method != method:
            continue
        found = entry.regex.match(path)
        if found is None:
            continue
        params = {}
        for key, value in found.groupdict().items():
            convertor = entry.convertors.get(key)
            params[key] = convertor.convert(value) if convertor else value
        return entry, params
    return None, None


def uncovered_routes(app, owner: Optional[str] = PLATFORM_OWNER) -> List[str]:
    """``METHOD path`` of every route of ``owner`` (None: any owner) without
    a rule."""
    return [
        f"{e.method} {e.template}"
        for e in build_index(app)
        if e.rule is None and (owner is None or e.owner == owner)
    ]


def assert_key_routes_covered(app) -> None:
    """Fail startup when a platform route has no key rule; log overlay
    routes without one (they stay closed to keys)."""
    offenders = uncovered_routes(app, PLATFORM_OWNER)
    if offenders:
        raise RuntimeError(
            "These routes have no access-key rule (add one to "
            "app/core/key_routes.PLATFORM_RULES, never() to keep keys out): "
            + "; ".join(offenders)
        )
    overlay = [
        f"{e.owner}: {e.method} {e.template}"
        for e in build_index(app)
        if e.rule is None and e.owner != PLATFORM_OWNER
    ]
    if overlay:
        logger.warning(
            "%d overlay routes declare no access-key rule and stay closed to keys: %s",
            len(overlay),
            "; ".join(overlay[:20]),
        )


def route_table(app, owner: Optional[str] = PLATFORM_OWNER) -> List[dict]:
    """The rule of every route, for the docs snapshot and the reference
    endpoint."""
    rows = []
    for e in build_index(app):
        if owner is not None and e.owner != owner:
            continue
        rule = e.rule
        rows.append(
            {
                "method": e.method,
                "path": e.template,
                "owner": e.owner,
                "keys": bool(rule and rule.allowed),
                "scopes": list(rule.scopes) if rule and rule.allowed else None,
                "neutral": bool(rule and rule.neutral),
            }
        )
    return rows
