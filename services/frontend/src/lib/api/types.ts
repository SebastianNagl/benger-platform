/**
 * Type definitions for BenGER API responses
 */

// Re-export defaults types
export type {
  ExamLayoutMode,
  ExamLayoutPrefs,
  ExamPanelPosition,
  ExamPanelSide,
} from '@/lib/labelConfig/examLayout'
export type { DefaultConfig, DefaultPrompts } from './admin-defaults'

// Exam layout preference lives in the labelConfig contract module; re-exported
// here so API-client consumers can import it alongside User.
import type { ExamLayoutPrefs } from '@/lib/labelConfig/examLayout'
import type { BundeslandCode } from '@/lib/profile/bundeslaender'

// Role type definitions for clarity
export type OrganizationRole = 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR'

/**
 * The caller's membership in one organization group, as embedded in
 * /auth/me/contexts org entries and permission checks. `role` is the group
 * role, independent of the org role: it decides what the member may do on
 * the group's projects (ORG_ADMIN = group admin), while the org role covers
 * org-wide projects and org-level actions.
 */
export interface OrganizationGroupMembershipSummary {
  id: string
  name: string
  is_active?: boolean
  role: OrganizationRole
}

export interface User {
  id: string
  username: string
  email: string
  email_verified?: boolean
  email_verified_by_id?: string | null
  email_verified_at?: string | null
  email_verification_method?:
    'self' | 'admin' | 'system' | 'activation' | 'lti_claim' | null
  name: string
  full_name?: string // Full display name
  role?: OrganizationRole // User's current role context
  is_superadmin: boolean // Global superadmin flag
  is_active: boolean
  created_at: string

  // Pseudonymization fields (Issue #790, GDPR-compliant)
  pseudonym?: string // Unique pseudonym for privacy protection
  use_pseudonym?: boolean // Privacy preference: true = show pseudonym, false = show real name
  // Signed-in user (/auth/me, login): an LMS (LTI) launch created the
  // account. /manage/users rows: the account came from, or is linked to,
  // an LMS connection.
  is_lms_account?: boolean
  // /manage/users rows only: the viewer may not see the real name, so
  // name/username carry the pseudonym and email is null.
  is_pseudonymized?: boolean
  // /manage/users rows only: the real name is shown only because an
  // admin's real-name switch is on.
  real_name_via_admin_setting?: boolean

  // Notification and timezone preferences
  timezone?: string
  enable_quiet_hours?: boolean
  quiet_hours_start?: string
  quiet_hours_end?: string
  enable_email_digest?: boolean
  digest_frequency?: string
  digest_time?: string
  digest_days?: string
  last_digest_sent?: string

  // Demographic fields
  age?: number
  job?: string
  years_of_experience?: number

  // Legal expertise fields
  legal_expertise_level?: string
  german_proficiency?: string
  degree_program_type?: string
  current_semester?: number
  legal_specializations?: string[]

  // German state exam fields
  german_state_exams_count?: number
  german_state_exams_data?: Array<{
    location: string
    date: string
    grade: string
  }>

  // Gender (Issue #1206)
  gender?: string

  // Subjective competence (Issue #1206)
  subjective_competence_civil?: number
  subjective_competence_public?: number
  subjective_competence_criminal?: number

  // Objective grades (Issue #1206)
  grade_zwischenpruefung?: number
  grade_vorgeruecktenubung?: number
  grade_first_staatsexamen?: number
  grade_second_staatsexamen?: number

  // Psychometric scales (Issue #1206)
  ati_s_scores?: Record<string, number>
  ptt_a_scores?: Record<string, number>
  ki_experience_scores?: Record<string, number>

  // Mandatory profile tracking (Issue #1206)
  mandatory_profile_completed?: boolean
  profile_confirmed_at?: string

  // Student/expert view-mode preference (Issue #35).
  // Server-persisted default for which shell the user lands in. The effective
  // mode is resolved client-side by useResolvedUiMode() (edition + slot
  // availability + local override take precedence over this).
  preferred_ui_mode?: 'student' | 'expert' | null

  // Vertretbar plan-choice greeting (extended). ISO timestamp set once the
  // student has picked Free or started the Examens-Abo checkout; null until
  // then. The one-time VertretbarPlanModal gates on this so the choice sticks
  // across devices/sessions instead of per-browser localStorage.
  vertretbar_onboarding_completed_at?: string | null

  // Exam interface layout preference (extended). How exam-shaped labeling
  // interfaces render for this user: classic 4-card modals or the modern
  // sheet+panels layout. Server-persisted (PUT /auth/me/exam-layout); null
  // until first configured. Never read raw — resolve through
  // resolveExamLayoutPrefs() / useModernExamLayout().
  exam_layout_prefs?: ExamLayoutPrefs | null

  // State the user writes the Staatsexamen in (two-letter code, see
  // lib/profile/bundeslaender.ts); null until set. Profile data.
  exam_bundesland?: BundeslandCode | null

  // First-visit onboarding progress (extended setup modal + role tours);
  // null until the user first saw it. Written via PUT /auth/me/onboarding.
  onboarding_state?: OnboardingState | null
}

/** users.onboarding_state as stored (tier names are defined by extended). */
export interface OnboardingState {
  setup_completed_at?: string
  setup_skipped?: boolean
  tours?: Record<string, number>
}

/** Body of PUT /auth/me/onboarding (deep-merged server-side). */
export interface OnboardingStateUpdate extends OnboardingState {
  reset_tours?: boolean
}

/** Body of POST /auth/login and /auth/refresh. The session tokens are not
 * part of it: they live only in HttpOnly cookies. */
export interface AuthResponse {
  token_type: string
  expires_in: number
  user: User
}

export interface Organization {
  id: string
  name: string
  display_name: string
  slug: string
  description?: string
  settings?: Record<string, any>
  is_active: boolean
  created_at: string
  updated_at?: string
  member_count?: number
  role?: OrganizationRole // User's role in this organization
  // Groups of this org the current user belongs to (from /auth/me/contexts).
  groups?: OrganizationGroupMembershipSummary[]
  // 'DE' | 'FR' (from /auth/me/contexts, see '@/lib/jurisdiction').
  jurisdiction?: string
  // Group id -> 'DE' | 'FR' for the org's groups that override it.
  group_jurisdictions?: Record<string, string>
  // The org's real-name switch: its admins see members' real names.
  admins_see_real_names?: boolean
}

export interface OrganizationCreate {
  name: string
  display_name: string
  slug: string
  description?: string
  settings?: Record<string, any>
}

export interface OrganizationUpdate {
  name?: string
  display_name?: string
  description?: string
  settings?: Record<string, any>
  is_active?: boolean
}

/**
 * Flags on member rows of LMS (LTI) accounts. Their real name and email are
 * only shown to viewers allowed to see them; everyone else gets the
 * pseudonym and a null email.
 */
export interface MemberPrivacyFlags {
  /** The account came from, or is linked to, an LMS connection. */
  is_lms_account?: boolean
  /** The viewer sees the pseudonym; the email is withheld (null). */
  is_pseudonymized?: boolean
  /** The real name is shown only because an admin's real-name switch is on. */
  real_name_via_admin_setting?: boolean
}

export interface OrganizationMember extends MemberPrivacyFlags {
  id: string
  user_id: string
  organization_id: string
  role: OrganizationRole
  is_active: boolean
  joined_at: string
  user_name?: string
  user_email?: string | null
  email_verified?: boolean
  email_verification_method?:
    'self' | 'admin' | 'system' | 'activation' | 'lti_claim' | null
  // Group memberships of this member within the organization, each with
  // its own group role.
  groups?: Array<{ id: string; name: string; role: OrganizationRole }>
}

// No token field: the list and create endpoints never return the acceptance
// token (the invite link is mailed server-side). Only the public by-token
// lookup echoes it, and its caller already has it from the URL.
export interface Invitation {
  id: string
  organization_id: string
  email: string
  role: OrganizationRole
  invited_by: string
  expires_at: string
  accepted_at: string | null
  is_accepted: boolean
  created_at: string
  organization_name?: string
  inviter_name?: string
  // Group-scoped invitations (organization groups): the invitee joins this
  // group on accept with `group_role`; null/absent = plain org-wide
  // invitation.
  group_id?: string | null
  group_role?: OrganizationRole | null
}

export interface InvitationCreate {
  email: string
  role: OrganizationRole
  // Scope the invitation to one organization group; `group_role` is then
  // required. Group admins MUST set this (to one of their groups) and must
  // send role ANNOTATOR (the org role); any group role is allowed.
  group_id?: string | null
  group_role?: OrganizationRole | null
}

export interface BulkInvitationCreate {
  emails: string[]
  role: OrganizationRole
  group_id?: string | null
  group_role?: OrganizationRole | null
}

export type BulkInvitationStatus =
  | 'queued'
  | 'invalid'
  | 'duplicate'
  | 'already_member'
  | 'pending'
  | 'added_to_group'
  | 'already_in_group'

export interface BulkInvitationResultItem {
  email: string
  status: BulkInvitationStatus
  detail?: string
}

/**
 * Response of a single group-scoped invite for an address that already is an
 * active org member (HTTP 200): no invitation is created, the member is added
 * to the group directly (or already was in it).
 */
export interface InvitationGroupAddResult {
  status: 'added_to_group' | 'already_in_group'
  email: string
  group_id: string
}

export interface BulkInvitationResponse {
  queued: number
  skipped: number
  // Existing org members added straight to the group (group-scoped invites).
  added_to_group?: number
  total: number
  results: BulkInvitationResultItem[]
}

export interface Task {
  id: string
  name: string
  description: string
  annotation_guidelines?: string // Issue #181: Optional annotation guidelines
  template_id: string // Issue #219: Primary template identifier
  template_data?: Record<string, any> // Issue #219: Template-specific configuration
  data?: Record<string, any> // Issue #220: Flexible data for Label Studio style import
  task_type: string // Deprecated: Derived from template
  template?: string // Deprecated: Use template_id instead
  visibility: string
  created_by: string // User ID of the task creator
  created_by_name?: string // Display name of the task creator (from User.name)
  created_at: string
  updated_at?: string
  evaluation_types?: EvaluationType[]
  model_ids?: string[]
  organization_ids?: string[]
  organizations?: Organization[]
  annotation_count?: number
  task_count?: number
}

// Lightweight version for lists and dashboard
export interface TaskSummary {
  id: string
  name: string
  description: string
  task_type: string
  visibility: string
  created_by: string // User ID of the task creator
  created_by_name?: string // Display name of the task creator (from User.name)
  created_at: string
  updated_at?: string
  organization_ids?: string[]
  annotation_count?: number
  task_count?: number
}

export interface TaskCreate {
  name: string
  description: string
  annotation_guidelines?: string // Issue #181: Optional annotation guidelines
  template_id: string // Issue #219: Primary template identifier (required)
  template_data?: Record<string, any> // Issue #219: Template-specific configuration
  data?: Record<string, any> // Issue #220: Flexible data for Label Studio style import
  label_config?: string // Issue #220: Display configuration for flexible tasks
  task_type?: string // Deprecated: Use template_id instead (backend derives this from template)
  template?: string // Deprecated: Use template_id instead
  visibility?: string
  evaluation_type_ids?: string[]
  organization_ids?: string[]
}

export interface TaskUpdate {
  description?: string
  annotation_guidelines?: string // Issue #181: Optional annotation guidelines
  name?: string
  task_type?: string
  template?: string
  organization_ids?: string[]
  visibility?: string
  evaluation_type_ids?: string[]
  model_ids?: string[]
}

export interface TaskData {
  id: string
  data: Record<string, unknown>
  annotations: Record<string, unknown>[]
  predictions: Record<string, unknown>[]
  is_labeled?: boolean
  created_at?: string
  updated_at?: string
}

export interface EvaluationRequest {
  task_id: string
  model_id: string
  metrics: string[]
}

/**
 * Per-row evaluation summary returned by the `/evaluations` list endpoint
 * (see EvaluationsClient.getEvaluations). Distinct from the project-scoped
 * `ProjectEvaluationResult` (evaluations list page) and the sample-level
 * `SampleEvaluationResult` (evaluation results drill-down).
 */
export interface EvaluationResultSummary {
  id: string
  task_id: string
  model_id: string
  metrics: Record<string, number>
  created_at: string
  status?: string
  samples_evaluated?: number
  error_message?: string
  completed_at?: string
}

export interface UploadResponse {
  message: string
  task_id: string
  uploaded_items: number
  data_id?: string
  status?: string
}

export interface AddPromptsRequest {
  prompts: Array<{
    prompt: string
    expected_output?: string
    metadata?: {
      temperature?: number
      max_tokens?: number
      prompt_type?: string
      context?: string
    }
  }>
}

export interface AddPromptsResponse {
  success: boolean
  added_count: number
  message: string
  prompt_count?: number
}

export interface UploadedDataResponse {
  id: string
  name: string
  size: number
  upload_date: string
  format: string
  document_count: number
  description?: string
  task_id?: string
}

export interface SyntheticDataGenerationRequest {
  task_id: string
  count: number
  selected_data: string[]
  selected_task: string
  selected_model: string
  text_input: string
}

export interface SyntheticDataGenerationResponse {
  id: string
  status: string
  count: number
  message: string
}

export interface SyntheticDataGenerationHistory {
  id: string
  source_data_ids: string[]
  target_task_id: string
  instructions: string
  status: string
  generated_count: number
  error_message?: string
  created_at: string
  completed_at?: string
}

export interface LLMModel {
  id: string
  name: string
  description: string
  provider: string
  capabilities: string[]
}

export interface ParameterConstraints {
  temperature?: {
    supported: boolean
    required_value?: number
    default?: number
    min?: number
    max?: number
    reason?: string
  }
  max_tokens?: {
    default?: number
    // Upper bound a model accepts for max_tokens. When present it caps the
    // max-tokens input (e.g. the LLM-Judge picker); absent means only the
    // generic ceiling applies.
    max?: number
  }
  top_p?: {
    supported?: boolean
    conflicts_with?: string[]
  }
  unsupported_params?: string[]
  reproducibility_impact?: string
  benchmark_notes?: string
}

export interface LLMModelResponse {
  id: string
  name: string
  description?: string
  provider: string
  model_type: string
  capabilities: string[]
  config_schema?: Record<string, any>
  default_config?: Record<string, any>
  parameter_constraints?: ParameterConstraints | null
  is_active: boolean
  created_at: string | null
  updated_at?: string | null
  // BYOM (bring-your-own-model) fields. Catalog models carry
  // is_official: true (or omit the field); user-registered custom models
  // come back with is_official: false plus the endpoint/credential info.
  is_official?: boolean
  requires_api_key?: boolean
  has_credential?: boolean
  base_url?: string
  created_by?: string | null
}

/**
 * A user-registered OpenAI-compatible custom model (BYOM).
 * Served by the /custom-models endpoints.
 */
export interface CustomModel {
  id: string // custom-<uuid>
  name: string
  description?: string | null
  provider: 'Custom'
  model_type: string
  capabilities: string[]
  base_url: string
  endpoint_model_name: string
  requires_api_key: boolean
  /** Requests generation runs keep in flight at once; null = default (2). */
  max_concurrent_requests?: number | null
  /** Seconds one request to the endpoint may take; null = default (300). */
  request_timeout_seconds?: number | null
  input_cost_per_million: number | null
  output_cost_per_million: number | null
  parameter_constraints?: ParameterConstraints | null
  default_config?: Record<string, unknown> | null
  is_active: boolean
  is_official: false
  created_by: string | null
  created_by_username?: string | null
  is_private: boolean
  is_public: boolean
  organization_ids: string[]
  has_credential: boolean
  can_edit: boolean
  created_at: string | null
  updated_at?: string | null
}

export interface CustomModelCreate {
  name: string
  description?: string
  base_url: string
  endpoint_model_name: string
  requires_api_key: boolean
  max_concurrent_requests?: number
  request_timeout_seconds?: number
  input_cost_per_million?: number
  output_cost_per_million?: number
  api_key?: string
  default_config?: Record<string, unknown>
}

export interface CustomModelUpdate {
  name?: string
  description?: string
  base_url?: string
  endpoint_model_name?: string
  requires_api_key?: boolean
  /** null resets to the default. */
  max_concurrent_requests?: number | null
  /** null resets to the default. */
  request_timeout_seconds?: number | null
  input_cost_per_million?: number | null
  output_cost_per_million?: number | null
  default_config?: Record<string, unknown>
}

/**
 * Visibility payload shapes accepted by PATCH /custom-models/{id}/visibility:
 * - { is_private: true }                                  -> private
 * - { is_private: false, organization_ids: string[] }     -> org-shared
 * - { is_public: true }                                   -> public
 */
export type CustomModelVisibilityPayload =
  | { is_private: true }
  | { is_private: false; organization_ids: string[] }
  | { is_public: true }

/** Result of a custom-model connection test (same shape as the provider key test). */
export interface CustomModelTestResult {
  status: 'success' | 'error'
  message: string
  error_type?: string
}

export interface ProjectEvaluationConfigCreate {
  task_id: string
  llm_model_ids: string[]
  evaluation_type_ids: string[]
  model_configs?: Record<string, Record<string, any>>
}

export interface ProjectEvaluationConfigResponse {
  id: string
  task_id: string
  llm_model_ids: string[]
  evaluation_type_ids: string[]
  model_configs?: Record<string, Record<string, any>>
  is_active: boolean
  created_by: string
  created_at: string
  updated_at?: string
}

export interface BatchEvaluationRequest {
  config_id: string
  force_rerun?: boolean
}

export interface BatchEvaluationResponse {
  config_id: string
  task_id: string
  evaluation_ids: string[]
  status: string
  message: string
  started_at: string
}

export interface ProjectType {
  id: string
  name: string
  description?: string
  default_template?: string
  supported_metrics: string[]
  model_config_schema?: Record<string, any>
  is_active: boolean
}

export interface EvaluationType {
  id: string
  name: string
  description?: string
  category: string
  higher_is_better: boolean
  value_range?: { min: number; max: number } | null
  applicable_task_types: string[]
  is_active: boolean
}

// Human Evaluation Types
export interface HumanEvaluationConfigCreate {
  project_id?: string
  task_id?: string
  session_type?: string // 'likert' or 'preference'
  field_name?: string
  dimensions?: string[]
  evaluator_count?: number
  blinding_enabled?: boolean
  include_human_responses?: boolean
}

export interface HumanEvaluationConfigResponse {
  project_id: string
  human_methods: Record<string, any[]>
  available_dimensions: string[]
  evaluation_config?: Record<string, any>
  status?: 'active' | 'pending' | 'completed'
  evaluator_count?: number
  blinding_enabled?: boolean
  evaluation_project_id?: string
}

export interface HumanEvaluationSetupResponse {
  id: string
  project_id: string
  evaluator_id: string
  session_type: string
  items_evaluated: number
  total_items: number | null
  status: string
  session_config: Record<string, any> | null
  created_at: string
}

export interface HumanEvaluationResultSummary {
  session_id: string
  project_id: string
  total_responses: number
  total_evaluations: number
  results: Array<{
    response_id: string
    anonymous_model_name: string
    actual_model_id?: string
    response_type: string
    evaluation_count: number
    scores: {
      correctness_mean: number
      correctness_std: number
      completeness_mean: number
      completeness_std: number
      style_mean: number
      style_std: number
      usability_mean: number
      usability_std: number
    }
    raw_scores: {
      correctness: number[]
      completeness: number[]
      style: number[]
      usability: number[]
    }
  }>
  inter_rater_reliability: {
    cronbach_alpha_by_criterion?: Record<string, number | null>
    overall_cronbach_alpha?: number | null
    note?: string
    error?: string
  }
}

// Prompt types removed in Issue #759 - use generation_structure in project settings instead

// Missing types that are expected by various components
export interface EvaluationUpdate {
  id: string
  status?: string
  progress?: number
  results?: Record<string, any>
  metrics?: Record<string, number>
  error_message?: string
}

export interface GenerationResponse {
  id: string
  status: string
  progress?: number
  results?: Record<string, any>
  error_message?: string
}

export interface InvitationResponse {
  id: string
  email: string
  role: OrganizationRole
  status: string
  organization_name?: string
  inviter_name?: string
  created_at: string
  expires_at: string
}

export interface NotificationResponse {
  id: string
  title: string
  message: string
  type: string
  read: boolean
  created_at: string
  updated_at?: string
}

export interface NotificationUpdate {
  read?: boolean
  archived?: boolean
}

export interface OrganizationMemberUpdate {
  role?: OrganizationRole
  is_active?: boolean
}

export interface OrganizationResponse {
  id: string
  name: string
  slug: string
  description?: string
  member_count?: number
  created_at: string
  updated_at?: string
}

// Annotation Status Types
export type AnnotationStatus =
  'pending' | 'in_progress' | 'completed' | 'rejected' | 'skipped'
export type NativeAnnotationStatus =
  'pending' | 'in_progress' | 'completed' | 'rejected' | 'skipped'

// Annotation Data Types
export interface AnnotationData {
  [key: string]: any
}

export interface Annotation {
  id: string
  task_id: string
  annotator_id: string
  annotator_name?: string
  data: AnnotationData
  metadata?: Record<string, any>
  status: AnnotationStatus
  created_at: string
  updated_at?: string
  project?: {
    id: string
    name: string
  }
  completion_percentage?: number
  lead_time_seconds?: number
  completed_by?: string
}

// Annotation Field Configuration Types
export interface AnnotationFieldConfig {
  type: string
  label: string
  required?: boolean
  validation?: {
    min?: number
    max?: number
    pattern?: string
    message?: string
  }
  options?: Array<{
    value: string
    label: string
  }>
}

// Task Template Types
export interface TaskTemplate {
  id: string
  name: string
  description?: string
  version: string
  category: string
  fields: TaskTemplateField[]
  display_config: Record<string, any>
  settings?: Record<string, any>
  validation?: Record<string, any>
  created_at: string
  updated_at?: string
}

export interface TaskTemplateField {
  name: string
  label: string
  type: string
  source?: string
  required: boolean
  display: Record<string, any>
}

export interface TaskTemplateCreate {
  name: string
  description?: string
  category: string
  fields: TaskTemplateField[]
  display_config: Record<string, any>
}

// Annotation Template Types
export interface AnnotationTemplate {
  id: string
  name: string
  description?: string
  template_type: AnnotationTemplateType
  configuration: Record<string, any>
  created_at: string
  updated_at?: string
}

export interface AnnotationTemplateCreate {
  name: string
  description?: string
  template_type: AnnotationTemplateType
  configuration: Record<string, any>
}

export type AnnotationTemplateType =
  | 'qa'
  | 'qar'
  | 'classification'
  | 'sequence_labeling'
  | 'pdf_sequence_labeling'

// Field Types for Templates
export type FieldType =
  | 'text'
  | 'textarea'
  | 'number'
  | 'select'
  | 'multi_select'
  | 'radio'
  | 'checkbox'
  | 'date'
  | 'time'
  | 'datetime'
  | 'file'
  | 'image'
  | 'url'
  | 'email'
  | 'phone'
  | 'color'
  | 'range'
  | 'rating'
  | 'boolean'
  | 'pdf_sequence_labeling'
  | 'relationship_mapping'
  | 'hierarchical_structure'

// Annotation Statistics Types
export interface AnnotatorStats {
  user_id: string
  annotation_count: number
}

export interface AnnotationStatistics {
  total_items: number
  annotated_items: number
  submitted_items: number
  approved_items: number
  rejected_items: number
  draft_items: number
  completion_percentage: number
  average_time_per_item: number | null
  annotators: AnnotatorStats[]
}

// Global Tasks/Data API Types
export interface TaskProject {
  id: string
  title: string
  organization: string | null
}

export interface TaskResponseItem {
  id: string
  project_id: string
  project: TaskProject
  data: unknown
  meta: Record<string, unknown>
  is_labeled: boolean
  assigned_to: User | null
  created_at: string
  updated_at: string | null
  annotations_count: number
}

export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  pages: number
}

// Mandatory Profile Types (Issue #1206)
export interface MandatoryProfileStatus {
  mandatory_profile_completed: boolean
  confirmation_due: boolean
  confirmation_due_date?: string
  missing_fields: string[]
}

export interface ProfileConfirmationResponse {
  success: boolean
  confirmed_at: string
  message: string
}

export interface ProfileHistoryEntry {
  id: string
  changed_at: string
  change_type: string
  snapshot: Record<string, any>
  changed_fields: string[]
}

// ---------------------------------------------------------------------------
// Access keys (`bgr_...`): they work on the whole API (core 2.45), each
// route gated by a scope rule (services/api/app/core/key_routes.py). Management shapes of
// services/api/routers/access_keys.py. The secret only appears once, in
// AccessKeyCreated; lists carry the key_prefix.
// ---------------------------------------------------------------------------

export type AccessKeyStatus = 'active' | 'revoked' | 'expired'
export type AccessKeyOwnerType = 'user' | 'org'
/** ORG_ADMIN only for org-wide keys of an org-wide admin (core 2.45). */
export type AccessKeyOrgRole = 'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN'

export interface AccessKey {
  id: string
  name: string
  key_prefix: string
  owner_type: AccessKeyOwnerType
  user_id: string
  organization_id: string | null
  group_id: string | null
  org_role: AccessKeyOrgRole | string | null
  scopes: string[]
  /** null = every project the key's principal can see. */
  project_ids: string[] | null
  environment: string
  expires_at: string | null
  revoked_at: string | null
  revoked_by: string | null
  revoke_reason: string | null
  last_used_at: string | null
  last_used_ip: string | null
  rate_limit_per_minute: number | null
  rate_limit_per_day: number | null
  created_by: string
  created_at: string | null
  status: AccessKeyStatus
}

/** Body of a personal key; org keys add role and group. */
export interface AccessKeyCreate {
  name: string
  scopes: string[]
  project_ids?: string[] | null
  expires_at?: string | null
  rate_limit_per_minute?: number | null
  rate_limit_per_day?: number | null
  org_role?: AccessKeyOrgRole
  group_id?: string | null
}

export type AccessKeyUpdate = Partial<
  Pick<
    AccessKeyCreate,
    | 'name'
    | 'project_ids'
    | 'expires_at'
    | 'rate_limit_per_minute'
    | 'rate_limit_per_day'
  >
>

export interface AccessKeyCreated {
  key: AccessKey
  /** The full key. Shown exactly once. */
  secret: string
}

export interface AccessKeyPage {
  items: AccessKey[]
  next_cursor: string | null
}

export interface AccessKeyUsagePoint {
  day?: string | null
  method?: string | null
  route?: string | null
  requests: number
  errors: number
  avg_duration_ms?: number | null
}

export interface AccessKeyUsageSummary {
  key_id: string
  from: string
  to: string
  granularity: 'day' | 'route'
  total_requests: number
  total_errors: number
  items: AccessKeyUsagePoint[]
}

export interface AccessKeyUsageEvent {
  id: number
  api_key_id: string | null
  key_prefix: string
  organization_id: string | null
  user_id: string | null
  request_id: string | null
  method: string | null
  route: string | null
  project_id: string | null
  status_code: number | null
  duration_ms: number | null
  scope_used: string | null
  ip_address: string | null
  user_agent: string | null
  request_bytes: number | null
  response_bytes: number | null
  created_at: string
}

export interface AccessKeyUsageEventPage {
  items: AccessKeyUsageEvent[]
  next_cursor: number | null
}

/**
 * Who may grant a scope (see app/core/scopes.py):
 * - `any`: every key
 * - `full_data_role`: personal keys, org keys with CONTRIBUTOR or ORG_ADMIN
 * - `org_admin`: org keys created by an org-wide admin
 * - `org_admin_role`: personal keys, org keys with role ORG_ADMIN
 * - `personal_only`: personal keys
 * - `superadmin`: personal keys created by a superadmin
 */
export type ScopeGrantable =
  | 'any'
  | 'full_data_role'
  | 'org_admin'
  | 'org_admin_role'
  | 'personal_only'
  | 'superadmin'

export interface ScopeDefinition {
  name: string
  description_de: string
  description_en: string
  /** French text (core 2.38); older servers omit it. */
  description_fr?: string
  implies: string[]
  grantable: ScopeGrantable | string
  source?: string
}

export interface ScopePreset {
  id: string
  scopes: string[]
}

export interface ScopeCatalog {
  scopes: ScopeDefinition[]
  /** Preset id -> scope names (benchmark_read, benchmark_submit, org_full, full_access, ...). */
  presets: Record<string, string[]>
  /** The deployment's per-key request limits (defaults and maximum). */
  limits?: {
    default_per_minute: number
    default_per_day: number
    max_per_minute: number
    max_per_day: number
  }
}

/** Answer of GET /api/v1/me for an access key. */
export interface AccessKeyWhoAmI {
  principal: {
    kind: string
    key_prefix?: string | null
    scopes?: string[]
    project_ids?: string[] | null
    organization?: { id: string; name: string; slug?: string } | null
    group?: { id: string; name: string } | null
    expires_at?: string | null
    rate_limit?: { per_minute: number | null; per_day: number | null } | null
  }
  user?: {
    id: string
    username?: string | null
    name?: string | null
    is_service_account?: boolean
  } | null
}

export type AccessKeyTestResult =
  | { ok: true; me: AccessKeyWhoAmI }
  | { ok: false; status: number; code: string | null; message: string }
