import { createMockT } from '@/test-utils/i18nMock'

import {
  EXTRACT_TEXT_ERROR_CODES,
  EXTRACT_TEXT_FLATTENED_CODES,
  extractTextErrorText,
  extractTextNotes,
} from '../extractTextErrors'
import { ExtractTextError } from '../files'

describe('extractTextErrorText', () => {
  it('shows the catalog text of a refusal code in each language', () => {
    const err = new ExtractTextError('document_too_many_pages', 'Das PDF …', {
      pages: 412,
      max_pages: 300,
    })
    expect(extractTextErrorText(createMockT('de'), err)).toBe(
      'Das PDF hat 412 Seiten; ausgelesen werden höchstens 300. Bitte nur den benötigten Teil hochladen oder den Text direkt einfügen.',
    )
    expect(extractTextErrorText(createMockT('en'), err)).toBe(
      'The PDF has 412 pages; at most 300 can be read. Please upload only the part you need or paste the text directly.',
    )
    expect(extractTextErrorText(createMockT('fr'), err)).toBe(
      'Le PDF compte 412 pages ; 300 au maximum peuvent être lues. Veuillez téléverser uniquement la partie utile ou coller le texte directement.',
    )
  })

  it('has text for every code in all three catalogs', () => {
    for (const locale of ['de', 'en', 'fr'] as const) {
      const t = createMockT(locale)
      for (const code of EXTRACT_TEXT_ERROR_CODES) {
        const text = extractTextErrorText(
          t,
          new ExtractTextError(code, 'server', {
            max_mb: 15,
            pages: 412,
            max_pages: 300,
          }),
        )
        expect(text).not.toBe(`errors.extractText.${code}`)
        expect(text).not.toMatch(/\{\w+\}/)
      }
    }
  })

  it('falls back to the server message for a code without catalog text', () => {
    const err = new ExtractTextError('something_new', 'Neue Ablehnung')
    expect(extractTextErrorText(createMockT('en'), err)).toBe('Neue Ablehnung')
  })

  it('leaves other errors to the caller', () => {
    expect(extractTextErrorText(createMockT('en'), new Error('network'))).toBe(
      null,
    )
    expect(extractTextErrorText(createMockT('en'), undefined)).toBe(null)
  })
})

describe('extractTextNotes', () => {
  it('shows simplified Word formatting in the reader language, once', () => {
    const result = {
      warnings: ['Verbundene Tabellenzellen …', 'Anderer Hinweis'],
      flattened: [
        { code: 'merged_cells', message: 'Verbundene Tabellenzellen …' },
      ],
    }
    expect(extractTextNotes(createMockT('en'), result)).toEqual({
      intro:
        'Some Word formatting could not be kept. Check the text at these points:',
      items: [
        'Merged table cells were split into separate cells.',
        'Anderer Hinweis',
      ],
    })
  })

  it('addresses the student informally in German', () => {
    const { intro } = extractTextNotes(createMockT('de'), {
      warnings: [],
      flattened: [{ code: 'subscript', message: 'x' }],
    })
    expect(intro).toContain('Prüfe den Text')
  })

  it('keeps the server message for a code without catalog text', () => {
    expect(
      extractTextNotes(createMockT('en'), {
        warnings: ['Neu'],
        flattened: [{ code: 'something_new', message: 'Neu' }],
      }).items,
    ).toEqual(['Neu'])
  })

  it('passes other warnings through without a lead line', () => {
    expect(
      extractTextNotes(createMockT('en'), { warnings: ['Seite 3'] }),
    ).toEqual({ intro: null, items: ['Seite 3'] })
    expect(extractTextNotes(createMockT('en'), { warnings: [] })).toEqual({
      intro: null,
      items: [],
    })
  })

  it('has text for every code in all three catalogs', () => {
    for (const locale of ['de', 'en', 'fr'] as const) {
      const t = createMockT(locale)
      const { intro, items } = extractTextNotes(t, {
        warnings: [],
        flattened: EXTRACT_TEXT_FLATTENED_CODES.map((code) => ({
          code,
          message: 'server',
        })),
      })
      expect(intro).not.toBe('errors.extractTextFlattened.intro')
      items.forEach((item, index) => {
        expect(item).not.toBe('server')
        expect(item).not.toBe(
          `errors.extractTextFlattened.${EXTRACT_TEXT_FLATTENED_CODES[index]}`,
        )
      })
    }
  })
})
