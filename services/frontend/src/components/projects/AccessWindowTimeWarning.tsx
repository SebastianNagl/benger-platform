/**
 * The warning under an access window that leaves too little room for the
 * time limit: students who start at the opening time cannot use their full
 * time, and without a strict timer a pause moves their personal end later
 * while the closing time stays fixed. What happens at the end is said too:
 * a strict timer still hands the attempt in at its end, without one a
 * later hand-in is accepted and marked late (the exam timer's rules,
 * `extensions.allows_late_submission`).
 *
 * Shown only where the exam timer runs (the TimerIntegration slot is
 * filled); the community edition has no timer and no warning. Used by the
 * project's window (AccessWindowFields) and a task's own schedule
 * (TaskScheduleForm).
 */

'use client'

import { Alert } from '@/components/shared/Alert'
import { useI18n } from '@/contexts/I18nContext'
import { useSlot } from '@/lib/extensions/slots'

/** Below this much room after the time limit a pause can run past the
 *  closing time (there is no break-allowance setting to compare with). */
export const PAUSE_MARGIN_SECONDS = 30 * 60

export type AccessWindowTimeProblem =
  /** The window closes before an attempt started at its opening can end. */
  | { kind: 'too_short' }
  /** It fits, but leaves less than PAUSE_MARGIN_SECONDS for pauses. */
  | { kind: 'tight'; marginMinutes: number }

/**
 * What is wrong with a window for a time limit, or null when nothing is
 * (or a bound or the limit is missing, or the window is invalid).
 */
export function accessWindowTimeProblem({
  windowStartAt,
  windowEndAt,
  timeLimitSeconds,
  strictTimer,
}: {
  windowStartAt: string | null | undefined
  windowEndAt: string | null | undefined
  timeLimitSeconds: number | null | undefined
  strictTimer: boolean
}): AccessWindowTimeProblem | null {
  if (!windowStartAt || !windowEndAt || !timeLimitSeconds) return null
  const start = new Date(windowStartAt).getTime()
  const end = new Date(windowEndAt).getTime()
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    return null
  }
  const marginSeconds = (end - start) / 1000 - timeLimitSeconds
  if (marginSeconds < 0) return { kind: 'too_short' }
  if (!strictTimer && marginSeconds < PAUSE_MARGIN_SECONDS) {
    return { kind: 'tight', marginMinutes: Math.floor(marginSeconds / 60) }
  }
  return null
}

interface AccessWindowTimeWarningProps {
  windowStartAt: string | null | undefined
  windowEndAt: string | null | undefined
  /** The time limit that applies (null: none). */
  timeLimitSeconds: number | null | undefined
  strictTimer: boolean
}

export function AccessWindowTimeWarning(props: AccessWindowTimeWarningProps) {
  const { t } = useI18n()
  const timer = useSlot('TimerIntegration')
  const problem = accessWindowTimeProblem(props)
  if (!timer || !problem) return null
  const key = 'project.settings.accessWindow.timeWarning'
  const sentences =
    problem.kind === 'too_short'
      ? props.strictTimer
        ? [t(`${key}.tooShort`), t(`${key}.strictEnd`)]
        : [t(`${key}.tooShort`), t(`${key}.pause`), t(`${key}.lateAccepted`)]
      : [
          t(`${key}.tight`, { minutes: problem.marginMinutes }),
          t(`${key}.pause`),
          t(`${key}.lateAccepted`),
        ]
  return (
    <div role="status" data-testid="access-window-time-warning">
      <Alert variant="warning">
        <p className="text-sm text-amber-900 dark:text-amber-200">
          {sentences.join(' ')}
        </p>
      </Alert>
    </div>
  )
}
