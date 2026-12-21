/**
 * @jest-environment jsdom
 *
 * modelPickerOptions: the catalog models under their providers in the
 * order the API lists them (newest first within a provider, not by name),
 * then the custom models under one heading.
 */
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { render, screen } from '@testing-library/react'

import {
  modelPickerSections,
  renderModelPickerOptions,
} from '@/lib/modelPickerOptions'
import { shownOptions } from '@/test-utils/selectWithHeadings'

jest.mock('@/components/shared/Select', () =>
  require('@/test-utils/selectWithHeadings').selectWithHeadings(),
)

// Catalog order: by name "GPT-4.1" would sort before "GPT-6.2 Astra" and
// "Claude Haiku" before "Claude Opus". The custom model shares a catalog
// provider's name and still goes last, under its own heading.
const MODELS = [
  { id: 'gpt-6.2-astra', name: 'GPT-6.2 Astra', provider: 'OpenAI' },
  { id: 'gpt-4.1', name: 'GPT-4.1', provider: 'OpenAI', is_official: true },
  { id: 'claude-opus-5-5', name: 'Claude Opus 5.5', provider: 'Anthropic' },
  { id: 'claude-haiku-5-5', name: 'Claude Haiku 5.5', provider: 'Anthropic' },
  { id: 'my-model', name: 'My model', provider: 'OpenAI', is_official: false },
]

function renderPicker(models: typeof MODELS) {
  render(
    <Select value="" onValueChange={jest.fn()}>
      <SelectTrigger>
        <SelectValue placeholder="Model" />
      </SelectTrigger>
      <SelectContent>
        {renderModelPickerOptions(
          models,
          (m) => (
            <SelectItem key={m.id} value={m.id}>
              {m.name}
            </SelectItem>
          ),
          'Custom models',
        )}
      </SelectContent>
    </Select>,
  )
  return shownOptions(screen.getByRole('combobox') as HTMLSelectElement)
}

describe('renderModelPickerOptions', () => {
  it('heads each provider block, keeps catalog order, puts custom models last', () => {
    expect(renderPicker(MODELS)).toEqual([
      '# OpenAI',
      'gpt-6.2-astra',
      'gpt-4.1',
      '# Anthropic',
      'claude-opus-5-5',
      'claude-haiku-5-5',
      '# Custom models',
      'my-model',
    ])
  })

  it('shows no custom heading without custom models', () => {
    expect(renderPicker(MODELS.slice(0, 2))).toEqual([
      '# OpenAI',
      'gpt-6.2-astra',
      'gpt-4.1',
    ])
  })
})

describe('modelPickerSections', () => {
  it('groups the catalog models by provider, then the custom models', () => {
    expect(
      modelPickerSections(MODELS).map((s) => [
        s.provider,
        s.models.map((m) => m.id),
      ]),
    ).toEqual([
      ['OpenAI', ['gpt-6.2-astra', 'gpt-4.1']],
      ['Anthropic', ['claude-opus-5-5', 'claude-haiku-5-5']],
      [null, ['my-model']],
    ])
  })

  it('has no custom section without custom models', () => {
    expect(modelPickerSections(MODELS.slice(2, 4))).toEqual([
      { provider: 'Anthropic', models: MODELS.slice(2, 4) },
    ])
  })
})
