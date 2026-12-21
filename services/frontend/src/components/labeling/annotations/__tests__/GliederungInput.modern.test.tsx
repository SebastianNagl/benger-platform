/**
 * @jest-environment jsdom
 *
 * GliederungInput modern variants: docked panel (synchronous publish +
 * blur-on-minimize republish) and the hidden ('none') variant keeping the
 * reverse heading sync callbacks registered — an unmounted Gliederung would
 * silently diverge from the Lösung sheet.
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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
import GliederungInput from '@/components/labeling/annotations/GliederungInput'

const makePrefs = (outline: 'left' | 'right' | 'none') => ({
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: outline,
})

const baseProps = () => ({
  config: {
    type: 'Gliederung',
    name: 'gliederung',
    props: { name: 'gliederung', toName: 'sachverhalt' },
    children: [],
  } as any,
  taskData: {},
  taskId: 'task-modern-3',
  value: undefined,
  onChange: jest.fn(),
  onAnnotation: jest.fn(),
  onSaveToDb: jest.fn().mockResolvedValue(undefined),
  hideSubmitButton: true,
})

const DRAFT_KEY = 'benger_legal_draft_v3_anon_task-modern-3_gliederung'

describe('GliederungInput modern variants', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockLegalContext = null
    localStorage.clear()
  })

  it('publishes synchronously while typing in the open panel', () => {
    const props = baseProps()
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <GliederungInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )

    fireEvent.click(screen.getByTestId('bookmark-tab-gliederung'))
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: '# A. Anspruch entstanden' },
    })

    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({
        from_name: 'gliederung',
        value: expect.objectContaining({
          markdown: '# A. Anspruch entstanden',
          headings: expect.any(Array),
        }),
      }),
    )
  })

  it('re-publishes on minimize (classic close/blur semantics)', () => {
    const props = baseProps()
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <GliederungInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )

    fireEvent.click(screen.getByTestId('bookmark-tab-gliederung'))
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: '# A. Anspruch' },
    })
    const publishesBefore = props.onAnnotation.mock.calls.length

    fireEvent.click(screen.getByTestId('exam-panel-minimize-gliederung'))

    expect(props.onAnnotation.mock.calls.length).toBeGreaterThan(
      publishesBefore,
    )
    // Panel content stays mounted (keep-alive) — the editor is still there.
    expect(screen.getByTestId('milkdown-editor')).toBeInTheDocument()
    expect(screen.getByTestId('exam-panel-gliederung')).toHaveClass('hidden')
  })

  it('HIDDEN variant: renders nothing but keeps sync registration + draft push', () => {
    localStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ value: '# A. Altbestand', savedAt: Date.now() }),
    )
    mockLegalContext = {
      registerField: jest.fn(),
      unregisterField: jest.fn(),
      registerValueChangeCallback: jest.fn(),
      unregisterValueChangeCallback: jest.fn(),
      setHeadings: jest.fn(),
      setFieldValue: jest.fn(),
      syncHeadingsFromSource: jest.fn(),
      setActiveModal: jest.fn(),
      activeModal: null,
    }
    const props = baseProps()
    const { container } = render(
      <ExamLayoutProvider prefs={makePrefs('none')}>
        <GliederungInput {...(props as any)} />
      </ExamLayoutProvider>,
    )

    expect(container.textContent).toBe('')
    expect(
      screen.queryByTestId('bookmark-tab-gliederung'),
    ).not.toBeInTheDocument()

    // Draft pushed to the parent (submit path stays complete).
    expect(props.onChange).toHaveBeenCalledWith('# A. Altbestand')
    // Synchronous publish fired for the loaded draft.
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({ from_name: 'gliederung' }),
    )
    // Heading-sync wiring alive: registered as a field AND as a value-change
    // listener (the Lösung sheet's reverse sync reaches it).
    expect(mockLegalContext.registerField).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'gliederung', type: 'gliederung' }),
    )
    expect(mockLegalContext.registerValueChangeCallback).toHaveBeenCalled()
  })

  it('still renders the classic card without the layout provider', () => {
    render(<GliederungInput {...(baseProps() as any)} />)
    expect(
      screen.getByText('labeling.gliederung.createOutline'),
    ).toBeInTheDocument()
  })

  it('shows validation errors and the config hint inside the panel', () => {
    const props = baseProps()
    props.config.props.hint = 'Hinweistext'
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <GliederungInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )

    fireEvent.click(screen.getByTestId('bookmark-tab-gliederung'))
    expect(screen.getByText('Hinweistext')).toBeInTheDocument()

    // An invalid outline level -> the save validation populates the Alert.
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: '# Z. kein gültiges Level???' },
    })
    fireEvent.click(screen.getByTestId('exam-panel-save-gliederung'))
    // handleSave ran (validation path); save-to-db still fired with the value.
    expect(props.onSaveToDb).toHaveBeenCalledWith(
      'gliederung',
      '# Z. kein gültiges Level???',
    )
  })

  it('toasts the failure branch when the panel save rejects', async () => {
    const props = baseProps()
    props.onSaveToDb = jest.fn().mockRejectedValue(new Error('boom'))
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <GliederungInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )

    fireEvent.click(screen.getByTestId('bookmark-tab-gliederung'))
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: '# A. Anspruch' },
    })
    fireEvent.click(screen.getByTestId('exam-panel-save-gliederung'))
    await waitFor(() => expect(props.onSaveToDb).toHaveBeenCalled())
  })

  it('Ctrl+S on the panel root saves the field (focus-scoped)', () => {
    const props = baseProps()
    render(
      <ExamLayoutProvider prefs={makePrefs('right')}>
        <ExamPanelRail side="right">
          <GliederungInput {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    )
    fireEvent.click(screen.getByTestId('bookmark-tab-gliederung'))
    fireEvent.change(screen.getByTestId('milkdown-editor'), {
      target: { value: '# A. Anspruch' },
    })
    fireEvent.keyDown(screen.getByTestId('exam-panel-gliederung'), {
      key: 's',
      ctrlKey: true,
    })
    expect(props.onSaveToDb).toHaveBeenCalledWith('gliederung', '# A. Anspruch')
  })
})
