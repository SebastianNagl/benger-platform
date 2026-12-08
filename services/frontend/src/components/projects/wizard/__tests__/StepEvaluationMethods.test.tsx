/**
 * @jest-environment jsdom
 *
 * StepEvaluationMethods — the wizard's evaluation step. Focus: configs are
 * keyed by ID, not metric, so a metric carrying SEVERAL configs at once
 * (e.g. the synthetic prefill's free/paid Falllösung judge pair) renders one
 * editor per config and edits each independently; unchecking the metric
 * removes the whole group. Uses the real metric registry (core metrics) and
 * the shared native-select mock from jest.config moduleNameMapper.
 *
 * Also pins the step's one extension point: the exam-level Notenschlüssel
 * section (`ProjectWizardEvaluationGradeScale`) renders LAST and receives the
 * raw wizard state + updater; a community build registers nothing and the
 * step is unchanged.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen, within } from '@testing-library/react'

import type { ComponentProps } from 'react'

import {
  registerMetric,
  registerMetricGroup,
  type EvaluationConfig,
} from '@/lib/api/evaluation-types'
import {
  _resetWizardEvaluationEditHook,
  registerWizardEvaluationEditHook,
} from '@/lib/extensions/wizardTemplates'
import { openWizardMetricGroups } from '@/test-utils/wizardMetricGroups'
import { StepEvaluationMethods } from '../StepEvaluationMethods'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, _vars?: Record<string, unknown>) => key,
  }),
}))

// `mock` prefix = hoist-safe; flipped per test to simulate the community
// (nothing registered) and the extended build.
let mockGradeScaleSlotRegistered = false
let mockSettingsSlotRegistered = false
let mockPresetsSlotRegistered = false
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) => {
    if (name === 'ProjectWizardEvaluationPresets') {
      if (!mockPresetsSlotRegistered) return null
      const PresetsStub = ({ data, onChange }: any) => (
        <div
          data-testid="evaluation-presets"
          data-configs={String((data?.evaluationConfigs ?? []).length)}
        >
          <button
            data-testid="evaluation-presets-write"
            onClick={() => onChange({ evaluationConfigs: [] })}
          />
        </div>
      )
      PresetsStub.displayName = 'PresetsStub'
      return PresetsStub
    }
    if (name === 'ProjectWizardEvaluationSettings') {
      if (!mockSettingsSlotRegistered) return null
      const SettingsStub = ({
        data,
        onChange,
        immediateEvaluationEnabled,
      }: any) => (
        <div
          data-testid="evaluation-settings"
          data-immediate={String(immediateEvaluationEnabled)}
          data-configs={String((data?.evaluationConfigs ?? []).length)}
        >
          <button
            data-testid="evaluation-settings-write"
            onClick={() => onChange({ evaluationConfigs: [] })}
          />
        </div>
      )
      SettingsStub.displayName = 'SettingsStub'
      return SettingsStub
    }
    if (name !== 'ProjectWizardEvaluationGradeScale') return null
    if (!mockGradeScaleSlotRegistered) return null
    const GradeScaleStub = ({ data, onChange }: any) => (
      <div
        data-testid="grade-scale-section"
        data-slice={JSON.stringify(data?.gradeScale ?? null)}
      >
        <button
          data-testid="grade-scale-write"
          onClick={() => onChange({ gradeScale: { unit: 'percent' } })}
        />
      </div>
    )
    GradeScaleStub.displayName = 'GradeScaleStub'
    return GradeScaleStub
  },
  getSlot: () => null,
  hasSlot: () => false,
  registerSlot: jest.fn(),
}))

jest.mock('@/hooks/useModels', () => ({
  useModels: () => ({
    models: [
      { id: 'gpt-5-mini', name: 'GPT-5 Mini' },
      { id: 'gpt-5.4-mini', name: 'GPT-5.4 Mini' },
    ],
  }),
}))

// A judge of a submitted answer, as an overlay declares one: its prediction
// defaults name the human side.
registerMetricGroup({
  name: 'Answer Judges',
  description: 'Registered by an overlay',
  metrics: ['answer_judge'],
})
registerMetric('answer_judge', {
  name: 'answer_judge',
  display_name: 'Answer Judge',
  description: 'Grades the submitted answer',
  category: 'Answer Judges',
  status: 'stable',
  supports_parameters: false,
  default_prediction_fields: ['human:loesung', '__all_human__'],
  default_reference_fields: ['musterloesung'],
})

const JUDGE_PAIR: EvaluationConfig[] = [
  {
    id: 'pair-free',
    metric: 'llm_judge_classic',
    display_name: 'Notenpunkte (Gratis-Modell)',
    prediction_fields: ['loesung'],
    reference_fields: ['task.musterloesung'],
    enabled: true,
    variant: 'free',
    metric_parameters: { judge_model: 'gpt-5-mini' },
  },
  {
    id: 'pair-paid',
    metric: 'llm_judge_classic',
    display_name: 'Notenpunkte (Abo-Modell)',
    prediction_fields: ['loesung'],
    reference_fields: ['task.musterloesung'],
    enabled: true,
    variant: 'paid',
    metric_parameters: { judge_model: 'gpt-5.4-mini' },
  },
]

function setup(
  configs: EvaluationConfig[] = [],
  extra: Partial<ComponentProps<typeof StepEvaluationMethods>> = {},
) {
  const onEvaluationConfigsChange = jest.fn()
  const onImmediateEvaluationChange = jest.fn()
  const utils = render(
    <StepEvaluationMethods
      evaluationConfigs={configs}
      onEvaluationConfigsChange={onEvaluationConfigsChange}
      immediateEvaluationEnabled={false}
      onImmediateEvaluationChange={onImmediateEvaluationChange}
      annotationFields={[{ name: 'loesung', type: 'TextArea' } as any]}
      dataColumns={['musterloesung']}
      selectedModelIds={[]}
      {...extra}
    />,
  )
  openWizardMetricGroups()
  return { onEvaluationConfigsChange, onImmediateEvaluationChange, ...utils }
}

afterEach(() => {
  mockGradeScaleSlotRegistered = false
  mockSettingsSlotRegistered = false
})

function expandMetric(metricKey: string) {
  const row = screen.getByTestId(`wizard-metric-${metricKey}`)
  // The chevron is the only button in the row (checkbox is an input).
  fireEvent.click(within(row).getByRole('button'))
}

describe('StepEvaluationMethods — same-metric config pairs', () => {
  it('shows both configs as badges and the metric row as checked', () => {
    setup(JUDGE_PAIR)
    expect(screen.getByText('Notenpunkte (Gratis-Modell)')).toBeInTheDocument()
    expect(screen.getByText('Notenpunkte (Abo-Modell)')).toBeInTheDocument()
    const row = screen.getByTestId('wizard-metric-llm_judge_classic')
    expect(within(row).getByRole('checkbox')).toBeChecked()
  })

  it('renders one editor per config with its own judge model and variant tag', () => {
    setup(JUDGE_PAIR)
    expandMetric('llm_judge_classic')
    const first = screen.getByTestId('wizard-metric-config-llm_judge_classic-0')
    const second = screen.getByTestId(
      'wizard-metric-config-llm_judge_classic-1',
    )
    expect(first).toHaveTextContent('free')
    expect(second).toHaveTextContent('paid')
    // Each panel's judge-model select carries that config's own model.
    expect(
      (within(first).getAllByRole('combobox').at(-1) as HTMLSelectElement)
        .value,
    ).toBe('gpt-5-mini')
    expect(
      (within(second).getAllByRole('combobox').at(-1) as HTMLSelectElement)
        .value,
    ).toBe('gpt-5.4-mini')
  })

  it('edits only the targeted config (judge model + name), never its sibling', () => {
    const { onEvaluationConfigsChange } = setup(JUDGE_PAIR)
    expandMetric('llm_judge_classic')
    const second = screen.getByTestId(
      'wizard-metric-config-llm_judge_classic-1',
    )

    const judgeSelect = within(second).getAllByRole('combobox').at(-1)!
    fireEvent.change(judgeSelect, { target: { value: 'gpt-5-mini' } })
    let updated = onEvaluationConfigsChange.mock.calls.at(-1)![0]
    expect(
      updated.find((c: any) => c.id === 'pair-paid').metric_parameters
        .judge_model,
    ).toBe('gpt-5-mini')
    expect(
      updated.find((c: any) => c.id === 'pair-free').metric_parameters
        .judge_model,
    ).toBe('gpt-5-mini')
    // ...the free config is UNCHANGED (it already was gpt-5-mini) — assert by
    // reference inequality on the paid one only:
    expect(updated.find((c: any) => c.id === 'pair-paid')).not.toBe(
      JUDGE_PAIR[1],
    )
    expect(updated.find((c: any) => c.id === 'pair-free')).toBe(JUDGE_PAIR[0])

    fireEvent.change(
      screen.getByTestId('wizard-metric-name-llm_judge_classic-1'),
      { target: { value: 'Abo-Korrektur' } },
    )
    updated = onEvaluationConfigsChange.mock.calls.at(-1)![0]
    expect(updated.find((c: any) => c.id === 'pair-paid').display_name).toBe(
      'Abo-Korrektur',
    )
    expect(updated.find((c: any) => c.id === 'pair-free').display_name).toBe(
      'Notenpunkte (Gratis-Modell)',
    )
  })

  it('unchecking the metric removes the whole pair', () => {
    const { onEvaluationConfigsChange } = setup(JUDGE_PAIR)
    const row = screen.getByTestId('wizard-metric-llm_judge_classic')
    fireEvent.click(within(row).getByRole('checkbox'))
    expect(onEvaluationConfigsChange).toHaveBeenCalledWith([])
  })
})

describe('StepEvaluationMethods — single-config behavior unchanged', () => {
  it('checking a metric adds exactly one config with defaults', () => {
    const { onEvaluationConfigsChange } = setup([])
    const row = screen.getByTestId('wizard-metric-rouge')
    fireEvent.click(within(row).getByRole('checkbox'))
    const configs = onEvaluationConfigsChange.mock.calls.at(-1)![0]
    expect(configs).toHaveLength(1)
    expect(configs[0].metric).toBe('rouge')
    expect(configs[0].prediction_fields).toEqual(['__all_model__'])
  })

  it('keeps the unsuffixed name testid and no sub-header for a lone config', () => {
    setup([
      {
        id: 'solo',
        metric: 'rouge',
        prediction_fields: ['__all_model__'],
        reference_fields: ['human:loesung'],
        enabled: true,
      },
    ])
    expandMetric('rouge')
    expect(screen.getByTestId('wizard-metric-name-rouge')).toBeInTheDocument()
    const panel = screen.getByTestId('wizard-metric-config-rouge-0')
    // No variant/sub-header line for single configs.
    expect(within(panel).queryByText('free')).not.toBeInTheDocument()
  })
})

describe('StepEvaluationMethods — Notenschlüssel slot', () => {
  const onWizardChange = jest.fn()
  const wizardData = { gradeScale: null, title: 'Klausur' }

  beforeEach(() => onWizardChange.mockClear())

  it('renders nothing extra in a community build (slot unregistered)', () => {
    setup([], { wizardData, onWizardChange })
    expect(screen.queryByTestId('grade-scale-section')).not.toBeInTheDocument()
  })

  it('mounts the section last, with the wizard state and updater', () => {
    mockGradeScaleSlotRegistered = true
    const { container } = setup([], { wizardData, onWizardChange })
    const section = screen.getByTestId('grade-scale-section')
    expect(section).toHaveAttribute('data-slice', 'null')
    // Last child of the step body — below the advanced-note alert.
    expect(container.firstChild!.lastChild).toBe(section)

    fireEvent.click(screen.getByTestId('grade-scale-write'))
    expect(onWizardChange).toHaveBeenCalledWith({
      gradeScale: { unit: 'percent' },
    })
  })

  it('hands the slot the current slice so both editors agree', () => {
    mockGradeScaleSlotRegistered = true
    const scale = { unit: 'percent', preset: 'uebungsklausur' }
    setup([], { wizardData: { gradeScale: scale }, onWizardChange })
    expect(screen.getByTestId('grade-scale-section')).toHaveAttribute(
      'data-slice',
      JSON.stringify(scale),
    )
  })

  it('stays unmounted when the host does not pass the wizard state', () => {
    mockGradeScaleSlotRegistered = true
    setup([])
    expect(screen.queryByTestId('grade-scale-section')).not.toBeInTheDocument()
  })
})

describe('evaluation settings slot (ProjectWizardEvaluationSettings)', () => {
  const onWizardChange = jest.fn()
  beforeEach(() => onWizardChange.mockClear())

  it('renders nothing extra in a community build (slot unregistered)', () => {
    setup([], { wizardData: { evaluationConfigs: [] }, onWizardChange })
    expect(screen.queryByTestId('evaluation-settings')).not.toBeInTheDocument()
  })

  it('mounts right below the immediate evaluation toggle with the wizard state', () => {
    mockSettingsSlotRegistered = true
    const { container } = setup(JUDGE_PAIR, {
      wizardData: { evaluationConfigs: JUDGE_PAIR },
      onWizardChange,
      immediateEvaluationEnabled: true,
    })
    const settings = screen.getByTestId('evaluation-settings')
    expect(settings).toHaveAttribute('data-immediate', 'true')
    expect(settings).toHaveAttribute('data-configs', String(JUDGE_PAIR.length))
    // The row of the immediate evaluation toggle: its label, then the
    // checkbox beside it. The slot follows that row directly.
    const toggleRow = screen.getByText(
      'projects.creation.wizard.step7.immediateEvaluation',
    ).parentElement!
    expect(toggleRow.querySelector('input[type="checkbox"]')).not.toBeNull()
    expect(toggleRow.nextElementSibling).toBe(settings)
    expect(container.firstChild!.lastChild).not.toBe(settings)

    fireEvent.click(screen.getByTestId('evaluation-settings-write'))
    expect(onWizardChange).toHaveBeenCalledWith({ evaluationConfigs: [] })
  })

  it('stays unmounted when the host does not pass the wizard state', () => {
    mockSettingsSlotRegistered = true
    setup([])
    expect(screen.queryByTestId('evaluation-settings')).not.toBeInTheDocument()
  })
})

describe('evaluation-methods edit hook', () => {
  afterEach(() => _resetWizardEvaluationEditHook())

  it('adds the hook partial to the same update when the user changes the methods', () => {
    const hook = jest.fn((data: Record<string, any>) => ({
      edited: (data.evaluationConfigs as EvaluationConfig[]).length,
    }))
    registerWizardEvaluationEditHook(hook)
    const onWizardChange = jest.fn()
    const { onEvaluationConfigsChange } = setup(JUDGE_PAIR, {
      wizardData: { evaluationConfigs: JUDGE_PAIR, other: 1 },
      onWizardChange,
    })
    openWizardMetricGroups()
    // Unchecking the metric removes its whole group of configs.
    fireEvent.click(
      within(
        screen.getByTestId(`wizard-metric-${JUDGE_PAIR[0].metric}`),
      ).getByRole('checkbox'),
    )
    expect(hook).toHaveBeenCalledWith({ evaluationConfigs: [], other: 1 })
    expect(onWizardChange).toHaveBeenCalledWith({
      edited: 0,
      evaluationConfigs: [],
    })
    expect(onEvaluationConfigsChange).not.toHaveBeenCalled()
  })

  it('stays a plain config change without a hook, or when the hook returns null', () => {
    const onWizardChange = jest.fn()
    const first = setup(JUDGE_PAIR, {
      wizardData: { evaluationConfigs: JUDGE_PAIR },
      onWizardChange,
    })
    openWizardMetricGroups()
    fireEvent.click(
      within(
        screen.getByTestId(`wizard-metric-${JUDGE_PAIR[0].metric}`),
      ).getByRole('checkbox'),
    )
    expect(first.onEvaluationConfigsChange).toHaveBeenCalledWith([])
    first.unmount()

    registerWizardEvaluationEditHook(() => null)
    const second = setup(JUDGE_PAIR, {
      wizardData: { evaluationConfigs: JUDGE_PAIR },
      onWizardChange,
    })
    openWizardMetricGroups()
    fireEvent.click(
      within(
        screen.getByTestId(`wizard-metric-${JUDGE_PAIR[0].metric}`),
      ).getByRole('checkbox'),
    )
    expect(second.onEvaluationConfigsChange).toHaveBeenCalledWith([])
    expect(onWizardChange).not.toHaveBeenCalled()
  })
})

describe('evaluation presets slot (ProjectWizardEvaluationPresets)', () => {
  const onWizardChange = jest.fn()
  beforeEach(() => onWizardChange.mockClear())
  afterEach(() => {
    mockPresetsSlotRegistered = false
  })

  it('renders nothing extra in a community build (slot unregistered)', () => {
    setup([], { wizardData: { evaluationConfigs: [] }, onWizardChange })
    expect(screen.queryByTestId('evaluation-presets')).not.toBeInTheDocument()
  })

  it('mounts at the top of the step, right below its heading, with the wizard state', () => {
    mockPresetsSlotRegistered = true
    const { container } = setup(JUDGE_PAIR, {
      wizardData: { evaluationConfigs: JUDGE_PAIR },
      onWizardChange,
    })
    const presets = screen.getByTestId('evaluation-presets')
    expect(presets).toHaveAttribute('data-configs', String(JUDGE_PAIR.length))
    const heading = screen.getByText('projects.creation.wizard.step7.title')
    expect(heading.parentElement!.nextElementSibling).toBe(presets)
    expect(container.firstChild!.firstChild).toBe(heading.parentElement)

    fireEvent.click(screen.getByTestId('evaluation-presets-write'))
    expect(onWizardChange).toHaveBeenCalledWith({ evaluationConfigs: [] })
  })

  it('stays unmounted when the host does not pass the wizard state', () => {
    mockPresetsSlotRegistered = true
    setup([])
    expect(screen.queryByTestId('evaluation-presets')).not.toBeInTheDocument()
  })
})

describe('StepEvaluationMethods — stored fields spelled unlike the options', () => {
  // A preset stores the bare `loesung` and `task.musterloesung`; the pickers
  // offer `human:loesung`, `model:loesung` and the data column. The trigger
  // must name the option the stored value stands for, not a raw value that
  // matches none, and showing it must not rewrite the config.
  const bare = (metric: string): EvaluationConfig => ({
    id: `bare-${metric}`,
    metric,
    prediction_fields: ['loesung'],
    reference_fields: ['task.musterloesung'],
    enabled: true,
  })

  function pickers(metric: string) {
    expandMetric(metric)
    const panel = screen.getByTestId(`wizard-metric-config-${metric}-0`)
    const [prediction, reference] = within(panel).getAllByRole('combobox')
    return { prediction, reference }
  }

  it('shows a bare answer field as the human option for a judge that declares the human side', () => {
    const { onEvaluationConfigsChange } = setup([bare('answer_judge')])
    const { prediction, reference } = pickers('answer_judge')
    expect(prediction).toHaveValue('human:loesung')
    expect(reference).toHaveValue('musterloesung')
    expect(onEvaluationConfigsChange).not.toHaveBeenCalled()
  })

  it('shows a bare field as the model option for a metric that declares nothing', () => {
    setup([bare('rouge')])
    const { prediction, reference } = pickers('rouge')
    expect(prediction).toHaveValue('model:loesung')
    expect(reference).toHaveValue('musterloesung')
  })

  it('stores the picked option once the user picks one', () => {
    const { onEvaluationConfigsChange } = setup([bare('answer_judge')])
    const { prediction } = pickers('answer_judge')
    fireEvent.change(prediction, { target: { value: 'model:loesung' } })
    const configs = onEvaluationConfigsChange.mock.calls.at(-1)![0]
    expect(configs[0].prediction_fields).toEqual(['model:loesung'])
    expect(configs[0].reference_fields).toEqual(['task.musterloesung'])
  })
})

describe('StepEvaluationMethods - methods of the grading on submit', () => {
  it.each(['bertscore', 'semantic_similarity'])(
    'marks %s as batch only: it never runs on submit',
    (metric) => {
      // metric_filters.BATCH_ONLY_METRICS: the semantic metrics run in batch
      // evaluation only.
      setup([], { immediateEvaluationEnabled: true })
      expect(screen.getByTestId(`metric-batch-only-${metric}`)).toHaveAttribute(
        'title',
        'projects.creation.wizard.step7.batchOnlyHint',
      )
    },
  )

  it.each(['factcc', 'qags', 'coherence'])(
    'does not offer the withdrawn %s at all',
    (metric) => {
      setup([], { immediateEvaluationEnabled: true })
      expect(screen.queryByTestId(`wizard-metric-${metric}`)).toBeNull()
      expect(screen.queryByTestId(`metric-batch-only-${metric}`)).toBeNull()
    },
  )

  it('marks no metric without immediate evaluation, and no lexical one with it', () => {
    const without = setup([], { immediateEvaluationEnabled: false })
    expect(screen.queryByTestId('metric-batch-only-bertscore')).toBeNull()
    without.unmount()
    setup([], { immediateEvaluationEnabled: true })
    expect(screen.getByTestId('wizard-metric-bleu')).toBeInTheDocument()
    expect(screen.queryByTestId('metric-batch-only-bleu')).toBeNull()
  })

  it('marks corpus-based MoverScore as batch only and says why', () => {
    // Zhao et al. (2019) weight tokens by IDF over many answers, which a
    // single submission cannot provide (metric_filters.BATCH_ONLY_METRICS).
    setup([], { immediateEvaluationEnabled: true })
    expect(
      screen.getByTestId('metric-batch-only-moverscore'),
    ).toBeInTheDocument()
    expect(
      screen.getByTestId('wizard-metric-moverscore').parentElement,
    ).toHaveTextContent(/batch evaluation only/i)
  })

  it('still marks a metric registered as never graded on submit', () => {
    registerMetric('teacher_only_judge', {
      name: 'teacher_only_judge',
      display_name: 'Teacher Only Judge',
      description: 'Graded on the teacher run',
      category: 'Answer Judges',
      status: 'stable',
      supports_parameters: false,
      immediate_eligible: false,
    })
    registerMetricGroup({
      name: 'Answer Judges',
      description: 'Registered by an overlay',
      metrics: ['teacher_only_judge'],
    })
    setup([], { immediateEvaluationEnabled: true })
    expect(
      screen.getByTestId('metric-batch-only-teacher_only_judge'),
    ).toBeInTheDocument()
  })

  it('shows no batch-only badge while the grading on submit is off', () => {
    registerMetric('teacher_only_judge', {
      name: 'teacher_only_judge',
      display_name: 'Teacher Only Judge',
      description: 'Graded on the teacher run',
      category: 'Answer Judges',
      status: 'stable',
      supports_parameters: false,
      immediate_eligible: false,
    })
    registerMetricGroup({
      name: 'Answer Judges',
      description: 'Registered by an overlay',
      metrics: ['teacher_only_judge'],
    })
    setup([], { immediateEvaluationEnabled: false })
    expect(
      screen.queryByTestId('metric-batch-only-teacher_only_judge'),
    ).toBeNull()
  })
})

describe('StepEvaluationMethods: collapsed metric groups', () => {
  it('starts with every group collapsed and counts its chosen metrics', () => {
    render(
      <StepEvaluationMethods
        evaluationConfigs={JUDGE_PAIR}
        onEvaluationConfigsChange={jest.fn()}
        immediateEvaluationEnabled={false}
        onImmediateEvaluationChange={jest.fn()}
        annotationFields={[{ name: 'loesung', type: 'TextArea' } as any]}
        dataColumns={['musterloesung']}
        selectedModelIds={[]}
      />,
    )
    const toggles = screen.getAllByTestId(/^wizard-metric-group-.*-toggle$/)
    expect(toggles.length).toBeGreaterThan(1)
    for (const toggle of toggles) {
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
    }
    // No metric row is rendered while its group is closed.
    expect(screen.queryAllByTestId(/^wizard-metric-(?!group-)/)).toHaveLength(0)
    // The judge pair's group names its selection in the header.
    expect(
      toggles.filter((t) =>
        t.textContent?.includes('projects.creation.wizard.step7.groupSelected'),
      ),
    ).toHaveLength(1)
  })

  it('shows the metric rows of a group once it is opened', () => {
    render(
      <StepEvaluationMethods
        evaluationConfigs={[]}
        onEvaluationConfigsChange={jest.fn()}
        immediateEvaluationEnabled={false}
        onImmediateEvaluationChange={jest.fn()}
        annotationFields={[{ name: 'loesung', type: 'TextArea' } as any]}
        dataColumns={['musterloesung']}
        selectedModelIds={[]}
      />,
    )
    expect(screen.queryByTestId('wizard-metric-rouge')).not.toBeInTheDocument()
    openWizardMetricGroups()
    expect(screen.getByTestId('wizard-metric-rouge')).toBeInTheDocument()
  })

  it('shows no hint under the immediate evaluation toggle', () => {
    setup([])
    expect(
      screen.queryByText(
        'projects.creation.wizard.step7.immediateEvaluationHint',
      ),
    ).not.toBeInTheDocument()
    expect(
      screen.getByLabelText(
        'projects.creation.wizard.step7.immediateEvaluation',
      ),
    ).toBe(screen.getByTestId('wizard-immediate-evaluation'))
  })

  const human = (metric: string) =>
    ({
      id: `cfg-${metric}`,
      metric,
      display_name: metric,
      metric_parameters: {},
      prediction_fields: [],
      reference_fields: [],
      enabled: true,
    }) as any

  it('hides and switches off immediate evaluation under human grading alone', () => {
    const onImmediate = jest.fn()
    render(
      <StepEvaluationMethods
        evaluationConfigs={[human('korrektur_frei')]}
        onEvaluationConfigsChange={jest.fn()}
        immediateEvaluationEnabled
        onImmediateEvaluationChange={onImmediate}
        annotationFields={[{ name: 'loesung', type: 'TextArea' } as any]}
        dataColumns={['musterloesung']}
        selectedModelIds={[]}
      />,
    )
    expect(
      screen.queryByTestId('wizard-immediate-evaluation'),
    ).not.toBeInTheDocument()
    expect(onImmediate).toHaveBeenCalledWith(false)
  })

  it('keeps immediate evaluation once an automatic method is chosen', () => {
    render(
      <StepEvaluationMethods
        evaluationConfigs={[
          human('korrektur_custom'),
          human('llm_judge_rubric'),
        ]}
        onEvaluationConfigsChange={jest.fn()}
        immediateEvaluationEnabled={false}
        onImmediateEvaluationChange={jest.fn()}
        annotationFields={[{ name: 'loesung', type: 'TextArea' } as any]}
        dataColumns={['musterloesung']}
        selectedModelIds={[]}
      />,
    )
    expect(
      screen.getByTestId('wizard-immediate-evaluation'),
    ).toBeInTheDocument()
  })
})
