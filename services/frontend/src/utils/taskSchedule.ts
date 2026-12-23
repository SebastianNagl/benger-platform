/**
 * Text and values of a task's schedule (flag task_schedules): its
 * Bearbeitungszeitraum (access window) and Bearbeitungszeit (time limit),
 * each either the project's or the task's own. Mirrors
 * services/shared/project_window.py, which enforces them.
 */

import { intlTag } from '@/lib/i18n/locales'
import type { Task } from '@/types/labelStudio'

type Translate = (key: string, vars?: Record<string, unknown>) => string

/** Longest own time limit, as the API accepts it: seven days. */
export const TASK_TIME_LIMIT_MAX_MINUTES = 7 * 24 * 60

/** The backend's limit for one switched on without a number
 *  (project_window.FALLBACK_TIME_LIMIT_SECONDS). */
const FALLBACK_TIME_LIMIT_SECONDS = 300

/** The project values a task inherits. */
export interface TaskScheduleProjectDefaults {
  window_start_at?: string | null
  window_end_at?: string | null
  annotation_time_limit_enabled?: boolean
  annotation_time_limit_seconds?: number | null
  /** The project's strict timer, which every task's limit follows. */
  strict_timer_enabled?: boolean
}

/** The task's stored schedule. */
export type TaskScheduleFields = Pick<
  Task,
  | 'id'
  | 'window_mode'
  | 'window_start_at'
  | 'window_end_at'
  | 'time_limit_mode'
  | 'time_limit_seconds'
>

/** "20.12.2026, 08:00 bis 10:00"-style text of a window, or null without one. */
export function formatWindow(
  start: string | null | undefined,
  end: string | null | undefined,
  t: Translate,
  locale: string,
): string | null {
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(intlTag(locale), {
      dateStyle: 'medium',
      timeStyle: 'short',
    })
  if (start && end)
    return t('tasks.schedule.windowRange', { start: fmt(start), end: fmt(end) })
  if (start) return t('tasks.schedule.windowFrom', { start: fmt(start) })
  if (end) return t('tasks.schedule.windowUntil', { end: fmt(end) })
  return null
}

/** "90 Minuten", or the no-limit text. */
export function formatTimeLimit(
  seconds: number | null | undefined,
  t: Translate,
): string {
  if (!seconds) return t('tasks.schedule.noTimeLimit')
  return t('tasks.schedule.minutes', { count: Math.round(seconds / 60) })
}

/** The project's own time limit in seconds, as the backend applies it. */
export function projectLimitSeconds(
  project: TaskScheduleProjectDefaults,
): number | null {
  if (!project.annotation_time_limit_enabled) return null
  return project.annotation_time_limit_seconds || FALLBACK_TIME_LIMIT_SECONDS
}

/**
 * The window and time limit that govern a task, from its stored schedule
 * and the project's current values (so a project change shows at once,
 * without refetching the tasks).
 */
export function effectiveSchedule(
  task: Omit<TaskScheduleFields, 'id'>,
  project: TaskScheduleProjectDefaults,
): {
  start: string | null
  end: string | null
  limitSeconds: number | null
} {
  const ownWindow = task.window_mode === 'own'
  return {
    start: (ownWindow ? task.window_start_at : project.window_start_at) ?? null,
    end: (ownWindow ? task.window_end_at : project.window_end_at) ?? null,
    limitSeconds:
      task.time_limit_mode === 'own'
        ? task.time_limit_seconds || null
        : projectLimitSeconds(project),
  }
}

/** True when the task has its own window or its own time limit. */
export function hasOwnSchedule(
  task: Pick<Task, 'window_mode' | 'time_limit_mode'>,
): boolean {
  return task.window_mode === 'own' || task.time_limit_mode === 'own'
}

/**
 * The project page anchor of the task schedules ("#task-schedule-<id>"
 * opens that task there; "#access-window" the section).
 */
export const ACCESS_WINDOW_ANCHOR = 'access-window'
export const TASK_SCHEDULE_ANCHOR_PREFIX = 'task-schedule-'

/** Where a task's schedule is edited: the project settings. */
export function taskScheduleSettingsHref(
  projectId: string,
  taskId?: string,
): string {
  return `/projects/${projectId}#${
    taskId ? `${TASK_SCHEDULE_ANCHOR_PREFIX}${taskId}` : ACCESS_WINDOW_ANCHOR
  }`
}
