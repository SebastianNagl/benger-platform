/**
 * Shared types for the EvaluationResults component family.
 *
 * NOTE on `SampleEvaluationResult`: this is a LOCAL interface whose shape is
 * deliberately DIFFERENT from the `EvaluationResultSummary` exported by
 * `@/lib/api/types.ts` (that one has `id`/`task_id`/`metrics`; this one
 * has `evaluation_id`/`results_by_config`/`progress`). They are not
 * interchangeable. This file was extracted verbatim from
 * `EvaluationResults.tsx` to share the shape between the orchestrator, the
 * `useResultsData` hook, and the `ResultsModal`.
 */

import type { TimeoutRetries } from '@/lib/api/evaluations'

/** Statistics data structure from computeStatistics API */
export interface StatisticsData {
  by_model?: Record<
    string,
    {
      model_name?: string
      metrics: Record<
        string,
        {
          mean: number
          std: number
          se?: number
          ci_lower: number
          ci_upper: number
          n: number
        }
      >
      sample_count: number
    }
  >
}

/** Statistical methods that can be selected for display */
export type StatisticalMethod =
  | 'ci'
  | 'se'
  | 'std'
  | 'ttest'
  | 'bootstrap'
  | 'cohens_d'
  | 'cliffs_delta'
  | 'correlation'

// Data structure for chart visualization
export interface ChartData {
  model_id: string
  model_name?: string
  metrics: Record<string, number>
  samples_evaluated: number
}

export interface SampleEvaluationResult {
  evaluation_id: string
  model_id: string
  // Every model the run graded; model_id is 'unknown' for a run over
  // several models (or over submitted answers only).
  evaluated_model_ids?: string[]
  status: string
  created_at: string | null
  completed_at: string | null
  samples_evaluated: number
  sample_results_count: number
  error_message: string | null
  /** Judge gradings that saw no case facts although the task had a
   * facts-like field (eval_metadata.gradings_without_facts). */
  gradings_without_facts?: number
  /** Cells retried after their judge calls timed out
   * (eval_metadata.timeout_retries). */
  timeout_retries?: TimeoutRetries | null
  evaluation_configs: Array<{
    id: string
    metric: string
    display_name?: string
    metric_type?: string
    metric_parameters?: Record<string, any>
    prediction_fields: string[]
    reference_fields: string[]
    enabled: boolean
  }>
  results_by_config: Record<
    string,
    {
      field_results: Array<{
        combo_key: string
        prediction_field: string
        reference_field: string
        scores: Record<string, number>
      }>
      aggregate_score: number | null
    }
  >
  progress: {
    samples_passed: number
    samples_failed: number
    samples_errored?: number
    samples_skipped: number
  }
}

export interface ProjectEvaluationResults {
  project_id: string
  evaluations: SampleEvaluationResult[]
  total_count: number
}

/** A grading that waits for a teacher's release (current_scores.pick_cells). */
export interface CellDraft {
  value: number
  /** The waiting review status ("draft", or the overlay's own status). */
  review_status: string | null
  created_at: string | null
  task_evaluation_id: string
}

/** Per-task/model data table payload from getProjectResultsByTaskModel. */
export interface TaskModelData {
  evaluation_id: string
  models: string[]
  model_names: Record<string, string>
  /** File-safe labels for annotator columns (account id + pseudonym).
   *  `model_names` can hold a real name; a download must not. */
  model_export_labels?: Record<string, { id: string; name: string }>
  // Annotator columns labelled by real name only because of an admin's
  // real-name switch (the grid marks them).
  real_name_columns?: string[]
  tasks: Array<{
    task_id: string
    task_preview: string
    scores: Record<string, number>
    has_annotation?: boolean
    generation_models?: string[]
    annotator_columns?: string[]
    /** Per column, the grading that waits for a teacher's release: shown
     *  next to the score as a draft, never instead of it. */
    drafts?: Record<string, CellDraft>
    /** Model columns without a score whose newest generation failed: the
     *  model gave no answer. */
    failed_generations?: Record<string, FailedGenerationCell>
    /** Model columns whose scored answer was cut off at max_tokens. */
    truncated_models?: string[]
  }>
  summary: Record<
    string,
    {
      avg: number
      count: number
      model_name: string
      /** Tasks without a score because the model gave no answer. */
      no_answer?: number
      /** Scored answers cut off at max_tokens. */
      truncated?: number
    }
  >
}

/** A model column's cell whose newest generation failed. */
export interface FailedGenerationCell {
  error_message: string | null
  structure_key: string | null
  finish_reason?: string | null
  /** The failed call used up max_tokens (null for older rows). */
  truncated?: boolean | null
}

/** Generation-result rows shown in the modal's Generation tab. */
export type GenerationData = Array<{
  task_id: string
  model_id: string
  generation_id: string
  status: string
  result?: {
    generated_text?: string
    reasoning?: string | null
    created_at?: string
    usage_stats?: Record<string, any>
    /** The answer was cut off at max_tokens. */
    truncated?: boolean
    finish_reason?: string | null
    fields?: Record<string, any>
  }
  generated_at?: string
  generation_time_seconds?: number
  prompt_used?: string
  parameters?: Record<string, any>
  error_message?: string
  structure_key?: string
}>

/** Per-task evaluation rows shown in the modal's Evaluation tab. */
export interface EvaluationDetailData {
  task_id: string
  model_id: string
  results: Array<{
    id: string
    evaluation_id: string
    /** The row's evaluation config (null for legacy rows without one). */
    evaluation_config_id?: string | null
    /** The current score of its cell; false for history rows and drafts. */
    is_current?: boolean
    /** The row's release state: null when never held, "released", else the
     *  status of a draft waiting for a teacher's release. */
    review_status?: string | null
    /** The draft of its cell that waits for a teacher's release. */
    is_waiting_draft?: boolean
    /** How the grading came about: "submit", "regrade", "batch" or "gap_fill" (null for
     *  model generations, human gradings and most rows before core 2.101). */
    grading_origin?: string | null
    /** A plain batch row that is not the student's grade ("Batch-Ergebnis"). */
    is_batch_result?: boolean
    /** False when the row is research data for its subject. */
    is_official?: boolean
    /** The official config this row stands in for when that config has no
     * score for the subject (another config of the method graded it). */
    stands_in_for_config_id?: string | null
    /** The display name of the row's evaluation config, when it has one. */
    evaluation_config_label?: string | null
    field_name: string
    answer_type: string
    ground_truth: any
    prediction: any
    /** Set when the text shown is a stored cut copy whose full text could
     * not be read back. */
    ground_truth_cut?: boolean
    prediction_cut?: boolean
    metrics: Record<string, any>
    passed: boolean
    confidence_score?: number
    error_message?: string
    processing_time_ms?: number
    created_at?: string
    evaluation_context?: {
      evaluation_type: string
      status: string
      eval_metadata?: Record<string, any>
    }
  }>
  total_count: number
  message?: string
}

/** Annotation rows shown in the modal's Annotation tab. */
export type AnnotationData = Array<{
  id: string
  task_id: number
  completed_by: string
  result: Array<{
    value: any
    from_name: string
    to_name: string
    type: string
    [key: string]: any
  }>
  was_cancelled: boolean
  withdrawn_at?: string | null
  withdrawal_reason?: string | null
  ground_truth: boolean
  lead_time?: number
  created_at: string
  updated_at?: string
  metadata?: Record<string, any>
}>
