/**
 * The METEOR sliders show the saved alpha, beta and gamma, including 0. The
 * worker passes the saved values to NLTK, so a slider that falls back to the
 * default for a saved 0 would show one setting while the run uses another.
 *
 * @jest-environment jsdom
 */

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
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

const availableFields = {
  model_response_fields: ['model_answer'],
  human_annotation_fields: [],
  all_fields: ['model_answer', 'reference'],
  reference_fields: ['reference'],
}

const meteorConfig = (
  metric_parameters: Record<string, number>,
): EvaluationConfig => ({
  id: 'meteor-1',
  metric: 'meteor',
  display_name: 'METEOR',
  metric_parameters,
  prediction_fields: ['model_answer'],
  reference_fields: ['reference'],
  enabled: true,
})

async function openSavedMeteor(metric_parameters: Record<string, number>) {
  const onEvaluationsChange = jest.fn()
  render(
    <EvaluationBuilder
      projectId="p1"
      availableFields={availableFields}
      evaluations={[meteorConfig(metric_parameters)]}
      onEvaluationsChange={onEvaluationsChange}
    />,
  )
  const user = userEvent.setup()
  await user.click(screen.getByTestId('evaluation-method-edit'))
  return { user, onEvaluationsChange }
}

const sliderValues = () =>
  screen.getAllByRole('slider').map((s) => (s as HTMLInputElement).value)

describe('METEOR parameter sliders', () => {
  it('show a saved value of 0 for alpha, beta and gamma', async () => {
    await openSavedMeteor({ alpha: 0, beta: 0, gamma: 0 })

    expect(sliderValues()).toEqual(['0', '0', '0'])
    for (const name of ['alpha', 'beta', 'gamma']) {
      expect(
        screen.getByText(`evaluation.metricParams.meteor.${name}: 0`),
      ).toBeInTheDocument()
    }
  })

  it('keep the saved zeros when the edit is saved unchanged', async () => {
    const { user, onEvaluationsChange } = await openSavedMeteor({
      alpha: 0,
      beta: 0,
      gamma: 0,
    })
    await user.click(screen.getByTestId('wizard-save-early-button'))

    const saved = onEvaluationsChange.mock.calls.at(-1)[0]
    expect(saved[0].metric_parameters).toEqual({ alpha: 0, beta: 0, gamma: 0 })
  })

  it('show the NLTK defaults when nothing is saved', async () => {
    await openSavedMeteor({})

    expect(sliderValues()).toEqual(['0.9', '3', '0.5'])
  })
})
