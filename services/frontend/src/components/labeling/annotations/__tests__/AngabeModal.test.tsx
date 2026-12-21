/**
 * @jest-environment jsdom
 *
 * AngabeModal renders read-only markdown text in a HeadlessUI Dialog and layers
 * highlight spans / comments over it. ReactMarkdown ships ESM and the real
 * highlight algorithm walks the rendered DOM, so we replace ReactMarkdown with
 * a single-text-node harness — that keeps the DOM-walking useLayoutEffect
 * deterministic (one text node = predictable offsets) while exercising the real
 * segment/wrapper code that produces `[data-angabe-highlight]` elements.
 */
import { AngabeModal } from '@/components/labeling/annotations/AngabeModal'
import '@testing-library/jest-dom'
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'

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

// Render the markdown source as ONE flat text node so the highlight DOM walk
// has predictable absolute offsets (no nested <p> splitting the text run).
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

describe('AngabeModal', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('renders nothing visible when closed', () => {
    render(<AngabeModal {...baseProps()} isOpen={false} />)
    expect(screen.queryByText('Angabe')).not.toBeInTheDocument()
  })

  it('renders the title, source markdown, and the label picker buttons', () => {
    render(<AngabeModal {...baseProps()} />)
    expect(screen.getByText('Angabe')).toBeInTheDocument()
    expect(screen.getByTestId('markdown')).toHaveTextContent(
      'Hallo Welt Beispiel',
    )
    // label chips carry the index hint + label value
    expect(screen.getByText('Wichtig')).toBeInTheDocument()
    expect(screen.getByText('Frage')).toBeInTheDocument()
  })

  it('renders the empty-text placeholder when sourceText is blank', () => {
    render(<AngabeModal {...baseProps()} sourceText="" />)
    expect(screen.getByText('annotation.modal.noText')).toBeInTheDocument()
  })

  it('toggles the selected label off when the active chip is clicked again', () => {
    render(<AngabeModal {...baseProps()} />)
    // first label is selected on mount (ring-2 class present)
    const wichtig = screen.getByText('Wichtig').closest('button')!
    expect(wichtig.className).toContain('ring-2')
    fireEvent.click(wichtig)
    expect(wichtig.className).not.toContain('ring-2')
    // clicking a different label selects it
    const frage = screen.getByText('Frage').closest('button')!
    fireEvent.click(frage)
    expect(frage.className).toContain('ring-2')
  })

  it('shows the highlights sidebar with the span text and removes a span', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      spans: [
        { id: 's1', start: 0, end: 5, text: 'Hallo', labels: ['Wichtig'] },
      ],
    })
    render(<AngabeModal {...props} />)

    expect(
      screen.getByText('annotation.angabe.highlightsCount'),
    ).toBeInTheDocument()
    // sidebar shows the span snippet; remove button calls onRemoveSpan
    fireEvent.click(screen.getByTitle('annotation.angabe.removeHighlight'))
    expect(props.onRemoveSpan).toHaveBeenCalledWith('s1')
  })

  it('opens the general comment input and submits a comment', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)

    // toolbar comment button (first occurrence) opens the input
    fireEvent.click(screen.getAllByText('annotation.angabe.comment')[0])
    const textarea = screen.getByPlaceholderText(
      'annotation.angabe.commentPlaceholder',
    )
    fireEvent.change(textarea, { target: { value: 'a note' } })
    fireEvent.click(screen.getByText('annotation.angabe.submitComment'))

    expect(props.onAddComment).toHaveBeenCalledWith(
      'general',
      'a note',
      undefined,
      undefined,
      undefined,
    )
  })

  it('does not submit a blank/whitespace comment', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    fireEvent.click(screen.getAllByText('annotation.angabe.comment')[0])
    const submit = screen.getByText(
      'annotation.angabe.submitComment',
    ) as HTMLButtonElement
    expect(submit).toBeDisabled()
  })

  it('renders existing general comments and removes one', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      comments: [
        {
          id: 'c1',
          type: 'general',
          text: 'General remark',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    expect(screen.getByText('General remark')).toBeInTheDocument()
    // the general comment card (closest div to the <p>) owns the remove button
    const card = screen.getByText('General remark').closest('div')!
    fireEvent.click(within(card).getByTestId('x-mark').closest('button')!)
    expect(props.onRemoveComment).toHaveBeenCalledWith('c1')
  })

  it('renders text-anchored comments with their offset range', () => {
    const props = baseProps()
    props.angabeValue = makeValue({
      comments: [
        {
          id: 'c2',
          type: 'anchored',
          start: 0,
          end: 5,
          text: 'Anchored note',
          created_at: '2026-06-15T10:00:00Z',
        },
      ],
    })
    render(<AngabeModal {...props} />)

    expect(screen.getByText('Anchored note')).toBeInTheDocument()
    expect(screen.getByText('[0-5]')).toBeInTheDocument()
  })

  it('hides navigation when fewer than two navigable fields exist', () => {
    mockContext = { getNavigableFields: () => ['angabe'] }
    render(<AngabeModal {...baseProps()} />)
    expect(screen.queryByTestId('arrow-left')).not.toBeInTheDocument()
  })

  it('shows navigation + position and navigates to the next field', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['angabe', 'gliederung'],
      navigateToField,
    }
    render(<AngabeModal {...baseProps()} />)

    expect(screen.getByTestId('arrow-left')).toBeInTheDocument()
    expect(screen.getByText('(1 / 2)')).toBeInTheDocument()

    // previous disabled at index 0
    fireEvent.click(screen.getByTestId('arrow-left').closest('button')!)
    expect(navigateToField).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('arrow-right').closest('button')!)
    expect(navigateToField).toHaveBeenCalledWith('gliederung')
  })

  it('Ctrl+S triggers onSaveToDb and shows the saved toast', async () => {
    const props = baseProps()
    const onSaveToDb = jest.fn().mockResolvedValue(undefined)
    render(<AngabeModal {...props} onSaveToDb={onSaveToDb} />)

    fireEvent.keyDown(window, { key: 's', ctrlKey: true })

    await waitFor(() =>
      expect(onSaveToDb).toHaveBeenCalledWith('angabe', props.angabeValue),
    )
    expect(
      await screen.findByText('annotation.modal.saved'),
    ).toBeInTheDocument()
  })

  it('Ctrl+S surfaces a save-failed toast when onSaveToDb rejects', async () => {
    const props = baseProps()
    const onSaveToDb = jest.fn().mockRejectedValue(new Error('boom'))
    render(<AngabeModal {...props} onSaveToDb={onSaveToDb} />)

    fireEvent.keyDown(window, { key: 's', ctrlKey: true })

    expect(
      await screen.findByText('annotation.modal.saveFailed'),
    ).toBeInTheDocument()
  })

  it('Escape with no transient state calls onCancel', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(props.onCancel).toHaveBeenCalled()
  })

  it('number keys 1-9 toggle the matching label selection', () => {
    render(<AngabeModal {...baseProps()} />)
    // label 1 (Wichtig) is selected on mount; pressing "1" toggles it off
    const wichtig = screen.getByText('Wichtig').closest('button')!
    fireEvent.keyDown(window, { key: '1' })
    expect(wichtig.className).not.toContain('ring-2')
    // pressing "2" selects Frage
    const frage = screen.getByText('Frage').closest('button')!
    fireEvent.keyDown(window, { key: '2' })
    expect(frage.className).toContain('ring-2')
  })

  it('renders only a Close button and hides the toolbar in readOnly mode', () => {
    render(<AngabeModal {...baseProps()} readOnly />)
    expect(screen.getByText('annotation.modal.close')).toBeInTheDocument()
    expect(screen.queryByText('annotation.modal.save')).not.toBeInTheDocument()
  })

  it('save (footer) calls onClose; cancel calls onCancel', () => {
    const props = baseProps()
    render(<AngabeModal {...props} />)
    fireEvent.click(screen.getByText('annotation.modal.save'))
    expect(props.onClose).toHaveBeenCalled()
    fireEvent.click(screen.getByText('annotation.modal.cancel'))
    expect(props.onCancel).toHaveBeenCalled()
  })
})
