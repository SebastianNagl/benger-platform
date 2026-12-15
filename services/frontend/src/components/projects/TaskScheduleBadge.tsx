/**
 * The window state that governs a task now (its own window or the
 * project's), as a Badge: "Offen", "Öffnet 20.12.2026", "Beendet" or
 * "Immer offen". The title attribute spells out the window and the time
 * limit, and whether they are the task's own or the project's. Reads the
 * effective values every task payload carries
 * (project_window.task_schedule_payload).
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { useI18n } from '@/contexts/I18nContext'
import { intlTag } from '@/lib/i18n/locales'
import type { Task } from '@/types/labelStudio'
import { computeWindowState } from '@/utils/projectWindow'
import { ClockIcon } from '@heroicons/react/24/outline'
import { formatTimeLimit, formatWindow } from './TaskScheduleDialog'

type ScheduleFields = Pick<
  Task,
  | 'window_mode'
  | 'time_limit_mode'
  | 'effective_window_start_at'
  | 'effective_window_end_at'
  | 'effective_time_limit_seconds'
>

interface TaskScheduleBadgeProps {
  task: ScheduleFields
  /** Opens the schedule (editors); without it the badge is read-only. */
  onClick?: () => void
  'data-testid'?: string
}

export function TaskScheduleBadge({
  task,
  onClick,
  'data-testid': testId,
}: TaskScheduleBadgeProps) {
  const { t, locale } = useI18n()
  const start = task.effective_window_start_at ?? null
  const end = task.effective_window_end_at ?? null
  // Recomputed here so the badge does not go stale while the page stays open.
  const state = computeWindowState(start, end)
  const label =
    state === 'upcoming'
      ? t('tasks.schedule.stateUpcoming', {
          // The date only, as the project list shows it; the title spells
          // out the time.
          date: start
            ? new Date(start).toLocaleDateString(intlTag(locale))
            : '',
        })
      : state === 'closed'
        ? t('tasks.schedule.stateClosed')
        : state === 'open'
          ? t('tasks.schedule.stateOpen')
          : t('tasks.schedule.stateNone')
  const variant =
    state === 'upcoming'
      ? 'warning'
      : state === 'open'
        ? 'default'
        : 'secondary'
  const own = task.window_mode === 'own' || task.time_limit_mode === 'own'
  const details = [
    `${t('tasks.schedule.windowTitle')}: ${
      formatWindow(start, end, t, locale) ?? t('tasks.schedule.noWindow')
    }${task.window_mode === 'own' ? '' : ` (${t('tasks.schedule.fromProject')})`}`,
    `${t('tasks.schedule.limitTitle')}: ${formatTimeLimit(
      task.effective_time_limit_seconds,
      t,
    )}${task.time_limit_mode === 'own' ? '' : ` (${t('tasks.schedule.fromProject')})`}`,
  ].join('\n')

  return (
    <span title={details} className="inline-flex flex-col items-start gap-0.5">
      <Badge
        variant={variant}
        onClick={onClick}
        aria-label={
          onClick ? `${t('tasks.schedule.action')}: ${label}` : undefined
        }
        data-testid={testId}
        className="whitespace-nowrap"
      >
        <ClockIcon className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
        {label}
        {own && (
          <span className="sr-only">{` (${t('tasks.schedule.ownBadge')})`}</span>
        )}
      </Badge>
      {own && (
        <span
          className="text-xs text-zinc-500 dark:text-zinc-400"
          data-testid={testId ? `${testId}-own` : undefined}
          aria-hidden="true"
        >
          {t('tasks.schedule.ownBadge')}
        </span>
      )}
    </span>
  )
}
