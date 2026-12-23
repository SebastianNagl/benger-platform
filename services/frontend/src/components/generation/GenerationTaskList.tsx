'use client'

import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { FilterToolbar } from '@/components/shared/FilterToolbar'
import { Pagination } from '@/components/shared/Pagination'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useToast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useBillingOrganization } from '@/hooks/useBillingOrganization'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { apiClient, getApiUrl } from '@/lib/api/client'
import { apiErrorMessage } from '@/lib/api/errors'
import { redirectToLoginAsExpired } from '@/lib/auth/sessionExpired'
import { logger } from '@/lib/utils/logger'
import { Project } from '@/types/labelStudio'
import { canStartGeneration } from '@/utils/permissions'
import {
  ArrowPathIcon,
  CheckCircleIcon,
  ClockIcon,
  PlayIcon,
  XCircleIcon,
} from '@heroicons/react/24/outline'
import { useCallback, useEffect, useRef, useState } from 'react'
import { GenerationControlModal } from './GenerationControlModal'
import { GenerationResultModal } from './GenerationResultModal'

interface TaskGenerationStatus {
  task_id: string
  model_id: string
  structure_key: string | null
  status: string | null
  generation_id: string | null
  generated_at: string | null
  error_message: string | null
  result_preview: string | null
  // Multi-run progress (migration 041). Backend may omit these fields for
  // legacy single-run rows; treat undefined as runs_requested=1.
  runs_requested?: number
  runs_completed?: number
  runs_failed?: number
  /** A completed cell whose answer was cut off at max_tokens. */
  truncated?: boolean
}

interface TaskWithGenerationStatus {
  id: string
  data: Record<string, any>
  meta?: Record<string, any>
  created_at: string
  generation_status: Record<string, TaskGenerationStatus[]> // model_id -> array of statuses (one per structure)
}

interface PaginatedTaskGenerationResponse {
  tasks: TaskWithGenerationStatus[]
  total: number
  page: number
  page_size: number
  total_pages: number
  models: string[]
  structures: string[]
  /** Model id -> name; a custom model's id is a random custom-<uuid>. */
  model_names?: Record<string, string>
}

interface GenerationTaskListProps {
  projectId: string
  projects?: Project[]
  selectedProject?: Project | null
  onProjectChange?: (project: Project) => void
}

// Helper function to get aggregate status for a model (across all structures)
function getAggregateStatus(
  modelStatuses: TaskGenerationStatus[] | TaskGenerationStatus | undefined,
): { status: string | null; hasResults: boolean } {
  if (!modelStatuses) {
    return { status: null, hasResults: false }
  }

  const statusArray = Array.isArray(modelStatuses)
    ? modelStatuses
    : [modelStatuses]

  if (statusArray.length === 0) {
    return { status: null, hasResults: false }
  }

  const hasResults = statusArray.some(
    (s) => s.status === 'completed' || s.status === 'failed',
  )

  // A status with status='completed' but a non-null error_message is the
  // worker's way of recording a per-call failure that finished its lifecycle
  // (e.g. provider returned an api_error, the import-time `seeds` error).
  // For colouring purposes treat those as failures, not successes.
  const isSuccessfulCompletion = (s: TaskGenerationStatus) =>
    s.status === 'completed' && !s.error_message

  const hasCompleted = statusArray.some(isSuccessfulCompletion)
  const hasRunning = statusArray.some(
    (s) => s.status === 'running' || s.status === 'pending',
  )
  const hasFailed = statusArray.some(
    (s) =>
      s.status === 'failed' || (s.status === 'completed' && !!s.error_message),
  )

  if (hasCompleted) return { status: 'completed', hasResults }
  if (hasRunning) return { status: 'running', hasResults }
  if (hasFailed) return { status: 'failed', hasResults }
  return { status: null, hasResults }
}

export function GenerationTaskList({
  projectId,
  projects,
  selectedProject,
  onProjectChange,
}: GenerationTaskListProps) {
  const { t } = useI18n()
  const [loading, setLoading] = useState(true)
  const [data, setData] = useState<PaginatedTaskGenerationResponse | null>(null)
  const [project, setProject] = useState<Project | null>(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<string | null>(null)
  // Structure-scoped view: null = aggregate across all prompt structures
  // (legacy behavior); a key narrows every cell to that structure's runs,
  // mirroring how the evaluations page scopes by evaluation method.
  const [structureFilter, setStructureFilter] = useState<string | null>(null)
  const [showControlModal, setShowControlModal] = useState(false)
  const [showResultModal, setShowResultModal] = useState(false)
  const [selectedTaskModel, setSelectedTaskModel] = useState<{
    taskId: string
    modelId: string
  } | null>(null)
  const [fetchError, setFetchError] = useState<string | null>(null)
  const [generatingCell, setGeneratingCell] = useState<{
    taskId: string
    modelId: string
  } | null>(null)
  const [contextMenu, setContextMenu] = useState<{
    x: number
    y: number
    taskId: string
    modelId: string
    status: string | null
    hasResults: boolean
  } | null>(null)
  const { user } = useAuth()
  const { addToast } = useToast()
  // Single-cell runs bill the org picked in the generation dialog.
  const { billingOrganizationId } = useBillingOrganization(projectId)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimeoutRef = useRef<NodeJS.Timeout | null>(null)
  const reconnectAttemptsRef = useRef(0)
  const fetchDataRef = useRef<() => void>(() => {})
  // Coalesce bursts of progress messages so a 5-cell parallel generation
  // doesn't fire 5 list refetches in a 200ms window.
  const wsRefetchTimerRef = useRef<NodeJS.Timeout | null>(null)

  // Lag the search input by 300ms so per-keystroke typing doesn't fan out
  // 750-query fetches against the backend. statusFilter is a discrete
  // dropdown so it doesn't need debouncing.
  const debouncedSearch = useDebouncedValue(search, 300)

  // Use refs for filter params so fetchData has a stable identity
  const pageRef = useRef(page)
  const pageSizeRef = useRef(pageSize)
  const searchRef = useRef(debouncedSearch)
  const statusFilterRef = useRef(statusFilter)
  const structureFilterRef = useRef(structureFilter)
  pageRef.current = page
  pageSizeRef.current = pageSize
  searchRef.current = debouncedSearch
  statusFilterRef.current = statusFilter
  structureFilterRef.current = structureFilter

  const fetchProjectData = useCallback(async () => {
    if (!projectId) return
    try {
      const projectData = await apiClient.get(`/projects/${projectId}`)
      setProject(projectData)
    } catch (error) {
      console.error('[GenerationTaskList] Failed to fetch project data:', error)
    }
  }, [projectId])

  // Stable fetchData - reads filter params from refs, only changes when projectId changes
  const fetchData = useCallback(async () => {
    if (!projectId) {
      setLoading(false)
      setData(null)
      return
    }
    try {
      logger.debug(
        '[GenerationTaskList] fetchData called for projectId:',
        projectId,
      )
      const params = new URLSearchParams({
        page: pageRef.current.toString(),
        page_size: pageSizeRef.current.toString(),
      })

      if (searchRef.current) params.append('search', searchRef.current)
      if (statusFilterRef.current)
        params.append('status_filter', statusFilterRef.current)
      if (structureFilterRef.current)
        params.append('structure_key', structureFilterRef.current)

      const url = `/generation-tasks/projects/${projectId}/task-status?${params}`
      logger.debug('[GenerationTaskList] Fetching from:', url)

      // Live status grid (WS ticks, filters, post-action refreshes): skip
      // the API client's 30 s GET cache.
      const responseData = await apiClient.get(url, { cache: 'no-store' })
      logger.debug('[GenerationTaskList] Received data:', responseData)
      setData(responseData)
      setFetchError(null)
    } catch (error: any) {
      console.error(
        '[GenerationTaskList] Failed to fetch task generation status:',
        error,
      )
      setFetchError(error.message || t('generation.taskList.loadError'))
    } finally {
      setLoading(false)
    }
  }, [projectId])

  // Fetch on mount, projectId change, and filter changes. We depend on
  // `debouncedSearch` (not `search`) so per-keystroke typing coalesces.
  useEffect(() => {
    fetchData()
  }, [
    fetchData,
    page,
    pageSize,
    debouncedSearch,
    statusFilter,
    structureFilter,
  ])

  // Fetch project data when projectId changes
  useEffect(() => {
    fetchProjectData()
  }, [fetchProjectData])

  // Keep fetchDataRef updated to avoid stale closures in WebSocket handler
  useEffect(() => {
    fetchDataRef.current = fetchData
  }, [fetchData])

  // Connect to WebSocket for real-time updates
  useEffect(() => {
    if (!projectId) return
    let mounted = true

    const connectWebSocket = () => {
      if (!mounted) return
      try {
        // Get WebSocket URL from API URL
        const apiUrl = getApiUrl()
        const wsProtocol = apiUrl.startsWith('https') ? 'wss' : 'ws'
        const wsHost = apiUrl.replace(/^https?:\/\//, '')
        const wsUrl = `${wsProtocol}://${wsHost}/api/ws/projects/${projectId}/generation-progress`

        logger.debug('Connecting to WebSocket for generation status:', wsUrl)

        const ws = new WebSocket(wsUrl)
        wsRef.current = ws

        ws.onopen = () => {
          logger.debug('WebSocket connected for generation status')
          reconnectAttemptsRef.current = 0
        }

        ws.onmessage = (event) => {
          try {
            const data = JSON.parse(event.data)
            logger.debug('WebSocket message for status update:', data)

            // Handle generation status updates - refresh on any non-connection message
            // Backend sends: 'connection' (initial), 'progress' (updates), or forwarded Redis messages
            if (data.type !== 'connection') {
              // Debounce so a burst of progress messages collapses into one
              // refetch instead of stampeding the list endpoint.
              if (wsRefetchTimerRef.current) {
                clearTimeout(wsRefetchTimerRef.current)
              }
              wsRefetchTimerRef.current = setTimeout(() => {
                wsRefetchTimerRef.current = null
                fetchDataRef.current()
              }, 400)
            }
          } catch (error) {
            console.error('Failed to parse WebSocket message:', error)
          }
        }

        ws.onerror = (error) => {
          console.error('WebSocket error:', error)
        }

        ws.onclose = (ev) => {
          logger.debug('WebSocket disconnected', ev.code)

          // 4401 / 4403 = backend rejected the WS handshake on auth/access.
          // Reconnecting can't fix it; fire the session-expired UX (red toast
          // + full-reload to /login). The redirect tears down the component
          // tree so no need to flip `mounted` first.
          if (ev.code === 4401 || ev.code === 4403) {
            redirectToLoginAsExpired()
            return
          }

          // Attempt to reconnect with exponential backoff (only if still mounted)
          if (mounted && reconnectAttemptsRef.current < 5) {
            const timeout = Math.min(
              1000 * Math.pow(2, reconnectAttemptsRef.current),
              30000,
            )
            reconnectTimeoutRef.current = setTimeout(() => {
              reconnectAttemptsRef.current++
              connectWebSocket()
            }, timeout)
          }
        }
      } catch (error) {
        console.error('Failed to connect WebSocket:', error)
      }
    }

    connectWebSocket()

    // Cleanup on unmount
    return () => {
      mounted = false
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
      }
      if (wsRefetchTimerRef.current) {
        clearTimeout(wsRefetchTimerRef.current)
        wsRefetchTimerRef.current = null
      }
      if (wsRef.current) {
        wsRef.current.close()
      }
    }
  }, [projectId]) // fetchData accessed via ref to avoid stale closure

  const getStatusIcon = (status: string | null) => {
    switch (status) {
      case 'completed':
        return <CheckCircleIcon className="h-5 w-5 text-emerald-600" />
      case 'failed':
        return <XCircleIcon className="h-5 w-5 text-red-600" />
      case 'running':
      case 'pending':
        return <ClockIcon className="h-5 w-5 animate-pulse text-amber-600" />
      default:
        return <XCircleIcon className="h-5 w-5 text-zinc-400" />
    }
  }

  const handleCellGenerate = useCallback(
    async (
      taskId: string,
      modelId: string,
      selectedStructureKeys?: string[],
    ) => {
      if (!project) return
      setGeneratingCell({ taskId, modelId })
      try {
        const generationConfig = project.generation_config || ({} as any)
        const promptStructures = generationConfig.prompt_structures || {}
        // Without an explicit pick, regenerate the project's active
        // structures, else the ones the grid shows. Never the structures
        // flagged exclude_from_generation (e.g. Bewertungsbogen prompts):
        // sending every key used to generate those too, at full cost.
        const generationKeys = Object.keys(promptStructures).filter(
          (key) => !promptStructures[key]?.exclude_from_generation,
        )
        const activeKeys = (
          generationConfig.selected_configuration?.active_structures || []
        ).filter((key: string) => generationKeys.includes(key))
        const keysToUse =
          selectedStructureKeys ||
          (activeKeys.length > 0 ? activeKeys : generationKeys)

        const requestBody: Record<string, any> = {
          mode: 'single',
          model_ids: [modelId],
          task_ids: [taskId],
        }
        if (keysToUse.length > 0) {
          requestBody.structure_keys = keysToUse
        }
        if (billingOrganizationId) {
          requestBody.billing_organization_id = billingOrganizationId
        }

        await apiClient.post(
          `/generation-tasks/projects/${projectId}/generate`,
          requestBody,
        )
        addToast(t('generation.taskList.cellGenerationQueued'), 'success')
        fetchData()
      } catch (error: any) {
        addToast(
          apiErrorMessage(error, t('generation.taskList.cellGenerationFailed')),
          'error',
        )
      } finally {
        setGeneratingCell(null)
      }
    },
    [project, projectId, billingOrganizationId, fetchData, addToast, t],
  )

  // Close context menu on outside click
  useEffect(() => {
    if (!contextMenu) return
    const handleClick = () => setContextMenu(null)
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [contextMenu])

  const getFirstDataField = (data: Record<string, any>) => {
    // Get first meaningful text field from task data
    const textFields = ['text', 'question', 'content', 'title', 'input']
    for (const field of textFields) {
      if (data[field]) {
        const text = String(data[field])
        return text.length > 100 ? text.substring(0, 100) + '...' : text
      }
    }
    // Fallback to first string value
    const firstString = Object.values(data).find((v) => typeof v === 'string')
    if (firstString) {
      const text = String(firstString)
      return text.length > 100 ? text.substring(0, 100) + '...' : text
    }
    return t('generation.taskList.noTextData')
  }

  const projectInlinePicker =
    projects && onProjectChange ? (
      <div className="w-56">
        <Select
          searchable
          value={selectedProject?.id?.toString() ?? ''}
          onValueChange={(id) => {
            const project = projects.find((p) => p.id.toString() === id)
            if (project) onProjectChange(project)
          }}
        >
          <SelectTrigger data-testid="generation-project-select">
            <SelectValue placeholder={t('generation.selectProject')} />
          </SelectTrigger>
          <SelectContent>
            {projects.map((p) => (
              <SelectItem key={p.id} value={p.id.toString()}>
                {p.title}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    ) : null

  const filterToolbar = (
    <FilterToolbar
      searchValue={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('generation.taskList.searchPlaceholder')}
      searchLabel={t('common.filters.search')}
      filtersLabel={t('common.filters.filters')}
      hasActiveFilters={
        !!statusFilter || !!structureFilter || search.trim() !== ''
      }
      onClearFilters={() => {
        setStatusFilter(null)
        setStructureFilter(null)
        setSearch('')
      }}
      clearLabel={t('common.filters.clearAll')}
      leftExtras={projectInlinePicker}
      rightExtras={
        canStartGeneration(user, project) && projectId ? (
          <Button variant="filled" onClick={() => setShowControlModal(true)}>
            {t('generation.taskList.startGeneration')}
          </Button>
        ) : null
      }
    >
      <FilterToolbar.Field label={t('generation.taskList.allStatuses')}>
        <Select
          value={statusFilter || ''}
          onValueChange={(v) => setStatusFilter(v || null)}
        >
          <SelectTrigger>
            <SelectValue placeholder={t('generation.taskList.allStatuses')} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="">
              {t('generation.taskList.allStatuses')}
            </SelectItem>
            <SelectItem value="completed">
              {t('generation.taskList.completed')}
            </SelectItem>
            <SelectItem value="failed">
              {t('generation.taskList.failed')}
            </SelectItem>
            <SelectItem value="running">
              {t('generation.taskList.running')}
            </SelectItem>
            <SelectItem value="pending">
              {t('generation.taskList.pending')}
            </SelectItem>
            <SelectItem value="not_generated">
              {t('generation.taskList.notGenerated')}
            </SelectItem>
          </SelectContent>
        </Select>
      </FilterToolbar.Field>
      {(data?.structures?.length ?? 0) > 1 && (
        <FilterToolbar.Field label={t('generation.taskList.structures')}>
          <Select
            searchable
            value={structureFilter || ''}
            onValueChange={(v) => setStructureFilter(v || null)}
          >
            <SelectTrigger>
              <SelectValue
                placeholder={t('generation.taskList.allStructures')}
              />
            </SelectTrigger>
            <SelectContent>
              <SelectItem pinned value="">
                {t('generation.taskList.allStructures')}
              </SelectItem>
              {(data?.structures ?? []).map((key) => {
                const ps = (project?.generation_config as any)
                  ?.prompt_structures?.[key]
                const label =
                  ps?.name && ps.name !== key ? `${ps.name} (${key})` : key
                return (
                  <SelectItem key={key} value={key}>
                    {label}
                  </SelectItem>
                )
              })}
            </SelectContent>
          </Select>
        </FilterToolbar.Field>
      )}
    </FilterToolbar>
  )

  if (loading && !data) {
    return (
      <div className="space-y-4">
        {filterToolbar}
        <div className="flex h-64 items-center justify-center">
          <div className="h-12 w-12 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
        </div>
      </div>
    )
  }

  if (fetchError && !data) {
    return (
      <div className="space-y-4">
        {filterToolbar}
        <div className="py-12 text-center">
          <p className="text-red-600 dark:text-red-400">
            {t('generation.taskList.loadError')}
          </p>
          <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400">
            {fetchError}
          </p>
          <Button
            variant="outline"
            onClick={() => fetchData()}
            className="mt-4"
          >
            {t('common.retry')}
          </Button>
        </div>
      </div>
    )
  }

  if (!data || data.models.length === 0) {
    return (
      <div className="space-y-4">
        {filterToolbar}
        <div className="py-12 text-center">
          <p className="text-zinc-600 dark:text-zinc-400">
            {t('generation.taskList.noModels')}
          </p>
          <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-500">
            {t('generation.taskList.configureFirst')}
          </p>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {filterToolbar}

      {/* Table */}
      <Card className="scrollbar-thin scrollbar-thumb-zinc-300 scrollbar-track-transparent overflow-x-auto dark:scrollbar-thumb-zinc-600">
        <table className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700">
          <thead className="bg-zinc-50 dark:bg-zinc-800">
            <tr>
              <th className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                {t('generation.taskList.task')}
              </th>
              {data.models.map((model) => (
                <th
                  key={model}
                  title={model}
                  className="px-4 py-3 text-center text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  {data.model_names?.[model] || model}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-200 bg-white dark:divide-zinc-700 dark:bg-zinc-900">
            {data.tasks
              .filter((task) => {
                if (!search.trim()) return true
                const q = search.trim().toLowerCase()
                return (
                  getFirstDataField(task.data).toLowerCase().includes(q) ||
                  task.id.toLowerCase().includes(q)
                )
              })
              .map((task) => (
                <tr
                  key={task.id}
                  className="hover:bg-zinc-50 dark:hover:bg-zinc-800/50"
                >
                  <td className="px-4 py-3 text-sm whitespace-nowrap text-zinc-900 dark:text-zinc-100">
                    <div className="max-w-xs truncate">
                      {getFirstDataField(task.data)}
                    </div>
                    <div className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      ID: {task.id.substring(0, 8)}...
                    </div>
                  </td>
                  {data.models.map((model) => {
                    const rawStatuses = task.generation_status[model]
                    // Handle both array and object formats
                    const modelStatuses = !rawStatuses
                      ? []
                      : Array.isArray(rawStatuses)
                        ? rawStatuses
                        : [rawStatuses]
                    const { status, hasResults } =
                      getAggregateStatus(modelStatuses)

                    // Build tooltip showing status of each structure.
                    // status='completed' + error_message means the worker
                    // recorded a per-call failure that ran to lifecycle end —
                    // count those in failed, not completed.
                    const structureCount = modelStatuses.length
                    const completedCount = modelStatuses.filter(
                      (s) => s.status === 'completed' && !s.error_message,
                    ).length
                    const runningCount = modelStatuses.filter(
                      (s) => s.status === 'running' || s.status === 'pending',
                    ).length
                    const failedCount = modelStatuses.filter(
                      (s) =>
                        s.status === 'failed' ||
                        (s.status === 'completed' && !!s.error_message),
                    ).length

                    let tooltip = ''
                    if (structureCount > 0) {
                      tooltip = t('generation.taskList.tooltipStats', {
                        completed: completedCount,
                        running: runningCount,
                        failed: failedCount,
                      })
                      if (hasResults) {
                        tooltip += ' - ' + t('generation.taskList.clickToView')
                      }
                    } else {
                      tooltip = t('generation.taskList.notYetGenerated')
                    }

                    // Multi-run progress (migration 041): show "completed/requested"
                    // when any structure has runs_requested > 1. Picks the max
                    // requested across structures so a per-cell glance shows the
                    // worst-case progress.
                    const runsRequestedMax = modelStatuses.reduce(
                      (max, s) => Math.max(max, s.runs_requested ?? 1),
                      1,
                    )
                    const runsCompletedSum = modelStatuses.reduce(
                      (sum, s) => sum + (s.runs_completed ?? 0),
                      0,
                    )
                    const runsFailedSum = modelStatuses.reduce(
                      (sum, s) => sum + (s.runs_failed ?? 0),
                      0,
                    )
                    // An answer cut off at max_tokens counts as completed
                    // and is scored; the cell says so.
                    const truncatedCount = modelStatuses.filter(
                      (s) => s.status === 'completed' && s.truncated,
                    ).length
                    if (truncatedCount > 0) {
                      tooltip +=
                        ' - ' +
                        t('generation.taskList.cutOffHint', {
                          count: truncatedCount,
                        })
                    }
                    const showMultiRunBadge = runsRequestedMax > 1
                    if (showMultiRunBadge) {
                      tooltip += ` — runs ${runsCompletedSum}/${runsRequestedMax * Math.max(1, structureCount)}`
                      if (runsFailedSum > 0)
                        tooltip += ` (${runsFailedSum} failed)`
                    }

                    const isGenerating =
                      generatingCell?.taskId === task.id &&
                      generatingCell?.modelId === model
                    const isRunningOrPending =
                      status === 'running' || status === 'pending'
                    const canGenerate =
                      canStartGeneration(user, project) &&
                      !isRunningOrPending &&
                      !isGenerating

                    return (
                      <td
                        key={model}
                        className="relative px-4 py-3 text-center whitespace-nowrap"
                        onContextMenu={(e) => {
                          if (!canStartGeneration(user, project)) return
                          e.preventDefault()
                          setContextMenu({
                            x: e.clientX,
                            y: e.clientY,
                            taskId: task.id,
                            modelId: model,
                            status,
                            hasResults,
                          })
                        }}
                      >
                        <button
                          onClick={() => {
                            setSelectedTaskModel({
                              taskId: task.id,
                              modelId: model,
                            })
                            setShowResultModal(true)
                          }}
                          className="inline-flex cursor-pointer items-center justify-center transition-transform hover:scale-110"
                          title={tooltip}
                        >
                          {isGenerating ? (
                            <div className="h-4 w-4 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400" />
                          ) : (
                            getStatusIcon(status)
                          )}
                        </button>
                        {showMultiRunBadge && (
                          <span className="ml-1 inline-block rounded-full bg-zinc-100 px-2.5 py-0.5 align-middle text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                            {runsCompletedSum}/
                            {runsRequestedMax * Math.max(1, structureCount)}
                            {runsFailedSum > 0 && (
                              <span className="ml-1 text-red-600 dark:text-red-400">
                                !
                              </span>
                            )}
                          </span>
                        )}
                        {truncatedCount > 0 && (
                          <Badge
                            variant="warning"
                            className="ml-1 align-middle"
                            data-testid="cell-cut-off"
                          >
                            {t('generation.taskList.cutOff')}
                          </Badge>
                        )}
                      </td>
                    )
                  })}
                </tr>
              ))}
          </tbody>
        </table>
      </Card>

      {/* Pagination */}
      {data.total > 0 && (
        <div className="mt-4">
          <Pagination
            currentPage={page}
            totalPages={data.total_pages}
            totalItems={data.total}
            pageSize={pageSize}
            onPageChange={setPage}
            onPageSizeChange={(newPageSize) => {
              setPageSize(newPageSize)
              setPage(1) // Reset to first page when changing page size
            }}
            pageSizeOptions={[25, 50, 100]}
          />
        </div>
      )}

      {/* Modals */}
      {showControlModal && (
        <GenerationControlModal
          isOpen={showControlModal}
          projectId={projectId}
          models={data.models}
          project={project || undefined}
          onClose={() => setShowControlModal(false)}
          onSuccess={() => {
            setShowControlModal(false)
            fetchData()
          }}
        />
      )}

      {showResultModal && selectedTaskModel && (
        <GenerationResultModal
          isOpen={showResultModal}
          taskId={selectedTaskModel.taskId}
          modelId={selectedTaskModel.modelId}
          modelName={data.model_names?.[selectedTaskModel.modelId]}
          onClose={() => {
            setShowResultModal(false)
            setSelectedTaskModel(null)
          }}
          onRegenerate={
            canStartGeneration(user, project) ? handleCellGenerate : undefined
          }
          availableStructureKeys={Object.keys(
            project?.generation_config?.prompt_structures || {},
          )}
        />
      )}

      {/* Context menu for cell actions */}
      {contextMenu && (
        <div
          className="fixed z-50 min-w-[160px] rounded-lg bg-white py-1 shadow-lg ring-1 ring-black/5 dark:bg-zinc-900 dark:ring-white/10"
          style={{ left: contextMenu.x, top: contextMenu.y }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          {contextMenu.hasResults && (
            <button
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-zinc-700 hover:bg-zinc-100 dark:text-zinc-200 dark:hover:bg-zinc-800"
              onClick={() => {
                setSelectedTaskModel({
                  taskId: contextMenu.taskId,
                  modelId: contextMenu.modelId,
                })
                setShowResultModal(true)
                setContextMenu(null)
              }}
            >
              <CheckCircleIcon className="h-4 w-4" />
              {t('generation.taskList.viewResults')}
            </button>
          )}
          {contextMenu.status !== 'running' &&
            contextMenu.status !== 'pending' && (
              <button
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-zinc-700 hover:bg-zinc-100 dark:text-zinc-200 dark:hover:bg-zinc-800"
                onClick={() => {
                  handleCellGenerate(contextMenu.taskId, contextMenu.modelId)
                  setContextMenu(null)
                }}
              >
                {contextMenu.status === null ? (
                  <>
                    <PlayIcon className="h-4 w-4" />
                    {t('generation.taskList.generate')}
                  </>
                ) : (
                  <>
                    <ArrowPathIcon className="h-4 w-4" />
                    {t('generation.taskList.regenerate')}
                  </>
                )}
              </button>
            )}
        </div>
      )}
    </div>
  )
}
