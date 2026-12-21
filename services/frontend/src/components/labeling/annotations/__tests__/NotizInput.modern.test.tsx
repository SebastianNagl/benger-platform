/**
 * @jest-environment jsdom
 *
 * NotizInput modern variants: docked side panel and — critically — the
 * hidden ('none') variant, which must render nothing while its mount
 * lifecycle keeps running: localStorage draft pushed to the parent and the
 * LegalMarkdownContext registration alive. That is the data-preservation
 * contract for fields the user removed from their layout.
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
import { ExamPanelRail } from '@/components/labeling/annotations/ExamPanelRail'
import NotizInput from '@/components/labeling/annotations/NotizInput'

const makePrefs = (notes: 'left' | 'right' | 'none') => ({
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: notes,
  outline_position: 'right' as const,
})

const baseProps = () => ({
  config: {
    type: 'Notizen',
    name: 'notizen',
    props: { name: 'notizen', toName: 'sachverhalt' },
    children: [],
  } as any,
  taskData: {},
  taskId: 'task-modern-2',
  value: undefined,
  onChange: jest.fn(),
  onAnnotation: jest.fn(),
  onSaveToDb: jest.fn().mockResolvedValue(undefined),
  hideSubmitButton: true,
})

const DRAFT_KEY = 'benger_legal_draft_v3_anon_task-modern-2_notizen'

describe('NotizInput modern variants', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockLegalContext = null
    localStorage.clear()
  })

  it('renders as a docked panel with bookmark tab; editing works when opened', () => {
    const props = baseProps()
    // Production structure: the rail renders the bookmark strip; the panel
    // node lives inside the rail's container.
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <NotizInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )

    // Minimized by default (only the case auto-opens) — tab present.
    expect(screen.getByTestId('bookmark-tab-notizen')).toBeInTheDocument()
    expect(screen.getByTestId('exam-panel-notizen')).toHaveClass('hidden')

    fireEvent.click(screen.getByTestId('bookmark-tab-notizen'))
    expect(screen.getByTestId('exam-panel-notizen')).not.toHaveClass('hidden')

    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: 'meine Notizen' },
    })
    expect(props.onChange).toHaveBeenCalledWith('meine Notizen')
    expect(JSON.parse(localStorage.getItem(DRAFT_KEY)!).value).toBe(
      'meine Notizen',
    )

    fireEvent.click(screen.getByTestId('exam-panel-save-notizen'))
    expect(props.onSaveToDb).toHaveBeenCalledWith('notizen', 'meine Notizen')
  })

  it('HIDDEN variant: renders nothing but still pushes the draft and registers', () => {
    localStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ value: 'draft-only notes', savedAt: Date.now() }),
    )
    mockLegalContext = {
      registerField: jest.fn(),
      unregisterField: jest.fn(),
      setActiveModal: jest.fn(),
      activeModal: null,
    }
    const props = baseProps()
    const { container } = render(
      <ExamLayoutProvider prefs={makePrefs('none')}>
        <NotizInput {...(props as any)} />
      </ExamLayoutProvider>,
    )

    // Nothing visible: no tab, no panel, no editor.
    expect(screen.queryByTestId('bookmark-tab-notizen')).not.toBeInTheDocument()
    expect(screen.queryByTestId('exam-panel-notizen')).not.toBeInTheDocument()
    expect(screen.queryByTestId('milkdown-editor')).not.toBeInTheDocument()
    expect(container.textContent).toBe('')

    // But the lifecycle ran: draft pushed to the parent, field registered
    // (heading-sync/network stays alive for the submit path).
    expect(props.onChange).toHaveBeenCalledWith('draft-only notes')
    expect(mockLegalContext.registerField).toHaveBeenCalledWith({
      name: 'notizen',
      type: 'notizen',
    })
  })

  it('still renders the classic card without the layout provider', () => {
    render(<NotizInput {...(baseProps() as any)} />)
    expect(screen.getByText('annotation.notizen.create')).toBeInTheDocument()
  })
})
