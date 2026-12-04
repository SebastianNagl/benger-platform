/**
 * @jest-environment jsdom
 *
 * Branch + function coverage for StepSettings — the project-creation wizard's
 * annotation-settings step. No prior test existed (was ~25% lines / 20%
 * branches). Fully controlled, no async: every onSettingsChange handler is a
 * direct behavioral assertion.
 *
 * Covers: assignment-mode Select, max/min annotation Selects (incl. the
 * "unlimited" displayValue branch when maximum_annotations === 0), the
 * require-confirm + randomize toggles, the time-limit master toggle (which
 * fans out three fields), the conditional minutes Input + strict-timer toggle
 * that only render while the time limit is enabled, and the minutes-input
 * NaN→30 fallback.
 *
 * The shared Select resolves to the native-<select> jest mock
 * (moduleNameMapper). useI18n is mocked directly to an identity translator.
 */
import { fireEvent, render, screen } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, _vars?: Record<string, unknown>) => key,
    locale: 'en',
  }),
}))

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import {
  _resetActiveExtensionsForTests,
  setActiveExtensions,
} from '@/lib/extensions/active'
import { StepSettings } from '../StepSettings'
import type { ProjectSettings } from '../types'

const baseSettings = (
  overrides: Partial<ProjectSettings> = {},
): ProjectSettings => ({
  assignment_mode: 'open',
  maximum_annotations: 3,
  min_annotations_per_task: 1,
  randomize_task_order: false,
  require_confirm_before_submit: false,
  annotation_time_limit_enabled: false,
  annotation_time_limit_seconds: null,
  strict_timer_enabled: false,
  ...overrides,
})

const renderStep = (
  overrides: Partial<ProjectSettings> = {},
  {
    openAssignment = true,
    evaluationConfigs,
  }: { openAssignment?: boolean; evaluationConfigs?: EvaluationConfig[] } = {},
) => {
  const onSettingsChange = jest.fn()
  const settings = baseSettings(overrides)
  const utils = render(
    <StepSettings
      settings={settings}
      onSettingsChange={onSettingsChange}
      evaluationConfigs={evaluationConfigs}
    />,
  )
  // The assignment section starts collapsed; most tests work inside it.
  if (openAssignment) {
    fireEvent.click(
      screen.getByTestId('wizard-setting-assignment-section-toggle'),
    )
  }
  return { onSettingsChange, settings, ...utils }
}

describe('StepSettings: assignment section', () => {
  it('starts collapsed and names the current mode in its header', () => {
    renderStep({ assignment_mode: 'manual' }, { openAssignment: false })
    const toggle = screen.getByTestId(
      'wizard-setting-assignment-section-toggle',
    )
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveTextContent(
      'projects.creation.wizard.stepSettings.assignmentMode',
    )
    expect(toggle).toHaveTextContent(
      'projects.creation.wizard.stepSettings.modes.manual',
    )
    expect(screen.queryByTestId('wizard-setting-mode')).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('wizard-setting-max-annotations'),
    ).not.toBeInTheDocument()
    // The settings below it stay in view.
    expect(
      screen.getByTestId('wizard-setting-require-confirm'),
    ).toBeInTheDocument()
  })

  it('opens with the mode and annotation counts', () => {
    renderStep()
    expect(
      screen.getByTestId('wizard-setting-assignment-section-toggle'),
    ).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('wizard-setting-mode')).toBeInTheDocument()
    expect(
      screen.getByTestId('wizard-setting-max-annotations'),
    ).toBeInTheDocument()
    expect(
      screen.getByTestId('wizard-setting-min-annotations'),
    ).toBeInTheDocument()
  })
})

describe('StepSettings — Select handlers', () => {
  it('updates the assignment mode', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.change(screen.getByTestId('wizard-setting-mode'), {
      target: { value: 'manual' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ assignment_mode: 'manual' }),
    )
  })

  it('updates maximum_annotations as an integer', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.change(screen.getByTestId('wizard-setting-max-annotations'), {
      target: { value: '5' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ maximum_annotations: 5 }),
    )
  })

  it('updates maximum_annotations to 0 (unlimited)', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.change(screen.getByTestId('wizard-setting-max-annotations'), {
      target: { value: '0' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ maximum_annotations: 0 }),
    )
  })

  it('renders the "unlimited" displayValue branch when maximum_annotations is 0', () => {
    // The Select mock renders SelectItem options; the "Unlimited" option (value 0)
    // is selected. Just assert the component renders without error in that branch.
    renderStep({ maximum_annotations: 0 })
    expect(
      screen.getByTestId('wizard-setting-max-annotations'),
    ).toBeInTheDocument()
    // The Unlimited option label is present
    expect(
      screen.getByText('projects.creation.wizard.stepSettings.unlimited'),
    ).toBeInTheDocument()
  })

  it('updates min_annotations_per_task', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.change(screen.getByTestId('wizard-setting-min-annotations'), {
      target: { value: '3' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ min_annotations_per_task: 3 }),
    )
  })
})

describe('StepSettings — toggle handlers', () => {
  it('toggles require_confirm_before_submit', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.click(screen.getByTestId('wizard-setting-require-confirm'))
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ require_confirm_before_submit: true }),
    )
  })

  it('toggles annotator_full_visibility_after_submit (Musterlösung nach Abgabe)', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.click(screen.getByTestId('wizard-setting-reveal-solution'))
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ annotator_full_visibility_after_submit: true }),
    )
  })

  it('shows the grading steps switch on by default, independent of the model solution', () => {
    renderStep({ annotator_full_visibility_after_submit: false })
    expect(
      screen.getByTestId('wizard-setting-reveal-solution'),
    ).not.toBeChecked()
    expect(
      screen.getByTestId('wizard-setting-reveal-step-detail'),
    ).toBeChecked()
  })

  it('treats a draft without the grading steps switch as on', () => {
    renderStep({ annotator_step_detail_after_submit: undefined })
    expect(
      screen.getByTestId('wizard-setting-reveal-step-detail'),
    ).toBeChecked()
  })

  it('toggles annotator_step_detail_after_submit (Prüfungspunkte nach Abgabe)', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.click(screen.getByTestId('wizard-setting-reveal-step-detail'))
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ annotator_step_detail_after_submit: false }),
    )
  })

  it('toggles randomize_task_order', () => {
    const { onSettingsChange } = renderStep()
    fireEvent.click(screen.getByTestId('wizard-setting-randomize'))
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ randomize_task_order: true }),
    )
  })
})

describe('StepSettings — time-limit section', () => {
  it('does not render the minutes input or strict-timer toggle while the limit is off', () => {
    renderStep({ annotation_time_limit_enabled: false })
    expect(
      screen.queryByText('projects.creation.wizard.stepSettings.minutes'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText('projects.creation.wizard.stepSettings.strictTimer'),
    ).not.toBeInTheDocument()
  })

  it('enabling the time limit sets the default seconds and clears strict mode', () => {
    const { onSettingsChange } = renderStep({
      annotation_time_limit_enabled: false,
    })
    // The time-limit master checkbox is the one without a data-testid in the
    // timer section; locate it via its label.
    const timeLimitLabel = screen.getByText(
      'projects.creation.wizard.stepSettings.timeLimit',
    )
    const checkbox = timeLimitLabel
      .closest('div')!
      .parentElement!.querySelector(
        'input[type="checkbox"]',
      ) as HTMLInputElement
    fireEvent.click(checkbox)
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({
        annotation_time_limit_enabled: true,
        annotation_time_limit_seconds: 1800,
        strict_timer_enabled: false,
      }),
    )
  })

  it('renders the minutes input + strict-timer toggle while the limit is enabled', () => {
    renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: 1800,
    })
    expect(
      screen.getByText('projects.creation.wizard.stepSettings.minutes'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('projects.creation.wizard.stepSettings.strictTimer'),
    ).toBeInTheDocument()
    // 1800s → 30 minutes shown in the number input
    expect(screen.getByDisplayValue('30')).toBeInTheDocument()
  })

  it('converts the minutes input into seconds on change', () => {
    const { onSettingsChange } = renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: 1800,
    })
    fireEvent.change(screen.getByDisplayValue('30'), {
      target: { value: '10' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ annotation_time_limit_seconds: 600 }),
    )
  })

  it('falls back to 30 minutes when the input is cleared (NaN guard)', () => {
    const { onSettingsChange } = renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: 1800,
    })
    fireEvent.change(screen.getByDisplayValue('30'), {
      target: { value: '' },
    })
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ annotation_time_limit_seconds: 1800 }),
    )
  })

  it('shows the default 30 minutes when seconds is null but the limit is enabled', () => {
    renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: null,
    })
    expect(screen.getByDisplayValue('30')).toBeInTheDocument()
  })

  it('toggles strict_timer_enabled within the enabled time-limit section', () => {
    const { onSettingsChange } = renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: 1800,
    })
    const strictLabel = screen.getByText(
      'projects.creation.wizard.stepSettings.strictTimer',
    )
    const strictCheckbox = strictLabel
      .closest('div')!
      .parentElement!.querySelector(
        'input[type="checkbox"]',
      ) as HTMLInputElement
    fireEvent.click(strictCheckbox)
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ strict_timer_enabled: true }),
    )
  })
})

describe('StepSettings — release mode', () => {
  it('releases gradings immediately unless a mode is set', () => {
    renderStep()
    expect(
      screen.getByRole('radio', {
        name: /project\.gradingRelease\.immediate\b/,
      }),
    ).toBeChecked()
    expect(
      screen.getByRole('radio', { name: /project\.gradingRelease\.review\b/ }),
    ).not.toBeChecked()
  })

  it('shows the stored mode and reports the chosen one', () => {
    const { onSettingsChange, settings } = renderStep({
      grading_release_mode: 'review',
    })
    expect(
      screen.getByRole('radio', { name: /project\.gradingRelease\.review\b/ }),
    ).toBeChecked()
    fireEvent.click(
      screen.getByRole('radio', {
        name: /project\.gradingRelease\.immediate\b/,
      }),
    )
    expect(onSettingsChange).toHaveBeenCalledWith({
      ...settings,
      grading_release_mode: 'immediate',
      grading_release_mode_chosen: true,
    })
  })
})

const korrekturConfig = (
  overrides: Partial<EvaluationConfig> = {},
): EvaluationConfig =>
  ({
    id: 'k1',
    metric: 'korrektur_falloesung',
    enabled: true,
    ...overrides,
  }) as EvaluationConfig

describe('StepSettings: release of the Korrektur grades', () => {
  const withKorrektur = { evaluationConfigs: [korrekturConfig()] }

  beforeEach(() => setActiveExtensions(['extended']))
  afterEach(() => _resetActiveExtensionsForTests())

  it('releases human grades immediately unless a mode is set', () => {
    renderStep({ human_grade_release_mode: undefined }, withKorrektur)
    expect(screen.getByTestId('wizard-release-human')).toHaveTextContent(
      'project.humanGradeRelease.title',
    )
    expect(
      screen.getByRole('radio', {
        name: /project\.humanGradeRelease\.immediate\b/,
      }),
    ).toBeChecked()
  })

  it('reports the chosen mode without touching the automatic one', () => {
    const { onSettingsChange, settings } = renderStep(
      { grading_release_mode: 'immediate' },
      withKorrektur,
    )
    fireEvent.click(
      screen.getByRole('radio', {
        name: /project\.humanGradeRelease\.review\b/,
      }),
    )
    expect(onSettingsChange).toHaveBeenCalledWith({
      ...settings,
      human_grade_release_mode: 'review',
    })
    expect(
      screen.getByRole('radio', {
        name: /project\.gradingRelease\.immediate\b/,
      }),
    ).toBeChecked()
  })
})

describe('StepSettings: hiding the Korrektur release choice', () => {
  afterEach(() => _resetActiveExtensionsForTests())

  const expectHumanHidden = () => {
    expect(screen.queryByTestId('wizard-release-human')).not.toBeInTheDocument()
    expect(screen.getByTestId('wizard-release-automatic')).toBeInTheDocument()
  }

  it('hides it without the Extended overlay', () => {
    renderStep(
      {},
      { openAssignment: false, evaluationConfigs: [korrekturConfig()] },
    )
    expectHumanHidden()
  })

  it('hides it when no enabled method is a human Korrektur', () => {
    setActiveExtensions(['extended'])
    renderStep(
      {},
      {
        openAssignment: false,
        evaluationConfigs: [
          korrekturConfig({ metric: 'llm_judge_feedback' }),
          korrekturConfig({ id: 'k2', enabled: false }),
        ],
      },
    )
    expectHumanHidden()
  })

  it.each([
    ['Classic comments', 'korrektur_classic'],
    ['peer review', 'korrektur_peer'],
  ])('hides it when the only human method is %s', (_name, metric) => {
    setActiveExtensions(['extended'])
    renderStep(
      {},
      {
        openAssignment: false,
        evaluationConfigs: [korrekturConfig({ metric })],
      },
    )
    expectHumanHidden()
  })

  it('hides it when the wizard has no evaluation methods', () => {
    setActiveExtensions(['extended'])
    renderStep({}, { openAssignment: false })
    expectHumanHidden()
  })
})

describe('StepSettings: accessible names', () => {
  it('names every switch after its label and describes it by its hint', () => {
    renderStep(
      {
        annotation_time_limit_enabled: true,
        annotation_time_limit_seconds: 600,
      },
      { openAssignment: false },
    )
    const s = 'projects.creation.wizard.stepSettings.'
    for (const key of [
      'requireConfirm',
      'revealSolution',
      'revealStepDetail',
      'randomizeOrder',
      'timeLimit',
      'strictTimer',
    ]) {
      const box = screen.getByRole('checkbox', { name: `${s}${key}` })
      expect(box).toHaveAccessibleDescription(`${s}${key}Hint`)
    }
    expect(
      screen.getByRole('spinbutton', {
        name: `${s}timeLimit (${s}minutes)`,
      }),
    ).toBeInTheDocument()
  })

  it('toggles a switch by a click on its label', () => {
    const { onSettingsChange } = renderStep({}, { openAssignment: false })
    fireEvent.click(
      screen.getByText('projects.creation.wizard.stepSettings.randomizeOrder'),
    )
    expect(onSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ randomize_task_order: true }),
    )
  })
})

describe('StepSettings: accessible names', () => {
  const k = 'projects.creation.wizard.stepSettings.'

  it('labels the annotation count pickers with their captions', () => {
    renderStep()
    expect(screen.getByLabelText(`${k}maxAnnotations`)).toBe(
      screen.getByTestId('wizard-setting-max-annotations'),
    )
    expect(screen.getByLabelText(`${k}minAnnotations`)).toBe(
      screen.getByTestId('wizard-setting-min-annotations'),
    )
  })

  it('gives the time limit field an id and binds every label', () => {
    const { container } = renderStep({
      annotation_time_limit_enabled: true,
      annotation_time_limit_seconds: 1800,
    })
    expect(
      screen.getByRole('spinbutton', { name: new RegExp(`${k}timeLimit`) }),
    ).toHaveAttribute('id', 'wizard-setting-time-limit-minutes')
    for (const label of container.querySelectorAll('label')) {
      expect((label as HTMLLabelElement).control).toBeInstanceOf(HTMLElement)
    }
  })

  it('names the access window switch by its visible title and hint', () => {
    renderStep()
    const toggle = screen.getByTestId('access-window-toggle')
    expect(toggle).toHaveAccessibleName('project.settings.accessWindow.title')
    expect(toggle).toHaveAccessibleDescription(
      'project.settings.accessWindow.hint',
    )
  })
})
