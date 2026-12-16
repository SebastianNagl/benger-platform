/**
 * The schedule of every task of a project (flag task_schedules), under the
 * project's own access window in the settings card ("Zeitfenster für den
 * Zugriff"), so access times are managed in one place. Each task shows by
 * its title or "Aufgabe n" whether it follows the project or has its own
 * schedule, with the window and time limit that govern it; opening it edits
 * its own window and time limit in place (TaskScheduleForm). The inherited
 * values are taken from the project passed in, so a change of the project's
 * window shows here at once. Tasks load in pages in creation order; a task
 * named by the page anchor (#task-schedule-<id>, the link from the data and
 * task pages) is loaded, opened and scrolled to even when it is on a later
 * page.
 */

'use client'

import { TaskScheduleForm } from '@/components/projects/TaskScheduleForm'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Collapsible } from '@/components/shared/Collapsible'
import { LoadingSpinner } from '@/components/shared/LoadingSpinner'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { projectsAPI } from '@/lib/api/projects'
import { logger } from '@/lib/utils/logger'
import { taskDisplayLabel } from '@/lib/utils/taskLabel'
import type { Task } from '@/types/labelStudio'
import {
  TASK_SCHEDULE_ANCHOR_PREFIX,
  effectiveSchedule,
  formatTimeLimit,
  formatWindow,
  hasOwnSchedule,
  type TaskScheduleProjectDefaults,
} from '@/utils/taskSchedule'
import { useCallback, useEffect, useRef, useState } from 'react'

/** Tasks per page of the list. */
export const TASK_SCHEDULE_PAGE_SIZE = 50

interface TaskScheduleListProps {
  projectId: string
  /** The project's window and time limit, which tasks inherit. */
  project: TaskScheduleProjectDefaults
  /** A task to open and scroll to (from the page anchor). */
  focusTaskId?: string | null
}

export function TaskScheduleList({
  projectId,
  project,
  focusTaskId,
}: TaskScheduleListProps) {
  const { t, locale } = useI18n()
  const { addToast } = useToast()
  const [tasks, setTasks] = useState<Task[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(0)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)

  const loadPage = useCallback(
    async (next: number) => {
      setLoading(true)
      setFailed(false)
      try {
        const result = await projectsAPI.getTasksPage(projectId, {
          page: next,
          pageSize: TASK_SCHEDULE_PAGE_SIZE,
          // Explicit, so a project that shuffles its tasks for annotators
          // still lists them in their numbered order here.
          sortBy: 'created',
          sortOrder: 'asc',
        })
        let items = result.items
        // The linked task, when it is not on the first page: shown first.
        if (next === 1 && focusTaskId) {
          if (!items.some((task) => task.id === focusTaskId)) {
            try {
              const focused = await projectsAPI.getTask(focusTaskId)
              if (focused?.project_id === projectId) items = [focused, ...items]
            } catch (error) {
              // A link to a task deleted since: the list shows without it.
              logger.warn('Failed to load the linked task', error)
            }
          }
        }
        setTasks((prev) => {
          const base = next === 1 ? [] : prev
          const seen = new Set(base.map((task) => task.id))
          return [...base, ...items.filter((task) => !seen.has(task.id))]
        })
        setTotal(result.total)
        setPage(next)
      } catch (error) {
        logger.error('Failed to load the task schedules', error)
        setFailed(true)
      } finally {
        setLoading(false)
      }
    },
    [projectId, focusTaskId],
  )

  useEffect(() => {
    void loadPage(1)
  }, [loadPage])

  // Scroll to the linked task once it is shown.
  const scrolledTo = useRef<string | null>(null)
  useEffect(() => {
    if (!focusTaskId || scrolledTo.current === focusTaskId) return
    const element = document.getElementById(
      `${TASK_SCHEDULE_ANCHOR_PREFIX}${focusTaskId}`,
    )
    if (element) {
      scrolledTo.current = focusTaskId
      element.scrollIntoView?.({ block: 'center' })
    }
  }, [focusTaskId, tasks])

  const merge = (saved: Partial<Task> & { id: string }) =>
    setTasks((prev) =>
      prev.map((task) => (task.id === saved.id ? { ...task, ...saved } : task)),
    )

  const remaining = Math.max(0, total - tasks.length)

  return (
    <div className="space-y-3" data-testid="task-schedule-list">
      <div>
        <h3 className="text-sm font-medium text-zinc-900 dark:text-white">
          {t('project.settings.accessWindow.tasksTitle')}
        </h3>
        <p className="mt-0.5 text-xs text-zinc-500 dark:text-zinc-400">
          {t('project.settings.accessWindow.tasksHint')}
        </p>
      </div>

      {failed && (
        <Alert variant="error">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{t('project.settings.accessWindow.tasksLoadFailed')}</span>
            <Button variant="outline" onClick={() => void loadPage(page + 1)}>
              {t('common.retry')}
            </Button>
          </div>
        </Alert>
      )}

      {!failed && !loading && tasks.length === 0 && (
        <p className="text-sm text-zinc-500 dark:text-zinc-400">
          {t('project.settings.accessWindow.tasksEmpty')}
        </p>
      )}

      {tasks.length > 0 && (
        <ul className="space-y-3">
          {tasks.map((task) => {
            const own = hasOwnSchedule(task)
            const { start, end, limitSeconds } = effectiveSchedule(
              task,
              project,
            )
            const windowText =
              formatWindow(start, end, t, locale) ??
              t('tasks.schedule.noWindow')
            // "(wie im Projekt)" only where a task mixes its own and the
            // project's values; the badge already says it for the rest.
            const inherited = (mode: unknown) =>
              own && mode !== 'own'
                ? ` (${t('tasks.schedule.fromProject')})`
                : ''
            const summary = [
              `${t('tasks.schedule.windowTitle')}: ${windowText}${inherited(
                task.window_mode,
              )}`,
              `${t('tasks.schedule.limitTitle')}: ${formatTimeLimit(
                limitSeconds,
                t,
              )}${inherited(task.time_limit_mode)}`,
            ].join(' · ')
            return (
              <li
                key={task.id}
                id={`${TASK_SCHEDULE_ANCHOR_PREFIX}${task.id}`}
                className="scroll-mt-24"
              >
                <Collapsible
                  title={taskDisplayLabel(task, t)}
                  badge={
                    own
                      ? t('tasks.schedule.ownBadge')
                      : t('tasks.schedule.projectBadge')
                  }
                  description={summary}
                  defaultOpen={task.id === focusTaskId}
                  bodyClassName="pl-4"
                  data-testid={`task-schedule-item-${task.id}`}
                >
                  <TaskScheduleForm
                    projectId={projectId}
                    task={task}
                    project={project}
                    onSaved={(saved) => {
                      merge(saved)
                      addToast(t('tasks.schedule.saved'), 'success')
                    }}
                    onError={(error) => {
                      logger.error('Failed to save the task schedule', error)
                      addToast(t('tasks.schedule.saveFailed'), 'error')
                    }}
                  />
                </Collapsible>
              </li>
            )
          })}
        </ul>
      )}

      {loading ? (
        <div className="flex justify-center py-2">
          <LoadingSpinner size="small" />
        </div>
      ) : (
        !failed &&
        remaining > 0 && (
          <Button
            variant="outline"
            onClick={() => void loadPage(page + 1)}
            data-testid="task-schedule-load-more"
          >
            {t('project.settings.accessWindow.tasksLoadMore', {
              shown: tasks.length,
              total,
            })}
          </Button>
        )
      )}
    </div>
  )
}
