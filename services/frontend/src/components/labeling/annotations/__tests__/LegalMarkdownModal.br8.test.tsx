/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for LegalMarkdownModal.tsx. The primary
 * LegalMarkdownModal.test covers closed/open render, edits, save (with + without
 * DB handler), cancel, readOnly, nav hide/show + next, and Ctrl+S. This file
 * targets the arms it leaves cold:
 *   - navigatePrevious actually firing onChange + navigateToField (currentIndex>0).
 *   - keyboard nav: Alt+ArrowLeft (prev) and Alt+ArrowRight (next) handlers.
 *   - keyboard Escape -> handleCancel (resets local value + onClose).
 *   - readOnly footer "Close" button wiring to onClose (distinct from cancel).
 *   - headerExtra rendering branch.
 *   - the open-resync effect: when `value` changes while isOpen, localValue
 *     re-seeds (L57-62).
 *   - guarded keyboard handlers are no-ops at the boundaries (Alt+Left at the
 *     first field / Alt+Right at the last field do not navigate).
 *
 * Mirrors the primary harness: MilkdownEditor -> controlled textarea, mocked
 * Toast/I18n/icons, and a swappable LegalMarkdownContext.
 */
import { LegalMarkdownModal } from '@/components/labeling/annotations/LegalMarkdownModal'
import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'en' }),
}))

const mockShowToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ showToast: mockShowToast, addToast: mockShowToast }),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  ArrowLeftIcon: (props: any) => <svg {...props} data-testid="arrow-left" />,
  ArrowRightIcon: (props: any) => <svg {...props} data-testid="arrow-right" />,
  XMarkIcon: (props: any) => <svg {...props} data-testid="x-mark" />,
}))

jest.mock('../MilkdownEditor', () => ({
  MilkdownEditor: (props: any) => (
    <textarea
      data-testid="milkdown"
      data-readonly={String(!!props.readOnly)}
      value={props.value}
      placeholder={props.placeholder}
      onChange={(e) => props.onChange(e.target.value)}
    />
  ),
}))

let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

const baseProps = () => ({
  isOpen: true,
  onClose: jest.fn(),
  title: 'Gliederung',
  fieldName: 'gliederung',
  value: '# A. Anspruch',
  onChange: jest.fn(),
  onSave: jest.fn(),
})

describe('LegalMarkdownModal — navigation + keyboard branches', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('navigatePrevious commits the value and navigates back when not at the first field', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField,
    }
    // fieldName=loesung -> currentIndex 1 -> hasPrevious true
    const props = { ...baseProps(), fieldName: 'loesung' }
    render(<LegalMarkdownModal {...props} />)

    fireEvent.click(screen.getByTestId('arrow-left').closest('button')!)
    expect(props.onChange).toHaveBeenCalledWith('# A. Anspruch')
    expect(navigateToField).toHaveBeenCalledWith('gliederung')
  })

  it('Alt+ArrowLeft navigates to the previous field via the keyboard handler', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField,
    }
    const props = { ...baseProps(), fieldName: 'loesung' }
    render(<LegalMarkdownModal {...props} />)

    fireEvent.keyDown(window, { key: 'ArrowLeft', altKey: true })
    expect(navigateToField).toHaveBeenCalledWith('gliederung')
  })

  it('Alt+ArrowRight navigates to the next field via the keyboard handler', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField,
    }
    // fieldName=gliederung -> index 0 -> hasNext true
    render(<LegalMarkdownModal {...baseProps()} />)

    fireEvent.keyDown(window, { key: 'ArrowRight', altKey: true })
    expect(navigateToField).toHaveBeenCalledWith('loesung')
  })

  it('Alt+ArrowLeft at the first field and Alt+ArrowRight at the last are no-ops', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField,
    }
    // gliederung -> index 0: hasPrevious false (Alt+Left does nothing)
    render(<LegalMarkdownModal {...baseProps()} />)
    fireEvent.keyDown(window, { key: 'ArrowLeft', altKey: true })
    expect(navigateToField).not.toHaveBeenCalled()

    // loesung -> last index: hasNext false (Alt+Right does nothing)
    const navB = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField: navB,
    }
    render(<LegalMarkdownModal {...baseProps()} fieldName="loesung" />)
    fireEvent.keyDown(window, { key: 'ArrowRight', altKey: true })
    expect(navB).not.toHaveBeenCalled()
  })

  it('Escape triggers handleCancel: resets the local value and closes without saving', () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    // dirty the editor first
    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. unsaved edit' },
    })
    expect(screen.getByTestId('milkdown')).toHaveValue('# A. unsaved edit')

    fireEvent.keyDown(window, { key: 'Escape' })

    expect(props.onSave).not.toHaveBeenCalled()
    expect(props.onClose).toHaveBeenCalled()
    // local value reset back to the original prop value
    expect(screen.getByTestId('milkdown')).toHaveValue('# A. Anspruch')
  })

  it('readOnly mode: the footer Close button calls onClose directly', () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} readOnly />)

    // readOnly footer has exactly one button labeled annotation.modal.close
    fireEvent.click(screen.getByText('annotation.modal.close'))
    expect(props.onClose).toHaveBeenCalled()
    // it does NOT go through handleCancel's value reset / onSave
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('renders headerExtra content when provided', () => {
    render(
      <LegalMarkdownModal
        {...baseProps()}
        headerExtra={<div data-testid="header-extra">format help</div>}
      />,
    )
    expect(screen.getByTestId('header-extra')).toBeInTheDocument()
    expect(screen.getByText('format help')).toBeInTheDocument()
  })

  it('re-seeds the editor when the value prop changes while the modal stays open', () => {
    const props = baseProps()
    const { rerender } = render(<LegalMarkdownModal {...props} />)
    expect(screen.getByTestId('milkdown')).toHaveValue('# A. Anspruch')

    // value prop changes while still open -> open-resync effect re-seeds localValue
    rerender(<LegalMarkdownModal {...props} value="# B. Neuer Wert" />)
    expect(screen.getByTestId('milkdown')).toHaveValue('# B. Neuer Wert')
  })
})
