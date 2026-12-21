/**
 * Projects API client - Label Studio aligned
 *
 * This module provides type-safe API calls for the new project-based
 * structure that follows Label Studio patterns.
 */

import apiClient from '@/lib/api'
import {
  Annotation,
  AnnotationCreate,
  AnnotationResult,
  AssignTasksRequest,
  PaginatedResponse,
  Project,
  ProjectCreate,
  ProjectUpdate,
  Task,
  TaskAssignment,
  TaskSchedule,
} from '@/types/labelStudio'

// Manual and background saves share an ordered stream per task. Otherwise an
// older timer request could finish after Save confirms and overwrite its text.
const draftWrites = new Map<string, Promise<unknown>>()

export type ExportJobState = 'pending' | 'running' | 'completed' | 'failed'

export interface ExportJobStatus {
  job_id: string
  project_id: string
  format: string
  status: ExportJobState
  progress: number
  byte_size: number | null
  error_message: string | null
  created_at: string | null
  updated_at: string | null
  expires_at: string | null
}

export type PurgeJobState = 'pending' | 'running' | 'completed' | 'failed'

/** A background purge of a soft-deleted project (superadmin only). */
export interface PurgeJobStatus {
  job_id: string
  project_id: string
  project_title: string | null
  status: PurgeJobState
  progress: number
  error_message: string | null
  /** Deleted row counts once completed. */
  result: Record<string, number> | null
  created_at: string | null
  updated_at: string | null
}

export type ImportJobState = 'pending' | 'running' | 'completed' | 'failed'

/** Result payload an import worker writes back on completion. */
export interface ImportJobResult {
  message?: string
  // Full-project (create-new) import:
  project_id?: string
  project_title?: string
  project_url?: string
  statistics?: Record<string, any>
  // Nested (into-existing-project) import:
  created_tasks?: number
  created_annotations?: number
  total_items?: number
  // A no-op repeat of an earlier import (see ImportJobStatus.duplicate_of_job_id):
  no_op?: boolean
  duplicate_of?: {
    job_id: string
    completed_at: string | null
    payload_sha256: string
  }
  [key: string]: any
}

export interface ImportJobStatus {
  job_id: string
  project_id: string | null
  format: string | null
  status: ImportJobState
  progress: number
  byte_size: number | null
  error_message: string | null
  /** Status of a refused import (400, 403, 404, 409, 413, 422); null for a worker fault. */
  error_status?: number | null
  /** Stable token of a refused import, e.g. `merge_task_mismatch`, `merge_unknown_models`. */
  error_code?: string | null
  result: ImportJobResult | null
  /** SHA-256 (hex) of the imported file, set once the worker downloaded it. */
  payload_sha256?: string | null
  /** What was imported: payload, source, target, import options, declared manifest. */
  source_manifest?: Record<string, any> | null
  /**
   * Set when the job was a no-op: the same file had already been imported
   * into the same target with the same options, so nothing was written.
   */
  duplicate_of_job_id?: string | null
  created_at: string | null
  updated_at: string | null
  expires_at: string | null
}

/** One model id of a merge file, as a merge preview (dry-run job) reports it. */
export interface MergePreviewModel {
  source_model_id: string
  model_id: string
  mapped: boolean
  known: boolean
  name: string | null
  rows_added: number
  rows_present: number
}

/** A model of this installation an import's model ids can be mapped to. */
export interface MappableModel {
  id: string
  name: string
  is_custom: boolean
}

/** What a merge of an uploaded file would do; nothing is written. */
export interface MergePreview {
  matched_tasks: number
  added_counts: Record<string, number>
  skipped_present_counts: Record<string, number>
  models_added_to_project: string[]
  models: MergePreviewModel[]
  unknown_models: string[]
  available_models: MappableModel[]
}

/** The Error a failed import job rejects with; `code` is the job's error_code. */
export class ImportJobError extends Error {
  code: string | null
  status: number | null
  constructor(job: ImportJobStatus) {
    super(job.error_message || 'Import job failed')
    this.name = 'ImportJobError'
    this.code = job.error_code ?? null
    this.status = job.error_status ?? null
  }
}

/**
 * The Error an import poll rejects with when its job has not settled
 * (completed or failed) before the poll's deadline: the job may still be
 * queued or running, or its worker may have died without marking it.
 */
export class ImportJobTimeoutError extends Error {
  jobId: string
  lastStatus: ImportJobState | null
  constructor(
    jobId: string,
    timeoutMs: number,
    lastStatus: ImportJobState | null,
  ) {
    super(
      `Import job ${jobId} has not finished after ${Math.round(timeoutMs / 60000)} min ` +
        `(last status: ${lastStatus ?? 'unknown'})`,
    )
    this.name = 'ImportJobTimeoutError'
    this.jobId = jobId
    this.lastStatus = lastStatus
  }
}

/** Request body for POST /projects/{id}/cloud-imports. */
export interface CloudImportRequest {
  connection_id: string
  object_keys: string[]
}

/** One job descriptor from the 202 cloud-imports response. */
export interface CloudImportJobDescriptor {
  job_id: string
  object_key: string
  status: ImportJobState
}

/** One row of the cloud-import history listing. */
export interface CloudImportHistoryEntry extends ImportJobStatus {
  object_key: string
  connection_name: string | null
}

/** Presigned-POST descriptor returned by the *.../imports/upload-url endpoints. */
export interface PresignedUpload {
  upload_url: string
  method: string
  file_key: string
  fields?: Record<string, string>
  expires_at?: string
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

// Delay before the next job-status poll. Polls fast at first so small jobs feel
// near-instant, then backs off so long-running jobs don't hammer the status
// endpoint. An explicit `overrideMs` (passed by some callers/tests) forces a
// fixed interval instead. Schedule by attempt: 250, 500, 1000, then 1500ms.
const nextPollDelay = (attempt: number, overrideMs?: number): number =>
  overrideMs ?? Math.min(1500, 250 * 2 ** Math.min(attempt, 3))

// Job status must be read fresh on every poll: the client's 30s GET cache
// would otherwise replay the first "running" answer and hold a finished
// import/export at its last progress step until the entry expires.
// Job status polls must see the live state, never the 30 s GET cache.
const getJobStatus = (endpoint: string) => {
  return apiClient.get(endpoint, { cache: 'no-store' })
}

// How long an import poll waits for its job to settle by default. An import
// task's hard time limit is 90 min on the bulk queue (celery_queues.py,
// QUEUE_TIME_LIMITS), so a job still pending or running after that will never
// settle: its worker died, or no worker took it. Callers where a person
// watches a spinner over a small import (the project wizard) pass a shorter
// `timeoutMs`.
export const IMPORT_POLL_TIMEOUT_MS = 95 * 60 * 1000

type ImportPollOptions = {
  pollIntervalMs?: number
  signal?: AbortSignal
  /** Give up with an ImportJobTimeoutError after this many ms (default IMPORT_POLL_TIMEOUT_MS). */
  timeoutMs?: number
}

// Poll an import job until it settles: resolves with its completed or failed
// status. An aborted signal rejects with AbortError, a job that has not
// settled by the deadline with an ImportJobTimeoutError.
async function pollImportJobUntilSettled(
  jobId: string,
  fetchStatus: () => Promise<ImportJobStatus>,
  onStatus?: (status: ImportJobStatus) => void,
  options?: ImportPollOptions,
): Promise<ImportJobStatus> {
  const timeoutMs = options?.timeoutMs ?? IMPORT_POLL_TIMEOUT_MS
  const deadline = Date.now() + timeoutMs
  let lastStatus: ImportJobState | null = null
  let attempt = 0
  for (;;) {
    if (options?.signal?.aborted) {
      throw new DOMException('Import polling aborted', 'AbortError')
    }
    const status = await fetchStatus()
    onStatus?.(status)
    if (status.status === 'completed' || status.status === 'failed') {
      return status
    }
    lastStatus = status.status
    const delay = nextPollDelay(attempt++, options?.pollIntervalMs)
    if (Date.now() + delay > deadline) {
      throw new ImportJobTimeoutError(jobId, timeoutMs, lastStatus)
    }
    await sleep(delay)
  }
}

// Poll a project import job until it completes (resolves with it) or fails
// (rejects with an ImportJobError); see pollImportJobUntilSettled for abort
// and deadline.
async function pollImportJob(
  projectId: string,
  jobId: string,
  callbacks?: { onStatus?: (status: ImportJobStatus) => void },
  options?: ImportPollOptions,
): Promise<ImportJobStatus> {
  const status = await pollImportJobUntilSettled(
    jobId,
    () => projectsAPI.getImportJob(projectId, jobId),
    callbacks?.onStatus,
    options,
  )
  if (status.status === 'failed') throw new ImportJobError(status)
  return status
}

export const projectsAPI = {
  /**
   * List all projects
   */
  list: async (
    page = 1,
    pageSize = 100,
    search?: string,
    isArchived?: boolean,
    includeAllPrivate?: boolean,
    onlyDeleted?: boolean,
    includeLocked?: boolean,
  ): Promise<PaginatedResponse<Project>> => {
    const params = new URLSearchParams({
      page: page.toString(),
      page_size: pageSize.toString(),
    })

    if (search) {
      params.append('search', search)
    }

    // Only add is_archived param if explicitly set, not when undefined
    if (isArchived === true) {
      params.append('is_archived', 'true')
    } else if (isArchived === false) {
      params.append('is_archived', 'false')
    }

    // Superadmin-only: broaden the response to include other users' private
    // projects. Backend ignores the flag for non-superadmins.
    if (includeAllPrivate === true) {
      params.append('include_all_private', 'true')
    }

    // Superadmin-only: the deleted-projects view (soft delete, 093).
    if (onlyDeleted === true) {
      params.append('only_deleted', 'true')
    }

    // Also the org exams and decks that open later, as locked rows (the
    // projects list and the dashboard show them; pickers never ask).
    if (includeLocked === true) {
      params.append('include_locked', 'true')
    }

    // Add cache-busting parameter to ensure fresh data after deletions
    params.append('_', Date.now().toString())

    const response = await apiClient.get(`/projects/?${params}`)
    return response // Backend now returns PaginatedResponse directly
  },

  /**
   * Get a specific project
   */
  get: async (projectId: string): Promise<Project> => {
    // Add cache-busting parameter to ensure fresh data
    const cacheBuster = Date.now()
    const response = await apiClient.get(
      `/projects/${projectId}?_=${cacheBuster}`,
    )
    return response
  },

  /**
   * Create a new project
   */
  create: async (data: ProjectCreate): Promise<Project> => {
    const response = await apiClient.post('/projects/', data)
    return response
  },

  /**
   * Update a project
   */
  update: async (projectId: string, data: ProjectUpdate): Promise<Project> => {
    const response = await apiClient.patch(`/projects/${projectId}`, data)
    return response
  },

  /**
   * Delete a project
   */
  /** Restore a soft-deleted project (superadmin only). */
  restoreProject: async (projectId: string): Promise<void> => {
    await apiClient.post(`/projects/${projectId}/restore`, {})
  },

  /**
   * Irreversibly destroy a project + data (superadmin only). The server runs
   * the purge as a background job (a large project takes minutes); this
   * resolves once the job completed and throws with the job's error when it
   * failed, or an AbortError when the signal is aborted while polling.
   */
  purgeProject: async (
    projectId: string,
    options?: {
      pollIntervalMs?: number
      signal?: AbortSignal
      onStatus?: (status: PurgeJobStatus) => void
    },
  ): Promise<PurgeJobStatus> => {
    let status: PurgeJobStatus = await apiClient.delete(
      `/projects/${projectId}/purge`,
    )
    let attempt = 0
    for (;;) {
      options?.onStatus?.(status)
      if (status.status === 'completed') return status
      if (status.status === 'failed') {
        throw new Error(status.error_message || 'Purge failed')
      }
      if (options?.signal?.aborted) {
        throw new DOMException('Purge polling aborted', 'AbortError')
      }
      await sleep(nextPollDelay(attempt++, options?.pollIntervalMs))
      status = await getJobStatus(
        `/projects/${projectId}/purge-jobs/${status.job_id}`,
      )
    }
  },

  bulkRestoreProjects: async (
    projectIds: string[],
  ): Promise<{
    restored: number
    failed: number
    failed_projects: { id: string; reason: string }[]
  }> => apiClient.post('/projects/bulk-restore', { project_ids: projectIds }),

  /** Queue the purge of several soft-deleted projects (one job each). */
  bulkPurgeProjects: async (
    projectIds: string[],
  ): Promise<{
    queued: number
    jobs: PurgeJobStatus[]
    failed: number
    failed_projects: { id: string; reason: string }[]
  }> => apiClient.post('/projects/bulk-purge', { project_ids: projectIds }),

  delete: async (projectId: string): Promise<void> => {
    await apiClient.delete(`/projects/${projectId}`)
  },

  /**
   * Change project visibility (private / org-assigned / public).
   *
   * Payload shapes accepted by the backend:
   * - { is_private: true, owner_user_id?: string }
   * - { is_private: false, organization_ids: string[] } (legacy: all org-wide)
   * - { is_private: false, organization_attachments: [{ organization_id, group_id }] }
   *   (group_id null = org-wide, set = scoped to that organization group)
   * - { is_public: true, public_role: 'ANNOTATOR' | 'CONTRIBUTOR' }
   * - { public_role: 'ANNOTATOR' | 'CONTRIBUTOR' } (flip role on already-public)
   */
  updateVisibility: async (
    projectId: string,
    payload:
      | { is_private: true; owner_user_id?: string }
      | { is_private: false; organization_ids: string[] }
      | {
          is_private: false
          organization_attachments: Array<{
            organization_id: string
            group_id: string | null
          }>
        }
      | { is_public: true; public_role: 'ANNOTATOR' | 'CONTRIBUTOR' }
      | { public_role: 'ANNOTATOR' | 'CONTRIBUTOR' },
  ): Promise<Project> => {
    const response = await apiClient.patch(
      `/projects/${projectId}/visibility`,
      payload,
    )
    return response
  },

  /**
   * Get tasks in a project
   */
  getTasks: async (
    projectId: string,
    options?: {
      page?: number
      pageSize?: number
      onlyLabeled?: boolean
      onlyUnlabeled?: boolean
      excludeMyAnnotations?: boolean
      search?: string
      dateFrom?: string
      dateTo?: string
      sortBy?:
        'id' | 'title' | 'created' | 'completed' | 'annotations' | 'generations'
      sortOrder?: 'asc' | 'desc'
    },
  ): Promise<Task[]> => {
    const params = new URLSearchParams({
      page: (options?.page || 1).toString(),
      page_size: (options?.pageSize || 30).toString(),
    })

    if (options?.onlyLabeled !== undefined) {
      params.append('only_labeled', options.onlyLabeled.toString())
    }
    if (options?.onlyUnlabeled !== undefined) {
      params.append('only_unlabeled', options.onlyUnlabeled.toString())
    }
    if (options?.excludeMyAnnotations) {
      params.append('exclude_my_annotations', 'true')
    }
    if (options?.search) {
      params.append('search', options.search)
    }
    if (options?.dateFrom) {
      params.append('date_from', options.dateFrom)
    }
    if (options?.dateTo) {
      params.append('date_to', options.dateTo)
    }
    if (options?.sortBy) {
      params.append('sort_by', options.sortBy)
    }
    if (options?.sortOrder) {
      params.append('sort_order', options.sortOrder)
    }

    const response = await apiClient.get(
      `/projects/${projectId}/tasks?${params}`,
    )

    // Handle paginated response format
    if (response && typeof response === 'object' && 'items' in response) {
      return response.items || []
    }

    // Fallback for backward compatibility with non-paginated response
    if (Array.isArray(response)) {
      return response
    }

    return []
  },

  /**
   * Paginated variant that returns the full envelope (items + total + pages).
   * Use this when the UI drives pagination from the backend `total` (e.g.
   * ProjectDataTab) instead of loading every page upfront.
   */
  getTasksPage: async (
    projectId: string,
    options?: {
      page?: number
      pageSize?: number
      onlyLabeled?: boolean
      onlyUnlabeled?: boolean
      excludeMyAnnotations?: boolean
      search?: string
      dateFrom?: string
      dateTo?: string
      sortBy?:
        'id' | 'title' | 'created' | 'completed' | 'annotations' | 'generations'
      sortOrder?: 'asc' | 'desc'
    },
  ): Promise<{
    items: Task[]
    total: number
    page: number
    page_size: number
    pages: number
  }> => {
    const params = new URLSearchParams({
      page: (options?.page || 1).toString(),
      page_size: (options?.pageSize || 50).toString(),
    })

    if (options?.onlyLabeled !== undefined) {
      params.append('only_labeled', options.onlyLabeled.toString())
    }
    if (options?.onlyUnlabeled !== undefined) {
      params.append('only_unlabeled', options.onlyUnlabeled.toString())
    }
    if (options?.excludeMyAnnotations) {
      params.append('exclude_my_annotations', 'true')
    }
    if (options?.search) params.append('search', options.search)
    if (options?.dateFrom) params.append('date_from', options.dateFrom)
    if (options?.dateTo) params.append('date_to', options.dateTo)
    if (options?.sortBy) params.append('sort_by', options.sortBy)
    if (options?.sortOrder) params.append('sort_order', options.sortOrder)

    const response = await apiClient.get(
      `/projects/${projectId}/tasks?${params.toString()}`,
    )

    if (response && typeof response === 'object' && 'items' in response) {
      return {
        items: response.items || [],
        total: response.total ?? 0,
        page: response.page ?? options?.page ?? 1,
        page_size: response.page_size ?? options?.pageSize ?? 50,
        pages: response.pages ?? 0,
      }
    }
    // Backwards-compatible degenerate response — treat array as one page.
    if (Array.isArray(response)) {
      return {
        items: response,
        total: response.length,
        page: options?.page ?? 1,
        page_size: options?.pageSize ?? 50,
        pages: 1,
      }
    }
    return {
      items: [],
      total: 0,
      page: 1,
      page_size: options?.pageSize ?? 50,
      pages: 0,
    }
  },

  /**
   * Return every task id that matches the given filters — no pagination,
   * no enrichment. The data tab's "select all matching" affordance uses
   * this so bulk delete/export/assign can operate on the full filtered
   * set rather than just the current 50-row page.
   */
  getTaskIds: async (
    projectId: string,
    options?: {
      onlyLabeled?: boolean
      onlyUnlabeled?: boolean
      excludeMyAnnotations?: boolean
      search?: string
      dateFrom?: string
      dateTo?: string
      idsLimit?: number
    },
  ): Promise<{ ids: string[]; total: number; truncated: boolean }> => {
    const params = new URLSearchParams({
      ids_only: 'true',
      page: '1',
      page_size: '1',
    })
    if (options?.onlyLabeled !== undefined) {
      params.append('only_labeled', options.onlyLabeled.toString())
    }
    if (options?.onlyUnlabeled !== undefined) {
      params.append('only_unlabeled', options.onlyUnlabeled.toString())
    }
    if (options?.excludeMyAnnotations) {
      params.append('exclude_my_annotations', 'true')
    }
    if (options?.search) params.append('search', options.search)
    if (options?.dateFrom) params.append('date_from', options.dateFrom)
    if (options?.dateTo) params.append('date_to', options.dateTo)
    if (options?.idsLimit) params.append('ids_limit', String(options.idsLimit))

    const response = await apiClient.get(
      `/projects/${projectId}/tasks?${params.toString()}`,
    )
    return {
      ids: response?.ids ?? [],
      total: response?.total ?? 0,
      truncated: !!response?.truncated,
    }
  },

  /**
   * Get next task to annotate
   */
  getNextTask: async (
    projectId: string,
  ): Promise<{
    task: Task | null
    remaining: number
    current_position?: number
    total_tasks?: number
    user_completed_tasks?: number
  }> => {
    const response = await apiClient.get(`/projects/${projectId}/next`)
    return response
  },

  /**
   * Get a specific task
   */
  getTask: async (taskId: string): Promise<Task> => {
    const response = await apiClient.get(`/projects/tasks/${taskId}`)
    return response
  },

  /**
   * Create an annotation
   */
  createAnnotation: async (
    taskId: string,
    data: AnnotationCreate,
  ): Promise<Annotation> => {
    const response = await apiClient.post(
      `/projects/tasks/${taskId}/annotations`,
      data,
    )
    return response
  },

  /**
   * Get annotations for a task
   */
  getTaskAnnotations: async (
    taskId: string,
    allUsers?: boolean,
    completedByUsername?: string,
    latestOnly?: boolean,
  ): Promise<Annotation[]> => {
    const params = new URLSearchParams()
    if (allUsers) params.append('all_users', 'true')
    if (completedByUsername)
      params.append('completed_by_username', completedByUsername)
    if (latestOnly) params.append('latest_only', 'true')
    const qs = params.toString()
    const url = `/projects/tasks/${taskId}/annotations${qs ? '?' + qs : ''}`
    const response = await apiClient.get(url)
    return response
  },

  /**
   * Update an annotation
   */
  updateAnnotation: async (
    annotationId: string,
    data: Partial<AnnotationCreate>,
  ): Promise<Annotation> => {
    const response = await apiClient.patch(
      `/projects/annotations/${annotationId}`,
      data,
    )
    return response
  },

  /**
   * Withdraw a submission (its author) or return it to its author (a project
   * editor). Nothing is deleted: the row is marked withdrawn with the reason,
   * and the author can hand in again.
   */
  withdrawAnnotation: async (
    annotationId: string,
    reason: string,
  ): Promise<Annotation> => {
    const response = await apiClient.post(
      `/projects/annotations/${annotationId}/withdraw`,
      { reason },
    )
    return response
  },

  /**
   * Bulk delete tasks
   */
  bulkDeleteTasks: async (
    projectId: string,
    taskIds: string[],
  ): Promise<{ deleted: number }> => {
    const response = await apiClient.post(
      `/projects/${projectId}/tasks/bulk-delete`,
      {
        task_ids: taskIds,
      },
    )
    return response
  },

  /**
   * Create an async export job. The worker streams the export to object storage;
   * the client polls status and downloads via a presigned URL.
   *
   * Pass `taskIds` to export only a task subset (selected/filtered export) — the
   * backend restricts subset export to the json format.
   */
  createExportJob: async (
    projectId: string,
    format:
      | 'json'
      | 'csv'
      | 'tsv'
      | 'txt'
      | 'label_studio'
      | 'comprehensive'
      | 'ndjson'
      | 'ndjson_gz' = 'json',
    taskIds?: string[],
  ): Promise<{ job_id: string; status: ExportJobState }> => {
    return apiClient.post(
      `/projects/${projectId}/exports?format=${encodeURIComponent(format)}`,
      taskIds && taskIds.length > 0 ? { task_ids: taskIds } : undefined,
    )
  },

  /** Poll the status of an export job. */
  getExportJob: async (
    projectId: string,
    jobId: string,
  ): Promise<ExportJobStatus> => {
    return getJobStatus(`/projects/${projectId}/exports/${jobId}`)
  },

  /**
   * Resolve a short-lived presigned download URL for a completed export job.
   * The URL points straight at object storage, so the actual bytes never pass
   * through the Next.js proxy or the browser's JS heap.
   */
  getExportDownloadUrl: async (
    projectId: string,
    jobId: string,
  ): Promise<{ url: string; expires_in: number }> => {
    return apiClient.get(
      `/projects/${projectId}/exports/${jobId}/download?json=1`,
    )
  },

  /**
   * Drive an export through the async job flow: enqueue, poll to completion,
   * then trigger a direct browser download from the presigned URL.
   *
   * This is the single export path — it moves the bulk data plane off the
   * request path, so it can't OOM the API or truncate a multi-GB download. Pass
   * `taskIds` to export only a selected/filtered subset (json-only on the
   * backend); omit it for the whole project.
   *
   * Throws an Error if the job fails (message = the worker's error_message),
   * or a DOMException `AbortError` if the caller's signal is aborted while
   * polling.
   */
  runProjectExportJob: async (
    projectId: string,
    format:
      | 'json'
      | 'csv'
      | 'tsv'
      | 'txt'
      | 'label_studio'
      | 'comprehensive'
      | 'ndjson'
      | 'ndjson_gz',
    callbacks?: { onStatus?: (status: ExportJobStatus) => void },
    options?: {
      pollIntervalMs?: number
      signal?: AbortSignal
      taskIds?: string[]
    },
  ): Promise<void> => {
    const { job_id } = await projectsAPI.createExportJob(
      projectId,
      format,
      options?.taskIds,
    )

    let attempt = 0
    for (;;) {
      if (options?.signal?.aborted) {
        throw new DOMException('Export polling aborted', 'AbortError')
      }
      const status = await projectsAPI.getExportJob(projectId, job_id)
      callbacks?.onStatus?.(status)
      if (status.status === 'completed') break
      if (status.status === 'failed') {
        throw new Error(status.error_message || 'Export job failed')
      }
      await sleep(nextPollDelay(attempt++, options?.pollIntervalMs))
    }

    const { url } = await projectsAPI.getExportDownloadUrl(projectId, job_id)
    const link = document.createElement('a')
    link.href = url
    // The server sets Content-Disposition: attachment with the filename, so an
    // empty download attribute is enough to keep the browser from navigating.
    link.download = ''
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  },

  /**
   * Mint a presigned upload URL for a NESTED import (into an existing project).
   * The returned key is scoped to the project.
   */
  createImportUploadUrl: async (
    projectId: string,
    filename: string,
  ): Promise<PresignedUpload> => {
    return apiClient.post(
      `/projects/${projectId}/imports/upload-url?filename=${encodeURIComponent(filename)}`,
    )
  },

  /**
   * Mint a presigned upload URL for a FULL-PROJECT import (creates a new
   * project). The returned key is scoped to the requesting user.
   */
  createFullImportUploadUrl: async (
    filename: string,
  ): Promise<PresignedUpload> => {
    return apiClient.post(
      `/projects/project-imports/upload-url?filename=${encodeURIComponent(filename)}`,
    )
  },

  /**
   * Upload a file straight to object storage using a presigned-POST descriptor.
   *
   * The bytes go directly to storage (not through the API or the Next proxy), so
   * a multi-GB import never touches a server heap. For a presigned POST the
   * `fields` must precede the `file` part, and `file` must be the LAST field.
   */
  uploadToPresignedUrl: async (
    upload: PresignedUpload,
    file: File,
  ): Promise<void> => {
    const formData = new FormData()
    for (const [key, value] of Object.entries(upload.fields || {})) {
      formData.append(key, value)
    }
    formData.append('file', file)
    const res = await fetch(upload.upload_url, {
      method: 'POST',
      body: formData,
    })
    if (!res.ok) {
      const body = await res.text().catch(() => '')
      throw new Error(
        `Upload to storage failed (${res.status}): ${body.slice(0, 500)}`,
      )
    }
  },

  /**
   * Create an async import job into a project for an already-uploaded
   * artifact. The default is the NESTED import (new tasks); `mode: 'merge'`
   * merges a full project export's new generation and evaluation results
   * into the project's existing tasks, `modelIdMap` translating model ids.
   */
  createImportJob: async (
    projectId: string,
    objectKey: string,
    options?: {
      mode?: 'merge'
      modelIdMap?: Record<string, string>
      /** Merge only: preview the merge; the job writes nothing. */
      dryRun?: boolean
    },
  ): Promise<{ job_id: string; status: ImportJobState }> => {
    return apiClient.post(`/projects/${projectId}/imports`, {
      object_key: objectKey,
      ...(options?.mode ? { mode: options.mode } : {}),
      ...(options?.dryRun ? { dry_run: true } : {}),
      ...(options?.modelIdMap && Object.keys(options.modelIdMap).length > 0
        ? { model_id_map: options.modelIdMap }
        : {}),
    })
  },

  /**
   * Create an async FULL-PROJECT import job for an already-uploaded artifact.
   * `organizationId` names the org that owns the new project; without it the
   * project is the importer's private one. `organizationGroupId` scopes the
   * project to one group of that org (sent only together with the org).
   */
  createFullImportJob: async (
    objectKey: string,
    organizationId?: string | null,
    organizationGroupId?: string | null,
  ): Promise<{ job_id: string; status: ImportJobState }> => {
    return apiClient.post('/projects/project-imports', {
      object_key: objectKey,
      ...(organizationId ? { organization_id: organizationId } : {}),
      ...(organizationId && organizationGroupId
        ? { organization_group_id: organizationGroupId }
        : {}),
    })
  },

  /** Poll the status of a nested import job. */
  getImportJob: async (
    projectId: string,
    jobId: string,
  ): Promise<ImportJobStatus> => {
    return getJobStatus(`/projects/${projectId}/imports/${jobId}`)
  },

  /** Poll the status of a full-project import job. */
  getFullImportJob: async (jobId: string): Promise<ImportJobStatus> => {
    return getJobStatus(`/projects/project-imports/${jobId}`)
  },

  /**
   * Drive a NESTED import through the async job flow: presign → upload → enqueue
   * → poll. Resolves with the final (completed) job status.
   *
   * Throws an Error if the job fails (message = the worker's error_message), a
   * DOMException `AbortError` if the caller's signal is aborted while polling,
   * or an ImportJobTimeoutError if the job has not settled by `options.timeoutMs`.
   */
  runNestedImportJob: async (
    projectId: string,
    file: File,
    callbacks?: { onStatus?: (status: ImportJobStatus) => void },
    options?: ImportPollOptions,
  ): Promise<ImportJobStatus> => {
    const upload = await projectsAPI.createImportUploadUrl(projectId, file.name)
    await projectsAPI.uploadToPresignedUrl(upload, file)
    const { job_id } = await projectsAPI.createImportJob(
      projectId,
      upload.file_key,
    )
    return pollImportJob(projectId, job_id, callbacks, options)
  },

  /** Upload a file for an import into a project; resolves with its object key. */
  uploadImportFile: async (projectId: string, file: File): Promise<string> => {
    const upload = await projectsAPI.createImportUploadUrl(projectId, file.name)
    await projectsAPI.uploadToPresignedUrl(upload, file)
    return upload.file_key
  },

  /**
   * What merging an uploaded full project export would add, and every model
   * id its results name with whether that model exists here. Runs as a
   * dry-run merge job on the worker (enqueue -> poll) that writes nothing.
   * Rejects like the merge itself (`merge_task_mismatch`, ...).
   */
  previewMergeImport: async (
    projectId: string,
    objectKey: string,
    modelIdMap?: Record<string, string>,
    options?: ImportPollOptions,
  ): Promise<MergePreview> => {
    const { job_id } = await projectsAPI.createImportJob(projectId, objectKey, {
      mode: 'merge',
      modelIdMap,
      dryRun: true,
    })
    const status = await pollImportJob(projectId, job_id, undefined, options)
    const stats = status.result?.statistics || {}
    return {
      matched_tasks: stats.matched_tasks ?? 0,
      added_counts: stats.added_counts || {},
      skipped_present_counts: stats.skipped_present_counts || {},
      models_added_to_project: stats.models_added_to_project || [],
      models: stats.models || [],
      unknown_models: stats.unknown_models || [],
      available_models: stats.available_models || [],
    }
  },

  /**
   * Drive a MERGE import (a full project export's new results into this
   * project) through the async job flow: presign → upload → enqueue → poll.
   * Resolves with the final (completed) job status; the merge statistics are
   * on `status.result.statistics`.
   *
   * Throws an Error if the job fails (message = the worker's error_message,
   * e.g. `merge_task_mismatch: ...`), or a DOMException `AbortError` if the
   * caller's signal is aborted while polling.
   */
  runMergeImportJob: async (
    projectId: string,
    file: File | null,
    callbacks?: { onStatus?: (status: ImportJobStatus) => void },
    options?: ImportPollOptions & {
      modelIdMap?: Record<string, string>
      /** Key of a file already uploaded with uploadImportFile (no re-upload). */
      objectKey?: string
    },
  ): Promise<ImportJobStatus> => {
    let objectKey = options?.objectKey
    if (!objectKey) {
      if (!file) throw new Error('A file or an uploaded object key is needed')
      objectKey = await projectsAPI.uploadImportFile(projectId, file)
    }
    const { job_id } = await projectsAPI.createImportJob(projectId, objectKey, {
      mode: 'merge',
      modelIdMap: options?.modelIdMap,
    })
    return pollImportJob(projectId, job_id, callbacks, options)
  },

  /**
   * Drive a FULL-PROJECT import (create-new) through the async job flow: presign
   * → upload → enqueue → poll. Resolves with the final (completed) job status;
   * the created project id is on `status.project_id` (and `status.result`).
   * `options.organizationId` is the owning org (none: a private project);
   * `options.organizationGroupId` optionally scopes it to one of its groups.
   *
   * Throws an Error if the job fails (message = the worker's error_message), a
   * DOMException `AbortError` if the caller's signal is aborted while polling,
   * or an ImportJobTimeoutError if the job has not settled by `options.timeoutMs`.
   */
  runProjectImportJob: async (
    file: File,
    callbacks?: { onStatus?: (status: ImportJobStatus) => void },
    options?: ImportPollOptions & {
      organizationId?: string | null
      organizationGroupId?: string | null
    },
  ): Promise<ImportJobStatus> => {
    const upload = await projectsAPI.createFullImportUploadUrl(file.name)
    await projectsAPI.uploadToPresignedUrl(upload, file)
    const { job_id } = await projectsAPI.createFullImportJob(
      upload.file_key,
      options?.organizationId,
      options?.organizationGroupId,
    )

    const status = await pollImportJobUntilSettled(
      job_id,
      () => projectsAPI.getFullImportJob(job_id),
      callbacks?.onStatus,
      options,
    )
    if (status.status === 'failed') throw new ImportJobError(status)
    return status
  },

  /**
   * Create one import job per selected object of an org storage connection
   * (202). Each job is polled via the regular getImportJob.
   */
  createCloudImportJobs: async (
    projectId: string,
    body: CloudImportRequest,
  ): Promise<{ jobs: CloudImportJobDescriptor[] }> => {
    return apiClient.post(`/projects/${projectId}/cloud-imports`, body)
  },

  /** Cloud-import history for a project (newest first, with connection names). */
  listCloudImports: async (
    projectId: string,
  ): Promise<CloudImportHistoryEntry[]> => {
    return apiClient.get(`/projects/${projectId}/cloud-imports`)
  },

  /**
   * Drive a cloud import through the async job flow: create one job per
   * selected object key, then poll each job to a terminal state.
   *
   * Resolves with the final status of every job once ALL are terminal. If any
   * job failed, throws an aggregate Error whose message lists each failed
   * object key with the worker's error message.
   */
  runCloudImportJobs: async (
    projectId: string,
    body: CloudImportRequest,
    callbacks?: {
      onStatus?: (objectKey: string, status: ImportJobStatus) => void
    },
    options?: ImportPollOptions,
  ): Promise<ImportJobStatus[]> => {
    const { jobs } = await projectsAPI.createCloudImportJobs(projectId, body)

    const pollJob = (job: CloudImportJobDescriptor) =>
      pollImportJobUntilSettled(
        job.job_id,
        () => projectsAPI.getImportJob(projectId, job.job_id),
        (status) => callbacks?.onStatus?.(job.object_key, status),
        options,
      )

    const settled = await Promise.allSettled(jobs.map(pollJob))
    // An AbortError (or unexpected poll failure) propagates as-is.
    const rejected = settled.find((s) => s.status === 'rejected')
    if (rejected && rejected.status === 'rejected') throw rejected.reason

    const finals = settled.map(
      (s) => (s as PromiseFulfilledResult<ImportJobStatus>).value,
    )
    const failures = finals
      .map((status, i) => ({ status, objectKey: jobs[i].object_key }))
      .filter(({ status }) => status.status === 'failed')
    if (failures.length > 0) {
      throw new Error(
        failures
          .map(
            ({ objectKey, status }) =>
              `${objectKey}: ${status.error_message || 'Import job failed'}`,
          )
          .join('\n'),
      )
    }
    return finals
  },

  /**
   * Bulk archive tasks
   */
  bulkArchiveTasks: async (
    projectId: string,
    taskIds: string[],
  ): Promise<{ archived: number }> => {
    const response = await apiClient.post(
      `/projects/${projectId}/tasks/bulk-archive`,
      {
        task_ids: taskIds,
      },
    )
    return response
  },

  /**
   * Bulk delete projects
   */
  bulkDeleteProjects: async (
    projectIds: string[],
  ): Promise<{ deleted: number }> => {
    const response = await apiClient.post('/projects/bulk-delete', {
      project_ids: projectIds,
    })
    return response
  },

  /**
   * Bulk archive projects
   */
  bulkArchiveProjects: async (
    projectIds: string[],
  ): Promise<{ archived: number }> => {
    const response = await apiClient.post('/projects/bulk-archive', {
      project_ids: projectIds,
    })
    return response
  },

  /**
   * Bulk unarchive projects
   */
  bulkUnarchiveProjects: async (
    projectIds: string[],
  ): Promise<{ unarchived: number }> => {
    const response = await apiClient.post('/projects/bulk-unarchive', {
      project_ids: projectIds,
    })
    return response
  },

  /**
   * Bulk export projects
   */
  bulkExportProjects: async (
    projectIds: string[],
    format: 'json' | 'csv' = 'json',
    includeData: boolean = true,
  ): Promise<Blob> => {
    const response = await apiClient.post('/projects/bulk-export', {
      project_ids: projectIds,
      format,
      include_data: includeData,
    })
    return response
  },

  /**
   * Comprehensive bulk export of full projects
   * Returns a ZIP file with individual project JSON files containing all data
   */
  bulkExportFullProjects: async (projectIds: string[]): Promise<Blob> => {
    const response = await apiClient.post('/projects/bulk-export-full', {
      project_ids: projectIds,
    })
    return response
  },

  /**
   * Get project members (used by annotator pickers, not by a per-project page).
   */
  getMembers: async (
    projectId: string,
  ): Promise<
    Array<{
      id: string
      user_id: string
      name: string
      /** Null for an LMS account whose real identity the viewer may not
       *  see (the name is then the pseudonym). */
      email: string | null
      role: string
      is_direct_member: boolean
      organization_id: string | null
      organization_name: string | null
      added_at: string
      is_lms_account?: boolean
      is_pseudonymized?: boolean
    }>
  > => {
    const response = await apiClient.get(`/projects/${projectId}/members`)
    return response
  },

  /**
   * Set a task's title (project editors). Blank or null removes it; the
   * response carries the stored, normalized title.
   */
  updateTaskTitle: async (
    projectId: string,
    taskId: string,
    title: string | null,
  ): Promise<{
    id: string
    project_id: string
    inner_id: number
    title: string | null
    updated_at: string | null
  }> => {
    return apiClient.patch(`/projects/${projectId}/tasks/${taskId}`, {
      title,
    })
  },

  /**
   * Set a task's schedule (project editors, flag task_schedules): its own
   * access window and time limit, or null modes to inherit the project's.
   * The response carries the stored values and the effective ones.
   */
  updateTaskSchedule: async (
    projectId: string,
    taskId: string,
    schedule: TaskSchedule,
  ): Promise<Partial<Task> & { id: string }> => {
    return apiClient.patch(`/projects/${projectId}/tasks/${taskId}`, schedule)
  },

  /**
   * Update task data (superadmins and organization admins)
   */
  updateTaskData: async (
    projectId: string,
    taskId: string,
    data: Record<string, any>,
  ): Promise<Task> => {
    const response = await apiClient.put(
      `/projects/${projectId}/tasks/${taskId}`,
      {
        data,
      },
    )
    return response
  },

  /**
   * Assign tasks to users
   */
  assignTasks: async (
    projectId: string,
    data: AssignTasksRequest,
  ): Promise<{
    assignments_created: number
    assignments_updated: number
    assignments_skipped: number
    message: string
  }> => {
    const response = await apiClient.post(
      `/projects/${projectId}/tasks/assign`,
      data,
    )
    return response
  },

  /**
   * Recalculate project statistics (Admin only)
   * Fixes annotation counts by excluding skipped/cancelled annotations
   */
  recalculateStats: async (
    projectId: string,
  ): Promise<{
    message: string
    project_id: string
    task_count: number
    annotation_count: number
    completed_tasks_count: number
    progress_percentage: number
  }> => {
    const response = await apiClient.post(
      `/projects/${projectId}/recalculate-stats`,
    )
    return response
  },

  /**
   * Skip a task, with the annotator's optional comment.
   */
  skipTask: async (
    projectId: string,
    taskId: string,
    comment?: string,
  ): Promise<unknown> => {
    return apiClient.post(`/projects/${projectId}/tasks/${taskId}/skip`, {
      comment: comment || null,
    })
  },

  /**
   * Get one page of the tasks assigned to the current user. Uncached: the
   * list changes while the user works through it.
   */
  getMyTasks: async (
    projectId: string,
    {
      page = 1,
      pageSize = 50,
      status,
      search,
    }: {
      page?: number
      pageSize?: number
      status?: string
      search?: string
    } = {},
  ): Promise<{
    tasks: Array<Task & { assignment?: TaskAssignment }>
    total: number
    page: number
    page_size: number
    pages: number
  }> => {
    const params = new URLSearchParams({
      page: page.toString(),
      page_size: pageSize.toString(),
    })
    if (status) params.set('status', status)
    if (search) params.set('search', search)

    const response = await apiClient.get(
      `/projects/${projectId}/my-tasks?${params}`,
      { cache: 'no-store' },
    )
    return response
  },

  /**
   * Remove a task assignment
   */
  removeTaskAssignment: async (
    projectId: string,
    taskId: string,
    assignmentId: string,
  ): Promise<void> => {
    await apiClient.delete(
      `/projects/${projectId}/tasks/${taskId}/assignments/${assignmentId}`,
    )
  },

  /**
   * Get available task data fields for a project
   * Used for field mapping in LLM Judge, generation prompts, etc.
   */
  getTaskFields: async (
    projectId: string,
    sampleCount: number = 5,
  ): Promise<{
    project_id: string
    fields: Array<{
      path: string
      display_name: string
      sample_value: string
      data_type: string
      is_nested: boolean
    }>
    sample_task_count: number
  }> => {
    const params = new URLSearchParams({
      sample_count: sampleCount.toString(),
    })
    const response = await apiClient.get(
      `/projects/${projectId}/task-fields?${params}`,
    )
    return response
  },

  /**
   * Save draft annotation data to the server.
   * Called by explicit Save and by the periodic background sync.
   */
  saveDraft: async (
    projectId: string,
    taskId: string,
    result: any[],
  ): Promise<void> => {
    const path = `/projects/${projectId}/tasks/${taskId}/draft`
    const previous = draftWrites.get(path) ?? Promise.resolve()
    const write = previous
      .catch(() => {})
      .then(() => apiClient.put(path, { result }))
    draftWrites.set(path, write)
    try {
      await write
    } finally {
      if (draftWrites.get(path) === write) draftWrites.delete(path)
    }
  },

  /**
   * Append a restorable draft checkpoint (opt-in; no-op server-side unless the
   * project has restorable_checkpoints_enabled). Append-only history, kept
   * after submit. See routers/projects/drafts.py.
   */
  saveCheckpoint: async (
    projectId: string,
    taskId: string,
    result: any[],
  ): Promise<void> => {
    await apiClient.post(`/projects/${projectId}/tasks/${taskId}/checkpoint`, {
      result,
    })
  },

  /** List the current user's checkpoint snapshots for a task (newest first, metadata only). */
  listCheckpoints: async (
    projectId: string,
    taskId: string,
  ): Promise<Array<{ id: string; created_at: string; size: number }>> => {
    const res: {
      checkpoints?: Array<{ id: string; created_at: string; size: number }>
    } = await apiClient.get(
      `/projects/${projectId}/tasks/${taskId}/checkpoints`,
    )
    return res.checkpoints || []
  },

  /** Fetch one checkpoint's full snapshot (the annotation result array). */
  getCheckpoint: async (
    projectId: string,
    taskId: string,
    checkpointId: string,
  ): Promise<{ id: string; created_at: string; result: any[] }> => {
    return apiClient.get(
      `/projects/${projectId}/tasks/${taskId}/checkpoints/${checkpointId}`,
    )
  },
}
