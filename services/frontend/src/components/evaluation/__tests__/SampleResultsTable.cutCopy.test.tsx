/**
 * A sample whose stored text is still a 1,000 character cut copy (its full
 * text could not be read back) says so next to the text ("gekürzt"), and the
 * prediction offers the model's full answer in the "Alle Generierungen"
 * dialog. A sample shown in full carries no marker.
 */
import '@testing-library/jest-dom'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

const mockGet = jest.fn()
jest.mock('@/lib/api/client', () => ({
  apiClient: { get: (...args: any[]) => mockGet(...args) },
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

import { SampleResultsTable } from '../SampleResultsTable'

const FULL_ANSWER = 'Gutachten. ' + 'Der Verweis war rechtmäßig. '.repeat(200)

const row = {
  id: 'r1',
  task_id: 'task-1',
  model_id: 'custom-d9702614',
  model_name: 'Bienenelfe-1.1',
  field_name: 'cfg|__all_model__|task.musterloesung',
  answer_type: 'long_text',
  ground_truth: 'M'.repeat(1000),
  prediction: FULL_ANSWER.slice(0, 1000),
  metrics: { llm_judge_falloesung: 0.39 },
  passed: true,
  confidence_score: null,
  error_message: null,
  processing_time_ms: null,
}

async function expand(data: any[]) {
  const user = userEvent.setup()
  render(<SampleResultsTable data={data} />)
  await user.click(screen.getAllByRole('button')[0])
  return user
}

describe('SampleResultsTable: cut copy marker', () => {
  beforeEach(() => {
    mockGet.mockReset()
    mockGet.mockResolvedValue({
      task_id: 'task-1',
      model_id: 'custom-d9702614',
      results: [
        {
          task_id: 'task-1',
          model_id: 'custom-d9702614',
          generation_id: 'g1',
          status: 'completed',
          result: { generated_text: FULL_ANSWER },
        },
      ],
    })
  })

  it('marks a cut prediction and opens the full answer', async () => {
    const user = await expand([
      { ...row, prediction_cut: true, ground_truth_cut: false },
    ])
    const marker = await screen.findByTestId('sample-prediction-cut')
    expect(marker).toHaveTextContent('gekürzt')
    expect(screen.queryByTestId('sample-ground-truth-cut')).toBeNull()

    await user.click(within(marker).getByText('vollständige Antwort öffnen'))
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith(
        expect.stringContaining('task_id=task-1'),
      ),
    )
    expect(mockGet.mock.calls[0][0]).toContain('model_id=custom-d9702614')
    expect(
      await screen.findByRole('tab', { name: /Bienenelfe-1.1/ }),
    ).toBeInTheDocument()
  })

  it('marks a cut reference without a link to a generation', async () => {
    await expand([{ ...row, prediction_cut: false, ground_truth_cut: true }])
    const marker = await screen.findByTestId('sample-ground-truth-cut')
    expect(marker).toHaveTextContent('gekürzt')
    expect(within(marker).queryByRole('button')).toBeNull()
    expect(screen.queryByTestId('sample-prediction-cut')).toBeNull()
  })

  it('shows no marker for a text shown in full', async () => {
    await expand([{ ...row, prediction: FULL_ANSWER }])
    await screen.findByTestId('sample-prediction')
    expect(screen.queryByTestId('sample-prediction-cut')).toBeNull()
    expect(screen.queryByTestId('sample-ground-truth-cut')).toBeNull()
    expect(screen.queryByText('gekürzt')).toBeNull()
  })
})
