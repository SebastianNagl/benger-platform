/**
 * A refresh the server could not answer is not a signed-out session.
 *
 * While PostgreSQL restarted (a deploy), authenticated calls got a 401 and
 * the refresh after it a 500, and the client called onAuthFailure, which sent
 * students on an exam page to /login. The API now answers 503 there, and the
 * client asks the refresh again (after 1, 2, 4 and 8 s) and, if the server is
 * still unavailable, fails the request with a retryable 503 and keeps the
 * user signed in. Only a 502, 503 or 504 or a network error counts as
 * unavailable; any other failed refresh (401, 403, 400, 429, 500, ...) ends
 * the session as before.
 */

jest.unmock('@/lib/api/base')

import { BaseApiClient, REFRESH_RETRY_DELAYS_MS } from '../base'

jest.mock('@/lib/utils/translate', () => ({
  translate: (key: string) => key,
}))

jest.mock('@/lib/utils/logger', () => {
  const mockLogger = {
    debug: jest.fn(),
    info: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
  }
  return { __esModule: true, default: mockLogger, logger: mockLogger }
})

class TestApiClient extends BaseApiClient {
  get(endpoint: string): Promise<any> {
    return (this as any).request(endpoint, { method: 'PUT', body: '{}' })
  }

  authCheck(endpoint: string): Promise<any> {
    return (this as any).authCheckRequest(endpoint)
  }
}

const json = (status: number, body: unknown) => ({
  ok: status >= 200 && status < 300,
  status,
  statusText: String(status),
  headers: new Headers({ 'content-type': 'application/json' }),
  text: async () => JSON.stringify(body),
  json: async () => body,
})

const unauthorized = () =>
  json(401, { detail: 'Could not validate credentials' })
const unavailable = () =>
  json(503, { detail: 'Authentication temporarily unavailable' })

/** Answer each URL from its own queue of responses. */
function routeFetch(routes: Record<string, Array<() => unknown>>) {
  ;(global.fetch as jest.Mock).mockImplementation(async (url: string) => {
    const key = Object.keys(routes).find((path) => url.endsWith(path))
    const next = key ? routes[key].shift() : undefined
    if (!next) throw new Error(`unexpected fetch ${url}`)
    return next()
  })
}

const calls = (path: string) =>
  (global.fetch as jest.Mock).mock.calls.filter(([url]) => url.endsWith(path))
    .length

const TOTAL_RETRY_MS = REFRESH_RETRY_DELAYS_MS.reduce((a, b) => a + b, 0)

describe('BaseApiClient: refresh while the server is unavailable', () => {
  let client: TestApiClient
  let onAuthFailure: jest.Mock

  beforeEach(() => {
    jest.useFakeTimers()
    global.fetch = jest.fn()
    client = new TestApiClient()
    client.clearCache()
    onAuthFailure = jest.fn()
    client.setAuthFailureHandler(onAuthFailure)
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it('keeps the user signed in and fails the request with a 503', async () => {
    routeFetch({
      '/drafts/1': [unauthorized],
      '/auth/refresh': Array.from(
        { length: REFRESH_RETRY_DELAYS_MS.length + 1 },
        () => unavailable,
      ),
    })

    const result = client.get('/drafts/1').catch((error) => error)
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS + 1000)
    const error = await result

    expect(error.response.status).toBe(503)
    expect(error.name).toBe('SessionUnavailableError')
    expect(onAuthFailure).not.toHaveBeenCalled()
    expect(calls('/auth/refresh')).toBe(REFRESH_RETRY_DELAYS_MS.length + 1)
  })

  it('carries on once the refresh succeeds again', async () => {
    routeFetch({
      '/drafts/1': [unauthorized, () => json(200, { saved: true })],
      '/auth/refresh': [
        unavailable,
        () => {
          throw new TypeError('fetch failed')
        },
        () => json(200, { expires_in: 900 }),
      ],
    })

    const result = client.get('/drafts/1')
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)

    await expect(result).resolves.toEqual({ saved: true })
    expect(onAuthFailure).not.toHaveBeenCalled()
    expect(calls('/auth/refresh')).toBe(3)
  })

  it('still signs the user out when the refresh is refused', async () => {
    routeFetch({
      '/drafts/1': [unauthorized],
      '/auth/refresh': [
        unavailable,
        () => json(401, { detail: 'Invalid refresh token' }),
      ],
    })

    const result = client.get('/drafts/1').catch((error) => error)
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)
    const error = await result

    expect(error.response.status).toBe(401)
    expect(onAuthFailure).toHaveBeenCalledTimes(1)
  })

  it.each([502, 504])(
    'asks a refresh answering %i again, like a 503',
    async (status) => {
      routeFetch({
        '/drafts/1': [unauthorized, () => json(200, { saved: true })],
        '/auth/refresh': [
          () => json(status, { detail: 'Bad gateway' }),
          () => json(200, { expires_in: 900 }),
        ],
      })

      const result = client.get('/drafts/1')
      await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)

      await expect(result).resolves.toEqual({ saved: true })
      expect(onAuthFailure).not.toHaveBeenCalled()
      expect(calls('/auth/refresh')).toBe(2)
    },
  )

  it.each([500, 429, 400])(
    'signs the user out at once when the refresh answers %i',
    async (status) => {
      routeFetch({
        '/drafts/1': [unauthorized],
        '/auth/refresh': [() => json(status, { detail: 'failed' })],
      })

      const result = client.get('/drafts/1').catch((error) => error)
      await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)
      const error = await result

      expect(error.response.status).toBe(401)
      expect(error.name).not.toBe('SessionUnavailableError')
      expect(onAuthFailure).toHaveBeenCalledTimes(1)
      expect(calls('/auth/refresh')).toBe(1)
    },
  )

  it('session check: a refresh answering 500 is "Unauthenticated"', async () => {
    routeFetch({
      '/auth/me': [unauthorized],
      '/auth/refresh': [() => json(500, { detail: 'Internal error' })],
    })

    const result = client.authCheck('/auth/me').catch((error) => error)
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)
    const error = await result

    expect(error.message).toBe('Unauthenticated')
    expect(calls('/auth/refresh')).toBe(1)
  })

  it('session check: an unavailable refresh is not "Unauthenticated"', async () => {
    routeFetch({
      '/auth/me': [unauthorized],
      '/auth/refresh': Array.from(
        { length: REFRESH_RETRY_DELAYS_MS.length + 1 },
        () => unavailable,
      ),
    })

    const result = client.authCheck('/auth/me').catch((error) => error)
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS + 1000)
    const error = await result

    expect(error.name).toBe('SessionUnavailableError')
    expect(error.message).not.toContain('Unauthenticated')
  })

  it('session check: a 503 of the check itself is asked again', async () => {
    routeFetch({
      '/auth/me': [unavailable, unavailable, () => json(200, { id: 'u1' })],
    })

    const result = client.authCheck('/auth/me')
    await jest.advanceTimersByTimeAsync(TOTAL_RETRY_MS)

    await expect(result).resolves.toEqual({ id: 'u1' })
    expect(calls('/auth/me')).toBe(3)
    expect(calls('/auth/refresh')).toBe(0)
  })
})
