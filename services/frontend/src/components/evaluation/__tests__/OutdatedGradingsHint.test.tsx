/**
 * @jest-environment jsdom
 *
 * OutdatedGradingsHint: how many AI gradings rest on an older grading sheet
 * or scheme, with the way to re-grade them, nothing while everything is
 * current, and the per-method variant that fetches nothing.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { OutdatedGradingsHint } from '../OutdatedGradingsHint'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

const mockOutdated = jest.fn()
jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: {
    evaluations: {
      getOutdatedGradings: (...a: unknown[]) => mockOutdated(...a),
    },
  },
}))

const summary = (
  configs: Array<{ metric: string; outdated: number; human?: boolean }>,
) => ({
  configs: configs.map((c, i) => ({ config_id: `c${i}`, human: false, ...c })),
})

beforeEach(() => mockOutdated.mockReset())

describe('OutdatedGradingsHint', () => {
  it('shows nothing while every grading is current', async () => {
    mockOutdated.mockResolvedValue(summary([{ metric: 'm', outdated: 0 }]))
    const { container } = render(<OutdatedGradingsHint projectId="p1" />)
    await waitFor(() => expect(mockOutdated).toHaveBeenCalledWith('p1'))
    expect(container).toBeEmptyDOMElement()
  })

  it('counts the AI gradings of the wanted metrics and links to the re-grade', async () => {
    mockOutdated.mockResolvedValue(
      summary([
        { metric: 'llm_judge_rubric', outdated: 2 },
        { metric: 'llm_judge_classic', outdated: 5 },
        { metric: 'human_grade', outdated: 9, human: true },
      ]),
    )
    render(
      <OutdatedGradingsHint
        projectId="p1"
        metrics={['llm_judge_rubric']}
        regradeHref="/projects/p1/regrade"
      />,
    )
    expect(
      await screen.findByTestId('outdated-gradings-hint-ai'),
    ).toHaveTextContent('2 AI gradings rest on an older version')
    expect(
      screen.getByTestId('outdated-gradings-hint-regrade'),
    ).toHaveAttribute('href', '/projects/p1/regrade')
  })

  it('counts every AI config without a metric filter, never the human ones', async () => {
    mockOutdated.mockResolvedValue(
      summary([
        { metric: 'a', outdated: 1 },
        { metric: 'b', outdated: 0 },
        { metric: 'h', outdated: 4, human: true },
      ]),
    )
    render(<OutdatedGradingsHint projectId="p1" />)
    expect(
      await screen.findByTestId('outdated-gradings-hint-ai'),
    ).toHaveTextContent('1 AI grading rests on an older version')
    // No link without a target.
    expect(screen.queryByTestId('outdated-gradings-hint-regrade')).toBeNull()
  })

  it('shows an overlay line even while no AI grading is outdated', async () => {
    mockOutdated.mockResolvedValue(summary([]))
    render(
      <OutdatedGradingsHint projectId="p1">
        <span data-testid="overlay-line">3 more</span>
      </OutdatedGradingsHint>,
    )
    expect(await screen.findByTestId('overlay-line')).toBeInTheDocument()
    expect(screen.queryByTestId('outdated-gradings-hint-ai')).toBeNull()
  })

  it('stays empty when the count is refused (no edit rights)', async () => {
    mockOutdated.mockRejectedValue(new Error('403'))
    const { container } = render(<OutdatedGradingsHint projectId="p1" />)
    await waitFor(() => expect(mockOutdated).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('the per-method variant fetches nothing and offers the re-grade', () => {
    const onRegrade = jest.fn()
    render(
      <OutdatedGradingsHint
        projectId="p1"
        regrade={{ outdated: 3, running: true, onRegrade }}
      />,
    )
    expect(mockOutdated).not.toHaveBeenCalled()
    expect(screen.getByTestId('outdated-gradings-hint-ai')).toHaveTextContent(
      '3 gradings rest on an older version',
    )
    expect(
      screen.getByTestId('outdated-gradings-hint-running'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('outdated-gradings-hint-regrade'))
    expect(onRegrade).toHaveBeenCalled()
  })

  it('the per-method variant shows nothing without outdated gradings', () => {
    const { container } = render(
      <OutdatedGradingsHint
        projectId="p1"
        regrade={{ outdated: 0, running: false, onRegrade: jest.fn() }}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})
