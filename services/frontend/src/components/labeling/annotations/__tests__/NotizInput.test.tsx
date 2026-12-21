/**
 * @jest-environment jsdom
 */
import NotizInput from '@/components/labeling/annotations/NotizInput'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'en' }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  DocumentTextIcon: (props: any) => <svg {...props} data-testid="doc-icon" />,
  PencilSquareIcon: (props: any) => (
    <svg {...props} data-testid="pencil-icon" />
  ),
}))

// Spy on the platform data-binding helper so we can assert the debounced
// annotation result shape without pulling in the whole markdown stack.
const mockBuildAnnotationResult = jest.fn((name, _label, value, toName) => ({
  from_name: name,
  to_name: toName,
  type: 'notizen',
  value,
}))
jest.mock('@/lib/labelConfig/dataBinding', () => ({
  buildAnnotationResult: (...args: any[]) => mockBuildAnnotationResult(...args),
}))

// LegalMarkdownModal drags in MilkdownEditor + headlessui Dialog; replace it
// with a controlled textarea harness that exposes the props NotizInput wires.
const mockModal = jest.fn()
jest.mock('../LegalMarkdownModal', () => ({
  LegalMarkdownModal: (props: any) => {
    mockModal(props)
    if (!props.isOpen) return null
    return (
      <div data-testid="legal-modal">
        <span data-testid="modal-title">{props.title}</span>
        <span data-testid="modal-readonly">{String(!!props.readOnly)}</span>
        <textarea
          data-testid="modal-textarea"
          value={props.value}
          placeholder={props.placeholder}
          onChange={(e) => props.onChange(e.target.value)}
        />
        <button data-testid="modal-close" onClick={props.onClose}>
          close
        </button>
      </div>
    )
  },
}))

// Drive the context-sync effect (open-via-activeModal). Default: no provider.
let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeConfig(props: Record<string, any> = {}) {
  return {
    type: 'Notizen',
    name: 'notizen',
    props: { name: 'notizen', ...props },
    children: [],
  }
}

const baseProps = () => ({
  config: makeConfig(),
  taskData: { id: 'task-1' },
  taskId: 'task-1',
  value: undefined,
  onChange: jest.fn(),
  onAnnotation: jest.fn(),
})

// v3 draft storage helpers (see lib/labeling/legalDraft.ts); the user
// segment is `anon` here because no session user is recorded in tests.
const draftKey = (taskId: string, field: string) =>
  `benger_legal_draft_v3_anon_${taskId}_${field}`
const seedDraft = (taskId: string, field: string, value: string) =>
  localStorage.setItem(
    draftKey(taskId, field),
    JSON.stringify({ value, savedAt: Date.now() }),
  )
const readDraft = (taskId: string, field: string): string | null => {
  const raw = localStorage.getItem(draftKey(taskId, field))
  return raw ? JSON.parse(raw).value : null
}

describe('NotizInput', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('shows the empty "create" button state and opens the modal on click', () => {
    render(<NotizInput {...baseProps()} />)

    // empty state -> create label + document icon, not the edit/pencil state
    expect(screen.getByText('annotation.notizen.create')).toBeInTheDocument()
    expect(screen.getByTestId('doc-icon')).toBeInTheDocument()
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('annotation.notizen.create'))
    expect(screen.getByTestId('legal-modal')).toBeInTheDocument()
  })

  it('renders the "edit" state when an external value is present', () => {
    render(<NotizInput {...baseProps()} value={'existing note'} />)
    expect(screen.getByText('annotation.notizen.edit')).toBeInTheDocument()
    expect(screen.getByTestId('pencil-icon')).toBeInTheDocument()
  })

  it('extracts markdown from an object-shaped external value', () => {
    render(<NotizInput {...baseProps()} value={{ markdown: 'from object' }} />)
    fireEvent.click(screen.getByText('annotation.notizen.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('from object')
  })

  it('seeds the editor from a persisted localStorage draft', () => {
    seedDraft('task-1', 'notizen', 'persisted draft')
    render(<NotizInput {...baseProps()} />)
    // draft makes it non-empty -> edit state
    expect(screen.getByText('annotation.notizen.edit')).toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.notizen.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('persisted draft')
  })

  it('propagates edits to onChange and writes the draft to localStorage', () => {
    const props = baseProps()
    render(<NotizInput {...props} />)
    fireEvent.click(screen.getByText('annotation.notizen.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'hello notes' },
    })

    expect(props.onChange).toHaveBeenCalledWith('hello notes')
    expect(readDraft('task-1', 'notizen')).toBe('hello notes')
  })

  it('clears the draft when edited back to empty', () => {
    seedDraft('task-1', 'notizen', 'seed')
    render(<NotizInput {...baseProps()} />)
    fireEvent.click(screen.getByText('annotation.notizen.edit'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '   ' },
    })

    expect(readDraft('task-1', 'notizen')).toBeNull()
  })

  it('debounces an annotation result when a toName is configured', async () => {
    jest.useFakeTimers()
    try {
      const props = {
        ...baseProps(),
        config: makeConfig({ toName: 'sachverhalt' }),
      }
      render(<NotizInput {...props} />)
      fireEvent.click(screen.getByText('annotation.notizen.create'))

      fireEvent.change(screen.getByTestId('modal-textarea'), {
        target: { value: 'note body' },
      })

      // no annotation before the 500ms debounce elapses
      expect(props.onAnnotation).not.toHaveBeenCalled()
      act(() => {
        jest.advanceTimersByTime(500)
      })

      expect(mockBuildAnnotationResult).toHaveBeenCalledWith(
        'notizen',
        'Notizen',
        { markdown: 'note body' },
        'sachverhalt',
      )
      expect(props.onAnnotation).toHaveBeenCalledWith(
        expect.objectContaining({
          from_name: 'notizen',
          to_name: 'sachverhalt',
          type: 'notizen',
          value: { markdown: 'note body' },
        }),
      )
    } finally {
      jest.useRealTimers()
    }
  })

  it('never fires onAnnotation without a toName', () => {
    jest.useFakeTimers()
    try {
      const props = baseProps()
      render(<NotizInput {...props} />)
      fireEvent.click(screen.getByText('annotation.notizen.create'))
      fireEvent.change(screen.getByTestId('modal-textarea'), {
        target: { value: 'no toName here' },
      })
      act(() => {
        jest.advanceTimersByTime(1000)
      })
      expect(props.onAnnotation).not.toHaveBeenCalled()
    } finally {
      jest.useRealTimers()
    }
  })

  it('passes a no-op onChange and undefined onSaveToDb to the modal in readOnly mode', () => {
    const onSaveToDb = jest.fn()
    render(
      <NotizInput
        {...baseProps()}
        value={'locked'}
        readOnly
        onSaveToDb={onSaveToDb}
      />,
    )
    // Read-only labels the filled field as viewing, not editing.
    expect(
      screen.queryByText('annotation.notizen.edit'),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.notizen.view'))

    expect(screen.getByTestId('modal-readonly')).toHaveTextContent('true')
    const lastProps = mockModal.mock.calls.at(-1)![0]
    expect(lastProps.onSaveToDb).toBeUndefined()

    // readOnly onChange is a no-op: editing must not mutate the draft store.
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'attempted edit' },
    })
    expect(readDraft('task-1', 'notizen')).toBeNull()
  })

  it('shows an empty read-only field as not worked on and keeps it closed', () => {
    render(<NotizInput {...baseProps()} readOnly />)
    const button = screen.getByRole('button', {
      name: /annotation\.readOnlyEmpty/,
    })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('renders the config hint when provided', () => {
    render(
      <NotizInput
        {...baseProps()}
        config={makeConfig({ hint: 'be concise' })}
      />,
    )
    expect(screen.getByText('be concise')).toBeInTheDocument()
  })

  it('opens the modal when the context activeModal matches this field', async () => {
    mockContext = {
      registerField: jest.fn(),
      unregisterField: jest.fn(),
      setActiveModal: jest.fn(),
      activeModal: 'notizen',
    }
    render(<NotizInput {...baseProps()} />)

    // context-sync effect promotes activeModal === name into an open modal
    await waitFor(() =>
      expect(screen.getByTestId('legal-modal')).toBeInTheDocument(),
    )
    expect(mockContext.registerField).toHaveBeenCalledWith({
      name: 'notizen',
      type: 'notizen',
    })
  })
})
