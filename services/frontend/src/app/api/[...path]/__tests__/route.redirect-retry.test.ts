/**
 * @jest-environment node
 *
 * Redirects and 502/503 retries in the catch-all proxy.
 *
 * - A download answers 302 to a presigned object-storage URL. That redirect
 *   goes back to the browser, so page images and downloads no longer travel
 *   through the single frontend pod. Internal redirects (relative, or to a
 *   plain-http host the browser cannot reach) are still followed here.
 * - A 502/503 is repeated only for idempotent methods whose body the proxy
 *   still holds. Repeating used to call `request.clone()` on an already read
 *   body, which threw and turned the API's structured 503 into an opaque 500;
 *   a large streamed photo upload hit exactly that.
 */

jest.mock('@/lib/utils/logger', () => ({
  logger: { debug: jest.fn() },
}))

// jest.setup.js swaps the fetch globals for simplified stand-ins (string
// bodies, no arrayBuffer). These tests are about body handling, so they run
// on the real undici classes, installed before next/server and the route
// load (NextRequest and NextResponse extend the globals at import time).
const undici = jest.requireActual('undici')
Object.assign(global, {
  Request: undici.Request,
  Response: undici.Response,
  Headers: undici.Headers,
  FormData: undici.FormData,
})
const { NextRequest } = require('next/server')
const { DELETE, GET, POST, PUT } = require('../route')

const API = 'http://api:8000'
const PRESIGNED =
  'https://storage.what-a-benger.net/benger-exports/submissions/2026/12/u1/p1.jpg?X-Amz-Signature=abc'

function upstream(
  status: number,
  init: { headers?: Record<string, string>; body?: string } = {},
) {
  return new Response(init.body ?? null, {
    status,
    headers: init.headers,
  })
}

function unavailable() {
  return upstream(503, {
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ detail: { code: 'dispatch_failed' } }),
  })
}

/** Fake only the backoff timers: web streams need the real microtask queue. */
function useBackoffTimers() {
  jest.useFakeTimers({
    doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'],
  })
}

const ctx = (path: string) => ({
  params: Promise.resolve({ path: path.split('/') }),
})

describe('catch-all proxy: redirects and retries', () => {
  const originalEnv = { ...process.env }
  let fetchMock: jest.Mock

  beforeEach(() => {
    process.env = { ...originalEnv, API_BASE_URL: API }
    fetchMock = jest.fn()
    global.fetch = fetchMock as unknown as typeof fetch
  })

  afterEach(() => {
    process.env = originalEnv
    jest.useRealTimers()
  })

  describe('redirects', () => {
    it('hands a presigned storage redirect back to the browser', async () => {
      fetchMock.mockResolvedValueOnce(
        upstream(302, { headers: { location: PRESIGNED } }),
      )

      const response = await GET(
        new NextRequest(
          'http://localhost:3000/api/ext/submission-uploads/files/f1/download',
        ),
        ctx('ext/submission-uploads/files/f1/download'),
      )

      expect(response.status).toBe(302)
      expect(response.headers.get('location')).toBe(PRESIGNED)
      expect(fetchMock.mock.calls.length).toBe(1)
      expect(fetchMock.mock.calls[0][0]).toBe(
        `${API}/api/ext/submission-uploads/files/f1/download`,
      )
      expect(fetchMock.mock.calls[0][1].redirect).toBe('manual')
    })

    it.each([
      ['a relative Location', '/api/projects/'],
      ['the API host itself', `${API}/api/projects/`],
      ['a plain-http storage host', 'http://minio:9000/bucket/key?sig=1'],
    ])('follows %s server-side', async (_label, location) => {
      fetchMock
        .mockResolvedValueOnce(upstream(307, { headers: { location } }))
        .mockResolvedValueOnce(
          upstream(200, {
            headers: { 'content-type': 'application/json' },
            body: '{"ok":true}',
          }),
        )

      const response = await GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      )

      expect(response.status).toBe(200)
      expect(await response.text()).toBe('{"ok":true}')
      expect(fetchMock.mock.calls.length).toBe(2)
      expect(fetchMock.mock.calls[1][1].redirect).toBeUndefined()
    })

    it('leaves redirects of writes to fetch, as before', async () => {
      fetchMock.mockResolvedValueOnce(
        upstream(200, {
          headers: { 'content-type': 'application/json' },
          body: '{}',
        }),
      )

      await POST(
        new NextRequest('http://localhost:3000/api/things', {
          method: 'POST',
          body: '{}',
          headers: { 'content-length': '2' },
        }),
        ctx('things'),
      )

      expect(fetchMock.mock.calls.length).toBe(1)
      expect(fetchMock.mock.calls[0][1].redirect).toBeUndefined()
    })
  })

  describe('502/503', () => {
    it('returns the clean 503 of a large streamed upload', async () => {
      fetchMock.mockResolvedValue(unavailable())
      const big = new Uint8Array(6 * 1024 * 1024).fill(0x41)

      const response = await POST(
        new NextRequest(
          'http://localhost:3000/api/ext/submission-uploads/tasks/t1/ocr',
          {
            method: 'POST',
            body: big,
            headers: {
              'content-type': 'multipart/form-data; boundary=x',
              'content-length': String(big.byteLength),
            },
          },
        ),
        ctx('ext/submission-uploads/tasks/t1/ocr'),
      )

      expect(response.status).toBe(503)
      expect(await response.json()).toEqual({
        detail: { code: 'dispatch_failed' },
      })
      expect(fetchMock.mock.calls.length).toBe(1)
      expect(fetchMock.mock.calls[0][1].duplex).toBe('half')
    })

    it('does not repeat a small POST either', async () => {
      fetchMock.mockResolvedValue(unavailable())

      const response = await POST(
        new NextRequest(
          'http://localhost:3000/api/ext/submission-uploads/tasks/t1/ocr',
          {
            method: 'POST',
            body: 'small',
            headers: { 'content-length': '5' },
          },
        ),
        ctx('ext/submission-uploads/tasks/t1/ocr'),
      )

      expect(response.status).toBe(503)
      expect(await response.json()).toEqual({
        detail: { code: 'dispatch_failed' },
      })
      expect(fetchMock.mock.calls.length).toBe(1)
    })

    it('repeats a GET with backoff until it succeeds', async () => {
      useBackoffTimers()
      fetchMock
        .mockResolvedValueOnce(upstream(502))
        .mockResolvedValueOnce(unavailable())
        .mockResolvedValueOnce(
          upstream(200, {
            headers: { 'content-type': 'application/json' },
            body: '[]',
          }),
        )

      const pending = GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      )
      await jest.advanceTimersByTimeAsync(999)
      expect(fetchMock.mock.calls.length).toBe(1)
      await jest.advanceTimersByTimeAsync(1 + 2000)
      const response = await pending

      expect(response.status).toBe(200)
      expect(await response.text()).toBe('[]')
      expect(fetchMock.mock.calls.length).toBe(3)
    })

    it('repeats a GET whose 503 body is one branch of a tee', async () => {
      // Next.js's patched fetch hands out one branch of a teed body. Per the
      // WHATWG streams spec, cancelling one tee branch only settles once the
      // other branch is cancelled too, so a proxy that awaited the cancel
      // never sent the retry (found driving `next dev` against a stub API).
      useBackoffTimers()
      const teedUnavailable = () => {
        const [branch] = new ReadableStream({
          start(controller) {
            controller.enqueue(new TextEncoder().encode('{"detail":"x"}'))
            controller.close()
          },
        }).tee()
        return new Response(branch, { status: 503 })
      }
      fetchMock
        .mockResolvedValueOnce(teedUnavailable())
        .mockResolvedValueOnce(upstream(200, { body: '[]' }))

      const pending = GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      )
      await jest.advanceTimersByTimeAsync(1000)
      const response = await pending

      expect(response.status).toBe(200)
      expect(fetchMock.mock.calls.length).toBe(2)
    })

    it('gives up on a GET after three retries and returns the 503', async () => {
      useBackoffTimers()
      fetchMock.mockImplementation(async () => unavailable())

      const pending = GET(
        new NextRequest('http://localhost:3000/api/projects'),
        ctx('projects'),
      )
      await jest.advanceTimersByTimeAsync(1000 + 2000 + 3000)
      const response = await pending

      expect(response.status).toBe(503)
      expect(await response.json()).toEqual({
        detail: { code: 'dispatch_failed' },
      })
      expect(fetchMock.mock.calls.length).toBe(4)
    })

    it('repeats a buffered PUT with the same body', async () => {
      useBackoffTimers()
      const seen: string[] = []
      fetchMock.mockImplementation(async (_url: string, init: RequestInit) => {
        seen.push(new TextDecoder().decode(init.body as ArrayBuffer))
        return seen.length === 1
          ? unavailable()
          : upstream(200, {
              headers: { 'content-type': 'application/json' },
              body: '{}',
            })
      })

      const pending = PUT(
        new NextRequest(
          'http://localhost:3000/api/projects/p1/tasks/t1/draft',
          {
            method: 'PUT',
            body: '{"draft":1}',
            headers: { 'content-length': '11' },
          },
        ),
        ctx('projects/p1/tasks/t1/draft'),
      )
      await jest.advanceTimersByTimeAsync(1000)
      const response = await pending

      expect(response.status).toBe(200)
      expect(seen).toEqual(['{"draft":1}', '{"draft":1}'])
    })

    it('uses the longer delay for annotation endpoints', async () => {
      useBackoffTimers()
      fetchMock
        .mockResolvedValueOnce(unavailable())
        .mockResolvedValueOnce(upstream(204))

      const pending = DELETE(
        new NextRequest('http://localhost:3000/api/annotations/a1', {
          method: 'DELETE',
        }),
        ctx('annotations/a1'),
      )
      await jest.advanceTimersByTimeAsync(1999)
      expect(fetchMock.mock.calls.length).toBe(1)
      await jest.advanceTimersByTimeAsync(1)
      const response = await pending

      expect(response.status).toBe(204)
      expect(fetchMock.mock.calls.length).toBe(2)
    })
  })
})
