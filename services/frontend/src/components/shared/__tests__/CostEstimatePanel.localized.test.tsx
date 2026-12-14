/**
 * @jest-environment jsdom
 *
 * The cost-estimate panel phrases the estimate's assumptions from the
 * structured response fields (accuracy band, input basis, output share,
 * tokenizer, counted cells) in the reader's language, and only falls back to
 * the API's English `note` when those fields are missing (older API).
 */
import '@testing-library/jest-dom'
import { render, screen, waitFor } from '@testing-library/react'

import de from '@/locales/de/common.json'
import en from '@/locales/en/common.json'

import { CostEstimatePanel } from '../CostEstimatePanel'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

const mockPost = jest.fn()
jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: { post: (...args: any[]) => mockPost(...args) },
}))

const baseEstimate = {
  mode: 'evaluation' as const,
  runs_per_call: 1,
  sample_size: 3,
  tasks_total: 1,
  subject_count: 0,
  estimated_at: '2026-09-15T10:00:00Z',
  per_model: [
    {
      model_id: 'gpt-5-mini',
      per_call_usd: 0.01,
      per_run_usd: 0.03,
      total_usd: 0.03,
      pricing_known: true,
    },
  ],
  total_usd: 0.03,
  token_estimate: {
    input_mean: 18944,
    input_p95: 19575,
    output_estimate: 600,
    encoding: 'o200k_base',
  },
  note: 'Estimate accuracy ± ~20%. English note.',
}

function renderPanel() {
  return render(
    <CostEstimatePanel
      projectId="p1"
      mode="evaluation"
      judgeModels={['gpt-5-mini']}
      runsPerCall={1}
    />,
  )
}

beforeEach(() => {
  mockPost.mockReset()
})

describe('CostEstimatePanel localized note', () => {
  it('builds the note from the structured fields instead of the English note', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      accuracy_percent: 20,
      encoding: 'o200k_base',
      input_basis: 'rendered_judge_prompt',
      output_utilization_percent: 15,
      missing_only: true,
      per_judge_cells: true,
    })
    renderPanel()

    const note = await screen.findByText(/Genauigkeit der Schätzung ± ~20 %\./)
    expect(note).toHaveTextContent('vollständige Judge-Prompt')
    expect(note).toHaveTextContent('15 % von max_tokens')
    expect(note).toHaveTextContent('Tokens gezählt mit o200k_base')
    expect(note).toHaveTextContent('tatsächlich ausgeführt')
    expect(note).toHaveTextContent('Zellen pro Judge')
    expect(screen.queryByText(/English note/)).not.toBeInTheDocument()
    expect(
      screen.getByText(
        'Input: 18.944 (Mittel) / 19.575 (p95) · Output: 600 · Kodierung: o200k_base · Stichprobe: 3',
      ),
    ).toBeInTheDocument()
  })

  it('explains a step-based output estimate for a grading-sheet judge', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      accuracy_percent: 20,
      encoding: 'o200k_base',
      input_basis: 'rendered_judge_prompt',
      output_utilization_percent: 15,
      output_basis: 'judge_steps',
      missing_only: false,
      per_judge_cells: false,
    })
    renderPanel()

    const note = await screen.findByText(/Genauigkeit der Schätzung/)
    expect(note).toHaveTextContent('je bewertetem Schritt')
    expect(note).not.toHaveTextContent('von max_tokens')
  })

  it('credits the providing package for a self-sized judge', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      accuracy_percent: 20,
      encoding: 'o200k_base',
      input_basis: 'rendered_judge_prompt',
      output_utilization_percent: 15,
      output_basis: 'judge_profile',
      missing_only: false,
      per_judge_cells: false,
    })
    renderPanel()

    const note = await screen.findByText(/Genauigkeit der Schätzung/)
    expect(note).toHaveTextContent('liefert das Paket')
    expect(note).not.toHaveTextContent('von max_tokens')
    expect(note).not.toHaveTextContent('je bewertetem Schritt')
  })

  it('names the generation basis and utilization for generation estimates', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      mode: 'generation',
      accuracy_percent: 20,
      encoding: 'cl100k_base',
      input_basis: 'task_data',
      output_utilization_percent: null,
      missing_only: false,
      per_judge_cells: false,
    })
    render(
      <CostEstimatePanel
        projectId="p1"
        mode="generation"
        modelIds={['gpt-5-mini']}
        runsPerCall={1}
      />,
    )

    const note = await screen.findByText(/Genauigkeit der Schätzung/)
    expect(note).toHaveTextContent('an den Aufgabendaten gemessen')
    expect(note).toHaveTextContent('Reasoning-Modellen 90 %')
    expect(note).toHaveTextContent('jede Zelle (Task × Struktur)')
    expect(note).not.toHaveTextContent('Zellen pro Judge')
  })

  it('names the model history as the output basis and shows it per model', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      mode: 'generation',
      accuracy_percent: 20,
      encoding: 'cl100k_base',
      input_basis: 'task_data',
      output_utilization_percent: null,
      output_basis: 'model_history',
      per_model: [
        {
          model_id: 'Qwen/Qwen4-35B-A3B',
          per_call_usd: 0.015,
          per_run_usd: 8.7,
          total_usd: 8.7,
          pricing_known: true,
          output_tokens_per_call: 41619,
          output_basis: 'history_project',
          output_history_count: 581,
        },
        {
          model_id: 'gpt-5-mini',
          per_call_usd: 0.01,
          per_run_usd: 5.8,
          total_usd: 5.8,
          pricing_known: true,
          output_tokens_per_call: 2400,
          output_basis: 'utilization',
          output_history_count: 0,
        },
      ],
      missing_only: false,
      per_judge_cells: false,
    })
    render(
      <CostEstimatePanel
        projectId="p1"
        mode="generation"
        modelIds={['Qwen/Qwen4-35B-A3B', 'gpt-5-mini']}
        runsPerCall={1}
      />,
    )

    const note = await screen.findByText(/Genauigkeit der Schätzung/)
    expect(note).toHaveTextContent('Mittelwert der bisherigen Aufrufe')
    expect(
      screen.getByTitle(
        '41.619 Output-Tokens pro Aufruf, Mittelwert aus 581 bisherigen Aufrufen',
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByTitle(
        '2.400 Output-Tokens pro Aufruf, ein Anteil von max_tokens',
      ),
    ).toBeInTheDocument()
  })

  it('prices a re-grade and says it counts only outdated gradings', async () => {
    mockPost.mockResolvedValue({
      ...baseEstimate,
      accuracy_percent: 20,
      encoding: 'o200k_base',
      input_basis: 'rendered_judge_prompt',
      output_utilization_percent: 15,
      missing_only: false,
      outdated_only: true,
    })
    render(
      <CostEstimatePanel
        projectId="p1"
        mode="evaluation"
        judgeModels={['gpt-5-mini']}
        runsPerCall={1}
        outdatedOnly
      />,
    )

    const note = await screen.findByText(/Genauigkeit der Schätzung/)
    expect(note).toHaveTextContent('älteren Fassung des Bewertungsbogens')
    expect(note).not.toHaveTextContent('tatsächlich ausgeführt')
    expect(mockPost.mock.calls[0][1]).toMatchObject({ outdated_only: true })
  })

  it('sends no re-grade flag for a plain estimate', async () => {
    mockPost.mockResolvedValue(baseEstimate)
    renderPanel()
    await waitFor(() => expect(mockPost).toHaveBeenCalled())
    expect(mockPost.mock.calls[0][1]).not.toHaveProperty('outdated_only')
  })

  it('falls back to the API note when the structured fields are absent', async () => {
    mockPost.mockResolvedValue(baseEstimate)
    renderPanel()
    await waitFor(() =>
      expect(screen.getByText(/English note/)).toBeInTheDocument(),
    )
  })

  it('has every note key in both locales', () => {
    const keys = [
      'accuracy',
      'basisTaskData',
      'basisGenerationOutputs',
      'basisRenderedJudgePrompt',
      'outputJudge',
      'outputJudgeSteps',
      'outputJudgeProfile',
      'outputGeneration',
      'encoding',
      'countingMissing',
      'countingOutdated',
      'countingAll',
      'perJudgeCells',
    ]
    for (const locale of [de, en] as any[]) {
      expect(typeof locale.costEstimate.tokenLine).toBe('string')
      for (const key of keys) {
        expect(typeof locale.costEstimate.note[key]).toBe('string')
      }
    }
  })
})
