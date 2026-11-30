/**
 * The release mode the creation wizard preselects from the chosen
 * evaluation configs, by the rule the API follows for a project without a
 * stored mode (shared/grading_basis.py, release_mode_from_configs): review
 * when any enabled automatic config holds its grading for a teacher, else
 * immediate. The preselection follows the configs until the user (or a kind
 * preset) chooses a mode.
 */
import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import type { GradingReleaseMode } from '@/types/labelStudio'
import type { WizardData } from './types'

/** Methods that hold their grading unless `auto_release` is exactly true
 * (grading_basis.HOLD_BY_DEFAULT_METRICS). */
export const HOLD_BY_DEFAULT_METRICS: ReadonlySet<string> = new Set([
  'llm_judge_feedback',
])

/** Whether a config holds the AI grading of an answer for a teacher
 * (grading_basis.holds_first_grading). A method a person grades has none. */
export function holdsFirstGrading(config: EvaluationConfig): boolean {
  if (!config || typeof config.metric !== 'string') return false
  if (config.metric.startsWith('korrektur_')) return false
  const value = config.metric_parameters?.auto_release
  if (HOLD_BY_DEFAULT_METRICS.has(config.metric)) return value !== true
  return value === false
}

/** `review` when any enabled config holds its grading, else `immediate`. */
export function releaseModeFromConfigs(
  configs: readonly EvaluationConfig[],
): GradingReleaseMode {
  return configs.some((c) => c.enabled !== false && holdsFirstGrading(c))
    ? 'review'
    : 'immediate'
}

/** The configs the wizard saves with the project. */
export function wizardReleaseMode(data: WizardData): GradingReleaseMode {
  return releaseModeFromConfigs(
    data.features.evaluation ? data.evaluationConfigs : [],
  )
}

/** `data` with the preselected release mode, unless one was chosen. */
export function withReleaseModePreselection(data: WizardData): WizardData {
  if (data.settings.grading_release_mode_chosen) return data
  const mode = wizardReleaseMode(data)
  if (data.settings.grading_release_mode === mode) return data
  return { ...data, settings: { ...data.settings, grading_release_mode: mode } }
}

/** What a kind preset merges into `data`. A release mode the preset sets
 * counts as chosen, so later config changes keep it; settings it returns
 * without one keep the current mode. */
export function kindPresetPartial(
  data: WizardData,
  preset: (data: Record<string, any>) => Record<string, any>,
): Partial<WizardData> {
  const partial = preset({
    ...data,
    settings: { ...data.settings, grading_release_mode: undefined },
  })
  if (!partial.settings) return partial
  const presetMode = partial.settings.grading_release_mode
  return {
    ...partial,
    settings: presetMode
      ? {
          ...partial.settings,
          grading_release_mode: presetMode,
          grading_release_mode_chosen: true,
        }
      : {
          ...partial.settings,
          grading_release_mode: data.settings.grading_release_mode,
        },
  }
}
