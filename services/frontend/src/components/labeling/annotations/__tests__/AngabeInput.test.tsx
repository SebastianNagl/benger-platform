/**
 * @jest-environment jsdom
 */
import AngabeInput from '@/components/labeling/annotations/AngabeInput'
import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'en' }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  DocumentTextIcon: (props: any) => <svg {...props} data-testid="doc-icon" />,
  PencilSquareIcon: (props: any) => (
    <svg {...props} data-testid="pencil-icon" />
  ),
}))

// resolveDataBinding maps "$sachverhalt" -> taskData.sachverhalt. Keep the real
// contract small and assertable instead of pulling in the binding internals.
jest.mock('@/lib/labelConfig/dataBinding', () => ({
  resolveDataBinding: (binding: string, taskData: any) => {
    if (typeof binding === 'string' && binding.startsWith('$')) {
      return taskData?.[binding.slice(1)]
    }
    return binding
  },
}))

// AngabeModal pulls in react-markdown + headlessui Dialog + selection logic;
// replace it with a harness that surfaces the props AngabeInput wires and lets
// us drive the span/comment callbacks directly.
const mockModal = jest.fn()
jest.mock('../AngabeModal', () => ({
  AngabeModal: (props: any) => {
    mockModal(props)
    if (!props.isOpen) return null
    return (
      <div data-testid="angabe-modal">
        <span data-testid="modal-title">{props.title}</span>
        <span data-testid="modal-readonly">{String(!!props.readOnly)}</span>
        <span data-testid="modal-source">{props.sourceText}</span>
        <span data-testid="modal-labels">{JSON.stringify(props.labels)}</span>
        <span data-testid="modal-spans">{props.angabeValue.spans.length}</span>
        <span data-testid="modal-comments">
          {props.angabeValue.comments.length}
        </span>
        <button
          data-testid="add-span"
          onClick={() => props.onAddSpan(0, 4, 'Text', ['Wichtig'])}
        >
          add span
        </button>
        <button
          data-testid="add-comment"
          onClick={() => props.onAddComment('general', 'a note')}
        >
          add comment
        </button>
        <button data-testid="modal-close" onClick={props.onClose}>
          close
        </button>
      </div>
    )
  },
}))

let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeConfig(props: Record<string, any> = {}, children: any[] = []) {
  return {
    type: 'Angabe',
    name: 'angabe',
    props: { name: 'angabe', value: '$sachverhalt', ...props },
    children,
  }
}

const baseProps = () => ({
  config: makeConfig(),
  taskData: { id: 'task-1', sachverhalt: 'Der lange Sachverhalt.' },
  taskId: 'task-1',
  value: undefined,
  onChange: jest.fn(),
  onAnnotation: jest.fn(),
})

// v3 draft storage (see lib/labeling/legalDraft.ts; `anon` = no session
// user recorded in tests): AngabeInput serializes
// its {spans, comments} object as the string payload of a StoredDraft.
const ANGABE_DRAFT_KEY = 'benger_legal_draft_v3_anon_task-1_angabe'
const seedAngabeDraft = (v: object) =>
  localStorage.setItem(
    ANGABE_DRAFT_KEY,
    JSON.stringify({ value: JSON.stringify(v), savedAt: Date.now() }),
  )
const readAngabeDraft = (): any | null => {
  const raw = localStorage.getItem(ANGABE_DRAFT_KEY)
  return raw ? JSON.parse(JSON.parse(raw).value) : null
}

function makeContext(overrides: Record<string, any> = {}) {
  return {
    registerField: jest.fn(),
    unregisterField: jest.fn(),
    setActiveModal: jest.fn(),
    activeModal: null,
    ...overrides,
  }
}

const LABEL_CHILD = {
  type: 'Label',
  name: '',
  props: { value: 'Wichtig', background: '#fef08a' },
  children: [],
}

describe('AngabeInput', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('renders the empty "open" state and opens the modal on click', () => {
    render(<AngabeInput {...baseProps()} />)

    expect(screen.getByText('annotation.angabe.open')).toBeInTheDocument()
    expect(screen.getByTestId('doc-icon')).toBeInTheDocument()
    expect(screen.queryByTestId('angabe-modal')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(screen.getByTestId('angabe-modal')).toBeInTheDocument()
  })

  it('resolves the source markdown via data binding and parses <Label> children', () => {
    render(
      <AngabeInput {...baseProps()} config={makeConfig({}, [LABEL_CHILD])} />,
    )
    fireEvent.click(screen.getByText('annotation.angabe.open'))

    expect(screen.getByTestId('modal-source')).toHaveTextContent(
      'Der lange Sachverhalt.',
    )
    expect(screen.getByTestId('modal-labels')).toHaveTextContent(
      JSON.stringify([{ value: 'Wichtig', background: '#fef08a' }]),
    )
  })

  it('wires case-side extra sections (Bearbeitervermerk/Zusatzmaterial) to the modal', () => {
    render(
      <AngabeInput
        {...baseProps()}
        config={makeConfig({
          bearbeitervermerk: '$bearbeitervermerk',
          zusatzmaterial: '$zusatzmaterial',
        })}
        taskData={{
          id: 'task-1',
          sachverhalt: 'Der lange Sachverhalt.',
          bearbeitervermerk: 'Nur Frage 1.',
          zusatzmaterial: '§433 BGB',
        }}
      />,
    )
    fireEvent.click(screen.getByText('annotation.angabe.open'))

    const sections = mockModal.mock.calls.at(-1)?.[0]?.extraSections
    expect(sections?.map((s: any) => s.text)).toEqual([
      'Nur Frage 1.',
      '§433 BGB',
    ])
    // The highlightable sourceText stays the PURE Sachverhalt — span offsets
    // anchor to it, so the parts must never be merged in.
    expect(screen.getByTestId('modal-source')).toHaveTextContent(
      'Der lange Sachverhalt.',
    )
  })

  it('passes empty extra sections when the parts are absent or unbound', () => {
    render(
      <AngabeInput
        {...baseProps()}
        config={makeConfig({ bearbeitervermerk: '$bearbeitervermerk' })}
      />,
    )
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(mockModal.mock.calls.at(-1)?.[0]?.extraSections).toEqual([])
  })

  it('renders the "edit" state with counts when an external value has content', () => {
    render(
      <AngabeInput
        {...baseProps()}
        value={{
          spans: [
            { id: 's1', start: 0, end: 3, text: 'Der', labels: ['Wichtig'] },
          ],
          comments: [
            {
              id: 'c1',
              type: 'general',
              text: 'note',
              created_at: '2026-01-01T00:00:00Z',
            },
          ],
        }}
      />,
    )
    expect(screen.getByText('annotation.angabe.edit')).toBeInTheDocument()
    expect(screen.getByTestId('pencil-icon')).toBeInTheDocument()
    // count suffix renders both i18n keys with the 1/1 counts. The keys appear
    // in multiple ancestor textContents (button + span), so use getAllByText.
    expect(
      screen.getAllByText(/annotation\.angabe\.highlights/).length,
    ).toBeGreaterThan(0)
    expect(
      screen.getAllByText(/annotation\.angabe\.comment/).length,
    ).toBeGreaterThan(0)
  })

  it('seeds from a persisted localStorage draft', () => {
    seedAngabeDraft({
      spans: [{ id: 's1', start: 0, end: 1, text: 'D', labels: [] }],
      comments: [],
    })
    render(<AngabeInput {...baseProps()} />)
    // draft has a span -> edit state
    expect(screen.getByText('annotation.angabe.edit')).toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.angabe.edit'))
    expect(screen.getByTestId('modal-spans')).toHaveTextContent('1')
  })

  it('adding a span notifies onChange + onAnnotation and saves the draft', async () => {
    const props = baseProps()
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))

    fireEvent.click(screen.getByTestId('add-span'))

    await waitFor(() =>
      expect(props.onAnnotation).toHaveBeenCalledWith(
        expect.objectContaining({
          from_name: 'angabe',
          to_name: 'sachverhalt',
          type: 'angabe',
          value: expect.objectContaining({
            spans: expect.arrayContaining([
              expect.objectContaining({ text: 'Text', labels: ['Wichtig'] }),
            ]),
          }),
        }),
      ),
    )
    expect(props.onChange).toHaveBeenCalledWith(
      expect.objectContaining({ spans: expect.any(Array) }),
    )

    const stored = readAngabeDraft()
    expect(stored.spans).toHaveLength(1)
  })

  it('adding a general comment persists it through to the draft', async () => {
    const props = baseProps()
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))

    fireEvent.click(screen.getByTestId('add-comment'))

    await waitFor(() => {
      const stored = readAngabeDraft() ?? {}
      expect(stored.comments).toHaveLength(1)
      expect(stored.comments[0]).toMatchObject({
        type: 'general',
        text: 'a note',
      })
    })
  })

  it('uses the read-only view title and passes no-op handlers when readOnly', () => {
    const onSaveToDb = jest.fn()
    render(
      <AngabeInput
        {...baseProps()}
        value={{
          spans: [{ id: 's1', start: 0, end: 3, text: 'Der', labels: [] }],
          comments: [],
        }}
        readOnly
        onSaveToDb={onSaveToDb}
      />,
    )
    fireEvent.click(screen.getByText('annotation.angabe.edit'))

    expect(screen.getByTestId('modal-readonly')).toHaveTextContent('true')
    expect(screen.getByTestId('modal-title')).toHaveTextContent(
      'annotation.angabe.view',
    )
    const lastProps = mockModal.mock.calls.at(-1)![0]
    expect(lastProps.onSaveToDb).toBeUndefined()

    // readOnly span add is a no-op: nothing persisted, count stays at 1
    fireEvent.click(screen.getByTestId('add-span'))
    expect(screen.getByTestId('modal-spans')).toHaveTextContent('1')
    expect(localStorage.getItem(ANGABE_DRAFT_KEY)).toBeNull()
  })

  it('registers with the context (incl. linkedTo) and opens when activeModal matches', async () => {
    mockContext = makeContext({ activeModal: 'angabe' })
    render(
      <AngabeInput
        {...baseProps()}
        config={makeConfig({ linkedTo: 'gliederung' })}
      />,
    )

    expect(mockContext.registerField).toHaveBeenCalledWith({
      name: 'angabe',
      type: 'angabe',
      linkedTo: 'gliederung',
    })
    await waitFor(() =>
      expect(screen.getByTestId('angabe-modal')).toBeInTheDocument(),
    )
  })

  it('sets the context activeModal on open and clears it on close', () => {
    mockContext = makeContext()
    render(<AngabeInput {...baseProps()} />)

    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(mockContext.setActiveModal).toHaveBeenCalledWith('angabe')

    fireEvent.click(screen.getByTestId('modal-close'))
    expect(mockContext.setActiveModal).toHaveBeenCalledWith(null)
  })

  it('clears local value when the external value transitions to null', async () => {
    const props = baseProps()
    const { rerender } = render(
      <AngabeInput
        {...props}
        value={{
          spans: [{ id: 's1', start: 0, end: 3, text: 'Der', labels: [] }],
          comments: [],
        }}
      />,
    )
    expect(screen.getByText('annotation.angabe.edit')).toBeInTheDocument()

    rerender(<AngabeInput {...props} value={null} />)

    await waitFor(() =>
      expect(screen.getByText('annotation.angabe.open')).toBeInTheDocument(),
    )
  })

  it('renders the config hint when provided', () => {
    render(
      <AngabeInput
        {...baseProps()}
        config={makeConfig({ hint: 'mark spans' })}
      />,
    )
    expect(screen.getByText('mark spans')).toBeInTheDocument()
  })
})
