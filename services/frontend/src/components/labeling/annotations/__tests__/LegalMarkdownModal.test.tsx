/**
 * @jest-environment jsdom
 *
 * LegalMarkdownModal wraps a MilkdownEditor in a HeadlessUI Dialog with
 * field navigation, keyboard shortcuts, and an optional DB-save handler.
 * MilkdownEditor (ProseMirror) can't mount in jsdom, so it is replaced with
 * a controlled textarea harness exposing the wired props.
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

// Replace the ProseMirror editor with a controlled textarea exposing onChange.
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

describe('LegalMarkdownModal', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
  })

  it('renders nothing visible when closed', () => {
    render(<LegalMarkdownModal {...baseProps()} isOpen={false} />)
    expect(screen.queryByTestId('milkdown')).not.toBeInTheDocument()
  })

  it('shows header actions next to the close button, without an extra row', () => {
    const { rerender } = render(
      <LegalMarkdownModal
        {...baseProps()}
        headerActions={<button data-testid="action">Aus Datei</button>}
      />,
    )
    const action = screen.getByTestId('action')
    const closeButton = screen.getByLabelText(
      'labeling.legalMarkdown.closeModal',
    )
    expect(action.parentElement).toBe(closeButton.parentElement)

    // An action that renders nothing leaves no row behind.
    const Nothing = () => null
    rerender(
      <LegalMarkdownModal {...baseProps()} headerActions={<Nothing />} />,
    )
    expect(screen.queryByTestId('action')).not.toBeInTheDocument()
    expect(document.querySelectorAll('.border-b').length).toBe(1)
  })

  it('updates the editor when the field value changes while open', () => {
    const props = baseProps()
    const { rerender } = render(<LegalMarkdownModal {...props} />)
    rerender(<LegalMarkdownModal {...props} value="Aus der Datei." />)
    expect(screen.getByTestId('milkdown')).toHaveValue('Aus der Datei.')
  })

  it('renders the title and seeds the editor from the value when open', () => {
    render(<LegalMarkdownModal {...baseProps()} />)
    expect(screen.getByText('Gliederung')).toBeInTheDocument()
    expect(screen.getByTestId('milkdown')).toHaveValue('# A. Anspruch')
  })

  it('propagates editor edits to onChange (draft save) without saving yet', () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. Anspruch entstanden' },
    })

    expect(props.onChange).toHaveBeenCalledWith('# A. Anspruch entstanden')
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('saves: commits, calls onSave, toasts success, and closes (no DB handler)', async () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. Final' },
    })
    fireEvent.click(screen.getByText('labeling.legalMarkdown.save'))

    await waitFor(() => expect(props.onSave).toHaveBeenCalled())
    expect(props.onChange).toHaveBeenLastCalledWith('# A. Final')
    expect(mockShowToast).toHaveBeenCalledWith(
      'labeling.legalMarkdown.saved',
      'success',
    )
    expect(props.onClose).toHaveBeenCalled()
  })

  it('calls onSaveToDb with fieldName + value and toasts the DB-saved message', async () => {
    const props = baseProps()
    const onSaveToDb = jest.fn().mockResolvedValue(undefined)
    render(<LegalMarkdownModal {...props} onSaveToDb={onSaveToDb} />)

    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. Persisted' },
    })
    fireEvent.click(screen.getByText('labeling.legalMarkdown.save'))

    await waitFor(() =>
      expect(onSaveToDb).toHaveBeenCalledWith('gliederung', '# A. Persisted'),
    )
    expect(mockShowToast).toHaveBeenCalledWith(
      'labeling.legalMarkdown.savedToDb',
      'success',
    )
  })

  it('toasts an error and still closes when onSaveToDb rejects', async () => {
    const consoleSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
    const props = baseProps()
    const onSaveToDb = jest.fn().mockRejectedValue(new Error('boom'))
    render(<LegalMarkdownModal {...props} onSaveToDb={onSaveToDb} />)

    fireEvent.click(screen.getByText('labeling.legalMarkdown.save'))

    await waitFor(() =>
      expect(mockShowToast).toHaveBeenCalledWith(
        'labeling.legalMarkdown.saveFailed',
        'error',
      ),
    )
    expect(props.onClose).toHaveBeenCalled()
    consoleSpy.mockRestore()
  })

  it('cancel resets the local value and closes without saving', () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. discarded' },
    })
    fireEvent.click(screen.getByText('labeling.legalMarkdown.cancel'))

    expect(props.onSave).not.toHaveBeenCalled()
    expect(props.onClose).toHaveBeenCalled()
  })

  it('renders only a Close button in readOnly mode and passes a no-op onChange', () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} readOnly />)

    expect(screen.getByText('annotation.modal.close')).toBeInTheDocument()
    expect(
      screen.queryByText('labeling.legalMarkdown.save'),
    ).not.toBeInTheDocument()
    expect(screen.getByTestId('milkdown')).toHaveAttribute(
      'data-readonly',
      'true',
    )

    // readOnly onChange must not propagate edits to the parent.
    fireEvent.change(screen.getByTestId('milkdown'), {
      target: { value: '# A. attempted' },
    })
    expect(props.onChange).not.toHaveBeenCalled()
  })

  it('hides navigation when fewer than two navigable fields exist', () => {
    mockContext = { getNavigableFields: () => ['gliederung'] }
    render(<LegalMarkdownModal {...baseProps()} />)
    expect(screen.queryByTestId('arrow-left')).not.toBeInTheDocument()
  })

  it('shows navigation + position indicator and navigates to the next field', () => {
    const navigateToField = jest.fn()
    mockContext = {
      getNavigableFields: () => ['gliederung', 'loesung'],
      navigateToField,
    }
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    expect(screen.getByTestId('arrow-left')).toBeInTheDocument()
    expect(screen.getByText('(1 / 2)')).toBeInTheDocument()

    // Previous is disabled at index 0; clicking it does nothing.
    fireEvent.click(screen.getByTestId('arrow-left').closest('button')!)
    expect(navigateToField).not.toHaveBeenCalled()

    // Next saves the current value and navigates forward.
    fireEvent.click(screen.getByTestId('arrow-right').closest('button')!)
    expect(props.onChange).toHaveBeenCalledWith('# A. Anspruch')
    expect(navigateToField).toHaveBeenCalledWith('loesung')
  })

  it('Ctrl+S triggers a save via the keyboard handler', async () => {
    const props = baseProps()
    render(<LegalMarkdownModal {...props} />)

    fireEvent.keyDown(window, { key: 's', ctrlKey: true })

    await waitFor(() => expect(props.onSave).toHaveBeenCalled())
  })
})
