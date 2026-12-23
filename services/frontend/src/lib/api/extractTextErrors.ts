/**
 * Localized text for a refused `POST /files/extract-text`.
 *
 * The endpoint answers `{detail: {code, message, ...params}}`; `extractText`
 * turns that into an `ExtractTextError` with `code` and `params`. The server's
 * `message` is German only, so the interface shows the catalog text of the
 * code (`errors.extractText.<code>`) in the reader's language, filled with
 * the params (a page count, a maximum). Kept apart from `./files` because
 * component tests mock that module.
 */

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
