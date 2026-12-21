/**
 * My Tasks page - Shows tasks assigned to the current user
 *
 * This page allows annotators to see and work on their assigned tasks
 * with priority sorting and status filtering
 */

'use client'

import { ProjectLockedCard } from '@/components/projects/ProjectLockedCard'
import { ProjectPageHeader } from '@/components/projects/ProjectPageHeader'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { FilterToolbar } from '@/components/shared/FilterToolbar'
import {
  LOCKED_ENTRY_CLASS,
  LockedBadge,
} from '@/components/shared/LockedBadge'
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
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { useRouteProject } from '@/hooks/useRouteProject'
import { projectsAPI } from '@/lib/api/projects'
import { useSlot } from '@/lib/extensions/slots'
import { dateFnsLocale } from '@/lib/i18n/locales'
import { Task, TaskAssignment } from '@/types/labelStudio'
import {
  CalendarIcon,
  ChartBarIcon,
  ChatBubbleLeftRightIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  ClockIcon,
  DocumentTextIcon,
  FlagIcon,
} from '@heroicons/react/24/outline'
import { formatDistanceToNow } from 'date-fns'
import { useParams, useRouter } from 'next/navigation'
import { useCallback, useEffect, useState } from 'react'

interface MyTask extends Task {
  assignment?: TaskAssignment
  has_feedback?: boolean
  has_evaluation?: boolean
  /** Result of the own submission (grade, pass, waiting for the grading),
   *  filled by the extended edition, null without a submission. Opaque here;
   *  the `MyTaskRowResult` slot renders it. */
  grade_summary?: Record<string, unknown> | null
  /** Not open to the user yet (its window has not started): the row shows
   *  when it opens and does not lead to the task. */
  locked?: boolean
  opens_at?: string | null
}

interface MyTasksResponse {
  tasks: MyTask[]
  total: number
  page: number
  page_size: number
  pages: number
}

export default function MyTasksPage() {
  const router = useRouter()
  const params = useParams()
  const projectId = params?.id as string
  const { user } = useAuth()
  const { addToast } = useToast()
  const { t, locale } = useI18n()
  // Only this URL's project, never the one the store still holds from
  // before (its title would show until the answer replaces it).
  const {
    project: currentProject,
    notFound,
    locked,
  } = useRouteProject(projectId)

  // State
  const [tasks, setTasks] = useState<MyTask[]>([])
  const [loading, setLoading] = useState(true)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [page, setPage] = useState(1)
  const [totalPages, setTotalPages] = useState(1)
  const [totalTasks, setTotalTasks] = useState(0)
  // The submission+scores modal is contributed by the extended package. When
  // absent (community edition) the row falls back to navigation.
  const ReviewModal = useSlot('MyTaskEvaluationModal')
  // Extended solver surfaces in each row: the result of the own submission
  // and per-row actions (e.g. print sheet).
  const MyTaskRowResult = useSlot('MyTaskRowResult')
  const MyTaskRowActions = useSlot('MyTaskRowActions')
  const [reviewTaskId, setReviewTaskId] = useState<string | null>(null)

  // Debounce search so per-keystroke typing doesn't burst /my-tasks.
  const debouncedSearch = useDebouncedValue(searchQuery, 300)

  // Reset to first page when filters change
  useEffect(() => {
    setPage(1)
  }, [statusFilter, debouncedSearch])

  // Search is applied server-side via `?search=` now — the page renders
  // exactly what the API returned without a second client-side filter pass.
  const filteredTasks = tasks

  const loadMyTasks = useCallback(async () => {
    try {
      setLoading(true)
      const data = (await projectsAPI.getMyTasks(projectId, {
        page,
        pageSize: 20,
        status: statusFilter !== 'all' ? statusFilter : undefined,
        search: debouncedSearch || undefined,
      })) as MyTasksResponse
      setTasks(data.tasks)
      setTotalPages(data.pages)
      setTotalTasks(data.total)
    } catch (error) {
      console.error('Error loading tasks:', error)
      addToast(t('tasks.myTasks.loadFailed'), 'error')
    } finally {
      setLoading(false)
    }
  }, [projectId, statusFilter, page, addToast, debouncedSearch, t])

  // Load assigned tasks once the project is loaded: a project that has not
  // opened yet (or is refused) shows its card, and its refused task list
  // must not add a "could not load" toast on top.
  const projectLoaded = currentProject !== null
  useEffect(() => {
    if (projectLoaded) loadMyTasks()
  }, [loadMyTasks, projectLoaded])

  const startAnnotating = (task: MyTask) => {
    // A task the user has already worked (a submission with or without a
    // grading yet, feedback or any evaluation) opens the read-only
    // submission+scores modal when the extended slot is mounted.
    const canReview =
      task.has_feedback || task.has_evaluation || task.grade_summary != null
    if (canReview && ReviewModal) {
      setReviewTaskId(task.id)
      return
    }
    // Legacy fallback when the modal slot isn't available: Korrektur feedback
    // still has its own read-only page.
    if (task.has_feedback) {
      router.push(`/projects/${projectId}/my-korrektur/${task.id}`)
      return
    }
    // Save task ID so the labeling interface loads this specific task. The
    // key is account-bound, matching TASK_ID_KEY in LabelingInterface.
    if (typeof window !== 'undefined') {
      localStorage.setItem(
        `benger_task_id_${projectId}_${user?.id ?? 'anon'}`,
        task.id,
      )
    }
    router.push(`/projects/${projectId}/label`)
  }

  const getStatusBadge = (status: string) => {
    switch (status) {
      case 'assigned':
        return <Badge variant="default">{t('tasks.myTasks.assigned')}</Badge>
      case 'in_progress':
        return (
          <Badge variant="secondary">{t('tasks.myTasks.inProgress')}</Badge>
        )
      case 'completed':
        return <Badge variant="default">{t('tasks.myTasks.completed')}</Badge>
      case 'skipped':
        return <Badge variant="secondary">{t('tasks.myTasks.skipped')}</Badge>
      default:
        return <Badge>{status}</Badge>
    }
  }

  const getPriorityIcon = (priority: number) => {
    if (priority >= 3) {
      return <FlagIcon className="h-4 w-4 text-red-500" />
    } else if (priority >= 2) {
      return <FlagIcon className="h-4 w-4 text-orange-500" />
    } else if (priority >= 1) {
      return <FlagIcon className="h-4 w-4 text-amber-500" />
    }
    return null
  }

  if (locked) {
    return <ProjectLockedCard opensAt={locked.opensAt} />
  }

  if (notFound) {
    return (
      <div className="flex min-h-[50vh] items-center justify-center px-4">
        <p className="text-zinc-600 dark:text-zinc-400">
          {t('project.notFound')}
        </p>
      </div>
    )
  }

  if (!currentProject) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <div className="mx-auto mb-4 h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
          <p className="text-sm text-zinc-500">{t('common.loadingProject')}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="container mx-auto max-w-7xl px-4 py-8">
      <ProjectPageHeader
        projectId={projectId}
        breadcrumbs={[
          {
            label: t('navigation.myTasks'),
            href: `/projects/${projectId}/my-tasks`,
          },
        ]}
        title={t('tasks.myTasks.title')}
        description={`${t('tasks.myTasks.description')} ${currentProject.title}`}
      />

      {/* Filters and Stats */}
      <div className="mb-6">
        <FilterToolbar
          searchValue={searchQuery}
          onSearchChange={setSearchQuery}
          searchPlaceholder={t('tasks.myTasks.searchPlaceholder')}
          searchLabel={t('common.filters.search')}
          filtersLabel={t('common.filters.filters')}
          hasActiveFilters={statusFilter !== 'all' || searchQuery.trim() !== ''}
          onClearFilters={() => {
            setStatusFilter('all')
            setSearchQuery('')
          }}
          clearLabel={t('common.filters.clearAll')}
          rightExtras={
            <>
              <span className="text-sm text-zinc-500">
                {totalTasks} {t('tasks.myTasks.tasksAssigned')}
              </span>
              <Button
                onClick={() => router.push(`/projects/${projectId}/annotate`)}
                className="bg-emerald-600 hover:bg-emerald-700"
              >
                {t('tasks.myTasks.startAnnotating')}
              </Button>
            </>
          }
        >
          <FilterToolbar.Field label={t('tasks.myTasks.allTasks')}>
            <Select value={statusFilter} onValueChange={setStatusFilter}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">
                  {t('tasks.myTasks.allTasks')}
                </SelectItem>
                <SelectItem value="assigned">
                  {t('tasks.myTasks.assigned')}
                </SelectItem>
                <SelectItem value="in_progress">
                  {t('tasks.myTasks.inProgress')}
                </SelectItem>
                <SelectItem value="completed">
                  {t('tasks.myTasks.completed')}
                </SelectItem>
                <SelectItem value="skipped">
                  {t('tasks.myTasks.skipped')}
                </SelectItem>
              </SelectContent>
            </Select>
          </FilterToolbar.Field>
        </FilterToolbar>
      </div>

      {/* Tasks List */}
      {loading ? (
        <div className="flex items-center justify-center py-12">
          <div className="text-center">
            <div className="mx-auto mb-4 h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
            <p className="text-sm text-zinc-500">
              {t('tasks.myTasks.loadingTasks')}
            </p>
          </div>
        </div>
      ) : filteredTasks.length === 0 ? (
        <Card className="p-12 text-center" data-testid="my-tasks-empty">
          <DocumentTextIcon className="mx-auto mb-4 h-12 w-12 text-zinc-400" />
          <h3 className="mb-2 text-lg font-semibold text-zinc-900 dark:text-white">
            {t('tasks.myTasks.noTasks')}
          </h3>
          <p className="text-zinc-600 dark:text-zinc-400">
            {statusFilter === 'all' && !searchQuery
              ? t('tasks.myTasks.noTasks')
              : t('tasks.myTasks.noTasksWithStatus', { status: statusFilter })}
          </p>
        </Card>
      ) : (
        <div className="space-y-4" data-testid="my-tasks-list">
          {filteredTasks.map((task) => (
            <Card
              key={task.id}
              data-testid="my-task-item"
              className={
                task.locked
                  ? `p-6 ${LOCKED_ENTRY_CLASS}`
                  : 'cursor-pointer p-6 transition-shadow hover:shadow-lg'
              }
              onClick={task.locked ? undefined : () => startAnnotating(task)}
              aria-disabled={task.locked || undefined}
            >
              <div className="flex items-start justify-between">
                <div className="flex-1">
                  <div className="mb-2 flex items-center gap-3">
                    <span className="text-sm font-medium text-zinc-500">
                      {t('tasks.myTasks.taskPrefix')} #
                      {task.inner_id || task.id}
                    </span>
                    {task.locked && (
                      <LockedBadge
                        opensAt={task.opens_at}
                        data-testid={`my-task-locked-${task.id}`}
                      />
                    )}
                    {task.assignment &&
                      getPriorityIcon(task.assignment.priority)}
                    {task.assignment && getStatusBadge(task.assignment.status)}
                    {task.is_labeled && (
                      <Badge variant="default">
                        <CheckCircleIcon className="mr-1 h-3 w-3" />
                        {t('tasks.myTasks.labeled')}
                      </Badge>
                    )}
                    {task.has_feedback && (
                      <Badge className="bg-zinc-100 text-zinc-800 dark:bg-zinc-800 dark:text-zinc-300">
                        <ChatBubbleLeftRightIcon className="mr-1 h-3 w-3" />
                        {t('tasks.myTasks.feedbackAvailable')}
                      </Badge>
                    )}
                    {task.has_evaluation && (
                      <Badge className="bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-300">
                        <ChartBarIcon className="mr-1 h-3 w-3" />
                        {t('tasks.myTasks.evaluationAvailable')}
                      </Badge>
                    )}
                  </div>

                  {task.assignment && (
                    <div className="flex items-center gap-4 text-sm text-zinc-500">
                      <div className="flex items-center gap-1">
                        <ClockIcon className="h-4 w-4" />
                        {t('tasks.myTasks.assigned')}{' '}
                        {formatDistanceToNow(
                          new Date(task.assignment.assigned_at),
                          { addSuffix: true, locale: dateFnsLocale(locale) },
                        )}
                      </div>

                      {task.assignment.due_date && (
                        <div className="flex items-center gap-1">
                          <CalendarIcon className="h-4 w-4" />
                          {t('tasks.myTasks.due')}{' '}
                          {formatDistanceToNow(
                            new Date(task.assignment.due_date),
                            { addSuffix: true, locale: dateFnsLocale(locale) },
                          )}
                        </div>
                      )}

                      {task.assignment.notes && (
                        <div className="flex items-center gap-1">
                          <DocumentTextIcon className="h-4 w-4" />
                          {task.assignment.notes}
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {/* A locked row has no result, actions or way into the task. */}
                {!task.locked && (
                  <div className="ml-4 flex items-center gap-3">
                    {MyTaskRowResult && task.grade_summary != null && (
                      <span data-testid={`my-task-row-result-${task.id}`}>
                        <MyTaskRowResult projectId={projectId} task={task} />
                      </span>
                    )}
                    {MyTaskRowActions && (
                      <span
                        data-testid={`my-task-row-actions-${task.id}`}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <MyTaskRowActions projectId={projectId} task={task} />
                      </span>
                    )}
                    <ChevronRightIcon className="h-5 w-5 text-zinc-400" />
                  </div>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="mt-8 flex items-center justify-center gap-2">
          <Button
            variant="outline"
            onClick={() => setPage((p) => Math.max(1, p - 1))}
            disabled={page === 1}
          >
            {t('common.previous')}
          </Button>

          <span className="px-4 text-sm text-zinc-600">
            {t('common.pageOf', { page, totalPages })}
          </span>

          <Button
            variant="outline"
            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            disabled={page === totalPages}
          >
            {t('common.next')}
          </Button>
        </div>
      )}

      {/* Read-only submission + scores modal (extended slot). Refreshes the
          list on close so any newly-arrived evaluation badge appears. */}
      {ReviewModal && reviewTaskId && (
        <ReviewModal
          projectId={projectId}
          taskId={reviewTaskId}
          onClose={() => {
            setReviewTaskId(null)
            loadMyTasks()
          }}
        />
      )}
    </div>
  )
}
