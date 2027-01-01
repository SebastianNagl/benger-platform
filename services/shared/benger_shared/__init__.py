"""The platform's stable extension API for overlay packages.

An overlay (benger_rubric, benger_extended, benger_compliance, ...) imports
the platform primitives it builds on from here::

    from benger_shared import Project, Task, User, get_db, require_user
    from benger_shared import check_project_accessible, send_task_safe

instead of from the module that happens to hold them today (``models``,
``database``, ``auth_module``, ``services.project_access``, a ``routers.*``
module). Every name keeps working while its implementation moves inside the
platform, so a platform refactor no longer touches an overlay.

What it exports
---------------

- The schema: every mapped class and every enum (``Enum`` subclass)
  *defined in* ``models``, ``project_models`` and ``report_models``. The
  rest of those modules (helper functions, predicates, constants) is
  internal unless ``_EXPORTS`` names it. The single-schema rule holds: every
  table and migration stays in the platform. A lookup imports the three
  modules in that order, so all mappers are registered before the first
  query.
- The names in ``_EXPORTS`` below: the schema predicates and helpers the
  overlays use (``project_not_deleted`` and its siblings), database
  sessions, authentication and project access checks, task dispatch, cache,
  object storage, feature flags and extension activation, the model provider
  resolver, display names, the hook exceptions and the solution graphs a
  grading sheet carries (``task_rubric_graphs``). Each is marked with the
  images it resolves in: ``both`` (api and workers) or ``api`` (the api
  image only).

Names resolve lazily (PEP 562): importing this package imports nothing else,
and ``from benger_shared import X`` imports only what X needs, so the
package works in both images. Do not star-import it.

The contract and its version
----------------------------

``CORE_API_VERSION`` (services/shared/core_version.py) versions this surface.
``surface.json`` next to this file records it (the explicit exports and the
names the schema rule exports) with the version it was last written at; the
api and workers suites fail when the package differs from it or when its
version is not the current ``CORE_API_VERSION``, so every change, addition
or removal, needs a rewritten record (``surface.py --write``, see there for
where to run it). Removing or renaming a recorded name, or narrowing an
export from ``both`` images to ``api``, is a breaking change for every
overlay: it needs a ``CORE_API_VERSION`` bump and an entry in
docs/core-api-changelog.md, and ``--write`` refuses it without one. An
addition (a new table or enum, a new explicit export) only rewrites the
record. Changing what a name does incompatibly is breaking too, which no
record can see.

Overlay imports from outside this package are pinned in the import lists
(services/api/tests/contracts/overlay_imports*.json), and the platform PR
check (.github/workflows/overlay-check.yml) asks the release repository to
run the overlays' smoke tests against the PR head. That check becomes the
gate once the release repository's handler and the required "Overlay Smoke"
status on dev are in place. Before the status can be required, every PR into
dev from a branch of this repository has to receive it, also the PRs out of the check's paths: the handler
reports success for them, or a neutral status is posted for them (a separate
delivery). A Dependabot PR gets success with the reason; a fork's PR gets no
status and waits until a maintainer pushes its branch into this repository,
where the normal request runs with the overlays. Until
then the earlier rule still holds: bump ``CORE_API_VERSION`` whenever a
platform symbol an overlay imports is added, renamed or removed, also
outside this package, and log it. Once the check is the gate, an import from
outside this package is an internal of the platform that can change without
a version bump.
"""

from __future__ import annotations

import enum
import importlib
from typing import Any

#: Modules whose own mapped classes and enums this package exports, in import
#: order (project_models' relationships name models' classes).
SCHEMA_MODULES = ("models", "project_models", "report_models")

BOTH = "both"
API = "api"

#: name -> (module, attribute, images)
_EXPORTS: dict[str, tuple[str, str, str]] = {
    # Contract version
    "CORE_API_VERSION": ("core_version", "CORE_API_VERSION", BOTH),
    # Schema predicates and helpers (the schema rule exports only the mapped
    # classes and enums)
    "project_not_deleted": ("project_models", "project_not_deleted", BOTH),
    "project_is_deleted": ("project_models", "project_is_deleted", BOTH),
    "project_listable": ("project_models", "project_listable", BOTH),
    "project_is_wizard_draft": ("project_models", "project_is_wizard_draft", BOTH),
    "attach_ocr_job_to_user": ("project_models", "attach_ocr_job_to_user", BOTH),
    "PENDING_UPLOAD_OPEN_STATUSES": (
        "project_models",
        "PENDING_UPLOAD_OPEN_STATUSES",
        BOTH,
    ),
    # Database sessions (each image has its own `database` module)
    "Base": ("database", "Base", BOTH),
    "engine": ("database", "engine", BOTH),
    "SessionLocal": ("database", "SessionLocal", BOTH),
    "get_db": ("database", "get_db", BOTH),
    "get_async_db": ("database", "get_async_db", API),
    # Authentication
    "require_user": ("auth_module", "require_user", API),
    # Project access
    "EXAM_NOT_READY_CODE": ("services.project_access", "EXAM_NOT_READY_CODE", API),
    "TIER_ATTEMPTED": ("services.project_access", "TIER_ATTEMPTED", API),
    "build_select_org_exam_participant": (
        "services.project_access",
        "build_select_org_exam_participant",
        API,
    ),
    "can_read_all_task_content": (
        "services.project_access",
        "can_read_all_task_content",
        API,
    ),
    "check_project_accessible": (
        "services.project_access",
        "check_project_accessible",
        API,
    ),
    "check_project_accessible_async": (
        "services.project_access",
        "check_project_accessible_async",
        API,
    ),
    "check_project_write_access": (
        "services.project_access",
        "check_project_write_access",
        API,
    ),
    "check_task_assigned_to_user": (
        "services.project_access",
        "check_task_assigned_to_user",
        API,
    ),
    "check_task_assigned_to_user_async": (
        "services.project_access",
        "check_task_assigned_to_user_async",
        API,
    ),
    "check_user_can_administer_project": (
        "services.project_access",
        "check_user_can_administer_project",
        API,
    ),
    "check_user_can_edit_project": (
        "services.project_access",
        "check_user_can_edit_project",
        API,
    ),
    "check_user_can_edit_project_async": (
        "services.project_access",
        "check_user_can_edit_project_async",
        API,
    ),
    "check_user_can_edit_task_data_async": (
        "services.project_access",
        "check_user_can_edit_task_data_async",
        API,
    ),
    "check_user_can_manage_shares_async": (
        "services.project_access",
        "check_user_can_manage_shares_async",
        API,
    ),
    "enforce_project_opened_async": (
        "services.project_access",
        "enforce_project_opened_async",
        API,
    ),
    "enforce_project_read_window": (
        "services.project_access",
        "enforce_project_read_window",
        API,
    ),
    "enforce_project_read_window_async": (
        "services.project_access",
        "enforce_project_read_window_async",
        API,
    ),
    "enforce_project_write_window": (
        "services.project_access",
        "enforce_project_write_window",
        API,
    ),
    "enforce_project_write_window_async": (
        "services.project_access",
        "enforce_project_write_window_async",
        API,
    ),
    "enforce_seb": ("services.project_access", "enforce_seb", API),
    "enforce_seb_async": ("services.project_access", "enforce_seb_async", API),
    "enforce_task_read_window": (
        "services.project_access",
        "enforce_task_read_window",
        API,
    ),
    "enforce_task_read_window_async": (
        "services.project_access",
        "enforce_task_read_window_async",
        API,
    ),
    "enforce_task_write_window": (
        "services.project_access",
        "enforce_task_write_window",
        API,
    ),
    "enforce_task_write_window_async": (
        "services.project_access",
        "enforce_task_write_window_async",
        API,
    ),
    "enforce_tasks_read_window_async": (
        "services.project_access",
        "enforce_tasks_read_window_async",
        API,
    ),
    "get_effective_project_role": (
        "services.project_access",
        "get_effective_project_role",
        API,
    ),
    "get_first_openings_async": (
        "services.project_access",
        "get_first_openings_async",
        API,
    ),
    "get_project_access_tier": (
        "services.project_access",
        "get_project_access_tier",
        API,
    ),
    "get_project_access_tier_async": (
        "services.project_access",
        "get_project_access_tier_async",
        API,
    ),
    "get_started_project_ids_async": (
        "services.project_access",
        "get_started_project_ids_async",
        API,
    ),
    "get_student_read_access": (
        "services.project_access",
        "get_student_read_access",
        API,
    ),
    "get_upcoming_org_project_ids_async": (
        "services.project_access",
        "get_upcoming_org_project_ids_async",
        API,
    ),
    "require_write_tier": ("services.project_access", "require_write_tier", API),
    "tier_allows_writes": ("services.project_access", "tier_allows_writes", API),
    "user_administers_project": (
        "services.project_access",
        "user_administers_project",
        API,
    ),
    "user_administers_project_async": (
        "services.project_access",
        "user_administers_project_async",
        API,
    ),
    "user_attempted_project_async": (
        "services.project_access",
        "user_attempted_project_async",
        API,
    ),
    # Project and organization helpers that still live in router modules; the
    # overlays reach them through these names, so the routers can move them
    # without touching an overlay (tests/contracts/overlay_import_allowlist.json
    # empties as the overlays switch over).
    "ProjectAccess": ("routers.projects.deps", "ProjectAccess", API),
    "require_project_access": ("routers.projects.deps", "require_project_access", API),
    "STUDENT_SHARE_KINDS": ("routers.projects.shares", "STUDENT_SHARE_KINDS", API),
    "select_due_counts_by_project": (
        "routers.projects.srs",
        "select_due_counts_by_project",
        API,
    ),
    "resolve_user_org_for_project": (
        "routers.evaluations.helpers",
        "resolve_user_org_for_project",
        API,
    ),
    "can_manage_organization": (
        "routers.organizations",
        "can_manage_organization",
        API,
    ),
    "add_existing_user": ("routers.invitations", "add_existing_user", API),
    "invite_or_reuse": ("routers.invitations", "invite_or_reuse", API),
    "pending_invitation": ("routers.invitations", "pending_invitation", API),
    # Task dispatch, cache, object storage, secrets at rest
    "get_celery_app": ("celery_client", "get_celery_app", API),
    "send_task_safe": ("celery_client", "send_task_safe", API),
    "get_redis_client": ("redis_cache", "get_redis_client", API),
    "object_storage": ("object_storage", "object_storage", API),
    "encryption_service": ("encryption_service", "encryption_service", BOTH),
    # Feature flags and extension activation
    "FlagDefinition": ("feature_flags.registry", "FlagDefinition", BOTH),
    "STATE_ALLOWLIST": ("feature_flags.registry", "STATE_ALLOWLIST", BOTH),
    "STATE_EVERYONE": ("feature_flags.registry", "STATE_EVERYONE", BOTH),
    "STATE_OFF": ("feature_flags.registry", "STATE_OFF", BOTH),
    "register_flags": ("feature_flags.registry", "register_flags", BOTH),
    "unregister_flags": ("feature_flags.registry", "unregister_flags", BOTH),
    "is_enabled_for": ("feature_flags.service", "is_enabled_for", BOTH),
    "is_enabled_for_sync": ("feature_flags.service", "is_enabled_for_sync", BOTH),
    "flag_enabled_sync": ("feature_flags.worker", "flag_enabled_sync", BOTH),
    "feature_disabled_result": (
        "feature_flags.worker",
        "feature_disabled_result",
        BOTH,
    ),
    "require_feature_flag": ("feature_flags.deps", "require_feature_flag", API),
    "require_extension_active": ("feature_flags.deps", "require_extension_active", API),
    "GATED": ("extension_activation", "GATED", BOTH),
    "flag_active": ("extension_activation", "flag_active", BOTH),
    "package_active": ("extension_activation", "package_active", BOTH),
    "use_context": ("extension_activation", "use_context", BOTH),
    # Hooks
    "AnnotationWriteRejected": ("extensions", "AnnotationWriteRejected", API),
    # Model providers
    "calculate_cost": ("ai_services.provider_capabilities", "calculate_cost", BOTH),
    "get_provider_from_model": (
        "ai_services.provider_capabilities",
        "get_provider_from_model",
        BOTH,
    ),
    "DEFAULT_JUDGE_MODEL_ID": ("model_defaults", "DEFAULT_JUDGE_MODEL_ID", BOTH),
    # Display names
    "display_name": ("user_display", "display_name", BOTH),
    "masked_name": ("user_display", "masked_name", BOTH),
    "prefers_pseudonym": ("user_display", "prefers_pseudonym", BOTH),
    # Solution graphs on grading sheets (task_rubric_graphs, core 2.141)
    "SOLUTION_GRAPHS": ("feature_flags.registry", "SOLUTION_GRAPHS", BOTH),
    "GRAPH_CONTRACTS": ("task_rubric_graphs", "GRAPH_CONTRACTS", BOTH),
    "GraphDocumentError": ("task_rubric_graphs", "GraphDocumentError", BOTH),
    "GraphRevisionConflict": ("task_rubric_graphs", "GraphRevisionConflict", BOTH),
    "graph_canonical_json": ("task_rubric_graphs", "canonical_json", BOTH),
    "graph_revision_id_of": ("task_rubric_graphs", "revision_id_of", BOTH),
    "validate_graph_document": ("task_rubric_graphs", "validate_graph_document", BOTH),
    "record_graph_revision": ("task_rubric_graphs", "record_graph_revision", BOTH),
    "current_graph": ("task_rubric_graphs", "current_graph", BOTH),
    "current_graph_sync": ("task_rubric_graphs", "current_graph_sync", BOTH),
    "graph_history": ("task_rubric_graphs", "graph_history", BOTH),
}


def exports() -> dict[str, tuple[str, str, str]]:
    """A copy of the explicit exports: name -> (module, attribute, images)."""
    return dict(_EXPORTS)


def _schema_modules() -> list[Any]:
    return [importlib.import_module(name) for name in SCHEMA_MODULES]


def _is_schema(name: str, obj: Any, module: Any) -> bool:
    """A mapped class or an enum the module itself defines."""
    return (
        not name.startswith("_")
        and isinstance(obj, type)
        and obj.__module__ == module.__name__
        and (hasattr(obj, "__mapper__") or issubclass(obj, enum.Enum))
    )


def schema_names() -> list[str]:
    """Every name the schema rule exports (imports the schema modules)."""
    return sorted(
        name
        for module in _schema_modules()
        for name, obj in vars(module).items()
        if _is_schema(name, obj, module)
    )


def _schema_lookup(name: str) -> Any:
    for module in _schema_modules():
        obj = vars(module).get(name)
        if _is_schema(name, obj, module):
            return obj
    return None


#: Submodules of this package: `from benger_shared import surface` asks this
#: module's __getattr__ first and must not import the schema for it.
_SUBMODULES = frozenset({"surface"})


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        raise AttributeError(name)
    target = _EXPORTS.get(name)
    if target is not None:
        module_name, attribute, _images = target
        value = getattr(importlib.import_module(module_name), attribute)
    else:
        value = _schema_lookup(name)
        if value is None:
            raise AttributeError(f"module 'benger_shared' has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
