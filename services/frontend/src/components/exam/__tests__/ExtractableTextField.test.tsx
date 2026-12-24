/**
 * @jest-environment jsdom
 *
 * ExtractableTextField — a labelled paste-area + "upload" button that POSTs the
 * chosen file to filesAPI.extractText and fills the field with the extracted
 * text. Covers: label/required rendering, the supported-formats hint, manual
 * textarea onChange, a successful extract (onChange + warnings), the uploading
 * spinner, the structured ExtractTextError branch (inline server message), the
 * generic-error fallback, and the empty-warnings path.
 *
 * ExtractTextError is defined INSIDE the jest.mock factory (out-of-scope refs
 * are forbidden) and re-imported from the mocked path; the component reads
 * its name, code and params.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { ExtractableTextField } from '../ExtractableTextField'
// Resolves to the mock below (jest.mock is hoisted above imports).
import { ExtractTextError } from '@/lib/api/files'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, className }: any) => (
    <button
      onClick={onClick}
      data-disabled={String(!!disabled)}
      className={className}
    >
      {children}
    </button>
  ),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  ArrowUpTrayIcon: (p: any) => <svg {...p} data-testid="upload-icon" />,
  // Icons of the shared Alert.
  CheckCircleIcon: (p: any) => <svg {...p} />,
  ExclamationTriangleIcon: (p: any) => <svg {...p} />,
  InformationCircleIcon: (p: any) => <svg {...p} />,
  XCircleIcon: (p: any) => <svg {...p} />,
}))

const mockExtractText = jest.fn()
jest.mock('@/lib/api/files', () => {
  class ExtractTextError extends Error {
    code: string
    params: Record<string, string | number>
    constructor(
      code: string,
      message: string,
      params: Record<string, string | number> = {},
    ) {
      super(message)
      this.name = 'ExtractTextError'
      this.code = code
      this.params = params
    }
  }
  return {
    ExtractTextError,
    filesAPI: {
      extractText: (...a: any[]) => mockExtractText(...a),
    },
  }
})

function makeFile(name = 'doc.pdf') {
  return new File(['bytes'], name, { type: 'application/pdf' })
}

/** jsdom file inputs are read-only for `.files`; define it, then fire change. */
function selectFile(container: HTMLElement, file: File) {
  const input = container.querySelector(
    'input[type="file"]',
  ) as HTMLInputElement
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  fireEvent.change(input)
  return input
}

beforeEach(() => {
  jest.clearAllMocks()
  mockExtractText.mockResolvedValue({ text: 'extracted body', warnings: [] })
})

describe('ExtractableTextField', () => {
  it('renders label, required marker, textarea value, and the formats hint', () => {
    render(
      <ExtractableTextField
        label="Angabe"
        value="hello"
        onChange={jest.fn()}
        required
        placeholder="paste here"
      />,
    )
    expect(screen.getByText('Angabe')).toBeInTheDocument()
    expect(screen.getByText('*')).toBeInTheDocument()
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(
      'hello',
    )
    // The hint renders as split text nodes ("<label> {CONST}"), so match a
    // substring rather than the exact concatenation.
    expect(screen.getByText(/Word \(\.docx\)/)).toBeInTheDocument()
    expect(screen.getByText(/Unterstützte Formate:/)).toBeInTheDocument()
  })

  it('binds its label to the text area', () => {
    render(
      <ExtractableTextField
        label="Angabe"
        value=""
        onChange={jest.fn()}
        required
      />,
    )
    const field = screen.getByRole('textbox', { name: /Angabe/ })
    expect(field).toHaveAttribute('id')
    expect(field).toHaveAttribute('aria-required', 'true')
    const label = screen.getByText('Angabe').closest('label')!
    expect(label.control).toBe(field)
  })

  it('omits the required marker when not required', () => {
    render(
      <ExtractableTextField label="Gliederung" value="" onChange={jest.fn()} />,
    )
    expect(screen.queryByText('*')).not.toBeInTheDocument()
  })

  it('propagates manual textarea edits via onChange', () => {
    const onChange = jest.fn()
    render(<ExtractableTextField label="X" value="" onChange={onChange} />)
    fireEvent.change(screen.getByRole('textbox'), {
      target: { value: 'typed' },
    })
    expect(onChange).toHaveBeenCalledWith('typed')
  })

  it('extracts an uploaded file and fills the field + warnings', async () => {
    mockExtractText.mockResolvedValue({
      text: 'file text',
      warnings: ['Kopf-/Fußzeilen entfernt'],
    })
    const onChange = jest.fn()
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={onChange} />,
    )

    await act(async () => {
      selectFile(container, makeFile())
    })

    await waitFor(() => expect(mockExtractText).toHaveBeenCalledTimes(1))
    expect(mockExtractText.mock.calls[0][0]).toBeInstanceOf(File)
    expect(onChange).toHaveBeenCalledWith('file text')
    expect(
      await screen.findByText('Kopf-/Fußzeilen entfernt'),
    ).toBeInTheDocument()
  })

  it('lists the Word formatting that was simplified, in the reader language', async () => {
    // The server's German messages are also in warnings; each appears once.
    mockExtractText.mockResolvedValue({
      text: '| a |  |',
      warnings: ['Verbundene Tabellenzellen …', 'Server-Hinweis'],
      flattened: [
        { code: 'merged_cells', message: 'Verbundene Tabellenzellen …' },
      ],
    })
    const { container } = render(
      <ExtractableTextField
        label="Musterlösung"
        value=""
        onChange={jest.fn()}
      />,
    )
    await act(async () => {
      selectFile(container, makeFile('loesung.docx'))
    })
    const notes = await screen.findByTestId('extract-notes')
    expect(notes).toHaveTextContent(
      'Einige Formatierungen aus Word ließen sich nicht übernehmen. Prüfe den Text an diesen Stellen:',
    )
    expect(
      Array.from(notes.querySelectorAll('li'), (li) => li.textContent),
    ).toEqual([
      'Verbundene Tabellenzellen wurden in einzelne Zellen aufgeteilt.',
      'Server-Hinweis',
    ])
    // The dark theme colours every list item zinc; the notes keep amber.
    for (const item of Array.from(notes.querySelectorAll('li'))) {
      expect(item).toHaveClass('text-amber-600', 'dark:text-amber-400')
    }
  })

  it('renders no warnings list when the response omits warnings', async () => {
    mockExtractText.mockResolvedValue({ text: 'clean' }) // warnings undefined → []
    const onChange = jest.fn()
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={onChange} />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('clean'))
    expect(screen.queryByRole('list')).not.toBeInTheDocument()
  })

  it('shows the uploading spinner + disabled button while extracting, then clears it', async () => {
    let resolve!: (v: unknown) => void
    mockExtractText.mockReturnValue(
      new Promise((r) => {
        resolve = r
      }),
    )
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={jest.fn()} />,
    )

    await act(async () => {
      selectFile(container, makeFile())
    })
    // Mid-flight: spinner (role=status) + upload button disabled.
    expect(screen.getByRole('status')).toBeInTheDocument()
    expect(screen.getByRole('button')).toHaveAttribute('data-disabled', 'true')

    await act(async () => {
      resolve({ text: 'done', warnings: [] })
    })
    await waitFor(() =>
      expect(screen.queryByRole('status')).not.toBeInTheDocument(),
    )
    expect(screen.getByRole('button')).toHaveAttribute('data-disabled', 'false')
  })

  it('surfaces the structured ExtractTextError message inline', async () => {
    mockExtractText.mockRejectedValueOnce(
      new ExtractTextError(
        'image_only_pdf',
        'Bild-PDFs werden nicht unterstützt.',
      ),
    )
    const onChange = jest.fn()
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={onChange} />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    expect(
      await screen.findByText('Bild-PDFs werden nicht unterstützt.'),
    ).toBeInTheDocument()
    // A failed extract must not overwrite the field.
    expect(onChange).not.toHaveBeenCalled()
  })

  it('shows the localized text of a coded refusal with its numbers', async () => {
    mockExtractText.mockRejectedValueOnce(
      new (ExtractTextError as any)('document_too_large', 'server text', {
        max_mb: 15,
      }),
    )
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={jest.fn()} />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    expect(
      await screen.findByText(
        'Die Datei ist zu groß (höchstens 15 MB). Bitte eine kleinere Datei hochladen oder den Text direkt einfügen.',
      ),
    ).toBeInTheDocument()
  })

  it('falls back to a generic error for a non-ExtractTextError rejection', async () => {
    mockExtractText.mockRejectedValueOnce(new Error('network'))
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={jest.fn()} />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    expect(
      await screen.findByText('Datei konnte nicht verarbeitet werden.'),
    ).toBeInTheDocument()
  })

  it('ignores a change event with no file selected', () => {
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={jest.fn()} />,
    )
    const input = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement
    Object.defineProperty(input, 'files', { value: [], configurable: true })
    fireEvent.change(input)
    expect(mockExtractText).not.toHaveBeenCalled()
  })

  it('clicking the upload button triggers the hidden file input', () => {
    const { container } = render(
      <ExtractableTextField label="Angabe" value="" onChange={jest.fn()} />,
    )
    const input = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement
    const clickSpy = jest.spyOn(input, 'click').mockImplementation(() => {})
    fireEvent.click(screen.getByRole('button'))
    expect(clickSpy).toHaveBeenCalled()
  })
})

describe('ExtractableTextField — confirmOverwrite', () => {
  async function extractOver(value: string, props: Record<string, any> = {}) {
    const onChange = jest.fn()
    const { container } = render(
      <ExtractableTextField
        label="Angabe"
        value={value}
        onChange={onChange}
        confirmOverwrite
        {...props}
      />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    await waitFor(() => expect(mockExtractText).toHaveBeenCalled())
    return onChange
  }

  it('still fills an EMPTY field directly (no choice bar)', async () => {
    const onChange = await extractOver('   ')
    expect(onChange).toHaveBeenCalledWith('extracted body')
    expect(
      screen.queryByTestId('extract-overwrite-choice'),
    ).not.toBeInTheDocument()
  })

  it('holds the extraction back over existing content until a choice is made', async () => {
    const onChange = await extractOver('bestehender Text')
    expect(onChange).not.toHaveBeenCalled()
    expect(
      await screen.findByTestId('extract-overwrite-choice'),
    ).toBeInTheDocument()
  })

  it('Ersetzen replaces the value', async () => {
    const onChange = await extractOver('alt')
    fireEvent.click(await screen.findByText('Ersetzen'))
    expect(onChange).toHaveBeenCalledWith('extracted body')
    expect(
      screen.queryByTestId('extract-overwrite-choice'),
    ).not.toBeInTheDocument()
  })

  it('Anhängen appends the extraction below the existing value', async () => {
    const onChange = await extractOver('alt')
    fireEvent.click(await screen.findByText('Anhängen'))
    expect(onChange).toHaveBeenCalledWith('alt\n\nextracted body')
  })

  it('Verwerfen drops the extraction and leaves the value untouched', async () => {
    const onChange = await extractOver('alt')
    fireEvent.click(await screen.findByText('Verwerfen'))
    expect(onChange).not.toHaveBeenCalled()
    expect(
      screen.queryByTestId('extract-overwrite-choice'),
    ).not.toBeInTheDocument()
  })

  it('default mode (no prop) still overwrites silently', async () => {
    const onChange = jest.fn()
    const { container } = render(
      <ExtractableTextField label="Angabe" value="alt" onChange={onChange} />,
    )
    await act(async () => {
      selectFile(container, makeFile())
    })
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('extracted body'))
    expect(
      screen.queryByTestId('extract-overwrite-choice'),
    ).not.toBeInTheDocument()
  })
})
