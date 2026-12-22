/**
 * @jest-environment node
 *
 * The catch-all proxy when the API cannot be reached: an api pod that is
 * starting, stopping or being replaced during a deploy refuses or resets the
 * connection, and undici's fetch throws instead of answering.
 *
 * - The browser sees 502, never 500: its client (lib/api/base.ts) repeats a
 *   502/503 after 1 s and 2 s, a 500 is final. Before, every such blip
 *   reached the page as an unretried "Internal server error".
 * - Idempotent requests whose body the proxy still holds are repeated here
 *   first, like an upstream 502/503; a POST or a streamed body is not.
 * - A response timeout is a 504, repeated neither here nor by the browser
 *   client: the request may have run.
 */

jest.mock('@/lib/utils/logger', () => ({
  logger: { debug: jest.fn() },
}))

// Real undici classes, as in route.redirect-retry.test.ts: jest.setup.js
// swaps them for simplified stand-ins.
const undici = jest.requireActual('undici')
Object.assign(global, {
  Request: undici.Request,
  Response: undici.Response,
  Headers: undici.Headers,
  FormData: undici.FormData,
})
const { NextRequest } = require('next/server')
const { GET, POST, PUT } = require('../route')

const API = 'http://api:8000'

function fetchFailed(code: string): TypeError {
  return new TypeError('fetch failed', {
    cause: Object.assign(new Error(`connect ${code}`), { code }),
  })
}

function ok(body = '{"ok":true}') {
  return new Response(body, {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

const ctx = (path: string) => ({
  params: Promise.resolve({ path: path.split('/') }),
})

/** Fake only the backoff timers: web streams need the real microtask queue. */
function useBackoffTimers() {
  jest.useFakeTimers({
    doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'],
  })
}

async function settle<T>(promise: Promise<T>): Promise<T> {
  // Let each backoff timer fire as the loop reaches it.
  for (let i = 0; i < 10; i++) {
    await jest.advanceTimersByTimeAsync(5000)
  }
  return promise
}

describe('catch-all proxy: API unreachable', () => {
  const originalEnv = { ...process.env }
  let fetchMock: jest.Mock

  beforeEach(() => {
    process.env = { ...originalEnv, API_BASE_URL: API }
    fetchMock = jest.fn()
    global.fetch = fetchMock as unknown as typeof fetch
    jest.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    process.env = originalEnv
    jest.useRealTimers()
    jest.restoreAllMocks()
  })

  it('repeats a GET whose connection was refused and returns the answer', async () => {
    useBackoffTimers()
    fetchMock
      .mockRejectedValueOnce(fetchFailed('ECONNREFUSED'))
      .mockResolvedValueOnce(ok())

    const response = await settle(
      GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      ),
    )

    expect(response.status).toBe(200)
    expect(await response.json()).toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('repeats a PUT (draft autosave) after a reset connection', async () => {
    useBackoffTimers()
    fetchMock
      .mockRejectedValueOnce(fetchFailed('ECONNRESET'))
      .mockRejectedValueOnce(fetchFailed('UND_ERR_SOCKET'))
      .mockResolvedValueOnce(ok())

    const response = await settle(
      PUT(
        new NextRequest(
          'http://localhost:3000/api/projects/p1/tasks/t1/draft',
          {
            method: 'PUT',
            headers: {
              'content-type': 'application/json',
              'content-length': '13',
            },
            body: '{"draft":"x"}',
          },
        ),
        ctx('projects/p1/tasks/t1/draft'),
      ),
    )

    expect(response.status).toBe(200)
    expect(fetchMock).toHaveBeenCalledTimes(3)
    // The buffered body went out again on every attempt.
    for (const call of fetchMock.mock.calls) {
      expect(new TextDecoder().decode(call[1].body)).toBe('{"draft":"x"}')
    }
  })

  it('answers 502 once the retries are used up', async () => {
    useBackoffTimers()
    fetchMock.mockRejectedValue(fetchFailed('ECONNREFUSED'))

    const response = await settle(
      GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      ),
    )

    expect(response.status).toBe(502)
    expect(await response.json()).toEqual({ error: 'API unavailable' })
    // The first attempt and three repeats.
    expect(fetchMock).toHaveBeenCalledTimes(4)
  })

  it('answers a POST with 502 at once, without repeating it', async () => {
    fetchMock.mockRejectedValue(fetchFailed('ECONNRESET'))

    const response = await POST(
      new NextRequest('http://localhost:3000/api/tasks/t1/annotations', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'content-length': '2' },
        body: '{}',
      }),
      ctx('tasks/t1/annotations'),
    )

    expect(response.status).toBe(502)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('does not repeat a response timeout', async () => {
    fetchMock.mockRejectedValue(fetchFailed('UND_ERR_HEADERS_TIMEOUT'))

    const response = await GET(
      new NextRequest('http://localhost:3000/api/projects'),
      ctx('projects'),
    )

    expect(response.status).toBe(504)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('does not repeat a streamed body', async () => {
    fetchMock.mockRejectedValue(fetchFailed('ECONNRESET'))

    // No content-length: the proxy streams the body instead of buffering it.
    const response = await PUT(
      new NextRequest('http://localhost:3000/api/imports/i1', {
        method: 'PUT',
        body: new ReadableStream({
          start(controller) {
            controller.enqueue(new TextEncoder().encode('chunk'))
            controller.close()
          },
        }),
        duplex: 'half',
      } as RequestInit),
      ctx('imports/i1'),
    )

    expect(response.status).toBe(502)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('keeps 500 for an error that is not the network', async () => {
    fetchMock.mockRejectedValue(new Error('a bug, not the network'))

    const response = await GET(
      new NextRequest('http://localhost:3000/api/projects'),
      ctx('projects'),
    )

    expect(response.status).toBe(500)
    expect(await response.json()).toEqual({ error: 'Internal server error' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
