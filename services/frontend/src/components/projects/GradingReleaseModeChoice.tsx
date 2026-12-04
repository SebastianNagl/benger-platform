/**
 * A project's release mode: gradings reach participants at once, or wait for
 * a teacher's release. Two independent choices use it:
 *
 * - `kind="automatic"` (default): projects.grading_release_mode, every
 *   automatic grading of the project, first gradings and re-gradings alike.
 * - `kind="human"`: projects.human_grade_release_mode, every grade an editor
 *   saves in the Korrektur.
 *
 * Each kind has its own i18n keys, radio `name` and test ids, so both groups
 * can sit on one page. Used by the evaluation settings of the project page
 * and by the creation wizard's settings step. The human choice is shown only
 * where the Extended overlay, which holds and releases those grades, is
 * active and a graded human method is configured
 * (useHumanGradeReleaseAvailable).
 */

'use client'

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import { isGradedHumanMetric } from '@/lib/evaluation/humanGradedMetrics'
import { useExtensionActive } from '@/lib/featureFlags'
import type { GradingReleaseMode } from '@/types/labelStudio'

/** Whether any enabled config is a graded human method
 * (GRADED_HUMAN_METRICS: not Classic comments, not peer review). */
export function hasHumanGradingMethod(
  configs: readonly EvaluationConfig[] | null | undefined,
): boolean {
  return (configs ?? []).some(
    (c) => c?.enabled !== false && isGradedHumanMetric(c?.metric),
  )
}

/** Whether the human release choice can act for these configs: the Extended
 * overlay is active and a graded human method is configured. */
export function useHumanGradeReleaseAvailable(
  configs: readonly EvaluationConfig[] | null | undefined,
): boolean {
  const extendedActive = useExtensionActive('extended')
  return extendedActive && hasHumanGradingMethod(configs)
}

export type GradingReleaseKind = 'automatic' | 'human'

const KINDS: Record<GradingReleaseKind, { keys: string; name: string }> = {
  automatic: { keys: 'project.gradingRelease', name: 'grading-release-mode' },
  human: {
    keys: 'project.humanGradeRelease',
    name: 'human-grade-release-mode',
  },
}

const MODES: GradingReleaseMode[] = ['immediate', 'review']

export function GradingReleaseModeChoice({
  t,
  value,
  onChange,
  disabled = false,
  kind = 'automatic',
}: {
  t: (key: string, params?: any) => string
  value: GradingReleaseMode
  onChange: (mode: GradingReleaseMode) => void
  disabled?: boolean
  kind?: GradingReleaseKind
}) {
  const { keys, name } = KINDS[kind]
  return (
    <div
      role="radiogroup"
      aria-label={t(`${keys}.title`)}
      className="space-y-2"
      data-testid={name}
    >
      {MODES.map((mode) => (
        <label
          key={mode}
          className="flex cursor-pointer items-start gap-2"
          data-testid={`${name}-${mode}`}
        >
          <input
            type="radio"
            name={name}
            value={mode}
            checked={value === mode}
            onChange={() => onChange(mode)}
            disabled={disabled}
            className="mt-0.5"
          />
          <span className="flex-1">
            <span className="block text-sm font-medium text-zinc-900 dark:text-zinc-100">
              {t(`${keys}.${mode}`)}
            </span>
            <span className="block text-xs text-zinc-500 dark:text-zinc-400">
              {t(`${keys}.${mode}Hint`)}
            </span>
          </span>
        </label>
      ))}
    </div>
  )
}
