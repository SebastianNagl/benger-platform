/**
 * @jest-environment jsdom
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ExtractTextButton } from '../ExtractTextButton'

const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (k: string, _vars?: Record<string, unknown>) => k,
  }),
}))
const mockExtract = jest.fn()
jest.mock('@/lib/api/files', () => ({
  EXTRACTABLE_ACCEPT: '.pdf,.docx,.txt,.md',
  filesAPI: { extractText: (...a: any[]) => mockExtract(...a) },
}))

const pick = (file: File) => {
  const input = screen.getByTestId('extract-text-input') as HTMLInputElement
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  fireEvent.change(input)
}

describe('ExtractTextButton', () => {
  beforeEach(() => jest.clearAllMocks())

  it('extracts and hands the text to onText; warnings toast', async () => {
    mockExtract.mockResolvedValue({
      text: 'Sachverhalt…',
      source_format: 'pdf',
      warnings: ['Seite 3 übersprungen'],
    })
    const onText = jest.fn()
    render(<ExtractTextButton onText={onText} />)
    fireEvent.click(screen.getByTestId('extract-text-button'))
    pick(new File(['x'], 'fall.pdf'))
    await waitFor(() =>
      expect(onText).toHaveBeenCalledWith('Sachverhalt…', 'fall.pdf'),
    )
    expect(mockAddToast).toHaveBeenCalledWith('Seite 3 übersprungen', 'warning')
  })

  it('toasts the simplified Word formatting once, with its lead line', async () => {
    mockExtract.mockResolvedValue({
      text: '- a',
      source_format: 'docx',
      warnings: ['Verschachtelte Aufzählungen …'],
      flattened: [
        { code: 'nested_list', message: 'Verschachtelte Aufzählungen …' },
      ],
    })
    render(<ExtractTextButton onText={jest.fn()} />)
    pick(new File(['x'], 'loesung.docx'))
    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith(
        'errors.extractTextFlattened.intro errors.extractTextFlattened.nested_list',
        'warning',
      ),
    )
    expect(mockAddToast).toHaveBeenCalledTimes(1)
  })

  it('does not toast without warnings', async () => {
    mockExtract.mockResolvedValue({
      text: 'x',
      source_format: 'docx',
      warnings: [],
    })
    const onText = jest.fn()
    render(<ExtractTextButton onText={onText} />)
    pick(new File(['x'], 'a.docx'))
    await waitFor(() => expect(onText).toHaveBeenCalled())
    expect(mockAddToast).not.toHaveBeenCalled()
  })

  it('failure toasts the error and does not call onText', async () => {
    mockExtract.mockRejectedValue(new Error('Nur Bilder'))
    const onText = jest.fn()
    render(<ExtractTextButton onText={onText} />)
    pick(new File(['x'], 'scan.pdf'))
    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith('Nur Bilder', 'error'),
    )
    expect(onText).not.toHaveBeenCalled()
  })

  it('a coded refusal toasts the catalog text of its code', async () => {
    const err = Object.assign(new Error('Das PDF hat 412 Seiten'), {
      name: 'ExtractTextError',
      code: 'document_too_many_pages',
      params: { pages: 412, max_pages: 300 },
    })
    mockExtract.mockRejectedValue(err)
    render(<ExtractTextButton onText={jest.fn()} />)
    pick(new File(['x'], 'lang.pdf'))
    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith(
        'errors.extractText.document_too_many_pages',
        'error',
      ),
    )
  })
})
