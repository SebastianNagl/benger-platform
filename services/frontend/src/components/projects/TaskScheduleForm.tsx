/**
 * The schedule of one task (flag task_schedules), edited in place in the
 * project settings' access window section (TaskScheduleList): its
 * Bearbeitungszeitraum (access window) and its Bearbeitungszeit (time
 * limit), each either taken from the project or the task's own. The two
 * switches are independent, so giving a task its own window keeps the
 * project's time limit and the other way round. An own window without times
 * is no window: the task is always open, even when the project has one.
 * Saved with its button through PATCH /projects/{id}/tasks/{taskId}; the
 * backend (shared/project_window.py) enforces it on every endpoint.
 */

'use client'

import {
  AccessWindowFields,
  isAccessWindowValid,
  type AccessWindowValue,
} from '@/components/projects/AccessWindowFields'
import { AccessWindowTimeWarning } from '@/components/projects/AccessWindowTimeWarning'
import { Button } from '@/components/shared/Button'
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
import type { Task, TaskSchedule } from '@/types/labelStudio'
import {
  TASK_TIME_LIMIT_MAX_MINUTES,
  formatTimeLimit,
  formatWindow,
  projectLimitSeconds,
  type TaskScheduleFields,
  type TaskScheduleProjectDefaults,
} from '@/utils/taskSchedule'
import { useState } from 'react'

type Mode = 'inherit' | 'own'

interface Draft {
  windowMode: Mode
  ownWindow: AccessWindowValue
  limitMode: Mode
  minutes: string
}

function draftOf(task: TaskScheduleFields): Draft {
  return {
    windowMode: task.window_mode === 'own' ? 'own' : 'inherit',
    ownWindow: {
      window_start_at: task.window_start_at ?? null,
      window_end_at: task.window_end_at ?? null,
    },
    limitMode: task.time_limit_mode === 'own' ? 'own' : 'inherit',
    minutes: task.time_limit_seconds
      ? String(Math.round(task.time_limit_seconds / 60))
      : '',
  }
}

const instant = (iso: string | null) => (iso ? new Date(iso).getTime() : null)

/** The schedule a draft saves; an inherited switch clears its own values. */
function scheduleOf(draft: Draft): TaskSchedule {
  const minutes = draft.minutes.trim() === '' ? null : Number(draft.minutes)
  const ownWindow = draft.windowMode === 'own'
  const ownLimit = draft.limitMode === 'own'
  return {
    window_mode: ownWindow ? 'own' : null,
    window_start_at: ownWindow ? draft.ownWindow.window_start_at : null,
    window_end_at: ownWindow ? draft.ownWindow.window_end_at : null,
    time_limit_mode: ownLimit ? 'own' : null,
    time_limit_seconds: ownLimit && minutes !== null ? minutes * 60 : null,
  }
}

function sameSchedule(a: TaskSchedule, b: TaskSchedule): boolean {
  return (
    a.window_mode === b.window_mode &&
    instant(a.window_start_at) === instant(b.window_start_at) &&
    instant(a.window_end_at) === instant(b.window_end_at) &&
    a.time_limit_mode === b.time_limit_mode &&
    (a.time_limit_seconds ?? null) === (b.time_limit_seconds ?? null)
  )
}

interface TaskScheduleFormProps {
  projectId: string
  task: TaskScheduleFields
  /** The project's own window and time limit, shown while inheriting. */
  project: TaskScheduleProjectDefaults
  /** Called with the saved task fields (stored and effective schedule). */
  onSaved: (saved: Partial<Task> & { id: string }) => void
  /** Called when saving failed (the edit stays for a retry). */
  onError?: (error: unknown) => void
}

export function TaskScheduleForm({
  projectId,
  task,
  project,
  onSaved,
  onError,
}: TaskScheduleFormProps) {
  const { t, locale } = useI18n()
  const [draft, setDraft] = useState<Draft>(() => draftOf(task))
  // AccessWindowFields keeps its switch in local state, so putting the
  // fields back to the stored window means mounting them afresh.
  const [fieldsKey, setFieldsKey] = useState(0)
  const [saving, setSaving] = useState(false)
  const update = (patch: Partial<Draft>) =>
    setDraft((prev) => ({ ...prev, ...patch }))

  // Unique per task, as the settings list shows several forms at once.
  const idPrefix = `task-schedule-${task.id}`
  const minutesValue =
    draft.minutes.trim() === '' ? null : Number(draft.minutes)
  const minutesValid =
    minutesValue === null ||
    (Number.isInteger(minutesValue) &&
      minutesValue > 0 &&
      minutesValue <= TASK_TIME_LIMIT_MAX_MINUTES)
  const windowValid =
    draft.windowMode === 'inherit' || isAccessWindowValid(draft.ownWindow)
  const valid = windowValid && (draft.limitMode === 'inherit' || minutesValid)
  const dirty = !sameSchedule(scheduleOf(draft), scheduleOf(draftOf(task)))

  const projectWindow =
    formatWindow(project.window_start_at, project.window_end_at, t, locale) ??
    t('tasks.schedule.noWindow')
  const projectLimit = formatTimeLimit(projectLimitSeconds(project), t)
  // The window and limit this draft would give the task, for the warning
  // when the window leaves too little room for the limit.
  const effectiveWindow =
    draft.windowMode === 'own'
      ? draft.ownWindow
      : {
          window_start_at: project.window_start_at ?? null,
          window_end_at: project.window_end_at ?? null,
        }
  const effectiveLimitSeconds =
    draft.limitMode === 'own'
      ? minutesValid && minutesValue !== null
        ? minutesValue * 60
        : null
      : projectLimitSeconds(project)

  const discard = () => {
    setDraft(draftOf(task))
    setFieldsKey((k) => k + 1)
  }

  const save = async () => {
    setSaving(true)
    try {
      const saved = await projectsAPI.updateTaskSchedule(
        projectId,
        task.id,
        scheduleOf(draft),
      )
      onSaved(saved)
    } catch (error) {
      onError?.(error)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-5" data-testid="task-schedule-form">
      <section className="space-y-2">
        <Label htmlFor={`${idPrefix}-window-mode`}>
          {t('tasks.schedule.windowTitle')}
        </Label>
        <Select
          value={draft.windowMode}
          onValueChange={(value) => update({ windowMode: value as Mode })}
        >
          <SelectTrigger
            id={`${idPrefix}-window-mode`}
            data-testid="task-schedule-window-mode"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="inherit">
              {t('tasks.schedule.inheritWindow')}
            </SelectItem>
            <SelectItem value="own">{t('tasks.schedule.ownWindow')}</SelectItem>
          </SelectContent>
        </Select>
        {draft.windowMode === 'inherit' ? (
          <p
            className="text-xs text-zinc-500 dark:text-zinc-400"
            data-testid="task-schedule-project-window"
          >
            {t('tasks.schedule.projectValue', { value: projectWindow })}
          </p>
        ) : (
          <AccessWindowFields
            key={fieldsKey}
            value={draft.ownWindow}
            onChange={(ownWindow) => update({ ownWindow })}
            title={t('tasks.schedule.ownWindowToggle')}
            hint={t('tasks.schedule.ownWindowHint')}
            idPrefix={`${idPrefix}-window`}
          />
        )}
      </section>

      <section className="space-y-2">
        <Label htmlFor={`${idPrefix}-limit-mode`}>
          {t('tasks.schedule.limitTitle')}
        </Label>
        <Select
          value={draft.limitMode}
          onValueChange={(value) => update({ limitMode: value as Mode })}
        >
          <SelectTrigger
            id={`${idPrefix}-limit-mode`}
            data-testid="task-schedule-limit-mode"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="inherit">
              {t('tasks.schedule.inheritLimit')}
            </SelectItem>
            <SelectItem value="own">{t('tasks.schedule.ownLimit')}</SelectItem>
          </SelectContent>
        </Select>
        {draft.limitMode === 'inherit' ? (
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
                id={`${idPrefix}-minutes`}
                type="number"
                inputMode="numeric"
                min={1}
                max={TASK_TIME_LIMIT_MAX_MINUTES}
                step={1}
                value={draft.minutes}
                onChange={(e) => update({ minutes: e.target.value })}
                aria-label={t('tasks.schedule.minutesLabel')}
                aria-describedby={`${idPrefix}-minutes-hint`}
                data-testid="task-schedule-minutes"
                className="w-32 text-sm"
              />
              <span className="text-sm text-zinc-600 dark:text-zinc-300">
                {t('tasks.schedule.minutesUnit')}
              </span>
            </div>
            <p
              id={`${idPrefix}-minutes-hint`}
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

      {/* With both inherited the project's window already warns above. */}
      {(draft.windowMode === 'own' || draft.limitMode === 'own') && (
        <AccessWindowTimeWarning
          windowStartAt={effectiveWindow.window_start_at}
          windowEndAt={effectiveWindow.window_end_at}
          timeLimitSeconds={effectiveLimitSeconds}
          strictTimer={!!project.strict_timer_enabled}
        />
      )}

      <div className="flex flex-wrap justify-end gap-2">
        <Button
          variant="outline"
          onClick={discard}
          disabled={saving || !dirty}
          data-testid="task-schedule-discard"
        >
          {t('tasks.schedule.discard')}
        </Button>
        <Button
          variant="primary"
          onClick={save}
          disabled={saving || !dirty || !valid}
          data-testid="task-schedule-save"
        >
          {t('tasks.schedule.save')}
        </Button>
      </div>
    </div>
  )
}
