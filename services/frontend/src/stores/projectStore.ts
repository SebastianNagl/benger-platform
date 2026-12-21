/**
 * Project store - Label Studio aligned state management
 *
 * This store manages the project state following Label Studio patterns
 * while maintaining BenGER's LLM capabilities.
 */

import { toast } from '@/components/shared/Toast'
import { isExamNotReadyError, projectNotOpenYet } from '@/lib/api/errors'
import { projectsAPI } from '@/lib/api/projects'
import { repeatedImport } from '@/lib/import/repeatedImport'
import { logger } from '@/lib/utils/logger'
import { translate as t } from '@/lib/utils/translate'
import { Annotation, Project, Task } from '@/types/labelStudio'
import { create } from 'zustand'
import { devtools } from 'zustand/middleware'

// updateProject rethrows (issue #289) so page-level savers can hold their
// edit state; wrappers that keep a no-throw contract surface the error here.
const toastUpdateFailure = (error: unknown) => {
  const message =
    error instanceof Error ? error.message : t('store.project.updateFailed')
  toast(message, 'error')
}

// The latest request per project. A plain read (`shared`), such as a page
// and its breadcrumb loading a project they do not hold yet, joins it instead
// of sending a second one; any other call reads anew, so a refresh after a
// write never resolves with data read before it, and an older response that
// lands after a newer one is dropped.
const projectFetchesInFlight = new Map<
  string,
  { promise?: Promise<Project | null> }
>()

// Sequence number of the latest project-list request. Lists with different
// scopes (search, archive state, all private projects) can be in flight at
// once, e.g. when a page restores its filters; only the newest may fill the
// store, so an older response that lands later cannot replace the list the
// page's filters asked for.
let latestProjectListRequest = 0

interface ProjectStore {
  // State
  projects: Project[]
  currentProject: Project | null
  currentTask: Task | null
  currentTaskPosition: number | null
  currentTaskTotal: number | null
  loading: boolean
  error: string | null
  searchQuery: string
  // Task cycling state
  taskCycle: Task[]
  currentTaskIndex: number
  // Annotation completion state
  allTasksCompleted: boolean
  // Project whose task reads the server last refused with 403
  // `exam_not_ready` (a participant of an exam not released yet), else null.
  // The labeling page shows a notice for it instead of "no tasks".
  examNotReadyProjectId: string | null
  // The project the last project read was refused for because it has not
  // opened to the viewer yet (403 `project_window_upcoming`), with when it
  // opens, else null. Its pages show when it opens instead of "not found".
  lockedProject: { id: string; opensAt: string | null } | null
  // Tasks the user annotated, from the last /next answer that had no task
  // left for them (else null): 0 means they were given no work, not done.
  nextTaskUserCompleted: number | null
  // Pagination state
  currentPage: number
  pageSize: number
  totalProjects: number
  totalPages: number
  // Configuration tracking
  labelConfigVersion: number
  // Last-used list filters, so pagination / page-size changes re-fetch with the
  // same archive + visibility scope instead of silently dropping it.
  lastIsArchived: boolean
  lastIncludeAllPrivate: boolean
  lastOnlyDeleted: boolean
  lastIncludeLocked: boolean

  // Project actions
  fetchProjects: (
    page?: number,
    pageSize?: number,
    isArchived?: boolean,
    includeAllPrivate?: boolean,
    onlyDeleted?: boolean,
    search?: string,
    includeLocked?: boolean,
  ) => Promise<void>
  fetchProject: (
    projectId: string,
    options?: { shared?: boolean },
  ) => Promise<Project | null>
  createProject: (data: {
    title: string
    description?: string
    label_config?: string
  }) => Promise<Project>
  updateProject: (projectId: string, updates: Partial<Project>) => Promise<void>
  selectProject: (projectId: string) => void
  archiveProject: (projectId: string) => Promise<void>
  deleteProject: (projectId: string) => Promise<void>

  // Task actions
  fetchProjectTasks: (
    projectId: string,
    excludeMyAnnotations?: boolean,
    options?: {
      search?: string
      dateFrom?: string
      dateTo?: string
      sortBy?: 'id' | 'created' | 'completed' | 'annotations' | 'generations'
      sortOrder?: 'asc' | 'desc'
    },
  ) => Promise<Task[]>
  getNextTask: (projectId: string) => Promise<Task | null>
  setTaskByIndex: (index: number) => void
  advanceToNextTask: () => void
  completeCurrentTask: () => void | Promise<void>
  importData: (
    projectId: string,
    data: any[],
    extras?: {
      evaluation_runs?: any[]
      human_evaluation_configs?: any[]
      human_evaluation_sessions?: any[]
      human_evaluation_results?: any[]
      preference_rankings?: any[]
      likert_scale_evaluations?: any[]
      korrektur_comments?: any[]
    },
  ) => Promise<void>

  // Annotation actions
  skipTask: (comment?: string) => Promise<void>
  createAnnotationInternal: (
    taskId: string,
    data: any,
    skipAdvance?: boolean,
  ) => Promise<Annotation>
  /** Leave the current task after the server refused a submission because
   * the task reached its maximum number of annotations: drop it from the
   * open-mode cycle (or ask /next in auto mode), so it no longer looks open. */
  leaveFullTask: () => Promise<void>

  // UI actions
  setSearchQuery: (query: string) => void
  setCurrentPage: (page: number) => void
  setPageSize: (size: number) => void
  clearError: () => void
  resetAnnotationCompletion: () => void
}

export const useProjectStore = create<ProjectStore>()(
  devtools(
    (set, get) => ({
      // Initial state
      projects: [],
      currentProject: null,
      currentTask: null,
      currentTaskPosition: null,
      currentTaskTotal: null,
      loading: false,
      error: null,
      searchQuery: '',
      // Task cycling
      taskCycle: [],
      currentTaskIndex: 0,
      // Annotation completion
      allTasksCompleted: false,
      examNotReadyProjectId: null,
      lockedProject: null,
      nextTaskUserCompleted: null,
      currentPage: 1,
      pageSize: 50,
      totalProjects: 0,
      totalPages: 0,
      labelConfigVersion: 0,
      lastIsArchived: false,
      lastIncludeAllPrivate: false,
      lastOnlyDeleted: false,
      lastIncludeLocked: false,

      // Project actions
      fetchProjects: async (
        page?: number,
        pageSize?: number,
        isArchived?: boolean,
        includeAllPrivate?: boolean,
        onlyDeleted?: boolean,
        search?: string,
        includeLocked?: boolean,
      ) => {
        const currentPageToUse = page ?? get().currentPage
        const pageSizeToUse = pageSize ?? get().pageSize
        // Fall back to the last-used filters when a caller (pagination,
        // page-size change, importData) omits them. Without this, `undefined`
        // drops the archive/visibility scope and re-fetches every project,
        // re-populating the active list with archived rows. `??` preserves an
        // explicit `false`.
        const isArchivedToUse = isArchived ?? get().lastIsArchived
        const includeAllPrivateToUse =
          includeAllPrivate ?? get().lastIncludeAllPrivate
        // The deleted-projects lens is never inherited: only pagination
        // (which passes lastOnlyDeleted on) keeps it, so a later plain fetch
        // (dashboard, model pickers, the active list) cannot pull deleted
        // projects into the store.
        const onlyDeletedToUse = onlyDeleted ?? false
        // The projects list's search is never inherited either: only the
        // list and its pagination pass it, so another caller (leaderboard,
        // project pickers) never gets a list narrowed by it.
        const searchToUse = search ?? ''
        // The locked rows (content that opens later) are for the projects
        // list only and never inherited either, except by its pagination.
        const includeLockedToUse = includeLocked ?? false
        const requestId = ++latestProjectListRequest
        const isLatest = () => requestId === latestProjectListRequest

        set({
          loading: true,
          error: null,
          lastIsArchived: isArchivedToUse,
          lastIncludeAllPrivate: includeAllPrivateToUse,
          lastOnlyDeleted: onlyDeletedToUse,
          lastIncludeLocked: includeLockedToUse,
        })
        try {
          const response = await projectsAPI.list(
            currentPageToUse,
            pageSizeToUse,
            searchToUse,
            // Deleted projects are listed whatever their archive state.
            onlyDeletedToUse ? undefined : isArchivedToUse,
            includeAllPrivateToUse,
            onlyDeletedToUse,
            includeLockedToUse,
          )

          if (!isLatest()) return

          // Ensure response has the expected structure
          const projects = response?.items || []
          const total = response?.total || 0
          const pages = response?.pages || 1

          set({
            projects: Array.isArray(projects) ? projects : [],
            loading: false,
            currentPage: currentPageToUse,
            pageSize: pageSizeToUse,
            totalProjects: total,
            totalPages: pages,
          })
        } catch (error) {
          if (!isLatest()) return
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.fetchFailed')
          set({ error: message, loading: false, projects: [] })
          toast(message, 'error')
        }
      },

      fetchProject: (projectId: string, options?: { shared?: boolean }) => {
        const pending = projectFetchesInFlight.get(projectId)?.promise
        if (pending && options?.shared) return pending
        const entry: { promise?: Promise<Project | null> } = {}
        projectFetchesInFlight.set(projectId, entry)
        const isLatest = () => projectFetchesInFlight.get(projectId) === entry
        entry.promise = (async (): Promise<Project | null> => {
          set({ loading: true, error: null })
          try {
            const project = await projectsAPI.get(projectId)
            if (!isLatest()) return project
            set((state) => {
              // Check if project exists in the list, if not add it
              const existingIndex = state.projects.findIndex(
                (p) => p.id === projectId,
              )
              let updatedProjects = state.projects

              if (existingIndex >= 0) {
                // Update existing project
                updatedProjects = state.projects.map((p) =>
                  p.id === projectId ? project : p,
                )
              } else {
                // Add new project to the list
                updatedProjects = [...state.projects, project]
              }

              return {
                projects: updatedProjects,
                currentProject: project,
                loading: false,
                lockedProject: null,
                // Clear task cycle when switching projects
                taskCycle: [],
                currentTaskIndex: 0,
              }
            })
            return project
          } catch (error) {
            const message =
              error instanceof Error
                ? error.message
                : t('store.project.fetchOneFailed')
            if (!isLatest()) return null
            const notOpen = projectNotOpenYet(error)
            set({
              error: message,
              loading: false,
              lockedProject: notOpen ? { id: projectId, ...notOpen } : null,
            })
            // A project the viewer may not see (403) or that does not exist
            // (404): the page says so in its own words ("project not
            // found"), so no toast repeats the API's English reason.
            const status = (error as { response?: { status?: number } })
              ?.response?.status
            if (status !== 403 && status !== 404) toast(message, 'error')
            return null
          }
        })().finally(() => {
          if (isLatest()) projectFetchesInFlight.delete(projectId)
        })
        return entry.promise
      },

      createProject: async (data: {
        title: string
        description?: string
        label_config?: string
      }) => {
        set({ loading: true, error: null })
        try {
          const project = await projectsAPI.create(data)
          set((state) => ({
            projects: [...state.projects, project],
            currentProject: project,
            loading: false,
          }))
          toast(t('store.project.created'), 'success')
          return project
        } catch (error) {
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.createFailed')
          set({ error: message, loading: false })
          toast(message, 'error')
          throw error
        }
      },

      updateProject: async (projectId: string, updates: Partial<Project>) => {
        set({ loading: true, error: null })
        try {
          const updatedProject = await projectsAPI.update(projectId, updates)
          set((state) => ({
            projects: state.projects.map((p) =>
              p.id === projectId ? updatedProject : p,
            ),
            currentProject:
              state.currentProject?.id === projectId
                ? updatedProject
                : state.currentProject,
            loading: false,
            // Increment config version when label_config changes
            labelConfigVersion:
              'label_config' in updates
                ? state.labelConfigVersion + 1
                : state.labelConfigVersion,
          }))
          // No success toast: callers confirm a save themselves, once
          // (the project page's auto-save shows one "Gespeichert" per
          // batch). Toasting here too doubled every confirmation.
        } catch (error) {
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.updateFailed')
          set({ error: message, loading: false })
          // No toast here — callers own the specific error message. Rethrow so
          // card savers can keep their edit state on failure (issue #289);
          // matches the createProject contract above.
          throw error
        }
      },

      selectProject: (projectId: string) => {
        const project = get().projects.find((p) => p.id === projectId)
        set({ currentProject: project || null })
      },

      archiveProject: async (projectId: string) => {
        try {
          await get().updateProject(projectId, { is_archived: true })
        } catch (error) {
          // updateProject rethrows but leaves toasting to callers; these
          // wrappers keep their historical no-throw contract and toast here.
          toastUpdateFailure(error)
        }
      },

      unarchiveProject: async (projectId: string) => {
        try {
          await get().updateProject(projectId, { is_archived: false })
        } catch (error) {
          toastUpdateFailure(error)
        }
      },

      deleteProject: async (projectId: string) => {
        set({ loading: true, error: null })
        try {
          await projectsAPI.delete(projectId)
          set((state) => ({
            projects: state.projects.filter((p) => p.id !== projectId),
            currentProject:
              state.currentProject?.id === projectId
                ? null
                : state.currentProject,
            loading: false,
          }))
          toast(t('store.project.deleted'), 'success')
        } catch (error) {
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.deleteFailed')
          set({ error: message, loading: false })
          toast(message, 'error')
        }
      },

      // Task actions
      fetchProjectTasks: async (
        projectId: string,
        excludeMyAnnotations?: boolean,
        options?: {
          search?: string
          dateFrom?: string
          dateTo?: string
          sortBy?:
            'id' | 'created' | 'completed' | 'annotations' | 'generations'
          sortOrder?: 'asc' | 'desc'
        },
      ) => {
        set({ loading: true, error: null, examNotReadyProjectId: null })
        try {
          // Fetch all tasks by using pagination if necessary. When the caller
          // passes `search`/date/sort options, those propagate to every page
          // request — the backend filters in SQL, so a search for a single
          // matching row stops the loop after one round-trip instead of
          // streaming the whole project to the client and filtering in JS.
          let allTasks: Task[] = []
          let page = 1
          const pageSize = 100 // Maximum API limit

          while (true) {
            const tasks = await projectsAPI.getTasks(projectId, {
              page,
              pageSize,
              excludeMyAnnotations,
              search: options?.search,
              dateFrom: options?.dateFrom,
              dateTo: options?.dateTo,
              sortBy: options?.sortBy,
              sortOrder: options?.sortOrder,
            })
            allTasks.push(...tasks)

            // If we got less than pageSize tasks, we've reached the end
            if (tasks.length < pageSize) {
              break
            }
            page++
          }

          // Update taskCycle so setTaskByIndex works after this call
          set({
            loading: false,
            taskCycle: allTasks,
            currentTaskTotal: allTasks.length,
          })
          return allTasks
        } catch (error) {
          if (isExamNotReadyError(error)) {
            // Not an error to toast: the page shows the "not released yet"
            // notice (the server's English message would not be localized).
            set({ loading: false, examNotReadyProjectId: projectId })
            return []
          }
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.fetchTasksFailed')
          set({ error: message, loading: false })
          toast(message, 'error')
          return []
        }
      },

      getNextTask: async (projectId: string) => {
        set({
          loading: true,
          error: null,
          examNotReadyProjectId: null,
          nextTaskUserCompleted: null,
        })
        try {
          const state = get()
          const project = state.currentProject
          // Auto mode: skip pre-loading, always use API /next (pull model)
          const isAutoMode = project?.assignment_mode === 'auto'

          // Pre-load task cycle for open/manual modes only
          if (!isAutoMode && state.taskCycle.length === 0) {
            // Use excludeMyAnnotations so the backend filters out tasks
            // the current user has already annotated (per-user, not global is_labeled)
            const tasks = await get().fetchProjectTasks(projectId, true)
            if (get().examNotReadyProjectId === projectId) {
              // /next would be refused the same way.
              return null
            }
            if (tasks && tasks.length > 0) {
              // Backend already excludes user's completed tasks and applies
              // randomized ordering when project.randomize_task_order is enabled
              set({
                taskCycle: tasks,
                currentTaskIndex: 0,
                currentTaskTotal: tasks.length,
              })
            }
            // If no tasks returned, fall through to API fallback below
            // which correctly distinguishes "no tasks in project" from
            // "user has completed all tasks"
          }

          const currentState = get()
          const { taskCycle, currentTaskIndex } = currentState

          // Use local cycle for open/manual modes only
          if (!isAutoMode && taskCycle.length > 0) {
            // Get current task or advance to next
            const currentTask = taskCycle[currentTaskIndex]

            set({
              currentTask: currentTask,
              currentTaskPosition: currentTaskIndex + 1,
              currentTaskTotal: taskCycle.length,
              loading: false,
            })

            return currentTask
          }

          // API-based approach (always used for auto mode, fallback for others)
          const result = await projectsAPI.getNextTask(projectId)
          if (result.task) {
            set({
              currentTask: result.task,
              currentTaskPosition: result.current_position || null,
              currentTaskTotal: result.total_tasks || null,
              loading: false,
            })
            return result.task
          } else {
            set({
              currentTask: null,
              currentTaskPosition: null,
              currentTaskTotal: null,
              loading: false,
              nextTaskUserCompleted: result.user_completed_tasks ?? null,
            })
            toast(t('store.project.noMoreTasks'), 'info')
            return null
          }
        } catch (error) {
          if (isExamNotReadyError(error)) {
            set({ loading: false, examNotReadyProjectId: projectId })
            return null
          }
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.nextTaskFailed')
          set({ error: message, loading: false })
          toast(message, 'error')
          return null
        }
      },

      setTaskByIndex: (index: number) => {
        const state = get()
        const { taskCycle } = state

        if (taskCycle.length > 0 && index >= 0 && index < taskCycle.length) {
          const task = taskCycle[index]

          set({
            currentTaskIndex: index,
            currentTask: task,
            currentTaskPosition: index + 1,
            currentTaskTotal: taskCycle.length,
          })

          logger.debug(`Set current task to index ${index} (${task?.id})`)
        } else {
          console.warn(
            `Invalid task index ${index} for task cycle of length ${taskCycle.length}`,
          )
        }
      },

      advanceToNextTask: () => {
        const state = get()
        const { taskCycle, currentTaskIndex } = state

        if (taskCycle.length > 0) {
          let nextIndex = (currentTaskIndex + 1) % taskCycle.length

          // Check if we're looping back to the beginning
          if (nextIndex === 0 && currentTaskIndex > 0) {
            toast(t('store.project.allTasksCompletedRestart'), 'info')
          }

          // Get the next task and update all related state
          const nextTask = taskCycle[nextIndex] || null

          set({
            currentTaskIndex: nextIndex,
            currentTask: nextTask,
            currentTaskPosition: nextIndex + 1,
            currentTaskTotal: taskCycle.length,
          })
        }
      },

      // Remove the current task from the cycle and check for completion.
      // Used after questionnaire/evaluation modals close (where skipAdvance was true).
      completeCurrentTask: async () => {
        const isAutoMode = get().currentProject?.assignment_mode === 'auto'

        if (isAutoMode) {
          // Auto mode: fetch next task from API /next (pull model)
          const projectId = get().currentProject?.id
          if (projectId) {
            const nextTask = await get().getNextTask(projectId)
            if (!nextTask) {
              set({ allTasksCompleted: true })
            }
          }
          return
        }

        // Open/manual mode: manipulate local task cycle
        const state = get()
        const { taskCycle, currentTaskIndex } = state

        // Remove the completed task from the cycle
        const updatedCycle = taskCycle.filter((_, i) => i !== currentTaskIndex)

        if (updatedCycle.length === 0) {
          // All tasks done — trigger redirect via allTasksCompleted
          set({
            taskCycle: [],
            currentTask: null,
            currentTaskPosition: null,
            currentTaskTotal: null,
            allTasksCompleted: true,
          })
        } else {
          // Move to next task (stay at same index since we removed one)
          const nextIndex =
            currentTaskIndex >= updatedCycle.length ? 0 : currentTaskIndex
          const nextTask = updatedCycle[nextIndex]

          set({
            taskCycle: updatedCycle,
            currentTaskIndex: nextIndex,
            currentTask: nextTask,
            currentTaskPosition: nextIndex + 1,
            currentTaskTotal: updatedCycle.length,
          })
        }
      },

      importData: async (
        projectId: string,
        data: any[],
        extras?: Record<string, unknown>,
      ) => {
        set({ loading: true, error: null })
        try {
          // Async job flow: serialize the nested envelope to a JSON file, upload
          // it straight to object storage via a presigned URL, then let a worker
          // stream-import it — keeping the bulk payload off the API request path.
          const file = new File(
            [JSON.stringify({ data, ...(extras || {}) })],
            `import-${Date.now()}.json`,
            { type: 'application/json' },
          )
          const job = await projectsAPI.runNestedImportJob(projectId, file)
          set({ loading: false })
          if (repeatedImport(job)) {
            // The project already imported this data; nothing was added.
            toast(t('store.project.alreadyImported'), 'info')
          } else {
            const created =
              job.result?.created_tasks ??
              job.result?.total_items ??
              data.length
            toast(t('store.project.imported', { count: created }), 'success')
            const skippedSchedules =
              job.result?.skipped_task_schedules?.length || 0
            if (skippedSchedules > 0) {
              toast(
                t('projects.list.importSkippedTaskSchedules', {
                  count: skippedSchedules,
                }),
                'warning',
              )
            }
          }

          // Update project task count
          // If this is the current project, fetch its updated data
          const currentProject = get().currentProject
          if (currentProject && currentProject.id === projectId) {
            await get().fetchProject(projectId)
          } else {
            // Otherwise just refresh the projects list
            await get().fetchProjects()
          }
        } catch (error) {
          const message =
            error instanceof Error
              ? error.message
              : t('store.project.importFailed')
          set({ error: message, loading: false })
          toast(message, 'error')
        }
      },

      // Annotation actions
      createAnnotationInternal: async (
        taskId: string,
        data: any,
        skipAdvance: boolean = false,
      ) => {
        logger.debug('createAnnotationInternal called', { taskId, skipAdvance })
        try {
          const annotation = await projectsAPI.createAnnotation(taskId, data)
          logger.debug('Annotation created successfully:', annotation)

          if (!skipAdvance) {
            logger.debug('Auto-advancing to next task...')
            const isAutoMode = get().currentProject?.assignment_mode === 'auto'

            if (isAutoMode) {
              // Auto mode: fetch next task from API /next (pull model)
              const projectId = get().currentProject?.id
              if (projectId) {
                const nextTask = await get().getNextTask(projectId)
                if (!nextTask) {
                  set({ allTasksCompleted: true })
                }
              }
            } else {
              // Open/manual mode: manipulate local task cycle
              const state = get()
              const { taskCycle, currentTaskIndex } = state

              // Remove the annotated task from the cycle
              const updatedCycle = taskCycle.filter(
                (_, i) => i !== currentTaskIndex,
              )

              if (updatedCycle.length === 0) {
                // All tasks annotated - trigger completion
                set({
                  taskCycle: [],
                  currentTask: null,
                  currentTaskPosition: null,
                  currentTaskTotal: null,
                  allTasksCompleted: true,
                })
              } else {
                // Move to next task (stay at same index since we removed one)
                const nextIndex =
                  currentTaskIndex >= updatedCycle.length ? 0 : currentTaskIndex
                const nextTask = updatedCycle[nextIndex]

                set({
                  taskCycle: updatedCycle,
                  currentTaskIndex: nextIndex,
                  currentTask: nextTask,
                  currentTaskPosition: nextIndex + 1,
                  currentTaskTotal: updatedCycle.length,
                })
              }
            }
          } else {
            logger.debug('Skipping auto-advance as requested')
          }

          return annotation
        } catch (error) {
          console.error('createAnnotationInternal error:', error)
          throw error
        }
      },

      leaveFullTask: async () => {
        if (get().currentProject?.assignment_mode === 'auto') {
          // Auto mode: /next never hands out a task the user cannot submit.
          const projectId = get().currentProject?.id
          if (projectId) {
            const nextTask = await get().getNextTask(projectId)
            if (!nextTask) {
              set({ allTasksCompleted: true })
            }
          }
          return
        }
        const { taskCycle, currentTaskIndex } = get()
        const updatedCycle = taskCycle.filter((_, i) => i !== currentTaskIndex)
        if (updatedCycle.length === 0) {
          set({
            taskCycle: [],
            currentTask: null,
            currentTaskPosition: null,
            currentTaskTotal: null,
            allTasksCompleted: true,
          })
          return
        }
        const nextIndex =
          currentTaskIndex >= updatedCycle.length ? 0 : currentTaskIndex
        set({
          taskCycle: updatedCycle,
          currentTaskIndex: nextIndex,
          currentTask: updatedCycle[nextIndex],
          currentTaskPosition: nextIndex + 1,
          currentTaskTotal: updatedCycle.length,
        })
      },

      skipTask: async (comment?: string) => {
        const currentTask = get().currentTask
        const currentProject = get().currentProject

        if (!currentTask || !currentProject) return

        try {
          // Through the API client, so an expired access token is refreshed.
          await projectsAPI.skipTask(currentProject.id, currentTask.id, comment)

          // Handle task cycling after skip
          const isAutoMode = currentProject?.assignment_mode === 'auto'

          if (isAutoMode) {
            // Auto mode: fetch next task from API /next (pull model)
            if (currentProject.id) {
              const nextTask = await get().getNextTask(currentProject.id)
              if (!nextTask) {
                set({ allTasksCompleted: true })
              }
            }
          } else if (currentProject.skip_queue === 'requeue_for_me') {
            // Keep task in cycle, just advance to next
            get().advanceToNextTask()
          } else {
            // requeue_for_others or ignore_skipped: remove from this user's cycle
            const { taskCycle, currentTaskIndex } = get()
            const updatedCycle = taskCycle.filter(
              (_, i) => i !== currentTaskIndex,
            )

            if (updatedCycle.length === 0) {
              set({
                taskCycle: [],
                currentTask: null,
                currentTaskPosition: null,
                currentTaskTotal: null,
                allTasksCompleted: true,
              })
            } else {
              const nextIndex =
                currentTaskIndex >= updatedCycle.length ? 0 : currentTaskIndex
              set({
                taskCycle: updatedCycle,
                currentTaskIndex: nextIndex,
                currentTask: updatedCycle[nextIndex],
                currentTaskPosition: nextIndex + 1,
                currentTaskTotal: updatedCycle.length,
              })
            }
          }
          toast(t('store.project.taskSkipped'), 'info')
        } catch (error) {
          console.error('Skip task error:', error)
          const errorMessage =
            error instanceof Error
              ? error.message
              : t('store.project.skipFailed')
          toast(errorMessage, 'error')
          throw error
        }
      },

      // UI actions
      setSearchQuery: (query: string) => {
        set({ searchQuery: query, currentPage: 1 }) // Reset to page 1 on search
      },

      setCurrentPage: (page: number) => {
        set({ currentPage: page })
        get().fetchProjects(
          page,
          undefined,
          undefined,
          undefined,
          get().lastOnlyDeleted,
          get().searchQuery,
          get().lastIncludeLocked,
        )
      },

      setPageSize: (size: number) => {
        set({ pageSize: size, currentPage: 1 }) // Reset to page 1 on size change
        get().fetchProjects(
          1,
          size,
          undefined,
          undefined,
          get().lastOnlyDeleted,
          get().searchQuery,
          get().lastIncludeLocked,
        )
      },

      clearError: () => {
        set({ error: null })
      },

      resetAnnotationCompletion: () => {
        set({ allTasksCompleted: false })
      },
    }),
    {
      name: 'project-store',
    },
  ),
)
