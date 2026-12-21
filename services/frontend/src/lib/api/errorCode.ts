/**
 * Coded API errors: the one place the frontend reads them.
 *
 * A refusal a user can act on answers `{detail: {code, message, ...params}}`
 * (backend `shared/coded_errors.py`). The server's `message` is English and
 * only meant for logs; the interface shows the catalog text of `code`
 * (`apiErrors.<code>` in the locale catalogs), filled with the detail's
 * params, so every reader gets their own language.
 *
 * Which codes have catalog text is registered by whoever ships the text:
 * `registerApiErrorCodes` (an overlay calls it from its `registerAll()` for
 * the codes of its own catalog). A code nobody registered falls back to the
 * caller's text.
 */

type Translate = (key: string, vars?: Record<string, string | number>) => string

const registered = new Set<string>()

/** Codes with text under `apiErrors.<code>` in a loaded catalog. */
export function registerApiErrorCodes(codes: Iterable<string>): void {
  for (const code of codes) {
    if (code) registered.add(code)
  }
}

/** Every registered code (tests, diagnostics). */
export function registeredApiErrorCodes(): string[] {
  return [...registered].sort()
}

/** Test helper: forget every registration. */
export function _resetApiErrorCodes(): void {
  registered.clear()
}

function errorDetail(error: unknown): unknown {
  const e = error as {
    response?: { data?: { detail?: unknown } }
    detail?: unknown
  } | null
  return e?.response?.data?.detail ?? e?.detail
}

/** The `code` of a coded API error (`{detail: {code}}`), if it is one.
 *  Reads a thrown API client error (`error.response.data.detail`) and a
 *  plain response body (`error.detail`). */
export function apiErrorCode(error: unknown): string | null {
  const detail = errorDetail(error)
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) {
    return null
  }
  const code = (detail as { code?: unknown }).code
  return typeof code === 'string' && code ? code : null
}

/** The params of a coded API error as catalog variables: numbers in the
 *  reader's number format, lists joined with commas, `code` and `message`
 *  left out. */
export function apiErrorVars(
  error: unknown,
  locale?: string,
): Record<string, string | number> {
  const detail = errorDetail(error)
  const vars: Record<string, string | number> = {}
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) {
    return vars
  }
  const format = (value: unknown): string | null => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return value.toLocaleString(locale)
    }
    if (typeof value === 'string') return value
    return null
  }
  for (const [name, value] of Object.entries(detail)) {
    if (name === 'code' || name === 'message') continue
    if (Array.isArray(value)) {
      const parts = value.map(format).filter((p): p is string => p !== null)
      vars[name] = parts.join(', ')
      continue
    }
    const text = format(value)
    if (text !== null) vars[name] = text
  }
  return vars
}

/** Whether `code` has registered text under `apiErrors.<code>`. */
export function isApiErrorCode(code: string | null): code is string {
  return code !== null && registered.has(code)
}

/**
 * The text to show for a failed call: the catalog text of its code, else
 * the caller's `fallbackKey` (an error without a code, or a code the
 * frontend has no text for).
 */
export function apiErrorText(
  t: Translate,
  error: unknown,
  fallbackKey: string,
  locale?: string,
): string {
  const code = apiErrorCode(error)
  if (isApiErrorCode(code)) {
    return t(`apiErrors.${code}`, apiErrorVars(error, locale))
  }
  return t(fallbackKey)
}
