/**
 * The wizard's release-mode preselection. The expected modes follow the
 * API's rule for a project without a stored mode
 * (shared/grading_basis.py, release_mode_from_configs and
 * holds_first_grading): a feedback judge holds unless auto_release is
 * exactly true, any other automatic method holds only when auto_release is
 * exactly false, and a method a person grades never holds.
 */
import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import {
  kindPresetPartial,
  releaseModeFromConfigs,
  withReleaseModePreselection,
} from '../releaseMode'
import { INITIAL_WIZARD_DATA, type WizardData } from '../types'

function config(
  metric: string,
  params?: Record<string, unknown>,
  enabled = true,
): EvaluationConfig {
  return {
    id: `${metric}-${Math.random()}`,
    metric,
    metric_parameters: params,
    prediction_fields: ['__all_human__'],
    reference_fields: [],
    enabled,
  }
}

function wizard(
  configs: EvaluationConfig[],
  settings: Partial<WizardData['settings']> = {},
): WizardData {
  return {
    ...INITIAL_WIZARD_DATA,
    features: { ...INITIAL_WIZARD_DATA.features, evaluation: true },
    evaluationConfigs: configs,
    settings: { ...INITIAL_WIZARD_DATA.settings, ...settings },
  }
}

describe('releaseModeFromConfigs', () => {
  it.each([
    ['no configs', [], 'immediate'],
    [
      'plain automatic configs',
      [config('bleu'), config('llm_judge_custom')],
      'immediate',
    ],
    [
      'a feedback judge',
      [config('bleu'), config('llm_judge_feedback')],
      'review',
    ],
    [
      'a feedback judge set to release',
      [config('llm_judge_feedback', { auto_release: true })],
      'immediate',
    ],
    [
      'a config with auto_release false',
      [config('llm_judge_custom', { auto_release: false })],
      'review',
    ],
    [
      'a disabled holding config',
      [config('llm_judge_feedback', {}, false)],
      'immediate',
    ],
    [
      'a human method with auto_release false',
      [config('korrektur_custom', { auto_release: false })],
      'immediate',
    ],
  ] as const)('%s: %s', (_name, configs, expected) => {
    expect(releaseModeFromConfigs([...configs])).toBe(expected)
  })
})

describe('withReleaseModePreselection', () => {
  it('follows the configs while no mode was chosen', () => {
    const data = wizard([config('llm_judge_feedback')], {
      grading_release_mode: 'immediate',
    })
    expect(
      withReleaseModePreselection(data).settings.grading_release_mode,
    ).toBe('review')
  })

  it('ignores the configs of a project without evaluation', () => {
    const data = {
      ...wizard([config('llm_judge_feedback')]),
      features: { ...INITIAL_WIZARD_DATA.features, evaluation: false },
    }
    expect(
      withReleaseModePreselection(data).settings.grading_release_mode,
    ).toBe('immediate')
  })

  it('keeps a chosen mode', () => {
    const data = wizard([config('llm_judge_feedback')], {
      grading_release_mode: 'immediate',
      grading_release_mode_chosen: true,
    })
    expect(
      withReleaseModePreselection(data).settings.grading_release_mode,
    ).toBe('immediate')
  })

  it('preselects for a draft saved before the mode existed', () => {
    const data = wizard([config('llm_judge_feedback')], {
      grading_release_mode: undefined,
    })
    expect(
      withReleaseModePreselection(data).settings.grading_release_mode,
    ).toBe('review')
  })
})

describe('kindPresetPartial', () => {
  it('marks a mode the preset sets as chosen', () => {
    const data = wizard([])
    const partial = kindPresetPartial(data, (d) => ({
      settings: { ...d.settings, grading_release_mode: 'review' },
    }))
    expect(partial.settings).toMatchObject({
      grading_release_mode: 'review',
      grading_release_mode_chosen: true,
    })
  })

  it('keeps the current mode when the preset returns settings without one', () => {
    const data = wizard([], { grading_release_mode: 'review' })
    const partial = kindPresetPartial(data, (d) => ({
      settings: { ...d.settings, strict_timer_enabled: true },
    }))
    expect(partial.settings?.grading_release_mode).toBe('review')
    expect(partial.settings?.grading_release_mode_chosen).toBeUndefined()
    expect(partial.settings?.strict_timer_enabled).toBe(true)
  })

  it('passes a partial without settings through', () => {
    const configs = [config('llm_judge_feedback')]
    const partial = kindPresetPartial(wizard([]), () => ({
      evaluationConfigs: configs,
    }))
    expect(partial).toEqual({ evaluationConfigs: configs })
  })
})
