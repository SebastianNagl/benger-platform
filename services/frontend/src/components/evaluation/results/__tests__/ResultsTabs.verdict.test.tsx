/**
 * @jest-environment jsdom
 *
 * The verdict badge of a result in the details modal's "Evaluierungsergebnisse"
 * tab, with the real catalog: a grading that ran and did not pass reads
 * "Nicht bestanden" (it is a grade, not a technical failure), a row whose
 * judge call errored reads "Fehler", a passed one "Bestanden", and a score of
 * a metric without a pass rule (BERTScore, SummaC-ZS, ...) carries none.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen, within } from '@testing-library/react'

let mockLocale: 'de' | 'en' | 'fr' = 'de'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)

import { ResultsTabs } from '../ResultsTabs'
import type { EvaluationDetailData } from '../types'

function row(
  id: string,
  passed: boolean | null,
  extra: Partial<EvaluationDetailData['results'][number]> = {},
) {
  return {
    id,
    evaluation_id: 'ev1',
    field_name: `llm_judge_rubric-${id}|answer|reference`,
    answer_type: 'text',
    ground_truth: null,
    prediction: null,
    metrics: { llm_judge_rubric: 0.33 } as Record<string, any>,
    passed: passed as boolean,
    ...extra,
  }
}

const DEFAULT_ROWS = [
  row('ok', true),
  row('graded', false),
  row('errored', null, { error_message: 'Judge call failed' }),
]

function renderTab(results = DEFAULT_ROWS) {
  const evaluationData: EvaluationDetailData = {
    task_id: 't1',
    model_id: 'm1',
    results,
    total_count: results.length,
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
    />,
  )
}

describe('ResultsTabs verdict badge', () => {
  afterEach(() => {
    mockLocale = 'de'
  })

  it('labels a graded row that did not pass as not passed, never as failed', () => {
    renderTab()
    expect(screen.getByText('Bestanden')).toBeInTheDocument()
    expect(screen.getByText('Nicht bestanden')).toBeInTheDocument()
    expect(screen.getByText('Fehler')).toBeInTheDocument()
    expect(screen.queryByText('Fehlgeschlagen')).not.toBeInTheDocument()
  })

  it.each([
    ['en', 'Not passed', 'Failed'],
    ['fr', 'Non réussi', 'Échoué'],
  ] as const)('says the same in %s', (locale, notPassed, failed) => {
    mockLocale = locale
    renderTab()
    expect(screen.getByText(notPassed)).toBeInTheDocument()
    expect(screen.queryByText(failed)).not.toBeInTheDocument()
  })

  it('gives a score without a pass rule no verdict and shows its number', () => {
    renderTab([
      row('summac', null, {
        metrics: {
          summac_zs: {
            error: null,
            value: -0.193,
            method: 'summac_zs',
            details: { model: 'mDeBERTa', truncated_pairs: 0 },
          },
        },
      }),
    ])
    expect(screen.queryByText('Fehler')).not.toBeInTheDocument()
    expect(screen.queryByText('Bestanden')).not.toBeInTheDocument()
    expect(screen.queryByText('Nicht bestanden')).not.toBeInTheDocument()
    // The tile shows the score, not the stored result object.
    expect(screen.getByText('summac_zs:').parentElement).toHaveTextContent(
      /^summac_zs:-0,193$/,
    )
    // The details are one click away, closed by default.
    const details = screen.getByTestId('metric-details-summac_zs')
    expect(within(details).queryByText(/mDeBERTa/)).not.toBeInTheDocument()
    fireEvent.click(within(details).getByText('Details: summac_zs'))
    expect(within(details).getByText(/mDeBERTa/)).toBeInTheDocument()
  })

  it('reads an error kept in the metric result as an error', () => {
    renderTab([
      row('judge', null, {
        metrics: {
          llm_judge_custom: { error: 'Error code: 429', value: null },
        },
      }),
    ])
    expect(screen.getByText('Fehler')).toBeInTheDocument()
  })
})
