/**
 * Generic file helpers backed by the platform `/files/*` routes.
 *
 * `extractText` turns an uploaded document (.pdf / .docx / .txt / .md) into
 * plain text server-side so data import and structured editors can pre-fill
 * from a file. Moved here from the extended student client: text extraction
 * is generic platform functionality, not a student feature.
 */
import apiClient from '@/lib/api'

/** Word content whose formatting Markdown could not keep (a merged table
 *  cell, list indentation): `code` names it, `message` is German. */
export interface FlattenedNotice {
  code: string
  message: string
}

export interface ExtractTextResponse {
  text: string
  source_format: string
  warnings: string[]
  /** Absent from older servers; its messages are in `warnings` too. */
  flattened?: FlattenedNotice[]
}

/** Thrown by extractText on a refusal with a coded `{code, message}` body;
 *  `params` are the detail's other values (a page count, a maximum). The
 *  text to show comes from `extractTextErrorText` (`./extractTextErrors`). */
export class ExtractTextError extends Error {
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

/** The `{code, message, ...params}` of a failed call: the API client puts
 *  the response body on `err.response.data`, whose `detail` holds them. */
function codedBody(err: any): Record<string, unknown> | null {
  const data = err?.response?.data ?? err?.data ?? err?.body
  if (!data || typeof data !== 'object') return null
  const detail = (data as { detail?: unknown }).detail
  return detail && typeof detail === 'object' && !Array.isArray(detail)
    ? (detail as Record<string, unknown>)
    : (data as Record<string, unknown>)
}

export const EXTRACTABLE_ACCEPT = '.pdf,.docx,.txt,.md'

export const filesAPI = {
  extractText: async (file: File): Promise<ExtractTextResponse> => {
    const form = new FormData()
    form.append('file', file)
    try {
      return await apiClient.post('/files/extract-text', form)
    } catch (err: any) {
      // A refusal (an image-only PDF, a file too large or too long, every
      // parse slot busy) answers {detail: {code, message, ...params}}.
      const body = codedBody(err)
      if (body && (body.code || body.message)) {
        const { code, message, ...rest } = body
        const params: Record<string, string | number> = {}
        for (const [name, value] of Object.entries(rest)) {
          if (typeof value === 'string' || typeof value === 'number') {
            params[name] = value
          }
        }
        throw new ExtractTextError(
          typeof code === 'string' && code ? code : 'extract_failed',
          typeof message === 'string' && message
            ? message
            : String(err?.message ?? 'Extraction failed'),
          params,
        )
      }
      throw err
    }
  },
}

export default filesAPI
