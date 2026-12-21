/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for GliederungInput.tsx. The primary
 * GliederungInput.test covers empty/edit render, object-value extraction, draft
 * read/write/clear, edits, validation-on-save, readOnly, help disclosure,
 * context registration, headings publish, and the config hint. This file hits
 * the cold arms:
 *   - the reverse-sync callback (handleSyncedValueChange): context invokes the
 *     registered FieldValueChangeCallback with a new value -> setValue + onChange,
 *     and the syncedValueRef short-circuits the forward-sync path so
 *     syncHeadingsFromSource is NOT called for that update (isFromSync branch).
 *   - syncHeadingsFromSource firing on a *user* heading change (headingsChanged).
 *   - handleCloseModal: clears the context activeModal and runs handleBlur
 *     (validation + annotation) on close.
 *   - the context-sync effect closing this field's modal when another field's
 *     modal opens (activeModal !== name && !== null && isModalOpen).
 *   - getDraftKey returning null when taskData has no id (no draft persisted).
 *   - extractMarkdown falling through to '' for a non-string/non-object value.
 *
 * Mirrors the primary harness: LegalMarkdownModal -> controlled textarea,
 * mocked Alert/I18n/icons/dataBinding, swappable LegalMarkdownContext.
 */
import GliederungInput from '@/components/labeling/annotations/GliederungInput'
import type { FieldValueChangeCallback } from '@/components/labeling/annotations/LegalMarkdownContext'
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
    type: 'gliederung',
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

describe('GliederungInput — sync + close + draft-key branches', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('applies a reverse-sync value from the context callback without re-triggering forward sync', () => {
    // Capture the callback the component registers so we can invoke it as the
    // context would on a Lösung -> Gliederung reverse sync.
    let registered: FieldValueChangeCallback | null = null
    mockContext = makeContext({
      registerValueChangeCallback: (cb: FieldValueChangeCallback) => {
        registered = cb
      },
    })
    const props = baseProps()
    render(<GliederungInput {...props} />)

    expect(registered).toBeTruthy()
    const syncCallsBefore = mockContext.syncHeadingsFromSource.mock.calls.length

    act(() => {
      registered!('gliederung', '# A. Synced from Loesung')
    })

    // setValue + onChange ran with the synced value
    expect(props.onChange).toHaveBeenCalledWith('# A. Synced from Loesung')
    // the synced value publishes headings to the context...
    expect(mockContext.setFieldValue).toHaveBeenCalledWith(
      'gliederung',
      '# A. Synced from Loesung',
    )
    // ...but the isFromSync guard prevents a forward syncHeadingsFromSource call
    // for that same value (no new sync triggered by the synced update).
    expect(mockContext.syncHeadingsFromSource.mock.calls.length).toBe(
      syncCallsBefore,
    )
  })

  it('a reverse-sync for a DIFFERENT field name is ignored', () => {
    let registered: FieldValueChangeCallback | null = null
    mockContext = makeContext({
      registerValueChangeCallback: (cb: FieldValueChangeCallback) => {
        registered = cb
      },
    })
    const props = baseProps()
    render(<GliederungInput {...props} />)

    act(() => {
      registered!('loesung', '# X. Other field')
    })
    // name mismatch -> callback no-ops; onChange never fires from the callback
    expect(props.onChange).not.toHaveBeenCalledWith('# X. Other field')
  })

  it('triggers syncHeadingsFromSource on a user heading change', () => {
    mockContext = makeContext()
    render(<GliederungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    // A user edit producing a heading -> headingsChanged -> sync to linked fields
    act(() => {
      fireEvent.change(screen.getByTestId('modal-textarea'), {
        target: { value: '# A. Anspruch entstanden' },
      })
    })

    expect(mockContext.syncHeadingsFromSource).toHaveBeenCalledWith(
      'gliederung',
    )
  })

  it('closing the modal clears the context activeModal and runs blur validation + annotation', () => {
    mockContext = makeContext()
    const props = {
      ...baseProps(),
      config: makeConfig({ toName: 'sachverhalt' }),
    }
    render(<GliederungInput {...props} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    // give the field a valid value so handleBlur builds an annotation
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. Anspruch' },
    })

    fireEvent.click(screen.getByTestId('modal-close'))

    // close clears context activeModal
    expect(mockContext.setActiveModal).toHaveBeenCalledWith(null)
    // handleBlur ran -> annotation built + emitted (valid outline, toName present)
    expect(mockBuildAnnotationResult).toHaveBeenCalledWith(
      'gliederung',
      'Gliederung',
      expect.objectContaining({ markdown: '# A. Anspruch' }),
      'sachverhalt',
    )
    expect(props.onAnnotation).toHaveBeenCalled()
    // modal is now closed
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('closes this field modal when the context switches activeModal to another field', async () => {
    mockContext = makeContext({ activeModal: 'gliederung' })
    const { rerender } = render(<GliederungInput {...baseProps()} />)

    // activeModal === name promotes the modal open
    await waitFor(() =>
      expect(screen.getByTestId('legal-modal')).toBeInTheDocument(),
    )

    // another field's modal opens -> this one must close
    mockContext = makeContext({ activeModal: 'loesung' })
    rerender(<GliederungInput {...baseProps()} />)

    await waitFor(() =>
      expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument(),
    )
  })

  it('does not persist a draft without a taskId prop (draft helper no-ops)', () => {
    const props = { ...baseProps(), taskData: {} as any, taskId: undefined }
    render(<GliederungInput {...props} />)
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. unsaved (no taskId)' },
    })

    // onChange still propagates, but no localStorage key is written
    // (taskData.id is never used as a key — the cross-project draft leak)
    expect(props.onChange).toHaveBeenCalledWith('# A. unsaved (no taskId)')
    expect(localStorage.length).toBe(0)
  })

  it('falls back to an empty editor for a non-string/non-object value', () => {
    // number is neither string nor {markdown} -> extractMarkdown returns ''
    render(<GliederungInput {...baseProps()} value={42 as any} />)
    // empty state -> "create" button (value.trim() is falsy)
    expect(
      screen.getByText('labeling.gliederung.createOutline'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByText('labeling.gliederung.createOutline'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('')
  })
})
