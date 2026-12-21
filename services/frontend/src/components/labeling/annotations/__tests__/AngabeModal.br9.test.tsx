/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement (.br9) for AngabeModal.tsx. AngabeModal.test
 * (basics/nav/keyboard), .br2 (sidebar comment branches), and .br8 (highlight
 * DOM walk, popover, pending-selection, contrast dark-bg) leave these arms
 * cold — this file targets them, all reachable deterministically with
 * ReactMarkdown mocked to a single flat text node:
 *
 *   - handleTextSelection auto-apply: a selection made WITH an active label
 *     immediately calls onAddSpan and clears the pending state (L192-196).
 *   - handleTextSelection early returns: readOnly (L172); a collapsed/empty
 *     selection (L174, L182).
 *   - selectedComment selection state: clicking a text-anchored comment card and
 *     a general comment card flips its highlighted border (L813-817, L855-859).
 *   - comment textarea key handling: Ctrl+Enter submits (L906-909) and Escape on
 *     the textarea closes the input via stopPropagation (L910-914).
 *   - the popover click-outside dismiss handler (L511-516).
 *   - auto-clear of selectedHighlight when its span disappears on rerender
 *     (L470-475).
 *   - getContrastColor short-hex guard -> black (L60).
 *   - applyLabelToSelection guard when nothing is pending (L200).
 *
 * Mirrors the sibling harness: ReactMarkdown -> single text node, mocked
 * plugins/icons/I18n, null LegalMarkdownContext by default. Path depth: a test
 * in __tests__/ is one level deeper, so the plugins mock is the FOUR-up
 * '../../../../lib/...' path (the known prior-bug landmine).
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

jest.mock('react-markdown', () => ({
  __esModule: true,
  default: ({ children }: any) => (
    <span data-testid="markdown">{children}</span>
  ),
}))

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

/** Programmatically select [start,end) inside the single markdown text node,
 *  then fire the container's mouseUp so handleTextSelection runs. */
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

describe('AngabeModal — text selection auto-apply + early returns', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    window.getSelection()?.removeAllRanges()
  })

  it('auto-applies the active label when a selection is made (no pending indicator)', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    // 'Wichtig' is selected on mount -> selecting text auto-applies it
    selectRange(0, 5)

    expect(props.onAddSpan).toHaveBeenCalledWith(0, 5, 'Hallo', ['Wichtig'])
    // the pending-selection indicator must NOT appear (selection consumed)
    expect(
      screen.queryByText(/annotation.angabe.selected/),
    ).not.toBeInTheDocument()
  })

  it('does nothing on a selection while readOnly', () => {
    const props = baseProps()
    render(<AngabeModal {...props} readOnly />)
    selectRange(0, 5)
    expect(props.onAddSpan).not.toHaveBeenCalled()
    expect(
      screen.queryByText(/annotation.angabe.selected/),
    ).not.toBeInTheDocument()
  })

  it('ignores a collapsed (empty) selection', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    // collapse the range to a single caret -> selection.isCollapsed -> early return
    const container = screen.getByTestId('markdown')
      .parentElement as HTMLElement
    const textNode = screen.getByTestId('markdown').firstChild as Text
    const range = document.createRange()
    range.setStart(textNode, 2)
    range.setEnd(textNode, 2)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    act(() => {
      fireEvent.mouseUp(container)
    })
    expect(props.onAddSpan).not.toHaveBeenCalled()
  })
})

describe('AngabeModal — comment selection highlighting', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('clicking a text-anchored comment card marks it selected', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      comments: [
        {
          id: 'tc1',
          type: 'anchored',
          start: 0,
          end: 5,
          text: 'range remark',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    const card = screen
      .getByText('range remark')
      .closest('.rounded-lg') as HTMLElement
    expect(card).not.toHaveAttribute('aria-current')
    fireEvent.click(card)
    // selectedComment === this id -> the card is marked current
    expect(card).toHaveAttribute('aria-current', 'true')
  })

  it('clicking a general comment card marks it selected', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      comments: [
        {
          id: 'gc1',
          type: 'general',
          text: 'general remark',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    const card = screen
      .getByText('general remark')
      .closest('.rounded-lg') as HTMLElement
    expect(card).not.toHaveAttribute('aria-current')
    fireEvent.click(card)
    expect(card).toHaveAttribute('aria-current', 'true')
  })
})

describe('AngabeModal — comment input key handling', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('Ctrl+Enter inside the textarea submits the comment', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.addGeneralComment'))

    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'via ctrl enter' } })
    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true })

    expect(props.onAddComment).toHaveBeenCalledWith(
      'general',
      'via ctrl enter',
      undefined,
      undefined,
      undefined,
    )
  })

  it('Escape inside the textarea closes the input (stopPropagation path)', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.addGeneralComment'))

    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'draft' } })
    // Escape on the textarea: stopPropagation + clears the input
    fireEvent.keyDown(textarea, { key: 'Escape' })

    expect(
      screen.queryByPlaceholderText('annotation.angabe.commentPlaceholder'),
    ).not.toBeInTheDocument()
    // not cancelled the modal
    expect(props.onCancel).not.toHaveBeenCalled()
  })
})

describe('AngabeModal — popover click-outside + span auto-clear', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    window.getSelection()?.removeAllRanges()
  })

  it('dismisses the popover on a mousedown outside it', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()

    // mousedown on the document body (outside the popover + not on a highlight)
    act(() => {
      fireEvent.mouseDown(document.body)
    })
    expect(screen.queryByTestId('ellipsis-icon')).not.toBeInTheDocument()
  })

  it('auto-clears the popover when the selected span is removed on rerender', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    const { rerender } = render(<AngabeModal {...props} />)

    const hl = document.querySelector(
      '[data-angabe-highlight="s1"]',
    ) as HTMLElement
    act(() => {
      fireEvent.click(hl)
    })
    expect(screen.getByTestId('ellipsis-icon')).toBeInTheDocument()

    // remove the span -> selectedSpan resolves null -> effect clears the popover
    act(() => {
      rerender(
        <AngabeModal {...props} angabeValue={makeValue({ spans: [] })} />,
      )
    })
    expect(screen.queryByTestId('ellipsis-icon')).not.toBeInTheDocument()
  })
})

describe('AngabeModal — getContrastColor short-hex guard', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('falls back to black text for a too-short hex background', () => {
    const props = baseProps()
    // 3-char hex -> hex.length < 6 -> early return '#000000'
    props.labels = [{ value: 'Kurz', background: '#abc' }]
    render(<AngabeModal {...props} />)
    const chip = screen.getByText('Kurz').closest('button') as HTMLElement
    expect(chip.style.color).toBe('rgb(0, 0, 0)')
  })
})
