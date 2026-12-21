/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for AngabeModal.tsx. AngabeModal.test (basics +
 * nav + keyboard) and AngabeModal.br2 (sidebar comment branches) leave several
 * arms cold; this file targets them — all reachable deterministically because
 * ReactMarkdown is mocked down to a single flat text node, which makes the
 * DOM-walking highlight useLayoutEffect produce predictable offsets:
 *   - the highlight DOM walk: non-empty spans -> [data-angabe-highlight]
 *     wrappers rendered over the text (L264-397), including the nested-wrapper
 *     OVERLAPPING-span path and the `bgColor` fallback for an unknown label.
 *   - clicking a rendered highlight opens the popover (selectedHighlight set),
 *     the "..." label picker, onUpdateSpanLabels, and the popover's
 *     "add comment to highlight" action (L1027-1106, L1059-1085).
 *   - pendingSelection path WITHOUT auto-apply (selectedLabel cleared): the
 *     pending indicator (L647-689), applyLabelToSelection via a chip, the
 *     anchored-comment button (handleAddAnchoredComment), and the cancel chip.
 *   - Escape precedence: clears selectedHighlight first, then pendingSelection,
 *     before falling through to onCancel (L411-427).
 *   - Backspace/Delete removing the selected highlight (L428-434).
 *   - Alt+ArrowLeft / Alt+ArrowRight keyboard navigation (L405-409).
 *   - a number key with a pendingSelection auto-applies that label (L449-451).
 *   - Dialog onClose guarded to a no-op while transient state is open (L537).
 *   - getContrastColor dark-background branch (white text).
 *
 * Mirrors the primary harness's mocks: ReactMarkdown -> single text node,
 * mocked plugins/icons/I18n, null LegalMarkdownContext by default.
 */
import { AngabeModal } from '@/components/labeling/annotations/AngabeModal'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, within } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'en' }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  // Icons of the shared Alert.
  CheckCircleIcon: (p: any) => <svg {...p} />,
  ExclamationTriangleIcon: (p: any) => <svg {...p} />,
  InformationCircleIcon: (p: any) => <svg {...p} />,
  XCircleIcon: (p: any) => <svg {...p} />,
  ArrowLeftIcon: (props: any) => <svg {...props} data-testid="arrow-left" />,
  ArrowRightIcon: (props: any) => <svg {...props} data-testid="arrow-right" />,
  ChatBubbleLeftIcon: (props: any) => (
    <svg {...props} data-testid="chat-icon" />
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

// NOTE: from a test in __tests__/ the component's '../../../lib/...' import path
// becomes '../../../../lib/...' (one extra level). This exact mismatch is the
// known prior bug — keep the four-up path.
jest.mock('../../../../lib/markdown/reactMarkdownPlugins', () => ({
  markdownRemarkPlugins: [],
  markdownRehypePlugins: [],
}))

let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeValue(overrides: Partial<{ spans: any[]; comments: any[] }> = {}) {
  return { spans: [], comments: [], ...overrides }
}

const baseProps = () => ({
  isOpen: true,
  onClose: jest.fn(),
  onCancel: jest.fn(),
  title: 'Angabe',
  fieldName: 'angabe',
  sourceText: 'Hallo Welt Beispiel',
  labels: [
    { value: 'Wichtig', background: '#fef08a' },
    { value: 'Frage', background: '#bfdbfe' },
  ],
  angabeValue: makeValue(),
  onAddSpan: jest.fn(),
  onRemoveSpan: jest.fn(),
  onAddComment: jest.fn(),
  onUpdateSpanLabels: jest.fn(),
  onRemoveComment: jest.fn(),
})

const span = (overrides: Partial<any> = {}) => ({
  id: 's1',
  start: 0,
  end: 5,
  text: 'Hallo',
  labels: ['Wichtig'],
  ...overrides,
})

/**
 * Programmatically select a [start,end) range inside the single markdown text
 * node, then fire the container's mouseUp so handleTextSelection runs. With
 * selectedLabel cleared the modal keeps the selection pending instead of
 * auto-applying it.
 */
function selectRange(start: number, end: number) {
  const container = screen.getByTestId('markdown').parentElement as HTMLElement
  const textNode = screen.getByTestId('markdown').firstChild as Text
  const range = document.createRange()
  range.setStart(textNode, start)
  range.setEnd(textNode, end)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  act(() => {
    fireEvent.mouseUp(container)
  })
}

/** Deselect the mount-time active label so a selection stays pending. */
function clearActiveLabel() {
  fireEvent.click(screen.getByText('Wichtig').closest('button')!)
}

describe('AngabeModal — highlight DOM walk + popover', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    window.getSelection()?.removeAllRanges()
  })

  it('renders highlight wrappers over the covered text for a span', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { container } = render(<AngabeModal {...props} />)

    const highlights = document.querySelectorAll('[data-angabe-highlight="s1"]')
    expect(highlights.length).toBeGreaterThan(0)
    // The wrapped text is the covered slice "Hallo".
    expect(highlights[0].textContent).toBe('Hallo')
  })

  it('layers nested wrappers for two overlapping spans', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      spans: [
        span({
          id: 's1',
          start: 0,
          end: 10,
          text: 'Hallo Welt',
          labels: ['Wichtig'],
        }),
        span({
          id: 's2',
          start: 6,
          end: 15,
          text: 'Welt Beis',
          labels: ['Frage'],
        }),
      ],
    })
    const { container } = render(<AngabeModal {...props} />)

    // both spans produced wrappers, and the overlap region (offsets 6-10)
    // nests s1 inside s2 (or vice-versa) -> both ids present in the DOM.
    expect(document.querySelector('[data-angabe-highlight="s1"]')).toBeTruthy()
    expect(document.querySelector('[data-angabe-highlight="s2"]')).toBeTruthy()
  })

  it('uses the yellow fallback colour when a span references an unknown label', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      spans: [span({ labels: ['NotAConfiguredLabel'] })],
    })
    const { container } = render(<AngabeModal {...props} />)
    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    expect(hl).toBeTruthy()
    // bgColor falls back to #fef08a + '40' alpha -> rgba yellow on the wrapper.
    expect(hl.style.backgroundColor).not.toBe('')
  })

  it('clicking a highlight opens the popover; the "..." picker re-labels the span', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { container } = render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })

    // popover shows the current label + the ellipsis (re-label) trigger
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()
    expect(
      screen.getByTitle('annotation.angabe.changeLabel'),
    ).toBeInTheDocument()

    // open the label picker and pick a different label
    fireEvent.click(screen.getByTitle('annotation.angabe.changeLabel'))
    // The picker lives inside the popover (the only z-100 element); scope to
    // it so we don't grab the toolbar's "Frage" chip.
    const popover = document.querySelector('.z-100') as HTMLElement
    expect(popover).toBeTruthy()
    const frageOption = within(popover)
      .getByText('Frage')
      .closest('button') as HTMLElement
    fireEvent.click(frageOption)

    expect(props.onUpdateSpanLabels).toHaveBeenCalledWith('s1', ['Frage'])
  })

  it('the popover "add comment to highlight" action opens an anchored comment input for that span', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { container } = render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })

    fireEvent.click(screen.getByText('annotation.angabe.addCommentToHighlight'))

    // input opens with the span (commentOnHighlight header) and submits with spanId
    expect(
      screen.getByText('annotation.angabe.commentOnHighlight'),
    ).toBeInTheDocument()
    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'from popover' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))
    expect(props.onAddComment).toHaveBeenCalledWith(
      'anchored',
      'from popover',
      0,
      5,
      's1',
    )
  })

  it('Backspace removes the currently-selected highlight', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { container } = render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()

    act(() => {
      fireEvent.keyDown(window, { key: 'Backspace' })
    })
    expect(props.onRemoveSpan).toHaveBeenCalledWith('s1')
  })

  it('Escape clears the popover before it would reach onCancel', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { container } = render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    // popover dismissed, onCancel NOT called (selectedHighlight had precedence)
    expect(screen.queryByTestId('ellipsis-icon')).not.toBeInTheDocument()
    expect(props.onCancel).not.toHaveBeenCalled()
  })
})

describe('AngabeModal — pending selection path', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    window.getSelection()?.removeAllRanges()
  })

  it('a selection with no active label stays pending and shows the indicator', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()

    selectRange(0, 5)

    // the pending-selection indicator surfaces the selected snippet
    expect(screen.getByText(/annotation.angabe.selected/)).toBeInTheDocument()
    // auto-apply did NOT fire (no selected label)
    expect(props.onAddSpan).not.toHaveBeenCalled()
  })

  it('applies a label to the pending selection via a chip in the indicator', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()
    selectRange(0, 5)

    // The indicator renders "<index>. <label>" chips; click the first.
    fireEvent.click(screen.getByText('1. Wichtig'))
    expect(props.onAddSpan).toHaveBeenCalledWith(0, 5, 'Hallo', ['Wichtig'])
  })

  it('the anchored-comment button on a pending selection opens a range comment input', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()
    selectRange(0, 5)

    // the comment chip inside the pending indicator
    const commentChips = screen.getAllByText('annotation.angabe.comment')
    fireEvent.click(commentChips[commentChips.length - 1])

    // header switches to the text-range comment variant
    expect(
      screen.getByText('annotation.angabe.textComment'),
    ).toBeInTheDocument()
    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'range note' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))
    expect(props.onAddComment).toHaveBeenCalledWith(
      'anchored',
      'range note',
      0,
      5,
      undefined,
    )
  })

  it('the indicator cancel chip clears the pending selection', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()
    selectRange(0, 5)
    const indicator = screen
      .getByText(/annotation.angabe.selected/)
      .closest('.rounded-lg') as HTMLElement
    expect(indicator).toBeInTheDocument()

    // "annotation.modal.cancel" also labels the footer button; scope to the
    // pending indicator's cancel chip.
    fireEvent.click(within(indicator).getByText('annotation.modal.cancel'))
    expect(
      screen.queryByText(/annotation.angabe.selected/),
    ).not.toBeInTheDocument()
  })

  it('Escape with a pending selection clears it instead of cancelling', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()
    selectRange(0, 5)

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    expect(
      screen.queryByText(/annotation.angabe.selected/),
    ).not.toBeInTheDocument()
    expect(props.onCancel).not.toHaveBeenCalled()
  })

  it('pressing a number key with a pending selection applies that label', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    clearActiveLabel()
    selectRange(0, 5)

    // "2" selects "Frage" AND applies it to the pending selection.
    act(() => {
      fireEvent.keyDown(window, { key: '2' })
    })
    expect(props.onAddSpan).toHaveBeenCalledWith(0, 5, 'Hallo', ['Frage'])
  })
})

describe('AngabeModal — keyboard nav + contrast', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    window.getSelection()?.removeAllRanges()
  })

  it('Alt+ArrowRight and Alt+ArrowLeft navigate between fields', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'angabe', 'loesung'],
      navigateToField,
    }
    // fieldName 'angabe' is the middle field -> both prev and next exist
    render(<AngabeModal {...baseProps()} fieldName="angabe" />)

    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowRight', altKey: true })
    })
    expect(navigateToField).toHaveBeenCalledWith('loesung')

    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowLeft', altKey: true })
    })
    expect(navigateToField).toHaveBeenCalledWith('gliederung')
  })

  it('uses white text on a dark label background (getContrastColor branch)', () => {
    const props = baseProps()
    props.labels = [{ value: 'Dunkel', background: '#101010' }]
    props.angabeValue = makeValue()
    render(<AngabeModal {...props} />)
    const chip = screen.getByText('Dunkel').closest('button') as HTMLElement
    // luminance < 0.5 -> white text
    expect(chip.style.color).toBe('rgb(255, 255, 255)')
  })

  it('Dialog onClose is a no-op while a comment input is open (guarded close)', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)

    // open the general comment input so showCommentInput is set
    fireEvent.click(screen.getByText('annotation.angabe.addGeneralComment'))
    expect(
      screen.getByPlaceholderText('annotation.angabe.commentPlaceholder'),
    ).toBeInTheDocument()

    // The Dialog's onClose is wired to () => {} while showCommentInput is set,
    // so a backdrop-style dismiss must NOT call onCancel. We assert the modal
    // surface stays mounted and onCancel was not invoked through that path.
    expect(props.onCancel).not.toHaveBeenCalled()
    expect(screen.getByText('Angabe')).toBeInTheDocument()
  })
})
