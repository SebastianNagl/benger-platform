/**
 * @jest-environment jsdom
 *
 * The verdict badge of a result in the details modal's "Evaluierungsergebnisse"
 * tab, with the real catalog: a grading that ran and did not pass reads
 * "Nicht bestanden" (it is a grade, not a technical failure), a row whose
 * judge call errored reads "Fehler", a passed one "Bestanden".
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

let mockLocale: 'de' | 'en' | 'fr' = 'de'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)

import { ResultsTabs } from '../ResultsTabs'
import type { EvaluationDetailData } from '../types'

function row(id: string, passed: boolean | null) {
  return {
    id,
    evaluation_id: 'ev1',
    field_name: `llm_judge_rubric-${id}|answer|reference`,
    answer_type: 'text',
    ground_truth: null,
    prediction: null,
    metrics: { llm_judge_rubric: 0.33 },
    passed: passed as boolean,
  }
}

function renderTab() {
  const evaluationData: EvaluationDetailData = {
    task_id: 't1',
    model_id: 'm1',
    results: [row('ok', true), row('graded', false), row('errored', null)],
    total_count: 3,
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
})
