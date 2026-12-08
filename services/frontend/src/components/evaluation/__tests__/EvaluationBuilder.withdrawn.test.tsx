/**
 * A saved config of a withdrawn metric (FactCC, QAGS, Coherence) stays in the
 * project's evaluation setup, but the run endpoint and the worker skip it.
 * The setup must say so, so the screen and the execution agree, and the
 * metric is offered nowhere for new configs.
 *
 * @jest-environment jsdom
 */

import { render, screen, within } from '@testing-library/react'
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
    get: jest.fn().mockResolvedValue({ data: [] }),
    post: jest.fn().mockResolvedValue({ data: {} }),
  },
}))

jest.mock('../EvaluationControlModal', () => ({
  EvaluationControlModal: () => null,
}))

const config = (id: string, metric: string) => ({
  id,
  metric,
  display_name: '',
  prediction_fields: ['model_answer'],
  reference_fields: ['reference'],
  metric_parameters: {},
  enabled: true,
})

const props = {
  projectId: 'p1',
  availableFields: {
    model_response_fields: ['model_answer'],
    human_annotation_fields: [],
    all_fields: ['model_answer', 'reference'],
    reference_fields: ['reference'],
  },
  onEvaluationsChange: jest.fn(),
  onSave: jest.fn(),
  saving: false,
}

describe('EvaluationBuilder withdrawn metrics', () => {
  it.each(['factcc', 'qags', 'coherence'])(
    'marks a saved %s config as no longer running and offers no edit',
    (metric) => {
      render(
        <EvaluationBuilder
          {...props}
          evaluations={[config('w', metric), config('b', 'bertscore')]}
        />,
      )
      const [withdrawnRow, bertRow] = screen.getAllByTestId(
        'evaluation-method-row',
      )
      const badge = within(withdrawnRow).getByTestId(
        `metric-withdrawn-${metric}`,
      )
      expect(badge).toHaveTextContent('evaluationBuilder.list.withdrawn')
      expect(badge).toHaveAttribute(
        'title',
        'evaluationBuilder.list.withdrawnHint',
      )
      expect(
        within(withdrawnRow).queryByTestId('evaluation-method-edit'),
      ).toBeNull()
      // It can still be removed.
      expect(
        within(withdrawnRow).getByTestId('evaluation-method-delete'),
      ).toBeInTheDocument()
      // A computed metric's row has neither the badge nor a missing edit.
      expect(
        within(bertRow).queryByTestId('metric-withdrawn-bertscore'),
      ).toBeNull()
      expect(
        within(bertRow).getByTestId('evaluation-method-edit'),
      ).toBeInTheDocument()
    },
  )
})
