/**
 * The project's release mode (projects.grading_release_mode): automatic
 * gradings reach participants at once, or wait for a teacher's release.
 * One choice for every judge of the project, first gradings and re-gradings
 * alike. Used by the evaluation settings of the project page and by the
 * creation wizard's settings step.
 */

'use client'

import type { GradingReleaseMode } from '@/types/labelStudio'

const MODES: Array<[GradingReleaseMode, string, string]> = [
  [
    'immediate',
    'project.gradingRelease.immediate',
    'project.gradingRelease.immediateHint',
  ],
  [
    'review',
    'project.gradingRelease.review',
    'project.gradingRelease.reviewHint',
  ],
]

export function GradingReleaseModeChoice({
  t,
  value,
  onChange,
  disabled = false,
}: {
  t: (key: string, params?: any) => string
  value: GradingReleaseMode
  onChange: (mode: GradingReleaseMode) => void
  disabled?: boolean
}) {
  return (
    <div
      role="radiogroup"
      aria-label={t('project.settings.groups.release')}
      className="space-y-2"
      data-testid="grading-release-mode"
    >
      {MODES.map(([mode, label, hint]) => (
        <label
          key={mode}
          className="flex cursor-pointer items-start gap-2"
          data-testid={`grading-release-mode-${mode}`}
        >
          <input
            type="radio"
            name="grading-release-mode"
            value={mode}
            checked={value === mode}
            onChange={() => onChange(mode)}
            disabled={disabled}
            className="mt-0.5"
          />
          <span className="flex-1">
            <span className="block text-sm font-medium text-zinc-900 dark:text-zinc-100">
              {t(label)}
            </span>
            <span className="block text-xs text-zinc-500 dark:text-zinc-400">
              {t(hint)}
            </span>
          </span>
        </label>
      ))}
    </div>
  )
}
