/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for LoesungInput.tsx — the arms that
 * LoesungInput.test.tsx and LoesungInput.br2.test.tsx leave cold
 * (84.2% branch baseline, issue #33):
 *   - name fallback to config.name then 'loesung' when props.name is absent
 *   - the context-sync CLOSE arm: another field's modal opens while this one is
 *     open -> setIsModalOpen(false)
 *   - handleSyncedValueChange no-op when the pushed value equals the current
 *     value (the `newValue !== valueRef.current` false arm)
 *   - the value-effect's `ctx && value` guard short-circuit when value is empty
 *     (no setHeadings) and the no-linkedTo / no-headings-change arms
 *
 * Mirrors the LoesungInput harness (mocked Alert / icons / dataBinding /
 * LegalMarkdownModal / LegalMarkdownContext). The modal mock captures the
 * sync callback so the no-op equal-value path can be driven directly.
 */
import LoesungInput from '@/components/labeling/annotations/LoesungInput'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'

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
        <button data-testid="modal-close" onClick={props.onClose}>
          close
        </button>
      </div>
    )
  },
}))

let registeredCallback: ((field: string, value: string) => void) | null = null
let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeConfig(props: Record<string, any> = {}, name = 'loesung') {
  return {
    type: 'Loesung',
    name,
    props,
    children: [],
  }
}

const baseProps = (configOverride?: any) => ({
  config: configOverride ?? makeConfig({ name: 'loesung' }),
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

describe('LoesungInput — branch supplements', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    registeredCallback = null
    localStorage.clear()
  })

  it('falls back to config.name then the default field name when props.name is absent', () => {
    mockContext = makeContext()
    // props has no `name`; config.name is 'feldX' -> registered under 'feldX'.
    render(<LoesungInput {...baseProps(makeConfig({}, 'feldX'))} />)
    expect(mockContext.registerField).toHaveBeenCalledWith({
      name: 'feldX',
      type: 'loesung',
      linkedTo: undefined,
    })
  })

  it('does not publish headings while the value is empty', () => {
    mockContext = makeContext()
    // No external value and no draft -> value is '' -> the `ctx && value` guard
    // short-circuits, so setHeadings is never called.
    render(<LoesungInput {...baseProps()} />)
    expect(mockContext.setHeadings).not.toHaveBeenCalled()
    expect(mockContext.syncHeadingsFromSource).not.toHaveBeenCalled()
  })

  it('closes this modal when the context activeModal switches to another field', async () => {
    mockContext = makeContext()
    const { rerender } = render(<LoesungInput {...baseProps()} />)

    fireEvent.click(screen.getByText('annotation.loesung.create'))
    expect(screen.getByTestId('legal-modal')).toBeInTheDocument()

    // Another field becomes active -> the close arm runs.
    mockContext = makeContext({ activeModal: 'anderesFeld' })
    rerender(<LoesungInput {...baseProps()} />)

    expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument()
  })

  it('no-ops the sync callback when the pushed value equals the current value', () => {
    mockContext = makeContext()
    const props = baseProps()
    render(<LoesungInput {...props} />)

    // Seed the field value to a known string.
    fireEvent.click(screen.getByText('annotation.loesung.create'))
    fireEvent.change(screen.getByTestId('modal-textarea'), {
      target: { value: '# A. Gleicher Wert' },
    })
    props.onChange.mockClear()

    // Push the SAME value through the sync callback -> newValue === current ->
    // the setValue/onChange branch is skipped.
    act(() => {
      registeredCallback!('loesung', '# A. Gleicher Wert')
    })
    expect(props.onChange).not.toHaveBeenCalled()
  })

  it('publishes headings without reverse-sync when no linkedTo is configured', () => {
    mockContext = makeContext()
    // value present, no linkedTo -> setHeadings/setFieldValue run but
    // syncHeadingsFromSource does NOT (the `!isFromSync && linkedTo` false arm).
    render(<LoesungInput {...baseProps()} value={'# A. Anspruch'} />)
    expect(mockContext.setHeadings).toHaveBeenCalledWith(
      'loesung',
      expect.any(Array),
    )
    expect(mockContext.syncHeadingsFromSource).not.toHaveBeenCalled()
  })
})
