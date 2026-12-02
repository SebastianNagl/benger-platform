import { REPORT_SNAPSHOT_FIXTURE as FIX } from '@/lib/reports/fixture'
import type { ReportSnapshot } from '@/types/report'
import { render, screen, within } from '@testing-library/react'
import { t } from '../__mocks__/testUtils'
import { EvaluationSection } from '../EvaluationSection'

jest.mock('recharts', () => require('../__mocks__/testUtils').rechartsMock())

const registry = {
  llm_judge_falloesung: {
    display_name: 'Falllösung LLM Judge',
    display_scale: '0-100' as const,
  },
}

const luna = { key: 'custom-luna', label: 'GPT-6 Luna', n: 184 }
const qwen = { key: 'custom-qwen', label: 'Qwen 4', n: 420 }

function withSheets(over: Partial<ReportSnapshot> = {}): ReportSnapshot {
  return {
    ...FIX,
    configs: FIX.configs.map((c) =>
      c.id === 'cfg-korrektur'
        ? { ...c, sheets: [luna] }
        : c.id === 'cfg-judge-mini'
          ? { ...c, sheets: [qwen] }
          : c.id === 'cfg-judge-sonnet'
            ? { ...c, sheets: [luna] }
            : c,
    ),
    sheet_comparisons: [
      {
        human_config_id: 'cfg-korrektur',
        human_metric: 'korrektur_falloesung',
        method_config_id: 'cfg-judge-sonnet',
        method_metric: 'llm_judge_falloesung',
        human_sheets: [luna],
        method_sheets: [luna],
        cross_sheet: false,
      },
      {
        human_config_id: 'cfg-korrektur',
        human_metric: 'korrektur_falloesung',
        method_config_id: 'cfg-judge-mini',
        method_metric: 'llm_judge_falloesung',
        human_sheets: [luna],
        method_sheets: [qwen],
        cross_sheet: true,
      },
    ],
    ...over,
  }
}

function renderSection(snapshot: ReportSnapshot) {
  return render(
    <EvaluationSection
      snapshot={snapshot}
      registry={registry}
      locale="de"
      t={t}
    />,
  )
}

describe('report grading sheets', () => {
  it('names the sheet next to every config', () => {
    renderSection(withSheets())
    const sheets = screen
      .getAllByTestId('config-sheet')
      .map((e) => e.textContent)
    expect(sheets).toEqual([
      'Bewertungsbogen: GPT-6 Luna',
      'Bewertungsbogen: Qwen 4',
      'Bewertungsbogen: GPT-6 Luna',
    ])
  })

  it('flags a human vs method comparison across different sheets', () => {
    renderSection(withSheets())
    const rows = within(screen.getByTestId('sheet-comparisons')).getAllByTestId(
      'sheet-comparison',
    )
    expect(rows.map((r) => r.getAttribute('data-cross-sheet'))).toEqual([
      'false',
      'true',
    ])
    expect(rows[1]).toHaveTextContent('Verschiedene Bewertungsbögen')
    expect(rows[1]).toHaveTextContent('GPT-6 Luna')
    expect(rows[1]).toHaveTextContent('Qwen 4')
    expect(rows[0]).toHaveTextContent('Gleicher Bewertungsbogen')
  })

  it('shows nothing about sheets for a snapshot without them', () => {
    renderSection(FIX)
    expect(screen.queryByTestId('sheet-comparisons')).toBeNull()
    expect(screen.queryAllByTestId('config-sheet')).toHaveLength(0)
  })

  it('leaves out comparisons of configs the report hides', () => {
    renderSection(
      withSheets({
        sheet_comparisons: withSheets().sheet_comparisons?.map((c) => ({
          ...c,
          method_config_id: 'cfg-not-shown',
        })),
      }),
    )
    expect(screen.queryByTestId('sheet-comparisons')).toBeNull()
  })
})
