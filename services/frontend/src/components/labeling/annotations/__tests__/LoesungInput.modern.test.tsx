/**
 * @jest-environment jsdom
 *
 * LoesungInput modern variant: the always-open main sheet. Same state
 * machine as classic (synchronous publish, drafts) with an inline editor —
 * no card, no modal.
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'
import React from 'react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params?.label ? `${key}:${params.label}` : key,
    locale: 'de',
  }),
}))

let mockLegalContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockLegalContext,
}))

import { ExamLayoutProvider } from '@/components/labeling/annotations/ExamLayoutContext'
import LoesungInput from '@/components/labeling/annotations/LoesungInput'

const PREFS = {
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: 'right' as const,
}

const makeConfig = (overrides: Record<string, unknown> = {}) => ({
  type: 'Loesung',
  name: 'loesung',
  props: { name: 'loesung', toName: 'sachverhalt', ...overrides },
  children: [],
})

const baseProps = () => ({
  config: makeConfig() as any,
  taskData: {},
  taskId: 'task-modern-1',
  value: undefined,
  onChange: jest.fn(),
  onAnnotation: jest.fn(),
  onSaveToDb: jest.fn().mockResolvedValue(undefined),
  hideSubmitButton: true,
})

function renderModern(props = baseProps()) {
  return {
    props,
    ...render(
      <ExamLayoutProvider prefs={PREFS}>
        <LoesungInput {...(props as any)} />
      </ExamLayoutProvider>,
    ),
  }
}

describe('LoesungInput modern sheet', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockLegalContext = null
    localStorage.clear()
  })

  it('renders the inline sheet with an always-mounted editor and no card button', () => {
    renderModern()
    expect(screen.getByTestId('loesung-sheet')).toBeInTheDocument()
    expect(screen.getByTestId('milkdown-editor')).toBeInTheDocument()
    // No classic card button, no modal trigger text.
    expect(
      screen.queryByText('annotation.loesung.create'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText('annotation.loesung.edit'),
    ).not.toBeInTheDocument()
  })

  it('publishes the annotation synchronously while typing (no modal needed)', () => {
    const { props } = renderModern()
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: 'A. Anspruch entstanden' },
    })
    expect(props.onChange).toHaveBeenCalledWith('A. Anspruch entstanden')
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({
        from_name: 'loesung',
        value: expect.objectContaining({ markdown: 'A. Anspruch entstanden' }),
      }),
    )
    // Per-keystroke localStorage draft.
    const stored = localStorage.getItem(
      'benger_legal_draft_v3_anon_task-modern-1_loesung',
    )
    expect(stored).not.toBeNull()
    expect(JSON.parse(stored!).value).toBe('A. Anspruch entstanden')
  })

  it('saves the field to DB from the sheet save button', async () => {
    const props = baseProps()
    renderModern(props)
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: 'Inhalt' },
    })
    fireEvent.click(screen.getByTestId('loesung-sheet-save'))
    expect(props.onSaveToDb).toHaveBeenCalledWith('loesung', 'Inhalt')
  })

  it('saves via focus-scoped Ctrl+S on the sheet root', () => {
    const props = baseProps()
    renderModern(props)
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: 'Inhalt' },
    })
    fireEvent.keyDown(screen.getByTestId('loesung-sheet'), {
      key: 's',
      ctrlKey: true,
    })
    expect(props.onSaveToDb).toHaveBeenCalledWith('loesung', 'Inhalt')
  })

  it('hides the save button in readOnly mode and blocks edits', () => {
    const props = { ...baseProps(), readOnly: true }
    renderModern(props as any)
    expect(screen.queryByTestId('loesung-sheet-save')).not.toBeInTheDocument()
    expect(screen.getByTestId('milkdown-editor')).toHaveAttribute('readonly')
  })

  it('still renders the classic card without the layout provider', () => {
    render(<LoesungInput {...(baseProps() as any)} />)
    expect(screen.queryByTestId('loesung-sheet')).not.toBeInTheDocument()
    expect(screen.getByText('annotation.loesung.create')).toBeInTheDocument()
  })
})
