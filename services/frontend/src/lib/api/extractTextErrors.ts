/**
 * Localized text for a refused `POST /files/extract-text`, and for the
 * notes of a successful one (`extractTextNotes`).
 *
 * The endpoint answers `{detail: {code, message, ...params}}`; `extractText`
 * turns that into an `ExtractTextError` with `code` and `params`. The server's
 * `message` is German only, so the interface shows the catalog text of the
 * code (`errors.extractText.<code>`) in the reader's language, filled with
 * the params (a page count, a maximum). Kept apart from `./files` because
 * component tests mock that module.
 */

import type { ExtractTextResponse } from './files'

type Translate = (key: string, vars?: Record<string, string | number>) => string

/** Refusal codes of the endpoint that have catalog text. */
export const EXTRACT_TEXT_ERROR_CODES = [
  'document_too_large',
  'document_too_many_pages',
  'document_too_complex',
  'extraction_busy',
  'pdf_no_text_layer',
  'unsupported_type',
  'extraction_failed',
] as const

/**
 * The text to show for `error`: the catalog text of its code, the server's
 * message for a code without catalog text, or null when `error` is not a
 * coded extraction refusal (the caller then shows its own fallback).
 */
export function extractTextErrorText(
  t: Translate,
  error: unknown,
): string | null {
  const e = error as {
    name?: unknown
    code?: unknown
    message?: unknown
    params?: Record<string, string | number>
  } | null
  if (!e || e.name !== 'ExtractTextError') return null
  if (
    typeof e.code === 'string' &&
    (EXTRACT_TEXT_ERROR_CODES as readonly string[]).includes(e.code)
  ) {
    return t(`errors.extractText.${e.code}`, e.params ?? {})
  }
  return typeof e.message === 'string' && e.message ? e.message : null
}

/** Kinds of Word content whose formatting Markdown could not keep, with
 *  catalog text (`errors.extractTextFlattened.<code>`). */
export const EXTRACT_TEXT_FLATTENED_CODES = [
  'nested_list',
  'merged_cells',
  'cell_paragraphs',
  'nested_table',
  'subscript',
  'deep_heading',
  'inline_marks',
] as const

/**
 * What to tell the reader after an extraction: when Word formatting was
 * simplified, a lead line (`intro`) and one item per kind in the reader's
 * language (the server's German message for a code without catalog text),
 * then the server's other warnings. Without simplified formatting `intro`
 * is null and the items are the warnings.
 */
export function extractTextNotes(
  t: Translate,
  result: Pick<ExtractTextResponse, 'warnings' | 'flattened'>,
): { intro: string | null; items: string[] } {
  const flattened = result.flattened ?? []
  const ownMessages = new Set(flattened.map((notice) => notice.message))
  const others = (result.warnings ?? []).filter(
    (warning) => !ownMessages.has(warning),
  )
  if (!flattened.length) return { intro: null, items: others }
  return {
    intro: t('errors.extractTextFlattened.intro'),
    items: [
      ...flattened.map((notice) =>
        (EXTRACT_TEXT_FLATTENED_CODES as readonly string[]).includes(
          notice.code,
        )
          ? t(`errors.extractTextFlattened.${notice.code}`)
          : notice.message,
      ),
      ...others,
    ],
  }
}
