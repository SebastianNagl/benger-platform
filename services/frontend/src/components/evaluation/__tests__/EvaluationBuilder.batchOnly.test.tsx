/**
 * A project that grades on submit lists which of its methods never run then
 * (the semantic metrics, metric_filters.BATCH_ONLY_METRICS), so the method
 * list says what the grading on submit executes. A withdrawn method runs
 * nowhere: it carries its withdrawn badge, not the batch-only one.
 *
 * @jest-environment jsdom
 */

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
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
    get: jest.fn().mockResolvedValue({ data: {} }),
    post: jest.fn().mockResolvedValue({ data: {} }),
  },
}))

const availableFields = {
  model_response_fields: ['model_answer'],
  human_annotation_fields: ['answer'],
  all_fields: ['model_answer', 'answer', 'reference'],
  reference_fields: ['reference'],
}

const config = (metric: string, enabled = true): EvaluationConfig => ({
  id: `${metric}-1`,
  metric,
  display_name: metric,
  metric_parameters: {},
  prediction_fields: ['human:answer'],
  reference_fields: ['reference'],
  enabled,
  created_at: '2026-01-01T00:00:00.000Z',
})

const rowOf = (metric: string) =>
  screen
    .getAllByTestId('evaluation-method-row')
    .find((row) => within(row).queryByText(metric))!

function renderList(immediateEvaluation: boolean, configs: EvaluationConfig[]) {
  return render(
    <EvaluationBuilder
      projectId="p1"
      availableFields={availableFields}
      evaluations={configs}
      onEvaluationsChange={jest.fn()}
      immediateEvaluation={immediateEvaluation}
    />,
  )
}

describe('EvaluationBuilder: methods that never run on submit', () => {
  const configs = [
    config('bleu'),
    config('bertscore'),
    config('semantic_similarity'),
    config('moverscore'),
    config('coherence'),
  ]

  it('marks the semantic methods batch only', () => {
    renderList(true, configs)
    for (const metric of ['bertscore', 'semantic_similarity', 'moverscore']) {
      const badge = within(rowOf(metric)).getByTestId(
        `metric-batch-only-${metric}`,
      )
      expect(badge).toHaveTextContent(
        'projects.creation.wizard.step7.batchOnly',
      )
      expect(badge).toHaveAttribute(
        'title',
        'projects.creation.wizard.step7.batchOnlyHint',
      )
    }
    expect(
      within(rowOf('bleu')).queryByTestId('metric-batch-only-bleu'),
    ).toBeNull()
    const coherence = rowOf('coherence')
    expect(
      within(coherence).queryByTestId('metric-batch-only-coherence'),
    ).toBeNull()
    expect(
      within(coherence).getByTestId('metric-withdrawn-coherence'),
    ).toBeInTheDocument()
  })

  it('marks nothing when the project does not grade on submit', () => {
    renderList(false, configs)
    expect(
      screen.queryByText('projects.creation.wizard.step7.batchOnly'),
    ).toBeNull()
  })

  it('leaves a disabled method unmarked: it runs nowhere', () => {
    renderList(true, [config('bertscore', false)])
    expect(screen.queryByTestId('metric-batch-only-bertscore')).toBeNull()
  })
})
