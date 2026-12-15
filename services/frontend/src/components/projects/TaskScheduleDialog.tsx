/**
 * The schedule of one task (flag task_schedules): its Bearbeitungszeitraum
 * (access window) and its Bearbeitungszeit (time limit), each either taken
 * from the project or the task's own. The two switches are independent, so
 * giving a task its own window keeps the project's time limit and the other
 * way round. An own window without times is no window: the task is always
 * open, even when the project has one. Saved through
 * PATCH /projects/{id}/tasks/{taskId}; the backend
 * (shared/project_window.py) enforces it on every endpoint.
 */

'use client'

import {
  AccessWindowFields,
  isAccessWindowValid,
  type AccessWindowValue,
} from '@/components/projects/AccessWindowFields'
import { Button } from '@/components/shared/Button'
import { Dialog } from '@/components/shared/Dialog'
import { Input } from '@/components/shared/Input'
import { Label } from '@/components/shared/Label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import { projectsAPI } from '@/lib/api/projects'
import { intlTag } from '@/lib/i18n/locales'
import type { Task, TaskSchedule } from '@/types/labelStudio'
import { useState } from 'react'

/** Longest own time limit, as the API accepts it: seven days. */
export const TASK_TIME_LIMIT_MAX_MINUTES = 7 * 24 * 60

type Mode = 'inherit' | 'own'

/** The project values a task inherits. */
export interface TaskScheduleProjectDefaults {
  window_start_at?: string | null
  window_end_at?: string | null
  annotation_time_limit_enabled?: boolean
  annotation_time_limit_seconds?: number | null
}

/** "20.12.2026, 08:00 bis 10:00"-style text of a window, or null without one. */
export function formatWindow(
  start: string | null | undefined,
  end: string | null | undefined,
  t: (key: string, vars?: Record<string, unknown>) => string,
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
  t: (key: string, vars?: Record<string, unknown>) => string,
): string {
  if (!seconds) return t('tasks.schedule.noTimeLimit')
  return t('tasks.schedule.minutes', { count: Math.round(seconds / 60) })
}

/** The project's own time limit in seconds, as the backend applies it. */
function projectLimitSeconds(project: TaskScheduleProjectDefaults) {
  if (!project.annotation_time_limit_enabled) return null
  // The backend's fallback for a limit switched on without a number
  // (project_window.FALLBACK_TIME_LIMIT_SECONDS).
  return project.annotation_time_limit_seconds || 300
}

interface TaskScheduleDialogProps {
  open: boolean
  onClose: () => void
  projectId: string
  task: Pick<
    Task,
    | 'id'
    | 'window_mode'
    | 'window_start_at'
    | 'window_end_at'
    | 'time_limit_mode'
    | 'time_limit_seconds'
  >
  /** The project's own window and time limit, shown while inheriting. */
  project: TaskScheduleProjectDefaults
  /** Called with the saved task fields (stored and effective schedule). */
  onSaved: (saved: Partial<Task> & { id: string }) => void
  /** Called when saving failed (the dialog stays open). */
  onError?: (error: unknown) => void
}

export function TaskScheduleDialog({
  open,
  onClose,
  projectId,
  task,
  project,
  onSaved,
  onError,
}: TaskScheduleDialogProps) {
  const { t, locale } = useI18n()
  const [windowMode, setWindowMode] = useState<Mode>(
    task.window_mode === 'own' ? 'own' : 'inherit',
  )
  const [ownWindow, setOwnWindow] = useState<AccessWindowValue>({
    window_start_at: task.window_start_at ?? null,
    window_end_at: task.window_end_at ?? null,
  })
  const [limitMode, setLimitMode] = useState<Mode>(
    task.time_limit_mode === 'own' ? 'own' : 'inherit',
  )
  const [minutes, setMinutes] = useState(
    task.time_limit_seconds
      ? String(Math.round(task.time_limit_seconds / 60))
      : '',
  )
  const [saving, setSaving] = useState(false)

  const minutesValue = minutes.trim() === '' ? null : Number(minutes)
  const minutesValid =
    minutesValue === null ||
    (Number.isInteger(minutesValue) &&
      minutesValue > 0 &&
      minutesValue <= TASK_TIME_LIMIT_MAX_MINUTES)
  const windowValid = windowMode === 'inherit' || isAccessWindowValid(ownWindow)
  const canSave =
    !saving && windowValid && (limitMode === 'inherit' || minutesValid)

  const projectWindow =
    formatWindow(project.window_start_at, project.window_end_at, t, locale) ??
    t('tasks.schedule.noWindow')
  const projectLimit = formatTimeLimit(projectLimitSeconds(project), t)

  const save = async () => {
    const schedule: TaskSchedule = {
      window_mode: windowMode === 'own' ? 'own' : null,
      window_start_at: windowMode === 'own' ? ownWindow.window_start_at : null,
      window_end_at: windowMode === 'own' ? ownWindow.window_end_at : null,
      time_limit_mode: limitMode === 'own' ? 'own' : null,
      time_limit_seconds:
        limitMode === 'own' && minutesValue !== null ? minutesValue * 60 : null,
    }
    setSaving(true)
    try {
      const saved = await projectsAPI.updateTaskSchedule(
        projectId,
        task.id,
        schedule,
      )
      onSaved(saved)
      onClose()
    } catch (error) {
      onError?.(error)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => !next && onClose()}
      title={t('tasks.schedule.title')}
      className="max-w-lg"
    >
      <div className="space-y-6" data-testid="task-schedule-dialog">
        <p className="text-sm text-zinc-500 dark:text-zinc-400">
          {t('tasks.schedule.description')}
        </p>

        <section className="space-y-2">
          <Label htmlFor="task-schedule-window-mode">
            {t('tasks.schedule.windowTitle')}
          </Label>
          <Select
            value={windowMode}
            onValueChange={(value) => setWindowMode(value as Mode)}
          >
            <SelectTrigger
              id="task-schedule-window-mode"
              data-testid="task-schedule-window-mode"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="inherit">
                {t('tasks.schedule.inheritWindow')}
              </SelectItem>
              <SelectItem value="own">
                {t('tasks.schedule.ownWindow')}
              </SelectItem>
            </SelectContent>
          </Select>
          {windowMode === 'inherit' ? (
            <p
              className="text-xs text-zinc-500 dark:text-zinc-400"
              data-testid="task-schedule-project-window"
            >
              {t('tasks.schedule.projectValue', { value: projectWindow })}
            </p>
          ) : (
            <AccessWindowFields
              value={ownWindow}
              onChange={setOwnWindow}
              title={t('tasks.schedule.ownWindowToggle')}
              hint={t('tasks.schedule.ownWindowHint')}
              idPrefix="task-schedule-window"
            />
          )}
        </section>

        <section className="space-y-2">
          <Label htmlFor="task-schedule-limit-mode">
            {t('tasks.schedule.limitTitle')}
          </Label>
          <Select
            value={limitMode}
            onValueChange={(value) => setLimitMode(value as Mode)}
          >
            <SelectTrigger
              id="task-schedule-limit-mode"
              data-testid="task-schedule-limit-mode"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="inherit">
                {t('tasks.schedule.inheritLimit')}
              </SelectItem>
              <SelectItem value="own">
                {t('tasks.schedule.ownLimit')}
              </SelectItem>
            </SelectContent>
          </Select>
          {limitMode === 'inherit' ? (
            <p
              className="text-xs text-zinc-500 dark:text-zinc-400"
              data-testid="task-schedule-project-limit"
            >
              {t('tasks.schedule.projectValue', { value: projectLimit })}
            </p>
          ) : (
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Input
                  id="task-schedule-minutes"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={TASK_TIME_LIMIT_MAX_MINUTES}
                  step={1}
                  value={minutes}
                  onChange={(e) => setMinutes(e.target.value)}
                  aria-label={t('tasks.schedule.minutesLabel')}
                  aria-describedby="task-schedule-minutes-hint"
                  data-testid="task-schedule-minutes"
                  className="w-32 text-sm"
                />
                <span className="text-sm text-zinc-600 dark:text-zinc-300">
                  {t('tasks.schedule.minutesUnit')}
                </span>
              </div>
              <p
                id="task-schedule-minutes-hint"
                className="text-xs text-zinc-500 dark:text-zinc-400"
              >
                {t('tasks.schedule.ownLimitHint')}
              </p>
              {!minutesValid && (
                <p className="text-xs text-red-500" role="alert">
                  {t('tasks.schedule.minutesInvalid', {
                    max: TASK_TIME_LIMIT_MAX_MINUTES,
                  })}
                </p>
              )}
            </div>
          )}
        </section>

        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose} disabled={saving}>
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            onClick={save}
            disabled={!canSave}
            data-testid="task-schedule-save"
          >
            {t('tasks.schedule.save')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
