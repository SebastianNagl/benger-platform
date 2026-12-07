/**
 * Tests for MaxTokensInput — the eval-side judge max-tokens picker.
 * Same badge/reset contract as TemperatureInput; locks the migration-046
 * recommended-value surface.
 *
 * @jest-environment jsdom
 */

import { fireEvent, render, screen } from '@testing-library/react'
import React from 'react'
import { MaxTokensInput } from '../MaxTokensInput'

const baseModel = {
  id: 'gpt-4o',
  name: 'GPT-4o',
  provider: 'openai',
  model_type: 'chat',
  capabilities: ['text-generation'],
  is_active: true,
  created_at: null,
}

const modelWithRec = {
  ...baseModel,
  recommended_parameters: {
    default: { max_tokens: 4000 },
    generation: { temperature: 0.7 },
    evaluation: { temperature: 0.0 },
    provenance: { source: 'docs', retrieved: '2026-05-07' },
  },
}

const modelWithoutRec = {
  ...baseModel,
  id: 'community-model',
  recommended_parameters: null,
}

let mockModels: any[] = []

jest.mock('@/hooks/useModels', () => ({
  useModels: jest.fn(() => ({
    models: mockModels,
    loading: false,
    error: null,
    refetch: jest.fn(),
    hasApiKeys: true,
    apiKeyStatus: null,
  })),
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      // German catalog; a key the catalog lacks yet shows its vars
      const text = jest
        .requireActual('@/lib/i18n/catalog')
        .translateKey('de', key, vars)
      return text === key && vars
        ? [key, ...Object.values(vars)].join(' ')
        : text
    },
    locale: 'de',
    setLocale: jest.fn(),
  }),
}))

describe('MaxTokensInput', () => {
  beforeEach(() => {
    mockModels = []
  })

  it('renders the recommended value (default-block fallback for both modes)', () => {
    mockModels = [modelWithRec]
    render(
      <MaxTokensInput
        judgeModelId="gpt-4o"
        value={4000}
        onChange={jest.fn()}
      />,
    )
    expect(screen.getByText(/Empfehlung/i).textContent).toContain('4000')
    expect(screen.queryByText(/Zurücksetzen/)).not.toBeInTheDocument()
  })

  it('shows reset link when user value diverges from recommendation', () => {
    mockModels = [modelWithRec]
    const onChange = jest.fn()
    render(
      <MaxTokensInput judgeModelId="gpt-4o" value={500} onChange={onChange} />,
    )
    const resetBtn = screen.getByText(/Zurücksetzen/)
    fireEvent.click(resetBtn)
    expect(onChange).toHaveBeenCalledWith(4000)
  })

  it('accepts the Kimi 8000-token recommendation after reset', () => {
    mockModels = [
      {
        ...modelWithRec,
        id: 'moonshotai/Kimi-K3.1-Pro',
        recommended_parameters: { default: { max_tokens: 8000 } },
      },
    ]
    const onChange = jest.fn()
    const { rerender } = render(
      <MaxTokensInput
        judgeModelId="moonshotai/Kimi-K3.1-Pro"
        value={500}
        onChange={onChange}
      />,
    )
    fireEvent.click(screen.getByText(/Zurücksetzen/))
    expect(onChange).toHaveBeenCalledWith(8000)
    rerender(
      <MaxTokensInput
        judgeModelId="moonshotai/Kimi-K3.1-Pro"
        value={8000}
        onChange={onChange}
      />,
    )
    expect(
      (screen.getByRole('spinbutton') as HTMLInputElement).validity
        .rangeOverflow,
    ).toBe(false)
  })

  it('uses the declared model cap and honors an explicit caller cap', () => {
    mockModels = [
      {
        ...modelWithRec,
        parameter_constraints: { max_tokens: { max: 32000 } },
      },
    ]
    const { rerender } = render(
      <MaxTokensInput
        judgeModelId="gpt-4o"
        value={8000}
        onChange={jest.fn()}
      />,
    )
    expect(screen.getByRole('spinbutton')).toHaveAttribute('max', '32000')
    rerender(
      <MaxTokensInput
        judgeModelId="gpt-4o"
        value={8000}
        max={64000}
        onChange={jest.fn()}
      />,
    )
    expect(screen.getByRole('spinbutton')).toHaveAttribute('max', '64000')
  })

  it('falls back to the fallback value when value is undefined', () => {
    mockModels = [modelWithRec]
    render(
      <MaxTokensInput
        judgeModelId="gpt-4o"
        value={undefined}
        onChange={jest.fn()}
        fallback={500}
      />,
    )
    // Reset link should appear since fallback (500) ≠ recommendation (4000).
    expect(screen.getByText(/Zurücksetzen/)).toBeInTheDocument()
  })

  it('shows "Keine Empfehlung" when the model has no recommendations', () => {
    mockModels = [modelWithoutRec]
    render(
      <MaxTokensInput
        judgeModelId="community-model"
        value={500}
        onChange={jest.fn()}
      />,
    )
    expect(screen.getByText(/Keine Empfehlung$/)).toBeInTheDocument()
  })

  it('emits the input value via onChange when user edits the field', () => {
    mockModels = [modelWithRec]
    const onChange = jest.fn()
    render(
      <MaxTokensInput judgeModelId="gpt-4o" value={4000} onChange={onChange} />,
    )
    const input = screen.getByRole('spinbutton')
    fireEvent.change(input, { target: { value: '2000' } })
    expect(onChange).toHaveBeenCalledWith(2000)
  })
})
