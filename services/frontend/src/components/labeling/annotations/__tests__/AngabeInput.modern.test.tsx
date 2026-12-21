/**
 * @jest-environment jsdom
 *
 * AngabeInput modern variant: the docked case panel (AngabePanel) — text tab
 * with the source text, highlight creation via the shared offset math,
 * comments tab reusing AngabeCommentsSidebar, and field save.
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

import AngabeInput from '@/components/labeling/annotations/AngabeInput'
import { ExamLayoutProvider } from '@/components/labeling/annotations/ExamLayoutContext'

const PREFS = {
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: 'right' as const,
}

const baseProps = () => ({
  config: {
    type: 'Angabe',
    name: 'angabe',
    props: { name: 'angabe', toName: 'sachverhalt', value: '$sachverhalt' },
    children: [
      {
        type: 'Label',
        props: { value: 'Wichtig', background: '#fef08a' },
        children: [],
      },
      {
        type: 'Label',
        props: { value: 'Norm', background: '#bfdbfe' },
        children: [],
      },
    ],
  } as any,
  taskData: { sachverhalt: 'K kauft von V ein Auto.' },
  taskId: 'task-modern-4',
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
        <AngabeInput {...(props as any)} />
      </ExamLayoutProvider>,
    ),
  }
}

describe('AngabeInput modern panel', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockLegalContext = null
    localStorage.clear()
  })

  it('auto-opens as the case panel and shows the source text', () => {
    renderModern()
    // The case panel auto-opens on mount (students read the case first).
    expect(screen.getByTestId('exam-panel-angabe')).not.toHaveClass('hidden')
    expect(screen.getByTestId('angabe-panel-text-angabe')).toHaveTextContent(
      'K kauft von V ein Auto.',
    )
    // Label toolbar chips render.
    expect(screen.getByText('Wichtig')).toBeInTheDocument()
    expect(screen.getByText('Norm')).toBeInTheDocument()
    // No classic card, no modal.
    expect(screen.queryByText('annotation.angabe.open')).not.toBeInTheDocument()
  })

  it('switches to the comments tab and adds a general comment', () => {
    const { props } = renderModern()
    // The comments tab reuses AngabeCommentsSidebar full-width, including its
    // own add-general-comment affordance and submit flow.
    fireEvent.click(screen.getByTestId('angabe-panel-tab-comments-angabe'))
    fireEvent.click(screen.getByText('annotation.angabe.addGeneralComment'))

    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'Prüfungsrelevant.' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))

    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({
        from_name: 'angabe',
        value: expect.objectContaining({
          comments: expect.arrayContaining([
            expect.objectContaining({
              text: 'Prüfungsrelevant.',
              type: 'general',
            }),
          ]),
        }),
      }),
    )
  })

  it('saves the field value from the panel save button', () => {
    const { props } = renderModern()
    fireEvent.click(screen.getByTestId('exam-panel-save-angabe'))
    expect(props.onSaveToDb).toHaveBeenCalledWith(
      'angabe',
      expect.objectContaining({
        spans: expect.any(Array),
        comments: expect.any(Array),
      }),
    )
  })

  it('still renders the classic card without the layout provider', () => {
    render(<AngabeInput {...(baseProps() as any)} />)
    expect(screen.getByText('annotation.angabe.open')).toBeInTheDocument()
  })
})
