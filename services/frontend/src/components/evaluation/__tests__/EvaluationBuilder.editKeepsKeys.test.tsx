/**
 * Saving an edited method keeps every key the editor does not own. The exam
 * tier tag `variant` (free/paid) pairs two judges into one method; losing it
 * on an edit turned the pair into two methods that both grade on submit.
 *
 * @jest-environment jsdom
 */

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import { registerMetric, registerMetricGroup } from '@/lib/api/evaluation-types'
import {
  type MetricEditorProps,
  registerMetricEditor,
} from '@/lib/extensions/metricEditors'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { EvaluationBuilder } from '../EvaluationBuilder'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

jest.mock('@/hooks/useModels', () => ({
  useModels: () => ({ models: [], loading: false }),
}))

jest.mock('@/lib/api', () => ({
  api: {
    get: jest.fn().mockResolvedValue({ data: {} }),
    post: jest.fn().mockResolvedValue({ data: {} }),
  },
}))

const METRIC = 'keeps_keys_metric'

const availableFields = {
  model_response_fields: ['model_answer'],
  human_annotation_fields: [],
  all_fields: ['model_answer', 'reference'],
  reference_fields: ['reference'],
}

type StoredConfig = EvaluationConfig & { extension_field?: string }

const pairMember = (id: string, variant: 'free' | 'paid'): StoredConfig => ({
  id,
  metric: METRIC,
  display_name: id,
  metric_parameters: { judge_model: `${variant}-model` },
  prediction_fields: ['model_answer'],
  reference_fields: ['reference'],
  enabled: true,
  variant,
  extension_field: `kept-${id}`,
  created_at: '2026-01-01T00:00:00.000Z',
})

// The editor changes one parameter, standing in for any edit a teacher makes.
function ModelEditor({ onChange }: MetricEditorProps) {
  return (
    <button onClick={() => onChange({ judge_model: 'edited-model' })}>
      change-model
    </button>
  )
}

beforeAll(() => {
  registerMetric(METRIC, {
    description: 'edit keeps keys test metric',
    category: 'extended',
    supports_parameters: true,
    display_name: 'Keeps Keys',
  } as any)
  registerMetricGroup({
    name: 'Edit Keeps Keys Tests',
    description: 'Test-only extension metric',
    metrics: [METRIC],
  } as any)
  registerMetricEditor(METRIC, ModelEditor)
})

// Holds the list in state like the project settings page, so a second edit
// sees what the first one saved.
function setup() {
  const onSaved = jest.fn()
  function Host() {
    const [evaluations, setEvaluations] = useState<EvaluationConfig[]>([
      pairMember('judge-free', 'free'),
      pairMember('judge-paid', 'paid'),
    ])
    return (
      <EvaluationBuilder
        projectId="p1"
        availableFields={availableFields}
        evaluations={evaluations}
        onEvaluationsChange={(next) => {
          onSaved(next)
          setEvaluations(next)
        }}
      />
    )
  }
  render(<Host />)
  const savedList = (): StoredConfig[] => onSaved.mock.calls.at(-1)[0]
  return { savedList }
}

describe('editing a method keeps the keys the editor does not own', () => {
  it('keeps variant and unknown keys on both members of a free/paid pair', async () => {
    const user = userEvent.setup()
    const { savedList } = setup()

    for (const index of [0, 1]) {
      await user.click(screen.getAllByTestId('evaluation-method-edit')[index])
      await user.click(screen.getByText('change-model'))
      await user.click(screen.getByTestId('wizard-save-early-button'))
    }

    const saved = savedList()
    expect(saved.map((c) => c.id)).toEqual(['judge-free', 'judge-paid'])
    for (const [config, variant] of [
      [saved[0], 'free'],
      [saved[1], 'paid'],
    ] as const) {
      expect(config.variant).toBe(variant)
      expect(config.extension_field).toBe(`kept-${config.id}`)
      expect(config.created_at).toBe('2026-01-01T00:00:00.000Z')
      expect(config.metric_parameters).toEqual({ judge_model: 'edited-model' })
    }
  })

  it('adds a new method without a variant', async () => {
    const user = userEvent.setup()
    const { savedList } = setup()

    await user.click(screen.getByTestId('add-evaluation-button'))
    await user.click(screen.getByTestId(`metric-button-${METRIC}`))
    await user.click(screen.getByTestId('wizard-next-button'))
    // The wizard's field options, not the method rows' enable switches.
    await user.click(screen.getByRole('checkbox', { name: /model_answer/ }))
    await user.click(screen.getByTestId('wizard-next-button'))
    await user.click(screen.getByRole('checkbox', { name: /reference/ }))
    await user.click(screen.getByTestId('wizard-save-early-button'))

    const saved = savedList()
    expect(saved).toHaveLength(3)
    const added = saved[2]
    expect(added.metric).toBe(METRIC)
    expect(added).not.toHaveProperty('variant')
    expect(added).not.toHaveProperty('extension_field')
    expect(saved[0]).toEqual(pairMember('judge-free', 'free'))
    expect(saved[1]).toEqual(pairMember('judge-paid', 'paid'))
  })
})
