/**
 * @jest-environment jsdom
 *
 * Branch coverage: LoesungInput.tsx — the paths the primary LoesungInput.test
 * leaves cold:
 *   - handleCloseModal -> handleBlur: closing the modal validates and (with a
 *     toName) fires the annotation immediately (L237-241, L258-277).
 *   - handleChange clearing pre-existing validation errors while typing (L207).
 *   - the synced-value-change callback registered with the context, exercised
 *     by capturing the callback and invoking it (L110-115).
 *
 * Mirrors the harness of LoesungInput.test.tsx exactly (mocked Alert / icons /
 * dataBinding / LegalMarkdownModal / LegalMarkdownContext). The modal mock is
 * extended only with a `close` button (already present in the primary mock).
 */
import LoesungInput from '@/components/labeling/annotations/LoesungInput'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'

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

jest.mock('../LegalMarkdownModal', () => ({
  LegalMarkdownModal: (props: any) => {
    if (!props.isOpen) return null
    return (
      <div data-testid="legal-modal">
        <textarea
          data-testid="modal-textarea"
          value={props.value}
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

// Capture the value-change callback the component registers so we can drive the
// synced-value path (LoesungInput's handleSyncedValueChange).
let registeredCallback: ((field: string, value: string) => void) | null = null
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

function makeContext(overrides: Record<string, any> = {}) {
  return {
    registerField: jest.fn(),
    unregisterField: jest.fn(),
    registerValueChangeCallback: jest.fn((cb: any) => {
      registeredCallback = cb
    }),
    unregisterValueChangeCallback: jest.fn(),
    setActiveModal: jest.fn(),
    setHeadings: jest.fn(),
    setFieldValue: jest.fn(),
    syncHeadingsFromSource: jest.fn(),
    activeModal: null,
    ...overrides,
  }
}

describe('LoesungInput — close + sync branches', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    registeredCallback = null
    localStorage.clear()
  })

  it('closing the modal validates and fires the annotation when a toName is set (handleBlur)', () => {
    const props = {
      ...baseProps(),
      config: makeConfig({ toName: 'sachverhalt' }),
    }
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. sauber subsumiert' },
    })
    // Close button -> handleCloseModal -> handleBlur runs synchronously (no
    // debounce), so the annotation fires without advancing timers.
    fireEvent.click(screen.getByTestId('modal-close'))

    expect(mockBuildAnnotationResult).toHaveBeenCalledWith(
      'loesung',
      'Loesung',
      { markdown: '# A. sauber subsumiert' },
      'sachverhalt',
    )
    expect(props.onAnnotation).toHaveBeenCalledWith(
      expect.objectContaining({ to_name: 'sachverhalt', type: 'loesung' }),
    )
    // modal closed and context activeModal reset to null
    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('closing with an invalid outline surfaces validation errors (handleBlur error path)', () => {
    const props = baseProps()
    render(<LoesungInput {...props} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# 1. Erstes\n# I. Zweites' },
    })
    fireEvent.click(screen.getByTestId('modal-close'))

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('annotation.legalOutline.missingParent')
    // No toName -> no annotation despite valid-or-not
    expect(props.onAnnotation).not.toHaveBeenCalled()
  })

  it('clears existing validation errors when the user edits again', () => {
    render(<LoesungInput {...baseProps()} />)
    fireEvent.click(screen.getByText('annotation.loesung.create'))

    // produce a validation error via save
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# 1. Erstes\n# I. Zweites' },
    })
    fireEvent.click(screen.getByTestId('modal-save'))
    expect(screen.getByRole('alert')).toBeInTheDocument()

    // editing clears the error block
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. korrekt' },
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('applies a value pushed through the registered sync callback', () => {
    mockContext = makeContext()
    const props = baseProps()
    render(<LoesungInput {...props} />)

    expect(mockContext.registerValueChangeCallback).toHaveBeenCalled()
    expect(registeredCallback).not.toBeNull()

    // Drive a sync update for THIS field name -> setValue + onChange fire.
    fireEvent.click(screen.getByText('annotation.loesung.create'))
    act(() => {
      registeredCallback!('loesung', '# A. von Gliederung synchronisiert')
    })
    expect(props.onChange).toHaveBeenCalledWith(
      '# A. von Gliederung synchronisiert',
    )
    expect(screen.getByTestId('modal-textarea')).toHaveValue(
      '# A. von Gliederung synchronisiert',
    )
  })

  it('ignores a sync callback addressed to a different field', () => {
    mockContext = makeContext()
    const props = baseProps()
    render(<LoesungInput {...props} />)

    act(() => {
      registeredCallback!('gliederung', 'fremdes Feld')
    })
    expect(props.onChange).not.toHaveBeenCalledWith('fremdes Feld')
  })
})
