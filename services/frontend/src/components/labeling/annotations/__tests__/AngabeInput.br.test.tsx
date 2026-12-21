/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for AngabeInput.tsx — the arms AngabeInput.test
 * leaves cold (77.9% branch baseline, issue #33):
 *   - name/toName fallback defaults (config.name, no props.name, default toName)
 *   - sourceText: missing value binding (-> '') and non-string resolved (-> '')
 *   - <Label> background default when the attribute is absent
 *   - parseInitialValue: array / primitive externalValue -> empty value
 *   - getDraftKey early-null when taskData has no id (no persistence)
 *   - the remove-span / update-span-labels / remove-comment callbacks
 *   - external-value sync to a DIFFERENT object value (parsed != previous)
 *   - the context-sync CLOSE arm (another field's modal opens while this is open)
 *
 * Mirrors AngabeInput.test.tsx's harness; the AngabeModal mock is widened with
 * remove/update buttons so the cold span/comment mutators run.
 */
import AngabeInput from '@/components/labeling/annotations/AngabeInput'
import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => {
  const t = (k: string) => k
  return { useI18n: () => ({ t, locale: 'en' }) }
})

jest.mock('@heroicons/react/24/outline', () => ({
  DocumentTextIcon: (props: any) => <svg {...props} data-testid="doc-icon" />,
  PencilSquareIcon: (props: any) => (
    <svg {...props} data-testid="pencil-icon" />
  ),
}))

jest.mock('@/lib/labelConfig/dataBinding', () => ({
  resolveDataBinding: (binding: any, taskData: any) => {
    if (typeof binding === 'string' && binding.startsWith('$')) {
      return taskData?.[binding.slice(1)]
    }
    return binding
  },
}))

// Widened AngabeModal harness: surfaces the wired props and exposes buttons for
// EVERY mutator (add/remove span, update labels, add/remove comment) so the
// callbacks the primary test never touches get exercised.
const mockModal = jest.fn()
jest.mock('../AngabeModal', () => ({
  AngabeModal: (props: any) => {
    mockModal(props)
    if (!props.isOpen) return null
    return (
      <div data-testid="angabe-modal">
        <span data-testid="modal-source">{props.sourceText}</span>
        <span data-testid="modal-labels">{JSON.stringify(props.labels)}</span>
        <span data-testid="modal-spans">{props.angabeValue.spans.length}</span>
        <span data-testid="modal-comments">
          {props.angabeValue.comments.length}
        </span>
        <span data-testid="modal-first-span-labels">
          {JSON.stringify(props.angabeValue.spans[0]?.labels ?? null)}
        </span>
        <button
          data-testid="add-span"
          onClick={() => props.onAddSpan(0, 4, 'Text', ['Wichtig'])}
        >
          add span
        </button>
        <button
          data-testid="remove-span"
          onClick={() => props.onRemoveSpan(props.angabeValue.spans[0]?.id)}
        >
          remove span
        </button>
        <button
          data-testid="update-span-labels"
          onClick={() =>
            props.onUpdateSpanLabels(props.angabeValue.spans[0]?.id, ['Neu'])
          }
        >
          update labels
        </button>
        <button
          data-testid="add-comment"
          onClick={() => props.onAddComment('general', 'a note')}
        >
          add comment
        </button>
        <button
          data-testid="remove-comment"
          onClick={() =>
            props.onRemoveComment(props.angabeValue.comments[0]?.id)
          }
        >
          remove comment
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

function makeContext(overrides: Record<string, any> = {}) {
  return {
    registerField: jest.fn(),
    unregisterField: jest.fn(),
    setActiveModal: jest.fn(),
    activeModal: null,
    ...overrides,
  }
}

describe('AngabeInput — branch supplements', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('falls back to config.name and the default toName when props omit them', () => {
    const props = {
      // props.name omitted -> falls back to config.name ('myAngabe').
      config: { type: 'Angabe', name: 'myAngabe', props: {}, children: [] },
      taskData: { id: 'task-9' },
      taskId: 'task-9',
      value: undefined,
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    // No value binding -> sourceText resolves to ''.
    expect(screen.getByTestId('modal-source')).toHaveTextContent('')

    fireEvent.click(screen.getByTestId('add-span'))
    // The annotation uses the config.name fallback + default toName.
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({
        from_name: 'myAngabe',
        to_name: 'sachverhalt',
      }),
    )
  })

  it('resolves sourceText to empty string when the binding yields a non-string', () => {
    const props = {
      config: {
        type: 'Angabe',
        name: 'angabe',
        props: { name: 'angabe', value: '$num' },
        children: [],
      },
      taskData: { id: 'task-1', num: 42 }, // non-string resolution
      value: undefined,
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(screen.getByTestId('modal-source')).toHaveTextContent('')
  })

  it('defaults a <Label> background to #fef08a when the attribute is missing', () => {
    const props = {
      config: {
        type: 'Angabe',
        name: 'angabe',
        props: { name: 'angabe', value: '$s' },
        children: [
          {
            type: 'Label',
            name: '',
            props: { value: 'Wichtig' },
            children: [],
          },
        ],
      },
      taskData: { id: 'task-1', s: 'text' },
      value: undefined,
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(screen.getByTestId('modal-labels')).toHaveTextContent(
      JSON.stringify([{ value: 'Wichtig', background: '#fef08a' }]),
    )
  })

  it('treats an array externalValue as empty (parseInitialValue array branch)', () => {
    render(
      <AngabeInput
        config={{
          type: 'Angabe',
          name: 'angabe',
          props: { name: 'angabe', value: '$s' },
          children: [],
        }}
        taskData={{ id: 't', s: 'x' }}
        value={[1, 2, 3] as any}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )
    // Array -> not an object-shape value -> empty -> "open" (no content) state.
    expect(screen.getByText('annotation.angabe.open')).toBeInTheDocument()
  })

  it('does not persist a draft when taskData has no id', async () => {
    const props = {
      config: {
        type: 'Angabe',
        name: 'angabe',
        props: { name: 'angabe', value: '$s' },
        children: [],
      },
      taskData: { s: 'x' } as any, // no id -> getDraftKey returns null
      value: undefined,
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    fireEvent.click(screen.getByTestId('add-span'))

    await waitFor(() => expect(props.onChange).toHaveBeenCalled())
    // Nothing written to localStorage because the draft key was null.
    expect(localStorage.length).toBe(0)
  })

  it('removes a span, updates span labels and removes a comment', async () => {
    const props = {
      config: {
        type: 'Angabe',
        name: 'angabe',
        props: { name: 'angabe', value: '$s' },
        children: [],
      },
      taskData: { id: 'task-1', s: 'x' },
      value: {
        spans: [{ id: 's1', start: 0, end: 3, text: 'Der', labels: ['Alt'] }],
        comments: [
          {
            id: 'c1',
            type: 'general',
            text: 'note',
            created_at: '2026-01-01T00:00:00Z',
          },
        ],
      },
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    render(<AngabeInput {...props} />)
    fireEvent.click(screen.getByText('annotation.angabe.edit'))

    // Update labels first (span still present).
    fireEvent.click(screen.getByTestId('update-span-labels'))
    await waitFor(() =>
      expect(screen.getByTestId('modal-first-span-labels')).toHaveTextContent(
        JSON.stringify(['Neu']),
      ),
    )

    // Remove the comment.
    fireEvent.click(screen.getByTestId('remove-comment'))
    await waitFor(() =>
      expect(screen.getByTestId('modal-comments')).toHaveTextContent('0'),
    )

    // Remove the span.
    fireEvent.click(screen.getByTestId('remove-span'))
    await waitFor(() =>
      expect(screen.getByTestId('modal-spans')).toHaveTextContent('0'),
    )
  })

  it('re-parses when the external value changes to a different object', async () => {
    const props = {
      config: {
        type: 'Angabe',
        name: 'angabe',
        props: { name: 'angabe', value: '$s' },
        children: [],
      },
      taskData: { id: 'task-1', s: 'x' },
      value: { spans: [], comments: [] },
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    const { rerender } = render(<AngabeInput {...props} />)
    expect(screen.getByText('annotation.angabe.open')).toBeInTheDocument()

    rerender(
      <AngabeInput
        {...props}
        value={{
          spans: [{ id: 'x1', start: 0, end: 1, text: 'D', labels: [] }],
          comments: [],
        }}
      />,
    )
    // New external object with content -> parsed differs -> edit state.
    await waitFor(() =>
      expect(screen.getByText('annotation.angabe.edit')).toBeInTheDocument(),
    )
  })

  it('closes this modal when the context activeModal switches to another field', async () => {
    mockContext = makeContext()
    const { rerender } = render(
      <AngabeInput
        config={{
          type: 'Angabe',
          name: 'angabe',
          props: { name: 'angabe', value: '$s' },
          children: [],
        }}
        taskData={{ id: 'task-1', s: 'x' }}
        value={undefined}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )

    // Open this field's modal.
    fireEvent.click(screen.getByText('annotation.angabe.open'))
    expect(screen.getByTestId('angabe-modal')).toBeInTheDocument()

    // Another field becomes active -> the close arm fires.
    mockContext = makeContext({ activeModal: 'someOtherField' })
    rerender(
      <AngabeInput
        config={{
          type: 'Angabe',
          name: 'angabe',
          props: { name: 'angabe', value: '$s' },
          children: [],
        }}
        taskData={{ id: 'task-1', s: 'x' }}
        value={undefined}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )

    await waitFor(() =>
      expect(screen.queryByTestId('angabe-modal')).not.toBeInTheDocument(),
    )
  })
})
