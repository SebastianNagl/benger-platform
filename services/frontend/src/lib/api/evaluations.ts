/**
 * Evaluations API client
 * Handles evaluation, model, and data-related operations
 */

import type { ResultJudgesByConfig } from '@/lib/evaluation/evalName'
import type { SheetRef } from '@/lib/evaluation/gradingSheets'
import { translate } from '@/lib/utils/translate'

import { BaseApiClient } from './base'
import type { HistorySeries, ImmediateEvaluationData } from './evaluation-types'
import {
  AddPromptsResponse,
  AnnotationStatistics,
  EvaluationResultSummary,
  EvaluationType,
  HumanEvaluationConfigCreate,
  HumanEvaluationConfigResponse,
  HumanEvaluationResultSummary,
  HumanEvaluationSetupResponse,
  LLMModel,
  LLMModelResponse,
  ProjectType,
  SyntheticDataGenerationHistory,
  SyntheticDataGenerationRequest,
  SyntheticDataGenerationResponse,
  TaskData,
  UploadResponse,
  UploadedDataResponse,
} from './types'

/** One organization the caller may bill for runs on a project. */
export interface BillingOption {
  id: string
  name: string
  /** Display names of the providers the org has keys for there. */
  providers: string[]
}

export interface BillingOptions {
  /** The org the default rule bills when nothing is chosen (null = personal keys). */
  default_organization_id: string | null
  options: BillingOption[]
}

/** Result of a pause/resume/retry lifecycle action on a run (issue #198). */
/** A batch run's cells retried after their judge calls timed out
 * (eval_metadata.timeout_retries, services/workers/tasks.py
 * _retry_cell_after_timeout): retried at least once, waiting for or running
 * a retry, graded by one, still timed out after the last. */
export interface TimeoutRetries {
  cells: number
  pending: number
  recovered: number
  failed: number
}

export interface EvaluationLifecycleResult {
  evaluation_id: string
  action: 'pause' | 'resume' | 'retry'
  /** False when the run was not in a state the action applies to. */
  changed: boolean
  previous_status?: string | null
  status: string
  retry_count?: number | null
  celery_task_id?: string | null
  message: string
}

/** How many current gradings of one config rest on an older basis. */
export interface OutdatedGradingsConfig {
  config_id: string
  metric: string
  display_name?: string | null
  /** A method a person grades (counted per grader). */
  human: boolean
  /** Current gradings the verdict ran on. */
  graded: number
  outdated: number
  /** Graded along another sheet than the task has now, or with another
   *  grading scheme than the config holds now. */
  reasons: { sheet: number; scheme: number }
}

/** `GET /evaluations/projects/{id}/outdated-gradings` (edit rights). */
export interface OutdatedGradings {
  project_id: string
  total: number
  ai: number
  human: number
  configs: OutdatedGradingsConfig[]
}

export class EvaluationsClient extends BaseApiClient {
  // Dashboard statistics
  async getDashboardStats(): Promise<{
    project_count: number
    task_count: number
    annotation_count: number
    generations_count: number
    evaluations_count: number
    analyses_count: number
    /** @deprecated alias of generations_count */
    projects_with_generations: number
    /** @deprecated alias of evaluations_count */
    projects_with_evaluations: number
  }> {
    return this.request('/dashboard/stats', { retryUnavailable: false })
  }

  async getEvaluations(): Promise<EvaluationResultSummary[]> {
    return this.request('/evaluations')
  }

  async getEvaluationStatus(evaluationId: string): Promise<{
    id: string
    status: string
    message?: string
    progress?: number
  }> {
    // Live status: never served from the 30 s GET cache.
    return this.request(`/evaluation/status/${evaluationId}`, {
      cache: 'no-store',
    })
  }

  /**
   * Fetch the SampleEvaluationResult for a single evaluation row (drill-down
   * page). Backed by `/api/evaluations/run/results/{id}` — includes evaluation_configs,
   * results_by_config, aggregated_metrics, eval_metadata (with judges_by_config
   * for the multi-run/multi-judge feature, migration 042).
   */
  async getResults(evaluationId: string): Promise<any> {
    return this.request(`/evaluations/run/results/${evaluationId}`)
  }

  /** Per-sample drill-down for a completed evaluation. Paginated. */
  async getSamples(
    evaluationId: string,
    params: { page?: number; page_size?: number } = {},
  ): Promise<{
    items: Array<Record<string, unknown>>
    total: number
    page: number
    page_size: number
    has_next: boolean
  }> {
    const page = params.page ?? 1
    const pageSize = params.page_size ?? 100
    return this.request(
      `/evaluations/${evaluationId}/samples?page=${page}&page_size=${pageSize}`,
    )
  }

  /** Confusion matrix for one classification field within an evaluation. */
  async getConfusionMatrix(
    evaluationId: string,
    fieldName: string,
  ): Promise<unknown> {
    return this.request(
      `/evaluations/${evaluationId}/confusion-matrix?field_name=${encodeURIComponent(fieldName)}`,
    )
  }

  // Model operations
  async getModels(): Promise<LLMModel[]> {
    return this.request('/models')
  }

  async getLLMModels(): Promise<LLMModelResponse[]> {
    return this.request('/llm-models')
  }

  async getLLMModel(id: string): Promise<LLMModelResponse> {
    return this.request(`/llm-models/${id}`)
  }

  // Task evaluation configuration - REMOVED
  // These endpoints were removed as part of the Task→Project migration.
  // The backend no longer supports task-evaluation-configs.

  // Generation status endpoint
  async getGenerationStatus(generationId: string): Promise<{
    id: string
    status: string
    task_id: string
    model_id: string
    responses_generated: number
    error_message?: string
    created_at: string
    started_at?: string
    completed_at?: string
  }> {
    return await this.request(`/generation/status/${generationId}`, {
      method: 'GET',
      cache: 'no-store',
    })
  }

  // Get recent generation statuses for a task
  async getTaskGenerationStatuses(taskId: string): Promise<
    {
      id: string
      status: string
      task_id: string
      model_id: string
      responses_generated: number
      error_message?: string
      created_at: string
      started_at?: string
      completed_at?: string
    }[]
  > {
    return await this.request(`/tasks/${taskId}/generation-statuses`, {
      method: 'GET',
    })
  }

  // Get generation result for a specific task-model combination
  async getGenerationResult(
    taskId: string,
    modelId: string,
    structureKey?: string,
    includeHistory?: boolean,
  ): Promise<{
    task_id: string
    model_id: string
    results: Array<{
      task_id: string
      model_id: string
      generation_id: string
      status: string
      result?: Record<string, any>
      generated_at?: string
      generation_time_seconds?: number
      prompt_used?: string
      parameters?: Record<string, any>
      error_message?: string
      structure_key?: string
      created_by?: string
      created_by_name?: string
    }>
  }> {
    const params = new URLSearchParams({
      task_id: taskId,
      model_id: modelId,
    })
    if (structureKey) {
      params.append('structure_key', structureKey)
    }
    if (includeHistory) {
      params.append('include_history', 'true')
    }
    return await this.request(
      `/generation/generation-result?${params.toString()}`,
      { method: 'GET' },
    )
  }

  // Get per-task evaluation results for a task-model combination.
  // `generationId` (optional) locks the response to evaluations of one
  // exact generation — used by the result modal so its Generation and
  // Evaluation tabs describe the same generation_id.
  async getTaskEvaluation(
    taskId: string,
    modelId: string,
    includeHistory: boolean = true,
    generationId?: string,
    scope?: {
      /** Only rows of these evaluation configs. */
      evaluationConfigIds?: string[]
      /** Only rows of this method group's configs. */
      methodGroup?: string | null
      /** False leaves out rows that are research data for their subject. */
      includeResearch?: boolean
    },
  ): Promise<{
    task_id: string
    model_id: string
    results: Array<{
      id: string
      evaluation_id: string
      /** The row's evaluation config (null for legacy rows without one). */
      evaluation_config_id?: string | null
      /** The current score of its cell; false for history rows. */
      is_current?: boolean
      /** False when the row is research data for its subject. */
      is_official?: boolean
      field_name: string
      answer_type: string
      ground_truth: any
      prediction: any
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
  }> {
    const params = new URLSearchParams({
      task_id: taskId,
      model_id: modelId,
    })
    if (!includeHistory) {
      params.append('include_history', 'false')
    }
    if (generationId) {
      params.append('generation_id', generationId)
    }
    if (scope?.evaluationConfigIds?.length) {
      params.append(
        'evaluation_config_ids',
        scope.evaluationConfigIds.join(','),
      )
    }
    if (scope?.methodGroup) {
      params.append('method_group', scope.methodGroup)
    }
    if (scope?.includeResearch === false) {
      params.append('include_research', 'false')
    }
    return await this.request(
      `/evaluations/sample-result?${params.toString()}`,
      { method: 'GET' },
    )
  }

  // Task types and evaluation types
  async getTaskTypes(): Promise<ProjectType[]> {
    return this.request('/task-types')
  }

  async getTaskType(id: string): Promise<ProjectType> {
    return this.request(`/task-types/${id}`)
  }

  async getEvaluationTypes(
    taskTypeId?: string,
    category?: string,
  ): Promise<EvaluationType[]> {
    const params = new URLSearchParams()
    if (taskTypeId) params.append('task_type_id', taskTypeId)
    if (category) params.append('category', category)
    const endpoint = params.toString()
      ? `/evaluation-types?${params.toString()}`
      : '/evaluation-types'
    return this.request(endpoint)
  }

  async getEvaluationType(id: string): Promise<EvaluationType> {
    return this.request(`/evaluation-types/${id}`)
  }

  // Prompts removed in Issue #759 - use generation_structure in project settings instead

  // Data operations -  to support both questions and prompts
  async uploadData(
    file: File,
    taskId: string,
    description?: string,
  ): Promise<UploadResponse> {
    try {
      // Validate inputs
      if (!file) {
        throw new Error(translate('evaluation.upload.fileRequired'))
      }
      if (!taskId) {
        throw new Error(translate('evaluation.upload.taskIdRequired'))
      }

      // Parse the file content
      let fileContent: string

      // Handle both modern browsers and test environments
      if (typeof file.text === 'function') {
        fileContent = await file.text()
      } else {
        // Fallback for environments that don't support File.text()
        fileContent = await new Promise((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(reader.result as string)
          reader.onerror = (error) =>
            reject(
              new Error(
                translate('evaluation.upload.readFailed', {
                  error: String(error),
                }),
              ),
            )
          reader.readAsText(file)
        })
      }

      // Validate file content
      if (!fileContent.trim()) {
        throw new Error(translate('evaluation.upload.emptyFile'))
      }

      let data: any[]
      try {
        data = JSON.parse(fileContent)
      } catch (parseError) {
        throw new Error(translate('evaluation.upload.invalidJson'))
      }

      // Validate data format
      if (!Array.isArray(data)) {
        throw new Error(translate('evaluation.upload.notArray'))
      }

      if (data.length === 0) {
        throw new Error(translate('evaluation.upload.noItems'))
      }

      // Auto-detect content type based on structure
      const firstItem = data[0]
      let contentType: 'questions' | 'prompts'

      if (firstItem.question !== undefined && firstItem.answer !== undefined) {
        contentType = 'questions'
      } else if (firstItem.prompt !== undefined) {
        contentType = 'prompts'
      } else {
        throw new Error(translate('evaluation.upload.unknownContentType'))
      }

      if (contentType === 'questions') {
        // Transform questions to the format expected by add-questions endpoint
        const transformedQuestions = data.map((q: any, index: number) => {
          try {
            // Extract the actual question data from the wrapper
            if (q.question_data) {
              return q.question_data
            } else if (q.data) {
              return q.data
            } else {
              return q
            }
          } catch (transformError) {
            throw new Error(
              translate('evaluation.upload.invalidQuestion', {
                index,
                error: String(transformError),
              }),
            )
          }
        })

        // Use the add-questions endpoint for question data
        const response = await this.request(`/tasks/${taskId}/add-questions`, {
          method: 'POST',
          body: JSON.stringify({ questions: transformedQuestions }),
        })

        // Validate response
        if (!response) {
          throw new Error(translate('evaluation.upload.noResponse'))
        }

        // Transform response to match expected UploadResponse format
        return {
          message:
            response.message || translate('evaluation.api.questionsUploaded'),
          data_id: taskId,
          task_id: taskId,
          status: response.success !== false ? 'success' : 'error',
          uploaded_items: response.added_count || transformedQuestions.length,
        }
      } else {
        // Handle prompts
        const transformedPrompts = data.map((p: any, index: number) => {
          try {
            return {
              prompt: p.prompt,
              expected_output: p.expected_output,
              metadata: p.metadata || {},
            }
          } catch (transformError) {
            throw new Error(
              translate('evaluation.upload.invalidPrompt', {
                index,
                error: String(transformError),
              }),
            )
          }
        })

        // Use the add-prompts endpoint for prompt data
        const response = await this.addPromptsToTask(taskId, transformedPrompts)

        // Transform response to match expected UploadResponse format
        return {
          message:
            response.message || translate('evaluation.api.promptsUploaded'),
          data_id: taskId,
          task_id: taskId,
          status: response.success ? 'success' : 'error',
          uploaded_items: response.added_count || transformedPrompts.length,
        }
      }
    } catch (error) {
      //  error handling with specific error types
      if (error instanceof Error) {
        // Re-throw with more context
        throw new Error(
          translate('evaluation.upload.failed', { error: error.message }),
        )
      } else {
        throw new Error(translate('evaluation.upload.failedUnknown'))
      }
    }
  }

  // Import Universal Template (creates task + imports data)
  async importUniversalTemplate(file: File): Promise<any> {
    const formData = new FormData()
    formData.append('file', file)

    return this.request('/import', {
      method: 'POST',
      body: formData,
    })
  }

  async getUploadedData(): Promise<UploadedDataResponse[]> {
    return this.request('/uploaded-data')
  }

  async deleteUploadedData(dataId: string): Promise<void> {
    return this.request(`/uploaded-data/${dataId}`, {
      method: 'DELETE',
    })
  }

  async getProjects() {
    return this.request('/projects')
  }

  async getProject(id: number) {
    return this.request(`/projects/${id}`)
  }

  async getProjectTasks(projectId: string): Promise<TaskData[]> {
    // NO FALLBACK - Errors must be visible for scientific rigor
    const response = await this.request(`/projects/${projectId}/tasks`)
    return response?.results || []
  }

  async getTaskCompletionStats(
    taskId: string,
  ): Promise<{ completed: number; total: number; completionRate: number }> {
    // NO FALLBACK - Errors must be visible for scientific rigor
    // Try dedicated endpoint first, fall back to task-based calculation (but not silent zeros)
    try {
      const stats = await this.request(`/projects/${taskId}/completion-stats`)
      return {
        completed: stats.completed,
        total: stats.total,
        completionRate: stats.completion_rate,
      }
    } catch (statsError) {
      // If dedicated endpoint fails, calculate from tasks (but still propagate errors)
      const tasks = await this.getProjectTasks(taskId)
      const completed = tasks.filter((task) => task.is_labeled).length
      const total = tasks.length
      const completionRate =
        total > 0 ? Math.round((completed / total) * 100) : 0
      return { completed, total, completionRate }
    }
  }

  // Synthetic data generation
  async generateSyntheticData(
    request: SyntheticDataGenerationRequest,
  ): Promise<SyntheticDataGenerationResponse> {
    return this.request('/synthetic-data/generate', {
      method: 'POST',
      body: JSON.stringify(request),
    })
  }

  async getSyntheticDataGenerations(): Promise<
    SyntheticDataGenerationHistory[]
  > {
    return this.request('/synthetic-data/generations')
  }

  // Metrics support
  async getSupportedMetrics(taskType?: string): Promise<{
    status: string
    metrics?: string[]
    task_type?: string
    supported_metrics?: string[]
  }> {
    const endpoint = taskType
      ? `/supported-metrics?task_type=${taskType}`
      : '/supported-metrics'
    return this.request(endpoint)
  }

  // NEW: LLM Interactions Dashboard endpoints
  async getTaskData(taskId: string): Promise<{
    tasks: Array<{
      id: number
      question: string
      prompts: string
      case_data: any
      reference_answers: string[]
      human_annotators: Record<
        string,
        {
          name: string
          answers: string[]
          reasoning: string
          choices: string[]
        }
      >
    }>
    error?: string // For development error handling
    project_id?: string
    attempts?: number
  }> {
    return this.request(`/tasks/${taskId}/data`)
  }

  async getTaskResponses(taskId: string): Promise<{
    responses: Array<{
      id: string
      model_id: number
      task_data_id?: number
      response_text: string
      prompt_id: string
      prompt_name: string
      prompt_type: string
      created_at: string
    }>
  }> {
    return this.request(`/tasks/${taskId}/responses`)
  }

  async getTaskEvaluations(taskId: string): Promise<{
    evaluations: Array<{
      id: string
      model_id: number
      task_data_id?: number
      evaluation_result: any
      created_at: string
    }>
  }> {
    return this.request(`/tasks/${taskId}/evaluations`)
  }

  async getAnnotationOverview(taskId: string): Promise<AnnotationStatistics> {
    return this.request(`/tasks/${taskId}/annotation-overview`)
  }

  // Consolidated task data endpoint for unified table view
  async getConsolidatedTaskData(taskId: string): Promise<{
    rows: Array<{
      id: number
      question: string
      reference_answers: string[]
      context?: string
      userAnnotations: Record<string, any>
      modelResponses: Record<string, any>
      modelEvaluations: Record<string, any>
    }>
    users: Array<{ id: string; name?: string; email: string }>
    models: Array<{ id: string; name: string }>
    evaluationMethods: Array<{ id: string; name: string }>
    totalCount: number
  }> {
    return this.request(`/tasks/${taskId}/consolidated-data`)
  }

  // User API Keys Management
  async getUserApiKeys(): Promise<{
    api_key_status: {
      openai: boolean
      anthropic: boolean
      google: boolean
      deepinfra: boolean
      grok: boolean
      mistral: boolean
      cohere: boolean
    }
    available_providers: string[]
  }> {
    return this.request('/users/api-keys/status')
  }

  async setUserApiKey(provider: string, apiKey: string): Promise<void> {
    return this.request(`/users/api-keys/${provider}`, {
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    })
  }

  async removeUserApiKey(provider: string): Promise<void> {
    return this.request(`/users/api-keys/${provider}`, {
      method: 'DELETE',
    })
  }

  async testUserApiKey(
    provider: string,
    apiKey: string,
  ): Promise<{
    status: 'success' | 'error'
    message: string
  }> {
    return this.request(`/users/api-keys/${provider}/test`, {
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    })
  }

  async testSavedUserApiKey(provider: string): Promise<{
    status: 'success' | 'error'
    message: string
  }> {
    return this.request(`/users/api-keys/${provider}/test-saved`, {
      method: 'POST',
    })
  }

  /**
   * The organizations the caller may bill for generation and evaluation
   * runs on a project, with the providers each has keys for, and the org
   * the default rule picks when nothing is chosen.
   */
  async getBillingOptions(projectId: string): Promise<BillingOptions> {
    return this.request(
      `/users/api-keys/billing-options?project_id=${encodeURIComponent(projectId)}`,
    )
  }

  /**
   * The models the caller can run in a scope: on a project (the org a run
   * there dispatches with, or the payer picked for it), in an organization
   * (the wizard's creation target) or, without either, with the personal
   * keys.
   */
  async getAvailableModels(scope?: {
    projectId?: string
    organizationId?: string
    billingOrganizationId?: string
  }): Promise<
    Array<{
      id: string
      name: string
      description: string
      provider: string
      model_type: string
      capabilities: string[]
      config_schema: any
      default_config: any
      parameter_constraints?: Record<string, any> | null
      recommended_parameters?: Record<string, any> | null
      is_active: boolean
      created_at: string | null
      updated_at: string | null
      // BYOM: runnable custom models are included in the same flat array.
      // Officials carry is_official: true (or omit it); customs come back
      // with is_official: false plus endpoint/credential info.
      is_official?: boolean
      requires_api_key?: boolean
      has_credential?: boolean
      base_url?: string
      created_by?: string | null
    }>
  > {
    const params = new URLSearchParams()
    if (scope?.projectId) {
      params.set('project_id', scope.projectId)
      if (scope.billingOrganizationId)
        params.set('billing_organization_id', scope.billingOrganizationId)
    } else if (scope?.organizationId)
      params.set('organization_id', scope.organizationId)
    const query = params.toString()
    return this.request(
      `/users/api-keys/available-models${query ? `?${query}` : ''}`,
    )
  }

  /**
   * The official model catalog: every active catalog row with its provider,
   * whatever keys the caller holds. `getAvailableModels` lists only what the
   * caller can run in the current organization context, so it cannot say
   * which provider a model the caller cannot run belongs to.
   */
  async getPublicModelCatalog(): Promise<LLMModelResponse[]> {
    return this.request('/llm_models/public/models')
  }

  // Convert imported predictions to LLM responses
  async convertTaskPredictions(taskId: string): Promise<{
    message: string
    task_id: string
    converted_count: number
  }> {
    return this.request(`/tasks/${taskId}/convert-predictions`, {
      method: 'POST',
    })
  }

  // ============= HUMAN EVALUATION (Project-based) =============
  // These methods now use project-based endpoints that work with human evaluation sessions.
  //
  // BACKEND ENDPOINTS (see services/api/routers/evaluations.py):
  //   POST   /evaluations/human/session/start - Start evaluation session for project
  //   GET    /evaluations/human/config/{project_id} - Get human eval config for project
  //   GET    /evaluations/human/session/{session_id}/progress - Get session progress
  //   DELETE /evaluations/human/session/{session_id} - Delete evaluation session
  //   GET    /evaluations/human/session/{session_id}/next - Get next item to evaluate
  //   POST   /evaluations/human/preference/submit - Submit preference ranking
  //   POST   /evaluations/human/likert/submit - Submit likert scale evaluation
  //   GET    /evaluations/human/sessions/{project_id} - Get all sessions for project
  // =====================================================================

  async setupHumanEvaluation(
    config: HumanEvaluationConfigCreate,
  ): Promise<HumanEvaluationSetupResponse> {
    return this.request(`/evaluations/human/session/start`, {
      method: 'POST',
      body: JSON.stringify(config),
    })
  }

  async getHumanEvaluationConfig(
    projectId: string,
  ): Promise<HumanEvaluationConfigResponse> {
    return this.request(`/evaluations/human/config/${projectId}`, {
      method: 'GET',
    })
  }

  async getHumanEvaluationResults(
    sessionId: string,
  ): Promise<HumanEvaluationResultSummary> {
    return this.request(`/evaluations/human/session/${sessionId}/progress`, {
      method: 'GET',
    })
  }

  async deleteHumanEvaluation(sessionId: string): Promise<{
    session_id: string
    message: string
  }> {
    return this.request(`/evaluations/human/session/${sessionId}`, {
      method: 'DELETE',
    })
  }

  // Add Questions to Task
  async addQuestionsToTask(
    taskId: string,
    questions: Array<{
      question: string
      case?: string
      answer?: string[]
    }>,
  ): Promise<{
    success: boolean
    added_count: number
    message: string
    task_count?: number
  }> {
    return this.request(`/tasks/${taskId}/add-questions`, {
      method: 'POST',
      body: JSON.stringify({ questions }),
    })
  }

  // Add Prompts to Task
  async addPromptsToTask(
    taskId: string,
    prompts: Array<{
      prompt: string
      expected_output?: string
      metadata?: {
        temperature?: number
        max_tokens?: number
        prompt_type?: string
        context?: string
      }
    }>,
  ): Promise<AddPromptsResponse> {
    return this.request(`/tasks/${taskId}/add-prompts`, {
      method: 'POST',
      body: JSON.stringify({ prompts }),
    })
  }

  // Update Question in Task
  async updateTaskQuestion(
    taskId: string,
    questionIndex: number,
    questionData: {
      question?: string
      case?: string
      answer?: string[]
      reasoning?: string
      answer_config?: any
    },
  ): Promise<{
    success: boolean
    message: string
    updated_question: any
    updated_by: string
    updated_at: string
  }> {
    return this.request(`/tasks/${taskId}/questions/${questionIndex}`, {
      method: 'PATCH',
      body: JSON.stringify(questionData),
    })
  }

  // Delete Question from Task
  async deleteTaskQuestion(
    taskId: string,
    questionIndex: number,
  ): Promise<{
    success: boolean
    message: string
    deleted_question: string
    remaining_questions: number
    deleted_by: string
    deleted_at: string
  }> {
    return this.request(`/tasks/${taskId}/questions/${questionIndex}`, {
      method: 'DELETE',
    })
  }

  // Annotation Overview and Organization Members
  async getTaskAnnotationOverview(taskId: string): Promise<any> {
    return this.request(`/tasks/${taskId}/annotation-overview`)
  }

  async getTaskOrganizationMembers(taskId: string): Promise<{
    task_id: string
    members: Array<{
      user_id: string
      user_name: string
      user_email: string
      organization_id: string
      organization_name: string
      organization_role: string
      joined_at: string | null
    }>
    total_members: number
    organizations: Array<{
      id: string
      name: string
    }>
  }> {
    return this.request(`/tasks/${taskId}/organization-members`)
  }

  async getUserAnnotationForItem(
    userId: string,
    taskId: string,
    itemId: string,
  ): Promise<{
    user_id: string
    user_name: string
    user_email: string | null
    task_id: string
    item_id: string
    annotation: {
      id: string
      status: string
      annotation_data: any
      confidence_score: number | null
      quality_score: number | null
      flags: string[]
      metadata: any
      started_at: string | null
      completed_at: string | null
      lead_time_seconds: number | null
      version: number
      created_at: string | null
      updated_at: string | null
    } | null
    status?: string
    message?: string
  }> {
    return this.request(
      `/api/annotations/user/${userId}/task/${taskId}/item/${itemId}`,
    )
  }

  // Bulk data import/export methods
  async importBulkData(formData: FormData): Promise<{
    success: boolean
    message: string
    imported_count: number
  }> {
    return this.request('/data/import', {
      method: 'POST',
      body: formData,
      // Don't set Content-Type header for FormData - browser will set it with boundary
      headers: {},
    })
  }

  async exportBulkData(format: 'json' | 'csv' | 'xml' | 'tsv'): Promise<Blob> {
    // Use the request method to handle auth and error handling
    // The request method will handle authentication and return the data
    const data = await this.request(`/data/export?format=${format}`, {
      method: 'GET',
    })

    // Convert the data to a blob for download
    return new Blob([JSON.stringify(data)], { type: 'application/json' })
  }

  // ============= EVALUATION (N:M Field Mapping) =============

  /**
   * Get available fields for evaluation mapping in a project.
   * Returns categorized fields: model response fields, human annotation fields, reference fields.
   */
  async getAvailableEvaluationFields(projectId: string): Promise<{
    model_response_fields: string[]
    human_annotation_fields: string[]
    reference_fields: string[]
    all_fields: string[]
  }> {
    return this.request(`/evaluations/projects/${projectId}/available-fields`)
  }

  /**
   * Run immediate evaluation for a single annotation right after submit.
   * Returns immediately — if status is 'pending', use pollImmediateEvaluation
   * to wait for the final result. Ported from the pre-split monolith
   * (services/frontend/src/lib/api/evaluations.ts) so the slot wrapper can
   * use a single imperative await chain instead of an internal setInterval.
   */
  async runImmediateEvaluation(
    projectId: string,
    taskId: string,
    annotationId?: string,
  ): Promise<ImmediateEvaluationData> {
    return this.request(
      `/evaluations/projects/${projectId}/tasks/${taskId}/immediate`,
      {
        method: 'POST',
        body: JSON.stringify(
          annotationId ? { annotation_id: annotationId } : {},
        ),
      },
    )
  }

  /**
   * Poll for an async immediate-evaluation result until it completes / fails
   * or the timeout fires. Resolves with the final payload — callers `await`
   * once and render the result, no React state churn during polling.
   */
  async pollImmediateEvaluation(
    projectId: string,
    taskId: string,
    evaluationId: string,
    options?: {
      intervalMs?: number
      timeoutMs?: number
      /** Called with every intermediate (still-pending) status payload so the
       * modal can stream per-method results in as they land instead of
       * blocking on a single resolved promise. */
      onUpdate?: (data: ImmediateEvaluationData) => void
    },
  ): Promise<ImmediateEvaluationData> {
    const interval = options?.intervalMs ?? 2000
    // Methods run in parallel on the worker, so wall-clock ≈ the slowest
    // single method — but a slow LLM judge plus retries can still take a
    // while. This is a generous SAFETY NET, not the expected wait: the modal
    // streams partial results via onUpdate the whole time, so hitting this
    // ceiling is rare and never blanks already-shown results.
    // Kept 60 s above the worker's hard limit for instant grading
    // (services/shared/celery_queues.py, 480 s) so a slow judge finishes or
    // fails on the server before the poller gives up.
    const timeout = options?.timeoutMs ?? 540000
    const startTime = Date.now()
    let last: ImmediateEvaluationData | null = null
    while (Date.now() - startTime < timeout) {
      const result = (await this.request(
        `/evaluations/projects/${projectId}/tasks/${taskId}/immediate/${evaluationId}/status`,
        // A 2 s poll: a cached copy would freeze it for 30 s.
        { cache: 'no-store' },
      )) as ImmediateEvaluationData
      last = result
      if (result.status === 'completed' || result.status === 'failed') {
        return result
      }
      // Surface partial progress (methods + any results that already landed).
      options?.onUpdate?.(result)
      // A grading on the slow lane runs with the model's own time limit
      // (core 2.136), which may outlast any wait here: stop polling and say
      // it comes later. It stays pending; the "grade received" notification
      // fires when it is in.
      if (result.lane === 'slow') {
        return { ...result, message: translate('evaluation.api.slowLane') }
      }
      await new Promise((resolve) => setTimeout(resolve, interval))
    }
    // Timed out — return the last partial payload (so any results that DID
    // land still render) marked as a soft failure, rather than discarding it.
    return {
      success: false,
      task_id: taskId,
      message: translate('evaluation.api.takingLonger'),
      results: last?.results ?? [],
      methods: last?.methods ?? null,
      expected_metrics: last?.expected_metrics ?? null,
      completed_metrics: last?.completed_metrics ?? null,
      error: translate('evaluation.api.partialResults'),
      status: 'failed',
    }
  }

  /**
   * Run evaluation with N:M field mapping support.
   * Supports multiple prediction fields evaluated against multiple reference fields.
   */
  async runEvaluation(request: {
    project_id: string
    evaluation_configs: Array<{
      id: string
      metric: string
      display_name?: string
      metric_parameters?: Record<string, any>
      prediction_fields: string[]
      reference_fields: string[]
      enabled: boolean
    }>
    batch_size?: number
    label_config_version?: string
    force_rerun?: boolean // If true, re-evaluate all; if false, only evaluate missing
    outdated_only?: boolean // Re-grade: only gradings on an older sheet or scheme, as drafts to release
    task_ids?: string[] // Filter to specific tasks (for single-cell re-evaluation)
    model_ids?: string[] // Filter to specific models (for single-cell re-evaluation)
    annotator_user_ids?: string[] // Filter annotation-side judge fan-out to specific annotators
    structure_keys?: string[] // Filter generation-side cells to specific prompt structures
    billing_organization_id?: string // The org whose keys pay ("billed to"); default rule when unset
  }): Promise<{
    evaluation_id: string
    project_id: string
    status: string
    message: string
    evaluation_configs_count: number
    task_id?: string
    started_at: string
  }> {
    return this.request('/evaluations/run', {
      method: 'POST',
      body: JSON.stringify(request),
    })
  }

  /**
   * Cancel a single in-flight evaluation run. Partial TaskEvaluation
   * rows are preserved on the server so a `force_rerun=false` re-trigger
   * picks up from where the cancelled run left off.
   */
  async cancelEvaluationRun(evaluationId: string): Promise<{
    cancelled_run_ids: string[]
    failed_child_judge_run_count: number
    preserved_task_evaluation_count: number
    message: string
  }> {
    return this.request(`/evaluations/run/${evaluationId}/cancel`, {
      method: 'POST',
    })
  }

  /**
   * Pause an in-flight evaluation run (issue #198). Cell sub-tasks skip
   * while paused; completed scores survive. Resume continues missing-only.
   */
  async pauseEvaluationRun(
    evaluationId: string,
  ): Promise<EvaluationLifecycleResult> {
    return this.request(`/evaluations/run/${evaluationId}/pause`, {
      method: 'POST',
    })
  }

  /**
   * Resume a paused (or continue a cancelled) evaluation run: same run id,
   * missing-only re-dispatch so completed cells are reused.
   */
  async resumeEvaluationRun(
    evaluationId: string,
  ): Promise<EvaluationLifecycleResult> {
    return this.request(`/evaluations/run/${evaluationId}/resume`, {
      method: 'POST',
    })
  }

  /**
   * Retry a failed evaluation run: same run id, missing-only re-dispatch,
   * increments the server-side retry counter.
   */
  async retryEvaluationRun(
    evaluationId: string,
  ): Promise<EvaluationLifecycleResult> {
    return this.request(`/evaluations/run/${evaluationId}/retry`, {
      method: 'POST',
    })
  }

  /**
   * Cancel every in-flight (pending or running) evaluation on a project.
   * Useful when an operator wants to stop a runaway re-trigger or
   * multiple stuck runs at once.
   */
  async cancelAllProjectEvaluations(projectId: string): Promise<{
    cancelled_run_ids: string[]
    failed_child_judge_run_count: number
    preserved_task_evaluation_count: number
    message: string
  }> {
    return this.request(`/evaluations/projects/${projectId}/runs/cancel-all`, {
      method: 'POST',
    })
  }

  /**
   * Get detailed evaluation results.
   * Returns per-field-combination scores grouped by evaluation config.
   */
  async getEvaluationDetailResults(evaluationId: string): Promise<{
    evaluation_id: string
    project_id: string
    status: string
    evaluation_configs: Array<{
      id: string
      metric: string
      prediction_fields: string[]
      reference_fields: string[]
    }>
    results_by_config: Record<string, Record<string, Record<string, any>>>
    aggregated_metrics: Record<string, any>
    samples_evaluated: number
    samples_passed: number
    samples_failed: number
    samples_skipped: number
    created_at: string
    completed_at?: string
  }> {
    return this.request(`/evaluations/run/results/${evaluationId}`)
  }

  /**
   * Get evaluation results for a project.
   * Phase 9 Feature: Results accessible on evaluations page.
   *
   * @param projectId - The project ID to get results for
   * @param latestOnly - If true (default), return only the most recent evaluation.
   *                     If false, return all historical evaluation runs.
   * @param options - `cache: 'no-store'` skips the 30 s GET cache (live polls).
   */
  async getProjectEvaluationResults(
    projectId: string,
    latestOnly: boolean = true,
    options?: { cache?: RequestCache },
  ): Promise<{
    project_id: string
    evaluations: Array<{
      evaluation_id: string
      model_id: string
      evaluated_model_ids?: string[]
      status: string
      created_at: string | null
      completed_at: string | null
      samples_evaluated: number
      sample_results_count: number
      cells_completed: number
      cells_total: number | null
      failures_by_reason: Record<string, number> | null
      gradings_without_facts?: number
      timeout_retries?: TimeoutRetries | null
      error_message: string | null
      evaluation_configs: Array<{
        id: string
        metric: string
        display_name?: string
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
    }>
    total_count: number
  }> {
    const params = latestOnly ? '' : '?latest_only=false'
    return this.request(
      `/evaluations/run/results/project/${projectId}${params}`,
      options?.cache ? { cache: options.cache } : {},
    )
  }

  /**
   * Get evaluation results grouped by task and model.
   * Returns a matrix of scores for each task-model combination.
   * @param evaluationId - The evaluation ID to get results for
   */
  async getResultsByTaskModel(
    evaluationId: string,
    includeHistory: boolean = false,
  ): Promise<{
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
    }>
    summary: Record<
      string,
      {
        avg: number
        count: number
        model_name: string
      }
    >
  }> {
    const qs = includeHistory ? '?include_history=true' : ''
    return this.request(
      `/evaluations/${evaluationId}/results/by-task-model${qs}`,
    )
  }

  /**
   * Get aggregated evaluation results across ALL completed evaluations for a project.
   * Uses generation_id as natural deduplication key - if a generation was evaluated
   * in multiple runs, uses the LATEST result.
   * @param projectId - The project ID to get aggregated results for
   */
  async getProjectResultsByTaskModel(
    projectId: string,
    evaluationIds?: string[],
    includeHistory: boolean = false,
    metric?: string | null,
    evaluationConfigId?: string | null,
    options?: {
      signal?: AbortSignal
      cache?: RequestCache
      /** One method graded by alternative configs (see getProjectEvaluationMethods). */
      methodGroup?: string | null
    },
  ): Promise<{
    project_id: string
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
      /** Model columns without a score whose newest generation failed. */
      failed_generations?: Record<
        string,
        {
          error_message: string | null
          structure_key: string | null
          finish_reason?: string | null
          truncated?: boolean | null
        }
      >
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
  }> {
    const sp = new URLSearchParams()
    if (evaluationIds?.length) sp.set('evaluation_ids', evaluationIds.join(','))
    if (includeHistory) sp.set('include_history', 'true')
    // When set, the backend filters rows to those whose metrics dict carries
    // this metric key. Required when an EvaluationRun bundles multiple
    // metrics — without it, all metric rows for the same (task,model) cell
    // collapse into the last one written.
    if (metric) sp.set('metric', metric)
    // When set, scope rows to a single evaluation method via
    // evaluation_config_id (the stable per-config grouping key). The backend
    // then scans ALL of the project's runs for that method and unions
    // generation + annotation cells — so no run's scores are dropped and the
    // grid never shows n/a for data that exists under another run.
    if (evaluationConfigId) sp.set('evaluation_config_id', evaluationConfigId)
    // A method group shows each answer under the config that is official
    // for it; the group's other configs are research data.
    if (options?.methodGroup) sp.set('method_group', options.methodGroup)
    const qs = sp.toString()
    return this.request(
      `/evaluations/projects/${projectId}/results/by-task-model${qs ? '?' + qs : ''}`,
      // AbortSignal so a superseded config/metric switch cancels the old
      // request instead of leaving it occupying a DB connection (issue #280).
      // `cache: 'no-store'` keeps live refreshes out of the 30 s GET cache.
      {
        ...(options?.signal ? { signal: options.signal } : {}),
        ...(options?.cache ? { cache: options.cache } : {}),
      },
    )
  }

  /**
   * The project's evaluation methods that alternative configs grade
   * together, and the configs the default views leave out as research data.
   */
  async getProjectEvaluationMethods(projectId: string): Promise<{
    project_id: string
    groups: Array<{
      key: string
      method_key: string
      label: string
      config_ids: string[]
      default_official_config_id: string | null
    }>
    research_config_ids: string[]
  }> {
    return this.request(`/evaluations/projects/${projectId}/results/methods`)
  }

  /**
   * One row per submission with the current score of every evaluation
   * method (and its grade points), as a CSV file.
   */
  async downloadResultsBySubmission(
    projectId: string,
    includeResearch: boolean = false,
  ): Promise<Blob> {
    const query = includeResearch ? '?include_research=true' : ''
    return this.request(
      `/evaluations/projects/${projectId}/results/by-submission${query}`,
      { cache: 'no-store' },
    )
  }

  /**
   * Get all models that have been evaluated for a project.
   * When includeConfigured is true, also returns models from generation_config
   * with status flags (is_configured, has_generations, has_results).
   */
  async getEvaluatedModels(
    projectId: string,
    includeConfigured: boolean = false,
  ): Promise<
    Array<{
      model_id: string
      model_name: string
      provider: string
      evaluation_count: number
      total_samples: number
      last_evaluated: string | null
      average_score: number | null
      ci_lower: number | null
      ci_upper: number | null
      // Underlying User.id, only set when provider === "Annotator". Used by
      // the eval modal to dispatch annotator-scoped runs. Backend emits the
      // key only on annotator rows (metadata.py: `**({"user_id": uid} if
      // is_annotator and uid else {})`), so the type is `?: string`, never null.
      user_id?: string
      // Status flags (only present when includeConfigured=true)
      is_configured?: boolean
      has_generations?: boolean
      has_results?: boolean
    }>
  > {
    const params = includeConfigured ? '?include_configured=true' : ''
    return this.request(
      `/evaluations/projects/${projectId}/evaluated-models${params}`,
    )
  }

  /**
   * Get all configured evaluation methods for a project with their result status.
   * Returns methods from evaluation_config.selected_methods with flags indicating
   * whether each method has actual results.
   */
  async getConfiguredMethods(projectId: string): Promise<{
    project_id: string
    fields: Array<{
      field_name: string
      field_type: string
      to_name: string
      automated_methods: Array<{
        method_name: string
        method_type: 'automated' | 'llm-judge'
        display_name: string
        is_configured: boolean
        has_results: boolean
        result_count: number
        last_run: string | null
        parameters?: Record<string, any>
        field_mapping?: { prediction_field: string; reference_field: string }
      }>
      human_methods: Array<{
        method_name: string
        method_type: 'human'
        display_name: string
        is_configured: boolean
        has_results: boolean
        result_count: number
        last_run: string | null
      }>
    }>
  }> {
    return this.request(`/evaluations/projects/${projectId}/configured-methods`)
  }

  /**
   * Get historical evaluation data for trend charts.
   *
   * Issue #111: the endpoint now accepts a list of metrics + a list of
   * evaluation_config_ids (FastAPI's `Query(...)` for `List[str]` accepts
   * repeated keys: `?metrics=bleu&metrics=rouge_l&evaluation_config_ids=cfg-a`).
   * The response is keyed on `(metric, evaluation_config_id)` so two
   * configs of the same metric type render as distinct chart series.
   * The old `{metric, data: [...]}` flat shape is gone — all callers
   * consume `{series: [...]}`.
   */
  async getEvaluationHistory(params: {
    projectId: string
    modelIds: string[]
    metrics: string[]
    evaluationConfigIds?: string[]
    startDate?: string
    endDate?: string
  }): Promise<{ series: HistorySeries[] }> {
    const queryParams = new URLSearchParams()
    params.modelIds.forEach((id) => queryParams.append('model_ids', id))
    params.metrics.forEach((m) => queryParams.append('metrics', m))
    if (params.evaluationConfigIds && params.evaluationConfigIds.length > 0) {
      params.evaluationConfigIds.forEach((c) =>
        queryParams.append('evaluation_config_ids', c),
      )
    }
    if (params.startDate) queryParams.append('start_date', params.startDate)
    if (params.endDate) queryParams.append('end_date', params.endDate)
    return this.request(
      `/evaluations/projects/${params.projectId}/evaluation-history?${queryParams.toString()}`,
    )
  }

  /**
   * Get pairwise significance tests between models.
   *
   * Issue #111: optional `evaluationConfigIds` scopes the comparison to
   * sample rows from the matching configs. When set, the run-aggregated
   * `direct_evaluations` fallback is skipped server-side (those rows
   * cannot be filtered per config).
   */
  async getSignificanceTests(params: {
    projectId: string
    modelIds: string[]
    metrics: string[]
    evaluationConfigIds?: string[]
  }): Promise<{
    comparisons: Array<{
      model_a: string
      model_b: string
      metric: string
      p_value: number
      significant: boolean
      effect_size: number
      stars: string
    }>
  }> {
    const queryParams = new URLSearchParams()
    params.modelIds.forEach((id) => queryParams.append('model_ids', id))
    params.metrics.forEach((m) => queryParams.append('metrics', m))
    if (params.evaluationConfigIds && params.evaluationConfigIds.length > 0) {
      params.evaluationConfigIds.forEach((c) =>
        queryParams.append('evaluation_config_ids', c),
      )
    }
    return this.request(
      `/evaluations/significance/${params.projectId}?${queryParams.toString()}`,
    )
  }

  /**
   * Compute comprehensive statistics for evaluation results.
   * Supports multiple aggregation levels and statistical methods.
   *
   * Issue #111: optional `evaluationConfigIds` filters sample-level
   * aggregations and the four `*_by_model_metric` composite-keyed dicts
   * to rows from the matching configs. The composite keys themselves now
   * include the config id (`"model_id|config_id|metric"`) so callers can
   * distinguish two configs of the same metric type.
   */
  async computeStatistics(params: {
    projectId: string
    metrics: string[]
    aggregation: 'sample' | 'model' | 'field' | 'overall'
    methods: string[]
    compareModels?: string[]
    evaluationConfigIds?: string[]
  }): Promise<{
    aggregation: string
    metrics: Record<
      string,
      {
        mean: number
        median?: number
        std: number
        min?: number
        max?: number
        ci_lower: number
        ci_upper: number
        n: number
      }
    >
    pairwise_comparisons?: Array<{
      model_a: string
      model_b: string
      metric: string
      ttest_p?: number
      ttest_significant?: boolean
      bootstrap_p?: number
      bootstrap_significant?: boolean
      cohens_d?: number
      cohens_d_interpretation?: string
      cliffs_delta?: number
      cliffs_delta_interpretation?: string
      significant: boolean
    }>
    correlations?: Record<string, Record<string, number | null>>
    /** One correlation per pair of methods, with the grading sheet of each side. */
    correlation_pairs?: Array<{
      config_a: string
      metric_a: string
      config_b: string
      metric_b: string
      r: number | null
      n: number
      sheets_a: SheetRef[]
      sheets_b: SheetRef[]
      /** Null when a side records no sheet. */
      cross_sheet: boolean | null
    }>
    /** `[a][b]` is true when a method pair behind the matrix cell compares different sheets. */
    correlation_cross_sheet?: Record<string, Record<string, boolean>>
  }> {
    return this.request(
      `/evaluations/projects/${params.projectId}/statistics`,
      {
        method: 'POST',
        body: JSON.stringify({
          metrics: params.metrics,
          aggregation: params.aggregation,
          methods: params.methods,
          compare_models: params.compareModels,
          evaluation_config_ids: params.evaluationConfigIds,
        }),
      },
    )
  }

  /**
   * Get project evaluation configuration.
   * Returns the complete evaluation config including selected_methods, available_methods, and detected answer types.
   */
  async getProjectEvaluationConfig(projectId: string): Promise<{
    detected_answer_types: Array<{
      name: string
      type: string
      tag: string
      to_name: string
      element_attrs?: Record<string, any>
      choices?: string[]
    }>
    available_methods: Record<
      string,
      {
        type: string
        tag: string
        to_name: string
        available_metrics: string[]
        available_human: string[]
        enabled_metrics: string[]
        enabled_human: string[]
      }
    >
    selected_methods: Record<
      string,
      {
        field_mapping?: { prediction_field: string; reference_field: string }
        automated: Array<
          string | { name: string; parameters: Record<string, any> }
        >
        human: string[]
      }
    >
    last_updated?: string
    label_config_version?: string
  }> {
    return this.request(`/evaluations/projects/${projectId}/evaluation-config`)
  }

  /**
   * The judge models that graded each config's stored results (from their
   * judge runs), most rows first. Results views name a config by these
   * where they differ from the judge the config names now
   * (`resultEvalConfigName`).
   */
  async getResultJudges(projectId: string): Promise<{
    project_id: string
    configs: ResultJudgesByConfig
  }> {
    return this.request(`/evaluations/projects/${projectId}/result-judges`)
  }

  /**
   * How many current gradings rest on an older grading sheet or scheme, per
   * config. A run with `outdated_only` re-grades the model-graded ones.
   */
  async getOutdatedGradings(projectId: string): Promise<OutdatedGradings> {
    return this.request(`/evaluations/projects/${projectId}/outdated-gradings`)
  }

  /**
   * Get actual annotators for a project (users who have annotated).
   */
  async getProjectAnnotators(projectId: string): Promise<{
    annotators: Array<{
      id: number
      name: string
      count: number
    }>
  }> {
    return this.request(`/projects/${projectId}/annotators`)
  }

  /**
   * Get per-sample evaluation results with filtering and pagination.
   * Enables drill-down analysis of evaluation performance at the sample level.
   */
  async getEvaluationSamples(
    evaluationId: string,
    params?: {
      fieldName?: string
      passed?: boolean
      page?: number
      pageSize?: number
    },
  ): Promise<{
    items: Array<{
      id: string
      evaluation_id: string
      task_id: string
      generation_id?: string
      field_name: string
      answer_type: string
      ground_truth: Record<string, any>
      prediction: Record<string, any>
      metrics: Record<string, number>
      passed: boolean
      confidence_score?: number
      error_message?: string
      processing_time_ms?: number
      created_at: string
      /** Values an extension package adds to the row (core 2.123). */
      extensions?: Record<string, unknown> | null
    }>
    total: number
    page: number
    page_size: number
    has_next: boolean
  }> {
    const queryParams = new URLSearchParams()
    if (params?.fieldName) queryParams.append('field_name', params.fieldName)
    if (params?.passed !== undefined)
      queryParams.append('passed', String(params.passed))
    if (params?.page) queryParams.append('page', String(params.page))
    if (params?.pageSize)
      queryParams.append('page_size', String(params.pageSize))
    const queryString = queryParams.toString()
    return this.request(
      `/evaluations/${evaluationId}/samples${queryString ? `?${queryString}` : ''}`,
    )
  }

  /**
   * Get distribution statistics for a specific metric across all samples.
   * Returns mean, median, std, quartiles, and histogram data for visualization.
   */
  async getMetricDistribution(
    evaluationId: string,
    metricName: string,
    fieldName?: string,
  ): Promise<{
    metric_name: string
    mean: number
    median: number
    std: number
    min: number
    max: number
    quartiles: { q1: number; q2: number; q3: number }
    histogram: Record<string, number>
  }> {
    const queryParams = fieldName ? `?field_name=${fieldName}` : ''
    return this.request(
      `/evaluations/${evaluationId}/metrics/${metricName}/distribution${queryParams}`,
    )
  }
}
