"""Tests for the extension point architecture (community edition behavior)."""

import importlib
import sys
from unittest.mock import MagicMock

import pytest


class TestExtensionLoader:
    """Test that extensions.py works correctly without benger_extended installed."""

    def test_load_extended_returns_false_without_package(self):
        """Community edition: load_extended returns False when package missing."""
        # Ensure benger_extended is not importable for this test
        if "benger_extended" in sys.modules:
            del sys.modules["benger_extended"]

        # Re-import to reset state
        import extensions
        importlib.reload(extensions)

        # Temporarily hide benger_extended
        original = sys.modules.get("benger_extended")
        sys.modules["benger_extended"] = None  # type: ignore

        try:
            importlib.reload(extensions)
            result = extensions.load_extended()
            assert result is False
        finally:
            if original:
                sys.modules["benger_extended"] = original
            else:
                sys.modules.pop("benger_extended", None)

    def test_on_annotation_created_noop_without_package(self):
        """Community edition: on_annotation_created is a no-op."""
        from extensions import on_annotation_created

        # Should not raise even with None db
        on_annotation_created(None, "task-1", "user-1", "ann-1", "proj-1")

    def test_on_draft_saved_noop_without_package(self):
        """Community edition: on_draft_saved is a no-op."""
        from extensions import on_draft_saved

        # Should not raise even with None db
        on_draft_saved(None, "task-1", "user-1", "proj-1", [])

    def test_after_user_signup_noop_without_package(self):
        """Community edition: after_user_signup is a no-op (no Vertretbar)."""
        from extensions import after_user_signup

        # Should not raise even with None db and a vertretbar-looking context.
        after_user_signup(None, object(), {"host": "vertretbar.net"})

    def test_after_user_login_noop_without_package(self):
        """Community edition: after_user_login is a no-op (no Vertretbar)."""
        from extensions import after_user_login

        # Should not raise even with None db and a vertretbar-looking context.
        after_user_login(None, object(), {"host": "vertretbar.net"})

    def test_core_api_version_defined(self):
        """CORE_API_VERSION is defined and is a string."""
        from extensions import CORE_API_VERSION

        assert isinstance(CORE_API_VERSION, str)
        # Bumped in lockstep with benger-extended's COMPATIBLE_CORE_VERSIONS.
        # 2.8 adds task_rubrics + llm_judge_rubric (Bewertungsbogen).
        # 2.9 adds the participant access tier + share governance helpers
        # (get_project_access_tier, check_user_can_manage_shares).
        # 2.10 adds org_resolution + project_consumers + the
        # org_billing_authorized consumer-inheritance flag.
        # 2.11 adds organization groups (shared/org_groups,
        # ProjectOrganization.group_id, group-scoped org API keys).
        # 2.12 adds the grading_feedback table + project_models.GradingFeedback
        # (solver thumbs/comment feedback on LLM and human gradings).
        # 2.13 adds task_rubrics.structure / grade_scale (float total_points),
        # shared rubric_structure + task_rubric_service, task-rubrics writes +
        # the stateless parse route, rubric grade points in the judge and
        # optional generator keys on llm_judge_rubric configs.
        # 2.14 adds the shared ``grade_scale_history`` module — the one audit
        # trail both writers of evaluation_config.grade_scale append through
        # (the extended exam router imports it at module level).
        # 2.15 REMOVES the Falllösung judge's prompt versioning: the bulk
        # fan-out no longer forwards ``metric_parameters.prompt_version`` (the
        # extended compute hook no longer takes it) and migration 101 strips
        # the dead key from stored evaluation configs. One judge prompt, one
        # Notenschlüssel, for every exam. It also widens the rubric importer
        # to .csv/.md/.json and adds ``rubric_import.rubric_document_text``,
        # which the extended AI-structuring fallback reads its document with.
        # 2.16 is the Bewertungsbogen fix train: model_defaults.DEFAULT_JUDGE_MODEL_ID,
        # eval_field_classification.bare_field_name / same_field /
        # unprefixed_is_human (migration 102), the evidence-quoted rubric
        # judge and import_jobs.organization_id (migration 103).
        # 2.17 adds rubric_structure.order_criteria_keys,
        # model_defaults.RUBRIC_JUDGE_MAX_TOKENS / METRIC_MAX_TOKENS_FLOOR and
        # creator access to an unattached project under a foreign org context
        # (the extended task-rubric reads route to the platform endpoints).
        # 2.18 adds the evaluation_received_* notification types and
        # notify_evaluation_received (the extended grade endpoints call it).
        # 2.19 adds the attempted access tier (TIER_ATTEMPTED,
        # user_attempted_project / get_attempted_project_ids, the tier= kwarg
        # of enforce_project_read_window) the extended student reads honour.
        # 2.20 adds the LMS self-service schema (migrations 105/106),
        # public_hosts / user_display / auth_module.org_scope, the five LTI
        # API hooks and the 4-tuple grading dispatch policy with block runs.
        # The full per-version log lives in docs/core-api-changelog.md.
        # 2.21 makes project read access context-free (every membership
        # counts), adds ProjectResponse.can_edit and the per-row roles.
        # 2.22 retires the selected organization: the creation target and
        # the model-list scope travel in the request, the org context
        # middleware is gone.
        # 2.23 removes the inert selected-organization parameter from the
        # access helpers and its request-header reader.
        # 2.24 drops the project_members table and ProjectMember model.
        # 2.25 adds the Safe Exam Browser columns, verifier and guards.
        # 2.26 adds the monitoring hooks (configure_app, on_ops_event).
        # 2.27 moves the feature flag system to extended (state + targets
        # schema stays here, /api/feature-flags router removed).
        # 2.28 gives every group membership its own role (group_role on
        # invitations, attachment_role in org_groups).
        # 2.29 binds LTI resource links to single tasks (task_id) and limits
        # the linked-exam import block to whole-exam links.
        # 2.30 adds uploaded solution files (submission_files) and the shared
        # persist_annotation_submission helper.
        # 2.32 adds users.exam_bundesland + users.onboarding_state, PUT
        # /auth/me/onboarding and the GlobalOnboarding slot.
        # 2.35 adds the task_grade_summaries_for_user hook (per-row result
        # on "Meine Aufgaben").
        # 2.36 adds task_work_presence (migration 117), the writing-presence
        # reporter and the project-editor-actions / ProjectLivePage slots.
        # 2.37 adds the N-package extension registry (BENGER_EXTENSIONS,
        # REQUIRES_EXTENSIONS, HOOK_SPECS, include_extension_routers).
        # 2.38 adds the shared translation catalog (fr locale).
        # 2.39 adds the state-specific exam interface (exam-layout mode
        # "state", ExamChrome host hand-off).
        # 2.40 adds korrektur_reservations (migration 119).
        # 2.41 adds jurisdictions, wizard project types and inline judges.
        # 2.42 moves the flag engine to the platform and adds the runtime
        # master flags extension.<id> with HOOK_GATING / UNGATED_ROUTES.
        # 2.43 moves margin notes to the overlay (get_judge_notes).
        # 2.44 adds the korrektur_feedback human metric (migration 122).
        # 2.45 opens the full API to access keys (key_routes, key gate).
        # 2.46 adds the before_annotation_write hook (exam timer on writes).
        # 2.48 adds handwritten solution uploads (submission_ocr_jobs,
        # provider attachments, shared.page_documents).
        # 2.49 adds pending_submission_uploads, the after_invitation_accepted
        # hook and the reusable invitation helpers.
        # 2.50 adds exam tools (projects.exam_tools, tool providers, the
        # ExamToolDock / project-exam-tools / OrgToolProvidersPanel slots).
        # 2.53 adds rubric_generation_jobs, the rubric check step
        # (rubric_review_required, task_rubric_review_events) and app_version.
        # 2.54 adds the exam readiness seams (get_exam_open_block_fn, held
        # sheet judges, dispatch_waiting_gradings).
        # 2.55 adds creation-wizard drafts (projects.is_wizard_draft,
        # project_wizard_drafts, project_listable, the draft key scope).
        # 2.56 adds the generation system key (system_profile,
        # response_metadata.system) and the enable_thinking knob.
        # 2.57 adds the compliance records (assessments, suite runs and
        # findings, migration 145, shared compliance_records).
        # 2.58 adds metadata.retryable on every provider's error response
        # (base_service.classify_retryable).
        # 2.59 adds variant designs (variant_designs, the derived task
        # columns and their guards, meta.variant as a reserved key).
        # 2.60 adds per-slot label configs (<Repeater>, label_config_repeater,
        # task_data on the response parser and the schema generator).
        # 2.61 adds the generation request record and answer-format options
        # (request_capture, generation_fidelity, provider continuation).
        # 2.62 adds the analysis engine (shared/analysis, analysis_runs,
        # analysis_estimates, the analysis queue and routes).
        # 2.63 adds import provenance and idempotent re-import
        # (import_provenance, the import_jobs provenance columns).
        # 2.64 adds the analysis results page and the compliance slots
        # (ComplianceDashboard, AssessmentDetail, AnalysisRunFindings).
        # 2.65 adds the analysis estimator extensions, slot and cross-project
        # frames and lookup tables (analysis_lookup_tables, resolved_inputs).
        # 2.66 adds codes (coder plugins via register_coders, text pattern
        # sets, coding projects and code validations, the text_pattern metric).
        # 2.67 adds analysis_count on projects, reports and the dashboard,
        # the dashboard's corrected count keys and GET /api/runs?type=analysis.
        # 2.68 adds inter-annotator agreement per control (the
        # annotator-agreement route, the snapshot's annotator_agreement and
        # show_agreement, section visibility applied on read).
        # 2.69 moves analysis runs onto the evaluations page (result type,
        # /evaluations/analysis/[runId], path helpers, interval rows) and
        # renders AnalysisRunFindings in two hosts.
        # 2.70 adds the report's data, generation, human evaluation and
        # reproducibility sections, snapshot_sha256 and report authorship
        # for project owners and org admins.
        # 2.71 adds analysis plans (evaluation_config.analysis_plans, checked
        # and hashed on save) and the Analyses part of the Evaluation card.
        # 2.72 adds the report's Analyses section (member-only runs, the
        # report analysis-runs route, frame models and fit references).
        # 2.73 adds the shared variant and analysis views (variant unit
        # routes, the request hash check, profile, distribution, strength,
        # unit, request and design components).
        # 2.74 adds the agreement and validity views (code validations of a
        # project's answers, the snapshot's analyses.code_validations).
        # 2.75 adds the platform flags variant_experiments and
        # compliance_records and moves the reserved key to meta.benger_variant
        # (migration 151).
        # 2.76 adds the optional hook key evaluation_method_selection.
        # 2.77 adds presetNameKeys / localizedEvalConfigName and stops
        # mapping and serving projects.is_published (migration 153 gives it
        # a server default; the drop follows in a later release).
        # 2.78 adds korrektur_comments.highlight_field (migration 154), the
        # sheet parser's declared_total and the own-scale grade key rule.
        # 2.79 adds metric_filters.row_awaits_release (no grading notice for
        # held-back drafts) and the ProjectReleaseReviewPage slot route.
        # 2.80 adds the withdrawal of a submission (migration 156, the hook
        # keys before_annotation_withdraw and on_annotation_withdrawn).
        # 2.81 adds sheet judges beyond llm_judge_rubric (use_task_rubric,
        # task_rubric for inline judges) and structure.placement.
        # 2.82 adds table_grid / ooxml, submission_files.purpose and
        # task_evaluation_id, upload_batches and stored_files (migration 157).
        # 2.83 adds the peer review grant (projects.peer_review_enabled,
        # services.peer_review, the korrektur_peer feedback-only run and the
        # peer_feedback_received notice, migration 158).
        # 2.84 adds grading_basis (outdated gradings, register_grading_basis),
        # re-grade runs (outdated_only, regrade drafts) and the generalised
        # release predicates in metric_filters.
        # 2.85 adds annotations.original_result (migration 159), the author's
        # result before a review replaced it in place.
        # 2.86 adds the shared frontend pieces ProjectBreadcrumb,
        # ProjectPageHeader, ItemStepper, the ARIA Tabs, the info Badge and
        # getContrastColor.
        # 2.87 adds the DynamicAnnotationInterface prop hostOwnsSubmit.
        # 2.88 adds SelectionActions and the project-evaluation-grading-section slot.
        # 2.89 adds SettingsGroup, the settingRisk registry, useAutoSave and
        # the project-settings-annotation-work slot.
        # 2.90 adds model_availability (InactiveModelError,
        # inactive_models_message, inactive_official_model_ids and
        # inactive_official_model_ids_async).
        # 2.91 adds project questionnaires (QuestionnairePrompt,
        # BeforeTaskQuestionnaireGate, before_task_questionnaire_pending).
        # 2.92 adds grading_review_events (GradingReviewEvent) and the held
        # grading on submit (grading_basis.holds_first_grading, held_review).
        # 2.93 adds BeforeTaskQuestionnaireError, the before-task phase
        # 'error' with retry and recheck, and the TimerIntegration prop
        # onBeforeTaskQuestionnairePending.
        # 2.94 adds the MetricEditorProps hooks onDraftChange and
        # onSaveTransform.
        # 2.95 adds the compliance-owned project-page slot
        # ProjectAssessmentPanel.
        # 2.96 adds who attested a compliance assessment (attested_by,
        # attested_by_key_id, transition_assessment's actor_id/actor_key_id).
        # 2.97 moves the people of grading_review_events into person columns
        # (split_review_people, GRADING_REVIEW_PERSON_COLUMNS,
        # GRADING_REVIEW_EVENT_NULLABLE_LINKS).
        # 2.99 drops the extended tasks.* names from the platform's routing
        # table: every extension routes the tasks it registers itself.
        # 2.100 (after 2.99; the minor is an integer) adds projects.grading_release_mode (grading_basis release
        # modes) and the current-grading rule that never picks a draft
        # (current_scores.pick_cells, mirror review_status / has_result).
        # 2.101 adds task_evaluations.grading_origin: a plain batch row only
        # fills a gap (current_scores.gap_fill_only, sql_current_rank_order's
        # gap_fill_col), and an immediate project's re-grade is released at
        # write time (grading_basis.regrade_release_review).
        # 2.102 adds the Falllösung and feedback judge token floors
        # (model_defaults.FALLOESUNG_JUDGE_MAX_TOKENS and friends).
        # 2.103 lets a review project's gap fill be released by the teacher
        # (evaluation_methods.gap_filling_row_ids) and adds
        # grading_basis.register_release_value.
        # 2.104 is the platform cleanup: overlay-facing shims removed, hook
        # order is the load order, a master flag is off without
        # DEFAULT_RUNTIME_STATE, worker_attr_gating raises for an unlisted
        # getter and public_api_enabled is an optional hook key.
        # 2.105 adds the real-name switches of orgs and groups
        # (real_name_access, member_privacy.real_name_access, NameMask.switch_ids).
        # 2.106 gives the overlay's platform imports public homes
        # (services.project_access, auth_module.auth_cookies session helpers).
        # 2.107 runs semantic metrics on submit on the evaluation lane
        # (tasks.run_single_sample_heavy_metrics), adds the selector
        # immediate_eval_dispatch.immediate_configs, the row-score reader
        # metric_values.row_score and annotation_submission.tasks_closed_to.
        # 2.108 adds the provider-call deadline of a worker task
        # (ai_services.call_deadline.remaining_seconds).
        # 2.109 gives a new project's first grading-sheet method the 40 % key
        # (rubric_structure.with_sheet_default_grade_scale and its marker).
        # 2.110 lets a new project's Falllösung method hold the 40 % key back
        # only once it graded something (task_rubric_service.
        # sheet_default_grade_scale).
        # 2.111 adds the flag state everyone_except and the platform flag
        # leaderboards (feature_flags.deps.require_leaderboards).
        # 2.112 adds the wizard's evaluation-methods edit hook
        # (registerWizardEvaluationEditHook) and the wizard state on the
        # ProjectWizardRubricEntry slot.
        # 2.113 adds task_rubric_resolution.pick_grading_rubric (an unchecked
        # sheet no longer keeps an answer from its grade) and the project
        # page's editor notice slot.
        # 2.114 adds the korrektur_frei human metric (migration 177).
        # 2.115 adds projects.human_grade_release_mode (migration 178), the
        # release mode of the grades saved in the Korrektur.
        # 2.116 adds ml_evaluation.grading_provenance.grading_code (the code
        # that graded a judge row).
        # 2.117 adds the explicit Korrektur comment/reply edited_at timestamp.
        # 2.118 makes the semantic and factuality metrics batch only
        # (metric_filters.BATCH_ONLY_METRICS), retires the evaluation lane of a
        # grading on submit and refuses the historical word_mover_legacy.
        # 2.119 scores BERTScore and Semantic Similarity on the stored cased
        # text and relabels the lowercased results (migration 184).
        # 2.120 computes FactCC, QAGS and Coherence as their papers define,
        # adds SummaC-ZS and relabels the earlier results (migration 185).
        # 2.121 adds the organisation's runnable custom models
        # (custom_model_key_resolution), a judge fallback for overlays.
        # 2.122 exports the frontend request options (timeoutMs,
        # retryUnavailable) and their timeouts from @/lib/api.
        # 2.123 adds the optional hook key sample_row_annotations (the
        # samples endpoint's row ``extensions``) and the row argument of
        # the frontend metric cell renderers.
        # 2.124 adds the grading sheet versions (task_rubric_versions,
        # migration 190) and task_rubric_service.set_rubric_actor.
        # 2.125 adds tasks.title (migration 191), the task_labels module and
        # PATCH /api/projects/{project_id}/tasks/{task_id}.
        # 2.126 gives the cohort leaderboard a task filter and every
        # submitter, with an opt-in {leaderboard, total, tasks} response
        # (include_tasks=true or task_id).
        # 2.127 matches wizard rows to draft tasks by a stable row id and
        # sets a task's sheets aside only when its data changed.
        # 2.128 adds the penalty lines of grading sheets
        # (task_rubrics.penalties, migration 192) and the shared module
        # rubric_penalties.
        # 2.129 adds per-task schedules: the task window guards in
        # services.project_access and the effective-window helpers in
        # project_window.
        # 2.130 asks the exam readiness hook per task (keyword task_id) in
        # projects with own task windows.
        # 2.131 adds the project page slot project-evaluation-rubric-section,
        # projects.enable_questionnaires and the frontend module
        # components/projects/projectSections.
        # 2.132 adds multi-turn tool calling to the model services
        # (ai_services.tool_calls, generate(tools=...)).
        # 2.133 lists content that has not opened yet as locked entries:
        # the shared LockedBadge, formatOpeningTime and the locked / opens_at
        # fields of the project list and my-tasks rows.
        # 2.134 prepares a further overlay next to the existing ones:
        # LEGACY_ROUTES with the shipped manifest, dependency-aware
        # activation, the rubric overlay's pin pair and frontend manifest
        # entry, the generic judge/key/label helpers and the exam answer
        # primitives.
        # 2.135 lets an exam timer session hand in after the window closed:
        # the allows_late_submission hook, annotations.submitted_late and
        # the frontend LateSubmissionBadge.
        # 2.136 grades on submit by a slow model on the slow lane
        # (SLOW_GRADING_TASK, grading_lane) and retries timed-out gradings
        # and batch cells.
        # 2.137 splits project administration from contributing: the admin
        # check (check_user_can_administer_project and friends), the
        # can_administer response field and min_role="admin".
        # 2.138 adds the grade push claim lease and send-attempt columns
        # (lti_grade_syncs.claimed_at, attempt_at, attempt_hash).
        # 2.139 reads the caller through the session the route uses
        # (require_user_sync / get_current_user_sync, auth_dependency) and
        # adds the async route guard (app.core.async_route_guard).
        # 2.140 adds benger_shared, the stable extension API
        # (services/shared/benger_shared/surface.json records the surface);
        # removing or renaming one of its names needs a bump, an addition
        # does not. Until the overlay smoke check
        # is the gate, so does every platform symbol an overlay starts or
        # stops importing; after that, only it, the hook keys and the
        # registry attributes.
        # 2.145 hands an overlay judge hook that names ``ai_service`` the
        # judge's service with the key resolved by the platform.
        assert CORE_API_VERSION == "2.145"

    def test_tasks_with_feedback_for_user_empty_without_package(self):
        """Community edition: no human-feedback workflow -> empty set."""
        from extensions import tasks_with_feedback_for_user

        assert tasks_with_feedback_for_user(None, "p", "u", ["t1"]) == set()
        assert tasks_with_feedback_for_user(None, "p", "u", []) == set()

    def test_tasks_with_evaluation_for_user_empty_without_package(self):
        """Community edition: no evaluation-on-own-annotation badge -> empty set."""
        from extensions import tasks_with_evaluation_for_user

        assert tasks_with_evaluation_for_user(None, "p", "u", ["t1"]) == set()
        assert tasks_with_evaluation_for_user(None, "p", "u", []) == set()

    def test_task_grade_summaries_for_user_empty_without_package(self, monkeypatch):
        """Community edition: no grades on own submissions -> empty dict."""
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.task_grade_summaries_for_user(None, "p", "u", ["t1"]) == {}
        assert extensions.task_grade_summaries_for_user(None, "p", "u", []) == {}


class TestTaskGradeSummariesHook:
    """The per-row grade hook passes headline dicts through, nothing else."""

    def test_passes_through_only_listed_tasks_and_dicts(self, monkeypatch):
        import extensions

        calls = []

        def hook(db, project_id, user_id, task_ids):
            calls.append((project_id, user_id, task_ids))
            return {
                "t1": {"status": "completed", "grade_points": 11.0},
                "t2": None,
                "other": {"status": "completed"},
            }

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"task_grade_summaries_for_user": hook}),
        )
        out = extensions.task_grade_summaries_for_user(None, "p", "u", ("t1", "t2"))
        assert out == {"t1": {"status": "completed", "grade_points": 11.0}}
        assert calls == [("p", "u", ["t1", "t2"])]

    def test_no_call_for_an_empty_page(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"task_grade_summaries_for_user": _boom}),
        )
        assert extensions.task_grade_summaries_for_user(None, "p", "u", []) == {}

    def test_failing_hook_yields_empty(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"task_grade_summaries_for_user": _boom}),
        )
        assert extensions.task_grade_summaries_for_user(None, "p", "u", ["t1"]) == {}

    def test_extended_without_the_hook_yields_empty(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", _FakeExtended({}))
        assert extensions.task_grade_summaries_for_user(None, "p", "u", ["t1"]) == {}


class _FakeExtended:
    """Stand-in for a loaded benger_extended package with given hooks."""

    COMPATIBLE_CORE_VERSIONS = ["2.20"]

    def __init__(self, hooks):
        self._hooks = hooks

    def get_hooks(self):
        return self._hooks


def _boom(*args, **kwargs):
    raise RuntimeError("hook exploded")


class TestLtiHooksWithoutPackage:
    """Community edition: every LMS hook answers with its safe default."""

    def test_dispatch_lti_grade_sync_returns_false(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.dispatch_lti_grade_sync("sync-1") is False

    def test_privacy_protected_member_ids_is_empty(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.privacy_protected_member_ids(None, "org-1", ["u1"]) == set()
        assert extensions.privacy_protected_member_ids(None, None, []) == set()

    def test_project_real_name_viewer_is_false(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.project_real_name_viewer(None, object(), "p1") is False

    def test_lti_anonymization_policy_has_no_rules(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.lti_anonymization_policy(None, "u1") == {
            "implicit_org_ids": set(),
            "blockers": [],
        }

    def test_no_protected_orgs(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.lti_protected_org_ids(None) == set()
        assert extensions.is_lti_protected_org(None, "org-1") is False
        assert extensions.lti_protected_org_subset(None, ["org-1"]) == set()

    def test_nobody_is_unmasked(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.project_real_name_user_ids(None, object(), "p1", ["u1"]) == set()

    def test_package_without_the_hooks_behaves_like_community(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", _FakeExtended({}))
        assert extensions.dispatch_lti_grade_sync("sync-1") is False
        assert extensions.privacy_protected_member_ids(None, "o", ["u1"]) == set()
        assert extensions.project_real_name_viewer(None, object(), "p1") is False
        assert extensions.lti_anonymization_policy(None, "u1")["blockers"] == []
        assert extensions.is_lti_protected_org(None, "org-1") is False
        assert extensions.lti_protected_org_subset(None, ["org-1"]) == set()
        assert extensions.project_real_name_user_ids(None, object(), "p1", ["u1"]) == set()


class TestLtiHooksWithPackage:
    def test_hooks_receive_arguments_and_results_are_normalized(self, monkeypatch):
        import extensions

        calls = {}

        def dispatch(sync_id):
            calls["dispatch"] = sync_id
            return 1

        def protected(db, org_id, user_ids):
            calls["protected"] = (db, org_id, list(user_ids))
            # A foreign id in the answer must never widen the result.
            return ["u2", "stranger"]

        def viewer(db, user, project_id):
            calls["viewer"] = (db, user, project_id)
            return "yes"

        def people(db, user, project_id, user_ids):
            calls["people"] = (db, user, project_id, list(user_ids))
            return ["u1", "stranger"]

        def policy(db, user_id):
            calls["policy"] = (db, user_id)
            return {"implicit_org_ids": ["org-v"], "blockers": ("has_payment_records",)}

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended(
                {
                    "dispatch_lti_grade_sync": dispatch,
                    "privacy_protected_member_ids": protected,
                    "project_real_name_viewer": viewer,
                    "project_real_name_user_ids": people,
                    "lti_anonymization_policy": policy,
                    "lti_protected_org_ids": lambda db: ["org-v"],
                }
            ),
        )
        db, user = object(), object()

        assert extensions.dispatch_lti_grade_sync("sync-9") is True
        assert calls["dispatch"] == "sync-9"

        assert extensions.privacy_protected_member_ids(db, "org-1", ["u2", "u1", "u2"]) == {"u2"}
        assert calls["protected"] == (db, "org-1", ["u1", "u2"])

        assert extensions.project_real_name_viewer(db, user, "p1") is True
        assert calls["viewer"] == (db, user, "p1")

        assert extensions.project_real_name_user_ids(
            db, user, "p1", ["u2", "u1", None]
        ) == {"u1"}
        assert calls["people"] == (db, user, "p1", ["u1", "u2"])
        # No viewer, no project or nobody asked about: the hook is skipped.
        calls.pop("people")
        assert extensions.project_real_name_user_ids(db, None, "p1", ["u1"]) == set()
        assert extensions.project_real_name_user_ids(db, user, "", ["u1"]) == set()
        assert extensions.project_real_name_user_ids(db, user, "p1", []) == set()
        assert "people" not in calls

        assert extensions.lti_anonymization_policy(db, "u1") == {
            "implicit_org_ids": {"org-v"},
            "blockers": ["has_payment_records"],
        }
        assert calls["policy"] == (db, "u1")

        assert extensions.lti_protected_org_ids(db) == {"org-v"}
        assert extensions.is_lti_protected_org(db, "org-v") is True
        assert extensions.is_lti_protected_org(db, "org-u") is False
        assert extensions.is_lti_protected_org(db, None) is False
        assert extensions.lti_protected_org_subset(db, ["org-v", "org-u", None]) == {
            "org-v"
        }
        assert extensions.lti_protected_org_subset(db, []) == set()

    def test_empty_member_list_skips_the_hook(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"privacy_protected_member_ids": _boom}),
        )
        assert extensions.privacy_protected_member_ids(None, "org-1", []) == set()

    def test_failing_hooks_are_logged_and_fail_safe(self, monkeypatch):
        import extensions

        logger = MagicMock()
        monkeypatch.setattr(extensions, "logger", logger)

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended(
                {
                    "dispatch_lti_grade_sync": _boom,
                    "privacy_protected_member_ids": _boom,
                    "project_real_name_viewer": _boom,
                    "project_real_name_user_ids": _boom,
                    "lti_anonymization_policy": _boom,
                    "lti_protected_org_ids": _boom,
                }
            ),
        )
        # Nothing is dispatched; the sweep picks the row up later.
        assert extensions.dispatch_lti_grade_sync("sync-1") is False
        # Privacy fails closed: every asked-about member stays masked, and
        # no org admin may unmask anyone.
        assert extensions.privacy_protected_member_ids(None, None, ["u1", "u2"]) == {
            "u1",
            "u2",
        }
        assert extensions.privacy_protected_member_ids(None, "o", ["u1", "u2"]) == set()
        assert extensions.project_real_name_viewer(None, object(), "p1") is False
        assert extensions.project_real_name_user_ids(None, object(), "p1", ["u1"]) == set()
        # Anonymization is blocked while the policy cannot be checked.
        assert extensions.lti_anonymization_policy(None, "u1") == {
            "implicit_org_ids": set(),
            "blockers": ["policy_unavailable"],
        }
        assert extensions.lti_protected_org_ids(None) == set()
        # The access gates fail closed.
        assert extensions.is_lti_protected_org(None, "org-1") is True
        assert extensions.lti_protected_org_subset(None, ["org-1", "org-2"]) == {
            "org-1",
            "org-2",
        }
        # Every failure was logged, none was raised.
        assert logger.exception.call_count == 9


class _SavepointSession:
    """Records ``begin_nested()`` use and how each savepoint ended."""

    def __init__(self):
        self.savepoints = []

    def begin_nested(self):
        session = self

        class _Savepoint:
            def __enter__(self):
                session.savepoints.append("open")
                return self

            def __exit__(self, exc_type, exc, tb):
                session.savepoints[-1] = "rolled_back" if exc_type else "released"
                return False

        return _Savepoint()


class TestLtiHooksRunInASavepoint:
    """A hook that queries through ``db`` must not poison the caller's
    transaction when its query fails: it runs in a savepoint, and the safe
    value is the answer."""

    def _install(self, monkeypatch, hooks):
        import extensions

        monkeypatch.setattr(extensions, "_extended", _FakeExtended(hooks))
        monkeypatch.setattr(extensions, "logger", MagicMock())
        return extensions

    def test_query_hooks_use_a_savepoint(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            {
                "privacy_protected_member_ids": lambda db, org, ids, **kw: ids,
                "project_real_name_viewer": lambda db, v, p: True,
                "project_real_name_user_ids": lambda db, v, p, ids: ids,
                "lti_anonymization_policy": lambda db, uid: {"blockers": []},
            },
        )
        db = _SavepointSession()
        assert extensions.privacy_protected_member_ids(db, None, ["u1"]) == {"u1"}
        assert extensions.project_real_name_viewer(db, object(), "p1") is True
        assert extensions.project_real_name_user_ids(db, object(), "p1", ["u1"]) == {
            "u1"
        }
        assert extensions.lti_anonymization_policy(db, "u1")["blockers"] == []
        assert db.savepoints == ["released"] * 4

    def test_failing_query_hooks_roll_back_their_savepoint(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            {
                "privacy_protected_member_ids": _boom,
                "project_real_name_viewer": _boom,
                "project_real_name_user_ids": _boom,
                "lti_anonymization_policy": _boom,
            },
        )
        db = _SavepointSession()
        assert extensions.privacy_protected_member_ids(db, None, ["u1"]) == {"u1"}
        assert extensions.privacy_protected_member_ids(db, "o", ["u1"]) == set()
        assert extensions.project_real_name_viewer(db, object(), "p1") is False
        assert extensions.project_real_name_user_ids(db, object(), "p1", ["u1"]) == set()
        assert extensions.lti_anonymization_policy(db, "u1")["blockers"] == [
            "policy_unavailable"
        ]
        assert db.savepoints == ["rolled_back"] * 5


class TestGroupScopedLmsUsers:
    """``group_ids`` limits the reveal to the connections of those groups."""

    def test_group_ids_reach_the_hook(self, monkeypatch):
        import extensions

        calls = []

        def protected(db, org_id, user_ids, group_ids=None):
            calls.append((org_id, list(user_ids), group_ids))
            return ["u1"]

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"privacy_protected_member_ids": protected}),
        )
        got = extensions.privacy_protected_member_ids(
            None, "org-1", ["u1", "u2"], group_ids={"g2", "g1", None}
        )
        assert got == {"u1"}
        assert calls == [("org-1", ["u1", "u2"], ["g1", "g2"])]

    def test_empty_groups_or_no_org_reveal_nobody_without_asking(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"privacy_protected_member_ids": _boom}),
        )
        assert (
            extensions.privacy_protected_member_ids(None, "org-1", ["u1"], group_ids=[])
            == set()
        )
        assert (
            extensions.privacy_protected_member_ids(None, None, ["u1"], group_ids=["g"])
            == set()
        )

    def test_hook_without_the_keyword_fails_closed(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "logger", MagicMock())
        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended(
                {"privacy_protected_member_ids": lambda db, org, ids: list(ids)}
            ),
        )
        assert (
            extensions.privacy_protected_member_ids(None, "org-1", ["u1"], group_ids=["g"])
            == set()
        )
        # The org-wide call still works with the old signature.
        assert extensions.privacy_protected_member_ids(None, "org-1", ["u1"]) == {"u1"}

    def test_community_edition_reveals_nobody(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert (
            extensions.privacy_protected_member_ids(None, "org-1", ["u1"], group_ids=["g"])
            == set()
        )


class TestBulkProjectRealNames:
    def test_bulk_hook_is_called_once(self, monkeypatch):
        import extensions

        calls = []

        def bulk(db, viewer, wanted):
            calls.append(wanted)
            return {"p1": ["u1", "stranger"], "p2": None, "other": ["x"]}

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended(
                {"projects_real_name_user_ids": bulk, "project_real_name_user_ids": _boom}
            ),
        )
        got = extensions.projects_real_name_user_ids(
            None, object(), {"p1": ["u1", "u2"], "p2": ["u3"], "p3": [], None: ["u9"]}
        )
        assert got == {"p1": {"u1"}, "p2": set(), "p3": set()}
        assert calls == [{"p1": ["u1", "u2"], "p2": ["u3"]}]

    def test_without_the_bulk_hook_each_project_is_asked(self, monkeypatch):
        import extensions

        calls = []

        def single(db, viewer, project_id, ids):
            calls.append((project_id, list(ids)))
            return ids if project_id == "p1" else []

        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"project_real_name_user_ids": single}),
        )
        got = extensions.projects_real_name_user_ids(
            None, object(), {"p1": ["u1"], "p2": ["u2"]}
        )
        assert got == {"p1": {"u1"}, "p2": set()}
        assert sorted(calls) == [("p1", ["u1"]), ("p2", ["u2"])]

    def test_failures_and_community_reveal_nobody(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "logger", MagicMock())
        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"projects_real_name_user_ids": _boom}),
        )
        wanted = {"p1": ["u1"]}
        assert extensions.projects_real_name_user_ids(None, object(), wanted) == {
            "p1": set()
        }
        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"projects_real_name_user_ids": lambda *a: ["not", "a", "dict"]}),
        )
        assert extensions.projects_real_name_user_ids(None, object(), wanted) == {
            "p1": set()
        }
        assert extensions.projects_real_name_user_ids(None, None, wanted) == {
            "p1": set()
        }
        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.projects_real_name_user_ids(None, object(), wanted) == {
            "p1": set()
        }


class _RollbackSession:
    """Records rollbacks; the resend hook runs without a savepoint."""

    def __init__(self, fail_rollback=False):
        self.rollbacks = 0
        self.fail_rollback = fail_rollback

    def begin_nested(self):  # pragma: no cover - must not be used
        raise AssertionError("resend_all_lti_grades must not open a savepoint")

    def rollback(self):
        self.rollbacks += 1
        if self.fail_rollback:
            raise RuntimeError("connection gone")


class TestResendAllLtiGrades:
    """``extensions.resend_all_lti_grades``: None without the hook, the
    hook's dict otherwise, ``{"status": "failed"}`` when it breaks."""

    def test_community_edition_has_no_resend(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.resend_all_lti_grades(None, "reg-1") is None
        monkeypatch.setattr(extensions, "_extended", _FakeExtended({}))
        assert extensions.resend_all_lti_grades(None, "reg-1") is None

    def test_the_hook_answer_is_passed_through(self, monkeypatch):
        import extensions

        calls = []
        answer = {"status": "queued", "transfers": 4}

        def hook(db, registration_id):
            calls.append((db, registration_id))
            return answer

        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"resend_all_lti_grades": hook})
        )
        db = _RollbackSession()

        result = extensions.resend_all_lti_grades(db, 7)

        assert result == answer
        assert result is not answer
        assert calls == [(db, "7")]
        assert db.rollbacks == 0

    def test_a_failing_hook_rolls_back_and_reports_failed(self, monkeypatch):
        import extensions

        logger = MagicMock()
        monkeypatch.setattr(extensions, "logger", logger)
        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"resend_all_lti_grades": _boom})
        )
        db = _RollbackSession()

        assert extensions.resend_all_lti_grades(db, "reg-1") == {"status": "failed"}
        assert db.rollbacks == 1
        logger.exception.assert_called()

        broken = _RollbackSession(fail_rollback=True)
        assert extensions.resend_all_lti_grades(broken, "reg-1") == {"status": "failed"}
        # A session without rollback (a test double) is fine too.
        assert extensions.resend_all_lti_grades(None, "reg-1") == {"status": "failed"}

    def test_a_wrong_answer_is_failed(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "logger", MagicMock())
        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"resend_all_lti_grades": lambda db, rid: ["queued"]}),
        )
        assert extensions.resend_all_lti_grades(None, "reg-1") == {"status": "failed"}

    def test_a_broken_hook_table_is_failed(self, monkeypatch):
        import extensions

        class _Broken:
            def get_hooks(self):
                raise RuntimeError("import error")

        monkeypatch.setattr(extensions, "logger", MagicMock())
        monkeypatch.setattr(extensions, "_extended", _Broken())
        assert extensions.resend_all_lti_grades(None, "reg-1") == {"status": "failed"}


class TestHookMergePolicies:
    """Two packages implement the same hook: HOOK_SPECS says how the
    platform combines them. ``_packages`` is the seam the wrappers read."""

    @staticmethod
    def _install(monkeypatch, first, second):
        import extensions

        monkeypatch.setattr(
            extensions,
            "_packages",
            lambda: [("benger_extended", first), ("benger_other", second)],
        )
        monkeypatch.setattr(extensions, "logger", MagicMock())
        return extensions

    def test_call_all_runs_every_package_in_order(self, monkeypatch):
        calls = []
        extensions = self._install(
            monkeypatch,
            _FakeExtended({"on_annotation_created": lambda *a: calls.append(("ext", a))}),
            _FakeExtended({"on_annotation_created": lambda *a: calls.append(("other", a))}),
        )
        extensions.on_annotation_created("db", "t", "u", "a", "p")
        assert calls == [("ext", ("db", "t", "u", "a", "p")), ("other", ("db", "t", "u", "a", "p"))]

    def test_call_all_propagates_the_first_failure(self, monkeypatch):
        calls = []
        extensions = self._install(
            monkeypatch,
            _FakeExtended({"validate_signup": _boom}),
            _FakeExtended({"validate_signup": lambda *a: calls.append(a)}),
        )
        with pytest.raises(RuntimeError, match="hook exploded"):
            extensions.validate_signup(None, object())
        assert calls == []

    def test_call_all_isolated_reaches_every_package(self, monkeypatch):
        seen = []
        extensions = self._install(
            monkeypatch,
            _FakeExtended({"on_ops_event": _boom}),
            _FakeExtended({"on_ops_event": lambda event, **labels: seen.append((event, labels))}),
        )
        extensions.emit_ops_event("health_check_failed", dependency="redis")
        assert seen == [("health_check_failed", {"dependency": "redis"})]
        extensions.logger.exception.assert_called_once()

    def test_configure_app_calls_every_package_isolated(self, monkeypatch):
        seen = []
        first = _FakeExtended({})
        first.configure_app = _boom
        second = _FakeExtended({})
        second.configure_app = seen.append
        extensions = self._install(monkeypatch, first, second)
        app = object()
        extensions.configure_app(app)
        assert seen == [app]
        extensions.logger.exception.assert_called_once()

    def test_union_unites_the_answers(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            _FakeExtended(
                {
                    "tasks_with_feedback_for_user": lambda db, p, u, ids: ["t1"],
                    "tasks_with_evaluation_for_user": lambda db, p, u, ids: {"t1"},
                    "lti_protected_org_ids": lambda db: ["o1"],
                    "privacy_protected_member_ids": lambda db, org, ids: ["u1"],
                }
            ),
            _FakeExtended(
                {
                    "tasks_with_feedback_for_user": lambda db, p, u, ids: ["t2"],
                    "tasks_with_evaluation_for_user": lambda db, p, u, ids: set(),
                    "lti_protected_org_ids": lambda db: ["o2"],
                    "privacy_protected_member_ids": lambda db, org, ids: ["u2", "stranger"],
                }
            ),
        )
        assert extensions.tasks_with_feedback_for_user(None, "p", "u", ["t1", "t2", "t3"]) == {
            "t1",
            "t2",
        }
        assert extensions.tasks_with_evaluation_for_user(None, "p", "u", ["t1"]) == {"t1"}
        assert extensions.lti_protected_org_ids(None) == {"o1", "o2"}
        assert extensions.is_lti_protected_org(None, "o2") is True
        assert extensions.lti_protected_org_subset(None, ["o1", "o3"]) == {"o1"}
        assert extensions.privacy_protected_member_ids(None, None, ["u1", "u2", "u3"]) == {
            "u1",
            "u2",
        }

    def test_union_fails_closed_when_any_package_fails(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            _FakeExtended(
                {
                    "privacy_protected_member_ids": lambda db, org, ids: ["u1"],
                    "lti_protected_org_ids": lambda db: ["o1"],
                }
            ),
            _FakeExtended(
                {"privacy_protected_member_ids": _boom, "lti_protected_org_ids": _boom}
            ),
        )
        assert extensions.privacy_protected_member_ids(None, None, ["u1", "u2"]) == {"u1", "u2"}
        assert extensions.privacy_protected_member_ids(None, "o", ["u1", "u2"]) == set()
        assert extensions.lti_protected_org_ids(None) == set()
        assert extensions.is_lti_protected_org(None, "o9") is True
        assert extensions.lti_protected_org_subset(None, ["o9"]) == {"o9"}

    def test_dict_first_wins_merges_and_keeps_the_earlier_answer(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            _FakeExtended(
                {
                    "task_grade_summaries_for_user": lambda db, p, u, ids: {
                        "t1": {"status": "ext"},
                    }
                }
            ),
            _FakeExtended(
                {
                    "task_grade_summaries_for_user": lambda db, p, u, ids: {
                        "t1": {"status": "other"},
                        "t2": {"status": "other"},
                        "t9": {"status": "unasked"},
                    }
                }
            ),
        )
        out = extensions.task_grade_summaries_for_user(None, "p", "u", ["t1", "t2"])
        assert out == {"t1": {"status": "ext"}, "t2": {"status": "other"}}
        extensions.logger.warning.assert_called_once()

    def test_single_owner_uses_the_first_package_only(self, monkeypatch):
        calls = []
        extensions = self._install(
            monkeypatch,
            _FakeExtended(
                {
                    "dispatch_lti_grade_sync": lambda s: calls.append(("ext", s)) or True,
                    "project_real_name_viewer": lambda db, v, p: True,
                    "lti_anonymization_policy": lambda db, uid: {"blockers": ["ext"]},
                }
            ),
            _FakeExtended(
                {
                    "dispatch_lti_grade_sync": lambda s: calls.append(("other", s)) or True,
                    "project_real_name_viewer": _boom,
                    "lti_anonymization_policy": _boom,
                }
            ),
        )
        assert extensions.dispatch_lti_grade_sync("s1") is True
        assert calls == [("ext", "s1")]
        assert extensions.project_real_name_viewer(None, object(), "p") is True
        assert extensions.lti_anonymization_policy(None, "u")["blockers"] == ["ext"]

    def test_a_package_without_the_hook_is_skipped(self, monkeypatch):
        extensions = self._install(
            monkeypatch,
            _FakeExtended({}),
            _FakeExtended({"dispatch_lti_grade_sync": lambda s: True}),
        )
        assert extensions.dispatch_lti_grade_sync("s1") is True
        assert extensions.tasks_with_feedback_for_user(None, "p", "u", ["t1"]) == set()


class TestIsLoaded:
    def test_benger_extended_follows_the_alias(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.is_loaded("benger_extended") is False
        monkeypatch.setattr(extensions, "_extended", _FakeExtended({}))
        assert extensions.is_loaded("benger_extended") is True

    def test_other_packages_follow_the_registry(self, monkeypatch):
        import extension_registry
        import extensions

        assert extensions.is_loaded("benger_nope") is False
        monkeypatch.setattr(
            extension_registry,
            "_loaded",
            [extension_registry.LoadedExtension("benger_nope", object(), "nope")],
        )
        assert extensions.is_loaded("benger_nope") is True


class TestEvaluationMethodSelectionHook:
    """``evaluation_method_selection``: optional, SINGLE_OWNER, never raises."""

    def test_is_optional_for_overlays(self):
        import extensions

        assert extensions.HOOK_SPECS["evaluation_method_selection"] == extensions.SINGLE_OWNER
        assert "evaluation_method_selection" in extensions.OPTIONAL_HOOK_KEYS
        # An overlay's handshake test must not require it.
        assert "evaluation_method_selection" in extensions.PENDING_HOOK_KEYS

    def test_community_edition_answers_none(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.evaluation_method_selection(None, object(), [], ["u1"]) is None

    def test_hook_gets_configs_and_sorted_unique_users(self, monkeypatch):
        import extensions

        seen = {}

        def hook(db, project, configs, user_ids):
            seen["args"] = (db, project, configs, user_ids)
            return {"official": {"g": "a"}}

        project = object()
        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"evaluation_method_selection": hook})
        )
        result = extensions.evaluation_method_selection(
            None, project, [{"id": "a"}], ["u2", "u1", "u2", None]
        )
        assert result == {"official": {"g": "a"}}
        assert seen["args"] == (None, project, [{"id": "a"}], ["u1", "u2"])

    def test_failing_or_odd_answers_are_none(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"evaluation_method_selection": _boom})
        )
        assert extensions.evaluation_method_selection(None, object(), [], []) is None
        monkeypatch.setattr(
            extensions,
            "_extended",
            _FakeExtended({"evaluation_method_selection": lambda *a: ["not", "a", "dict"]}),
        )
        assert extensions.evaluation_method_selection(None, object(), [], []) is None


class _Row:
    def __init__(self, row_id):
        self.id = row_id


class TestSampleRowAnnotationsHook:
    """``sample_row_annotations``: optional, merged per row and key, never raises."""

    def test_is_optional_and_gated(self):
        import extension_activation as activation
        import extensions

        assert extensions.HOOK_SPECS["sample_row_annotations"] == extensions.DICT_FIRST_WINS
        assert extensions.HOOK_GATING["sample_row_annotations"] == activation.GATED
        assert "sample_row_annotations" in extensions.OPTIONAL_HOOK_KEYS
        assert "sample_row_annotations" in extensions.PENDING_HOOK_KEYS

    def test_community_edition_answers_empty(self, monkeypatch):
        import extensions

        monkeypatch.setattr(extensions, "_extended", None)
        assert extensions.sample_row_annotations(None, object(), [_Row("r1")]) == {}

    def test_no_call_for_an_empty_page(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"sample_row_annotations": _boom})
        )
        assert extensions.sample_row_annotations(None, object(), []) == {}

    def test_passes_run_and_rows_and_keeps_only_page_rows_with_dicts(self, monkeypatch):
        import extensions

        seen = {}
        run = object()
        rows = [_Row("r1"), _Row("r2")]

        def hook(db, run_arg, rows_arg):
            seen["args"] = (db, run_arg, rows_arg)
            return {
                "r1": {"review_state": "confirmed"},
                "r2": "not a dict",
                "elsewhere": {"review_state": "open"},
            }

        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"sample_row_annotations": hook})
        )
        out = extensions.sample_row_annotations("db", run, rows)
        assert out == {"r1": {"review_state": "confirmed"}}
        assert seen["args"] == ("db", run, rows)

    def test_failing_hook_answers_empty(self, monkeypatch):
        import extensions

        monkeypatch.setattr(
            extensions, "_extended", _FakeExtended({"sample_row_annotations": _boom})
        )
        assert extensions.sample_row_annotations(None, object(), [_Row("r1")]) == {}

    def test_two_packages_merge_per_key_earlier_wins(self, monkeypatch):
        extensions = TestHookMergePolicies._install(
            monkeypatch,
            _FakeExtended(
                {"sample_row_annotations": lambda db, run, rows: {"r1": {"review_state": "a"}}}
            ),
            _FakeExtended(
                {
                    "sample_row_annotations": lambda db, run, rows: {
                        "r1": {"review_state": "b", "badge": "x"},
                        "r2": {"badge": "y"},
                    }
                }
            ),
        )
        out = extensions.sample_row_annotations(None, object(), [_Row("r1"), _Row("r2")])
        assert out == {"r1": {"review_state": "a", "badge": "x"}, "r2": {"badge": "y"}}
        extensions.logger.warning.assert_called_once()

    def test_a_failing_package_keeps_the_others_answer(self, monkeypatch):
        extensions = TestHookMergePolicies._install(
            monkeypatch,
            _FakeExtended({"sample_row_annotations": _boom}),
            _FakeExtended(
                {"sample_row_annotations": lambda db, run, rows: {"r1": {"badge": "x"}}}
            ),
        )
        out = extensions.sample_row_annotations(None, object(), [_Row("r1")])
        assert out == {"r1": {"badge": "x"}}
        extensions.logger.exception.assert_called_once()
