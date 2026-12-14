/**
 * @jest-environment jsdom
 *
 * The "Evaluierungsergebnisse" tab of the details modal shows a judge row's
 * whole answer and reference: a long one starts clamped with "Mehr anzeigen"
 * under it instead of being printed as a cut copy without any control.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => 'de'),
)

import { ResultsTabs } from '../ResultsTabs'
import type { EvaluationDetailData } from '../types'

const ANSWER =
  'Gutachten. ' + 'Der Verweis war rechtmäßig, weil A handelte. '.repeat(130)
const MUSTER =
  'Musterlösung. ' + 'X ist strafbar gemäß § 223 StGB. '.repeat(600)

function renderTab(
  flags: { prediction_cut?: boolean; ground_truth_cut?: boolean } = {},
  onOpenGeneration?: () => void,
) {
  const evaluationData: EvaluationDetailData = {
    task_id: 't1',
    model_id: 'm1',
    results: [
      {
        id: 'judge',
        evaluation_id: 'ev1',
        field_name: 'cfg|__all_model__|task.musterloesung',
        answer_type: 'text',
        ground_truth: MUSTER,
        prediction: ANSWER,
        metrics: { llm_judge_falloesung: 0.39 },
        passed: true,
        ...flags,
      },
    ],
    total_count: 1,
  }
  return render(
    <ResultsTabs
      activeTab="evaluation"
      annotationData={null}
      generationData={null}
      evaluationData={evaluationData}
      annotationLoading={false}
      generationLoading={false}
      evaluationLoading={false}
      selectedStructureIndex={0}
      setSelectedStructureIndex={() => {}}
      onOpenGeneration={onOpenGeneration}
    />,
  )
}

describe('ResultsTabs full answer and reference', () => {
  it('shows the whole texts, clamped, with a toggle that opens them', () => {
    renderTab()
    const prediction = screen.getByTestId('results-prediction')
    const reference = screen.getByTestId('results-ground-truth')
    expect(prediction.firstElementChild?.textContent).toBe(ANSWER)
    expect(reference.firstElementChild?.textContent).toBe(MUSTER)
    expect(prediction).toHaveAttribute('data-clamped', 'true')

    fireEvent.click(screen.getByTestId('results-prediction-toggle'))
    expect(prediction).toHaveAttribute('data-clamped', 'false')
    expect(screen.getByTestId('results-prediction-toggle')).toHaveTextContent(
      'Weniger anzeigen',
    )
  })

  it('shows no cut marker for texts shown in full', () => {
    renderTab()
    expect(screen.queryByTestId('results-prediction-cut')).toBeNull()
    expect(screen.queryByTestId('results-ground-truth-cut')).toBeNull()
  })

  it('marks a kept cut copy and opens the generation from the prediction', () => {
    const open = jest.fn()
    renderTab({ prediction_cut: true, ground_truth_cut: true }, open)
    expect(screen.getByTestId('results-prediction-cut')).toHaveTextContent(
      'gekürzt',
    )
    expect(screen.getByTestId('results-ground-truth-cut')).toHaveTextContent(
      'gekürzt',
    )
    expect(screen.queryByTestId('results-ground-truth-cut-open')).toBeNull()
    fireEvent.click(screen.getByTestId('results-prediction-cut-open'))
    expect(open).toHaveBeenCalledTimes(1)
  })
})
