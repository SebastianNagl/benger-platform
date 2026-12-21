/**
 * @jest-environment jsdom
 *
 * AngabePanel — the modern layout's docked case surface. Mirrors the
 * AngabeModal.br8 harness: ReactMarkdown mocked to a single flat text node so
 * the DOM-walking highlight effect and the selection→offset math produce
 * predictable offsets; real Range/Selection drive the annotation flows.
 *
 * Covers: selection with/without an active label, the pending-selection chip
 * block (apply / anchored comment / cancel), the highlight popover (label
 * switch, add-comment→comments tab, Delete), digit keys, readOnly, tab
 * switching (highlights re-apply after a text↔comments roundtrip), and the
 * minimize cleanup of transient UI.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import React from 'react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'de' }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  // Icons of the shared Alert.
  CheckCircleIcon: (p: any) => <svg {...p} />,
  ExclamationTriangleIcon: (p: any) => <svg {...p} />,
  InformationCircleIcon: (p: any) => <svg {...p} />,
  XCircleIcon: (p: any) => <svg {...p} />,
  ChatBubbleLeftIcon: (props: any) => (
    <svg {...props} data-testid="chat-icon" />
  ),
  ChevronDoubleLeftIcon: (props: any) => (
    <svg {...props} data-testid="chev-left" />
  ),
  ChevronDoubleRightIcon: (props: any) => (
    <svg {...props} data-testid="chev-right" />
  ),
  EllipsisVerticalIcon: (props: any) => (
    <svg {...props} data-testid="ellipsis-icon" />
  ),
  PlusIcon: (props: any) => <svg {...props} data-testid="plus-icon" />,
  XMarkIcon: (props: any) => <svg {...props} data-testid="x-mark" />,
}))

// Single flat text node so the highlight DOM walk has predictable offsets.
jest.mock('react-markdown', () => ({
  __esModule: true,
  default: ({ children }: any) => (
    <span data-testid="markdown">{children}</span>
  ),
}))

// NOTE: from __tests__/ the component's '../../../lib/...' import resolves as
// '../../../../lib/...' — keep the four-up path (known prior gotcha).
jest.mock('../../../../lib/markdown/reactMarkdownPlugins', () => ({
  markdownRemarkPlugins: [],
  markdownRehypePlugins: [],
}))

const mockShowToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ showToast: mockShowToast }),
}))

import { AngabePanel } from '@/components/labeling/annotations/AngabePanel'
import { ExamLayoutProvider } from '@/components/labeling/annotations/ExamLayoutContext'
import { ExamPanelRail } from '@/components/labeling/annotations/ExamPanelRail'

const PREFS = {
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: 'right' as const,
}

function makeValue(overrides: Partial<{ spans: any[]; comments: any[] }> = {}) {
  return { spans: [], comments: [], ...overrides }
}

const span = (overrides: Partial<any> = {}) => ({
  id: 's1',
  start: 0,
  end: 5,
  text: 'Hallo',
  labels: ['Wichtig'],
  ...overrides,
})

const baseProps = () => ({
  name: 'angabe',
  side: 'left' as const,
  label: 'Angabe',
  sourceText: 'Hallo Welt Beispiel',
  labels: [
    { value: 'Wichtig', background: '#fef08a' },
    { value: 'Frage', background: '#bfdbfe' },
  ],
  angabeValue: makeValue(),
  onAddSpan: jest.fn(),
  onRemoveSpan: jest.fn(),
  onUpdateSpanLabels: jest.fn(),
  onAddComment: jest.fn(),
  onRemoveComment: jest.fn(),
  onSaveToDb: jest.fn().mockResolvedValue(undefined),
})

function renderPanel(props = baseProps()) {
  // Production structure: the rail renders the bookmark strip; the panel node
  // lives inside the rail's container.
  return {
    props,
    ...render(
      <ExamLayoutProvider prefs={PREFS}>
        <ExamPanelRail side="left">
          <AngabePanel {...(props as any)} />
        </ExamPanelRail>
      </ExamLayoutProvider>,
    ),
  }
}

/** Select [start,end) inside the flat markdown text node + fire mouseUp. */
function selectRange(start: number, end: number) {
  const textNode = screen.getByTestId('markdown').firstChild as Text
  const range = document.createRange()
  range.setStart(textNode, start)
  range.setEnd(textNode, end)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  act(() => {
    fireEvent.mouseUp(screen.getByTestId('angabe-panel-text-angabe'))
  })
}

/** Deselect the mount-time active label so a selection stays pending. */
function clearActiveLabel() {
  fireEvent.click(screen.getByText('Wichtig').closest('button')!)
}

describe('AngabePanel', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    window.getSelection()?.removeAllRanges()
  })

  it('auto-applies the active label to a selection', () => {
    const { props } = renderPanel()
    selectRange(0, 5)
    expect(props.onAddSpan).toHaveBeenCalledWith(0, 5, 'Hallo', ['Wichtig'])
  })

  it('keeps the selection pending without an active label; chip applies it', () => {
    const { props } = renderPanel()
    clearActiveLabel()
    selectRange(6, 10)
    expect(props.onAddSpan).not.toHaveBeenCalled()
    expect(screen.getByText(/annotation.angabe.selected/)).toBeInTheDocument()

    fireEvent.click(screen.getByText('2. Frage'))
    expect(props.onAddSpan).toHaveBeenCalledWith(6, 10, 'Welt', ['Frage'])
  })

  it('pending block: anchored comment moves into the comment input', () => {
    const { props } = renderPanel()
    clearActiveLabel()
    selectRange(0, 5)
    // The chip block's comment button (chat icon inside the pending block).
    const pendingBlock = screen.getByText(
      /annotation.angabe.selected/,
    ).parentElement!
    fireEvent.click(
      Array.from(pendingBlock.querySelectorAll('button')).find((b) =>
        b.textContent?.includes('annotation.angabe.comment'),
      )!,
    )
    // Comment input renders (text tab keeps sidebar-independent input state).
    fireEvent.click(screen.getByTestId('angabe-panel-tab-comments-angabe'))
    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'wichtig hier' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))
    expect(props.onAddComment).toHaveBeenCalledWith(
      'anchored',
      'wichtig hier',
      0,
      5,
      undefined,
    )
  })

  it('pending block: cancel clears the pending selection', () => {
    renderPanel()
    clearActiveLabel()
    selectRange(0, 5)
    fireEvent.click(screen.getByText('annotation.modal.cancel'))
    expect(
      screen.queryByText(/annotation.angabe.selected/),
    ).not.toBeInTheDocument()
  })

  it('renders highlights and opens the popover on click; label switch works', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    const highlight = document.querySelector('[data-angabe-highlight="s1"]')!
    expect(highlight).toBeTruthy()
    fireEvent.click(highlight)

    // Popover shows the span's label chip; open the picker and switch. Scope
    // the query to the popover — the toolbar chip also says "Frage".
    fireEvent.click(screen.getByTestId('ellipsis-icon').closest('button')!)
    const popover = screen
      .getByTestId('ellipsis-icon')
      .closest('div[class*="fixed"]') as HTMLElement
    fireEvent.click(within(popover).getByText('Frage').closest('button')!)
    expect(props.onUpdateSpanLabels).toHaveBeenCalledWith('s1', ['Frage'])
  })

  it('popover add-comment jumps to the comments tab with the span anchored', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    fireEvent.click(document.querySelector('[data-angabe-highlight="s1"]')!)
    fireEvent.click(screen.getByText('annotation.angabe.addCommentToHighlight'))

    // Tab switched; the comment input is span-anchored.
    expect(
      screen.getByText('annotation.angabe.commentOnHighlight'),
    ).toBeInTheDocument()
    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'Anmerkung' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))
    expect(props.onAddComment).toHaveBeenCalledWith(
      'anchored',
      'Anmerkung',
      0,
      5,
      's1',
    )
  })

  it('Delete removes the selected highlight (panel-scoped key)', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    fireEvent.click(document.querySelector('[data-angabe-highlight="s1"]')!)
    fireEvent.keyDown(screen.getByTestId('angabe-panel-text-angabe'), {
      key: 'Delete',
    })
    expect(props.onRemoveSpan).toHaveBeenCalledWith('s1')
  })

  it('digit keys toggle the active label; digit with pending applies it', () => {
    const { props } = renderPanel()
    const surface = screen.getByTestId('angabe-panel-text-angabe')

    // '1' deselects the mount-time active 'Wichtig' -> selection stays pending.
    fireEvent.keyDown(surface, { key: '1' })
    selectRange(0, 5)
    expect(props.onAddSpan).not.toHaveBeenCalled()

    // '2' with a pending selection applies 'Frage'.
    fireEvent.keyDown(surface, { key: '2' })
    expect(props.onAddSpan).toHaveBeenCalledWith(0, 5, 'Hallo', ['Frage'])
  })

  it('readOnly hides the toolbar and ignores selections', () => {
    const props = { ...baseProps(), readOnly: true }
    renderPanel(props as any)
    expect(screen.queryByText('Wichtig')).not.toBeInTheDocument()
    selectRange(0, 5)
    expect(props.onAddSpan).not.toHaveBeenCalled()
    expect(
      screen.queryByTestId('exam-panel-save-angabe'),
    ).not.toBeInTheDocument()
  })

  it('re-applies highlights after a comments↔text tab roundtrip', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    expect(document.querySelector('[data-angabe-highlight="s1"]')).toBeTruthy()
    fireEvent.click(screen.getByTestId('angabe-panel-tab-comments-angabe'))
    expect(document.querySelector('[data-angabe-highlight="s1"]')).toBeNull()
    fireEvent.click(screen.getByTestId('angabe-panel-tab-text-angabe'))
    expect(document.querySelector('[data-angabe-highlight="s1"]')).toBeTruthy()
  })

  it('minimize clears transient popover state', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    fireEvent.click(document.querySelector('[data-angabe-highlight="s1"]')!)
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('exam-panel-minimize-angabe'))
    fireEvent.click(screen.getByTestId('bookmark-tab-angabe'))
    expect(screen.queryByTestId('ellipsis-icon')).not.toBeInTheDocument()
  })

  it('save button persists the current value with a toast', async () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    renderPanel(props)

    fireEvent.click(screen.getByTestId('exam-panel-save-angabe'))
    await act(async () => {})
    expect(props.onSaveToDb).toHaveBeenCalledWith('angabe', props.angabeValue)
    expect(mockShowToast).toHaveBeenCalledWith(
      'labeling.legalMarkdown.savedToDb',
      'success',
    )
  })

  it('toasts the failure branch when the save rejects', async () => {
    const props = baseProps()
    props.onSaveToDb = jest.fn().mockRejectedValue(new Error('boom'))
    renderPanel(props as any)

    fireEvent.click(screen.getByTestId('exam-panel-save-angabe'))
    await act(async () => {})
    expect(mockShowToast).toHaveBeenCalledWith(
      'labeling.legalMarkdown.saveFailed',
      'error',
    )
  })
})
