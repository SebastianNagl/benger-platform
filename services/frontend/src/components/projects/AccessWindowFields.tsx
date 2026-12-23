/**
 * The fields of a project's timed access window: a switch that sets or
 * clears the window, and the opening and closing time. Only the switch turns
 * the window off; emptying the time fields keeps them shown. Controlled; the
 * creation wizard (StepSettings) and the project page's settings card
 * (ProjectAccessWindowSection) render the same fields and each saves them
 * its own way. The backend (shared/project_window.py) enforces the window.
 */

'use client'

import { AccessWindowTimeWarning } from '@/components/projects/AccessWindowTimeWarning'
import { Input } from '@/components/shared/Input'
import { Label } from '@/components/shared/Label'
import { useI18n } from '@/contexts/I18nContext'
import { isoToLocalInput, localInputToIso } from '@/utils/projectWindow'
import { useRef, useState, type KeyboardEvent } from 'react'

export interface AccessWindowValue {
  window_start_at: string | null
  window_end_at: string | null
}

/** False when both bounds are set and the window closes before it opens. */
export function isAccessWindowValid(value: AccessWindowValue): boolean {
  if (!value.window_start_at || !value.window_end_at) return true
  return new Date(value.window_end_at) > new Date(value.window_start_at)
}

/** The window the switch proposes: now (to the minute) for two hours. */
function proposedWindow(): AccessWindowValue {
  const start = new Date()
  start.setSeconds(0, 0)
  const end = new Date(start.getTime() + 2 * 3600 * 1000)
  return {
    window_start_at: start.toISOString(),
    window_end_at: end.toISOString(),
  }
}

interface AccessWindowFieldsProps {
  value: AccessWindowValue
  onChange: (value: AccessWindowValue) => void
  /**
   * Called with the value the user finished: on leaving or pressing Enter in
   * a time field while at least one time is set (a single time is an
   * open-ended window), and on switching the window on or off. Unlike
   * onChange it never fires for a time that is still being typed (also not
   * while either field is only partly filled), and only the switch commits
   * an empty window.
   */
  onCommit?: (value: AccessWindowValue) => void
  disabled?: boolean
  /** Show the title above the hint; off where a section header names it. */
  showTitle?: boolean
  /** The switch's name; the project window's title by default. */
  title?: string
  /** The hint under the title; the project window's hint by default. */
  hint?: string
  /**
   * Prefix of the element ids, so two instances on one page (the project
   * settings and a task's schedule) keep unique ids.
   */
  idPrefix?: string
  /**
   * The time limit students get inside this window (null: none). Passed, it
   * warns when the window leaves too little room for it
   * (AccessWindowTimeWarning); a host that warns itself leaves it out.
   */
  timeLimitSeconds?: number | null
  /** Whether that limit is a strict timer (no pauses, handed in at 0:00). */
  strictTimer?: boolean
}

export function AccessWindowFields({
  value,
  onChange,
  onCommit,
  disabled = false,
  showTitle = true,
  title,
  hint,
  idPrefix = 'access-window',
  timeLimitSeconds,
  strictTimer = false,
}: AccessWindowFieldsProps) {
  const { t } = useI18n()
  const switchName = title ?? t('project.settings.accessWindow.title')
  const hasBounds = !!(value.window_start_at || value.window_end_at)
  const [enabled, setEnabled] = useState(hasBounds)
  if (hasBounds && !enabled) setEnabled(true)
  const toggle = (on: boolean, next: AccessWindowValue) => {
    setEnabled(on)
    onChange(next)
    onCommit?.(next)
  }
  const opensRef = useRef<HTMLInputElement>(null)
  const closesRef = useRef<HTMLInputElement>(null)
  const commitTimes = () => {
    const partlyTyped = [opensRef, closesRef].some(
      (ref) => ref.current?.validity.badInput,
    )
    if (partlyTyped) return
    if (value.window_start_at || value.window_end_at) onCommit?.(value)
  }
  const commitOnEnter = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') commitTimes()
  }

  return (
    <div className="space-y-3" data-testid="access-window-fields">
      <div className="flex items-center justify-between gap-4">
        <div>
          {showTitle && (
            <Label htmlFor={`${idPrefix}-toggle`}>{switchName}</Label>
          )}
          <p
            id={`${idPrefix}-hint`}
            className="mt-0.5 text-xs text-zinc-500 dark:text-zinc-400"
          >
            {hint ?? t('project.settings.accessWindow.hint')}
          </p>
        </div>
        <input
          type="checkbox"
          id={`${idPrefix}-toggle`}
          // Without the visible title the checkbox still needs its name.
          aria-label={showTitle ? undefined : switchName}
          aria-describedby={`${idPrefix}-hint`}
          data-testid="access-window-toggle"
          checked={enabled}
          onChange={(e) => {
            if (!e.target.checked) {
              toggle(false, { window_start_at: null, window_end_at: null })
            } else {
              toggle(true, proposedWindow())
            }
          }}
          disabled={disabled}
          className="h-4 w-4 shrink-0 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600"
        />
      </div>

      {enabled && (
        <div className="mt-3 ml-1 space-y-2 border-l border-zinc-200 pl-4 dark:border-zinc-700">
          {/* Label beside the field from sm up; on a phone above it, as the
              date and time field is too wide to share the row. */}
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
            <Label
              htmlFor={`${idPrefix}-opens`}
              className="shrink-0 text-sm sm:w-16"
            >
              {t('project.settings.accessWindow.opens')}
            </Label>
            <Input
              id={`${idPrefix}-opens`}
              ref={opensRef}
              type="datetime-local"
              value={isoToLocalInput(value.window_start_at)}
              onChange={(e) =>
                onChange({
                  ...value,
                  window_start_at: localInputToIso(e.target.value),
                })
              }
              onBlur={commitTimes}
              onKeyDown={commitOnEnter}
              disabled={disabled}
              className="min-w-0 text-sm"
            />
          </div>
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
            <Label
              htmlFor={`${idPrefix}-closes`}
              className="shrink-0 text-sm sm:w-16"
            >
              {t('project.settings.accessWindow.closes')}
            </Label>
            <Input
              id={`${idPrefix}-closes`}
              ref={closesRef}
              type="datetime-local"
              value={isoToLocalInput(value.window_end_at)}
              onChange={(e) =>
                onChange({
                  ...value,
                  window_end_at: localInputToIso(e.target.value),
                })
              }
              onBlur={commitTimes}
              onKeyDown={commitOnEnter}
              disabled={disabled}
              className="min-w-0 text-sm"
            />
          </div>
          {!isAccessWindowValid(value) && (
            <p className="text-xs text-red-500" role="alert">
              {t('project.settings.accessWindow.invalid')}
            </p>
          )}
          {timeLimitSeconds !== undefined && (
            <AccessWindowTimeWarning
              windowStartAt={value.window_start_at}
              windowEndAt={value.window_end_at}
              timeLimitSeconds={timeLimitSeconds}
              strictTimer={strictTimer}
            />
          )}
        </div>
      )}
    </div>
  )
}
