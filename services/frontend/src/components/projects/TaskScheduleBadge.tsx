/**
 * What governs a task now (flag task_schedules), read-only, for the project
 * data page's Zeitplan column and the task page: the window state as a
 * Badge ("Offen", "Öffnet 20.12.2026", "Beendet" or "Immer offen"), whether
 * the task follows the project or has its own schedule, and the window and
 * time limit that apply. The schedule is edited in one place, the project
 * settings' access window section; `editHref` links editors there. Reads
 * the effective values every task payload carries
 * (project_window.task_schedule_payload).
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'
import { intlTag } from '@/lib/i18n/locales'
import type { Task } from '@/types/labelStudio'
import { computeWindowState } from '@/utils/projectWindow'
import {
  formatTimeLimit,
  formatWindow,
  hasOwnSchedule,
} from '@/utils/taskSchedule'
import { ClockIcon, PencilSquareIcon } from '@heroicons/react/24/outline'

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
  /** Where editors change the schedule (the project settings). */
  editHref?: string
  'data-testid'?: string
}

export function TaskScheduleBadge({
  task,
  editHref,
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
          // The date only, as the project list shows it; the times follow
          // below.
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
  const own = hasOwnSchedule(task)
  const windowText =
    formatWindow(start, end, t, locale) ?? t('tasks.schedule.noWindow')
  const limitText = formatTimeLimit(task.effective_time_limit_seconds, t)

  // The labelled values, for the tooltip and screen readers; the cell
  // shows them compact so table rows keep their height.
  const details = [
    `${t('tasks.schedule.windowTitle')}: ${windowText}`,
    `${t('tasks.schedule.limitTitle')}: ${limitText}`,
  ].join('\n')

  return (
    <span
      // relative: the screen-reader text below is positioned inside the
      // badge, so in the data table it cannot widen the page past the
      // table's scroll area.
      className="relative inline-flex flex-col items-start gap-1"
      data-testid={testId}
    >
      <span className="flex flex-wrap items-center gap-1">
        <Badge variant={variant} className="whitespace-nowrap">
          <ClockIcon className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
          {label}
        </Badge>
        <Badge
          variant="secondary"
          className="whitespace-nowrap"
          data-testid={testId ? `${testId}-source` : undefined}
        >
          {own
            ? t('tasks.schedule.ownBadge')
            : t('tasks.schedule.projectBadge')}
        </Badge>
        {editHref && (
          <Button
            variant="text"
            href={editHref}
            aria-label={t('tasks.schedule.editInSettings')}
            title={t('tasks.schedule.editInSettings')}
            // In the data table the row opens the task; this link goes to
            // the settings instead.
            onClick={(e: React.MouseEvent) => e.stopPropagation()}
            data-testid={testId ? `${testId}-edit` : undefined}
          >
            <PencilSquareIcon className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
      </span>
      <span
        className="text-xs text-zinc-500 dark:text-zinc-400"
        title={details}
        data-testid={testId ? `${testId}-times` : undefined}
      >
        <span className="sr-only">{details}</span>
        <span aria-hidden="true">
          {windowText} · <span className="whitespace-nowrap">{limitText}</span>
        </span>
      </span>
    </span>
  )
}
