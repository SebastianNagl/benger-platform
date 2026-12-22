import { NextResponse } from 'next/server'

/**
 * Errors the route handlers' `fetch` to the API throws when the API could not
 * be reached or dropped the connection: a pod that is starting, stopping or
 * being replaced during a deploy. undici reports them as
 * `TypeError('fetch failed')` (no response at all) or `TypeError('terminated')`
 * (the body broke off), with the socket error as `cause`.
 *
 * The handlers answer these with 502, never 500: the browser client
 * (lib/api/base.ts) repeats a 502/503 after 1 s and 2 s, while a 500 is final.
 * A response timeout or a body that broke off after the API answered is a
 * 504, which the browser client does not repeat: the request has run.
 */

// Connection-level failures: nothing (or not all of it) reached the API, so
// repeating an idempotent request is safe.
const CONNECTION_ERROR_CODES = new Set([
  'ECONNREFUSED',
  'ECONNRESET',
  'ECONNABORTED',
  'EPIPE',
  'ETIMEDOUT',
  'EHOSTUNREACH',
  'ENETUNREACH',
  'ENOTFOUND',
  'EAI_AGAIN',
  'UND_ERR_SOCKET',
  'UND_ERR_CLOSED',
  'UND_ERR_CONNECT_TIMEOUT',
])

// The API accepted the request but sent no (complete) answer in time: a 504,
// not repeated by the proxy or the browser client, as the request may have
// run.
const RESPONSE_TIMEOUT_CODES = new Set([
  'UND_ERR_HEADERS_TIMEOUT',
  'UND_ERR_BODY_TIMEOUT',
])

/** The first `code` on the error or its `cause` chain, if any. */
function errorCode(error: unknown): string | undefined {
  let current: unknown = error
  for (let depth = 0; current && depth < 5; depth++) {
    const code = (current as { code?: unknown }).code
    if (typeof code === 'string') return code
    current = (current as { cause?: unknown }).cause
  }
  return undefined
}

/** Whether `error` means the API was unreachable or broke off its answer. */
export function isUpstreamNetworkError(error: unknown): boolean {
  const code = errorCode(error)
  if (
    code &&
    (CONNECTION_ERROR_CODES.has(code) || RESPONSE_TIMEOUT_CODES.has(code))
  ) {
    return true
  }
  return (
    error instanceof TypeError &&
    (error.message === 'fetch failed' || error.message === 'terminated')
  )
}

/**
 * Whether an idempotent request that failed with `error` may be sent again:
 * a connection-level failure, not a response timeout and not a body that
 * broke off after the API answered.
 */
export function isRetryableUpstreamError(error: unknown): boolean {
  if (!isUpstreamNetworkError(error)) return false
  if (error instanceof TypeError && error.message === 'terminated') return false
  const code = errorCode(error)
  return !code || !RESPONSE_TIMEOUT_CODES.has(code)
}

/**
 * HTTP status for an error thrown while proxying: 504 for a response timeout
 * or a body that broke off, 502 for another upstream failure, else 500.
 */
export function proxyErrorStatus(error: unknown): 504 | 502 | 500 {
  if (!isUpstreamNetworkError(error)) return 500
  return isRetryableUpstreamError(error) ? 502 : 504
}

/**
 * The JSON answer of a route handler whose proxying threw: 502 with
 * `{ error: 'API unavailable' }` when the API was unreachable, 504 with
 * `{ error: 'API timed out' }` when it did not answer in time, else the
 * former 500 `{ error: 'Internal server error' }`.
 */
export function proxyErrorResponse(error: unknown): NextResponse {
  const status = proxyErrorStatus(error)
  return NextResponse.json(
    {
      error:
        status === 502
          ? 'API unavailable'
          : status === 504
            ? 'API timed out'
            : 'Internal server error',
    },
    { status },
  )
}

/**
 * The JSON answer of an auth check proxy (`/api/auth/me`,
 * `/api/auth/me/contexts`) whose API call did not succeed. A 502, 503 or 504
 * means the API or its database is briefly unavailable (a deploy, a
 * PostgreSQL restart), not that the caller is signed out, so the body says
 * so and keeps the status and `Retry-After` the browser client repeats on;
 * any other status stays `{ error: 'Unauthorized' }`.
 */
export function authProxyFailureResponse(upstream: {
  status: number
  headers?: Headers
}): NextResponse {
  if (![502, 503, 504].includes(upstream.status)) {
    return NextResponse.json(
      { error: 'Unauthorized' },
      { status: upstream.status },
    )
  }
  const retryAfter = upstream.headers?.get('retry-after')
  return NextResponse.json(
    { error: 'Service briefly unavailable, please retry' },
    {
      status: upstream.status,
      headers: retryAfter ? { 'Retry-After': retryAfter } : undefined,
    },
  )
}
