# Core API changelog

`CORE_API_VERSION` in `services/shared/core_version.py` is the contract
version the platform exposes to extension packages (overlays). The stable
extension API is the `benger_shared` package: its explicit exports and the
mapped classes and enums that `models`, `project_models` and `report_models`
define (their other functions and constants are internal unless explicitly
exported), all recorded in `services/shared/benger_shared/surface.json`.
Removing or renaming one of those names needs a bump, a rewritten surface
record (`python3 services/shared/benger_shared/surface.py --write`, run where
the models import, which refuses a removal under the old version) and an
entry here that names what changed. An addition (a new table, enum or
explicit export) only rewrites the record.

Until the overlay smoke check is the gate, the earlier rule also still
holds: bump the version whenever a platform symbol an overlay imports is
added, renamed or removed, also outside `benger_shared`, and log it here.
The check becomes the gate once the release repository has a handler for
the dispatch of the platform PR check (`.github/workflows/overlay-check.yml`),
which runs the overlays' smoke tests against the PR head, and "Overlay
Smoke" is a required status on dev. Before it can be required, every PR
into dev from a branch of this repository has to receive the status: the release repository's handler
reports success for the PRs out of the check's paths, or a neutral status is
posted for them (a separate delivery), and a Dependabot PR gets success
with the reason. A fork's PR gets no status and waits until a maintainer
pushes its branch into this repository, where the normal request runs with
the overlays. From
then on the version covers only
the `benger_shared` surface, the hook keys of `HOOK_SPECS` and the
attributes the extension registry reads from an overlay. An overlay import
of any other platform module is then an internal of the platform and needs
no bump: the pinned import lists
(`services/api/tests/contracts/overlay_imports*.json`) keep its names
resolving, and the smoke tests catch what a change there breaks. Up to 2.139
the version was bumped for every symbol an overlay started to import, about
1.5 times a day, which made it a commit counter rather than a contract.

Overlays accept a range of core versions (for example every 2.x from a
minimum on), so nothing reads this log at runtime; it tells overlay authors
which core a symbol needs.

## What each version added

- 2.8: task_rubrics table + llm_judge_rubric worker routing + TaskRubricPanel
  slot (Bewertungsbogen feature).
- 2.9: participant access tier (get_project_access_tier) + share governance
  (check_user_can_manage_shares) + projects.icon — benger Entdecken wave.
- 2.10: org_resolution + project_consumers + the org_billing_authorized
  consumer-inheritance flag.
- 2.11: organization groups (shared/org_groups: attachment_group_clause,
  ProjectOrganization.group_id, group-scoped org API keys) — the extended
  student arms and worker key threading reference them.
- 2.12: grading_feedback table (project_models.GradingFeedback) — solver
  thumbs/comment feedback on LLM and human gradings; the extended write
  router upserts into it.
- 2.13: Bewertungsbogen as a grading mode — task_rubrics.structure/grade_scale
  + float total_points (migration 100), the shared pure module
  `rubric_structure` (validate/normalize/criteria projection/grade
  tables/task.data mirror) and the async `task_rubric_service`
  (create/edit-with-clone/activate/archive), platform task-rubrics writes +
  stateless parse, judge rows carrying grade_points/passed, optional
  generator keys on llm_judge_rubric configs. The extended routers/worker
  import both shared modules.
- 2.14: the Notenschlüssel audit trail — the shared pure module
  `grade_scale_history` (append_grade_scale_change / mark_recomputed /
  latest_grade_scale_change / carry_grade_scale_history) that BOTH writers
  of `evaluation_config.grade_scale` append through. The extended exam
  router imports it at module level: without it the Vertretbar exam modal
  would write the key and record nothing, so the handshake has to fail
  loudly rather than degrade.
- 2.15: REMOVES the Falllösung judge's prompt versioning: the bulk fan-out no
  longer forwards `metric_parameters.prompt_version` (the extended compute
  hook no longer takes it) and migration 101 strips the dead key from stored
  evaluation configs. One judge prompt, one Notenschlüssel, for every exam.
  Also widens the rubric importer to .csv/.md/.json and adds
  `rubric_import.rubric_document_text`, which the extended AI-structuring
  fallback reads its document with.
- 2.16: the Bewertungsbogen fix train (platform #375/#376, extended #118):
  `model_defaults.DEFAULT_JUDGE_MODEL_ID` (the judge a config grades with
  when it names none; the extended exam/flashcard defaults follow it),
  `eval_field_classification.bare_field_name` / `same_field` /
  `unprefixed_is_human` (one authority for the role-prefix rule; migration
  102 re-files human rubric gradings under the field they grade), the
  evidence-quoted rubric judge (per-step evidence verified against the
  step's own part, `reasoning_effort` forwarded; the extended
  `rubric_judge_backfill` maintenance script rewrites stored judge
  configs to it), `import_jobs.organization_id` (migration 103) and
  Bewertungsbogen rows carried through full project export/import.
- 2.17: `rubric_structure.order_criteria_keys` (the one ordering of flat
  criteria both grading surfaces use), `model_defaults.RUBRIC_JUDGE_MAX_TOKENS`
  / `METRIC_MAX_TOKENS_FLOOR` (the rubric judge's output budget the builder
  and the worker floor respect), and creator access to an unattached
  (private) project under a foreign org context — the extended task-rubric
  reads route to the platform endpoints instead of re-implementing it.
- 2.18: the `evaluation_received_*` notification types (migration 104) and
  `notification_service.notify_evaluation_received` /
  `annotator_ids_for_annotations`, which the extended Korrektur grade
  endpoints call when a new human grading lands. The workers also look for an
  optional `benger_extended.workers.get_notification_brand_host_fn` to brand
  notification emails.
- 2.19: the attempted access tier — `routers.projects.helpers.TIER_ATTEMPTED`
  (an own non-cancelled annotation keeps read access to the submission
  through window / archive / privacy / membership / share changes; only the
  soft delete removes it), `user_attempted_project(_async)`,
  `get_attempted_project_ids(_async)`, `tier_allows_writes` /
  `require_write_tier` and the `tier=` kwarg of
  `enforce_project_read_window(_async)` (attempted exempt). The extended
  student list/detail, own-review and Korrektur reads honour it; the timer
  and flashcard writes refuse it.
- 2.20: LMS (LTI) connections run by org admins and group admins, consent
  before any account, proof-based account linking, co-existing AI and human
  grades, connection-org billing, staff access to linked exams, LMS name
  masking and anonymization (one bundled release with the extended overlay).
  Schema: migration 105 (`tool_host` on registrations and invites;
  `lti_user_links.research_consent_at` / `link_method` / `unlinked_at`;
  `lti_resource_links.ai_lineitem_*`; `lti_grade_syncs.kind` /
  `last_synced_source` / `last_checked_at` with `uq_lti_grade_sync` on
  (resource_link_id, user_id, kind); the new `lti_resource_link_users`
  and `lti_admin_events` tables) and migration 106
  (`task_evaluations.updated_at`, `users.anonymized_at`,
  `ix_users_email_lower`, the `lti_claim` email method of provisioned
  accounts (the verified flag is left alone so older pods keep working),
  `users.lms_provisioned_at` / `users.lms_origin_org_id` (the LMS
  origin of an account a launch created; the extended provisioning sets
  both, deleting a connection stamps them, migration 106 backfills them),
  `project_organizations.attached_via`); the activation and
  password-reset confirm paths verify an unproven routable address,
  including a verified one still marked `lti_claim`
  (`account_activation.verify_email_by_link`). `lti_admin_events` has a
  `group_id` (SET NULL; a row with a registration and no group gets the
  registration's group on insert). Modules: `public_hosts`
  (tool host key to base URL), `user_display` (real name or pseudonym label),
  `auth_module.org_scope` (`OrgAdminScope`, `require_scope_admin` and
  its sync twin). API hooks the extended `get_hooks()` registers:
  `dispatch_lti_grade_sync`, `privacy_protected_member_ids` (an LMS
  user has a provisioned link, a link that is not unlinked, or the LMS
  origin marker; an org call counts marked accounts of that origin org once
  no provisioned link is left; with the keyword `group_ids`: only the
  org's connections scoped to those groups, markers do not count; a hook
  without it reveals nobody to group admins),
  `project_real_name_viewer`, `lti_anonymization_policy`,
  `lti_protected_org_ids` and `projects_real_name_user_ids(db, viewer,
  {project_id: user_ids}) -> {project_id: set}` (the bulk form the project
  list uses; the wrapper loops the single hook when it is missing). Hooks
  that query run inside a savepoint, so a failed query leaves the caller's
  transaction usable. Billing contract: the grading dispatch policy
  may return a 4-tuple `(org_id, configs, authorized, block)`; a block
  marks the immediate run failed via
  `_mark_immediate_run_failed(extra_metadata=)` and runs no judge; the
  shared `immediate_eval_dispatch.record_blocked_immediate_run` /
  `latest_blocked_run` keep one blocked run per annotation, and the
  submit, endpoint and sweep paths consult the optional worker hook
  `benger_extended.workers.get_grading_block_fn`. Like
  `get_grading_dispatch_policy_fn` that hook is NOT in `get_hooks()`:
  the workers never load `extensions.py`, and the handshake test only
  scans that file. The same holds for the optional worker hook
  `benger_extended.workers.get_batch_evaluation_policy_fn`:
  `run_evaluation` asks it for `(org_id, block[, authorized])` before any
  judge run, fails a refused batch run with `billing_blocked:<reason>`
  (the block under `eval_metadata.billing_block`), and every evaluation
  cell asks it again for the authorization instead of reading a payload.
  `GradingPayer` (`schemas/billing_schemas.py`) gains `block_reason`
  and `missing_providers`. Imports refuse a second task on an exam an LMS
  activity points at (`multi_task_unsupported`, API and import drivers).
  Admin API: `/api/admin/lti` is scoped to org and group admins, with
  `GET /tool-hosts`, `DELETE /registrations/{id}`
  (`accounts=keep|anonymize`),
  `PATCH .../deployments/{pk}`, `GET .../resource-links`,
  `GET|DELETE .../user-links`, `GET .../events`, the organization
  history `GET /api/admin/lti/events` (`organization_id`,
  `registration_id`, `deleted_only`; also invites and deleted
  connections, group admins see their groups' entries), grade transfers with
  context and a retry that dispatches through `dispatch_lti_grade_sync`,
  and `POST /registrations/{id}/grade-syncs/resend-all` (202, "resend all
  grades" of a connection, a `grades_resend_all` event with counts) through
  the optional API hook `resend_all_lti_grades(db, registration_id) ->
  dict` (`status` queued, scheduled, nothing or refused with `code`,
  `message` and `http_status`; may commit `db` when its queue is down;
  501 `grade_transfer_unavailable` without it). Its Celery task
  `tasks.lti_resend_all_grades` is routed to `interactive` in
  `celery_queues`.
  Moving a connection to another group or org, and deleting one, re-derives
  the org's LMS-linking attachments of its exams
  (`org_groups.sync_lti_attachments(_async)`, `collapse_linking_groups`,
  `plan_lti_attachment_sync`, `lti_sync_changed`); the update event
  lists them under `resynced_project_ids`. Deleting a connection with
  `accounts=anonymize` runs set-based
  (`user_anonymization.anonymize_users(_sync)`, `AnonymizationOutcome`).
  Consent first and proof linking (the extended overlay parks a launch until
  consent and links an existing account only after proof):
  `account_activation` gains `EMAIL_METHOD_LMS_CLAIM`,
  `UNPROVEN_EMAIL_METHODS`, `ACCOUNT_LINK_TOKEN_EXPIRY` (the proof-token
  TTL), `email_ownership_proven`, `mask_email`,
  `build_account_link_url`, `account_link_mail_eligibility`,
  `mail_language_for` and `clean_display_name`; the platform mail task
  `emails.send_account_link_confirmation(user_id, token, host,
  connection_name, organization_name)` runs on the EMAILS queue (not an
  extended task). Public standalone host routes (no login, no app shell):
  `/lti/consent` (slot `LtiConsentGate`), `/lti/link-account` (slot
  `LtiIdentityChoice`), `/lti/link-confirm/[token]` (slot
  `LtiLinkConfirm`, prop `token`) and `/lti/error`. The Next
  `/api/lti` proxy passes the `lti_pending` cookie (`Path=/api/lti`)
  through in both directions.
  Staff access to linked exams (D13): `org_groups.lti_staff_role`
  (`protected_org_ids`: on an org whose connections stay superadmin-run
  only its admins count), `get_lti_attachment_map(_async)` (only
  `attached_via='lti'` rows whose org still has an activity linked to the
  project) and `non_lti_attachment`; the three deciders
  (`check_project_accessible`, `get_project_access_tier`,
  `AuthorizationService`, both lanes) give eligible staff of such an org
  the full tier on a PRIVATE exam under any org context, the participant
  tier is unchanged; under the `private` context (the LMS landing pages)
  the same rule opens someone else's NON-private exam to staff of an org
  that links it (`org_groups.linked_attachment_map`,
  `get_linking_org_ids(_async)`: that org's row of any `attached_via`);
  `extensions.lti_protected_org_subset` resolves the protected orgs
  fail-closed. On someone else's NON-private exam the same
  deciders, the edit and effective-role checks and the org project list drop
  the `attached_via='lti'` rows (stale ones included) of protected orgs
  for everyone but those orgs' admins and the row group's admins
  (`org_groups.drop_protected_lti_attachments`,
  `get_lti_row_org_ids(_async)`). `get_effective_project_role(_async)`
  applies the private rule too (someone else's private project: only the
  staff role of a live, unprotected LMS link, else the participant
  fallback). Share management stays with the creator
  unless a manual org row exists. The visibility PATCH keeps linking rows,
  turns a manual row of a linked org into one (with the connection's group),
  drops linking rows whose org no longer links the exam and answers 409
  `lti_attachment_conflict` to a group-aware re-scope of a linked org;
  `ProjectResponse.organizations[]` carries `attached_via`. The project
  lists agree with those deciders: `routers.projects.helpers.
  get_lti_staff_project_ids(_async)` returns the LMS-linked private exams a
  user may open as such staff (the extended student exam list imports the
  async twin). `check_user_can_edit_project(_async)` applies the same
  private rule itself (only a live LMS link opens someone else's private
  exam, protected orgs count only their admins), and
  `get_soft_deletable_project_ids_async` is the one delete rule (a private
  project is its creator's alone; only manual org rows count, an LMS link
  never hands deletion to anyone) behind `DELETE /projects/{id}`, bulk
  delete and the extended student list/detail `can_delete` flag.
  Accepting an organization invitation, also through email verification,
  reactivates a removed membership.
  Host route `/lti/activity` (slot `LtiActivityView`, props
  `resourceLinkId`, `expectedUserId`, `requestedUiMode`) is the teacher
  view.
  Names (D8): `/auth/me`, `/auth/me/contexts` and the login user carry
  `pseudonym`, `use_pseudonym` and `is_lms_account` (there: a launch
  created the account; a proof-linked account keeps its header); shared
  modules `lms_name_masking` (`NameVisibility`, `lms_link_exists`,
  `is_lms_account(_sync)`, `is_lms_provisioned_account(_sync)`) and
  `user_display.masked_name` /
  `prefers_pseudonym`; `services/member_privacy` masks the org member
  list, `/organizations/manage/users`, the group roster, project members,
  the task listing, task assignments, `created_by_name` (list, detail,
  edit and visibility responses; `project_name_masks` for a whole page)
  and the export `users` block (a masked record carries `"masked": true`
  and is imported by id when the account exists). Group admins see real
  names through `reveal_group_accounts` (their groups' connections). New API hook `project_real_name_user_ids(db, viewer,
  project_id, user_ids)` (the people a viewer may see by name on a project;
  project lists unmask only those). The workers (and exports in the API
  process, while the extension loader accepted the package) read the
  optional worker hook `benger_extended.workers.get_name_visibility_fns`,
  which returns `(privacy_protected_member_ids,
  project_real_name_user_ids)`; like the other worker hooks it is NOT in
  `get_hooks()`. Anonymization (D16): `services/user_anonymization`
  (`anonymize_user(_sync)`, `anonymization_check(_sync)`,
  `anonymization_footprint(_sync)`, `revoke_lms_link_tokens`,
  `is_reserved_username`; a fresh `Anonym-<hex>` pseudonym replaces the
  old one), the endpoints `GET /api/admin/lti/registrations/{id}/
  anonymization`, `GET .../user-links/{id}/anonymization`,
  `POST .../user-links/{id}/anonymize` and the superadmin
  `GET|POST /api/users/{id}/anonymization|anonymize`; reactivating an
  anonymized account answers 400 `account_anonymized`; signup refuses the
  `lti-` and `anon-` username prefixes. `get_current_user` returns
  None for inactive accounts (the handlers that use it answer 401), and the
  progress WebSockets refuse inactive accounts.
  Frontend contract (the extended overlay imports these): `lib/lti/
  launchErrors` (`LTI_LAUNCH_ERROR_CODES`, the action categories,
  `isLtiLaunchErrorCode`, `ltiLaunchErrorPath`; the code list mirrors the
  extended `lti/errors.py` page codes, and a parity test in each repo
  compares them) with the `lti.error` locale namespace that the host
  route `/lti/error` renders, and `lib/utils/displayName`
  (`getUserDisplayName`). `StudentModeRedirect` honours the one-shot
  `lti_ui=student|expert` parameter next to `lti_u` / `rl`, and
  `AuthContext` skips the last-org subdomain redirect while `lti_u`,
  `rl` or `lti_ui` is in the URL. Worker-side,
  `immediate_eval_dispatch` exports `BILLING_BLOCK_KEY` and
  `normalize_billing_block`, and `auth_module.org_scope` exports
  `load_org_admin_scope_sync`.
- 2.21: project read access is context-free. `check_project_accessible`,
  `get_project_access_tier` and `AuthorizationService` (both lanes)
  decide from every active org membership; the `org_context` parameter
  stays for call-site symmetry and is ignored (the selected organization
  used to be a read boundary and demoted staff of a started exam to the
  participant tier from the private context). `get_accessible_project_ids
  (_async)` returns the union over all memberships (`_pick_member_org_
  projects`: eligibility, foreign-private, ANNOTATOR exam and archive
  carve-outs, protected LMS orgs) and never raises for the header org; the
  project list sets `effective_role` per row and both list and detail
  carry the new `ProjectResponse.can_edit` (`resolve_project_roles_
  batch_async`). Removed: `org_groups.linked_attachment_map`,
  `get_linking_org_ids(_async)` and the private-context deciders. A
  generation run resolves the org whose keys it spends from the project
  (`org_resolution.resolve_dispatch_org_for_project_async`), not from the
  header.

2.22 (2026-09-22): the selected organization of the client is retired.
  `POST /api/projects/` takes the target `organization_id` in the body
  (private when absent); `/api/users/api-keys/available-models` takes
  `project_id` (dispatch org of that project) or `organization_id`
  (creation target) as query parameters; `require_org_admin` /
  `require_org_contributor` need an explicit org id; the
  `OrgContextMiddleware` (`request.state.organization_context`) is
  gone. `X-Organization-Context` is still accepted and ignored.

2.23 (2026-09-23): the inert `org_context` parameters are removed.
  `check_project_accessible(_async)`, `get_project_access_tier(_async)`,
  `get_accessible_project_ids(_async)`,
  `AuthorizationService.check_project_access(_async)` and
  `org_groups.lti_staff_role` no longer take it, `ProjectAccess` drops
  its `org_context` attribute, and `get_org_context_from_request` is
  gone. `X-Organization-Context` is no longer in the CORS
  `allow_headers`. `POST /api/projects/project-imports` takes the target
  `organization_id` in the body (org-less imports are private). Extended
  callers must stop passing the argument.

2.24 (2026-09-24): the legacy `project_members` table is dropped
  (migration 108) and `project_models.ProjectMember` is removed. Project
  roles come from organization memberships only. Project export no longer
  writes members (`statistics.total_members` stays 0), import skips the
  rows of older exports (`"project_members": 0` in the result), and
  `stream_io.serialize_project_member_row` is gone. Extended code must not
  import `ProjectMember`.

2.25 (2026-09-24): Safe Exam Browser support. `Project.seb_required` and
  `Project.seb_config` (migration 109), the pure verifier `/shared/seb.py`
  and the guards `enforce_seb` / `enforce_seb_async` in
  `routers.projects.helpers` (called by the platform exam endpoints; the
  extended timer and student-exam routes call them too).
  `ProjectResponse.seb_required` is exposed read-only; the extended edition
  owns the settings endpoint that writes both columns.

2.26 (2026-10-02): monitoring hooks (extended issue #125). The optional
  package-level `benger_extended.configure_app(app)` is called once after
  the extended routers are included (`extensions.configure_app`; for
  middleware such as HTTP metrics). The optional API hook
  `on_ops_event(event, **labels)` receives `mail_outcome` (`mail_type`
  verification or password_reset, `outcome` sent or failed) from the
  API's inline mail and `health_check_failed` (`dependency` redis,
  database or celery) from `/health`, through
  `extensions.emit_ops_event`. Worker mail is observed through Celery
  signals. The api image carries `prometheus-client` for the extended
  metrics endpoint.

2.27 (2026-10-02): the feature flag system moves to the extended edition.
  `feature_flags` gets `state` (`off`, `everyone` or `allowlist`)
  in place of `is_enabled`, loses `configuration` and has a nullable
  `created_by` (`ON DELETE SET NULL`); the new `feature_flag_targets`
  table holds the allowlist (exactly one of `user_id` and
  `organization_id` per row). Models `FeatureFlag` and
  `FeatureFlagTarget` (migration 110, which also deletes the retired core
  flags). The platform `/api/feature-flags` router,
  `FeatureFlagService`, `init_feature_flags` and
  `Permission.FEATURE_FLAG_MANAGE` are removed; the extended edition
  serves `/api/ext/feature-flags`. `EmailService()` no longer takes
  `check_feature_flag`. The frontend drops its flag context and gates;
  `/admin/feature-flags` renders the `FeatureFlagsAdmin` slot.

2.28 (2026-10-06): per-group roles. `OrganizationGroupMembership.role`
  (OrganizationRole, NOT NULL) replaces `is_group_admin` and
  `Invitation.group_role` (nullable, set iff `group_id`) replaces
  `invited_as_group_admin` (migration 111, backfill keeps every effective
  right; `ImportJob.organization_group_id` added). In
  `shared/org_groups`: `get_user_group_context(_async)` return
  `{group_id: 'ORG_ADMIN'|'CONTRIBUTOR'|'ANNOTATOR'}`; the new pure
  `attachment_role(group_id, org_role, user_groups)` is the one rule (org
  role on an org-wide attachment, ORG_ADMIN for org admins, else the group
  role, else None); `attachment_eligible` keeps its signature;
  `grants_full_tier(project_kind, role)` takes the attachment role (two
  arguments); `ROLE_RANK`, `best_role`, `role_at_least`;
  `build_select_admin_group_ids(user_id, organization_id=None)` is the
  group-admin scope of every gate (group role ORG_ADMIN, active group,
  active org membership) and `build_select_group_admin_ids(group_id)`;
  `lti_staff_role` / `drop_protected_lti_attachments` keep their
  signatures on the new `user_groups` shape. The best role over all
  eligible attachments wins everywhere. HTTP: group list items carry
  `my_role`; group member rows `role` (POST `{user_id, role}`, PATCH
  `{role}`); org roster `groups[].role`; `/auth/me/contexts`
  `organizations[].groups[].role`; invitations take `group_role` with
  `group_id` (group admins invite with org role ANNOTATOR only) and an
  existing member of a group-scoped invite is added to the group
  (`added_to_group` / `already_in_group`, bulk `added_to_group`
  count); the create-new import takes `organization_group_id`; removing
  an org member deletes their group rows in that org. `lti_admin`: a
  group admin may grant up to `org_admin` (group Admin) on a group-scoped
  connection.

2.29 (2026-10-06): LTI links bound to single tasks or to a whole
  collection (issue #122), migration 112.
  `LtiResourceLink.task_id` (nullable FK `tasks.id` ON DELETE SET NULL,
  index `ix_lti_resource_links_task`; links on exams with exactly one task
  are backfilled). `LtiResourceLink.grade_scope` (String(16) NOT NULL,
  default `'exam'`, CHECK `ck_lti_resource_links_grade_scope` in
  `exam | task | collection`; backfilled `'task'` where `task_id` is
  set): `exam` is the legacy whole-exam link (only valid while the exam
  has one task), `task` grades `task_id` only (NULL `task_id` there
  means the task was deleted), `collection` has one gradebook column per
  task and NULL `task_id`. `LtiGradeSync.task_id` (nullable FK
  `tasks.id` ON DELETE CASCADE, index `ix_lti_grade_syncs_task`): the
  task column a row feeds, NULL for the activity's own column.
  `uq_lti_grade_sync` keeps its name and becomes `UNIQUE NULLS NOT
  DISTINCT (resource_link_id, user_id, kind, task_id)`; upserts target it
  with `on_conflict_do_*(constraint="uq_lti_grade_sync")`. New
  `LtiTaskLineitem` (`lti_task_lineitems`: resource_link_id and task_id
  FKs ON DELETE CASCADE, `kind` final | ai, `lineitem_url`, `status`
  ready | unavailable | error | deleted, `error`; unique
  `uq_lti_task_lineitem` on (resource_link_id, task_id, kind), indexes
  `ix_lti_task_lineitems_resource_link` and `ix_lti_task_lineitems_task`).
  Schemas: `LtiResourceLinkTaskRead{id, inner_id}`; `LtiResourceLinkRead`
  and `LtiResourceLinkAdminRead` carry `grade_scope`, `task_id` and
  `task`; the admin `GET /registrations/{id}/resource-links` rows fill
  them. `LtiGradeSyncRead` carries `task_id`; the admin `GET
  /grade-syncs` rows (and the retry answer) carry `task {id, inner_id}`.
  The import block (`linked_exam_stmt`, `_enforce_linked_exam_task_limit`,
  the API's 422 `multi_task_unsupported`) applies only to exams with at
  least one `grade_scope = 'exam'` link; task and collection links accept
  imports.

2.30 (2026-10-07): uploaded solution files (extended issue #149), migration
  113. New `SubmissionFile` (`submission_files`: `project_id`,
  `task_id`, `user_id` FKs ON DELETE CASCADE; `uploaded_by` and
  `annotation_id` FKs ON DELETE SET NULL; `storage_key`,
  `original_filename`, `content_type`, `size_bytes`, `sha256`,
  `source_format` pdf | docx | text, `extracted_chars`,
  `replaced_result` JSONB, `created_at`; indexes
  `ix_submission_files_task_user` (task_id, user_id, created_at) and
  `ix_submission_files_project`). New
  `routers.projects.annotations.persist_annotation_submission(db, *, task,
  project, user_id, annotation)`: the persistence half of the annotation
  POST (duplicate guard, limits, counters, draft cleanup,
  `on_annotation_created`, assignment completion, report refresh) without
  its access, window and SEB checks.

2.31 (2026-10-07): scores-by-project views. New
  `GET /api/leaderboards/llm-models/{model_id:path}/projects?period=`
  (one model across the caller's readable projects; the per-model routes
  accept slashes in ids); `aggregate_summaries.aggregate_model_project_rows`
  and the `_leaderboard_src_sql` / `_leaderboard_bucket_stats_sql` /
  `_leaderboard_rollup_sql` builders. Frontend: shared
  `components/shared/ProjectScoresDialog` (`ProjectScoreRow`,
  `ProjectScoreCell`, `ScoresPeriod`), the project x metric dialog the
  model catalog uses and the extended annotator leaderboard reuses.

2.32 (2026-10-08): first-visit onboarding + exam Bundesland. Migration 114
  adds `users.exam_bundesland` (two-letter state code, written through
  `PUT /api/auth/profile`, validated by the `Bundesland` Literal) and
  `users.onboarding_state` (JSON). New `PUT /api/auth/me/onboarding`
  (`OnboardingStateUpdate`: `setup_completed_at`, `setup_skipped`,
  `tours` {tier: version}, `reset_tours`; deep-merged). Both fields ride
  on /auth/me[/contexts]. Frontend: the `GlobalOnboarding` slot (rendered in
  both shells by `Layout`), `data-tour` anchors on the expert navigation
  links (`nav-<path>`) and the account menu (`account-menu`),
  `apiClient.setOnboardingState`, the `BUNDESLAENDER`
  codebook (`lib/profile/bundeslaender.ts`) and the `driver.js` dependency.

2.33 (2026-10-08): who pays per group. Migration 115 adds
  `organization_groups.require_private_keys` (nullable Boolean; NULL =
  follow the org's `settings.require_private_keys`). New `org_groups`
  helpers `effective_require_private_keys(org_settings, group_override)`,
  `require_private_keys_for[_async](db, org_id, group_id=None)` and
  `org_pays_for_project(db, org_id, project=None)`; key resolution, provider
  availability, the BYOM org-credential fallback and the extended billing
  policy read the effective value for the project's attachment group. A
  paying group spends its own key, then the org-wide key.
  `GET/PUT /api/organizations/{id}/api-keys/settings` take `group_id`
  (group scope: org admins and that group's admins; `null` = follow the
  org). `get_available_providers_for_context[_async]` and
  `resolve_custom_model_credentials_async` take `project_id`.

2.34 (2026-10-09): grading steps after submit, separate from the reference.
  Migration 116 adds `projects.annotator_step_detail_after_submit`
  (nullable Boolean; NULL = follow `annotator_full_visibility_after_submit`)
  on ProjectUpdate/ProjectResponse and the project export/import. New shared
  module `solution_reveal` (`reference_revealed(project)`,
  `step_detail_revealed(project)`) and the pure
  `rubric_structure.structure_without_guidance` /
  `criteria_without_guidance` (a sheet without step hints and section
  notes). `blinding.step_detail_task_ids_async` /
  `submitted_task_ids_async`; the task-rubrics reads serve a submitter the
  bare outline when only the steps are revealed. The extended student,
  Korrektur and immediate-evaluation reads import both shared modules.

2.35 (2026-10-09): the result of each task in "Meine Aufgaben". New hook
  `task_grade_summaries_for_user(db, project_id, user_id, task_ids)`
  (`extensions.task_grade_summaries_for_user`; `{}` in the community
  edition and when the hook fails); `GET /projects/{id}/my-tasks` returns
  it per row as `grade_summary` (headline values only, null without a
  submission). The frontend slot `MyTaskRowResult` renders it in the row;
  the `MyTasksResultCard` slot is gone.

2.36 (2026-10-10): writing-page presence. Migration 117 adds
  `task_work_presence` (model `project_models.TaskWorkPresence`: one row
  per task and user with `started_at`, `last_seen_at`, `visible`,
  `ended_at`; written by the extended edition only). Frontend extension
  point `registerWritingPresenceReporter(fn)` (`lib/extensions`):
  `useServerDraftSync` calls the reporter on ticks without a change, on
  mount and on tab hide/show; none is registered in the community edition.
  New slots `project-editor-actions` (Quick Actions for the project's
  editors only) and `ProjectLivePage` (`/projects/[id]/live`). The draft
  and checkpoint endpoints run in the threadpool and the draft save is one
  upsert; `on_draft_saved` now runs after that upsert's commit.

2.37 (2026-10-13): N-package extension registry. New shared module
  `extension_registry` (`services/shared/extension_registry.py`) loads
  every package named in `BENGER_EXTENSIONS` (ordered, default
  `benger_extended`) in order; `BENGER_REQUIRE_EXTENSIONS` names the
  packages that must load (unset: the legacy `BENGER_REQUIRE_EXTENDED`
  requires all of them). Per package: namespace guard,
  `COMPATIBLE_CORE_VERSIONS` handshake, then the `REQUIRES_EXTENSIONS`
  check (`{package: [EXTENSION_API_VERSION, ...]}`; the dependency must be
  loaded earlier). New optional overlay attributes: `EXTENSION_ID` (short
  id, default name without `benger_`), `EXTENSION_API_VERSION`,
  `REQUIRES_EXTENSIONS`, `get_task_queues()` (`{task: queue}`, fed into
  `celery_queues.register_task_queue` with the package as owner; new
  packages own `<EXTENSION_ID>.*` task names), `get_api_scopes()` and
  `get_v1_routers()` (collected by `extensions.get_api_scopes_all` /
  `get_v1_routers_all`, no platform caller yet). `extensions.HOOK_SPECS`
  publishes every hook key with its merge policy (CALL_ALL,
  CALL_ALL_ISOLATED, UNION, DICT_FIRST_WINS, SINGLE_OWNER); the keys
  `on_submission_finalized` (CALL_ALL), `assessment_transition` and
  `external_run_policy` (SINGLE_OWNER) are reserved without a caller
  (`extensions.RESERVED_HOOK_KEYS`, part of `PENDING_HOOK_KEYS` since
  2.76). `extensions.load_extended()` loads
  all packages (`_extended` stays the alias of `benger_extended`),
  `extensions.include_extension_routers(app)` mounts their routers:
  packages other than `benger_extended` must mount under
  `/api/ext/<EXTENSION_ID>`, a route two packages claim fails startup for
  a required package (`BENGER_EXTENSION_ROUTE_POLICY=error`, the
  default). `extensions.is_loaded(name)` replaces peeking at
  `_extended`. The workers loop over the loaded packages
  (`register_evaluators` / `register_metric_handlers` /
  `register_tasks` under `extension_registry.owner`), and the worker
  getters (`get_grading_dispatch_policy_fn`, `get_batch_evaluation_policy_fn`,
  `get_grading_finalize_fn`, `get_notification_brand_host_fn`,
  `get_grading_block_fn`, `get_name_visibility_fns`) are resolved through
  `extension_registry.worker_attrs` / `first_worker_attr`. The LLM
  catalog loader merges every package's `get_llm_models_yaml_path()`. The
  classifier-rule, metric-handler and evaluator registries record the
  registering package and log replacements. Helm: `overlays.<name>`
  (`enabled`, `package`, `required`, `order`, `api.env`,
  `workers.env`) renders the two env vars and the per-overlay env.
  API keys (benger-compliance #3). Migration 118 adds `api_keys`
  (`models.ApiKey`: hashed `bgr_<live|test>_<kid>_<secret>` keys owned by
  a user or an organisation, scopes, project allowlist, expiry, revocation,
  per-key limits), `api_key_usage_events` (`models.ApiKeyUsageEvent`,
  append-only usage log, retention via `tasks.cleanup_api_key_usage_events`)
  and `users.is_service_account` (one hidden service-account user per org
  key; excluded from people lists, notifications and login). Keys are
  accepted only on `/api/v1/*` and health (`auth_module.principal`,
  `services.api_key_service`); `require_user` / `get_current_user` /
  `optional_user` resolve them first and set `request.state.principal`;
  `require_superadmin` refuses key principals. Scope vocabulary in
  `app.core.scopes` (`register_scopes` is fed from every package's
  `get_api_scopes()` by `extensions.load_extended`); `routers/v1/_deps`
  provides `require_scope` / `v1_project_access` and the startup audit
  `assert_v1_routes_scoped`. Management routes under
  `/api/organizations/{org_id}/access-keys`, `/api/users/me/access-keys`,
  `/api/admin/access-keys` and `GET /api/access-keys/scopes`. New
  settings: `API_KEY_PEPPER`, `API_KEY_ENVIRONMENT`,
  `API_KEY_DEFAULT_RPM` / `_RPD`, `API_USAGE_RETENTION_DAYS`,
  `API_USAGE_IP_MODE`, `SERVICE_ACCOUNT_EMAIL_HOST`.

2.38 (2026-10-14): French UI and the shared translation catalog. Frontend
  module `@/lib/i18n/locales` (`Locale` = de | en | fr, `LOCALES`,
  `intlTag`, `dateFnsLocale`) and `@/lib/i18n/catalog`
  (`registerTranslations(source, {de, en, fr})` merges an overlay's locale
  trees into the catalog, `TranslationBundle`, `lookup`,
  `translateKey`). `t(key, vars?)` no longer takes an inline default:
  every string lives in a locale catalog. How-to guides and changelog
  entries carry ids only; their copy lives under `howToGuides.<id>` /
  `howToCategories.<id>` and `changelogEntries.<id>`.
  Access keys and `/api/v1` are gated (unreleased): the SINGLE_OWNER
  hook `public_api_enabled(db: AsyncSession, user, *, organization_id)`
  (sync or async) decides per caller, `PUBLIC_API_ENABLED` (default off)
  without an implementation; key management, the platform and overlay v1
  routers answer 404 `feature_disabled` while it is closed, and
  `GET /api/access-keys/availability` returns `{"enabled": bool}` for
  the frontend's entry points.

2.39 (2026-10-18): state-specific exam interfaces. `ExamLayoutPrefs`
  (`users.exam_layout_prefs`, `PUT /auth/me/exam-layout`) gains mode
  `"state"` with `state_code` (a Bundesland, required for that mode) and
  `state_ui` (`align`, `hide_time`, `theme`, `spellcheck`). The
  frontend contract (`@/lib/labelConfig/examLayout`) adds `ExamChrome` /
  `HostExamChrome`: in state mode `useModernExamLayout` reports
  `state: true`, hosts hide their own header and pass `examChrome`
  (`renderTimer(variant)`, `onLeave`, `extra`, `title`) to
  `DynamicAnnotationInterface`, which drops its action bar and hands the
  ModernExamLayout slot `chrome` incl. `onSubmit`. The TimerIntegration
  slot receives `variant: "default" | "state"`.

2.40 (2026-10-19): Korrektur reservations. New table
  `korrektur_reservations` (migration 119, model
  `project_models.KorrekturReservation`): one row per (user, metric,
  target) while a grader has that annotation or generation open in the
  grading modal, with a heartbeat-refreshed `last_seen_at`. Written by the
  overlay to keep a second grader away from the last free slot of a target
  with a grader cap; the platform only owns the schema.

2.41 (2026-10-19): jurisdiction-specific project types and score-less judges.
  `organizations.settings.jurisdiction` (`"DE"` | `"FR"`, default DE;
  shared `org_jurisdiction`) is reported per organization by
  `/auth/me/contexts` and set via `PUT /organizations/{id}/jurisdiction`.
  Frontend: `registerWizardProjectType({id, kind, icon, nameKey,
  descriptionKey, templateId?, jurisdictions?, preset?})` adds options to
  the wizard's project-type picker next to the three base kinds;
  `RegisteredWizardTemplate.jurisdictions` limits a template the same
  way (`@/lib/jurisdiction`). Workers: `benger_extended.workers.
  get_inline_judge(metric)` returns a judge with `compute` /
  `build_row` / `evaluate_single` that the bulk cells and the
  immediate lane call instead of the generic score parser
  (`evaluation/inline_judges.py`). A score-less result carries
  `value: None` and `details.feedback_only: true`; the evaluation
  planner counts it as evaluated (`_row_has_score`).

2.42 (2026-10-19): runtime switch for extension packages. The flag engine
  is back in the platform: `services/shared/feature_flags` (`registry`:
  `FlagDefinition`, `STATE_*`, `register_flags(owner, flags)`,
  `all_flags`, `flag`, `flag_owner`, `PLATFORM_OWNER`,
  `register_master_flag`; `service`: `load_snapshot[_sync]`,
  `evaluate_all_for[_sync]`, `is_enabled_for[_sync]`,
  `public_api_enabled`; `worker`: `flag_enabled_sync`,
  `feature_disabled_result`) and `services/api/feature_flags/deps.py`
  (`require_feature_flag`, `feature_disabled_error`,
  `require_extension_active`). Routes `/api/feature-flags` (`GET /me`
  answers anonymous callers with `{flags, extensions}`; superadmin list,
  PUT, targets and `DELETE /{name}` for unregistered rows) plus the old
  `/api/ext/feature-flags` for one release. `public_api` is a platform
  flag (default from `PUBLIC_API_ENABLED`); the hook stays as an override.
  The registry sync no longer deletes rows nobody registered (admin GET marks
  them `registered: false`); Redis key `feature_flags:snapshot`. Every
  loaded package gets a master flag `extension.<EXTENSION_ID>` (owner: the
  package; default `DEFAULT_RUNTIME_STATE`, else `everyone` for
  benger_extended and `off` for the others), and a flag owned by a
  package evaluates as master AND flag. `extension_activation` decides per
  request/task context (`ExtContext`, `use_context`,
  `extension_active`, `package_active`) with gating classes ALWAYS /
  POLICY_GLOBAL / GATED: `extensions.HOOK_GATING` (every hook key) and
  `extension_registry.WORKER_ATTR_GATING` (worker getters); package
  routers and v1 routers answer 404 `{"code": "feature_disabled", "flag":
  "extension.<id>"}` while inactive, except the `(METHOD, path)` pairs in
  the optional package attribute `UNGATED_ROUTES` (an unknown entry fails
  startup for a required package). Metrics registered while a package
  imports carry it as owner (`register_extended_metrics`); the API lists
  and the workers run them only while the owner is active. Celery messages
  carry the header `benger_ext_ctx` = `{user_id, project_id}`.

2.43 (2026-10-23): margin notes move to the extended edition. The rubric
  judge asks the worker getter `<package>.workers.get_judge_notes()`
  (gating class gated, `ml_evaluation/judge_notes.py`) for a notes
  provider (`enabled`, `schema`, `schema_cost`, `rubric_rules`,
  `finalize`) and writes `annotations` only with one; the platform no
  longer ships `ml_evaluation/margin_notes.py` nor registers the
  `margin_notes` flag (the overlay does, the row keeps its state).

2.44 (2026-10-30): `korrektur_feedback`, the human Korrektur of the
  French exam types on the barème /20, is a human-graded metric:
  `HUMAN_GRADED_METRICS` lists it (so `get_or_create_human_eval_run`
  accepts it and the results read endpoints accept its runs) and migration
  122 adds its partial unique index
  `uq_human_eval_run_per_project_metric_feedback`. Its note /20 lives in
  `details.grade` (never `grade_points`), so the Notenschlüssel
  recompute leaves it alone; `report_snapshot` names it.

2.45 (2026-10-30): access keys on the full API. Besides `/api/v1`, every
  route now accepts access keys through its rule in
  `services/api/app/core/key_routes.py` (`KeyRule`: pattern, methods,
  scopes or never, `neutral`, `bind`), checked by
  `middleware/key_gate.py`; the auth dependencies read the gate's user
  from `request.state.key_gate_user`. Platform routes without a rule fail
  startup (`assert_key_routes_covered`). Overlays declare rules for their
  own routes with the optional package attribute `get_key_route_rules()`
  (`KeyRule` objects or dicts `{pattern, scopes, methods?, neutral?,
  bind?}`) and may map extra path parameters to project resolvers with
  `get_key_project_params()` (`{param: kind}`, for its own routes only, kinds `project`,
  `task`, `annotation`, `evaluation_run`, `response_generation`,
  `report`, or one added via `middleware.key_gate.
  register_project_resolver`); routes of an overlay without rules stay
  closed to keys. New scopes `account:read/write`, `org:manage`,
  `projects:write`, `tasks:write`, `annotations:read/write`,
  `models:read/manage`, `files:read/write`, `admin:platform` (grantable
  values `org_admin_role`, `superadmin`); organization keys may carry
  the role ORG_ADMIN; a key keeps its owner's superadmin rights only with
  `admin:platform`. `GET /api/v1/reference` documents the full API.

2.46 (2026-10-31): hook key `before_annotation_write` (CALL_ALL, gating
  class ALWAYS, `extensions.before_annotation_write(db, task_id, user_id,
  project_id, annotation_id=None, is_update=False)`, the last two passed as
  keyword arguments). The annotation routers call it for HTTP clients
  BEFORE a write, after their access, assignment, window and SEB checks:
  `POST /tasks/{task_id}/annotations` (`create_annotation`, sync
  session, `annotation_id` None) and `PATCH /annotations/{id}`
  (`update_annotation`, a sync session via `AsyncSession.run_sync`,
  `is_update` True), inside `use_context(project_id=...)`. An
  implementation refuses by raising `extensions.AnnotationWriteRejected(
  detail, status_code=409)`, which the routers answer as an HTTP error with
  that status and detail; any other exception propagates and fails the
  write. The server-side timer auto-submit and other callers of
  `persist_annotation_submission` do not call it.

2.47 (2026-11-02): project setting `allow_external_paste` (migration 123,
  `projects.allow_external_paste` NOT NULL, default TRUE; on
  `ProjectResponse` / `ProjectUpdate` and in project export/import).
  False forbids pasting text copied outside BenGER while annotating. The
  frontend hook `@/hooks/useExternalPasteGuard` (`useExternalPasteGuard(
  enabled, onBlocked)`) enforces it; the labeling interface mounts it, and
  overlays with their own answer surfaces mount it there. Also project
  setting `allow_solution_upload` (migration 124, NOT NULL, default TRUE,
  same schemas and round trip): persistence only, the overlay that offers
  answer uploads enforces it. Slot `project-settings-interface-extra`
  (props `settings`, `onSettingsChange`, `editing`) renders overlay
  checkboxes directly below the paste switch in Annotationsablauf &
  -verhalten.

2.48 (2026-11-02): handwritten solution uploads (migration 125).
  - `shared.ai_services.attachments`: `Attachment(mime_type, data,
    filename)` and `generate_with_attachments(service, prompt, attachments,
    *, model_name, ...)`. Anthropic, OpenAI (chat completions) and Google
    read images and PDFs (`SUPPORTS_ATTACHMENTS`); any other provider is
    refused with `UnsupportedAttachmentError` instead of silently dropping
    the pages.
  - `shared.page_documents`: `sniff_page_format`, `classify_pdf_pages`
    (text-layer vs scanned pages), `pdf_subset`, `pdf_page_count`,
    `normalize_photo` (HEIC, EXIF rotation, downsizing). Workers now ship
    pdfplumber, pypdfium2, Pillow and pillow-heif.
  - Table `submission_ocr_jobs` (model `SubmissionOcrJob`; mode own |
    on_behalf | pending, `user_id` NULL only for pending; ordered
    `page_keys`), `submission_files.ocr_job_id` + `page_index`, and
    `projects.handwriting_ocr_enabled` (NOT NULL, default FALSE) +
    `projects.handwriting_ocr_model` (override, NULL = the organization's
    default); both on `ProjectResponse` / `ProjectUpdate` and in
    export/import.
  - `shared.org_ocr`: the organization default lives in
    `organizations.settings.handwriting_ocr_model`, set by
    `PUT /organizations/{id}/ocr-model` (org admins; active official
    multimodal model or null); `effective_ocr_model(db, project)`.
  - `shared.annotation_submission`: `persist_submission(db, *, task,
    project, user_id, fields, was_cancelled=False, auto_submitted=None)`,
    the persistence core of `persist_annotation_submission` (advisory
    lock, update in place, maximum-annotations limit as
    `MaximumAnnotationsReached`, counters, draft cleanup, race fallback),
    now usable from workers; `complete_assignment(...)`.
  - Frontend slot `OrgOcrModelPanel` (props `organizationId`,
    `organizationName`, `settings`, `open`, `onOpenChange`,
    `onSaved`), opened from the organization's "Mehr" menu for org admins.
  - `project_models.attach_ocr_job_to_user(db, job, user_id)` gives a
    pending job its person (creates the `submission_files` rows, mode
    becomes on_behalf; does not commit or persist the annotation).
  - Celery: new queue `ocr` (own worker pool `workerPools.ocr`, compose
    `worker-ocr`) for `tasks.ocr_handwritten_submission` and
    `tasks.ocr_finalize_submission`, 600/660 s.

2.49 (2026-11-02): solutions for people who are not on BenGER yet.
  Migration 126 adds `pending_submission_uploads`
  (`project_models.PendingSubmissionUpload`, `PENDING_UPLOAD_OPEN_STATUSES`):
  an upload parked until the invitee joins. Hook key
  `after_invitation_accepted` (CALL_ALL_ISOLATED, gating class ALWAYS,
  `extensions.after_invitation_accepted(db, invitation, user_id)`), called
  after the commit on every invitation consumption path (accept endpoint,
  signup with token, automatic acceptance on verification); implementations
  own their commit, failures are logged and rolled back. Invitation helpers
  in `routers.invitations`: `invite_or_reuse(db, *, inviter,
  organization, email, group_id=None, host=None) -> (Invitation, created)`,
  `add_existing_user(db, *, actor, organization, user_id, group_id=None)
  -> 'member' | 'added_to_group' | 'added_to_org' | 'needs_invitation'`,
  `pending_invitation(db, organization_id, email)`,
  `queue_invitation_mail(...)`; invitations are valid for
  `INVITATION_VALIDITY_DAYS` = 90 days (was 7).

2.50 (2026-11-02): exam tools (Hilfsmittel), tool providers, synced content.
  Migration 127 adds `projects.exam_tools` (JSONB, NULL = never chosen;
  read-only on `ProjectResponse`; travels through export/import via
  `exam_tools.portable_exam_tools`, which drops `connection_id` at any
  depth) and the tables `tool_providers` (`models.ToolProvider`, incl.
  OAuth client columns and `supports_student_links`),
  `org_tool_provider_connections` (`models.OrgToolProviderConnection`,
  Fernet `encrypted_credential`, `last_sync_*`),
  `user_tool_provider_links` (`models.UserToolProviderLink`, Fernet OAuth
  tokens, `last_sync_*`), `tool_bundles` / `tool_bundle_items`
  (`models.ToolBundle` / `models.ToolBundleItem`, deduplicated by content
  hash, GIN full-text index `ix_tool_bundle_items_search`),
  `tool_entitlements` (`models.ToolEntitlement`, exactly one owner: link,
  org connection or built-in provider), `exam_tool_pins`
  (`models.ExamToolPin`) and `exam_tool_notes`
  (`project_models.ExamToolNote`, one per task and user, not exported).
  `ExamLayoutPrefs.tool_placements` (per tool id: zone left / right /
  float / hidden, order, float box in viewport percent).
  Frontend: `ExamChrome.renderTools(variant)` (host-supplied like
  `renderTimer`; the classic render shows the 'default' variant, the
  modern layout renders the 'modern' variant inside its own layout context,
  a state interface places the 'state' variant itself). Slots:
  `ExamToolDock` (props `variant`, `projectId`, `taskId`,
  `examTools`), `project-exam-tools` (props `project`, `onRefresh`;
  project page after `project-exam-security`), `OrgToolProvidersPanel`
  (same props as `OrgOcrModelPanel`, behind flag `exam_tools`) and
  `profile-tools-extended` (profile page). Celery tasks
  `tasks.exam_tools_sync_law_texts`, `tasks.exam_tools_sync_link`,
  `tasks.exam_tools_sync_org_connection`, `tasks.exam_tools_nightly_sync`
  and `tasks.exam_tools_gc_bundles` route to maintenance.

2.51 (2026-11-11): requirements of a step, and grading per requirement.
  A step node of a Bewertungsbogen structure may list `requirements`
  (`{text, points, standard, element}`; half-point BE that add up to the
  step's `max_score`; `standard` null or `"folgerichtig"`, `element`
  null or `"definition"`). `rubric_structure`: `step_requirements`,
  `requirement_lines`, `has_requirements`,
  `checklist_spec_from_structure`, `stored_checklist_spec`,
  `rubric_checklist_spec`,
  `REQUIREMENT_STANDARD_RULE` / `REQUIREMENT_DEFINITION_RULE` (the
  closing sentences of an outline rendering) and
  `rubric_prompt_text(..., alternatives="branch" | "replace")`. The
  Bewertungsbogen judge grades a sheet per requirement in every lane when
  every step of its outline lists requirements
  (`LLMJudgeEvaluator.bind_task_rubric(rubric, margin_notes, score_unit)`;
  `metric_parameters.rubric_score_unit`: `"binary"` by default,
  `"bullet"`, or `"step"` for one number per step). The scoring data is
  the generator's own (`generation_metadata.checklist_spec`) while the row
  still carries the text it was rendered with, else the one built from the
  outline; a sheet without requirements in its outline keeps one number per
  step. `ml_evaluation.checklist_scoring` gains the score unit
  `"binary"` (states `erfuellt`, `nicht_erfuellt`,
  `nicht_einschlaegig`, `unsicher`; `zitat_nicht_belegt` set by code;
  a status word that names no state reads as `unsicher`),
  `binary_state`, `requirement_worth`, `build_schema_within` and
  `mock_judgment`; the judge's notes
  (`judge_notes`) and the end-to-end test mode now cover that lane too.
  Evaluation rows of such a grading carry `details.checklist` (with
  `unsettled_be` and `not_applicable_be`; either can set
  `assessment_status` to `review_required`) and
  `details.assessment`, and each step of `details.scores` its
  `anforderungen`. A row without scores keeps `details.assessment` when
  the judge wrote one. An edit of a generated sheet's outline drops
  `generation_metadata.checklist_spec` and `rendered_text_replace`
  together with `rendered_text`; an edit that leaves the outline as it is
  keeps them, and every new version keeps `contract_version` and
  `review`. The requirement lane owns its prompts
  (the grading template of a project's config is not used there);
  `rubric_judge_prompts.requirement_judge_prompts()` serves them to
  readers outside the worker from `rubric_requirement_prompts.json`, a
  file written from the worker code
  (`services/workers/scripts/write_rubric_requirement_prompts.py`, pinned
  by the workers suite).

2.52 (2026-11-11): OpenOlat, deep linking and the course roster (LTI).
  `lti_platform_registrations.lms_family` may be `'openolat'` and
  `lti_resource_links` gains `context_memberships_url` (the NRPS URL of
  the launch; migration 129). `LMS_FAMILY_PATTERN` allows `openolat`.
  `GET /api/admin/lti/registrations/{id}/tool-config` returns
  `deep_link_url` (the launch URL; the extended edition answers
  `LtiDeepLinkingRequest` there). The frontend proxy and the Helm ingress
  let an LMS frame `/api/lti/launch` and `/api/lti/deep-link` (besides
  `/api/lti/register/init`); the API limits framing with CSP
  `frame-ancestors`. How-to guide `lti-setup-openolat`.

2.53 (2026-11-16): production-ready rubric grading: generation job records,
  the check step and the edit log of grading sheets, the app version.
  - Generation jobs: table `rubric_generation_jobs` (migration 136;
    `project_models.RubricGenerationJob`,
    `RUBRIC_GENERATION_JOB_STATUSES`, `RUBRIC_GENERATION_JOB_ENTRY_POINTS`;
    every FK `SET NULL`, `celery_task_id` unique), the serializer
    `rubric_generation_jobs.serialize_rubric_generation_job(job, *,
    project_title, task_inner_id, user_label, organization_name)`, the
    superadmin read `GET /api/admin/rubric-generation-jobs` (filters,
    `total`, `items`, `facets`) and the slot
    `RubricGenerationJobsAdmin` on `/admin/rubric-generation-jobs`.
  - Check step (migration 137): `projects.rubric_review_required`
    (`ProjectResponse.rubric_review_required`, read-only),
    `task_rubrics.review_state` / `reviewed_at` / `reviewed_by` (in
    `TaskRubricResponse`), the append-only table
    `task_rubric_review_events` (`project_models.TaskRubricReviewEvent`;
    a `BEFORE UPDATE` trigger allows only the two SET NULL actions).
    `task_rubric_service`: `RubricReviewRequired` (code
    `rubric_review_required`), raised by `activate_task_rubric` before
    any write when the project requires the check and the sheet is not
    `"confirmed"` (so also by `create_task_rubric(status="active")` and
    the clone of an edited active sheet; `ensure_activation_allowed` is
    the rule itself); the clone keeps the review fields;
    `create_task_rubric(..., origin=)` stores `generation_metadata
    ["origin"]` (an object of at most 4 KB). The platform routes answer a
    refusal with 422 `{"code": "rubric_review_required", "rubric_id",
    "message"}`; `TaskRubricCreate.origin`. Project export and import
    carry the new columns and the events (`rubrics` /
    `rubric_review_events` per task, flat `task_rubric_review_events` /
    NDJSON `task_rubric_review_event`). Slot `ProjectRubricReviewPage`
    on `/projects/[id]/rubric-review`.
  - `app_version.app_version()`: the image tag from `BENGER_APP_VERSION`
    (set by the Helm chart on the api, every worker, the beat and the
    migration job), `None` when unset.

2.54 (2026-11-17): exam readiness seams (no grading without a usable sheet).
  - Exam not open yet: optional worker attribute
    `<package>.workers.get_exam_open_block_fn` (gating class `gated`)
    returning `fn(db, *, project, user_id) -> None | dict | str`. The
    platform asks it in `enforce_project_read_window(_async)` after the
    window rule and in the `/api/data` scope, never on writes; editors,
    superadmins and the attempted tier pass. The guards now return the tier
    the caller must apply from then on; with the keyword
    `allow_attempted=True` a blocked non-editor with an own submission is
    demoted to `TIER_ATTEMPTED` (own submissions only) instead of refused.
    Opt in only where the attempted tier's scoping is applied to the
    returned tier; without it every blocked non-editor is refused, an own
    submission included. A block answers 403
    `{"code": "exam_not_ready", "reason", "message", "project_id"}`
    (`helpers.EXAM_NOT_READY_CODE`; `exam_open_block(_async)` is the
    rule itself). A failing hook counts as open. Without a package nothing
    changes.
  - `task_rubric_resolution` (sync): `resolve_grading_rubric(db, task,
    metric_parameters, *, review_required=None)` is the one sheet lookup of
    the judge cells, the immediate grading and the dispatch
    (`evaluation.cell_evaluator._resolve_task_rubric` delegates to it);
    `split_held_rubric_judges`, `RUBRIC_JUDGE_METRIC`,
    `RUBRIC_MISSING` (`"rubric_missing"`), `NoUsableRubricError`.
    `metric_parameters.rubric_selector` picks only a sheet with
    `review_state == "confirmed"` when the project has
    `rubric_review_required`.
  - Immediate dispatch: a sheet judge on a task without a usable sheet is
    not dispatched; the other configs run and the run lists the held ones in
    `eval_metadata.held_configs`. With nothing else to grade the grading
    is blocked (`billing_block` with `code`/`reason`
    `rubric_missing`, `task_id`, `held_configs`; error
    `billing_blocked:rubric_missing`), which the hourly sweep retries
    without the attempt cap. `immediate_eval_dispatch`:
    `split_held_configs(db, project, task, configs)` for dispatchers that
    build their own run, `dispatch_waiting_gradings(db, task_id)` grades
    the held answers of a task (trigger `rubric_ready`),
    `queue_waiting_gradings(task_id)` queues it as the worker task
    `tasks.dispatch_waiting_gradings` (`interactive`), and
    `grading_retry_state(db, project, annotation)` says whether an
    ungraded answer is `held`, `retrying`, `exhausted` or
    `none`.
  - Worker: the immediate grading skips a sheet judge without a usable sheet
    (`skipped_configs[].reason == "rubric_missing"`, also
    `nothing_to_grade.reason` when nothing else ran) instead of writing
    an error row; an error row that still says the sheet is missing (bulk
    cells, a sheet removed mid-grading) carries
    `metrics[<metric>].error_code == "rubric_missing"`.

2.55 (2026-11-17): creation-wizard drafts (migration 141).
  - `projects.is_wizard_draft` (`ProjectResponse.is_wizard_draft`,
    read-only) and the table `project_wizard_drafts`
    (`project_models.ProjectWizardDraft`: `project_id`, `created_by`,
    `client_key` unique per creator, `target_organization_id` /
    `target_group_id` (SET NULL), `state` JSONB with `state_version`,
    `step_id`, `touched_at`, `created_at`, `finished_at`). A draft is
    private and has no organization rows until its finish.
  - `project_models.project_listable()` (not deleted and not a draft: the
    predicate of every list, count and aggregate) and
    `project_is_wizard_draft(project)`. `get_accessible_project_ids`
    (sync and async), the project list, the dashboard counts, the aggregate
    summaries, the v1 project list and `/api/data` leave drafts out; the
    per-project deciders do not, so the creator opens the draft.
  - Routes `POST|GET /api/projects/wizard-drafts`, `GET|PUT|DELETE
    /api/projects/{id}/wizard-draft`, `POST .../wizard-draft/finish`,
    `GET .../wizard-draft/tasks` and `PUT .../wizard-draft/tasks/{task_id}`
    (`routers/projects/wizard_drafts.py`; `discard_wizard_draft`). The
    visibility PATCH and share-link creation answer 409 `{"code":
    "wizard_draft"}` on a draft (`wizard_drafts.wizard_draft_refusal`),
    `DELETE /api/projects/{id}` discards it, and a draft's share links do
    not resolve.
  - Key scope: while a draft has no organization rows, its target
    organization counts as the project's organization for its creator in
    `org_resolution` (`resolve_dispatch_org_for_project` and
    `billing_org_options`, sync and async; same membership and
    `min_role` rules), and its target group is the scope group of
    `org_groups.resolve_project_group_for_org` (sync and async) while the
    creator may create a project there (`user_may_scope_to_group` and its
    new twin `user_may_scope_to_group_async`). `org_groups.
    wizard_draft_target(_async)` reads the target.
  - `project_purge.enqueue_purge_job_async` / `enqueue_purge_job_sync`
    (with `active_purge_job_*`, `supersede_if_stale_*`,
    `PurgeQueueUnavailable`): queueing a purge, shared by the purge and
    discard routes and the worker.
  - `wizard_drafts`: `WIZARD_DRAFT_RETENTION` (30 days since the last
    change), `draft_expires_at`, `purge_stale_wizard_drafts` and the
    daily beat task `tasks.purge_stale_wizard_drafts` (queue
    `maintenance`).
  - Frontend: `registerWizardDraftPolicy({ applies, describeDiscard? })`
    and the draft hooks `registerWizardDraftHook('created' |
    'tasksSynced' | 'configSynced', fn)` (`@/lib/extensions/wizardDraft`).
    `created` runs once after the draft was created; `tasksSynced` after
    every task sync (moving past the data step, and on "Create");
    `configSynced` after title, label config and evaluation configs were
    written into the draft and before they are read back, every time the
    user moves to the rubric step and once more on "Create" (before the
    post-create hooks and the finish route). Draft mode applies only while a
    registered policy applies or a draft is open; otherwise the wizard
    navigates and creates as before. The policy's `applies(wizardData)`
    is asked when the user leaves step 1; `describeDiscard({ projectId })`
    returns extra lines for the confirmation before a draft is discarded
    (wizard footer or unfinished-drafts list), e.g. how many generated or
    checked grading sheets will be lost, and is ignored when it fails. The
    stale-draft sweep also discards a draft whose `project_wizard_drafts`
    row is gone (it cascades away when the creator is hard-deleted).
    The rubric step slot
    `ProjectWizardRubricStep` gets `draftProjectId`; post-create hooks
    get `draft: true` in draft mode.
  - Frontend: the policy's awaited guard `beforeLeaveStep?({ projectId,
    fromStepId, toStepId, skippedStepIds, wizardData, confirm })`, the only
    member that can hold the wizard. In draft mode it is asked for each
    applying policy on every forward move (Next and step-dot jumps forward,
    which pass `skippedStepIds` without opening them; after the draft
    exists, before the move's syncs) and on "Create" (`toStepId` null,
    before the final syncs). Resolving false keeps the user on the current
    step; a guard that throws shows its message and keeps the user there.
    `confirm(WizardConfirmRequest)` opens the wizard's own confirmation
    dialog. Backward moves and the wizard outside draft mode are never
    guarded; `getApplyingWizardDraftPolicies(wizardData)` lists the
    applying policies.

2.56 (2026-11-18): system key of a generation (no migration).
  - `services/shared/system_profile.py`: `parameter_profile(params)`
    (temperature, top_p, max_tokens and the reasoning knobs
    `reasoning_effort`, `thinking_budget`, `thinking_token_budget`,
    `prompt_mode`, `enable_thinking`; never seed or run index),
    `parameter_profile_sha256` (SHA-256 of the sorted compact JSON) and
    `system_key(model_id, profile)` = `"<model_id>@<first 12 hex>"`. A
    reasoning arm of one model is a system of its own; its repeats are not.
    The profile holds the parameters as sent for DeepInfra and as
    configured for other providers until they report what they sent.
  - `generations.response_metadata.system` and the run's
    `parameters.system`: `{key, model_id, provider, provider_model_id,
    response_model, parameter_profile, parameter_profile_sha256}`. Answers
    generated before 2.56 carry no `system` block.
  - Reasoning knob `enable_thinking` (`"on"` / `"off"`, a
    `reasoning_config` select) in a model's run config. DeepInfra sends a
    model's declared `reasoning_effort` or `enable_thinking` (as
    `chat_template_kwargs`) with the run value or the declared default,
    and reports `reasoning_params_sent`, `provider_model_id` and
    `response_model` in its response metadata; the worker records the
    reported knob in the run's `parameters`.
    `provider_capabilities.model_reasoning_config(model_id)` reads the
    catalog declaration.

2.57 (2026-11-18): compliance records (migration 145).
  - Tables `compliance_assessments`, `compliance_suite_runs` and
    `compliance_findings` (`models.ComplianceAssessment`,
    `ComplianceSuiteRun`, `ComplianceFinding`). A finding carries
    `requirement_ref`, `metric`, `system_key`, `scope`, counts,
    `value` / `ci_low` / `ci_high` / `ci_level` in double precision,
    `ci_method`, `threshold`, `verdict`, `baseline`, `details` and
    the ids of the analysis run and estimate it was derived from
    (`analysis_run_id`, `analysis_estimate_id`; plain indexed ids without
    a foreign key, like `compliance_suite_runs.analysis_run_ids` and
    `compliance_assessments.release_id`, until those tables exist). The
    composite key `(suite_run_id, assessment_id)` ties a finding to its run.
  - `compliance_records` (shared, pure): the assessment statuses and the
    static `ASSESSMENT_TRANSITIONS` table with `transition_assessment`
    (stamps `registered_at` and `thresholds_hash`, `attested_at`), the
    suite-run statuses with `SUITE_RUN_TRANSITIONS` and
    `transition_suite_run`, `VERDICTS`, `REGISTRATION_LOCKED_FIELDS`,
    the `check_*` guards (terminal assessments and finished suite runs are
    read-only, only drafts are deleted) raising
    `ComplianceRecordConflict(code, detail)`, and `canonical_json` /
    `canonical_sha256`. The overlay's workflow and workers write through
    these rules; the platform routes never change an assessment's status.
  - Routes `GET|POST /api/compliance/assessments`, `GET|PATCH|DELETE
    /api/compliance/assessments/{id}`, `GET|POST
    .../assessments/{id}/suite-runs`, `GET|PATCH|DELETE
    /api/compliance/suite-runs/{id}`, `GET|POST
    .../suite-runs/{id}/findings`, `GET /api/compliance/findings`
    (by assessment, suite run, analysis run or estimate) and `GET|PATCH|DELETE
    /api/compliance/findings/{id}` (`routers/compliance_records.py`):
    ORG_ADMIN and CONTRIBUTOR members of the assessment's organization,
    deletes ORG_ADMIN only, 409 `{"code", "message"}` from the guards.
    Access keys are refused (`key_routes`).

2.58 (2026-11-18): uniform retryability of a failed provider call (no
migration).
  - Every provider's error response (OpenAI, Anthropic, Google, Mistral,
    Cohere, Grok, DeepInfra, Custom endpoints) carries a boolean
    `metadata.retryable`: whether the same call can succeed when tried
    again. It comes from one shared classifier,
    `ai_services.base_service.classify_retryable(exc)`, on the original
    exception: False for an invalid or missing key, any 4xx other than
    408/409/429 (unknown model 404, bad request, content filter, context
    length), an exhausted quota or billing limit sent as 429
    (`insufficient_quota` / `billing_hard_limit_reached`, where the
    provider names it), an unresolvable host and the url_guard rejection;
    True for 408/409/429, 5xx, timeouts, connection failures, a stream
    whose connection drops midway (httpx `ReadError` or
    `RemoteProtocolError`) and a model answer that did not parse. Only a
    4xx or 5xx counts as an HTTP status: an Anthropic stream that fails
    after HTTP 200 is True when its error event's `error.type` is
    `overloaded_error`, `api_error`, `rate_limit_error` or
    `timeout_error`. Google's own empty-answer error is False for a
    safety block and True otherwise. Callers that repeat a failed
    generation read this flag instead of `error_type` or
    `retry_attempts[-1].retryable`. `error_type` and each provider's
    own retry behaviour are unchanged; `base_service` also exports
    `is_transient_upstream_error`, the DeepInfra / Custom backoff
    predicate.

2.59 (2026-11-18): variant designs, the declared and freezable design of a
  variant experiment (counterfactual and robustness tests), migration 142.
  - Table `variant_designs` (`project_models.VariantDesign`: `key`
    unique per project, `spec` JSONB, `version`, `status`
    draft|frozen, `content_hash`, `frozen_at/by`, `provenance`). The
    spec follows `shared/schemas/variant_design.schema.json` (factors with
    typed levels, `role` and `source` task|structure|system|run, the
    unit, optional slots, outcome, gold and invariance bindings).
  - `task.meta.variant` is a reserved key (`variant_designs.META_KEY`,
    `shared/schemas/task_variant.schema.json`: `design`, `unit`,
    `factors`, `slots`, `spans`, `provenance`) and the single source
    of each task's place in a design. `tasks.variant_design` /
    `variant_unit` / `variant_cell` are derived from it by the trigger
    `trg_tasks_variant_sync` (`project_models.TASKS_VARIANT_DDL`); never
    write them. `variant_cell` is the design cell (the within-unit task
    factors of the assignment), and `uq_tasks_variant_cell` allows one
    task per cell and unit,
    `fk_tasks_variant_design` requires the design (a writer flushes a
    new design before its tasks).
  - Every ORM flush validates the `meta.variant` it writes against its
    design (`variant_design_guard.check_session_tasks`, a `before_flush`
    listener on every Session). Refusals raise
    `variant_design_guard.VariantDesignError` (`status_code`, `code`,
    `detail`); the API answers them, and the database guards'
    errors (`error_from_db`), with 422/409 `{"detail": {"code",
    "message", "problems"?}}`; the importers raise `ImportValidationError`.
  - A frozen design makes its tasks' `data` and `meta.variant`
    read-only and takes no new tasks (the trigger; SQLSTATE 23001, message
    `variant_design_frozen`), and their bulk delete answers 409. An
    overlay that writes task data must expect that refusal.
  - Pure rules in `variant_designs` (`validate_spec`, `DesignView`,
    `validate_task_variant`, `DesignCheck`/`check_design` for the
    assignment, balance and span-invariance checks, `content_hash`);
    service functions in `variant_design_guard` (`run_checks`,
    `freeze_design`, `update_design_spec`, `serialize_design`,
    `export_document`, `iter_design_records`).
  - Routes under `/api/projects/{id}/variant-designs` (list, create,
    `import`, get, `export`, PUT spec, DELETE draft, `check`,
    `freeze`); reads need the full-data tier, writes edit rights.
  - Exports carry `variant_designs` (JSON and comprehensive, only when
    the project has any) and `variant_design` records (NDJSON); every
    importer creates them before the tasks and freezes them again (same
    content hash) before its commit. A flat import row may carry
    `meta.variant` as JSON in a column of that name. The v1 task reads
    never carry `meta.variant`.

2.60 (2026-11-19): per-slot label configs (Label Studio `<Repeater>`; no
migration).
  - Label configs may contain `<Repeater on="$array" indexFlag="{{idx}}">`.
    It is expanded against each task's data exactly as Label Studio's
    `Tree.tsx` expands it (children once per array element, the index flag
    replaced by the 0-based element index in every attribute, the Repeater
    becoming a `<View>`), so results are stored under plain indexed control
    names (`risk_0`, `risk_1`, ...). BenGER attributes `answerKey` and
    `answerKeyStart` (default 1) name the key that identifies an item in an
    array answer. Rules (`label_config_repeater.repeater_errors`, enforced
    by `LabelConfigValidator`): `on` is a `$` binding (looked up
    exactly, case-sensitive), no nesting, every named control carries the
    flag in its name, at most once per attribute, no expanded name equals an
    outside control's name or another template's expansion, and answer keys
    are unique.
  - `shared/label_config_repeater.py`: `expand_repeaters(config,
    task_data)` (a config without a Repeater comes back unchanged),
    `expand_repeaters_with_counts` (to given counts, e.g. the longest
    array), `repeater_blocks` (`RepeaterBlock` / `RepeaterControl`
    with `answer_property`, `item_key`, `item_count`),
    `map_array_answers` (`ArrayAnswerError`), `repeater_answer_schema`,
    `repeater_answer_example`, `derive_slot_map(config, task_data,
    patterns)` (slot index to control names, from a Repeater or from
    `{idx}` name patterns for hand-written indexed controls) and
    `control_targets`.
  - `ResponseParser.parse(..., task_data=None)`: required for a Repeater
    config; an array answer (top-level list for the only block, or an object
    keyed by `answer_property`) is mapped onto the indexed names, by
    `answerKey` or by position, and a misfitting array is a
    `validation_error`; only blocks with answer controls take array
    answers. `generate_json_schema_from_label_config(...,
    task_data=None)` and `generate_format_instructions(...,
    task_data=None)` describe a Repeater block as one array of objects,
    pinned to the task's item count when `task_data` is given. The
    generation worker and the reparse route pass the task's data.
  - `LabelConfigParser.extract_fields`: a field inside a Repeater keeps
    its template name with a `repeater` entry (expand the config first for
    indexed names); `bound_data_fields` includes a Repeater's `on` array
    instead of the bindings into its items, and blinding reads `$a[i].b`
    as the top-level key `a`.
  - `services/label_config/project_expansion.expanded_project_label_config_async`
    (longest array per Repeater, one SQL aggregate each), used by evaluation
    field detection, the multi-field field list and the `answer_fields` of
    the v1 project view (`serialize_project_public` takes
    `expanded_label_config`). The stored evaluation config of a Repeater
    project keeps the `repeater_item_counts` it was expanded to and is
    regenerated on read when the tasks' counts change.
  - `ResponseParser` JSON extraction: a JSON boolean answering a Choices
    field with "true"/"false" choices is stored as that choice; a closing
    code fence may follow the JSON directly; when neither a fenced block nor
    the whole text decodes, the last JSON object or array in the text is
    read; a `<Choices choice="multiple">` (or `"multiple-dropdown"`)
    answer may be a list of choices, stored as `value.choices`; the
    structured-output schema asks for a list of the choice values there,
    also inside a Repeater block.
  - Routes `GET /api/projects/{id}/label-config/label-studio` (the config
    expanded for Label Studio, with `item_counts`) and `GET
    /api/projects/{id}/label-config/slots?task_id=&pattern=` (slot map).
  - The Label Studio task export fills a result's missing or dangling
    `to_name` from its control's `toName` in the task's expanded config
    (`convert_to_label_studio_format(results, targets)`); stored results are
    unchanged.
  - Frontend: `parseLabelConfig(xml, taskData?)` expands Repeaters
    (`@/lib/labelConfig/repeater`, exact path lookup like the backend),
    data bindings resolve `[n]` indexes, and
    `extractFieldsFromLabelConfig(xml, tasksData)` (project creation
    wizard) lists a Repeater's indexed names to the longest array of the
    imported tasks, none without data.

2.61 (2026-11-19): generation fidelity (migration 143).
  - `generations.request_record` (JSONB), `request_sha256`,
    `first_response_content` and `retried` (`models.Generation`). The
    record holds every request the provider client sent for the generation
    (`ai_services.request_capture`: `capture_requests()` scope,
    `record_request(provider, api, body, capture=...)` called by every
    provider service right before its send, `build_request_record`,
    `request_sha256`, `normalized_view`); for SDK clients the body is
    replaced by the JSON the SDK hands to httpx / httpx2 inside the scope
    (`capture: "http_body"`, with `path`). A provider service added by
    an overlay records its requests the same way, or the worker stores the
    call it made marked `capture: "worker_call"`.
  - Provider services take `continuation=[{role, content}, ...]` on
    `generate` / `generate_structured`: turns sent after the first user
    prompt (`base_service.continuation_turns`).
  - Prompt structures take `append_schema_instruction`,
    `structured_output` (`auto` / `off`), `format_retry`,
    `answer_schema` and `refusal_heuristic` (`generation_fidelity`:
    `answer_format(structure)`, `answer_skeleton(label_config,
    task_data, answer_keys)` and `schema_instruction`,
    `render_answer_schema` / `AnswerKeys`, `refusal_matches`,
    `MAX_GENERATION_RUNS_PER_TASK` = 100). The appended skeleton lists the
    flat answer fields under their rendered answer keys plus one example
    object per item for each Repeater block; a config without a Repeater
    appends the same text as before. `ResponseParser` takes
    `answer_keys` (kept by the per-task Repeater parser);
    `ParseResult.mapped_values`; `answer_controls(task_data)` names the
    indexed controls the format retry checks a parse against.
  - `GET /api/runs/generations/{id}` children carry
    `has_request_record`, `request_sha256`, `retried` and
    `first_response_preview`; `GET /api/runs/generations/{id}/trials/
    {trial_id}/request` returns one trial's `request_record` and
    `request_sha256` (same access rules, 404 for a trial of another run).
  - Exports carry every generation column in both modes (`data` also
    names the job's `structure_key`); the task-level import keeps them,
    groups jobs by model and structure and keeps each row's `run_index`.
  - The `system` block's `parameter_profile` is read from the first
    request the client sent (`system_profile.parameters_sent(entry)`, per
    API: chat.completions, openai.responses, anthropic.messages,
    google.generate_content, mistral.chat, cohere.chat), so filled-in and
    coerced values count; a `worker_call` entry or a body without those
    parameters falls back to the run config as in 2.56.

2.62 (2026-11-19): the analysis engine for variant experiments (migration 146).
  - `services/shared/analysis` (`import analysis`; importing the package
    pulls in no numeric library): `analysis.spec` (`validate_spec`,
    `normalize_spec`, `spec_hash`, `SpecError`, `DEFAULT_CONVENTIONS`,
    `BASE_COLUMNS`; the JSON Schema `schemas/analysis_spec.schema.json`,
    spec format 1), `analysis.expression` (`parse_expression`, grammar 1),
    `analysis.observations` (`Observation`, `variant_of_task_meta`,
    `typed_field_values`, `observations_from_records`),
    `analysis.db_source.iter_observations(db, project_id, inputs, counts)`
    (the seam to `tasks.meta.variant`; the frame's `system` column is
    the generation's system key `response_metadata.system.key`, see 2.56,
    read from the metadata as stored (a JSON object or its JSON text), and
    falls back to the model id for answers generated before 2.56; its
    `retried` column is `generations.retried`, see 2.61),
    `analysis.frame`
    (`build_frame`, `frame_hash`, `to_parquet`, `from_parquet`),
    `analysis.runner.run_spec(frame, spec)` (estimates in a fixed order with
    the keys of `ESTIMATE_KEYS`), `analysis.multiplicity.adjust` and
    `analysis.version.ENGINE_VERSION` (1.0.0). Estimators `fe_ols`,
    `mean_rate`, `paired_within`; variances iid, HC1, one- and two-way
    cluster with `ssc` `statsmodels` | `fixest` | `none`; inference
    normal or t; linear and ratio contrasts, TOST, Holm, Bonferroni,
    Benjamini-Hochberg (exploratory families only), MDE.
  - Tables `analysis_runs` (`models.AnalysisRun`) and
    `analysis_estimates` (`models.AnalysisEstimate`), cascading with the
    project and the run.
  - Queue `analysis` (`celery_queues.ANALYSIS`, served by the bulk pool)
    and the worker task `tasks.run_analysis(run_id)`; frame snapshots under
    the durable storage prefix `analysis/`.
  - Routes `GET /api/analysis/engine`, `POST /api/analysis/specs/validate`,
    `POST|GET /api/projects/{project_id}/analysis-runs`,
    `GET /api/analysis-runs/{analysis_run_id}`, `.../estimates` and
    `.../frame` (`routers.analysis`: `create_run`,
    `load_run_for_read`, `serialize_run`, `serialize_estimate`,
    `build_select_estimates`), and the v1 reads
    `GET /api/v1/projects/{project_id}/analysis-runs`,
    `GET /api/v1/analysis-runs/{analysis_run_id}` and `.../estimates`
    (scope `results:read`). The key gate binds `analysis_run_id` to its
    project.

2.63 (2026-11-19): import provenance and idempotent re-import (migration 147).
  - `import_jobs.payload_sha256`, `source_manifest` (JSONB),
    `idempotency_key` and `duplicate_of_job_id` (`models.ImportJob`),
    built by the shared module `import_provenance` (`hash_fileobj`,
    `build_manifest`, `idempotency_key`, `lock_import_key`,
    `find_completed_import`, `no_op_result`,
    `validate_declared_manifest`, `track_written_tasks`,
    `record_written_tasks`), and the table `import_job_tasks`
    (`models.ImportJobTask`) linking each import to the tasks it wrote.
  - `tasks.import_project` takes `reimport`. A job whose key (payload
    hash, target, mode, model map) equals that of a completed import whose
    written tasks all still exist completes as a no-op: nothing written,
    `duplicate_of_job_id` set, `result.no_op` true and
    `result.duplicate_of`.
  - The import job requests take `source_manifest` (declared, stored under
    `source_manifest.declared`) and `reimport`; cloud imports take
    `reimport`. The job status carries `payload_sha256`,
    `source_manifest` and `duplicate_of_job_id`.

2.64 (2026-11-19): analysis results page and the /compliance route shells
  (no migration).
  - `GET /api/analysis-runs/{analysis_run_id}/estimates` items carry their
    row `id` (`serialize_estimate(row, with_id=True)`), the value a
    compliance finding's `analysis_estimate_id` cites; the v1 estimates
    keep their schema without it.
  - Pages `/projects/[id]/analysis` (the project's runs; editors start a
    run from a spec, `?from=<runId>` prefills one) and
    `/projects/[id]/analysis/[runId]` (status, forest plot, estimates with
    families and adjusted p-values, provenance, spec, fits, frame download).
  - Reusable components for overlays: `@/components/analysis/ForestPlot`
    (`ForestPlot` with `rows`, `nullValue`, an optional shaded
    `band` and inner intervals), `ContrastForestPlot`,
    `EstimatesTable`, `RunProvenance`; `@/lib/api/analysis`
    (`analysisAPI` and the run and estimate types) and
    `@/lib/analysis/results` (formatting and grouping helpers).
  - Compliance slots, rendered only while the master flag
    `extension.compliance` is on for the viewer
    (`@/components/compliance/ComplianceSlot`: `useComplianceSlot`,
    `ComplianceRouteShell`, `ComplianceInlineSlot`):
    `ComplianceDashboard` on `/compliance` (no props),
    `AssessmentDetail` on `/compliance/assessments/[assessmentId]`
    (`{ assessmentId }`) and `AnalysisRunFindings` on the analysis run
    page (`{ projectId, run, estimates }`). A registered
    `ComplianceDashboard` also adds the Compliance entry to the
    navigation.

2.65 (2026-11-19): estimator extensions, slot frames, cross-project frames and
lookup tables of the analysis engine (migration 148; `ENGINE_VERSION` 1.1.0,
frame format 2).
  - Estimators `logit` (Newton-Raphson; iid, HC1 and cluster sandwich
    variances; fixed effects as dummies with `informative_only`; contrasts
    of kind `ame`, the average marginal effect of setting a column to a
    level; `separation_bound` withholds p-values, status `separation`),
    `mixedlm` (statsmodels `MixedLM`, random intercept per `groups`,
    `reml`, `mixedlm_optimizers` and `mixedlm_max_se_ratio`; a fit with
    an infinite log-likelihood or a variance on the boundary is refused),
    `bradley_terry` (`players`, `reference`, `link` logit or linear;
    parameters `strength[<level>]`), `plackett_luce` (`stages`) and
    `clogit_rank1` over `choice_set` (default `generation_id`), and
    `spearman` (`x`; parameter `(rho)`). Estimator-only conventions in
    `analysis.spec.ESTIMATOR_CONVENTIONS`; estimand keys per estimator in
    `ESTIMATOR_KEYS`. Modules `analysis.ml` (`newton`, `fit_logit`,
    `fit_plackett_luce`, `sandwich`) and `analysis.mixed`.
  - Every estimand takes `joint_tests` (by `contrasts`, `parameters`
    with `*` or weight `rows`): estimate rows of kind `wald` with the
    chi2 statistic, its rank as `df` and the p-value
    (`analysis.inference.wald_test`).
  - Frames: base column `project_id`; `frame: {"unit": "slot"}` unpivots
    `meta.variant.slots` to one row per generation and slot (column
    `slot`, the slot factors as columns; `Observation.slots`,
    `variant_of_task_meta` returns `slots`). Measures: field names with
    `{idx}` and `slot` (own, other or an index), `slot_factor` and
    `slot_aggregate` (mean, sum, min, max, sd, count, is_ranking).
  - `inputs.projects` stacks further projects with their own designs
    (`analysis.db_source.iter_run_observations`); starting such a run and
    downloading its frame need the ORG_ADMIN or CONTRIBUTOR role on each of
    them and, for a project-restricted access key, the key's access to each
    (403 `analysis_input_forbidden`). Reading such a run (detail,
    estimates, the v1 reads) needs read access to each input project and
    the stored lookup tables' owners, otherwise 404, and the run lists leave
    it out (`routers.analysis.may_read_run_inputs`, `hidden_runs_filter`;
    a purged input project no longer counts). The worker fails a run whose
    input project was deleted or purged before its results are stored
    (`analysis.db_source.check_input_projects`). Purging a project removes
    the frames of other projects' runs that read it.
  - Lookups (`lookups` in the spec: inline `rows` or a stored `table`
    with `name`, `version` and optional `project_id` and
    `content_hash`) join by key columns before the measures
    (`analysis.frame.join_lookups`). Table `analysis_lookup_tables`
    (`models.AnalysisLookupTable`, immutable versions,
    `analysis.lookups.validate_table` and `lookup_hash`) and
    `analysis_runs.resolved_inputs` (further projects, stored tables with
    their hashes); `analysis.db_source.load_lookup_tables`.
  - Routes `POST|GET /api/projects/{project_id}/analysis-lookups` and
    `GET .../analysis-lookups/{name}/versions/{version}`
    (`routers.analysis`: `serialize_lookup`, `check_run_inputs`);
    `create_run` takes the request's access-key principal; runs serialize
    `resolved_inputs` (also in the v1 run detail). `library_versions`
    record statsmodels.

2.66 (2026-11-19): codes for variant experiments (migration 149).
  - Coder plugins: an overlay's workers module may export
    `register_coders(registry)`; the workers call it through
    `analysis.coders.load_overlay_coders` (each package as owner) before an
    analysis run or a code validation reads a coder. A coder subclasses
    `analysis.coders.Coder` (`name`, `version`, `outputs` typed
    `number` | `text` | `bool`, optional `source_modules`,
    `code(text, context: CoderContext)`; `FunctionCoder` wraps a plain
    function). The registry hashes the name, version, outputs and the
    source of every counted module (`coder_code_hash`); runs and
    validations record the hash and the owner, and a coder of a package
    switched off for the run's context does not run (gated).
  - Text pattern sets (`analysis.text_patterns`: `validate_pattern_set`,
    `normalize_pattern_set`, `pattern_set_hash`, `compile_pattern_set`,
    `CompiledPatternSet`, schema `schemas/text_pattern_set.schema.json`,
    format 1) with task literals `{{task.<path>}}`; list measures
    (`analysis.list_measures`); code identity and the confirmatory rule
    (`analysis.codes`: `code_identity`, `confirmatory_code_measures`,
    `CodeInputs`); coding samples and agreement (`analysis.coding`:
    `draw_sample`, `normalize_validation_code`, `validation_metrics`).
  - Spec measures `list`, `text_pattern`, `coder`, `judge_code` and
    the spec key `pattern_sets` (spec format 1 stays; a spec without them
    hashes as before). `Observation.answer_text`;
    `iter_observations(..., with_text=)`, `code_needs`,
    `load_judge_values`, `coding_task_sources`,
    `coding_generation_values` in `analysis.db_source`;
    `build_frame(..., codes=CodeInputs)` and `FrameResult.codes`.
    `ENGINE_VERSION` stays 1.1.0: no existing number moves.
  - Tables `coding_projects` (`models.CodingProject`) and
    `code_validations` (`models.CodeValidation`), column
    `analysis_runs.codes`; coding tasks carry `tasks.meta.coding`.
    Worker task `tasks.run_code_validation` on the `analysis` queue
    (`analysis_jobs.coding`). A confirmatory family's code measures need
    a completed validation with the same identity hash, or the run fails.
  - Routes `POST|GET /api/projects/{project_id}/coding-projects`,
    `GET /api/projects/{project_id}/coding`,
    `POST|GET /api/projects/{project_id}/code-validations` and
    `GET /api/code-validations/{code_validation_id}` (`routers.coding`;
    key-gate kind `code_validation`). `GET /api/analysis-runs/{id}`
    returns `codes`.
  - Evaluation metric `text_pattern` (`metric_parameters.pattern_set` and
    `code`, checked on save). Metric handlers may set
    `wants_raw_values` (values as stored, not lower-cased),
    `uses_task_data` (`compute(..., task_data=)`) and `reference_free`
    (cells run once per prediction field, under the field key
    `<config>|<pred>|`, without a reference value);
    `SampleEvaluator.evaluate_sample` takes `task_data`.

2.67 (2026-11-19): counts and listings reflect analysis runs (no
  migration, additive response fields only).
  - `ProjectResponse.analysis_count`: completed analysis runs of the
    project, on the detail and, batched in one grouped count, on the list
    (`routers.projects.helpers.count_analysis_runs_by_project` and
    `count_analysis_runs_by_project_async`, `build_select_analysis_counts`).
    A run that reads a further project counts for its own project.
  - `GET /api/dashboard/stats` (overview) adds `generations_count`,
    `evaluations_count` and `analyses_count`; `projects_with_generations`
    and `projects_with_evaluations` stay as aliases with the same values
    (they always carried the counts, not a number of projects).
  - `GET /api/runs` takes `type=analysis` (`RunSummary` gains `name`,
    `frame_rows`, `estimates_count`, `spec_hash`, `engine_version`).
    Every type filters the accessible projects in the query, so `total`
    and the pages count exactly the listed runs; analysis runs that read a
    further project the user may not read are left out, as in the
    per-project run list.
  - Report statistics (`report_service.get_report_statistics` and
    `get_report_statistics_batch`), the snapshot's `statistics` and the
    published list items carry `analysis_count`.

2.68 (2026-11-19): inter-annotator agreement per control (no migration,
  additive only).
  - `GET /api/evaluations/projects/{project_id}/annotator-agreement`
    (access-key scope `annotations:read`): per control of the labeling
    interface, Fleiss' kappa, pairwise Cohen's kappa and percent agreement
    for `choices` and `rating`, Pearson's r and mean absolute deviation
    for `number`, over tasks with two or more active annotations;
    `available: false` without overlap. Computed by
    `annotator_agreement.project_annotator_agreement` (shared) with
    `bg_statistics.compute_agreement`; annotators are labelled by
    `user_display.masked_name`.
  - The report snapshot gains `annotator_agreement` (the same object
    without `available`, or `None`), and the Annotation section the
    flag `show_agreement`.
  - `report_snapshot.apply_section_visibility` applies the section flags
    when a report is served: with `show_agreement` off, every read path
    serves `annotator_agreement` as `None`; with `show_participants`
    off, every read path leaves out the agreement pairs and the participant
    lists of the snapshot and the Annotation section, keeping the aggregates
    and `participant_count`. The stored snapshot is not changed.

2.69 (2026-11-19): analysis runs on the evaluations page (no migration, no
API change).
  - `/evaluations` has a result type: Metrics (unchanged) or Analyses
    (`?type=analysis`) with the URL state `run`, `chartType`,
    `systems`, `estimands`, `family` and `newRunFrom` (opens the
    start dialog prefilled with that run's spec). The run page moved to
    `/evaluations/analysis/[runId]`; `/projects/[id]/analysis`,
    `/projects/[id]/analysis?from=<runId>` and
    `/projects/[id]/analysis/[runId]` redirect permanently (308, in the
    frontend proxy).
  - Path helpers `@/lib/results/paths`: `analysisRunPath(runId)`,
    `evaluationsPath({ projectId, type, run, newRunFrom })` and
    `legacyAnalysisPath(pathname, search)`. Overlays link to result pages
    through them.
  - Interval rows `@/lib/results/intervalRows` (`IntervalRow`,
    `intervalRowsFromStatistics`, `intervalRowsFromEstimates`,
    `filterEstimates`, `systemsOf`, `estimandsOf`, `contrastLabel`):
    one shape for metric statistics and analysis estimates.
  - `ChartType` gains `forest` (both result types);
    `DynamicChartRenderer` takes `intervalRows` (forest, and bar and
    table without models); `ForestPlot` takes `mode` (`point` or
    `bar`); `EstimatesTable` takes `showFilters`;
    `StatisticalResultsPanel` takes `analysis` (`{ run, estimates }`)
    and shows its Inference and Fit blocks
    (`@/components/evaluation/statistics/AnalysisStatistics`);
    `@/components/analysis/StartAnalysisDialog` wraps the spec form.
  - The compliance slot `AnalysisRunFindings` keeps its name and props
    (`{ projectId, run, estimates }`) and renders in two hosts: the run
    page and, for the selected run, inline in the Analyses view of
    `/evaluations`. The component must render compact content without a
    page heading, breadcrumb or full-width layout.

2.70 (2026-11-19): the project report covers the whole project (no
  migration, additive API changes only).
  - `report_snapshot.build_report_snapshot` adds the `data`,
    `generation`, `human_evaluations` and `reproducibility` sections;
    `reproducibility.snapshot_sha256` is the SHA-256 of
    `report_snapshot.canonical_snapshot_json` (`snapshot_sha256`).
    `report_snapshot.public_snapshot` is the view served to readers
    outside the project (judge parameters, import manifests and design
    provenance as hashes only); `model_is_public` and `hidden_model_ids`
    hold the hidden-model rule the report applies in every section.
  - `report_service.can_publish_report` and `can_publish_project` allow
    any project with tasks and at least one result (annotations,
    generations, evaluation or analysis runs); the refusal reasons are
    `REASON_NO_TASKS` and `REASON_NO_RESULTS`.
  - `routers.reports.can_edit_report` and `require_report_author`: a
    superadmin, the project's creator or an `ORG_ADMIN` of an attached
    organization authors the report; `ReportResponse.can_edit` carries
    the answer. Saving report content keeps the server's snapshot. Readers
    who do not author the report get the section visibility of 2.68 and,
    outside the project, the public view on top.

2.71 (2026-11-19): analyses are configured and started on the project page
(no migration).
  - `evaluation_config.analysis_plans`: named analysis specs
    `[{id, name, spec, spec_hash, saved_at, saved_by}]`. Both writers of
    the document (`PUT /api/evaluations/projects/{id}/evaluation-config`
    and `PATCH /api/projects/{id}`) validate every spec with the engine
    (`analysis.spec.normalize_spec`) in `validate_evaluation_config_write`
    and answer 422 `invalid_analysis_plan` with `errors` (the engine's
    messages under `/analysis_plans/<i>/spec`), then stamp with
    `services.analysis_plans.apply_analysis_plans_write`: `spec_hash` is
    `analysis.spec.spec_hash` of the normalized spec (what a run started
    from it records), `saved_at` and `saved_by` change with the hash; all
    three are server-owned. The list replaces the stored one, null deletes
    it; at most 50 plans with unique ids and a name of at most 200
    characters.
  - `GET /api/projects/{id}/variant-designs` and `GET .../{key}` add
    `unit_count` (distinct `variant_unit`) and `cell_count` (distinct
    `variant_cell`) of the design's tasks next to `task_count`
    (additive).
  - Frontend: `@/components/analysis/ProjectAnalysesSection` (the Analyses
    part of the project page's Evaluation card, CONTRIBUTOR and ORG_ADMIN
    only) with `VariantDesignsTable` (status, units, cells, hash, check,
    freeze, import) and `AnalysisPlansPanel`; `StartAnalysisDialog`
    takes `planId` and offers a plan picker (saved plans, the
    `fromRunId` run, a blank spec);
    `NewAnalysisRunForm` is built on `AnalysisSpecForm` (name, spec,
    validate, submit) and takes `planHash`. `analysisAPI.listPlans` and
    `savePlans`; `specErrorsOf` also reads `invalid_analysis_plan`.
    `@/lib/api/variantDesigns`: `variantDesignsAPI` (`list`, `check`,
    `freeze`, `importDocument`) and `variantDesignRefusalOf`.

2.72 (2026-11-19): the project report's Analyses section (no migration,
  additive API changes only; 2.71 is taken by the Evaluation card's analysis
  start).
  - `report_snapshot.build_report_snapshot` takes `analyses` and copies
    the selected completed single-project runs (`report_analysis_runs`,
    `analysis_run_problems`) with their metadata and the estimates each
    exhibit selects; `parse_analyses_section` validates the stored section
    (`AnalysesSectionError`, limits `MAX_REPORT_ANALYSIS_RUNS`,
    `MAX_RUN_EXHIBITS`, `MAX_REPORT_ESTIMATES_PER_RUN`),
    `exhibit_selects` and `estimate_systems` are the exhibit filter
    rule. A run whose frame holds a hidden model is member-only
    (`analysis_runs_member_only`, `has_member_only_analyses`):
    `public_snapshot` withholds it and `report_service.can_publish_report`
    refuses it with `REASON_ANALYSIS_RUNS`.
  - `GET /api/projects/{project_id}/report/analysis-runs` lists the runs a
    report author can pick. Saving report content answers 422
    `invalid_report_analyses` for an invalid section.
  - `analysis.frame.frame_models` names the models of a frame, which an
    analysis run records as `resolved_inputs.models`; each fit summary
    records the reference level of every categorical term
    (`references`).
  - Frontend: `@/components/analysis/ContrastForestPlot` exports
    `ContrastForest` (one contrast, a given band, no pickers) and
    `EstimatesTable` takes `compact`; the report's exhibits are
    `@/components/reports/view/AnalysesSection` and `AnalysisExhibit`.

2.73 (2026-11-19): shared variant and analysis views (no migration).
  - Routes `GET /api/projects/{project_id}/variant-designs/{key}/units`
    (the design's units in name order with their task counts, `limit` up
    to 500 and `offset`) and `GET .../units/{unit}?system=` (every task
    of one unit with its factors, the texts the design lets vary with their
    declared spans, gold values, the answers of one system with parsed
    values, flags, request hashes and each answer's `hash_check` (the
    state the request route reports, by `request_capture.hash_check`),
    `generations_truncated` when answers
    beyond `MAX_RUNS_PER_TASK` were left out, and the unit's assignment,
    balance and invariance check). Both need full read access to the project's task
    content, like the frame download (403 `variant_unit_forbidden`), and
    answer 404 `variant_design_not_found` or `variant_unit_not_found`.
    Read models in `variant_unit_views` (`list_units`, `unit_view`,
    `shape_unit_view`); access keys need `tasks:read_reference` and
    `results:read`.
  - The trial request route `GET /api/runs/generations/{id}/trials/
    {trial_id}/request` gains the hash check (`computed_sha256`, the hash
    of the stored record by `request_capture.request_sha256`,
    `hash_matches` and `hash_check`: `verified`, `mismatch`,
    `record_missing` for a hash kept without its record, which is shown
    as not checkable rather than tampered, or `no_hash`) and `parent_id`, `task_id`, `model_id`,
    `system_key`, `structure_key`, `retried`, `first_response` and
    `first_response_truncated`; `GET /api/runs/trials/{trial_id}/request`
    answers the same by the trial id alone (`routers.runs.trial_request_view`;
    path parameter `trial_id` binds access keys to the trial's project).
  - `analysis.observations.system_key` and `response_metadata_object`
    (moved from `analysis.db_source`, which still exports the latter).
  - Components for overlays, all fed by plain props with a loader beside
    them: `@/components/analysis/EstimateProfileChart` (estimates over an
    ordered or numeric scope, series, facets, fitted slopes for every line
    or per line and a reference slope, a band; data from
    `@/lib/analysis/profile`: `profileFromEstimates`, `scopeColumns`,
    `defaultProfileColumns`, `profileSlopes` (only slopes the run
    estimated of exactly what is plotted: levels of `mean_rate` with the
    `{x: 1}` contrast of a linear model on the outcome, `fe_ols` or
    `mixedlm`, never a link-scale coefficient, per series level under an interaction of x and the
    series factor; none for differences),
    `specEstimands`, `specDesigns`), `EstimateProfiles` (the profile
    view of a run), `ValueDistributionChart` (exact values or bins, a
    reference line, the mean), `StrengthForestPlot` (Bradley-Terry
    strengths against the reference per scope) and `EstimatesForest`,
    `VariantUnitViewer` and `VariantUnitLoader` (twin tasks of a unit
    with their spans highlighted, answers and requests; `@/lib/analysis/
    units`: `segments`, `twinPairs`, `resolveFocus`,
    `focusForContrast`), `RequestRecordView` and `RequestRecordLoader`
    (a request record with its hash check), `VariantDesignPanel` and
    `VariantDesignsLoader` (factor tree, hashes, checks), `ExamplesPanel`
    (the units behind a contrast); `@/lib/api/variantViews`
    (`variantViewsAPI` and the unit, request and design types) and
    `@/lib/analysis/labels` (`systemParts`, `systemLabels`,
    `shortenLabel`, `levelText`).
  - `ChartType` gains `profile`, offered only where `availableTypes`
    names it (the Analyses view). The Analyses view and the run page draw
    Bradley-Terry estimands as strength forests and show the profile and
    the examples of a contrast; the run page lists the variant designs the
    run read; the generation page's request view is `RequestRecordView`.
2.74 (2026-11-19): agreement and validity views (no migration, additive API
  changes only).
  - `GET /api/projects/{project_id}/code-validations` takes `of`:
    `coding` (the default, the coding project's own validations) or
    `answers` (the validations of the project's answers, on every coding
    project drawn from it the caller can open, each with
    `coding_project_title`).
  - `report_snapshot.build_report_snapshot` adds
    `analyses.code_validations` (`_analysis_code_validations`): the
    validations the Analyses runs' codes accepted, with the stored
    agreement (only from a coding project `can_open_project`, the new
    keyword argument, grants the author building the snapshot), `used_by`
    and `member_only`; `public_snapshot` leaves
    member-only ones out and `apply_section_visibility` empties the list
    for `sections.annotations.show_code_validations: false`.
  - Frontend: `StatisticalResultsPanel` shows the Agreement and validity
    block (`@/components/evaluation/statistics/AgreementValidity`:
    `RunAgreementBlock` for a run with codes, `JudgeAgreementBlock` for
    the metrics' `judge_agreement_by_model_metric`), also on the run
    page; `@/components/evaluation/CodeValidationAgreement` draws one
    validation's agreement from plain props; `@/lib/api/coding`
    (`codingAPI`) reads validations; `AnalysisRun.codes` is typed
    (`AnalysisCodeRecord`); the statistics blocks' layout primitives are
    `@/components/evaluation/statistics/blocks`.


2.75 (2026-11-19): the experiment features behind platform feature flags
  (migrations 151 and 152; docs/features/feature-flags.md; 2.71 is taken by the
  Evaluation card's analysis start, 2.72 by the report's Analyses section,
  2.73 by the shared variant and analysis views, 2.74 by the agreement and
  validity views).
  - Three platform flags (`feature_flags.registry.VARIANT_EXPERIMENTS` =
    `variant_experiments`, `COMPLIANCE_RECORDS` = `compliance_records`,
    `REPORT_PAPER` = `report_paper`), owner `platform`, default
    `off`, coupled to no master flag. An overlay that uses these features
    (the compliance overlay) needs them on for its users:
    `compliance_records` for `/api/compliance` and the `/compliance`
    shells (besides `extension.compliance`), `report_paper` for the
    report as project paper of 2.70, `variant_experiments` for everything
    else listed below. Migration 152 rolls all three out on deploy: a flag
    nobody has set (no row) becomes `allowlist` with the TUM organization
    as its only target when that organization exists; an existing row is
    left as it is.
  - Off, the routes of 2.56-2.74 answer 404 `feature_disabled`
    (`feature_flags.deps.require_variant_experiments` /
    `require_compliance_records`; an organization key's organization
    counts on the v1 analysis routes), the analysis and code-validation
    jobs end failed with `FEATURE_DISABLED_MESSAGE`, and every changed
    behaviour takes its previous branch: no request record (the httpx hook
    is installed on the first capture scope, no longer at import), no
    system key, prompt structures at the default answer format, the
    single-value multi-choice schema and the previous parsing
    (`ResponseParser(..., variant_experiments=)`,
    `generate_json_schema_from_label_config(..., variant_experiments=)`),
    runs per task at most 25 (`generation_fidelity.max_runs_per_task`),
    `text_pattern` neither offered nor run
    (`metric_filters.FLAGGED_METRICS`, `without_flagged_metrics`),
    `<Repeater>` an unsupported field type, no import provenance, the
    previous generation export and nested import, no analysis counts, no
    annotator agreement (also computed from annotations alone, it stays
    behind the flag), a completed analysis run is no result for publishing
    (`report_service.REASON_NO_RESULTS_WITHOUT_ANALYSES`), and new
    snapshots carry no agreement, analyses section or analysis count and,
    inside the paper's parts, no variant designs, import provenance,
    refusal, retry or request record shares or analysis runs
    (`report_snapshot.EXPERIMENT_SNAPSHOT_KEYS`,
    `EXPERIMENT_STATISTICS_KEYS`, `EXPERIMENT_LIST_KEYS`,
    `EXPERIMENT_IMPORT_FIELDS`, `EXPERIMENT_GENERATION_FIELDS`); none of
    these is served while the flag is off for everybody. A report save
    neither adds nor changes
    `sections.analyses` nor adds `show_agreement` or
    `show_code_validations`, the statistics panel shows no judge
    agreement, and an evaluation config write drops
    `analysis_plans` (`services.analysis_plans.without_analysis_plans`),
    so stored sections and plans stay as they are.
  - `report_paper` off: only superadmins author reports (each route's
    previous 403), the previous publish rule (tasks, LLM generations,
    completed evaluations; `report_service.REASON_NO_GENERATIONS`,
    `REASON_NO_EVALUATIONS`), and new snapshots have no data, generation,
    human evaluation or reproducibility part
    (`report_snapshot.PAPER_SNAPSHOT_KEYS`), none of which is served while
    the flag is off for everybody. `report_snapshot.gated_snapshot`
    leaves out the parts of the flags that are off; after every part left
    out for a reader (flags, visibility switches, the public view),
    `report_snapshot.with_served_hash` computes
    `reproducibility.snapshot_sha256` over what that reader gets, and an
    unchanged read keeps the stored hash.
  - Catalog entries can belong to a flag: `default_config.feature_flag`
    (the model) and `default_config.reasoning_config.feature_flag` (its
    reasoning knob); `catalog_flags` (`model_offered`,
    `served_default_config`, `reasoning_config_for`) applies them and
    `provider_capabilities.model_reasoning_config` returns no knob while
    its flag is off.
  - `feature_flags.scope` (`flag_scope`, `scoped_flag`,
    `scoped_answer`, `flag_on_for_anybody`) carries a job's answer into
    shared code; `feature_flags.worker.flag_enabled_or_default`;
    `service.is_enabled_for_caller(_sync)`, `on_for_anybody`,
    `is_on_for_anybody(_sync)`; `extension_activation.flag_snapshot`;
    `require_feature_flag(name, key_organization=False)`.
  - The reserved task key of variant assignments is `meta.benger_variant`
    (`variant_designs.META_KEY`; the CSV column `meta.benger_variant`);
    `meta.variant` is plain data again. Migration 142 no longer rewrites
    stored rows; migration 151 moves the assignments of a database that ran
    its first version and returns `meta.variant_legacy` to
    `meta.variant`. Design files, imports and specs name the new key, and
    a refused assignment's problem paths start at
    `variant_designs.META_PATH` (`/meta/benger_variant`).

2.76 (2026-11-24): one current score per evaluation method (no migration,
  additive).
  - New optional hook key `evaluation_method_selection` (SINGLE_OWNER,
    GATED), called as `hook(db, project, configs, user_ids)` through
    `extensions.evaluation_method_selection`. It names which evaluation
    configs grade one method and which config of each group is official,
    per project or per submitting account; the others are research data.
    The answer shape is documented in `shared/evaluation_methods.py`.
    Without an implementation (or when it fails) every config is its own
    method.
  - `extensions.PENDING_HOOK_KEYS` is now the union of
    `RESERVED_HOOK_KEYS` (keys without a platform caller yet) and
    `OPTIONAL_HOOK_KEYS` (keys the platform calls but an overlay need not
    implement, currently `evaluation_method_selection`). An overlay's
    handshake test must not require any of them.

2.77 (2026-11-24): preset method names in the reader's language; the
  unused project publish flag is no longer mapped or served (migration 153).
  - Frontend metric registry: `AvailableMetric.presetNameKeys`, the i18n
    keys of the names an overlay's presets store as a config's
    `display_name`. `localizedEvalConfigName(config, t)`
    (`@/lib/evaluation/evalName`, `config` carrying `display_name`,
    `metric` and `metric_parameters`) renders a stored name that is
    still the metric's own name or one of those keys, in any UI language,
    in the reader's language: alone, or followed by exactly the judge-model
    suffix `computeDefaultEvalName` appends for the config's parameters
    (kept as is). Any other name, also one with another `(...)` suffix,
    was typed and stays as stored. Display only: configs are still matched
    by their stored name.
  - `projects.is_published` is no longer mapped or served (no code read
    it; visibility, archiving and the access window decide who sees a
    project). `Project`, `ProjectUpdate` and `ProjectResponse` no
    longer carry it, and project exports no longer write it (imports ignore
    it). Migration 153 only gives the column a server default FALSE, so pods
    still on the old model keep working during a rollout or rollback; the
    column is dropped in a later release.
    `project_reports.is_published` is unchanged.

2.78 (2026-11-24): grading sheet import and Korrektur comment fields
  (migration 154, additive).
  - `korrektur_comments.highlight_field` (nullable): the label-config name
    of the field a highlighted passage was marked in.
    `project_schemas.KorrekturCommentCreate` / `KorrekturCommentResponse`
    carry it, the project export and both imports round-trip it.
  - `rubric_import.parse_rubric_file` returns `declared_total` (the total
    the file states, or `None`) and warnings may carry the values they
    name (`declared`, `computed`, `column`, `read_column`, `rows`,
    `sheets`, `read_sheet`); new warning codes `columns_ignored` and
    `sheets_ignored`. A total row no longer ends the outline.
  - `rubric_structure.register_own_scale_metric` (an extension package
    declares a metric that grades on its own scale),
    `unregister_own_scale_metric`, `metric_has_own_scale`,
    `grade_scale_applies` and `rubric_mirror_text`: the task-data mirror
    of a sheet leaves the Notenschlüssel out when every enabled method is
    registered as grading on its own scale. Saving the methods re-renders
    the mirrors when that answer changes.

2.79 (2026-11-24): gradings held back for a release (migration 155,
  additive).
  - Notification type `evaluation_released` (migration 155 adds it to
    the `notificationtype` enum): a teacher released a grading that was
    held back for review. `notify_evaluation_received(source="release")`
    sends it; default channels in-app and email on, and like every type
    each recipient switches it in the notification settings (both channels
    honour the stored preference). The email reuses
    `evaluation_received.html` and the link the other grading types use.
  - `metric_filters.row_awaits_release(metrics)`: a `task_evaluations`
    row holds a feedback-only result (`details.feedback_only`, core 2.41)
    that is not released yet (`details.review.status != "released"`).
    The immediate grading notice (`evaluation_received_immediate`) skips
    a run whose rows all wait for their release, so a held-back draft no
    longer announces "AI grading ready"; the batch notice
    (`evaluation_received_batch`) counts a feedback row only when the
    judge released it at write time (`details.review.released_by =
    "judge"`, a field the overlay writes); a draft or a row a teacher
    released tells nobody there. Announcing a teacher's release stays with
    the overlay that releases.
  - Slot `ProjectReleaseReviewPage` (props `{projectId}`) on
    `/projects/[id]/release-review`: the page where a project's editors
    review held-back gradings and release them. Without the slot the route
    says it needs the extended edition.

2.80 (2026-11-24): withdrawing a submission (migration 156, additive).
  - `annotations.withdrawn_at` / `withdrawn_by` / `withdrawal_reason`
    (`Annotation` model, `AnnotationResponse`, the data export and both
    imports). A withdrawal keeps the row, sets `was_cancelled` and records
    who, when and why; `withdrawn_by != completed_by` marks a return by a
    project editor. `annotation_submission.withdraw_submission(db,
    annotation, actor_id=, reason=)` is the one writer (row lock, task
    counters, `is_labeled`; no commit) and raises
    `SubmissionAlreadyWithdrawn`.
  - `POST /projects/annotations/{id}/withdraw` (`{"reason": str}`,
    required, at most `project_schemas.WITHDRAWAL_REASON_MAX_LENGTH`
    characters): the author through the write gates of an edit, anyone else
    with `check_user_can_edit_project` rights; 409 `annotation_withdrawn`
    for a cancelled row. `PATCH /projects/annotations/{id}` no longer
    changes `was_cancelled`: 409 `annotation_withdrawn` on a cancelled
    row, 422 `withdrawal_reason_required` for `was_cancelled: true`.
  - New hook keys (CALL_ALL, ALWAYS), both called with a sync session inside
    the withdrawing transaction: `before_annotation_withdraw(db,
    annotation, actor_id, *, by_author)` refuses with
    `AnnotationWriteRejected`; `on_annotation_withdrawn(db, annotation,
    actor_id, *, by_author, reason)` runs after the row is marked and
    before the commit (must not commit; an exception rolls the withdrawal
    back).
  - `NotificationType.SUBMISSION_RETURNED` (`submission_returned`, in-app
    and e-mail by default) sent by the platform after a return
    (`notification_service.notify_submission_returned`);
    `notification_links.SUBMISSION_NOTICE_TYPES` /
    `is_submission_notice_type` (the grading notices plus this one) open
    the submission's page. Frontend: `projectsAPI.withdrawAnnotation(id,
    reason)`, `Annotation.withdrawn_*`, `isSubmissionNoticeType`.

2.81 (2026-11-24): sheet judges beyond the Bewertungsbogen judge, and
  sheets graded by argument (no migration, additive).
  - `task_rubric_resolution.register_sheet_judge_metric(metric)` (an
    extension package calls it at import time in the api and the workers
    process; `unregister_sheet_judge_metric`, `metric_reads_task_sheet`)
    declares a metric whose judge can grade along the task's sheet.
    `is_rubric_judge(config)` is true for `llm_judge_rubric` and for a
    config of a registered metric whose `metric_parameters` say
    `use_task_rubric: true` (`USE_TASK_RUBRIC_PARAM`), nothing else.
    Such a config is held like `llm_judge_rubric` while its task has no
    usable sheet (`split_held_rubric_judges`, the shared immediate
    dispatch, the single-sample skip) and `dispatch_waiting_gradings`
    grades its waiting answers once the sheet is usable.
    `NO_RUBRIC_ERROR` no longer names the metric. Saving an evaluation
    config refuses `use_task_rubric: true` on a metric that is neither
    `llm_judge_rubric` nor registered, and only `llm_judge_rubric`
    binds the sheet to its evaluator (`bind_task_rubric`).
  - Inline judges (`evaluation/inline_judges.py`): for a sheet judge the
    bulk cell resolves the task's sheet (the `rubric_missing` error row
    without one) and passes it as `task_rubric` to `compute`; the
    immediate lane passes it to `evaluate_single` (raising
    `NoUsableRubricError` without one). Each only when the function takes
    a `task_rubric` keyword (`inline_judges.accepts_keyword`). The
    evaluator of an inline judge is not bound to the sheet.
  - `rubric_structure`: optional `structure.placement` with the one
    value `"anywhere"` (`PLACEMENT_ANYWHERE`, `PLACEMENT_VALUES`,
    `sheet_placement`): the sheet grades by argument, so a step's point
    counts wherever the answer makes it. `validate_structure` refuses
    other values, `normalize_structure` keeps it and
    `task_rubric_service.structure_equal` compares it. The Bewertungsbogen
    judge then uses the argument wording of its placement rule in both
    lanes (`llm_judge_evaluator.rubric_judge_prompts`,
    `checklist_scoring.placement_rule`); sheets without it grade exactly
    as before.

2.82 (2026-11-24): table reader, grading files and upload batches
  (migration 157, additive).
  - Shared module `table_grid`: `read_table(filename, data, *,
    max_rows)` reads an XLSX (every worksheet), CSV or TSV upload into a
    `TableFile` (`format`, `sheets` of `Sheet(name, rows)`,
    `skipped_sheets` of `SkippedSheet(name, code)`); a `Row` is
    `(number, cells)` with the 1-based row number a person sees and the
    non-blank cells by 0-based column. `TableReadError.code` is one of
    `table_grid.ERROR_CODES`. Also `table_format`, `read_delimited`,
    `read_xlsx_sheets`, `decode_text`, `sniff_delimiter`,
    `column_letter`, `column_index`, `cell_ref`. Shared module
    `ooxml`: the size-guarded zip member reader (`read_member`,
    `MemberTooLarge`, `MAX_MEMBER_BYTES`) and namespace-agnostic element
    helpers. The grading sheet importer reads through both, with unchanged
    results (a CSV sheet is now capped at the same 2000 rows as an XLSX
    one); its `too_many_rows` message now states the limit for every
    format.
  - `submission_files.purpose` (`project_models.SUBMISSION_FILE_PURPOSES`:
    `submission`, the default and every existing row, or `grading`, a
    file a grader returned with a grading) and
    `submission_files.task_evaluation_id` (the grading's row, SET NULL).
    A reader of a person's handed-in files filters on `purpose =
    "submission"`.
  - Table and model `upload_batches` (`project_models.UploadBatch`,
    `UPLOAD_BATCH_STATUSES`): one committed staff bulk upload with its
    `kind`, project, optional task, uploader, stored source file,
    `options`, per-row `report`, row counts and `status` `committed`
    or `undone`.
  - Shared module `stored_files` (`task_file_keys`,
    `task_file_keys_async`, `project_file_keys`, `user_file_keys`,
    `delete_stored_files`): a project purge, the task bulk delete and an
    account delete now remove the stored objects of the submission files,
    transcribed pages, parked uploads and upload batch sources whose rows
    they delete (the objects used to stay in object storage). The purge
    result counts them as `stored_files`.

2.83 (2026-11-24): peer review grant (migration 158, additive).
  - `projects.peer_review_enabled` (Boolean, default false): the
    project's participants may grade each other's submissions next to the
    staff graders. `ProjectResponse.peer_review_enabled`; `PATCH
    /projects/{id}` changes it only for an effective project role of
    ORG_ADMIN (creator, org or group admin through an attachment,
    superadmin), else 403 `{"code": "peer_review_admin_only"}`; an echo
    of the stored value or an explicit null is no change. Exported and
    imported with the project settings.
  - `services.peer_review`: `review_role(db, user, project)` /
    `review_role_async` answer `"staff"` (effective role CONTRIBUTOR or
    above with the full tier), `"peer"` (switch on, project not archived,
    the user an ANNOTATOR, participants included, with a write tier, never
    a service account) or None; `decide_review_role` is the pure decider.
    `peer_candidate_ids(db, project, user_ids=None)` /
    `peer_candidate_ids_async` list the peers of a project in one go
    (attachment ANNOTATOR members when the project is open to them,
    consented share members, active entitlements, on a public project
    everyone who handed in; never staff, superadmins, service accounts or
    deactivated accounts; empty while the switch is off or the project is
    archived). `REVIEW_ROLE_STAFF` / `REVIEW_ROLE_PEER`.
    `ProjectResponse.viewer_review_role` carries the caller's role on
    single-project responses; the "Korrektur" quick action shows for a
    peer (participants included) as for staff.
  - `human_graded_metrics` (/shared, re-exported by
    `services.evaluation.human_eval_runs`): `HUMAN_GRADED_METRICS`
    gains `PEER_REVIEW_METRIC = "korrektur_peer"` (partial unique index
    `uq_human_eval_run_per_project_metric_peer`, migration 158), listed
    in `FEEDBACK_ONLY_HUMAN_METRICS`: its rows are feedback, never a
    score (`value: null`, `details.feedback_only`). Helpers
    `is_feedback_only_human_metric`, `is_feedback_only_run`,
    `run_metric`, `sql_scored_run(run)` and `scored_run_sql(alias)`.
    The run list (`/evaluations/run/results/project/{id}`, also by id),
    the project result grid, the evaluated models and the report's
    evaluation count leave the peer run out; `current_scores` ranks a
    feedback-only human row below every other row of its cell
    (`row_is_feedback_only`, `sql_is_feedback_only`), so a newer peer
    grading never hides a staff grade.
  - Notification type `peer_feedback_received` (migration 158):
    `notify_evaluation_received(source="peer")`, a fellow participant
    graded the recipient's submission; default channels in-app and email
    on, its own row in the notification settings (also in the student
    shell), both channels honour the stored preference, the email reuses
    `evaluation_received.html` and the grading link.
  - The project merge import knows every human-graded singleton run, not
    only the Falllösung one: a copy's run of a method the project already
    has is skipped as present instead of failing on the method's unique
    index.

2.84 (2026-11-25): outdated gradings and re-grade runs (no migration,
  additive).
  - Shared module `grading_basis`: a grading is outdated when the current
    row of its cell (`current_scores`; a grader's own row for a human
    method) records a sheet (`details.rubric_id`) other than the one its
    task is graded along now, or a `details.scheme_fingerprint` other than
    the config's `scheme_fingerprint(config)` (`outdated_reason`,
    reasons `sheet` and `scheme`). The fingerprint hashes the
    `metric_parameters` keys of a method's grading scheme
    (`JUDGE_SCHEME_KEYS` for every `llm_judge_*` metric). An extension
    package declares the scheme of its own metric with
    `register_grading_basis(metric, *, scheme_keys, legacy_keys=(),
    legacy_outdated=None)` at import time in the api and the workers
    process (owner-tracked, GATED: while the package is off the metric is
    not tracked); `legacy_outdated(stored, config)` answers for rows
    written before fingerprints, from the row's details under
    `legacy_keys`. `stamp_grading_basis(metrics, config, *,
    regrade=False)` stamps a row (an overlay's own human writer calls it);
    `metric_details`, `grading_basis_by_config`,
    `outdated_gradings_summary`. The details of a flat row live in its
    `<metric>_details` sibling.
  - The worker stamps the fingerprint on every row of a bulk cell and of an
    immediate grading. `task_rubric_resolution.resolve_grading_rubric_ids`
    is the bulk twin of `resolve_grading_rubric`.
  - Re-grade runs: `POST /evaluations/run` takes `outdated_only` (422
    with `force_rerun`) and the run carries `eval_metadata.outdated_only`
    and `regrade`; `evaluation_planning.plan_evaluation(...,
    outdated_only=True)` plans exactly the outdated cells and
    `EvaluationPlan.configs_for_cell` the configs each cell runs; resume
    and retry keep the scope. The cell tasks take `regrade` and write each
    row of a submitted answer as a draft, `details.review = {"status":
    "draft", "reason": "regrade"}` (`grading_basis.regrade_review`),
    whatever the method. `POST /cost-estimate` takes `outdated_only`
    (evaluation mode) and prices the same plan.
  - `GET /evaluations/projects/{id}/outdated-gradings` (edit rights): per
    tracked config the current and the outdated gradings with their reasons.
  - `metric_filters.details_await_release` / `blob_awaits_release` /
    `metric_awaits_release`: a review that is not released (any method)
    or a feedback-only result without one. `row_awaits_release` reads
    them (also in a flat `<metric>_details` sibling), the batch grading
    notice counts such a row only when the judge released it, and the
    attempt scores of the dashboards and shares skip it.

2.85 (2026-11-25): the original of an annotation reviewed in place
  (migration 159, additive).
  - `annotations.original_result` (JSONB, nullable): the author's
    `result` as it stood before a review replaced it in place. Null while
    `result` is still the author's own answer; the writer sets it once, on
    the first in-place change, so it keeps the original across later fixes.
    `AnnotationResponse.original_result`; exported and imported with the
    review trail (`serialize_annotation` and both import paths).
2.86 (2026-11-25): shared frontend pieces for the pages under a project and
  for review surfaces (no migration, additive; frontend only).
  - `@/components/projects/ProjectBreadcrumb` (`ProjectBreadcrumb`,
    `ProjectBreadcrumbItem`): dashboard, projects, the project by its
    title (only when the store holds this very project, else its id while
    the project is read; `projectTitle` when the page knows it), then the
    page's crumbs. The platform's project, data, my-tasks, task metadata
    and report editor pages use it.
  - `@/components/projects/ProjectPageHeader`: that breadcrumb, the `h1`
    in the app's standard style, `description`, `badge`, `actions` and
    `children` under the description.
  - `@/components/shared/ItemStepper`: previous / next icon buttons with
    accessible names (`labels` override them), an "x of y" counter
    (`shared.itemStepper.*`), disabled at the ends or while `disabled`,
    `variant="compact"` with bare chevrons, `children` in place of the
    counter, `testId` prefix for `-previous` / `-position` / `-next`.
  - `@/components/shared/Tabs`: the WAI-ARIA tabs pattern (`tablist`,
    `tab` with `aria-selected`, `tabpanel` labelled by its tab; arrow
    keys, Home and End move between the tabs and select). `TabsList`
    passes other div props such as `aria-label` through.
  - `@/components/shared/Badge`: variant `info`.
  - `@/lib/utils/color`: `getContrastColor(color)`, black or white text
    for a background in any CSS colour (hex read directly; names,
    `rgb()`, `hsl()` through the browser; alpha ignored), white for
    anything that is not a colour.
  - `projectStore.fetchProject(projectId, options?: { shared?: boolean })`:
    with `shared: true` (plain page and breadcrumb reads) it joins the
    project's request in flight; any other call reads anew, so a refresh
    after a write never gets data read before it. The response of a
    request that a newer one has replaced does not touch the store.
2.87 (2026-11-25): `DynamicAnnotationInterface` prop `hostOwnsSubmit`
  (no migration, additive; frontend only). A host that submits through its
  own controls, such as a review page, passes it: the fields show no submit
  button of their own, Ctrl/Cmd+Enter does not submit, the shortcut tip is
  not shown and the action bar is left out when nothing would be in it.
  Hosts without it keep the earlier behaviour, including Ctrl/Cmd+Enter
  with `showSubmitButton={false}`.
2.88 (2026-11-25): one actions menu for selected table rows and a grading
  section slot in the evaluation card (no migration, additive; frontend
  and API).
  - `@/components/shared/SelectionActions`: `SelectionActions` (also
    exported from `@/components/shared`) with the types `SelectionAction`
    and `SelectionActionsProps`. The "Actions" button with the number of
    selected rows and a menu of actions passed as data (`id`, `label`,
    optional `icon`, `onSelect`, `danger`, `disabled`,
    `separatorBefore`, `testId`), with an optional `selectedLabel`
    header, `label`, `disabled` and `testId` prefix (`-button`,
    `-menu`). The project data table, the projects list and the global
    data tab render their actions through it.
  - Slot `project-evaluation-grading-section`: a section of its own inside
    the project page's evaluation card, after the methods, for editors only,
    with props `{ project, projectId, onRefresh }`. It saves itself and is
    not part of the card's auto-save; rendering nothing leaves no gap.
    Calling `onRefresh` after a save also re-reads the evaluation configs
    into the card, and the card sends `evaluation_configs_base` with its
    list writes, so its next save keeps the section's
    `metric_parameters` keys in any order of the two writes.
2.89 (2026-11-25): grouped project page settings, one auto-save and
  confirmations for risky setting changes (no migration, additive; frontend
  only).
  - `@/components/projects/SettingsGroup`: `SettingsGroup` (titled group
    with optional `description`; groups after the first get a hairline,
    a group whose body renders nothing is hidden), `SettingsGroupStack`,
    `SettingRow` (label and `help` left, `control` right, dependent
    settings as indented `children`) and `SettingField` (full-width
    control under its label), so settings an extension contributes look and
    group like the platform's own.
  - `@/components/shared/settingRisk`: `registerSettingRisk(key,
    definition)` with `SettingRiskDefinition` (`label`,
    `consequence`, optional `isRisky`) and `SettingRiskContext`
    (`project`, `runningExam`, `submittedCount`);
    `settingChanges(from, to)` and `riskyChanges(changes, ctx)` with
    `SettingChange`; `useGatedSettingChange()`, which applies a change
    at once or after the confirmation dialog the project page's
    `SettingRiskProvider` shows (cancel keeps the old value, or runs
    `onCancel`). Without a provider every change applies directly.
  - `@/components/shared/AutoSave`: `useAutoSave({ value, save, onUndo,
    riskChanges?, isValid?, savedValue?, saveOn?, delayMs?, enabled? })`
    returning `AutoSaveState` (`dirty`, `saving`, `invalid`,
    `commit`), for a section that saves itself the way the project page's
    cards do: a moment after the last change or on `commit()`
    (`saveOn: 'commit'`), never an invalid value, one "Gespeichert" toast
    with "Rückgängig" per saved batch (`save` must not toast success),
    undo of risky changes confirmed first. `AUTOSAVE_DELAY_MS` is the
    standard delay.
  - Slot `project-settings-annotation-work`: further settings of the
    "Bearbeitung" group of the annotation workflow settings, rendered inside
    that group, with props `{ settings, onSettingsChange, editing }` like
    `project-settings-interface-extra`; changes go through the card's own
    auto-save. Rendering nothing leaves no gap.
2.90 (2026-11-27): refusing official catalog models that are no longer
  active (no migration, additive; API and workers).
  - `model_availability`: `InactiveModelError` (raised for a job that
    names an official model switched off in the catalog; `model_ids`
    holds the sorted ids), `inactive_models_message(model_ids)` (the
    user-facing refusal naming the models and what to do),
    `inactive_official_model_ids(db, model_ids)` for a sync session and
    `inactive_official_model_ids_async(db, model_ids)` for an async one
    (of the given ids, the official rows with `is_active` false, sorted
    and without duplicates). The extended grading router and workers refuse
    a saved config that still names a retired model through them.
2.91 (2026-11-27): project questionnaires for three moments (migration
  165, additive).
  - Tables `project_questionnaires` (one per project and `trigger`:
    `before_task`, `after_submit`, `korrektur`),
    `project_questionnaire_versions` and `questionnaire_responses` (all
    answers; `user_id` is who answered, the grader for `korrektur`;
    `task_evaluation_id` links a Korrektur answer to its grade row).
    Models `ProjectQuestionnaire`, `ProjectQuestionnaireVersion`,
    `QuestionnaireResponse`; vocabulary in `shared/questionnaires`.
    `post_annotation_responses` is frozen (no longer written) and
    `projects.questionnaire_enabled` / `questionnaire_config` mirror the
    after_submit questionnaire for one release.
  - Routes `/api/projects/{id}/questionnaires` (settings),
    `.../questionnaires/{trigger}/status` and `.../responses` (answer or
    skip; a Korrektur answer only from the grade row's `created_by`), and
    `/questionnaire-responses` plus `/questionnaire-responses/export.csv`.
  - `services.questionnaire_service.before_task_questionnaire_pending(db,
    project_id, user_id, task_id)` (sync session): true while the
    before-task questionnaire is still owed, so a timer route can refuse to
    start the clock (it never counts toward the time limit).
  - Frontend `@/components/questionnaires`: `QuestionnairePrompt`
    (`trigger` `after_submit` with `subject={{ annotation_id }}` once a
    submission is final, or `korrektur` with
    `subject={{ task_evaluation_id }}` once a Korrektur is saved; shows no
    task data), `QuestionnaireDialog`, `QuestionnaireForm`; API client
    `@/lib/api/questionnaires` (an answer sends the `version` it
    rendered; a version replaced meanwhile is refused with 409
    `questionnaire_version_changed` and the client reloads the current
    one).
  - Before-task contract for an overlay's own task views (the exam attempt
    and its Safe Exam Browser variant): render
    `<BeforeTaskQuestionnaireGate projectId taskId known? disabled?
    actions?>` around the task view INCLUDING its timer component. It
    mounts its children only once the before-task questionnaire is
    answered, skipped (when optional) or not due, and shows a spinner while
    it checks, so the questionnaire never counts toward the time. A host
    that needs a callback instead uses `useBeforeTaskQuestionnaire(projectId,
    taskId, {known, disabled})`, whose `phase` is `'checking'` |
    `'due'` | `'done'` (`BeforeTaskQuestionnaireScreen` shows it while
    `due`), and must mount the timer (`start-timer`) only when `phase
    === 'done'`. Read-only views pass `disabled`. On the server,
    `before_task_questionnaire_pending` (above) lets the timer route
    refuse a start while the questionnaire is owed.
2.92 (2026-11-27): the review history of gradings and the held grading on
  submit (migration 166, additive; API and workers). Existing configs and
  projects behave as before.
  - Table `grading_review_events` (model `models.GradingReviewEvent`):
    the append-only review history of a grading (a `task_evaluations`
    row, AI or human), like `task_rubric_review_events` for the sheets.
    Columns: `id` (the writer's uuid4), `project_id`, `task_id`
    (CASCADE), `task_evaluation_id` and `annotation_id` (the grading
    and the submission it grades, SET NULL), `evaluation_config_id`,
    `metric` (whose review it is), `actor_id` (SET NULL), `event`
    (String 24, NOT NULL), `created_at`, `review_before` and
    `review_after` (snapshots of the row's review state around the
    event), `diff`, `app_version` (`app_version.app_version()`) and
    `context`. The vocabulary of `event` and the JSON shapes are the
    overlay's; the platform only stores and exports them. A trigger refuses
    every UPDATE except the three SET NULL actions; DELETE stays allowed.
    The overlay writes one entry per review step in the transaction that
    changes the row. Migration 166 backfilled the history from the review
    JSON of the rows (`details.review`) with what it records exactly,
    marked `context.backfill`: `released` at `released_at`
    (`context.released_by` `judge` / `teacher`; the teacher as actor
    only when the release call also stamped `checked_by` or
    `reviewed_by`), `checked` at `checked_at` by `checked_by` when
    it was a call of its own, `updated` at `updated_at` by
    `reviewed_by` when the last call was neither; the latest entry of a
    review carries it as `review_after`. Full project exports (JSON and
    NDJSON) carry the history (`grading_review_events`, only when the
    project has one); imports point it at the imported rows, merge imports
    leave it out.
  - The held AI grading, judge-agnostic: a config whose
    `metric_parameters` set `auto_release` to exactly `False` holds
    the AI grading of a submission for a teacher, on submit and in batch
    runs. The worker stores each of its rows of a submitted answer that
    did not fail as a draft,
    `details.review = {"status": "draft", "reason": "held"}`
    (`grading_basis.held_review`, `HELD_REASON`; in the flat
    `<metric>_details` sibling for a flat row). The platform writers
    (deterministic metrics, `llm_judge_*`) store it in the commit that
    writes the row; for an overlay writer (`llm_judge_falloesung`, the
    inline judges) the config job stores it right after the writer
    returns, in the job's own session, before the run completes. The run's
    completion stamps every row once more, and a run that fails stores it
    on the rows it already committed before it is marked failed. A batch
    run (`run_evaluation`, also "missing only") stamps its row dicts
    through `grading_basis.stamp_rows` before the cell writes them, so
    its first grading of an answer is held the same way and the batch
    notice announces nothing for it; a batch run over an answer with an
    earlier released grading adds a held draft that readers skip, so the
    student keeps reading the released one until a teacher releases the
    new one. Rows of a model generation are never held. So
    `metric_filters.row_awaits_release` and `metric_awaits_release`
    keep it from every attempt score and notice until the overlay releases
    it. The row keeps the judge's
    `value`, so "missing only" planning and the submit sweep count it as
    graded; an overlay writer that stores a held row without a value marks
    it `details.feedback_only` as today. A row whose writer stored a
    review itself keeps it (the feedback judge, which holds unless
    `auto_release: true`, is unchanged). A config without the key, or with
    `auto_release: true`, releases exactly as before; re-grade drafts
    (`reason: "regrade"`) are unchanged and take the place of the held
    draft in a re-grade run. An overlay writer that
    stores the held draft in its own commit closes the short window before
    the config job's stamp; `grading_basis.holds_first_grading(config)`
    tells it whose config holds. `grading_basis.stamp_grading_basis(metrics, config, *, regrade=False,
    on_submit=False)` applies the rule for an overlay's own writer;
    `AUTO_RELEASE_KEY` names the key. The key is not part of a config's
    grading scheme (`scheme_fingerprint`): switching it outdates nothing.
2.93 (2026-11-27): the before-task questionnaire fails closed, and the
  timer can hand a refused start back to the page.
  - `useBeforeTaskQuestionnaire` and `BeforeTaskQuestionnaireGate` take
    `known: 'unknown'` when the host could not load the questionnaire
    list (the server is then asked per task), and the hook's `phase` may
    be `'error'` when that check fails too: show
    `BeforeTaskQuestionnaireError` (new export) with the hook's `retry`,
    never the task or its timer. The gate does this itself.
  - The hook's `recheck` asks the server again whatever the list said.
    The labeling page passes it to the `TimerIntegration` slot as
    `onBeforeTaskQuestionnairePending`; a timer whose `start-timer` is
    refused with 409 `before_task_questionnaire_pending` calls it, and
    the page shows the questionnaire instead of the task.
  - `DynamicAnnotationInterface`: the window-level Ctrl/Cmd+Enter submit
    is inert while `readOnly` (its shortcut tip is hidden then), and both
    Ctrl/Cmd+Enter and Ctrl/Cmd+Escape ignore keys that come from another
    annotation interface (a questionnaire's form) or from a dialog that is
    not part of the editor, and keys pressed while such a modal dialog is
    open.
2.94 (2026-11-27): a metric editor in the evaluation-method dialog can
  change more than its own parameters.
  - `MetricEditorProps.onDraftChange({metric, metric_parameters,
    display_name?})` replaces the edited draft's metric and parameters, so
    the dialog renders the new metric's editor; a draft without
    `display_name` keeps the method's current name.
  - `MetricEditorProps.onSaveTransform(transform | null)` registers a
    change to the whole method list that the dialog's save applies after it
    writes the edited method. The dialog drops it when it closes, opens
    another method, or the user picks another metric on the metric step (an
    `onDraftChange` swap keeps it). Both props are optional, and editors
    that ignore them are unaffected.
2.95 (2026-11-30): a project-page slot the compliance overlay owns.
  - `ProjectAssessmentPanel` (`COMPLIANCE_SLOTS.projectAssessmentPanel`
    in `components/compliance/ComplianceSlot`), props `{project}`: the
    project page renders it in its sidebar through `ComplianceInlineSlot`
    (`useComplianceSlot`), for project members who are not participants
    and not on a deleted project. Every other project-page slot belongs to
    the extended overlay and a slot resolves to one active owner, so the
    compliance overlay gets its own slot and shows next to extended's
    panels in a build with both. The slot is optional: it renders nothing
    while the compliance overlay is off for the viewer or registers no
    component, so editions without compliance are unaffected.
2.96 (2026-11-30): a compliance attestation records who attested
  (migration 168).
  - `compliance_assessments.attested_by` (FK `users.id`) and
    `attested_by_key_id` (FK `api_keys.id`), both nullable and ON DELETE
    SET NULL, like `created_by` / `created_by_key_id`
    (`models.ComplianceAssessment`). Attestations before 168 keep NULL.
  - `compliance_records.transition_assessment(assessment, to_status, *,
    now=None, actor_id=None, actor_key_id=None)`: the move to `attested`
    stamps `attested_by = actor_id` and `attested_by_key_id =
    actor_key_id` together with `attested_at`; other moves ignore the
    actor. Passing no actor stores NULL, as before. Who may attest stays
    the overlay's rule.
  - `assessment_dict` (every assessment the `/api/compliance` routes
    return) carries `attested_by` and `attested_by_key_id`. The routes
    never write them: the create and update bodies refuse both (422).
2.97 (2026-11-30): the people of the grading review history live only in
  columns (migration 169; API and workers).
  - `grading_review_events` gets four nullable person columns, each a
    `users` foreign key with `ON DELETE SET NULL`:
    `reviewed_by_before`, `checked_by_before`, `reviewed_by_after` and
    `checked_by_after`, the `reviewed_by` and `checked_by` of the
    review snapshots `review_before` / `review_after`. The JSON columns
    (`review_before`, `review_after`, `context`, `diff`) no longer
    hold user ids: a CHECK (`ck_grading_review_events_no_people_in_json`)
    refuses `reviewed_by` and `checked_by` keys in them, and entries of
    `diff["changes"]` whose `field` is `reviewed_by` or
    `checked_by`. Deleting an account empties every column that named
    the person.
  - Writers: set the person columns and leave those keys out of the
    snapshots and those entries out of `diff["changes"]`. A writer that
    still hands them in keeps working unchanged: the model moves them to
    their columns on insert (`models.split_review_people` and
    `models.split_diff_people`; a `diff` change's `before` and
    `after` go to the `_before` and `_after` columns), the snapshots
    before the `diff`, and a column the writer set itself wins; an id
    that is no longer a user fills no column and is stripped all the same. Readers
    that want who a snapshot names read the columns
    (`models.GRADING_REVIEW_PERSON_FIELDS`). Put no other user id into
    `context` or `diff`; `actor_id` stays who made the step.
  - The append-only trigger keeps one exception, now listed in
    `models.GRADING_REVIEW_EVENT_NULLABLE_LINKS`: an UPDATE may only set
    `task_evaluation_id`, `annotation_id`, `actor_id` and the four
    person columns to NULL (their `ON DELETE SET NULL` actions).
  - Migration 169 moved the people already stored in the JSON (the
    backfill of migration 166 and the overlay's entries, `diff` included)
    to the columns and stripped them from the JSON; an id that is no longer
    a user stays NULL.
  - Full project exports carry the person columns as source ids (and the
    users they name); imports map them like `actor_id`, and move the
    people an export from before 2.97 still has in the JSON to the columns
    the same way.
2.99 (2026-11-30): the platform no longer routes the extended overlay's
  `tasks.*` Celery task names.
  - `celery_queues.TASK_QUEUES` lists only platform tasks, and
    `celery_queues.EXTENDED_TASK_NAMES` is gone. Every extension package
    routes each Celery task its `workers.register_tasks(app)` registers
    through its own `get_task_queues()`. The worker checks this at startup:
    a registered task the package does not route refuses the start of a
    required package and logs an error for an optional one, and
    `celery_queues.queue_for` logs an error when such a task falls back to
    the default queue.
  - The worker rebuilds `task_annotations` after the registry has loaded
    (`worker_celery.apply_task_annotations`). A task routed through
    `get_task_queues()` keeps the soft and hard time limits its package set
    on it; a task that sets none gets its queue's limits like a platform task.
  - The organization seed script moved to the extension package
    (`benger_extended.maintenance`).
2.100 (2026-11-30): one release mode per project and one rule for the
  current grading (migration 170).
  - `projects.grading_release_mode` (`immediate` | `review` | NULL),
    on `ProjectCreate`/`ProjectUpdate`/`ProjectResponse` with the read
    only `effective_grading_release_mode`. In a `review` project every
    automatic grading of a submitted answer waits for a teacher, first
    gradings (`reason: "held"`) and re-gradings (`reason: "regrade"`)
    alike; in an `immediate` one none does and a re-grade replaces the
    visible grading at once. NULL follows the configs. Migration 170
    backfilled every project with automatic configs.
  - `grading_basis`: `RELEASE_IMMEDIATE`, `RELEASE_REVIEW`,
    `RELEASE_MODES`, `HOLD_BY_DEFAULT_METRICS` (`llm_judge_feedback`
    holds unless `auto_release` is exactly `True`),
    `release_mode_from_configs(evaluation_config)`,
    `project_release_mode(project, fallback_configs=None)` and
    `apply_release_mode(configs, mode)`. The worker applies the project's
    mode to every config it hands on (batch `run_evaluation` and the
    on-submit `run_single_sample_evaluation`), so
    `holds_first_grading(config)` answers for the project. Changed:
    `stamp_grading_basis(..., regrade=True)` writes the re-grade draft only
    when the config holds (before: always).
  - `current_scores`: a row that waits for its release is never current.
    `pick_cells` returns `CellPick(current, draft)` per cell (the draft:
    the best waiting row not overtaken by a newer current row with a
    result), `pick_current` reads it; `row_review_status`, `row_awaits_release`
    and `row_has_result` read a row's state from its full metrics or from
    the mirror columns. SQL: `sql_review_status`, `sql_has_result`,
    `sql_awaits_release`; `sql_current_rank_order` takes the keyword
    arguments `review_col` and `has_result_col` (required), and a
    caller keeps its window's first row only when it does not await
    release.
  - `task_evaluation_metric_keys.review_status` and `has_result`, kept by
    the trigger with the new SQL functions `task_evaluation_review_status`
    and `task_evaluation_has_result` (twins of
    `metric_filters.row_review_status` and `current_scores.row_has_score`).
    A reader of the mirror's lite metrics selects both.
  - `metric_filters.row_review_status`, `details_review_status`,
    `review_status_awaits_release`, `REVIEW_RELEASED`.
  - Readers: the results grids add `drafts` per task (`{value,
    review_status, created_at, task_evaluation_id}` per column), the cell
    modal `review_status` and `is_waiting_draft` per row, the export
    `review_status` and `is_waiting_draft` per task evaluation, and the
    per-submission CSV `(Entwurf)` columns.
  - Frontend: `GradingReleaseModeChoice` in the project's evaluation
    settings and the creation wizard's settings step; the wizard's
    `ProjectSettings.grading_release_mode` follows the chosen evaluation
    configs (`release_mode_from_configs`) until the user chooses one, and
    can be preset per kind through `registerWizardKindPreset` (e.g. exams:
    `review`). New optional slot `EvaluationControlModalNotice` (props
    `{ projectId: string }`), rendered in the evaluation control modal
    above its start button; nothing renders without a registration.
  - `evaluation_methods.teacher_drafts`: the waiting drafts a teacher
    view shows (the official config's, or a draft that would stand in for
    it), used by the grids, the cell modal and the per-submission CSV.
2.101 (2026-12-01): a plain batch run never replaces a student's grade, and
  an immediate project's re-grade is released at write time.
  - `task_evaluations.grading_origin` (migration 171, `VARCHAR(16)`,
    NULL): `submit` | `regrade` | `batch` | `gap_fill` on the rows of
    a submitted answer (`grading_basis.ORIGIN_SUBMIT` / `ORIGIN_REGRADE`
    / `ORIGIN_BATCH` / `ORIGIN_GAP_FILL`, `ORIGINS`). The worker writes
    it: `stamp_rows` (`regrade` in a re-grade run, else `batch`), the
    on-submit final pass (`submit`) and a plain batch run's finalize,
    which turns the `batch` rows that filled a gap into `gap_fill`. A
    `gap_fill` row ranks like any grading (it is not `gap_fill_only`). NULL for a model generation's row, a human grading,
    an overlay writer's own row and every row written before 2.101; such a
    row ranks as before. Exports carry it (`serialize_task_evaluation`),
    imports keep a known value.
  - `current_scores`: a `batch` row no teacher released
    (`gap_fill_only(origin, metrics)`, `row_gap_fill_only(row)`,
    `released_by_teacher(metrics)`) ranks below every other row of its
    cell that carries a result as well, however new: it is the current
    grading only where no on-submit, re-grade, legacy or human row of the
    cell has a result (a gap the batch run filled; a failed grading on
    submit is no grade). Among such batch rows the oldest with a result
    comes first (`created_at` ascending, then id ascending), so the first
    batch row that filled a gap stays the grade until a re-grade or a
    teacher's release; a later batch or research run never replaces it.
    Such a batch row that waits for its release (a held batch row of a
    review project, a batch row whose release was taken back) is never the
    waiting draft of its cell: teacher views label it a batch result until
    a teacher releases it. A batch row a teacher released ranks like any
    other row. Model generations are unaffected. The rank tuple gains that
    key after `has_result`; `is_batch_result(row, current_ids,
    draft_ids)` tells a plain batch row that is neither current nor the
    waiting draft. SQL: `sql_gap_fill_only(metrics_col, origin_col)`, and
    `sql_current_rank_order` takes the new required keyword
    `gap_fill_col` (the mirror's `gap_fill_only`, or
    `sql_gap_fill_only` of the full row). A Python reader that selects
    columns must select `grading_origin` with full metrics, or the
    mirror's `gap_fill_only` (and `grading_origin` for
    `is_batch_result`) with lite metrics; ORM rows carry it already.
  - `task_evaluation_metric_keys.grading_origin` and `gap_fill_only`
    (`BOOLEAN NOT NULL DEFAULT false`), kept by the trigger with the new SQL
    function `task_evaluation_gap_fill_only(varchar, jsonb)`; the row
    trigger also fires on an update of `grading_origin`.
  - `grading_basis.stamp_grading_basis(..., regrade=True)` with an
    automatic config that does not hold (an `immediate` project) writes
    `details.review = {"status": "released", "released_by": "judge",
    "reason": "regrade"}` (`regrade_release_review`) on a result that did
    not fail, replacing a review its writer stored or adding one where it
    stored none (before: no review key, so a feedback-only re-grade stayed a
    draft). New keyword `batch=True` (`stamp_rows` passes it for a plain
    batch run's answer rows): in an immediate project such a row gets
    `{"status": "released", "released_by": "judge", "reason": "batch"}`
    (`batch_release_review`, `BATCH_REASON`) when its writer stored no
    review; whether it becomes the grade is `current_scores`' choice. When
    the run finalizes, every answer row of it that it does not mark
    `gap_fill` loses that review again
    (`grading_basis.withdraw_batch_release`,
    `tasks._settle_batch_rows`; also for a cancelled run
    and a finalize that crashed), so only a gap-filling batch row stays
    released. In a review project it stays a held draft.
    `REVIEW_RELEASED` is exported.
  - The batch grading notice (`tasks._notify_batch_grading_received`):
    a re-grade run and a grading on submit count rows by the released-row
    rule as before; a plain batch run tells only the annotators whose
    gap it filled (`_gap_fill_recipient_rows`: its rows marked
    `gap_fill`). The finalize decides that once
    (`tasks._settle_batch_rows` with
    `evaluation_methods.gap_filling_row_ids(db, project, rows, run_ids,
    method_answer)`) and every reader uses the stored marker, none re-runs
    the tier or method selection. Per answer and method group the run's
    oldest plain batch row fills a gap when it has a result, does not wait
    for a teacher, its config is an enabled config of the project the tier
    selection keeps for the answer's author (any metric, also one the
    grading on submit never runs, such as a semantic metric) and the
    official config of its method
    group for that author (never research data), and no other row of the
    answer's method group has a result. A batch run over graded answers,
    another tier's config or a research config tells nobody. The API stores
    the `evaluation_method_selection` answer at dispatch as
    `eval_metadata.method_answer` for the worker.
  - Readers: the cell modal and the export add `grading_origin` and
    `is_batch_result` per row; the frontend labels such a row
    "Batch-Ergebnis" (`batch-result-badge`) instead of history. The
    student views (`/api/dashboard/stats` `released_results`,
    `/api/student/score-history`) read the student's grade through
    `current_scores` (`routers.projects.helpers.student_visible_rows`)
    among the rows of the grading on submit, the human Korrektur, a
    re-grade, a `gap_fill` row and a batch row a teacher released: a
    released re-grade replaces the grade shown; an unmarked batch row
    (over a graded answer, of another tier or of a research config) and a
    waiting draft are not shown. Teacher views keep labelling such a
    non-current or research batch row "Batch-Ergebnis".
  - An extension may leave release to the platform in its bulk lane: it
    cannot tell a plain batch run from a re-grade, the platform stamps
    both. An extension reader of the student's grade that bypasses
    `current_scores` (for example an LMS grade sync that reads only
    on-submit runs) must follow the same rule to agree with the platform:
    a released re-grade and a gap-filling batch row are the student's
    grade.
2.102 (2026-12-01): judge token floors.
  - `model_defaults.FALLOESUNG_JUDGE_MAX_TOKENS` (8000) and
    `FEEDBACK_JUDGE_MAX_TOKENS` (16000), the output budgets of the
    Falllösung judge and the feedback call. `METRIC_MAX_TOKENS_FLOOR` gains
    `llm_judge_falloesung` and `llm_judge_feedback`, so a default-tier
    `max_tokens` of those metrics is lifted like the rubric judge's, in the
    bulk lane and in the immediate lane: the immediate dispatch hands the
    Falllösung and inline-judge helpers `metric_parameters` whose
    `max_tokens` is the resolved, floored value the judge run records.
2.103 (2026-12-01): a review project's later run gives grades the teacher
  can release, and the platform values a row it releases itself.
  - `evaluation_methods.gap_filling_row_ids`: a row held as the
    platform's draft (`grading_basis.held_for_teacher`: every waiting
    result carries `held_review()`, read from the full metrics, also for a
    mirror row) is no longer disqualified, whatever the project's mode is
    at finalize, so in a review project a plain batch run's finalize
    (`tasks._settle_batch_rows`) marks the gap-filling row `gap_fill`
    too, with the same tier, official-config, oldest-row and
    no-other-result checks. Such a row stays a held draft, is not
    `gap_fill_only` and so is its cell's waiting draft
    (`current_scores.pick_cells`): the teacher's release views list it and
    the release makes it the student's grade. Every other held batch row
    (over a graded answer, of another tier, of a research config) stays a
    batch result nobody is offered to release. Before, no held batch row was
    ever marked, so a review project's later run gave no student a grade.
  - The batch grading notice (`tasks._gap_fill_recipient_rows`) skips a
    `gap_fill` row that waits for a teacher
    (`current_scores.sql_awaits_release` over the mirror): its release
    announces it.
  - `grading_basis.register_release_value(metric, fn)` (and
    `unregister_release_value(metric)`, type `ReleaseValue`):
    `fn(metrics) -> float | None` over the row's whole metrics after the
    release is stamped. When the platform releases a row itself
    (`stamp_grading_basis` writing `regrade_release_review` or
    `batch_release_review`) and `fn` answers a number, it stores it as
    the metric blob's `value` and marks the release review
    `grading_basis.RELEASE_VALUE_KEY: True`; `withdraw_batch_release`
    (a plain batch row that filled no gap) removes the review with its
    mark and sets a marked blob's `value` back to None, whether or not
    `fn` is still registered or its package on. Only the `{value,
    method, details}` shape is valued; a function that raises or answers
    no number leaves `value` as it was, and its withdraw keeps it; owner-tracked and gated like
    `register_grading_basis`. A teacher's release and an overlay
    writer's own release are the overlay's to value: the platform has no
    teacher release path.
2.104 (2026-12-01): platform cleanup; removes overlay-facing symbols and
  changes three loader defaults.
  - Removed: `Settings.cookie_domain`; `auth_module.require_org_admin` and
    `require_org_contributor`; `extensions.get_extended_routers` (each
    package's `get_routers()` is read directly),
    `extensions.RESERVED_HOOK_KEYS` and its three hook specs (`on_submission_finalized`, `assessment_transition`,
    `external_run_policy`), and the module-level `extensions.importlib`;
    `feature_flags.registry.MASTER_DEFAULT_FALLBACK`;
    `metric_filters.is_unreleased_feedback`. Frontend: `loadExtended` and
    `isExtendedLoaded` (use `loadExtensions`) and the
    `project-evaluation-settings-section` slot, which nothing registered.
  - Hook order is the load order (`BENGER_EXTENSIONS`) in the API as in
    the workers; `benger_extended` no longer runs first.
  - A package's master flag defaults to off when the package declares no
    `DEFAULT_RUNTIME_STATE` (the fallback table that kept
    `benger_extended` on is gone).
  - `extension_registry.worker_attr_gating` raises `KeyError` for a getter
    not listed in `WORKER_ATTR_GATING` (before: `gated`).
  - `extensions.OPTIONAL_HOOK_KEYS` adds `public_api_enabled`: without an
    implementation the platform's `public_api` flag decides.
  - Questionnaire compatibility removed: the legacy
    `POST /{project_id}/tasks/{task_id}/questionnaire-response` route,
    `project_models.PostAnnotationResponse`,
    `questionnaire_service.sync_legacy_after_submit` and
    `serialize_post_annotation_response_row`. `Project.questionnaire_enabled`
    and `questionnaire_config` are no longer mapped or served; migration 173
    drops `post_annotation_responses` and `projects.is_published` and keeps
    the two questionnaire columns for one release (a later revision drops
    them). Imports of old exports still read the legacy fields.
2.105 (2026-12-01): real-name switches for org and group admins
  (migration 174).
  - ``organizations.admins_see_real_names`` and
    ``organization_groups.admins_see_real_names`` (off by default), set
    through ``PUT /organizations/{id}/real-names`` and
    ``PUT /organizations/{id}/groups/{group_id}/real-names``; every change
    is a ``models.OrganizationSettingEvent`` row (``GET
    /organizations/{id}/setting-events`` for org admins and superadmins).
  - ``real_name_access.resolve`` / ``resolve_async`` (viewer, subject ids,
    ``lms_ids`` callable, ``organization_ids`` or ``project_id``) answer
    which subjects a viewer sees by real name because of a switch
    (``RealNameAccess.reveals``). The API wraps it with the LMS hook as
    ``services.member_privacy.real_name_access`` /
    ``real_name_access_sync``; an overlay view that shows a pseudonym calls
    that wrapper (or the shared function with its own ``lms_ids``), except
    while the project's blind policy hides names.
  - ``member_privacy.NameMask.switch_ids`` / ``by_switch`` and
    ``apply_real_name_switches``: project masks apply the switches
    themselves; org lists call it with their org.
  - Responses mark names shown only because of a switch:
    ``real_name_via_admin_setting`` on org, group and project member rows,
    ``/manage/users`` rows, the project annotator list, the shares roster,
    the evaluated-models rows and the run scope's annotators; the results
    grids add ``real_name_columns``. Annotator column ids
    (``annotator:<display>``) do not change; only their labels
    (``model_names``, ``model_export_labels``, statistics ``model_name``)
    do. Frontend: ``RealNameMarker``, ``OrgRealNamesSetting``,
    ``GroupRealNamesSetting`` (``@/components/organization/RealNamesSetting``)
    and ``annotatorLabel`` (``@/lib/utils/displayName``).
2.106 (2026-12-01): public homes for the platform symbols the overlay
  imported from router modules or under private names.
  - `services.project_access` holds the project access rules, moved out
    of `routers.projects.helpers`: membership loading, the accessible
    project lists, `check_project_accessible(_async)`,
    `check_project_write_access(_async)`,
    `can_read_all_task_content(_async)`, the effective roles, the access
    tiers (`TIER_*`, `get_project_access_tier(_async)`), share
    management, the read and write windows, `exam_open_block(_async)` with
    `EXAM_NOT_READY_CODE`, the SEB gate, `get_lti_staff_project_ids
    (_async)`, `get_soft_deletable_project_ids_async` and
    `get_student_read_access(_async)`. `build_select_org_exam_participant`
    and `protected_lti_org_ids(_async)` are the public names of the former
    `_build_select_org_exam_participant` and `_lti_protected_org_ids
    (_async)`. `routers.projects.helpers` re-exports the names the
    overlay imports from it, old private spellings included, until the
    overlay imports them from the new module.
  - `services.annotation_service`: `persist_annotation_submission`
    (moved from `routers.projects.annotations`, still importable there)
    and `queue_report_refresh`.
  - `auth_module.auth_cookies` writes every session cookie:
    `set_session_cookies(response, token_response, request=None, *,
    refresh_max_age=None)`, `clear_session_cookies(response,
    request=None)` and `delete_session_cookie`, all with the one Secure
    rule `cookie_secure(request=None)`: always in production, and on an
    https request (the first `X-Forwarded-Proto` value, else the URL
    scheme: `request_is_https`). `expire_legacy_cookies` takes
    `request` too. `auth_module.session_origin.set_session_origin
    (response, origin, request=None)` sets the session-origin marker;
    `clear_session_origin` takes `request`. The platform's login,
    refresh and logouts use them, so a non-production stack served over
    https now sets Secure session cookies as well.
  - Public names, with the old private spelling kept as an alias:
    `aggregate_summaries.confidence_interval_from_stats`,
    `immediate_eval_dispatch.existing_immediate_run` and
    `graded_run_id`, `tasks.clamp_temperature_to_constraint` and
    `tasks.get_insensitive` (workers), and
    `services.evaluation.config.derive_evaluation_configs_from_selected_methods`
    (moved from `routers.evaluations.config`, whose private alias stays).
  - The overlay's remaining private and `routers.*` imports are listed in
    the api's `tests/contracts/overlay_import_allowlist.json`;
    `tests/unit/test_overlay_surface_policy.py` fails on a pinned import
    of that kind missing from the list and on a listed one the overlay no
    longer imports, so the list only shrinks.
2.107 (2026-12-01): a grading on submit runs every automatic method, and
  lists only what it runs.
  - `metric_filters.is_immediate_eligible` now admits the semantic metrics
    (`HEAVY_METRICS`: bertscore, moverscore, semantic_similarity, factcc,
    qags, coherence); only `korrektur_*` stays out. The on-submit worker
    grades the other methods on the interactive lane and queues the
    semantic ones under the same run for the new task
    `tasks.run_single_sample_heavy_metrics` on the `evaluation` queue
    (the pool with the embedding models). The run stays `running` until
    their rows are in, so a status reader lists them as pending; the
    interactive lane already settles the grading (finalize hook, the
    student's notice) when it graded any method, else the evaluation lane
    does. `run_single_sample_evaluation` returns `status: "running"` and
    `heavy_lane` in that case. The run records the hand-off in
    `eval_metadata["heavy_lane"]` (`settled`, the jobs, and
    `deliveries`, the count of the task's deliveries). The task is
    `acks_late` / `reject_on_worker_lost`: a lost worker hands it back,
    a job whose row is in is not run again, a run no longer in flight is
    left alone, and the run is completed under its row lock
    (`immediate_eval_dispatch.lock_in_flight_run`, `SELECT ... FOR
    UPDATE`), so no delivery completes or settles it twice.
    `start_heavy_lane` counts each delivery before anything is computed; a
    delivery past `HEAVY_LANE_MAX_DELIVERIES` (3) computes nothing, writes
    error rows (`write_heavy_lane_error_rows`, in the same transaction)
    for the semantic metrics without a row, completes the run and, unless
    the interactive lane settled it, settles it as failed, so a message that
    kills its worker every time stops. When the task fails after the
    interactive lane settled the grading, the run is not failed: the
    semantic metrics without a row get error rows and the run completes; a
    semantic-only grading still fails. A job that is never delivered again
    leaves the run running; a teacher re-run grades the answer.
    `celery_queues.HEAVY_LANE_TASK` names the task.
  - What counts as graded for a retry
    (`immediate_eval_dispatch.graded_metrics`): with an LLM judge on
    submit only its row, so a failed judge is retried although a lexical or
    semantic row is in; otherwise any non-semantic metric. Semantic metrics
    are on-submit best effort and never make an answer a sweep candidate
    (`sweep_configs`: `scan_ungraded`, `grading_retry_state`), so a
    project whose only automatic methods are semantic is not backfilled.
    A sheet judge held for a missing Bewertungsbogen grades nothing, so on
    that task the remaining methods' rows count (`ensure_immediate_evaluation`
    after the split, `scan_ungraded` per task).
  - `immediate_eval_dispatch.immediate_configs(db, user_id, configs)`: the
    one selector of what a grading on submit lists and runs (eligible, and
    without a metric whose feature flag is off for the submitter, e.g.
    `text_pattern`). The dispatcher and the worker use it; an extension
    that creates the run itself (the `/immediate` endpoint) must select
    through it, so its `configs` / `expected_config_count` match. The
    worker removes from a pre-created run's `configs` any config it does
    not run.
  - `metric_values.row_score(metrics)`: the one reader of a row's 0..1
    score, nested (`{"<m>": {"value": ...}}`) and flat (`{"<m>": 0.71,
    "<m>_details": {...}}`, the generic judge on submit). It skips the
    Notenpunkte twin, booleans and results awaiting release.
    `routers.projects.helpers.attempt_score_from_metrics` is the same
    function, so score history, the dashboard and the roster now count the
    flat judge row.
    The semantic results are written later than the others and appear in
    the results once written; a dedicated lane for them is a follow-up.
    `celery_queues.TASK_TIME_LIMIT_OVERRIDES` gives
    `tasks.run_single_sample_heavy_metrics` 600 s soft / 660 s hard.
  - The cohort roster and leaderboard (`shares._compute_member_scores`)
    read only the student's grade, by the rule of the other student views
    (`routers.projects.helpers.student_visible_rows`), not every row.
  - A student's grade comes from the LLM judge or the human Korrektur, never
    from a lexical or semantic metric: `metric_filters.is_grade_bearing_metric`
    (`llm_judge_*`, `korrektur_*`), `row_is_grade_bearing(metrics,
    run_model_id)` (also any row of a human grading run, `model_id`
    `"human"`) and `config_has_grade_bearing_metric(evaluation_config)`.
    `routers.projects.helpers.student_grade_rows` keeps the grade-bearing
    rows among the student-visible ones; the roster, the cohort leaderboard
    and `/api/student/score-history` read through it. A project with no
    enabled grade-bearing method keeps all its visible rows. Lexical and
    semantic rows still reach the student in the evaluation modal and the
    results.
  - `annotation_submission.tasks_closed_to(project, user_id)`: a select of
    the tasks that would refuse the user's new submission
    (`maximum_annotations` reached, no own annotation to update). The
    task list with `exclude_my_annotations` and `/next` (open and auto
    mode) leave them out.
  - Frontend: `AvailableMetric.immediate_delayed` and
    `isMetricImmediateDelayed(key)` (the six semantic metrics; the wizard
    no longer marks them "batch only"), `immediate_eligible: false` keeps
    meaning "never on submit". The project store gains
    `leaveFullTask()`, `@/lib/api/errors` `isMaximumAnnotationsError`.
    `pollImmediateEvaluation` no longer reports a failure when at its
    ceiling only delayed metrics are pending and another method finished: it
    returns `status: "completed"` with `still_computing_metrics` and the
    message `evaluation.api.stillComputing`.
2.108 (2026-12-02): a provider-call deadline per worker task, and custom
  models that stream.
  - `ai_services.call_deadline` (`remaining_seconds`, `call_deadline`,
    `set_deadline` / `reset_deadline`, `seconds_before_soft_limit`): the
    worker gives every task a deadline 30 s before its soft time limit
    (`worker_celery`, `task_prerun`).
  - The OpenAI-compatible custom-model client streams its answers, so the
    row's `request_timeout_seconds` bounds silence, not the whole answer.
    A timeout is retried once at most, Celery's `SoftTimeLimitExceeded`
    reaches the job, and an error response says `retryable: false`
    (`metadata.retry_stop_reason`) when a timed-out call was already
    retried or the job has no time left for another try.
  - A custom model row may declare `enable_thinking` in its
    `reasoning_config`; it is sent as `chat_template_kwargs`.
2.109 (2026-12-03): a project created from now on that starts to grade on a
  grading sheet gets the 40 % Notenschlüssel; projects created before keep
  theirs.
  - `rubric_structure.SHEET_DEFAULT_GRADE_PRESET` (`uebungsklausur`),
    `SHEET_DEFAULT_MARKER_KEY` (`grade_scale_default`),
    `with_sheet_default_marker(config)`, `HUMAN_SHEET_METRIC`,
    `grades_on_sheet(project_config)`,
    `with_sheet_default_grade_scale(stored, written, body=None)`,
    `GRADE_SCALE_ORIGIN_KEY`, `DEFAULT_GRADE_SCALE_ORIGIN`,
    `grade_scale_is_default(scale)` and
    `register_key_grading_metric(metric)` /
    `unregister_key_grading_metric(metric)`.
  - `POST /api/projects`, `POST /api/projects/wizard-drafts`, the coding
    project creation and the project import mark the new project's
    `evaluation_config` with `grade_scale_default: "uebungsklausur"`. The
    marker is server-owned: every write keeps the stored one and ignores a
    body's (`merge_evaluation_config`, the import drops an exported one).
    An import that brings gradings stays unmarked. A document that holds
    only the marker counts as no config, so the first
    `GET .../evaluation-config` still builds one.
  - Only a marked project gets the key: a write that gives it its first
    grading-sheet method (a sheet judge or the human Korrektur by
    Bewertungsbogen, not a method on its own scale) writes it when the stored
    document has no enabled method that already gives Notenpunkte off the
    key (`llm_judge_falloesung`, `korrektur_falloesung` or a metric an
    overlay registers with `register_key_grading_metric`; metrics without
    Notenpunkte such as `bleu` or `exact_match` do not count),
    neither document stores a key, the request sent none and the key never
    changed before. The eval-config PUT, the project PATCH, a run that stores
    its inline configs and the project import apply it. The extended exam
    router calls it for its own writes and marks the exams it creates with
    `with_sheet_default_marker`.
  - The key it writes carries `origin: "default"`. `resolve_grade_scale` and
    `grade_for_rubric` let such a key yield to a sheet's own key, whether the
    sheet was stored before the method or after; a sheet without a key of
    its own grades on it. A key sent in a PUT or PATCH body is somebody's
    choice: its `origin` is dropped, so sending the default key back makes it
    the exam's key, which wins over sheet keys as before. The change of
    origin is a change of the key (`grade_scale_changed`), recorded in the
    trail and re-mirrored. `normalize_grade_scale` keeps `origin: "default"`.
2.110 (2026-12-03): a new project's Falllösung method holds the 40 % key
  back only once it graded something.
  - `rubric_structure.with_sheet_default_grade_scale` takes `key_graded`:
    `False` (no stored grading of a key-grading method) lets a marked
    project get the key with its first grading-sheet method even when a
    Falllösung method is configured; `None` (not checked) keeps the guard.
    `reads_grade_scale` (was private) and `key_grading_metrics` are public.
  - `task_rubric_service.sheet_default_grade_scale` (async) and
    `sheet_default_grade_scale_sync` apply the rule for a stored project and
    ask the database (`project_has_key_gradings(_sync)`: any row of the
    project's evaluation runs in `task_evaluation_metric_keys` with a
    key-grading metric) only when the answer decides the write: the write
    would otherwise add the 40 % key and the stored config has an enabled
    key-grading method. The eval-config PUT, the project PATCH
    and a run that stores its inline configs use them; the extended exam
    router and Bewertungsbogen setup do too.
  - The 40 % preset is labelled "Prüfungsschlüssel (ab 40 %)" / "Exam scale
    (pass at 40 %)" / "Barème d'examen (réussite à partir de 40 %)"; the
    preset id stays `uebungsklausur`.
2.111 (2026-12-04): the feature flag state `everyone_except` and the platform
  flag `leaderboards`.
  - `feature_flags.STATE_EVERYONE_EXCEPT` (`everyone_except`) joins
    `STATES`; `TARGETED_STATES` names the two states whose targets decide
    (`allowlist`, `everyone_except`). A flag in `everyone_except` is on for
    everybody, anonymous callers included, except the listed users and the
    members of the listed organizations (every active membership counts, as
    for an allowlist; an organization access key counts for its
    organization). Migration 176 allows the state in
    `ck_feature_flags_state`; the admin console and `PUT
    /api/feature-flags/{name}` set it, the targets are the same rows.
  - `feature_flags.LEADERBOARDS` (`leaderboards`), a platform flag on for
    `everyone` by default, covers the `/api/leaderboards` routes, the cohort
    leaderboard and the leaderboard pages and entries.
  - `feature_flags.deps.require_feature_flag_for_caller(name)` gates a route
    anonymous callers reach too, and `feature_flags.deps.require_leaderboards`
    is that gate for `leaderboards`; the extended human leaderboard router
    puts it on its routes.
2.112 (2026-12-04): the wizard's evaluation-methods edit hook and the wizard
  state on the Bewertungsbogen entry slot (no migration, additive; frontend
  only).
  - `@/lib/extensions`: `registerWizardEvaluationEditHook(hook)`,
    `getWizardEvaluationEditHook()` and the type `WizardEvaluationEditHook`
    (`(data) => partial | null`). The evaluation step calls the hook when the
    user changes the method list by hand (adds or removes a method, renames
    it, changes its fields or judge model) and merges the partial it returns
    into the same update; writes by extension slots are not edits. One hook
    per owner, the newest one whose owner is active counts. The extended
    edition uses it to mark an exam's grading as set up by hand.
  - The `ProjectWizardRubricEntry` slot on page 1 also receives `data`, the
    wizard state, next to `checked` and `onToggle`, so it can step aside
    where the project type decides the Bewertungsbogen step itself.
2.113 (2026-12-04): an unchecked sheet no longer keeps an answer from its
  grade, and the project page has a slot for notices to its editors.
  - `task_rubric_resolution.pick_grading_rubric(rows, *, generator,
    review_required)` is the one pure selection rule behind
    `resolve_grading_rubric` and `resolve_grading_rubric_ids`. On a project
    with `rubric_review_required`, a task without a usable active sheet (or,
    on the selector path, without a confirmed sheet of the generator) now
    grades with its newest usable sheet nobody reviewed yet (`review_state`
    null) instead of holding the sheet judge; a confirmed sheet still comes
    first. A sheet a reviewer rejected (e.g. `review_state='unusable'`) never
    grades through this fallback, so a task whose only sheets were rejected
    still holds the judge and graders get `rubric_missing`. The grade
    records the sheet in `details.rubric_id` as before; a sheet edited in
    the check later is a new row, so such a grade reads as resting on an
    older sheet. On the default path projects without the check keep the
    strict rule. The selector path, with or without the check, now skips
    sheets without a scored step and takes the newest usable sheet of the
    generator (before, a newest sheet without a scored step meant no sheet).
  - `task_rubric_resolution.is_unchecked_fallback(row, *, review_required)`
    says whether a picked sheet grades on such a project without anybody
    having reviewed it.
  - Project page slot `project-editor-notices` (props `{ project }`), at
    the top of the main column, rendered for the project's editors only.
2.114 (2026-12-04): `korrektur_frei`, the free human Korrektur (margin
  notes, an overall comment and one Notenpunkte grade 0-18, without a
  grading scheme), is a human-graded metric.
  - `HUMAN_GRADED_METRICS` lists it, so `get_or_create_human_eval_run`
    accepts it and the results read endpoints accept its runs; migration
    177 adds its partial unique index
    `uq_human_eval_run_per_project_metric_frei`. `runs` counts its run as
    one that graded submissions.
  - Its blob carries `details.grade_points` and `details.passed` but no
    points (`total_score` / `raw_score`): the grade is entered, not
    computed, and passed is the fixed pass mark of 4 Notenpunkte, so the
    Notenschlüssel recompute has nothing to recompute and leaves it alone.
  - `report_snapshot` names it ("Korrektur (frei)") and ranks it after the
    barème Korrektur as a headline metric; `_extract_primary_score` reads
    it after `korrektur_falloesung`; the Korrektur page's tab label is
    `korrekturWorkflow.metricTabs.korrektur_frei`.
2.115 (2026-12-04): the release mode of the grades saved in the Korrektur
  (migration 178, additive).
  - `projects.human_grade_release_mode` (`VARCHAR(16)`, NULL or `immediate`
    / `review`, CHECK `ck_projects_human_grade_release_mode`;
    `project_models.Project.human_grade_release_mode`): whether a grade an
    editor saves in the Korrektur reaches the participants at once or is
    held until an editor releases it there. NULL means `immediate`, so no
    project changes. It is independent of `grading_release_mode`, which
    covers the automatic gradings only. The platform only stores and shows
    the setting; holding and releasing the grades is the overlay's job.
  - The project create, update and read schemas carry
    `human_grade_release_mode` (`GradingReleaseMode`, optional); a PATCH may
    set it back to `immediate`. Project export and import carry it; an
    absent or unknown value imports as NULL.
  - Frontend: `Project.human_grade_release_mode`, and
    `GradingReleaseModeChoice` takes `kind` (`automatic`, the default, or
    `human`), which picks the i18n keys (`project.gradingRelease.*` or
    `project.humanGradeRelease.*`), the radio name and the test ids
    (`grading-release-mode*` or `human-grade-release-mode*`). The project
    page's release group and the wizard's settings step show the human
    choice only where `useHumanGradeReleaseAvailable(configs)` holds: the
    `extended` overlay is active and an enabled config's metric is a
    graded human method (`hasHumanGradingMethod`, `GRADED_HUMAN_METRICS` in
    `lib/evaluation/humanGradedMetrics.ts`: `HUMAN_GRADED_METRICS` minus
    `FEEDBACK_ONLY_HUMAN_METRICS`, so neither Classic comments
    `korrektur_classic` nor peer review `korrektur_peer`); elsewhere only the
    automatic choice shows, and the stored field is kept as it is. The new
    contract `services/shared/contracts/human_graded_metrics/graded.json`
    pins the frontend list to the backend one (tests on both sides).

2.116 (2026-12-04): `ml_evaluation.grading_provenance.grading_code()`: the
deployed version (`BENGER_APP_VERSION`) and the SHA-256 of each module that
sets a judge row's points after the judge answered (`evidence_check`,
`checklist_scoring`, `llm_judge_evaluator`). Every multi-dim and
Bewertungsbogen judge row records it as `judge_prompts_used.grading_code`,
next to `judge_prompts_used.rubric_binding` (the lane `bind_task_rubric`
chose, requirement or step, and why). The extended French feedback judge
records it on its rows too. Two related changes: the run provenance of a
grading on submit stores `app_version` instead of `worker_image_tag` (it
read `WORKER_IMAGE_TAG`, which no deployment set, so every run said
"unknown"), and a multi-dim or step-lane judgment that leaves a scored step
without a score is retried and then a `parse_error` naming the steps,
instead of counting each missing step as 0 points.

2.117 (2026-12-06): `project_models.KorrekturComment.edited_at` (migration
181), a nullable timezone-aware timestamp shared by comments and replies.
The extended comment editor sets and reads it for the "bearbeitet" marker.
`project_schemas.KorrekturCommentResponse` returns it as `edited_at`, and
project export and import (JSON and NDJSON) carry it. There is no default,
automatic update or backfill, so existing comments and resolution-only
changes do not acquire an edit marker.

2.118 (2026-12-08): the semantic and factuality metrics are batch only, and
the historical word-level MoverScore is never computed again.
  - `metric_filters.BATCH_ONLY_METRICS` is now `SEMANTIC_METRICS`
    (bertscore, moverscore, semantic_similarity, word_mover_legacy) plus
    `FACTUALITY_METRICS` (factcc, qags, coherence), and
    `is_immediate_eligible` refuses all of them, so the dispatcher, the
    on-submit worker and an overlay's `/immediate` endpoint (through
    `immediate_eval_dispatch.immediate_configs`) neither list nor run them.
    The shared contract `contracts/batch_only_metrics/metrics.json` pins the
    frontend registry (`immediate_eligible: false`) to that set.
  - REMOVES `metric_filters.HEAVY_METRICS` and `is_heavy_metric`, the
    evaluation lane of a grading on submit (`tasks._send_heavy_lane`, the
    split in `run_single_sample_evaluation`, which never returns
    `status: "running"` or `heavy_lane` any more), and
    `immediate_eval_dispatch.heavy_lane_metadata`, `start_heavy_lane`,
    `HEAVY_LANE_MAX_DELIVERIES`, `HEAVY_LANE_GAVE_UP` and `sweep_configs`.
    `graded_metrics` is the grade-bearing metrics when there are any, else
    all of the configs' metrics. The task name
    `tasks.run_single_sample_heavy_metrics` now runs
    `tasks.close_retired_heavy_lane`, which closes a hand-off an older
    release queued: error rows with `immediate_eval_dispatch.HEAVY_LANE_RETIRED`
    for its metrics, the run completed, the grading settled as failed only
    when the older lane had not settled it.
  - `metric_filters.HISTORICAL_METRICS` (`word_mover_legacy`) and
    `is_historical_metric`: labels of historical results only. The eval-config
    write, `PATCH /projects/{id}` and `POST /evaluations/run` refuse a config
    naming one (422, `routers.evaluations.config.reject_historical_metric`),
    `services.evaluation.config.validate_metric_selection` answers False, and
    the worker fails such a config with an error. The legacy computer
    (`backends/word_mover_legacy.py`), its handler and the unused
    `backends/emd_backend.py` / `EMDBackend` are removed. Migration 183 moves
    every saved selection to `moverscore` (config id `<old id>-zhao2019`),
    dropping a legacy config whose prediction and reference fields a
    `moverscore` config already covers, and sets the legacy
    `evaluation_types` row inactive; stored results keep their legacy label.
    New `metric_filters.move_legacy_selection` applies the same move to a
    project's `evaluation_config` on project import.
  - Frontend: every semantic and factuality metric is
    `immediate_eligible: false`; `immediate_delayed` and
    `isMetricImmediateDelayed` stay for overlays but no platform metric sets
    it. `pollImmediateEvaluation` no longer returns `still_computing_metrics`
    (and `ImmediateEvaluationData` no longer declares it).
    `EvaluationBuilder` takes `immediateEvaluation` and, like the creation
    wizard and the metric picker, marks a batch-only method with the new
    `components/evaluation/BatchOnlyBadge`.

2.119 (2026-12-09): BERTScore and Semantic Similarity read the stored (cased)
text; their lowercased results get legacy ids.
  - `sample_evaluator.RAW_TEXT_METRICS`: BERTScore, Semantic Similarity and
    MoverScore get the stored text on every dispatch route. BERTScore runs
    only through `ml_evaluation.backends.bertscore_impl` (one
    `bert_score.BERTScorer` per option set and process) and records
    precision, recall, F1, the bert_score hash and a truncation flag; an
    ONNX-preferring worker refuses it. It has no pass rule
    (`NO_PASS_RULE_METRICS`) and leaves the confidence average. Semantic
    Similarity honours `model`, stores the cosine unclamped (-1..1, entering
    the confidence average clamped to 0..1) and records its truncation.
  - ADDS to `metric_filters`: `LOWERCASED_LEGACY_METRICS`,
    `CROSS_PROJECT_EXCLUDED_METRICS`, `HISTORICAL_METRIC_REPLACEMENTS`,
    `historical_metric_message`, `LOWERCASED_CONFIG_ID_SUFFIX`,
    `is_cased_semantic_result`, `relabel_lowercased_results`,
    `relabel_lowercased_record` and `move_lowercased_selection`.
    `HISTORICAL_METRICS` and `SEMANTIC_METRICS` (so `BATCH_ONLY_METRICS` and
    its contract) now also hold `bertscore_lowercased_legacy` and
    `semantic_similarity_lowercased_legacy`; `reject_historical_metric` names
    the metric to select instead. Migration 184 moves the stored lowercased
    results to those labels and the saved configs to `<old id>-cased`,
    logging every count per project; `lowercased_legacy_import` does the same
    for an imported older export (import result key
    `relabelled_lowercased_results`) and, once after the rollout, for rows
    that workers of the previous release stored after the migration
    (`scripts/relabel_lowercased_semantic_results.py`).
  - REMOVES the BERTScore backend classes (`ONNXBERTScoreBackend`,
    `TorchBERTScoreBackend`, `BackendSelector.get_bertscore_backend`) and the
    evaluator's `bert_score_compute`.
  - Frontend: BERTScore and Semantic Similarity use `display_scale: 'raw'`.
    Details: docs/development/semantic-metrics.md.

2.120 (2026-12-09): FactCC, QAGS and Coherence compute what their papers
define, SummaC-ZS is a metric of its own, and the earlier results get legacy
ids.
  - New worker modules `ml_evaluation.backends.factcc_impl`, `summac_impl`,
    `qags_impl`, `entity_graph_impl` and `hf_models` (pinned checkpoints,
    loaded once per process, PyTorch only: an ONNX-preferring worker refuses
    with `hf_models.MetricUnavailable`), and `ml_evaluation.text_units`
    (language check by function words, German Punkt with legal
    abbreviations). `metrics.factuality.compute` dispatches the four metrics;
    `SampleEvaluator._factuality_with_details` replaces
    `_coherence_with_details`, `_qags_with_details` and
    `_compute_factuality_metric`. The new metric id `summac_zs` is
    batch-only. All four read the stored text (`RAW_TEXT_METRICS`), have no
    pass rule (`NO_PASS_RULE_METRICS`) and leave the confidence average.
    Coherence is reference-free (handler attribute and
    `metric_filters.REFERENCE_FREE_METRICS`). FactCC no longer takes a
    `method` parameter.
  - REMOVES `QAGSBackend`, `SummaCBackend`, their Torch and ONNX classes,
    `BackendSelector.get_qags_backend` and `get_summac_backend`, the
    evaluator's coherence helpers (`_detect_language_heuristic`,
    `_extract_entities_*`, `_compute_entity_coherence`,
    `_compute_semantic_coherence`, `_get_de_spacy`, `_answers_match_qags`,
    `_validate_text_for_coherence`) and `sample_evaluator._load_heavy`,
    `_get_factcc_model` and `_get_sentence_transformer`.
  - `metric_filters`: ADDS `FACTUALITY_LEGACY_METRICS`,
    `RELABELLED_LEGACY_METRICS`, `RELABELLED_CONFIG_ID_SUFFIXES`,
    `LEGACY_METRIC_NAMES`, `without_factcc_method`; RENAMES
    `is_cased_semantic_result` to `is_current_result`,
    `relabel_lowercased_results` to `relabel_legacy_results`,
    `relabel_lowercased_record` to `relabel_legacy_record` (new optional
    `metrics` argument) and `move_lowercased_selection` to
    `move_relabelled_selection`; REMOVES `LOWERCASED_CONFIG_ID_SUFFIX`.
    `HISTORICAL_METRICS` and `FACTUALITY_METRICS` (so `BATCH_ONLY_METRICS`
    and its contract) also hold `factcc_legacy`, `qags_legacy` and
    `coherence_legacy`; `FACTUALITY_METRICS` holds `summac_zs`. Migration 185
    moves the stored results to the legacy ids and the saved configs to
    `<old id>-kryscinski2020`, `-wang2020` and `-entitygraph` (FactCC
    configs lose `method`), logging every count per project.
    `lowercased_legacy_import` is renamed `legacy_result_import`
    (`relabel_legacy_imports`, import result key
    `relabelled_legacy_results`, which replaces
    `relabelled_lowercased_results`), and
    `scripts/relabel_lowercased_semantic_results.py` is renamed
    `scripts/relabel_legacy_results.py`; both cover both migrations.
  - Frontend: new definitions `summac_zs` and the three legacy labels, a
    "Discourse Metrics" group for Coherence (`reference_free: true`,
    `display_scale: 'raw'`), SummaC-ZS on the raw scale, and the FactCC
    method select is gone. Details: docs/development/factuality-metrics.md.

2.121 (2026-12-10): the organisation's custom models a member can run.
  - ADDS to `custom_model_key_resolution`:
    `invokable_org_custom_model_ids_async(db, user_id, organization_id, *,
    project_id=None)`, the active custom chat models shared with the
    organisation that the user can invoke in its scope (own key, the
    organisation's shared key, or an endpoint that needs none; the same
    answer the model picker gives, without calling the endpoint), and
    `sole_invokable_org_custom_model_id_async`, the only such model or None
    when there is none or more than one. An overlay that must pick a judge
    on the user's behalf when no recommended model has a working key falls
    back to it; with several candidates the choice stays the user's.

2.122 (2026-12-14): per-request timeout and retry options of the frontend
API client.
  - ADDS to `@/lib/api`: `REQUEST_TIMEOUT` (30 s), `UPLOAD_REQUEST_TIMEOUT`
    (180 s) and the type `ApiRequestOptions`, the `fetch` options plus the
    client's own per-request switches. `timeoutMs` (new) sets how long one
    attempt may run before it is aborted; it defaults to 30 s, or 180 s when
    the body is FormData. `retryUnavailable` (added earlier without an
    entry) defaults to true; false skips the automatic 502/503 retry, which
    job-creating requests such as an exam photo upload need, because a 503
    there can mean the job was stored but not dispatched and a repeat only
    reports a conflict.

2.123 (2026-12-14): extension values on the rows of a run's sample table,
so a metric cell can show what only an overlay can compute.
  - New optional hook key `sample_row_annotations` (DICT_FIRST_WINS per row
    and key, GATED), called as `hook(db, run, rows)` through
    `extensions.sample_row_annotations` by `GET
    /api/evaluations/{evaluation_id}/samples`, with the `EvaluationRun` and
    the `TaskEvaluation` rows of the page on the sync side of the session.
    It returns `{row_id: {key: value}}`; the endpoint passes each row's dict
    through unchanged as the new optional field `extensions` of
    `SampleEvaluationResult` (null when no package answers for the row, and
    when the hook fails). The extended grading review answers
    `{"review_state": ...}` there, so the results table shows the state the
    review page shows. It is part of `OPTIONAL_HOOK_KEYS`.
  - Frontend `MetricCellRenderer` (`@/lib/extensions/metricRenderers`)
    takes an optional second argument, the sample row (`passed`,
    `error_message`, `extensions`, ...); `SampleResultsTable` passes it in
    the table cell and in the expanded grid. A renderer written for the
    one-argument form keeps working.

2.124 (2026-12-15): versions of the grading sheets, so the change from a
generated sheet to the sheet cleared for grading can be measured.
  - New append-only table `task_rubric_versions`
    (`project_models.TaskRubricVersion`, migration 190): one row per
    recorded state of a `task_rubrics` row (title, criteria, total points,
    structure, Notenschlüssel, source, status and the check columns, listed
    in `TASK_RUBRIC_VERSION_FIELDS`), with `rubric_id` (no foreign key, so a
    deleted sheet keeps its history), task and project (cascade),
    `lineage_root_id` and `cloned_from` (the chain of edit clones within
    the project),
    `version` per sheet, `change` (`created`, `updated`, `backfill`),
    `changed_fields`, `actor_id` with `actor_source` (`session`,
    `created_by`, `reviewed_by`) and `created_at`.
  - A deferred constraint trigger on `task_rubrics` writes it at commit for
    every writer, overlays and their workers included, without any call:
    one version per sheet and transaction, of the committed state, none
    when that state equals the latest version (so `generation_metadata`
    writes and changes undone in the same transaction record nothing).
    Migration 190 backfills the current state of every existing sheet as
    version 1 with `change = 'backfill'`.
  - Project import points `generation_metadata.cloned_from` and
    `superseded_by` of the imported sheets at the imported sheets, and
    drops them when the sheet they name did not come along.
  - `task_rubric_service.set_rubric_actor(db, actor_id)` and
    `set_rubric_actor_sync(db, actor_id)` name the person behind the sheet
    writes of the current transaction (the transaction setting
    `benger.actor_id`, `RUBRIC_ACTOR_SETTING`). `create_task_rubric` and
    `edit_task_rubric` call it with their `actor_id`;
    `activate_task_rubric` and `archive_task_rubric` take a new optional
    keyword `actor_id` for the same. An overlay route that writes sheets by
    other means calls it before its writes; without it a version names the
    creator of a new sheet or the checker of a changed check, or nobody.

2.125 (2026-12-15): a title per task, so the exams of one project can be
told apart.
  - New column `tasks.title` (`String(200)`, nullable; migration 191) and
    the ORM attribute `Task.title`. The migration copies `data.title`, else
    `data.titel` (never `name`), into it for the tasks of exam projects
    (`projects.kind = 'exam'`), reading a key only when the project's label
    config binds it, so the title shows a blinded reader nothing `data` hid
    from them; every other task starts without one. It is
    metadata, not content: it is outside `data`, so it never reaches a
    prompt, a label-config binding or the frozen-design guard.
  - New shared module `task_labels`: `normalize_task_title(value,
    truncate=False)` (one line, trimmed, at most `TASK_TITLE_MAX_LENGTH` =
    200, raises `TaskTitleError`) and `import_task_title(value)` (the same,
    cut to length, `None` for anything unusable).
  - New `PATCH /api/projects/{project_id}/tasks/{task_id}` with body
    `{"title": str | null}` (project edit access; blank or null removes the
    title; other fields are a 422). Every task payload of the platform
    (project task list, single task, next task, my tasks, `/api/data`, the
    public `/api/v1` tasks and the exports) carries `title`; the project
    task list sorts by it (`sort_by=title`) and searches it.
  - Exports carry `title` as a top-level task field (JSON, NDJSON and
    comprehensive formats; `task_title` as the last column of the flat
    CSV/TSV; a `Title:` line in TXT). Imports of the nested and the full formats read it back;
    tabular imports leave a `title` column in the task data.
  - Frontend: `Task.title` in `@/types/labelStudio`; `taskDisplayLabel(task,
    t)` and `TASK_TITLE_MAX_LENGTH` in `@/lib/utils/taskLabel`;
    `projectsAPI.updateTaskTitle(projectId, taskId, title)`; the shared
    `InlineTextEdit` (`@/components/shared/InlineTextEdit`), a short text
    editors change in place. The project data table has a sortable "Titel"
    column that editors edit in the cell, and the task page shows and edits
    the title in its heading.

2.126 (2026-12-15): the cohort leaderboard per task, for a project that
holds several exams, and with every submitter ranked for teachers.
  - `GET /api/projects/{project_id}/cohort-leaderboard` still returns the
    bare list of rows by default. With the new query `include_tasks=true`,
    or whenever `task_id` is given, it returns `{"leaderboard": [...],
    "total": n, "task_id", "score_rule", "tasks": [...],
    "default_task_id"}` instead. The rows keep their keys (`user_id`,
    `display_name`, `best_score`, `last_score`, `attempts`,
    `is_current_user`, `rank`) in both shapes and gain
    `real_name_via_admin_setting`. The extended client
    (`studentAPI.getCohortLeaderboard`) has to opt in with
    `include_tasks=true` to get the task list; that change belongs to its
    own repository.
  - New optional query `task_id` ranks one task by each person's best
    attempt at it (`score_rule` `best_attempt`); 404 for a task of another
    project. The bare list keeps ranking by the best single attempt across
    the tasks, as before. The all-exams object view (`include_tasks=true`
    without `task_id`, `score_rule` `mean_of_task_bests`) ranks each person
    by the mean of their best score per task over every task with a graded
    attempt in the cohort (everyone the full tier ranks, so the same tasks
    for every viewer), a task without their score counting as 0, so one
    good exam does not outrank steady results across all of them; in a
    project with one graded task that is the same number. A person without
    any graded attempt stays unscored and ranks last.
  - `tasks` lists the tasks with at least one submission (`id`,
    `inner_id`, `title`, `submitters`, `scored`) in task order, the same
    with and without the filter; `default_task_id` is the newest of them
    when there are several (the task a picker opens on), else null.
  - The full tier ranks the share members who consented plus everyone
    with a submitted (non-cancelled, non-reference) answer to the project,
    or to the task, so organisation and LMS participants, who never join
    through a share link, are ranked too. It sees each row by the name the
    project's lists show (LMS accounts masked, real-name switches applied).
    A participant sees only the consented share members and their own row,
    as before, and the `submitters` and `scored` counts in `tasks` cover
    only those people.
  - The roster (`GET /api/projects/{project_id}/shares/roster`) no
    longer counts reference answers as attempts; otherwise it is
    unchanged.

2.127 (2026-12-15): the creation wizard's draft sync keeps each task with
its row, so a title, meta or order change of a wizard row never recreates
a task or sets its grading sheets aside (no migration).
  - A wizard row may carry a stable id in `meta.wizard_row_id` (a string
    of at most 128 characters; a producer that lets the teacher add,
    remove and reorder rows, such as a multi-exam entry, sets it). The sync
    matches rows to draft tasks by that id, and rows without one (and
    tasks of drafts synced before 2.127) by position, as before. Inserting,
    removing or reordering rows keeps the other rows' tasks and sheets; the
    task of a removed row is deleted. A repeated id counts only for its
    first row.
  - Imported rows also store `meta.wizard_data_hash` (SHA-256 of the row's
    `data` alone) next to `wizard_row_hash` and `wizard_row_index`.
  - `GET /api/projects/{project_id}/wizard-draft/tasks` items gain
    `title`, `row_id` and `data_hash`.
  - `PUT /api/projects/{project_id}/wizard-draft/tasks/{task_id}` takes
    the optional `row_index` (the row's new position), `inner_id` (the task
    number that goes with it), `title` (read like an imported title; null
    clears it, not sent keeps it) and `data_hash`, and answers with
    `data_changed`. It archives the task's sheets only when the sent `data`
    differs from the task's; before, every call archived them. A row whose
    only top-level keys besides `data` are `meta`, `id` and now `title`
    is updated in place instead of re-imported.
  - Frontend: `WizardDraftSyncedTask.rowId` in the `tasksSynced` hook
    context (`@/lib/extensions/wizardDraft`), so a producer finds its
    rows' tasks by id. `status` is `updated` only when the task's data was
    replaced; a task whose row only moved or changed its title or meta is
    `kept`. `wizardDraftsAPI.replaceTask` takes an optional sixth argument
    `{rowIndex, innerId, title, dataHash}`; `WizardDraftTask` gains
    `title`, `row_id` and `data_hash`.


2.128 (2026-12-15): penalty lines on grading sheets: a mistake that deducts
points (an Abzug) and/or fails the exam (a cardinal error, Kardinalfehler)
when a grader applies it.
  - New nullable JSONB column `task_rubrics.penalties` (migration 192),
    `{"version": 1, "lines": [...]}`; each line has `key` (stable, `p<n>`
    when the writer gives none), `text`, `points` (0 or more, half points),
    `mode` (`fixed`: exactly `points`; `up_to`: the grader picks 0 to
    `points`), `knockout` (the line is a cardinal error), an optional
    `boundary` (where the line does not apply), `hints` and an optional
    `anchor` (`{"step_key", "step_title"}`: the step of the outline the
    mistake is judged at; null = the whole case; the title is always taken
    from the outline). A line deducts points or is a cardinal error or
    both; an anchored line deducts from the sheet total like a case-wide
    one. NULL, the default, means no penalties; no list of mistakes is
    built in. The AI judge never reads the column.
  - New shared module `rubric_penalties`: `validate_penalties(document,
    structure=None)` and `normalize_penalties(document, structure=None)`
    (with the sheet's outline, an anchor must name one of its steps),
    `reanchor_penalties(document, structure)`, `penalties_equal`,
    `penalties_without_guidance`, `apply_penalties(document, decisions, *,
    actor_id=None)` (checks a grader's decisions per line key: `applied`,
    the points of an `up_to` line, a `reason` for every applied line,
    optional `evidence`, `source` `human` or `ai`, `state` `proposed` or
    `confirmed` and `confirmed_by`; raises `PenaltyApplicationError`) and
    `grade_with_penalties(rubric,
    gross_points, fallback_total, project_config, outcome)`. The applied
    lines' points are deducted first; an applied cardinal error then
    deducts exactly as many further points as bring the score to the
    highest half-point score the key grades one below the pass grade
    (`knockout_deduction`, `knockout_grade_cap`: 3 of 18 on the standard
    key; 0 when the score is already there, never below 0), and the answer
    never passes. The function returns the grading fields `gross_score`,
    `penalty_points` (every deduction, the computed amount included),
    `knockout_points` (the computed amount), `total_score` (net),
    `knockout`, `grade_points`, `passed`, `grade_scale_source`,
    `proposals_pending` and `penalties` (the lines with their `anchor`,
    `state` and `confirmed_by`; the first applied cardinal error carries the
    computed amount in its `points` and `knockout_points`), so a cardinal
    error shows as a deduction in points. A decision of the AI
    (`source: "ai"`) is `proposed` until a person confirms it (`state:
    "confirmed"`, `confirmed_by`, a reason): a proposal deducts nothing,
    is no cardinal error and leaves the grade alone; its line shows
    `applied: false`, `proposed: true` and the points it would deduct in
    `proposed_points`, and `proposals_pending` counts such lines so a
    writer can hold the grading for the check. A person's decision is
    confirmed when it is made (`confirmed_by` defaults to `actor_id`; a
    person's decision sent as `proposed` is refused). Writers store these fields in the
    grading's `details`. `regrade_with_penalties(rubric, details,
    fallback_total, project_config)` computes them again for a stored
    grading under the current key; open proposals stay proposals. The
    module is never imported by
    `rubric_structure` or the judge modules.
  - `task_rubric_service.create_task_rubric` takes `penalties`;
    `edit_task_rubric` takes `penalties` (`None` removes every line). A
    change of the lines is a content change: a sheet that already graded
    answers is cloned, and every clone keeps the lines the edit does not
    change. Anchors survive an outline edit: an anchor whose `step_key` no
    longer names a step is re-pointed to the one step with the same title
    (case and surrounding whitespace ignored), and an edit that leaves an
    anchor without such a step is refused (422) until the line is
    re-anchored or removed; a sheet without an outline takes no anchors.
    The platform routes `POST` / `PUT
    /api/projects/{id}/task-rubrics[/{rubric_id}]` accept and return
    `penalties` (422 when the lines break the contract); a participant who
    may see only the outline gets the lines without `boundary` and `hints`.
  - `task_rubric_versions` records the lines (`penalties` column,
    `TASK_RUBRIC_VERSION_FIELDS`), and a change of them is a version.
  - The Notenschlüssel recompute grades a grading with a cardinal error
    (`details.knockout` true) again through `regrade_with_penalties`, so the
    cardinal error's amount, the net points, `value` and the grade follow
    the new key.
  - Project export and import carry the lines; the import leaves out a
    document that breaks the contract (an anchor that names no step of the
    sheet's own outline included), with a warning.

2.129 (2026-12-15): a schedule per task, for a project that holds several
exams with their own dates.
  - Migration 193 adds five nullable task columns with two independent
    switches: `window_mode` (NULL inherits the project's access window,
    `'own'` uses `window_start_at` / `window_end_at` instead, both NULL
    meaning no window) and `time_limit_mode` (NULL inherits the project's
    time limit, `'own'` uses `time_limit_seconds`, NULL meaning no limit).
    An own window replaces the project's window for that task. Existing
    tasks inherit, so nothing changes until an editor sets a schedule.
  - `project_window` gains the effective-value helpers `window_state`,
    `effective_window`, `task_window_state`, `task_reads_allowed`,
    `task_writes_allowed`, `project_time_limit_seconds`,
    `effective_time_limit_seconds` (a project limit switched on without a
    number counts as `FALLBACK_TIME_LIMIT_SECONDS`, 300, the extended
    timer's long-standing fallback), `task_schedule_payload`,
    `import_task_schedule`, and the SQL builders `task_readable_sql`,
    `task_writable_sql`, `task_effective_start_sql`,
    `task_effective_end_sql` and `project_task_started_sql`.
  - `services.project_access` gains the task guards
    `enforce_task_read_window[_async]` and
    `enforce_task_write_window[_async]` (one task; the window exemption
    for an own submission is per task), `enforce_tasks_read_window[_async]`
    (an endpoint serving several tasks passes while one of them is
    readable) with the query filter `task_window_filter[_async]` /
    `task_window_clause`, the all-or-nothing bulk guards
    `enforce_tasks_write_window[_async]` and
    `enforce_tasks_all_readable[_async]`, `task_content_clause` and
    `project_has_task_windows[_async]`. A refusal by a task's own window
    answers 403 `task_window_upcoming` / `task_window_closed` with
    `task_id`, `window_start_at` and `window_end_at`; an inherited window
    answers the project codes as before. Without own task windows every
    guard behaves exactly like the project guard. The project guards
    `enforce_project_read_window` / `enforce_project_write_window` keep
    their strict project meaning, so an overlay endpoint still calling
    them refuses instead of serving a task early; overlays move to the
    task guards before the flag below is switched on.
  - Every platform endpoint that serves or writes task data now applies
    the effective window: the single task and its annotations (also in
    `/api/v1`), annotation create, edit and withdraw, the project task
    list, `/next` (hands out only writable tasks), `task-fields`, the
    `/api/v1` task list, `/api/data`, the my-tasks search (which also no
    longer matches the content of a project whose own window has not
    opened), task and project exports, generation and evaluation runs of
    non-editors, the dashboard's open tasks, and the org exam and peer
    review participant rules (an exam counts as started once one of its
    tasks has opened).
  - Every task payload (list, single task, `/next`, my-tasks, the
    task PATCH) carries `window_mode`, `window_start_at`, `window_end_at`,
    `time_limit_mode`, `time_limit_seconds` and the effective
    `effective_window_start_at`, `effective_window_end_at`,
    `window_source` (`task` / `project`), `window_state` and
    `effective_time_limit_seconds`.
  - `PATCH /api/projects/{project_id}/tasks/{task_id}` sets and clears the
    schedule (project edit access; each switch sent as a group, 422 for a
    bound without its mode, an inverted window or a limit outside 1 s to
    seven days) behind the new platform flag `task_schedules` (default
    off, 404 `feature_disabled` while off). A stored schedule is enforced
    whatever the flag says.
  - Project exports carry the schedule as top-level task fields; nested
    and full imports restore it while `task_schedules` is on for the
    importing user. While it is off, an imported task inherits the
    project's window and limit, and the result lists each task whose
    schedule was left out under `skipped_task_schedules` (`source_task_id`
    and `title`; in `statistics` for a full import).

2.130 (2026-12-15): readiness per exam, for a project that holds several
exams as tasks with their own windows.
  - `<package>.workers.get_exam_open_block_fn` may take the optional keyword
    `task_id` (`fn(db, *, project, user_id, task_id=None)`). In a project
    with own task windows the platform then asks it for one task, so a
    participant opens a ready exam while another exam of the same project
    is not ready yet. Without `task_id` the hook answers for the whole
    project, and a project-wide None must mean that every task is ready:
    the guards ask that first and judge tasks one by one only after a
    project-wide block. A hook that does not take the keyword (or
    `**kwargs`) is never handed it and keeps the project-wide rule; projects
    without own task windows always use it.
  - `services.project_access`: `exam_open_block(_async)` take the keyword
    `task_id`; the single-task read guards `enforce_task_read_window[_async]`
    ask for their task; the collection guards
    `enforce_tasks_read_window[_async]` pass while one readable task is
    ready, and `task_window_filter[_async]`, `task_content_clause` and the
    `/api/data` scope leave out the readable tasks the hook keeps closed
    (own submissions stay listed); the export guards
    `enforce_tasks_all_readable[_async]` refuse when a named task is not
    ready. New: `readable_tasks_open_block[_async]` (the block, or None
    while one readable task is ready, and the closed task ids) and the
    keyword `closed_task_ids` of `task_window_clause`.
  - `extension_registry.accepts_keyword(fn, name)`: whether a hook takes an
    optional keyword (`evaluation.inline_judges.accepts_keyword` is the
    same function).

2.131 (2026-12-16): the project page's sections and where the grading
sheets sit.
  - Slot `project-evaluation-rubric-section` (frontend): a section of its
    own inside the Evaluierungskonfiguration card, for editors only, after
    the evaluation settings and before `project-evaluation-grading-section`.
    Props `{ project, projectId }`; it saves itself and may render nothing
    (the wrapper hides itself while empty). Meant for the grading sheets
    (checking and printing them), which leave the quick actions.
  - `projects.enable_questionnaires` (migration 195; in the project payload,
    the project update and full export/import): the switch of the
    Fragebögen card in "Sichtbarkeit der Bereiche". Unlike the other
    `enable_*` switches it defaults to FALSE; existing projects with a
    switched-on questionnaire start with TRUE, and an export without the key
    imports TRUE only when it carries a switched-on questionnaire. A pure UI
    gate: questionnaires that are switched on keep running.
  - `@/components/projects/projectSections` (frontend):
    `projectSectionVisible(project, section)` for the sections `annotation`,
    `generation`, `evaluation`, `prompts` and `questionnaires`, with each
    section's default. The platform hides a quick action of a hidden
    section (Generierung, Evaluierungen, Aufgabe starten) and the prompts of
    a hidden section in the Prompts card; overlay actions in
    `project-editor-actions` and `project-solver-actions` use the same
    function to follow the switches.

2.132 (2026-12-21): multi-turn tool calling in the model services, so an
overlay can let a model call tools through the services it resolves with
`user_aware_ai_service` (keys, billing, retries, request capture, job
deadline and test mode as for every other call).
  - `generate(..., tools=[...], tool_choice=..., continuation=[...])` on
    every provider service (OpenAI incl. the Responses API, Anthropic,
    Gemini, DeepInfra, xAI, Mistral, Cohere, custom endpoints): one turn per
    call, answered with `tool_calls` and `assistant_turn`; `continuation`
    takes `tool` turns and assistant turns with `tool_calls`. A call without
    `tools` is unchanged.
  - `ai_services.tool_calls`: `run_tool_loop`, `Tool`, `ToolError`,
    `ToolLoopResult`, `tool_request` and
    `CANNED_ANSWER` (the test mode's final answer);
    `BaseAIService.supports_tool_calls()`.
  - See `docs/development/tool-calling.md`.

2.133 (2026-12-21): content that has not opened yet is listed as a locked
entry instead of being left out.
  - `GET /api/projects/` rows carry `locked` and `opens_at`. A row nothing
    of which opens to the caller yet (no task readable now, the caller can
    neither edit the project nor holds an own submission in it) carries only
    its id, title, kind, icon, creation time and `opens_at` (the earliest
    effective window start of its tasks). `include_locked=true` also lists
    the org exams and decks the caller reaches once they open
    (`services.project_access.get_upcoming_org_project_ids_async`, the org
    exam arm of the participant grant before its window starts). The
    search matches a locked row by its title only, never its description.
  - `GET /api/projects/{id}` refuses such a project with the 403
    `project_window_upcoming` (`window_start_at` is when its first task
    opens), also for an org exam reached once it opens; editors,
    superadmins and own submissions are exempt. Locked rows also keep
    `is_archived`.
  - `GET /api/projects/{id}/my-tasks` rows carry `locked` and `opens_at` for
    a task whose effective window has not started (editors and own
    submissions exempt).
  - `services.project_access`: `get_upcoming_org_project_ids_async`,
    `get_started_project_ids_async`, `get_first_openings_async`,
    `enforce_project_opened_async`.
  - Frontend: `@/components/shared/LockedBadge` (`LockedBadge` with
    `opensAt`, the warning badge with a lock and the opening date and time;
    `LOCKED_ENTRY_CLASS`, the class that greys a locked entry out),
    `formatOpeningTime(iso, locale)` in `@/utils/projectWindow`, and the
    catalog keys `shared.locked.*`. Overlay lists show content that opens
    later with them. `projectNotOpenYet(error)` in `@/lib/api/errors`,
    `locked` from `useRouteProject` and
    `@/components/projects/ProjectLockedCard` (catalog keys
    `project.locked.*`) show a project page that has not opened yet.

2.134 (2026-12-21): a further overlay next to the existing ones, and the
pieces every tier shares.
  - Overlays: `src/lib/extensions/overlays.js` (frontend) is the one list of
    overlays with their trees and packages; it gains `rubric` (package
    `@benger/rubric`, tree `benger-rubric-frontend`), an additional private
    overlay for rubric functionality that loads before the extended overlay,
    which builds on it. `NEXT_PUBLIC_BENGER_EXTENSIONS=rubric,extended,compliance`.
  - `LEGACY_ROUTES` (package attribute, `[(METHOD, path template)]`): routes a
    package other than `benger_extended` took over from another package and
    keeps at their original paths. The platform mounts a router outside
    `/api/ext/<EXTENSION_ID>` only when every route of it is declared there
    and listed for the package in `shared/legacy_overlay_routes.json`
    (shipped with the image; checked per route; loader
    `legacy_overlay_routes`).
  - Dependency-aware activation: a package is inactive wherever a package in
    its `REQUIRES_EXTENSIONS` is inactive (`extension_activation.package_active`
    for POLICY_GLOBAL and GATED; ALWAYS surfaces unchanged). The flag
    evaluation the frontend reads follows the same chain
    (`feature_flags.registry.coupled_masters`, `required_masters`,
    `required_packages`; `register_master_flag(..., requires=...)`), and the
    admin list gives each master flag its `requires`.
  - Import pins: `tests/contracts/overlay_imports_rubric.json` (api and
    workers) is the rubric overlay's own pin pair, resolved like the extended
    one; it allows no `routers.*` or private import.
  - E2E: one Playwright tag per overlay (`@rubric`, `@extended`,
    `@compliance`, `e2e/overlayTags.js`); `E2E_OVERLAYS` names the overlays a
    test stack was built with, and the specs of the others are skipped.
  - `GET /api/judge-prompts/rubric-requirements` is a platform route (access
    keys: `evaluations:read`).
  - Shared modules: `judge_output` (control-character cleaning, call
    metadata), `judge_resolution.resolve_judge_ai_service`,
    `model_key_check` (`resolve_model_keys`, `check_model_keys`,
    `check_key`, the key states), `coded_errors` (`CodedError`,
    `api_error`, `coded_error`, `error_detail`), the task title readers of
    `task_labels` (`clean_title`, `task_title`, `legacy_task_title`,
    `numbered_task_label`) and `exam_answer` (`EXAM_FIELD_TAGS`,
    `EXAM_PREDICTION_FIELDS`, `EXAM_REFERENCE_FIELDS`).
  - Exam answer primitives: `Angabe`, `Notizen`, `Gliederung` and `Loesung`
    are platform field types (validator and parser) and built-in annotation
    components; `LabelingInterface` mounts the platform's
    `LegalMarkdownProvider` when no overlay fills the slot; `exam-solving` is
    a built-in wizard template, and a registered template with a built-in's
    id replaces it in place. `@/components/exam/StructuredExamForm` with
    `@/lib/exam/examParts` and `@/lib/exam/examForm`: the text parts and
    a host's extra parts (`ExamExtraPart`).
  - Frontend helpers: `@/components/shared/{DecimalInput,MarkdownView,ReviewBar,ReviewBadge}`,
    `@/components/evaluation/OutdatedGradingsHint`, `@/hooks/{useSectionAutoSave,useLeavePrompt,useMemberOrganizationsPassing}`,
    `@/lib/api/{errorCode,freshGet}` (`registerApiErrorCodes`),
    `@/lib/suspenseRead`, `@/lib/print/{printHtml,printExpand}`,
    `@/lib/evaluation/ownGradingView`, `@/lib/modelPickerOptions`,
    `@/lib/markdown/*` and `cleanTaskTitle` / `numberWithTitle` in
    `@/lib/utils/taskLabel`.

2.135 (2026-12-23): an exam timer session that still runs may hand in after
the access window closed, marked late, and the timer's hand-in survives a
restarting API.
  - Hook `allows_late_submission(db, task_id, user_id, project_id) -> bool`
    (new merge class `ANY_TRUE`: True when any package says True; each
    implementation runs in a savepoint, an exception is logged and counts as
    False; False without packages; gating class `always`; optional, in
    `OPTIONAL_HOOK_KEYS`). `POST /tasks/{task_id}/annotations` asks it inside
    `use_context(project_id=...)` only when the task's effective window is
    `closed` (never while `upcoming`) and the caller is no window editor; True
    skips the window 403, while SEB and `before_annotation_write` still run.
    PATCH and every other write keep the plain window guard.
    `services.project_access.enforce_task_write_window` takes the keyword
    `allow_late` (a callable asked in that case).
  - `annotations.submitted_late` (migration 201, boolean, default false): the
    late mark, set by the overlay (its auto-submit or `on_annotation_created`),
    never by the platform; `created_at` is when it was handed in. In
    `AnnotationResponse` (read-only, clients cannot set it), the annotation
    export and both imports. `annotation_submission.persist_submission` takes
    the keyword `submitted_late` (None keeps the row's mark, false on a new
    row).
  - GET `/projects/{id}/tasks/{task_id}/timer-status` (overlay) may answer a
    top-level `late_submission_open: true`: `LabelingInterface` then keeps a
    closed task writable (editor, drafts, manual submit) with a late notice.
    It waits for the status before it mounts the editor wherever the status
    decides the page (strict timer, closed window). It falls back to the
    plain flow only on a 404; a 5xx or a network error is retried after 1, 2
    and 4 s, and a strict-timer project then shows a retry screen instead of
    starting the timer.
  - The strict auto-submit (`onAutoSubmit` of the `TimerIntegration` slot)
    retries `createAnnotation` after 1, 2 and 4 s on a 5xx or a network
    error, takes a 409 `timer_completed` / `timer_expired` as handed in by
    the server, and otherwise flushes `saveDraft` once before the time-over
    screen, which shows the handed-in text read-only.
  - Frontend: `@/lib/api/transientRetry` (`withTransientRetry`,
    `isTransientApiError`, `apiErrorStatus`, `TRANSIENT_RETRY_DELAYS_MS`),
    `@/components/shared/LateSubmissionBadge` (`submittedAt`; catalog keys
    `shared.lateSubmission.*`), shown by `TaskAnnotationComparisonModal`, and
    `@/components/projects/AccessWindowTimeWarning` (`accessWindowTimeProblem`,
    `PAUSE_MARGIN_SECONDS`): the settings warning when a window leaves too
    little room for the time limit, shown only while the `TimerIntegration`
    slot is filled. `AccessWindowFields` takes `timeLimitSeconds` and
    `strictTimer`; `TaskScheduleProjectDefaults` carries
    `strict_timer_enabled`. `Annotation.submitted_late` in the frontend types.

2.136 (2026-12-23): a grading on submit by a slow model runs on the slow lane,
and timed-out gradings and batch cells are retried.
  - `celery_queues.SLOW_GRADING_TASK` (`tasks.run_single_sample_evaluation_slow`,
    on its own queue `slow_grading` with the evaluation queue's 3300/3600 s
    limits, consumed by the bulk pool before `evaluation` so it never waits
    behind a batch chord; `acks_late`, so a grading killed with its worker
    comes back, and a message whose run has finished grades nothing): the
    same grading body as
    `tasks.run_single_sample_evaluation`, so a judge's calls follow the
    model's own request timeout (up to `MAX_REQUEST_TIMEOUT_SECONDS`) and the
    longest streamed answer instead of the quick lane's 390 s. The quick task
    hands a grading the quick lane cannot hold to it under the same run id,
    so a dispatcher that still sends the quick task (the overlay's
    `/immediate` endpoint) keeps working; calling the helpers below skips
    that hop.
  - `immediate_eval_dispatch.grading_lane(db, project_id, annotation,
    configs) -> (lane, reason)` and `grading_task(lane)`: the slow lane when a
    judge is a custom model whose `request_timeout_seconds` exceeds
    `quick_lane_call_seconds()`, or when the answer's last grading timed out.
    `ensure_immediate_evaluation_outcome` dispatches on it and stamps
    `eval_metadata.lane` (`quick` / `slow`) and `slow_lane_reason`.
  - `eval_metadata.timed_out` on a finished grading that ran into a time
    limit. `tasks.regrade_timed_out_grading` (queue `interactive`, trigger
    `timeout_retry`) grades the answer again on the slow lane: at once after a
    quick-lane timeout, ten minutes after a slow-lane one. The hourly sweep
    retries on the slow lane too and stops once `SLOW_LANE_MAX_TIMEOUTS` (2)
    slow gradings of the answer timed out (`slow_lane_timeout_counts`).
    `grading_retry_state` then answers `exhausted` with reason
    `model_timeout`, and `retrying` with that reason while a retry is due.
    A partly graded answer whose last grading timed out grades again only
    the configs still without a grade (`timed_out_configs(db, project_id,
    annotation, configs)`, `ungraded_configs`), and `scan_ungraded` lists it as a candidate.
  - `immediate_eval_dispatch.reap_lost_immediate_runs(db)`, run by the
    hourly sweep first: an immediate run still in flight past its lane's hard
    limit plus five minutes since the worker stamped
    `eval_metadata.grading_started_at` is failed with `timed_out` and
    `worker_lost`, so the sweep grades the answer again on the slow lane.
    The sweep's result counts them as `lost`.
  - Batch cells (`tasks.evaluate_generation_cell` / `evaluate_annotation_cell`)
    retry the judge calls that timed out, after 60 s and then 300 s, with the
    new keyword `retry_pairs`; the run counts them in
    `eval_metadata.timeout_retries` (`cells`, `pending`, `recovered`,
    `failed`), which `GET /api/evaluations/run/results/project/{project_id}` returns as
    `timeout_retries`.
  - `ai_services.call_deadline` now holds `custom_model_request_timeout`, its
    bounds (`DEFAULT_`/`MIN_`/`MAX_REQUEST_TIMEOUT_SECONDS`, still importable
    from `openai_compatible_service`) and `is_timeout_error(error_type,
    message)`.
  - The `eval_metadata` keys and values are importable as
    `immediate_eval_dispatch.LANE_KEY`, `LANE_QUICK`, `LANE_SLOW` and
    `SLOW_LANE_REASON_KEY`. In the frontend, `ImmediateEvaluationData.lane`
    (`quick` / `slow`) carries the lane an endpoint reports, and
    `pollImmediateEvaluation` stops polling a `slow` grading after the first
    poll and returns it still pending with the message
    `evaluation.api.slowLane` (the "grade received" notification follows).

2.137 (2026-12-23): contributors contribute, admins administer. A CONTRIBUTOR
reads an organization project in full (reference solutions included),
annotates and grades it; everything else about the project is for its
admins: superadmins, its effective ORG_ADMINs (org admins, the Admin of an
attachment's group, ORG_ADMIN-level staff of an LMS-linked private exam) and
its creator only where no organization shares it by hand (a private project,
or one with only LMS-linking attachments).
  - `services.project_access`: `check_user_can_administer_project` /
    `check_user_can_administer_project_async` (by project id),
    `user_administers_project` / `user_administers_project_async` (for a
    loaded row), `creator_administers`, `creator_role_on_project`,
    `project_has_manual_attachment(_async)`, `ADMIN_ROLES`,
    `can_export_project_data(_async)` (data exports: the admin rule) and the
    `ProjectRoles(role, can_edit, can_administer)` rows of
    `resolve_project_roles_batch_async` (formerly 2-tuples).
  - Unchanged in meaning: `check_user_can_edit_project(_async)` is the
    contribute check (grading, full-content reads, the editor exemptions of
    the windows and the SEB gate). Overlays switch their settings and setup
    endpoints to the admin check themselves.
  - `get_effective_project_role(_async)`: the creator is ORG_ADMIN only where
    `creator_administers` holds; on an organization project they get their
    attachment role, at least CONTRIBUTOR. `check_user_can_edit_task_data`
    is the admin check.
  - `require_project_access(min_role="admin")` in
    `routers/projects/deps.py`; `auth_service` decides `PROJECT_EDIT`,
    `PROJECT_DELETE` and `PROJECT_CREATE` with the admin check.
  - `ProjectResponse.can_administer` next to `can_edit`; frontend
    `Project.can_administer` and `canAdministerProject(user, project)` in
    `@/utils/permissions`; `groupScope.PROJECT_CREATOR_ROLES` is ORG_ADMIN
    only.
  - Admin-only from now on: organization project creation (org-wide: org
    ORG_ADMIN; in a group: its Admin), the project PATCH and visibility,
    evaluation config, grading sheets, questionnaires, variant designs,
    analysis runs, lookups and frame hashes, starting (and resuming or
    retrying) generation and evaluation runs, imports, data exports and the
    analysis frame download, task edits, metadata, bulk task writes and
    archiving, assignments, share links and their roster, reports, and
    withdrawing someone else's submission.

2.138 (2026-12-31): a claim lease and the last send attempt on each grade
sync row, for the overlay's grade-push worker.
  - Migration 202 adds three nullable columns to `lti_grade_syncs`, on
    `LtiGradeSync` and `LtiGradeSyncRead`: `claimed_at` (set when a worker
    takes the row, so a second worker skips it until the lease runs out),
    `attempt_at` (the AGS timestamp of the last send attempt, reused on a
    resend so a retry after an unknown outcome is an idempotent re-post) and
    `attempt_hash` (the hash of the payload that attempt carried). Only the
    overlay sets them; the platform never writes them.

2.139 (2026-12-31): an authenticated request takes connections from one
database pool only, and no `async def` route runs sync session I/O on the
event loop.

  - `require_user`, `get_current_user` and `optional_user` are `async def`
    dependencies that take both request sessions (`get_db` and
    `get_async_db`; neither opens a connection before its first query). The
    lookup runs on the session the route itself uses
    (`auth_module.dependencies.request_db_lane`): a route on `get_async_db`,
    or on no database at all, is authenticated on the event loop through its
    `AsyncSession`; a route that takes `get_db` and not `get_async_db`, as
    before, in a worker thread through its sync session. The read
    transaction of the lookup is still ended before the handler runs, on
    either lane. `require_superadmin` is `async def` too.
  - Sync callers that resolved the caller by hand use the new
    `auth_module.require_user_sync(request, db)` and
    `auth_module.get_current_user_sync(request, db)` (the former bodies, on
    a sync session). Calling `require_user(request, db)` directly now
    returns a coroutine.
  - `auth_module.auth_dependency` marks an overlay's own dependency that
    wraps `require_user` and takes a session only for the lookup, so that
    session does not count as the route's database.
  - Test setups: an app that overrides `get_db` but not `get_async_db` (the
    `client` fixture with `test_db`) keeps the sync lookup on every route,
    so a caller seeded in the sync test transaction is found as before.
    With `async_test_client` and a user seeded in `async_test_db`, async
    routes now authenticate without a `require_user` override.
  - `app.core.async_route_guard` (stdlib only): `find_blocking_async_routes(paths)`
    returns every `async def` route under `paths` that uses a
    `Depends(get_db)` session on the event loop (other than handing it to
    `run_in_threadpool`/`asyncio.to_thread`/`anyio.to_thread.run_sync` or
    `release_db_sessions`) or opens `SessionLocal()`/`get_db()` there; a
    `# sync-db-ok: <reason>` comment accepts one use. The platform runs it
    in `tests/unit/test_async_route_guard.py` and the Python Lint job;
    overlays run the same check on their packages, for example
    `assert find_blocking_async_routes(["benger_extended"]) == []`, or
    `python services/api/app/core/async_route_guard.py <path>`.
  - `database.run_sync_on_session(db, fn, *args, **kwargs)` runs a sync-only
    service on the request's `AsyncSession` connection (`run_sync`, rolled
    back when `fn` raises), the replacement for a `SessionLocal()` in a
    worker thread inside an async route. `run_sync` runs `fn` on the event
    loop thread, so it suits services that do database I/O only; a service
    with other blocking I/O (Redis, the Celery broker, as the notification
    helpers have) stays on its own `SessionLocal()` in a worker thread.
  - `database.keep_loaded_on_commit(db)` (context manager) and
    `database.commit_keeping_loaded(db)`: commit a sync session without
    expiring its loaded objects, so reading them afterwards, for example in
    a mail call after the commit ran in a worker thread, needs no refresh
    SELECT and leaves no transaction open.
  - `services.usage_limits.enforce_bearer_rate_limit_async`, the event-loop
    twin of `enforce_bearer_rate_limit`.
  - `services.project_access.websocket_may_watch_project(db, user_id,
    project_id)`, the websocket progress channels' access check (sync, for a
    worker thread; closes `db`).

- 2.140: `benger_shared`, the stable extension API (services/shared/benger_shared/):
  one lazy namespace for the primitives overlays build on, whatever module
  holds them inside the platform. It exports every mapped class and enum
  that `models`, `project_models` and `report_models` define (looked up in
  that order, so one name configures every mapper; their other functions
  and constants are internal), the schema helpers the overlays use
  (`project_not_deleted`, `project_is_deleted`, `project_listable`,
  `project_is_wizard_draft`, `attach_ocr_job_to_user`,
  `PENDING_UPLOAD_OPEN_STATUSES`), the database sessions
  (`get_db`, `get_async_db`, `SessionLocal`, `engine`, `Base`),
  `require_user`, the project access checks of `services.project_access`,
  the nine router helpers the extended overlay still imports from
  `routers.*` (`ProjectAccess`, `require_project_access`,
  `STUDENT_SHARE_KINDS`, `select_due_counts_by_project`,
  `resolve_user_org_for_project`, `can_manage_organization`,
  `add_existing_user`, `invite_or_reuse`, `pending_invitation`), task
  dispatch, cache, object storage, encryption, feature flags and extension
  activation, the model provider resolver, display names and
  `AnnotationWriteRejected`; each name is marked as resolving in both images
  or in the api image only. Removing or renaming a name of that surface
  needs a bump, an addition only a rewritten record; once the overlay smoke
  check is the gate (the release repository's handler, a status on every PR
  into dev and the required "Overlay Smoke" status on dev), the version
  covers only that surface, the hook keys and the registry attributes, and
  until then a bump is still needed for every platform symbol an overlay
  starts or stops importing (see the top of this page). Also:
  `project_models` imports `models` itself, so a process
  that imports only `project_models` no longer fails its first query with
  "expression 'User' failed to locate a name".
- 2.141: solution graphs on grading sheets, behind the platform flag
  `solution_graphs` (docs/features/solution-graphs.md). New table
  `task_rubric_graphs` (mapped class `TaskRubricGraph`, migration 212): the
  append-only, immutable revisions of the graph a sheet carries (contract
  `routes-v1`), with `task_rubrics.graph_revision_id` naming the current one,
  kept by a database trigger. New module `task_rubric_graphs`, exported from
  `benger_shared` (`SOLUTION_GRAPHS`, `GRAPH_CONTRACTS`, `GraphDocumentError`,
  `GraphRevisionConflict`, `graph_canonical_json`, `graph_revision_id_of`,
  `validate_graph_document`, `record_graph_revision`, `current_graph`,
  `current_graph_sync`, `graph_history`): the platform recomputes each
  revision id from the document and refuses a mismatch or a stale base.
  `task_rubric_service.create_task_rubric` and `edit_task_rubric` take
  `graph=` (the graph whose projection the given outline and penalty lines
  are), and an outline, penalty or Notenschlüssel edit of a sheet that
  carries a graph without a new graph revision is refused, as is a write
  whose revision another sheet of the task carries under another key, so a
  revision names one key per task; a graph edit of a sheet earlier edits
  replaced raises `GraphRevisionConflict` naming the last sheet of the
  chain (`successor_id`). A task may have
  a second active sheet (`status = 'second_active'`, unique per task;
  `activate_task_rubric(..., slot=2)`, `POST .../activate?slot=2`), which
  grades only where a sheet judge's `rubric_selector` says `slot: 2`; every
  reader of the task's active sheet still reads exactly one. The selector
  `rubric_selector.graph_revisions` (`{task_id: {"rubric_id": ...,
  "revision_id": ...}}`) grades with that sheet when its current graph is
  that revision, archived sheets included (a bare revision id only when
  exactly one sheet of the task carries it), and never falls back to other
  content. Sheet gradings record `details.graph_revision_id` and the key
  table they graded with (`details.grade_scale_used`,
  `details.grade_scale_sha256`; `rubric_structure.applied_grade_scale`);
  a pin entry marked `"replay": true` grades with its `grade_scale_used`
  (`details.grade_scale_replayed: true`) and pins nothing without a valid
  one; an unmarked pin grades with today's key and carries no replay flag.
  `grade_scale_drift` and `recompute_grade_scale` skip replayed grades
  (the other grades of the row are still planned) and report
  `replays_skipped`.
- 2.142: what an overlay judge with several calls per answer needs from the
  platform (the rubric overlay's two-pass judge on a solution graph). New
  worker module `ml_evaluation.judge_calls`: `judge_for` (a judge from an
  inline judge's `compute` settings), `structured_call` (one strict-JSON
  call with the judge's model, sampling settings, rate-limit and timeout
  retries, one doubled budget after a cut-off answer, capped at the model's
  output limit and retried once at the limit the provider states when it is
  refused, and one more attempt after an answer that is no JSON object),
  `binary_sheet_judgment` (today's
  binary requirement judge on a sheet given as its checklist spec and text,
  on a copy of the judge), `quote_verifier` (the evidence check over one
  answer) and `CallLedger` (every call of a judgment with role, usage, cost
  and outcome; its `call_metadata` sums them for the row). Inline judges
  (`evaluation/inline_judges.py`) may provide `aggregate(results, *,
  requested)`: the platform then runs `compute` `metric_parameters.aggregated_runs`
  times (1 to 5) on the same answer, concurrently and each in a copy of the
  caller's context, passes `run_index`, `seed` (the seed the platform
  resolved for the judge) and `max_output_tokens` (the judge model's
  recorded output limit) to a `compute` that takes them, and
  stores one row from the aggregate, in the bulk cells and on submit alike
  (`evaluation.judge_evaluator.evaluate_inline_judge_single`, which also
  builds the judge through the extracted `build_immediate_judge`); a judge
  without `aggregate` keeps one call and its own `evaluate_single`. A cost
  profile (`judge_cost_profiles`) of such a judge covers all its calls.
  `resolve_inline_judge` asks every active package's `get_inline_judge` in
  load order and takes the first judge that is not None, so several
  overlays can ship inline judges for different metrics.
- 2.143: the operations of live grading on a solution graph. An inline
  sheet judge (`evaluation/inline_judges.py`) now gets the key table the
  platform grades it with (`grade_scale`, `sheet_grade_scale`: the exam's key
  over the sheet's, or on a replay the recorded table) and the project's live
  grading mode (`grading_mode`), when its `compute` takes them, and its row
  records the sheet, graph revision and what `compute` received of the key
  table and (on a graph sheet) the mode in the metric's `details`
  (`rubric_id`, `graph_revision_id`, `grade_scale_used`, `grading_mode`), so
  it can be replayed;
  `inline_judge_row` takes `metric`, `project_config` and `grading_mode`. New
  shared module `live_grading_mode`: `evaluation_config.live_grading_mode`
  (`two_pass`, the default, or `one_pass`, the registered fallback on the
  graph's one-layer projection), validated by both writers and recorded in
  the server-owned `live_grading_mode_history`. New worker modules
  `evaluation.grading_load` (the load-test harness: nearest-rank percentiles,
  a worker-slot pool, the submit-to-grade latencies of a project, and
  `required_slots`) and `evaluation.grading_replay` (regrade stored
  sheet-judge rows under their replay pins and compare, writing nothing),
  with the scripts `services/workers/scripts/load_test_live_grading.py` and
  `replay_gradings.py`. Also: the workers stored naive local times into
  timestamp columns (`completed_at`, `started_at`, `created_at` of
  evaluation runs, judge runs and generations), off by the host's UTC offset
  on a worker not running on UTC; they store UTC now. And
  `rubric_penalties.decisions_from_runs`: penalty decisions from the
  triggers of repeated runs (`{line key: {triggered, quote, quote_valid}}`
  per run, None for a failed run): a line counts when at least two of the
  requested runs trigger it with a verified quote; a counted `fixed` line a
  person approved in advance for automatic practice grades is confirmed in
  the approver's name, every other one stays a proposal that deducts
  nothing.
- 2.144: three gaps of the solution graph store (`task_rubric_graphs`,
  migration 214). Each revision row records the sheet's own key
  (`grade_scale`, NULL for none; filled for the rows written before), and
  `change` has two new values. `rekeyed`: a key change of a sheet that
  carries a graph no longer needs a new revision (`edit_task_rubric` no
  longer raises `GRAPH_BACKED_EDIT` for it) and records the current
  revision again under the new key, on the clone when the sheet has graded
  answers, so every grading keeps the sheet and key it was graded with.
  `reimported`: `record_graph_revision(..., change="reimported")`,
  `check_graph_base(..., change=...)` and
  `edit_task_rubric(..., graph_change="reimported")` record a new base
  that names no parent after the first revision (the outline changed
  outside the graph); `task_rubric_graphs.CHANGE_REIMPORTED`,
  `CHANGE_REKEYED` and `WRITER_CHANGES` name them. A
  revision now names one key among the task's sheets that are not
  archived (before: all of them; `task_rubric_graphs.check_revision_key`,
  `revision_key_conflict`, `revision_key_conflict_message`,
  `reactivation_key_conflict_message`), and
  `activate_task_rubric` refuses to make an archived sheet live again when
  a live sheet carries its revision under another key
  (`RubricValidationError` with
  `reactivation_key_conflict_message`: it names the
  live sheet and says to archive it or match its key; 422 on the activate
  route); a write refused by the key rule says to archive the live sheet
  or record a new revision (`revision_key_conflict_message`). A key
  change of a sheet an edit already replaced answers 409 on
  `PUT /api/projects/{id}/task-rubrics/{rubric_id}` (before: 422
  `GRAPH_BACKED_EDIT` for a key change) with the detail `code`
  (`graph_revision_conflict`), `rubric_id`, `successor_id`,
  `current_revision` and `message`.
  And the projection is enforced: a new
  revision through `edit_task_rubric` needs `structure` and `penalties`
  (`None` for none) in the same call, else `RubricValidationError` with
  `task_rubric_service.GRAPH_PROJECTION_MISSING`. The graph summaries of
  the platform routes carry `grade_scale`.
- 2.145: the ready judge of a grading on submit. An overlay judge hook that
  names an `ai_service` parameter (the Falllösung compute hook from
  `get_falloesung_compute_fn`, and an inline judge's `evaluate_single`;
  `evaluation/inline_judges.py`, "Ready judge") receives the judge's AI
  service with the caller's key resolved by the platform
  (`evaluation.orchestration.ready_judge_service`, the resolution of the
  platform's own judges), and the session with no transaction open. No key
  is the platform's `auth` error row, and the hook is not called. A hook
  that takes only `**kwargs`, or no `ai_service`, is called as before and
  resolves its key itself. New shared module `session_transactions`
  (`end_transaction`): commit a session's read transaction and keep the
  loaded rows readable, before a call outside the database.
