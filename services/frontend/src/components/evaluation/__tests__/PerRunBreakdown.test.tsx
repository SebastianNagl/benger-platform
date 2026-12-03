/**
 * @jest-environment jsdom
 *
 * Tests for PerRunBreakdown — the per-judge_run table on the eval detail
 * page (multi-run feature, migration 042).
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'
import { PerRunBreakdown, type PerRunRow } from '../PerRunBreakdown'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

const sampleRows: PerRunRow[] = [
  {
    target_model_id: 'gpt-5.4',
    judge_model_id: 'gpt-4o',
    run_index: 0,
    judge_run_id: 'jr-1',
    status: 'completed',
    samples_evaluated: 13,
    mean_score: null,
  },
  {
    target_model_id: 'gpt-5.4',
    judge_model_id: 'gpt-4o-mini',
    run_index: 0,
    judge_run_id: 'jr-2',
    status: 'completed',
    samples_evaluated: 13,
    mean_score: null,
  },
  {
    target_model_id: 'gpt-5.4',
    judge_model_id: 'gpt-4o-mini',
    run_index: 1,
    judge_run_id: 'jr-3',
    status: 'failed',
    samples_evaluated: 0,
    mean_score: null,
  },
]

describe('PerRunBreakdown', () => {
  it('renders one row per (judge_model, run_index)', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    // Three judge_run rows
    const dataRows = document.querySelectorAll('tbody tr')
    expect(dataRows.length).toBe(3)
  })

  it('names custom judge and target models, with the id as tooltip', () => {
    const judge = 'custom-0d4c2f1e-8b7a-4c3d-9e2f-1a2b3c4d5e6f'
    render(
      <PerRunBreakdown
        rows={[
          {
            ...sampleRows[0],
            target_model_id: 'custom-target-0001',
            target_model_name: 'Target model',
            judge_model_id: judge,
            judge_model_name: 'Exam judge',
          },
        ]}
        metric="llm_judge_falloesung"
      />,
    )
    expect(screen.getByTestId('per-run-judge')).toHaveTextContent('Exam judge')
    expect(screen.getByTestId('per-run-judge')).toHaveAttribute('title', judge)
    expect(screen.getByText('Target model')).toHaveAttribute(
      'title',
      'custom-target-0001',
    )
    expect(screen.queryByText(judge)).toBeNull()
  })

  it('shows judge model id and run_index in correct columns', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    expect(screen.getAllByText(/gpt-4o-mini/).length).toBe(2)
    expect(screen.getByText('gpt-4o')).toBeInTheDocument()
  })

  it('renders status badges with correct text', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    const completed = screen.getAllByText('Abgeschlossen')
    expect(completed.length).toBe(2)
    expect(screen.getByText('Fehlgeschlagen')).toBeInTheDocument()
  })

  it('shows sample counts when available', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    expect(screen.getAllByText('13').length).toBeGreaterThanOrEqual(2)
  })

  it('shows em-dash placeholder when mean_score is null', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    // mean_score is null on every row → 3 em-dashes for that column
    const cells = document.querySelectorAll('td')
    const dashCount = Array.from(cells).filter(
      (c) => c.textContent?.trim() === '—',
    ).length
    expect(dashCount).toBeGreaterThanOrEqual(3)
  })

  it('shows empty-state hint when rows is empty', () => {
    render(
      <PerRunBreakdown
        rows={[]}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    expect(screen.getByText(/Keine Lauf-Daten/i)).toBeInTheDocument()
  })

  it('renders deterministic ordering by judge_model then run_index', () => {
    const shuffled = [...sampleRows].reverse()
    render(
      <PerRunBreakdown
        rows={shuffled}
        metric="llm_judge_falloesung"
        showTargetModel={false}
      />,
    )
    const rows = document.querySelectorAll('tbody tr')
    // First row should be gpt-4o (alphabetically before gpt-4o-mini)
    expect(rows[0].textContent).toContain('gpt-4o')
    expect(rows[0].textContent).not.toContain('gpt-4o-mini')
  })

  it('shows target_model column when showTargetModel=true', () => {
    render(
      <PerRunBreakdown
        rows={sampleRows}
        metric="llm_judge_falloesung"
        showTargetModel={true}
      />,
    )
    const headers = Array.from(document.querySelectorAll('thead th')).map(
      (th) => th.textContent?.trim(),
    )
    // 6 columns: target, judge, run#, samples, mean, status
    expect(headers.length).toBe(6)
  })
})

describe('PerRunBreakdown labels', () => {
  it('names the mean column by the metric label and keeps unknown statuses as stored', () => {
    const t = jest.fn((key: string, vars?: any) =>
      key === 'eval.perRun.meanScore' ? `Mittelwert ${vars?.metric}` : key,
    )
    const i18n = jest.requireMock('@/contexts/I18nContext')
    const original = i18n.useI18n
    i18n.useI18n = () => ({ t })
    try {
      render(
        <PerRunBreakdown
          rows={[{ ...sampleRows[0], status: 'archived' }]}
          metric="llm_judge_rubric"
          metricLabel="Bewertungsbogen (LLM Judge)"
          showTargetModel={false}
        />,
      )
    } finally {
      i18n.useI18n = original
    }
    expect(
      screen.getByText('Mittelwert Bewertungsbogen (LLM Judge)'),
    ).toBeInTheDocument()
    expect(screen.getByText('archived')).toBeInTheDocument()
  })
})

describe('PerRunBreakdown mixed metrics', () => {
  const mixedRows: PerRunRow[] = [
    {
      config_id: 'cfg-free',
      target_model_id: 'gpt-5.4',
      judge_model_id: 'gpt-5-mini',
      run_index: 0,
      judge_run_id: 'jr-1',
      status: 'completed',
      samples_evaluated: 1,
      mean_score: 0.85,
      metric: 'exact_match',
      metric_label: 'Exact Match',
    },
    {
      config_id: 'cfg-paid',
      target_model_id: 'gpt-5.4',
      judge_model_id: 'gpt-5.4-mini',
      run_index: 0,
      judge_run_id: 'jr-2',
      status: 'completed',
      samples_evaluated: 1,
      mean_score: 0.7,
      metric: 'f1_score',
      metric_label: 'F1',
    },
  ]

  it('names the metric per row and keeps the header generic when rows differ', () => {
    render(
      <PerRunBreakdown
        rows={mixedRows}
        metric="exact_match"
        metricLabel="Exact Match"
        showTargetModel={false}
      />,
    )
    expect(screen.getByText('Mittelwert')).toBeInTheDocument()
    expect(screen.queryByText('Mittelwert Exact Match')).not.toBeInTheDocument()
    expect(screen.getByText('(Exact Match)')).toBeInTheDocument()
    expect(screen.getByText('(F1)')).toBeInTheDocument()
  })

  it('keeps the metric in the header when every row shares it', () => {
    render(
      <PerRunBreakdown
        rows={mixedRows.map((row) => ({ ...row, metric: 'exact_match' }))}
        metric="exact_match"
        metricLabel="Exact Match"
        showTargetModel={false}
      />,
    )
    expect(screen.getByText('Mittelwert Exact Match')).toBeInTheDocument()
    expect(screen.queryByText('(Exact Match)')).not.toBeInTheDocument()
  })
})
