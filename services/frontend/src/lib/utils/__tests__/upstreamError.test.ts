/**
 * @jest-environment node
 *
 * How the route handlers classify an error their fetch to the API threw.
 * The error shapes are undici's (Node's fetch): a refused or reset
 * connection is `TypeError('fetch failed')` with the socket error as
 * `cause`, a body that broke off is `TypeError('terminated')`.
 */

import {
  authProxyFailureResponse,
  isRetryableUpstreamError,
  isUpstreamNetworkError,
  proxyErrorResponse,
  proxyErrorStatus,
} from '../upstreamError'

function socketError(code: string, message = code): Error {
  return Object.assign(new Error(message), { code })
}

function fetchFailed(code?: string): TypeError {
  return new TypeError('fetch failed', {
    cause: code ? socketError(code) : new Error('bad port'),
  })
}

describe('isUpstreamNetworkError', () => {
  it.each([
    'ECONNREFUSED',
    'ECONNRESET',
    'EPIPE',
    'ENOTFOUND',
    'EAI_AGAIN',
    'UND_ERR_SOCKET',
    'UND_ERR_CONNECT_TIMEOUT',
    'UND_ERR_HEADERS_TIMEOUT',
  ])('fetch failed with %s', (code) => {
    expect(isUpstreamNetworkError(fetchFailed(code))).toBe(true)
  })

  it('a body that broke off mid-stream', () => {
    const error = new TypeError('terminated', {
      cause: socketError('UND_ERR_SOCKET', 'other side closed'),
    })
    expect(isUpstreamNetworkError(error)).toBe(true)
  })

  it('fetch failed without a coded cause', () => {
    expect(isUpstreamNetworkError(fetchFailed())).toBe(true)
  })

  it('a bare socket error', () => {
    expect(isUpstreamNetworkError(socketError('ECONNRESET'))).toBe(true)
  })

  it.each([
    ['a plain Error', new Error('Network error')],
    ['a SyntaxError from a non-JSON body', new SyntaxError('Unexpected token')],
    ['another TypeError', new TypeError('x is not a function')],
    ['an unknown code', socketError('ERR_INVALID_ARG_TYPE')],
    ['a string', 'boom'],
    ['undefined', undefined],
  ])('not %s', (_label, error) => {
    expect(isUpstreamNetworkError(error)).toBe(false)
  })
})

describe('isRetryableUpstreamError', () => {
  it('retries a refused or reset connection', () => {
    expect(isRetryableUpstreamError(fetchFailed('ECONNREFUSED'))).toBe(true)
    expect(isRetryableUpstreamError(fetchFailed('UND_ERR_SOCKET'))).toBe(true)
  })

  it('does not retry a response timeout: the request may have run', () => {
    expect(
      isRetryableUpstreamError(fetchFailed('UND_ERR_HEADERS_TIMEOUT')),
    ).toBe(false)
    expect(isRetryableUpstreamError(fetchFailed('UND_ERR_BODY_TIMEOUT'))).toBe(
      false,
    )
  })

  it.each([
    ['a socket close', socketError('UND_ERR_SOCKET', 'other side closed')],
    ['a reset', socketError('ECONNRESET')],
    ['no coded cause', new Error('aborted')],
  ])(
    'does not retry a body that broke off after the API answered (%s)',
    (_label, cause) => {
      expect(
        isRetryableUpstreamError(new TypeError('terminated', { cause })),
      ).toBe(false)
    },
  )

  it('does not retry an application error', () => {
    expect(isRetryableUpstreamError(new Error('boom'))).toBe(false)
  })
})

describe('proxyErrorResponse', () => {
  it('answers 502 when the API was unreachable', async () => {
    expect(proxyErrorStatus(fetchFailed('ECONNREFUSED'))).toBe(502)
    const response = proxyErrorResponse(fetchFailed('ECONNREFUSED'))
    expect(response.status).toBe(502)
    expect(await response.json()).toEqual({ error: 'API unavailable' })
  })

  it('answers 504, which the browser does not repeat, for a response timeout', async () => {
    expect(proxyErrorStatus(fetchFailed('UND_ERR_HEADERS_TIMEOUT'))).toBe(504)
    expect(proxyErrorStatus(fetchFailed('UND_ERR_BODY_TIMEOUT'))).toBe(504)
    const response = proxyErrorResponse(fetchFailed('UND_ERR_HEADERS_TIMEOUT'))
    expect(response.status).toBe(504)
    expect(await response.json()).toEqual({ error: 'API timed out' })
  })

  it('answers 504 for a body that broke off: the API already ran the request', async () => {
    const error = new TypeError('terminated', {
      cause: socketError('UND_ERR_SOCKET', 'other side closed'),
    })
    expect(proxyErrorStatus(error)).toBe(504)
    const response = proxyErrorResponse(error)
    expect(response.status).toBe(504)
    expect(await response.json()).toEqual({ error: 'API timed out' })
  })

  it('keeps 500 for a bug in the handler', async () => {
    expect(proxyErrorStatus(new SyntaxError('Unexpected token'))).toBe(500)
    const response = proxyErrorResponse(new SyntaxError('Unexpected token'))
    expect(response.status).toBe(500)
    expect(await response.json()).toEqual({ error: 'Internal server error' })
  })
})

describe('authProxyFailureResponse', () => {
  it.each([502, 503, 504])(
    'answers %i as briefly unavailable, keeping the status',
    async (status) => {
      const response = authProxyFailureResponse({
        status,
        headers: new Headers(),
      })
      expect(response.status).toBe(status)
      expect(response.headers.get('Retry-After')).toBeNull()
      expect(await response.json()).toEqual({
        error: 'Service briefly unavailable, please retry',
      })
    },
  )

  it('passes the API Retry-After on', () => {
    const response = authProxyFailureResponse({
      status: 503,
      headers: new Headers({ 'Retry-After': '2' }),
    })
    expect(response.headers.get('Retry-After')).toBe('2')
  })

  it.each([401, 403, 500])('keeps Unauthorized for %i', async (status) => {
    const response = authProxyFailureResponse({ status })
    expect(response.status).toBe(status)
    expect(await response.json()).toEqual({ error: 'Unauthorized' })
  })
})
