/**
 * TypeScript types for Label Studio aligned structures
 *
 * These types represent the new project-based architecture that follows
 * Label Studio patterns while preserving BenGER's LLM capabilities.
 */

// Project types
/** One exam tool a project enables (`projects.exam_tools.tools[]`). */
export interface ExamToolEntry {
  id: string
  config?: Record<string, unknown>
}

/** Shape of `projects.exam_tools` (migration 127, /shared/exam_tools.py). */
export interface ExamToolsConfig {
  tools: ExamToolEntry[]
}

/** How automatic gradings reach participants (projects.grading_release_mode). */
export type GradingReleaseMode = 'immediate' | 'review'

export interface Project {
  id: string
  title: string
  description?: string
  created_by: string | number
  created_by_name?: string
  organization_id: string
  organization?: {
    id: string
    name: string
  }
  organizations?: Array<{
    id: string
    name: string
    // Group scope of this org attachment: null/absent = visible to the whole
    // org, set = only that group's members (+ org admins + the creator).
    group_id?: string | null
    // 'lti' when linking the exam to a learning platform activity created
    // the attachment (it stays whatever the visibility), 'manual' otherwise.
    attached_via?: 'manual' | 'lti' | null
  }>

  // Label Studio fields
  label_config?: string
  generation_structure?: string
  instructions?: string
  expert_instruction?: string
  show_instruction: boolean
  instructions_always_visible: boolean
  conditional_instructions?: Array<{
    id: string
    content: string
    weight: number
    ai_allowed?: boolean
  }> | null
  show_skip_button: boolean
  show_submit_button: boolean
  require_comment_on_skip: boolean
  require_confirm_before_submit: boolean
  skip_queue?: 'requeue_for_me' | 'requeue_for_others' | 'ignore_skipped'
  enable_empty_annotation: boolean
  // Note: Removed in migrations 411540fa6c40 and 95726e4be27e:
  // show_annotation_history, show_ground_truth_first, show_overlap_first,
  // overlap_cohort_percentage, color, sampling
  maximum_annotations: number
  min_annotations_to_start_training: number
  assignment_mode?: 'open' | 'manual' | 'auto'
  randomize_task_order?: boolean

  // Review & Korrektur
  review_enabled?: boolean
  review_mode?: 'in_place' | 'independent' | 'both'
  allow_self_review?: boolean
  korrektur_enabled?: boolean
  korrektur_config?: Array<{ value: string; background: string }>

  // Timer (extended feature)
  annotation_time_limit_enabled?: boolean
  annotation_time_limit_seconds?: number | null
  strict_timer_enabled?: boolean

  // false = the labeling UI blocks pasting text copied outside BenGER
  allow_external_paste?: boolean
  // false = the writer cannot hand in a file as the answer (overlay upload)
  allow_solution_upload?: boolean

  // Exam tools (Hilfsmittel) the writers may use; null = never chosen.
  // Written by the extended edition's endpoint only.
  exam_tools?: ExamToolsConfig | null

  // Handwritten solution uploads (extended): switch + model override
  // (null = the organization's default)
  handwriting_ocr_enabled?: boolean
  handwriting_ocr_model?: string | null

  // Safe Exam Browser gate (extended feature; read-only on the project)
  seb_required?: boolean

  // Check step for grading sheets (read-only; set by the extended edition):
  // a task rubric becomes active only after a person confirmed it
  rubric_review_required?: boolean
  // Creation-wizard draft (CORE 2.55, read-only): never listed; a discarded
  // draft whose purge has not finished shows in the superadmin deleted view.
  is_wizard_draft?: boolean

  // Restorable draft checkpoints (opt-in)
  restorable_checkpoints_enabled?: boolean
  checkpoint_interval_seconds?: number

  // Immediate evaluation (extended feature)
  immediate_evaluation_enabled?: boolean

  // Whether automatic gradings reach participants at once or wait for a
  // teacher's release. null: not stored, the project follows its configs;
  // effective_grading_release_mode (read-only) is the mode that applies.
  grading_release_mode?: GradingReleaseMode | null
  effective_grading_release_mode?: GradingReleaseMode
  // When a grade saved in the Korrektur reaches the participants
  // (projects.human_grade_release_mode); null or absent: immediate.
  human_grade_release_mode?: GradingReleaseMode | null

  // Peer review: participants may grade each other's submissions (feedback
  // only, never a grade). Only an effective role of ORG_ADMIN changes it.
  peer_review_enabled?: boolean

  // Per-project feature visibility flags (D4 from korrektur rework). Pure UI
  // gate — when false, the corresponding ConfigCard on the project detail
  // page is hidden; data and APIs stay untouched. Default true server-side,
  // except enable_questionnaires (default false). Read them through
  // projectSectionVisible (components/projects/projectSections).
  enable_annotation?: boolean
  enable_generation?: boolean
  enable_evaluation?: boolean
  enable_prompts?: boolean
  enable_questionnaires?: boolean

  // Total Generation rows for this project — feeds the Statistiken tile
  // when > 0; computed by routers/projects/helpers.calculate_generation_stats.
  generation_count?: number

  // EvaluationRun tallies — feed the Statistiken "Evaluations" tile and
  // contribute to progress_percentage when enable_evaluation is true.
  evaluation_count?: number
  evaluations_completed_count?: number

  // Completed analysis runs — the Statistiken "Analyses" tile (when > 0)
  // and the list badge; routers/projects/helpers.count_analysis_runs_by_project.
  analysis_count?: number

  // BenGER specific
  llm_model_ids?: string[]
  generation_config?: GenerationConfig
  evaluation_config?: Record<string, any>

  // Statistics (renamed to match API)
  num_tasks: number
  num_annotations: number
  task_count?: number // Legacy support
  annotation_count?: number // Legacy support
  min_annotations_per_task?: number // Minimum annotations required per task
  completed_tasks_count?: number // Number of tasks that meet min requirement
  progress_percentage?: number // Server-calculated progress (0-100)

  // Generation-related fields for /generation page
  generation_prompts_ready?: boolean // Whether all tasks have required prompts
  generation_config_ready?: boolean // Whether project has generation_structure config
  generation_models_count?: number // Number of configured models
  generation_completed?: boolean // Whether generation is complete for all tasks/models

  // Status
  is_archived: boolean

  // Visibility and access control
  is_private?: boolean
  is_public?: boolean
  public_role?: 'ANNOTATOR' | 'CONTRIBUTOR' | null
  organization_ids?: string[]
  // Timed access window (ISO 8601 UTC, null when unset; see
  // utils/projectWindow.ts).
  window_start_at?: string | null
  window_end_at?: string | null

  // Student-surface markers (extended): e.g. kind 'exam' |
  // 'flashcard_collection', origin 'student'. NULL for ordinary projects.
  kind?: string | null
  icon?: string | null
  // Caller-relative access info from the API (never stored):
  deleted_at?: string | null
  // 'attempted': the user keeps read access to their own submission after
  // the window closed, the project was archived or their membership ended.
  access_tier?: 'full' | 'participant' | 'attempted' | null
  participant_via?: 'share' | 'entitlement' | 'org_exam' | 'attempted' | null
  effective_role?: string | null
  // The backend's own edit decision for the caller (creator, superadmin or
  // an elevated membership in ANY of the project's orgs): the contribute
  // level, reading everything and grading. Never derived from the selected
  // organization context.
  can_edit?: boolean
  // The backend's admin decision for the caller: settings, setup, members,
  // imports, exports, runs and deletion. Superadmins, the project's
  // effective ORG_ADMINs, and the creator only of a project no organization
  // shares by hand; never a CONTRIBUTOR on an organization project.
  can_administer?: boolean
  can_manage_shares?: boolean
  // Who the caller reviews submissions as: staff, a peer (peer review on
  // and the caller a participant), or not at all.
  viewer_review_role?: 'staff' | 'peer' | null
  // A task of the project has its own access window (single-project
  // responses only): solver pages count the tasks the caller can reach.
  has_task_windows?: boolean
  // List rows only: nothing of the project opens to the caller yet. The
  // row carries only the id, title, type and opens_at; lists show it
  // greyed out with its opening time and never link it.
  locked?: boolean
  opens_at?: string | null
  origin?: string | null

  // Timestamps
  created_at: string
  updated_at?: string
}

export interface ProjectCreate {
  title: string
  description?: string
  // Project type (exam | flashcard_collection | null = generic). Editable
  // post-creation via PATCH for non-student projects; it is the single
  // source of truth for the student surfaces (Entdecken, deck workspace).
  kind?: string | null
  icon?: string | null
  label_config?: string
  generation_structure?: string
  expert_instruction?: string
  show_instruction?: boolean
  show_skip_button?: boolean
  enable_empty_annotation?: boolean
  llm_model_ids?: string[]
  is_private?: boolean
  // The organization the new project belongs to (the wizard's creation
  // target); omitted = private project. The API checks the membership.
  organization_id?: string | null
  is_public?: boolean
  public_role?: 'ANNOTATOR' | 'CONTRIBUTOR' | null
  // Scope the created org attachment to one organization group (null =
  // org-wide). Only meaningful for the single-org creation flow.
  organization_group_id?: string | null
}

export interface ProjectUpdate extends Partial<ProjectCreate> {
  is_archived?: boolean
  generation_structure?: string
  instructions?: string
  show_submit_button?: boolean
  require_comment_on_skip?: boolean
  require_confirm_before_submit?: boolean
  // Note: color and sampling removed in migration 95726e4be27e
  maximum_annotations?: number
  min_annotations_per_task?: number
  assignment_mode?: 'open' | 'manual' | 'auto'
  is_public?: boolean
  public_role?: 'ANNOTATOR' | 'CONTRIBUTOR' | null
  organization_ids?: string[]
  instructions_always_visible?: boolean
  allow_external_paste?: boolean
  allow_solution_upload?: boolean
  handwriting_ocr_enabled?: boolean
  handwriting_ocr_model?: string | null
  conditional_instructions?: Array<{
    id: string
    content: string
    weight: number
    ai_allowed?: boolean
  }> | null
  review_enabled?: boolean
  review_mode?: 'in_place' | 'independent' | 'both'
  allow_self_review?: boolean
  korrektur_enabled?: boolean
  korrektur_config?: Array<{ value: string; background: string }>
}

// Task Assignment types
export interface TaskAssignment {
  id: string
  task_id: number
  user_id: string
  user_name?: string
  user_email?: string
  assigned_by: string
  status: 'assigned' | 'in_progress' | 'completed' | 'skipped'
  priority: number
  due_date?: string
  notes?: string
  assigned_at: string
  started_at?: string
  completed_at?: string
  // 'task' = annotator assignment; 'annotation'/'generation' = item-level
  // Korrektur grader assignment. Used to split the Assigned-To vs Graders
  // columns on the project data page.
  target_type?: 'task' | 'annotation' | 'generation'
}

// Lightweight {id, name} pair for the people who actually did work on a task.
export interface TaskPerson {
  id: string
  name: string
}

export interface AssignTasksRequest {
  task_ids: string[]
  user_ids: string[]
  distribution: 'manual' | 'round_robin' | 'random' | 'load_balanced'
  priority?: number
  due_date?: string
  notes?: string
}

// Task types
/**
 * A task's own schedule switch: null inherits the project's value, 'own'
 * uses the task's (services/shared/project_window.py).
 */
export type TaskWindowMode = 'own' | null

/** The schedule fields of PATCH /projects/{id}/tasks/{taskId}. */
export interface TaskSchedule {
  window_mode: TaskWindowMode
  window_start_at: string | null
  window_end_at: string | null
  time_limit_mode: TaskWindowMode
  time_limit_seconds: number | null
}

export interface Task {
  id: string
  inner_id?: number
  // The task's name in its project (null when it has none; then it shows
  // as "Aufgabe {inner_id}", see taskDisplayLabel).
  title?: string | null
  // The task's own schedule (null modes inherit the project's access window
  // and time limit) and what governs the task now; see TaskSchedule.
  window_mode?: TaskWindowMode
  window_start_at?: string | null
  window_end_at?: string | null
  time_limit_mode?: TaskWindowMode
  time_limit_seconds?: number | null
  effective_window_start_at?: string | null
  effective_window_end_at?: string | null
  window_source?: 'task' | 'project'
  window_state?: 'none' | 'upcoming' | 'open' | 'closed'
  effective_time_limit_seconds?: number | null
  project_id: string
  data: Record<string, any> // Flexible JSON data
  meta?: Record<string, any>
  is_labeled: boolean
  total_annotations: number
  cancelled_annotations: number
  total_generations: number
  // Distinct model ids that produced generations for this task — drives the
  // per-task "all generations" modal (one tab per model).
  generation_models?: string[]
  // Display names of those models by id (a custom model's id is a random
  // custom-<uuid>); a model the catalog does not list has no entry.
  generation_model_names?: Record<string, string>

  // BenGER specific
  llm_responses?: Record<string, any>
  llm_evaluations?: Record<string, any>

  created_at: string
  updated_at?: string

  // Tagging system (Issue #262)
  tags?: string[]

  // Task assignments - users assigned to this task
  assignments?: TaskAssignment[]

  // Who actually annotated / reviewed this task (distinct from assignments).
  // annotators = Annotation.completed_by; reviewers = Annotation.reviewed_by.
  annotators?: TaskPerson[]
  reviewers?: TaskPerson[]

  // Every grading sheet (Bewertungsbogen) of the task that is not archived,
  // active first. Only for readers of every task's content; data.bewertungsbogen
  // mirrors the active one only.
  rubrics?: TaskRubricSummary[]
}

export interface TaskRubricSummary {
  id: string
  title: string | null
  status: 'active' | 'second_active' | 'candidate'
  // null while no check is recorded, else 'confirmed' / 'unusable'
  review_state: string | null
  source: string
  generator_model_id: string | null
  generator_model_name: string | null
  total_points: number
}

// Annotation types
export interface Annotation {
  id: string
  task_id: number
  project_id: string
  completed_by: string
  result: AnnotationResult[]
  draft?: AnnotationResult[]
  was_cancelled: boolean
  ground_truth: boolean
  lead_time?: number // seconds
  prediction_scores?: Record<string, number>
  /** Set when the author withdrew the submission or an editor returned it
   * (then `was_cancelled` is true as well). `withdrawn_by` differs from
   * `completed_by` for a return. */
  withdrawn_at?: string | null
  withdrawn_by?: string | null
  withdrawal_reason?: string | null
  /** Handed in after the task's access window closed (an exam timer
   * session still ran); `created_at` is when. Set by the server only. */
  submitted_late?: boolean
  created_at: string
  metadata?: Record<string, any>
  updated_at?: string
}

export interface AnnotationCreate {
  result: AnnotationResult[]
  draft?: AnnotationResult[]
  was_cancelled?: boolean
  lead_time?: number
  // Enhanced timing (Issue #1208)
  active_duration_ms?: number
  focused_duration_ms?: number
  tab_switches?: number
  instruction_variant?: string
}

export interface AnnotationResult {
  value: any
  from_name: string
  to_name: string
  type: string
  // Additional fields based on annotation type
  [key: string]: any
}

// Prediction types
export interface Prediction {
  id: string
  task_id: number
  model_version?: string
  result: AnnotationResult[]
  score?: number
  model_name?: string
  model_backend?: string
  created_at: string
}

// Import/Export types
export interface ImportResult {
  created: number
  total: number
  project_id: string
  failed?: number
  errors?: string[]
}

export interface ExportOptions {
  format: 'json' | 'csv' | 'tsv' | 'coco' | 'conll'
  include_annotations?: boolean
  include_predictions?: boolean
  filters?: Record<string, any>
}

// Label configuration types
export interface LabelConfig {
  controls: LabelControl[]
}

export interface LabelControl {
  name: string
  type: 'Labels' | 'TextArea' | 'Choices' | 'Rating' | 'Number'
  to_name?: string
  required?: boolean
  placeholder?: string
  rows?: number
  choices?: string[]
  labels?: LabelOption[]
  min?: number
  max?: number
}

export interface LabelOption {
  value: string
  background?: string
  hotkey?: string
}

// API response types
export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  pages: number
}

// LLM specific types (BenGER features)
export interface LLMGenerationConfig {
  model_ids?: string[]
  prompt_template?: string
  temperature?: number
  max_tokens?: number
  task_ids?: number[]
}

// Generation Config Types (Issue #762)
export interface PromptStructure {
  name: string
  description?: string
  system_prompt: string | Record<string, any>
  instruction_prompt: string | Record<string, any>
  evaluation_prompt?: string | Record<string, any>
  /** Skipped by implicit "all structures" generation fallbacks (e.g. a
   * Bewertungsbogen prompt referenced by the rubric judge). */
  exclude_from_generation?: boolean
}

export interface GenerationConfig {
  selected_configuration?: {
    models?: string[]
    active_structures?: string[]
    prompts?: {
      system?: string
      instruction?: string
    }
    parameters?: {
      temperature?: number
      max_tokens?: number
      batch_size?: number
      seed?: number
    }
    presentation_mode?: string
    model_configs?: Record<string, any>
  }
  /** Project-level default trials per task-model combination
   * (multi-run feature, migration 041). Optional — server defaults to 1
   * when absent. Per-trigger overrides take precedence in the worker. A
   * null in a PATCH deletes the key (back to the server default). */
  runs_per_task?: number | null
  /** Strategy used to pre-fill per-model parameters when a model is added
   * to the selection. `recommended` pulls from each model's catalog
   * `recommended_parameters` block; `minimum` uses each model's
   * `parameter_constraints.temperature.min` (lowest stable value); `custom`
   * uses the values entered into the project-level Defaults inputs.
   * Constraint clamping (e.g. GPT-5 forces temp=1.0) always wins regardless
   * of mode. Default: `recommended` when absent. */
  defaults_mode?: 'recommended' | 'minimum' | 'custom'
  prompt_structures?: Record<string, PromptStructure>
  detected_data_types?: string[]
  available_options?: Record<string, any>
}

export interface LLMResponse {
  model_id: string
  response: string
  metadata?: Record<string, any>
  created_at: string
}

export interface LLMEvaluation {
  model_id: string
  scores: Record<string, number>
  details?: Record<string, any>
  created_at: string
}
