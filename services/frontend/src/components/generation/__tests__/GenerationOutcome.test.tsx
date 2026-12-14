/**
 * A failed generation shows what its call reported (finish reason, tokens,
 * cost and the reasoning it returned instead of an answer), and an answer
 * cut off at max_tokens says so (Qwen/Qwen4-35B-A3B benchmark, 2026-12-12).
 */

import { translateKey } from '@/lib/i18n/catalog'
import { fireEvent, render, screen } from '@testing-library/react'
import {
  GenerationFailureInfo,
  TruncatedAnswerNotice,
  truncatedRuns,
} from '../GenerationOutcome'

// t() resolves against the real English catalog.
const mockT = (key: string, vars?: Record<string, unknown>) =>
  translateKey('en', key, vars as any)

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: mockT, locale: 'en' }),
}))

const DETAILS = {
  finish_reason: 'length',
  truncated: true,
  max_tokens: 64000,
  usage: {
    prompt_tokens: 2279,
    completion_tokens: 64000,
    total_tokens: 66279,
    reasoning_tokens: 63800,
    cost_usd: 0.0232,
  },
  reasoning_chars: 12,
  run_index: 0,
}

describe('GenerationFailureInfo', () => {
  it('lists what the failed call reported and keeps the reasoning collapsed', () => {
    render(<GenerationFailureInfo details={DETAILS} reasoning="Zunächst ..." />)
    expect(
      screen.getByText(
        'The model used up its token limit before it wrote an answer.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByText('Finish reason: length')).toBeInTheDocument()
    expect(
      screen.getByText('Output: 64,000 of 64,000 tokens (max_tokens)'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Of these, reasoning: 63,800 tokens'),
    ).toBeInTheDocument()
    expect(screen.getByText('Input: 2,279 tokens')).toBeInTheDocument()
    expect(screen.getByText('Cost: $0.0232')).toBeInTheDocument()

    expect(screen.queryByText('Zunächst ...')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('View the reasoning (12 characters)'))
    expect(screen.getByText('Zunächst ...')).toBeInTheDocument()
  })

  it('counts Gemini thinking tokens left out of completion_tokens', () => {
    render(
      <GenerationFailureInfo
        details={{
          max_tokens: 8000,
          usage: {
            prompt_tokens: 100,
            completion_tokens: 0,
            total_tokens: 8100,
          },
        }}
      />,
    )
    expect(
      screen.getByText('Output: 8,000 of 8,000 tokens (max_tokens)'),
    ).toBeInTheDocument()
  })

  it('says when the call reported no usage', () => {
    render(<GenerationFailureInfo details={{ usage: null }} />)
    expect(
      screen.getByText('The call reported no token usage.'),
    ).toBeInTheDocument()
  })

  it('renders nothing without a record', () => {
    const { container } = render(
      <GenerationFailureInfo details={null} reasoning={null} />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})

describe('TruncatedAnswerNotice', () => {
  it('flags a single cut-off answer', () => {
    render(<TruncatedAnswerNotice result={{ truncated: true }} />)
    expect(screen.getByTestId('truncated-answer-notice')).toHaveTextContent(
      'This answer was cut off at the token limit (max_tokens)',
    )
  })

  it('names the cut-off runs of a multi-run result', () => {
    render(
      <TruncatedAnswerNotice
        result={{
          generations: [{ truncated: false }, { truncated: true }, {}],
        }}
      />,
    )
    expect(screen.getByTestId('truncated-answer-notice')).toHaveTextContent(
      'Runs 2 were cut off',
    )
  })

  it('stays away for complete answers', () => {
    const { container } = render(
      <TruncatedAnswerNotice result={{ truncated: false }} />,
    )
    expect(container).toBeEmptyDOMElement()
    expect(truncatedRuns(undefined)).toBeNull()
  })
})
