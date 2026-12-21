/**
 * @jest-environment jsdom
 */
import LoesungInput from '@/components/labeling/annotations/LoesungInput'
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

jest.mock('@/components/shared/Alert', () => ({
  Alert: ({ children, variant }: any) => (
    <div role="alert" data-variant={variant}>
      {children}
    </div>
  ),
}))

const mockBuildAnnotationResult = jest.fn(
  (name: string, _label: string, value: any, toName: string) => ({
    from_name: name,
    to_name: toName,
    type: 'loesung',
    value,
  }),
)
jest.mock('@/lib/labelConfig/dataBinding', () => ({
  buildAnnotationResult: (...args: any[]) => mockBuildAnnotationResult(...args),
}))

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
        <button data-testid="modal-save" onClick={props.onSave}>
          save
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

function makeConfig(props: Record<string, any> = {}) {
  return {
    type: 'Loesung',
    name: 'loesung',
    props: { name: 'loesung', ...props },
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

function makeContext(overrides: Record<string, any> = {}) {
  return {
    registerField: jest.fn(),
    unregisterField: jest.fn(),
    registerValueChangeCallback: jest.fn(),
    unregisterValueChangeCallback: jest.fn(),
    setActiveModal: jest.fn(),
    setHeadings: jest.fn(),
    setFieldValue: jest.fn(),
    syncHeadingsFromSource: jest.fn(),
    activeModal: null,
    ...overrides,
  }
}

describe('LoesungInput', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('renders the empty "create" state (i18n key) and opens the modal', () => {
    render(<LoesungInput {...baseProps()} />)

    expect(screen.getByText('annotation.loesung.create')).toBeInTheDocument()
    expect(screen.getByTestId('doc-icon')).toBeInTheDocument()
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('annotation.loesung.create'))
    expect(screen.getByTestId('legal-modal')).toBeInTheDocument()
  })

  it('renders the "edit" state when an external value is present', () => {
    render(<LoesungInput {...baseProps()} value={'Eine Lösung'} />)
    expect(screen.getByText('annotation.loesung.edit')).toBeInTheDocument()
    expect(screen.getByTestId('pencil-icon')).toBeInTheDocument()
  })

  it('extracts markdown from an object-shaped external value', () => {
    render(<LoesungInput {...baseProps()} value={{ markdown: 'aus Objekt' }} />)
    fireEvent.click(screen.getByText('annotation.loesung.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('aus Objekt')
  })

  it('uses the configured label as the modal title and config placeholder', () => {
    render(
      <LoesungInput
        {...baseProps()}
        config={makeConfig({ label: 'Meine Lösung', placeholder: 'tippen...' })}
      />,
    )
    fireEvent.click(screen.getByText('annotation.loesung.create'))
    expect(screen.getByTestId('modal-title')).toHaveTextContent('Meine Lösung')
    expect(screen.getByTestId('modal-textarea')).toHaveAttribute(
      'placeholder',
      'tippen...',
    )
  })

  it('keeps the loaded draft when the external value is empty (data-loss guard)', () => {
    // The draft seeds initial state and the mount notify-effect fires with it.
    // The external-sync effect must NOT then reset the field to '' just because
    // externalValue is undefined — that empty-clobber was the Klausur data-loss
    // bug. The draft is retained and the edit state shows.
    seedDraft('task-1', 'loesung', 'gespeichert')
    const props = baseProps()
    render(<LoesungInput {...props} />)
    expect(props.onChange).toHaveBeenCalledWith('gespeichert')
    // the draft survives the empty external-sync (edit state, not create)
    expect(screen.getByText('annotation.loesung.edit')).toBeInTheDocument()
  })

  it('does not wipe written prose when the parent later passes an empty value', () => {
    const props = baseProps()
    const { rerender } = render(
      <LoesungInput
        {...props}
        value={'## A. Diebstahl\n\nA hat die Sache weggenommen.'}
      />,
    )
    // A transient empty external value (parent remount/refetch) must be ignored.
    rerender(<LoesungInput {...props} value={undefined} />)
    rerender(<LoesungInput {...props} value={''} />)

    fireEvent.click(screen.getByText('annotation.loesung.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue(
      '## A. Diebstahl\n\nA hat die Sache weggenommen.',
    )
  })

  it('still adopts a non-empty external value on rerender', () => {
    const props = baseProps()
    const { rerender } = render(
      <LoesungInput {...props} value={'erste Fassung'} />,
    )
    rerender(<LoesungInput {...props} value={'zweite Fassung'} />)

    fireEvent.click(screen.getByText('annotation.loesung.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('zweite Fassung')
  })

  it('propagates edits to onChange and writes the draft to localStorage', () => {
    const props = baseProps()
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'der Anspruch besteht' },
    })

    expect(props.onChange).toHaveBeenCalledWith('der Anspruch besteht')
    expect(readDraft('task-1', 'loesung')).toBe('der Anspruch besteht')
  })

  it('clears the draft when edited back to empty/whitespace', () => {
    render(<LoesungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'seed' },
    })
    expect(readDraft('task-1', 'loesung')).toBe('seed')

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '  ' },
    })
    expect(readDraft('task-1', 'loesung')).toBeNull()
  })

  it('publishes an annotation result (markdown only) synchronously when a toName is configured', () => {
    // Regression: this flush used to be debounced by 500ms, which dropped the
    // last burst of typing when a student hit submit / the timer auto-submitted
    // inside the window. It must now reach onAnnotation without any timer having
    // to advance, so the submit path always sees the current content.
    const props = {
      ...baseProps(),
      config: makeConfig({ toName: 'sachverhalt' }),
    }
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'gut subsumiert' },
    })

    // No fake timers, no advanceTimersByTime — the annotation is published
    // immediately on the value change.
    expect(mockBuildAnnotationResult).toHaveBeenCalledWith(
      'loesung',
      'Loesung',
      { markdown: 'gut subsumiert' },
      'sachverhalt',
    )
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({ to_name: 'sachverhalt', type: 'loesung' }),
    )
  })

  it('reflects the latest keystroke immediately (no stale window before submit)', () => {
    const props = {
      ...baseProps(),
      config: makeConfig({ toName: 'sachverhalt' }),
    }
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'erster Absatz' },
    })
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'erster Absatz\n\nletzter Absatz' },
    })

    // The most recent value must have been published — no debounce swallowing
    // the final edit.
    expect(mockBuildAnnotationResult).toHaveBeenLastCalledWith(
      'loesung',
      'Loesung',
      { markdown: 'erster Absatz\n\nletzter Absatz' },
      'sachverhalt',
    )
  })

  it('never fires the annotation without a toName', () => {
    const props = baseProps()
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'kein toName' },
    })
    expect(mockBuildAnnotationResult).not.toHaveBeenCalled()
    expect(props.onAnnotation).not.toHaveBeenCalled()
  })

  it('shows validation errors from an invalid outline on save', () => {
    render(<LoesungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    // level-3 "1." then level-2 "I." with no level-1 parent -> hierarchy error
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# 1. Erstes\n# I. Zweites' },
    })
    fireEvent.click(screen.getByTestId('modal-save'))

    const alert = screen.getByRole('alert')
    expect(alert).toBeInTheDocument()
    expect(alert).toHaveTextContent('annotation.legalOutline.missingParent')
  })

  it('registers with the context including linkedTo and syncs headings on change', () => {
    mockContext = makeContext()
    render(
      <LoesungInput
        {...baseProps()}
        config={makeConfig({ linkedTo: 'gliederung' })}
        value={'# A. Anspruch'}
      />,
    )

    expect(mockContext.registerField).toHaveBeenCalledWith({
      name: 'loesung',
      type: 'loesung',
      linkedTo: 'gliederung',
    })
    expect(mockContext.setFieldValue).toHaveBeenCalledWith(
      'loesung',
      '# A. Anspruch',
    )
    // headings changed from [] and linkedTo set -> reverse sync triggered
    expect(mockContext.syncHeadingsFromSource).toHaveBeenCalledWith('loesung')
  })

  it('does NOT trigger sync when no linkedTo is configured', () => {
    mockContext = makeContext()
    render(<LoesungInput {...baseProps()} value={'# A. Anspruch'} />)

    expect(mockContext.setHeadings).toHaveBeenCalled()
    expect(mockContext.syncHeadingsFromSource).not.toHaveBeenCalled()
  })

  it('opens when the context activeModal matches this field', async () => {
    mockContext = makeContext({ activeModal: 'loesung' })
    render(<LoesungInput {...baseProps()} />)

    await waitFor(() =>
      expect(screen.getByTestId('legal-modal')).toBeInTheDocument(),
    )
  })

  it('passes undefined onSaveToDb and a no-op onChange to the modal in readOnly mode', () => {
    const onSaveToDb = jest.fn()
    render(
      <LoesungInput
        {...baseProps()}
        value={'gesperrt'}
        readOnly
        onSaveToDb={onSaveToDb}
      />,
    )
    // Read-only labels the filled field as viewing, not editing.
    expect(
      screen.queryByText('annotation.loesung.edit'),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.loesung.view'))

    expect(screen.getByTestId('modal-readonly')).toHaveTextContent('true')
    const lastProps = mockModal.mock.calls.at(-1)![0]
    expect(lastProps.onSaveToDb).toBeUndefined()

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'versuchte Änderung' },
    })
    expect(readDraft('task-1', 'loesung')).toBeNull()
  })

  it('shows an empty read-only field as not worked on and keeps it closed', () => {
    render(<LoesungInput {...baseProps()} readOnly />)
    const button = screen.getByRole('button', {
      name: /annotation\.readOnlyEmpty/,
    })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('prefers the taskId prop over taskData.id for the draft key', () => {
    // Regression for the EXA-Block-3 cross-project prefill: taskData.id is the
    // import payload's non-unique id; the DB task UUID passed as prop must win.
    seedDraft('uuid-1', 'loesung', 'per Prop geladen')
    const props = { ...baseProps(), taskId: 'uuid-1' }
    render(<LoesungInput {...props} />)
    expect(props.onChange).toHaveBeenCalledWith('per Prop geladen')

    fireEvent.click(screen.getByText('annotation.loesung.edit'))
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: 'neuer Stand' },
    })
    expect(readDraft('uuid-1', 'loesung')).toBe('neuer Stand')
    expect(readDraft('task-1', 'loesung')).toBeNull()
  })

  it('renders the config hint when provided', () => {
    render(
      <LoesungInput
        {...baseProps()}
        config={makeConfig({ hint: 'sauber begründen' })}
      />,
    )
    expect(screen.getByText('sauber begründen')).toBeInTheDocument()
  })
})
