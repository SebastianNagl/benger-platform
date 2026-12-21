/**
 * @jest-environment jsdom
 */
import GliederungInput from '@/components/labeling/annotations/GliederungInput'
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

// Spy on the platform data-binding helper so we can assert the published
// annotation result shape without pulling in the whole markdown stack.
const mockBuildAnnotationResult = jest.fn(
  (name: string, _label: string, value: any, toName: string) => ({
    from_name: name,
    to_name: toName,
    type: 'gliederung',
    value,
  }),
)
jest.mock('@/lib/labelConfig/dataBinding', () => ({
  buildAnnotationResult: (...args: any[]) => mockBuildAnnotationResult(...args),
}))

// LegalMarkdownModal drags in MilkdownEditor + headlessui Dialog; replace it
// with a controlled textarea harness exposing the props GliederungInput wires.
const mockModal = jest.fn()
jest.mock('../LegalMarkdownModal', () => ({
  LegalMarkdownModal: (props: any) => {
    mockModal(props)
    if (!props.isOpen) return null
    return (
      <div data-testid="legal-modal">
        <span data-testid="modal-title">{props.title}</span>
        <span data-testid="modal-readonly">{String(!!props.readOnly)}</span>
        <div data-testid="modal-header-extra">{props.headerExtra}</div>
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

// Drive the context-sync effect (open-via-activeModal). Default: no provider.
let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeConfig(props: Record<string, any> = {}) {
  return {
    type: 'Gliederung',
    name: 'gliederung',
    props: { name: 'gliederung', ...props },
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

describe('GliederungInput', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('renders the empty "create" state and opens the modal on click', () => {
    render(<GliederungInput {...baseProps()} />)

    expect(
      screen.getByText('labeling.gliederung.createOutline'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('doc-icon')).toBeInTheDocument()
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))
    expect(screen.getByTestId('legal-modal')).toBeInTheDocument()
  })

  it('renders the "edit" state when an external value is present', () => {
    render(<GliederungInput {...baseProps()} value={'# A. Anspruch'} />)
    expect(
      screen.getByText('labeling.gliederung.editOutline'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('pencil-icon')).toBeInTheDocument()
  })

  it('extracts markdown from an object-shaped external value', () => {
    render(
      <GliederungInput
        {...baseProps()}
        value={{ markdown: '# A. from object' }}
      />,
    )
    fireEvent.click(screen.getByText('labeling.gliederung.editOutline'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('# A. from object')
  })

  it('keeps the loaded draft when the external value is empty (data-loss guard)', () => {
    // The draft seeds initial state and the mount "notify parent" effect fires
    // with it. The external-sync effect must NOT then reset the field to ''
    // just because externalValue is undefined — that empty-clobber was the
    // Klausur data-loss bug. The draft is retained and the edit state shows.
    seedDraft('task-1', 'gliederung', '# A. draft body')
    const props = baseProps()
    render(<GliederungInput {...props} />)
    // mount effect: value (draft) !== externalValue (undefined) -> onChange fires
    expect(props.onChange).toHaveBeenCalledWith('# A. draft body')
    // …and the draft survives the empty external-sync (edit state, not create)
    expect(
      screen.getByText('labeling.gliederung.editOutline'),
    ).toBeInTheDocument()
  })

  it('propagates edits to onChange and writes the draft to localStorage', () => {
    const props = baseProps()
    render(<GliederungInput {...props} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. Anspruchsgrundlage' },
    })

    expect(props.onChange).toHaveBeenCalledWith('# A. Anspruchsgrundlage')
    expect(readDraft('task-1', 'gliederung')).toBe('# A. Anspruchsgrundlage')
  })

  it('clears the draft when edited back to empty/whitespace', () => {
    render(<GliederungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    // write a draft, then blank it out — handleChange must remove the key
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. seed' },
    })
    expect(readDraft('task-1', 'gliederung')).toBe('# A. seed')

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '   ' },
    })
    expect(readDraft('task-1', 'gliederung')).toBeNull()
  })

  it('publishes an annotation result (with headings) synchronously when a toName is configured', () => {
    // Regression: this flush used to be debounced by 500ms, which dropped the
    // last edit when a student submitted / the timer auto-submitted inside the
    // window. It must now reach onAnnotation without any timer having to advance.
    const props = {
      ...baseProps(),
      config: makeConfig({ toName: 'sachverhalt' }),
    }
    render(<GliederungInput {...props} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. Anspruch entstanden' },
    })

    // Published immediately — no advanceTimersByTime.
    expect(mockBuildAnnotationResult).toHaveBeenCalledWith(
      'gliederung',
      'Gliederung',
      expect.objectContaining({
        markdown: '# A. Anspruch entstanden',
        headings: expect.arrayContaining([
          expect.objectContaining({
            prefix: 'A.',
            text: 'Anspruch entstanden',
          }),
        ]),
      }),
      'sachverhalt',
    )
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({ to_name: 'sachverhalt', type: 'gliederung' }),
    )
  })

  it('never fires the annotation without a toName', () => {
    const props = baseProps()
    render(<GliederungInput {...props} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. no toName' },
    })
    expect(mockBuildAnnotationResult).not.toHaveBeenCalled()
    expect(props.onAnnotation).not.toHaveBeenCalled()
  })

  it('shows validation errors from an invalid outline on save (modal onSave)', () => {
    render(<GliederungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    // "1." (level 3) seen first, then "I." (level 2) whose only valid parent
    // (level 1) is absent -> hierarchy error (errors localized to German).
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# 1. Erstes\n# I. Zweites' },
    })
    fireEvent.click(screen.getByTestId('modal-save'))

    const alert = screen.getByRole('alert')
    expect(alert).toBeInTheDocument()
    expect(alert).toHaveTextContent('annotation.legalOutline.missingParent')
  })

  it('passes undefined onSaveToDb and a no-op onChange to the modal in readOnly mode', () => {
    const onSaveToDb = jest.fn()
    render(
      <GliederungInput
        {...baseProps()}
        value={'# A. locked'}
        readOnly
        onSaveToDb={onSaveToDb}
      />,
    )
    // Read-only labels the filled field as viewing, not editing.
    expect(
      screen.queryByText('labeling.gliederung.editOutline'),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('labeling.gliederung.viewOutline'))

    expect(screen.getByTestId('modal-readonly')).toHaveTextContent('true')
    const lastProps = mockModal.mock.calls.at(-1)![0]
    expect(lastProps.onSaveToDb).toBeUndefined()

    // readOnly onChange is a no-op: editing must not mutate the draft store.
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. attempted edit' },
    })
    expect(readDraft('task-1', 'gliederung')).toBeNull()
  })

  it('shows an empty read-only field as not worked on and keeps it closed', () => {
    render(<GliederungInput {...baseProps()} readOnly />)
    const button = screen.getByRole('button', {
      name: /annotation\.readOnlyEmpty/,
    })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('toggles the format help disclosure in the modal header', () => {
    render(<GliederungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    // help is collapsed initially
    expect(
      screen.queryByText('labeling.gliederung.allowedLevels'),
    ).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('labeling.gliederung.showFormat'))
    expect(
      screen.getByText('labeling.gliederung.allowedLevels'),
    ).toBeInTheDocument()
    // level descriptions rendered from getOutlineLevelDescriptions()
    expect(screen.getByText(/Level 1:/)).toBeInTheDocument()

    fireEvent.click(screen.getByText('labeling.gliederung.hideHelp'))
    expect(
      screen.queryByText('labeling.gliederung.allowedLevels'),
    ).not.toBeInTheDocument()
  })

  it('registers itself with the context and opens when activeModal matches', async () => {
    mockContext = makeContext({ activeModal: 'gliederung' })
    render(<GliederungInput {...baseProps()} />)

    expect(mockContext.registerField).toHaveBeenCalledWith({
      name: 'gliederung',
      type: 'gliederung',
    })
    expect(mockContext.registerValueChangeCallback).toHaveBeenCalled()

    // context-sync effect promotes activeModal === name into an open modal
    await waitFor(() =>
      expect(screen.getByTestId('legal-modal')).toBeInTheDocument(),
    )
  })

  it('publishes extracted headings to the context as the value changes', () => {
    mockContext = makeContext()
    render(<GliederungInput {...baseProps()} value={'# A. Anspruch'} />)

    expect(mockContext.setHeadings).toHaveBeenCalledWith(
      'gliederung',
      expect.arrayContaining([
        expect.objectContaining({ prefix: 'A.', text: 'Anspruch' }),
      ]),
    )
    expect(mockContext.setFieldValue).toHaveBeenCalledWith(
      'gliederung',
      '# A. Anspruch',
    )
  })

  it('renders the config hint when provided', () => {
    render(
      <GliederungInput
        {...baseProps()}
        config={makeConfig({ hint: 'follow the scheme' })}
      />,
    )
    expect(screen.getByText('follow the scheme')).toBeInTheDocument()
  })
})
