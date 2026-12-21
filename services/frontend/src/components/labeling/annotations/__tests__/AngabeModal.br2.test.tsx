/**
 * @jest-environment jsdom
 *
 * Branch coverage: AngabeModal.tsx — sidebar / comment-input branches the
 * primary AngabeModal.test leaves cold (all reached WITHOUT the DOM-walk text
 * selection path, so they stay deterministic in jsdom):
 *   - the per-span "add comment" button opening the input with a spanId, which
 *     renders the `commentOnHighlight` header variant (L751-756, L892-893).
 *   - inline span comments rendered under their span + their remove button
 *     (L774-794).
 *   - the anchored (text-range) comment-input header variant (L894-896) opened
 *     via the span "add comment" producing start/end.
 *   - text-anchored comment removal with stopPropagation (L823-832).
 *   - Escape clearing an open comment input rather than cancelling (L416-419).
 *   - the bottom dashed "add general comment" button (L944-953).
 *   - readOnly hiding the per-span action buttons.
 *
 * Mirrors the primary harness: ReactMarkdown -> single text node, mocked
 * plugins, icons, I18n, and a null LegalMarkdownContext by default.
 */
import { AngabeModal } from '@/components/labeling/annotations/AngabeModal'
import '@testing-library/jest-dom'
import { fireEvent, render, screen, within } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'en' }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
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

describe('AngabeModal — sidebar comment branches', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('per-span "add comment" opens the input with the commentOnHighlight header and submits a span comment', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    render(<AngabeModal {...props} />)

    // Click the span's "add comment" button (title addComment).
    fireEvent.click(screen.getByTitle('annotation.angabe.addComment'))

    // spanId set -> header reads commentOnHighlight.
    expect(
      screen.getByText('annotation.angabe.commentOnHighlight'),
    ).toBeInTheDocument()

    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'span note' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))

    expect(props.onAddComment).toHaveBeenCalledWith(
      'anchored',
      'span note',
      0,
      5,
      's1',
    )
  })

  it('renders inline comments linked to a span and removes one', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      spans: [span()],
      comments: [
        {
          id: 'sc1',
          type: 'anchored',
          spanId: 's1',
          text: 'inline span comment',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    expect(screen.getByText('inline span comment')).toBeInTheDocument()
    // The inline comment row owns its own remove button.
    const row = screen.getByText('inline span comment').closest('div')!
    fireEvent.click(within(row).getByTestId('x-mark').closest('button')!)
    expect(props.onRemoveComment).toHaveBeenCalledWith('sc1')
  })

  it('removing a text-anchored comment stops propagation and calls onRemoveComment', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      comments: [
        {
          id: 'tc1',
          type: 'anchored',
          start: 2,
          end: 8,
          text: 'range comment',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    expect(screen.getByText('[2-8]')).toBeInTheDocument()
    const card = screen.getByText('range comment').closest('div')!
    fireEvent.click(within(card).getByTestId('x-mark').closest('button')!)
    expect(props.onRemoveComment).toHaveBeenCalledWith('tc1')
  })

  it('Escape with an open comment input closes the input instead of cancelling', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)

    // open the general comment input via the bottom dashed button
    fireEvent.click(screen.getByText('annotation.angabe.addGeneralComment'))
    expect(
      screen.getByPlaceholderText('annotation.angabe.commentPlaceholder'),
    ).toBeInTheDocument()

    // window-level Escape: showCommentInput is set, so onCancel must NOT fire.
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(props.onCancel).not.toHaveBeenCalled()
    expect(
      screen.queryByPlaceholderText('annotation.angabe.commentPlaceholder'),
    ).not.toBeInTheDocument()
  })

  it('hides the per-span action buttons via the hidden class in readOnly mode', () => {
    const props = baseProps()
    props.angabeValue = makeValue({ spans: [span()] })
    render(<AngabeModal {...props} readOnly />)

    // The span snippet + its action buttons stay in the DOM, but the action
    // group wrapper carries the `hidden` class (readOnly conditional).
    const addCommentBtn = screen.getByTitle('annotation.angabe.addComment')
    const actionGroup = addCommentBtn.parentElement as HTMLElement
    expect(actionGroup.className).toContain('hidden')

    // bottom "add general comment" button IS suppressed entirely in readOnly
    // (it renders only when !readOnly).
    expect(
      screen.queryByText('annotation.angabe.addGeneralComment'),
    ).not.toBeInTheDocument()
  })
})
