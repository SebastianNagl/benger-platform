/**
 * @jest-environment jsdom
 *
 * The statistics view names the grading sheet behind a result: the
 * correlation matrix flags a cell whose methods were graded on different
 * sheets, the per-method-pair table names both sheets, and a judge agreement
 * split per generator names its sheet.
 */
import '@testing-library/jest-dom'
import { render, screen, within } from '@testing-library/react'

let mockLocale: 'de' | 'en' | 'fr' = 'en'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)
jest.mock('@/lib/featureFlags', () =>
  jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
)

import { setMockFeatureFlags } from '@/test-utils/featureFlagsMock'
import { StatisticalResultsPanel } from '../StatisticalResultsPanel'

const stat = { mean: 0.5, std: 0.1, ci_lower: 0.4, ci_upper: 0.6, n: 5 }
const luna = { key: 'custom-luna', label: 'GPT-6 Luna', n: 5 }
const qwen = { key: 'custom-qwen', label: 'Qwen 4', n: 5 }

const data = {
  aggregation: 'overall',
  metrics: { korrektur_custom: stat, llm_judge_rubric: stat },
  correlations: {
    korrektur_custom: { korrektur_custom: 1, llm_judge_rubric: 0.42 },
    llm_judge_rubric: { korrektur_custom: 0.42, llm_judge_rubric: 1 },
  },
  correlation_cross_sheet: {
    korrektur_custom: { llm_judge_rubric: true },
    llm_judge_rubric: { korrektur_custom: true },
  },
  correlation_pairs: [
    {
      config_a: 'cfg-human',
      metric_a: 'korrektur_custom',
      config_b: 'cfg-luna',
      metric_b: 'llm_judge_rubric',
      r: 0.97,
      n: 5,
      sheets_a: [luna],
      sheets_b: [luna],
      cross_sheet: false,
    },
    {
      config_a: 'cfg-human',
      metric_a: 'korrektur_custom',
      config_b: 'cfg-qwen',
      metric_b: 'llm_judge_rubric',
      r: 0.12,
      n: 5,
      sheets_a: [luna],
      sheets_b: [qwen],
      cross_sheet: true,
    },
  ],
}

beforeEach(() => {
  mockLocale = 'en'
})

describe('correlation across grading sheets', () => {
  it('marks a matrix cell that compares different sheets and says why', () => {
    render(<StatisticalResultsPanel data={data} />)
    const flagged = document.querySelectorAll('[data-cross-sheet="true"]')
    expect(flagged).toHaveLength(2)
    expect(flagged[0]).toHaveTextContent('0.42*')
    expect(flagged[0]).toHaveAttribute(
      'title',
      expect.stringContaining('different grading sheets'),
    )
    expect(
      screen.getByTestId('correlation-cross-sheet-note'),
    ).toBeInTheDocument()
  })

  it('marks a cell left empty because its only method pairs are cross-sheet', () => {
    render(
      <StatisticalResultsPanel
        data={{
          ...data,
          correlations: {
            korrektur_custom: { korrektur_custom: 1, llm_judge_rubric: null },
            llm_judge_rubric: { korrektur_custom: null, llm_judge_rubric: 1 },
          },
          correlation_pairs: [data.correlation_pairs[1]],
        }}
      />,
    )
    const flagged = document.querySelectorAll('[data-cross-sheet="true"]')
    expect(flagged).toHaveLength(2)
    expect(flagged[0]).toHaveTextContent('-*')
    expect(flagged[0]).toHaveAttribute(
      'title',
      expect.stringContaining('Only pairs of methods graded on different'),
    )
    expect(screen.getByTestId('correlation-cross-sheet-note')).toHaveTextContent(
      'table of method pairs',
    )
  })

  it('names both sheets per method pair and flags the cross-sheet pair', () => {
    render(<StatisticalResultsPanel data={data} />)
    const rows = within(screen.getByTestId('correlation-pairs')).getAllByTestId(
      'correlation-pair-row',
    )
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('Same grading sheet')
    expect(rows[0]).toHaveTextContent('0.97')
    expect(rows[1]).toHaveTextContent('GPT-6 Luna')
    expect(rows[1]).toHaveTextContent('Qwen 4')
    expect(rows[1]).toHaveTextContent('Different grading sheets')
  })

  it('shows neither the note nor the pair table for deterministic metrics', () => {
    render(
      <StatisticalResultsPanel
        data={{
          ...data,
          correlation_cross_sheet: undefined,
          correlation_pairs: [
            { ...data.correlation_pairs[0], sheets_a: [], sheets_b: [] },
          ],
        }}
      />,
    )
    expect(screen.queryByTestId('correlation-pairs')).toBeNull()
    expect(screen.queryByTestId('correlation-cross-sheet-note')).toBeNull()
  })

  it('is translated', () => {
    mockLocale = 'de'
    render(<StatisticalResultsPanel data={data} />)
    const rows = screen.getAllByTestId('correlation-pair-row')
    expect(rows[1]).toHaveTextContent('Verschiedene Bewertungsbögen')
  })
})

describe('judge agreement per generator', () => {
  it('names the sheet of a group and keeps the config in the label', () => {
    setMockFeatureFlags({ variant_experiments: true })
    render(
      <StatisticalResultsPanel
        data={{
          aggregation: 'model',
          metrics: {},
          judge_agreement_by_model_metric: {
            'model-a|cfg-1|llm_judge_rubric|sheet:custom-luna': {
              n_judges: 2,
              n_items: 2,
              pearson_r_pairwise: { 'judge-x__judge-y': 0.9 },
              sheets: [luna],
            },
            'model-a|cfg-1|llm_judge_rubric|sheet:custom-qwen': {
              n_judges: 2,
              n_items: 2,
              pearson_r_pairwise: { 'judge-x__judge-y': 0.4 },
              sheets: [qwen],
            },
          },
        }}
      />,
    )
    const rows = screen.getAllByTestId('judge-agreement-row')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('llm_judge_rubric · cfg-1')
    expect(rows[0]).not.toHaveTextContent('sheet:custom')
    expect(
      within(rows[0]).getByTestId('judge-agreement-sheet'),
    ).toHaveTextContent('Grading sheet: GPT-6 Luna')
    expect(
      within(rows[1]).getByTestId('judge-agreement-sheet'),
    ).toHaveTextContent('Grading sheet: Qwen 4')
  })

  it('labels the group of judgments with no recorded sheet', () => {
    setMockFeatureFlags({ variant_experiments: true })
    render(
      <StatisticalResultsPanel
        data={{
          aggregation: 'model',
          metrics: {},
          judge_agreement_by_model_metric: {
            'model-a|cfg-1|llm_judge_rubric|sheet:custom-luna': {
              n_judges: 2,
              n_items: 2,
              pearson_r_pairwise: { 'judge-x__judge-y': 0.9 },
              sheets: [luna],
            },
            'model-a|cfg-1|llm_judge_rubric|sheet:unknown': {
              n_judges: 2,
              n_items: 2,
              pearson_r_pairwise: { 'judge-x__judge-y': 0.4 },
              sheets: null,
            },
          },
        }}
      />,
    )
    const rows = screen.getAllByTestId('judge-agreement-row')
    expect(
      within(rows[1]).getByTestId('judge-agreement-sheet'),
    ).toHaveTextContent('unknown sheet')
  })
})
