/**
 * @jest-environment jsdom
 *
 * Per-request timeouts and the 502/503 retry switch. A stack of phone photos
 * uploaded over a slow exam-room uplink takes longer than the 30 s that
 * ordinary requests get, so multipart (FormData) bodies default to 180 s and
 * every request can set its own `timeoutMs`. An upload that starts a job
 * passes `retryUnavailable: false`, so a 503 reaches the caller once instead
 * of being repeated into a confusing "already in progress" conflict.
 */
jest.unmock('@/lib/api/base')

jest.mock('@/lib/utils/logger', () => ({
  __esModule: true,
  default: {
    debug: jest.fn(),
    info: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
  },
}))

import { BaseApiClient, REQUEST_TIMEOUT, UPLOAD_REQUEST_TIMEOUT } from '../base'

class TestClient extends BaseApiClient {}

const ok = () => ({
  ok: true,
  status: 200,
  statusText: 'OK',
  headers: new Headers({ 'content-type': 'application/json' }),
  text: async () => JSON.stringify({ id: 'job-1' }),
})

const unavailable = () => ({
  ok: false,
  status: 503,
  statusText: 'Service Unavailable',
  headers: new Headers({ 'content-type': 'application/json' }),
  text: async () => JSON.stringify({ detail: { code: 'dispatch_failed' } }),
})

/** A fetch that never answers on its own and rejects once it is aborted. */
function hangingFetch() {
  return jest.fn().mockImplementation(
    (_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => {
          const error = new Error('The operation was aborted.')
          error.name = 'AbortError'
          reject(error)
        })
      }),
  )
}

function photos(): FormData {
  const form = new FormData()
  form.append(
    'files',
    new Blob(['jpeg bytes'], { type: 'image/jpeg' }),
    'p1.jpg',
  )
  return form
}

/** Settle `promise` and report when it rejected, without leaving it unhandled. */
function track(promise: Promise<unknown>) {
  const state: { error?: any } = {}
  promise.catch((error) => {
    state.error = error
  })
  return state
}

describe('request timeouts', () => {
  const originalFetch = global.fetch
  let client: TestClient

  beforeEach(() => {
    jest.useFakeTimers()
    client = new TestClient()
  })

  afterEach(() => {
    jest.useRealTimers()
    global.fetch = originalFetch
  })

  it('exports the defaults through the api barrel', () => {
    expect(REQUEST_TIMEOUT).toBe(30_000)
    expect(UPLOAD_REQUEST_TIMEOUT).toBe(180_000)
    // '@/lib/api' (src/lib/api.ts, what extensions import) and the
    // src/lib/api/index.ts barrel; the test setup mocks the former.
    for (const barrel of ['@/lib/api', '../index']) {
      const mod = jest.requireActual(barrel)
      expect(mod.REQUEST_TIMEOUT).toBe(REQUEST_TIMEOUT)
      expect(mod.UPLOAD_REQUEST_TIMEOUT).toBe(UPLOAD_REQUEST_TIMEOUT)
    }
  })

  it('aborts an ordinary JSON request after 30 s', async () => {
    global.fetch = hangingFetch()
    const state = track(client.post('/things', { a: 1 }))

    await jest.advanceTimersByTimeAsync(REQUEST_TIMEOUT - 1)
    expect(state.error).toBeUndefined()
    await jest.advanceTimersByTimeAsync(1)
    expect(state.error?.name).toBe('AbortError')
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('gives a FormData upload 180 s instead of 30 s', async () => {
    global.fetch = hangingFetch()
    const state = track(client.post('/tasks/t1/ocr', photos()))

    await jest.advanceTimersByTimeAsync(REQUEST_TIMEOUT * 2)
    expect(state.error).toBeUndefined()
    await jest.advanceTimersByTimeAsync(
      UPLOAD_REQUEST_TIMEOUT - REQUEST_TIMEOUT * 2,
    )
    expect(state.error?.name).toBe('AbortError')
    // An aborted upload is not sent again.
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('honours an explicit timeoutMs, also for FormData', async () => {
    global.fetch = hangingFetch()
    const short = track(client.get('/slow', { timeoutMs: 5_000 }))
    const long = track(
      client.post('/tasks/t1/ocr', photos(), { timeoutMs: 300_000 }),
    )

    await jest.advanceTimersByTimeAsync(5_000)
    expect(short.error?.name).toBe('AbortError')
    await jest.advanceTimersByTimeAsync(UPLOAD_REQUEST_TIMEOUT)
    expect(long.error).toBeUndefined()
    await jest.advanceTimersByTimeAsync(
      300_000 - 5_000 - UPLOAD_REQUEST_TIMEOUT,
    )
    expect(long.error?.name).toBe('AbortError')
  })

  it('leaves a caller-provided signal alone', async () => {
    global.fetch = hangingFetch()
    const controller = new AbortController()
    const state = track(
      client.post('/tasks/t1/ocr', photos(), {
        signal: controller.signal,
        timeoutMs: 1_000,
      }),
    )

    await jest.advanceTimersByTimeAsync(UPLOAD_REQUEST_TIMEOUT * 2)
    expect(state.error).toBeUndefined()
    controller.abort()
    await jest.advanceTimersByTimeAsync(0)
    expect(state.error?.name).toBe('AbortError')
  })

  it('does not hand its own options to fetch', async () => {
    global.fetch = jest.fn().mockImplementation(async () => ok())
    await client.post('/tasks/t1/ocr', photos(), {
      timeoutMs: 180_000,
      retryUnavailable: false,
    })

    const init = (global.fetch as jest.Mock).mock.calls[0][1]
    expect(init).not.toHaveProperty('timeoutMs')
    expect(init).not.toHaveProperty('retryUnavailable')
    expect(init.body).toBeInstanceOf(FormData)
    // The browser sets the multipart boundary itself.
    expect(init.headers).not.toHaveProperty('Content-Type')
  })
})

describe('retryUnavailable on a job-creating upload', () => {
  const originalFetch = global.fetch

  afterEach(() => {
    global.fetch = originalFetch
  })

  it('sends the upload once and surfaces the structured 503', async () => {
    global.fetch = jest.fn().mockImplementation(async () => unavailable())
    const client = new TestClient()

    await expect(
      client.post('/tasks/t1/ocr', photos(), {
        timeoutMs: UPLOAD_REQUEST_TIMEOUT,
        retryUnavailable: false,
      }),
    ).rejects.toMatchObject({
      response: { status: 503, data: { detail: { code: 'dispatch_failed' } } },
    })
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('still retries a 503 twice without the opt-out', async () => {
    global.fetch = jest.fn().mockImplementation(async () => unavailable())
    const client = new TestClient()

    await expect(client.post('/tasks/t1/ocr', photos())).rejects.toMatchObject({
      response: { status: 503 },
    })
    expect(global.fetch).toHaveBeenCalledTimes(3)
  }, 10000)
})
