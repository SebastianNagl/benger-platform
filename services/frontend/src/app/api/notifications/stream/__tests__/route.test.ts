/**
 * @jest-environment node
 */

import {
  endStreamsForShutdown,
  resetStreamShutdownForTests,
  SHUTDOWN_RETRY_FRAME,
} from '@/lib/utils/streamShutdown'
import { NextRequest } from 'next/server'
import { GET } from '../route'

describe('SSE Notification Stream Route - Business Logic', () => {
  let mockFetch: jest.Mock

  beforeEach(() => {
    mockFetch = jest.fn()
    global.fetch = mockFetch
  })

  afterEach(() => {
    jest.restoreAllMocks()
  })

  describe('API Base URL Detection', () => {
    it('uses localhost API for localhost host', async () => {
      const headers = new Headers()
      headers.set('host', 'localhost:3000')
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://localhost:3000/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://localhost:8001/api/notifications/stream',
        expect.any(Object),
      )
    })

    it('uses internal Docker API for benger.localhost', async () => {
      const headers = new Headers()
      headers.set('host', 'benger.localhost')
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://benger.localhost/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://api:8000/api/notifications/stream',
        expect.any(Object),
      )
    })

    it('uses production API for what-a-benger.net', async () => {
      const headers = new Headers()
      headers.set('host', 'what-a-benger.net')
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://what-a-benger.net/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://benger-api:8000/api/notifications/stream',
        expect.any(Object),
      )
    })

    it('uses staging API for staging.what-a-benger.net', async () => {
      const headers = new Headers()
      headers.set('host', 'staging.what-a-benger.net')
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://staging.what-a-benger.net/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://benger-api:8000/api/notifications/stream',
        expect.any(Object),
      )
    })

    it('falls back to localhost API when host header is missing', async () => {
      const headers = new Headers()
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://example.com/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://api:8000/api/notifications/stream',
        expect.any(Object),
      )
    })
  })

  /** A backend stream response whose reader yields `chunks`, then ends. */
  function backendStream(chunks: string[] = []) {
    const encoder = new TextEncoder()
    const read = jest.fn()
    chunks.forEach((chunk) =>
      read.mockResolvedValueOnce({ done: false, value: encoder.encode(chunk) }),
    )
    read.mockResolvedValue({ done: true, value: undefined })
    return { ok: true, status: 200, body: { getReader: () => ({ read }) } }
  }

  /** A response of the API's refresh endpoint. */
  function refreshAnswer(status: number, setCookies: string[] = []) {
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: { getSetCookie: () => setCookies },
    }
  }

  function streamRequest(cookie?: string, extra: Record<string, string> = {}) {
    const headers = new Headers({ host: 'localhost:3000', ...extra })
    if (cookie) headers.set('cookie', cookie)
    return new NextRequest('http://localhost:3000/api/notifications/stream', {
      headers,
    })
  }

  async function bodyText(response: Response) {
    const reader = response.body!.getReader()
    const decoder = new TextDecoder()
    let text = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      text += decoder.decode(value)
    }
    return text
  }

  const REFRESH_URL = 'http://localhost:8001/api/auth/refresh'
  const STREAM_URL = 'http://localhost:8001/api/notifications/stream'
  const DELETE_REFRESH_COOKIE =
    'refresh_token=""; expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; Max-Age=0; Path=/; SameSite=lax'

  const streamCalls = () =>
    mockFetch.mock.calls.filter(([url]) => url === STREAM_URL)

  describe('Session ended (regression: endless reconnect of a dead tab)', () => {
    it('answers a refused refresh with a plain 401, relays the cookie deletion and never asks the backend stream', async () => {
      mockFetch.mockResolvedValueOnce(
        refreshAnswer(401, [DELETE_REFRESH_COOKIE]),
      )

      const response = await GET(streamRequest('refresh_token=dead'))

      expect(response.status).toBe(401)
      // Not an event stream: a browser EventSource closes for good instead
      // of reconnecting by itself every 3 seconds.
      expect(response.headers.get('content-type')).toBe('application/json')
      expect(await response.json()).toEqual({
        detail: 'Authentication required',
      })
      const cookies = response.headers.getSetCookie()
      expect(cookies).toHaveLength(1)
      expect(cookies[0]).toMatch(/^refresh_token="";/)
      expect(cookies[0]).toContain('Max-Age=0')
      expect(mockFetch).toHaveBeenCalledTimes(1)
      expect(mockFetch).toHaveBeenCalledWith(
        REFRESH_URL,
        expect.objectContaining({ method: 'POST' }),
      )
      expect(streamCalls()).toHaveLength(0)
    })

    it('treats a forbidden refresh like a refused one', async () => {
      mockFetch.mockResolvedValueOnce(refreshAnswer(403))

      const response = await GET(streamRequest('refresh_token=dead'))

      expect(response.status).toBe(401)
      expect(streamCalls()).toHaveLength(0)
    })

    it('answers 401 without any request when there are no credentials', async () => {
      const response = await GET(streamRequest())

      expect(response.status).toBe(401)
      expect(response.headers.get('content-type')).toBe('application/json')
      expect(mockFetch).not.toHaveBeenCalled()
    })

    it('answers 401 without any request for unrelated cookies only', async () => {
      const response = await GET(streamRequest('theme=dark; locale=de'))

      expect(response.status).toBe(401)
      expect(mockFetch).not.toHaveBeenCalled()
    })

    it('answers a backend 401 with a plain 401', async () => {
      mockFetch.mockResolvedValueOnce({ ok: false, status: 401 })

      const response = await GET(streamRequest('access_token=expired'))

      expect(response.status).toBe(401)
      expect(response.headers.get('content-type')).toBe('application/json')
    })

    it('answers a backend 403 with a plain 401', async () => {
      mockFetch.mockResolvedValueOnce({ ok: false, status: 403 })

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(401)
    })

    it('relays the rotated cookies even when the backend then refuses the stream', async () => {
      const rotated = [
        'access_token=fresh; HttpOnly; Path=/; SameSite=lax',
        'refresh_token=next; HttpOnly; Path=/; SameSite=lax',
      ]
      mockFetch
        .mockResolvedValueOnce(refreshAnswer(200, rotated))
        .mockResolvedValueOnce({ ok: false, status: 401 })

      const response = await GET(streamRequest('refresh_token=old'))

      expect(response.status).toBe(401)
      const cookies = response.headers.getSetCookie()
      expect(cookies.some((c) => c.startsWith('refresh_token=next'))).toBe(true)
    })
  })

  describe('Token refresh', () => {
    it('refreshes when only the refresh cookie is present and streams with the new access token', async () => {
      mockFetch
        .mockResolvedValueOnce(
          refreshAnswer(200, [
            'access_token=new_access; Path=/; HttpOnly',
            'refresh_token=rotated; Path=/; HttpOnly',
          ]),
        )
        .mockResolvedValueOnce(backendStream())

      const response = await GET(streamRequest('refresh_token=old'))

      expect(response.status).toBe(200)
      expect(mockFetch).toHaveBeenNthCalledWith(
        1,
        REFRESH_URL,
        expect.objectContaining({
          method: 'POST',
          headers: expect.objectContaining({ Cookie: 'refresh_token=old' }),
        }),
      )
      const [url, init] = mockFetch.mock.calls[1]
      expect(url).toBe(STREAM_URL)
      expect(init.headers.get('cookie')).toBe(
        'refresh_token=old; access_token=new_access',
      )
      // The rotated cookies reach the browser.
      const cookies = response.headers.getSetCookie()
      expect(cookies.some((c) => c.startsWith('access_token=new_access'))).toBe(
        true,
      )
      expect(cookies.some((c) => c.startsWith('refresh_token=rotated'))).toBe(
        true,
      )
    })

    it('does not stream when a successful refresh set no access cookie', async () => {
      mockFetch.mockResolvedValueOnce(refreshAnswer(200, []))

      const response = await GET(streamRequest('refresh_token=old'))

      expect(response.status).toBe(401)
      expect(streamCalls()).toHaveLength(0)
    })

    it('answers 502 without streaming when the refresh endpoint fails', async () => {
      mockFetch.mockResolvedValueOnce(refreshAnswer(503))

      const response = await GET(streamRequest('refresh_token=old'))

      expect(response.status).toBe(502)
      expect(streamCalls()).toHaveLength(0)
    })

    it('answers 502 without streaming when the refresh request throws', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      mockFetch.mockRejectedValueOnce(new Error('connect ECONNREFUSED'))

      const response = await GET(streamRequest('refresh_token=old'))

      expect(response.status).toBe(502)
      expect(streamCalls()).toHaveLength(0)
      expect(errSpy).toHaveBeenCalledWith(
        'SSE Proxy - Token refresh error:',
        expect.any(Error),
      )
    })

    it('skips the refresh when the access cookie is present', async () => {
      mockFetch.mockResolvedValueOnce(backendStream())

      await GET(streamRequest('access_token=abc; refresh_token=xyz'))

      expect(mockFetch).toHaveBeenCalledTimes(1)
      expect(mockFetch).toHaveBeenCalledWith(STREAM_URL, expect.any(Object))
    })

    it('streams with an authorization header alone, without a refresh', async () => {
      mockFetch.mockResolvedValueOnce(backendStream())

      const response = await GET(
        streamRequest(undefined, { authorization: 'Bearer abc' }),
      )

      expect(response.status).toBe(200)
      expect(mockFetch).toHaveBeenCalledTimes(1)
      const [, init] = mockFetch.mock.calls[0]
      expect(init.headers.get('authorization')).toBe('Bearer abc')
    })
  })

  describe('Request forwarding', () => {
    it('forwards the cookies, user agent, referer and SSE headers', async () => {
      mockFetch.mockResolvedValueOnce(backendStream())

      await GET(
        streamRequest('access_token=abc; refresh_token=xyz; theme=dark', {
          'user-agent': 'Mozilla/5.0 Test',
          referer: 'http://localhost:3000/dashboard',
        }),
      )

      const [, init] = mockFetch.mock.calls[0]
      expect(init.headers.get('cookie')).toBe(
        'access_token=abc; refresh_token=xyz; theme=dark',
      )
      expect(init.headers.get('user-agent')).toBe('Mozilla/5.0 Test')
      expect(init.headers.get('referer')).toBe(
        'http://localhost:3000/dashboard',
      )
      expect(init.headers.get('accept')).toBe('text/event-stream')
      expect(init.headers.get('cache-control')).toBe('no-cache')
      expect(init.signal).toBeInstanceOf(AbortSignal)
    })
  })

  describe('Streaming', () => {
    it('answers an accepted stream with SSE headers, then relays the backend events', async () => {
      mockFetch.mockResolvedValueOnce(
        backendStream(['data: {"type": "connected"}\n\n']),
      )

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(200)
      expect(response.headers.get('Content-Type')).toBe(
        'text/event-stream; charset=utf-8',
      )
      expect(response.headers.get('Cache-Control')).toBe(
        'no-cache, no-store, must-revalidate, no-transform',
      )
      expect(response.headers.get('X-Accel-Buffering')).toBe('no')
      expect(response.headers.get('Access-Control-Allow-Origin')).toBe('*')
      expect(await bodyText(response)).toBe(
        'data: {"type": "proxy_connected"}\n\ndata: {"type": "connected"}\n\n',
      )
    })

    it('answers 502 when the backend stream fails', async () => {
      mockFetch.mockResolvedValueOnce({ ok: false, status: 500 })

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(502)
      expect(response.headers.get('content-type')).toBe('application/json')
    })

    it('answers 502 when the backend is unreachable', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      const boom = new Error('connect ECONNREFUSED')
      mockFetch.mockRejectedValueOnce(boom)

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(502)
      expect(errSpy).toHaveBeenCalledWith('SSE proxy error:', boom)
    })

    it('answers 502 quietly when the request was aborted', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      const abortError = Object.assign(new Error('aborted'), {
        name: 'AbortError',
      })
      mockFetch.mockRejectedValueOnce(abortError)

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(502)
      expect(errSpy).not.toHaveBeenCalled()
    })

    it('answers 502 when the backend sends no body', async () => {
      mockFetch.mockResolvedValueOnce({ ok: true, status: 200, body: null })

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.status).toBe(502)
    })

    it('does not log an idle-body timeout: the EventSource just reconnects', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      const timeout = Object.assign(new TypeError('terminated'), {
        cause: { code: 'UND_ERR_BODY_TIMEOUT' },
      })
      mockFetch.mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: { getReader: () => ({ read: () => Promise.reject(timeout) }) },
      })

      await bodyText(await GET(streamRequest('access_token=abc')))

      expect(errSpy).not.toHaveBeenCalled()
    })

    it('logs a genuine stream failure', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      const boom = new Error('backend exploded')
      mockFetch.mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: { getReader: () => ({ read: () => Promise.reject(boom) }) },
      })

      await bodyText(await GET(streamRequest('access_token=abc')))

      expect(errSpy).toHaveBeenCalledWith('SSE stream error:', boom)
    })
  })

  describe('Client disconnect', () => {
    /** A backend stream that stays open until its request is aborted. */
    function openBackendStream(signal: AbortSignal) {
      const read = () =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () =>
            reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
          )
        })
      return { ok: true, status: 200, body: { getReader: () => ({ read }) } }
    }

    it('aborts the backend request when the browser goes away', async () => {
      const browser = new AbortController()
      let backendSignal: AbortSignal | undefined
      mockFetch.mockImplementationOnce((_url: string, init: RequestInit) => {
        backendSignal = init.signal as AbortSignal
        return Promise.resolve(openBackendStream(backendSignal))
      })
      const request = streamRequest('access_token=abc')
      // The test environment's Request ignores init.signal; Next.js sets
      // it to the browser connection.
      Object.defineProperty(request, 'signal', { value: browser.signal })

      const response = await GET(request)
      expect(response.status).toBe(200)
      expect(backendSignal!.aborted).toBe(false)

      browser.abort()

      expect(backendSignal!.aborted).toBe(true)
    })

    it('aborts the backend request when the response stream is cancelled', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      let backendSignal: AbortSignal | undefined
      mockFetch.mockImplementationOnce((_url: string, init: RequestInit) => {
        backendSignal = init.signal as AbortSignal
        return Promise.resolve(openBackendStream(backendSignal))
      })

      const response = await GET(streamRequest('access_token=abc'))
      await response.body!.cancel()

      expect(backendSignal!.aborted).toBe(true)
      // A disconnect is not an error worth logging.
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(errSpy).not.toHaveBeenCalled()
    })
  })

  describe('Server shutdown (a deploy replaces this pod)', () => {
    afterEach(() => {
      resetStreamShutdownForTests()
    })

    /** A backend stream that stays open until its request is aborted. */
    function openBackendStream(signal: AbortSignal) {
      const read = () =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () =>
            reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
          )
        })
      return { ok: true, status: 200, body: { getReader: () => ({ read }) } }
    }

    it('ends an open stream with a retry hint and aborts the backend request', async () => {
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
      let backendSignal: AbortSignal | undefined
      mockFetch.mockImplementationOnce((_url: string, init: RequestInit) => {
        backendSignal = init.signal as AbortSignal
        return Promise.resolve(openBackendStream(backendSignal))
      })
      const response = await GET(streamRequest('access_token=abc'))
      const text = bodyText(response)
      await new Promise((resolve) => setTimeout(resolve, 0))

      endStreamsForShutdown()

      // The stream ends (bodyText resolves) instead of holding the server.
      expect(await text).toBe(
        `data: {"type": "proxy_connected"}\n\n${SHUTDOWN_RETRY_FRAME}`,
      )
      expect(SHUTDOWN_RETRY_FRAME).toBe('retry: 1000\n\n')
      expect(backendSignal!.aborted).toBe(true)
      expect(errSpy).not.toHaveBeenCalled()
    })

    it('closes the connection with the stream, so shutdown does not wait for keep-alive', async () => {
      mockFetch.mockResolvedValueOnce(backendStream())

      const response = await GET(streamRequest('access_token=abc'))

      expect(response.headers.get('Connection')).toBe('close')
    })

    it('runs on SIGTERM', () => {
      expect(process.listeners('SIGTERM')).toContain(endStreamsForShutdown)
    })
  })

  describe('Configuration', () => {
    it('respects maxDuration export', () => {
      const route = require('../route')
      expect(route.maxDuration).toBe(3600)
    })

    it('respects dynamic export', () => {
      const route = require('../route')
      expect(route.dynamic).toBe('force-dynamic')
    })
  })
  describe('Environment Variables', () => {
    it('uses API_URL environment variable when set', async () => {
      const originalEnv = process.env.API_URL
      process.env.API_URL = 'http://custom-api:9000'

      const headers = new Headers()
      headers.set('host', 'what-a-benger.net')
      headers.set('cookie', 'access_token=test_token')

      const mockReader = {
        read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
      }

      mockFetch.mockResolvedValue({
        ok: true,
        body: {
          getReader: () => mockReader,
        },
      })

      const request = new NextRequest(
        'http://what-a-benger.net/api/notifications/stream',
        {
          headers,
        },
      )

      await GET(request)

      expect(mockFetch).toHaveBeenCalledWith(
        'http://custom-api:9000/api/notifications/stream',
        expect.any(Object),
      )

      if (originalEnv !== undefined) {
        process.env.API_URL = originalEnv
      } else {
        delete process.env.API_URL
      }
    })
  })
})

/**
 * E2E TESTING DOCUMENTATION
 *
 * The following aspects of the SSE stream route require end-to-end testing with Puppeteer:
 *
 * 1. STREAM CONNECTION LIFECYCLE
 *    - EventSource connection establishment
 *    - Real-time message reception from backend
 *    - Connection persistence over time
 *    - Automatic reconnection on disconnect
 *    - Clean connection teardown
 *
 * 2. PROXY CONNECTED MESSAGE
 *    - Verify immediate "proxy_connected" message is received
 *    - Confirm EventSource OPEN event is triggered
 *    - Test that connection is established before backend stream
 *
 * 3. BACKEND STREAM FORWARDING
 *    - Verify messages from backend are correctly forwarded
 *    - Test streaming of multiple notifications
 *    - Confirm message order is preserved
 *    - Test binary data handling in stream
 *
 * 4. ERROR SCENARIOS
 *    - Backend connection failure handling
 *    - Missing backend stream (no reader)
 *    - Stream errors during transmission
 *    - Abort controller cleanup on errors
 *
 * 5. CLIENT DISCONNECT HANDLING
 *    - Verify abort signal is triggered on client disconnect
 *    - Test cleanup of backend connection
 *    - Confirm no memory leaks from hanging connections
 *
 * 6. STREAMING PERFORMANCE
 *    - Test buffering prevention (X-Accel-Buffering header)
 *    - Verify immediate message delivery
 *    - Test high-frequency notification streams
 *    - Confirm memory usage during long connections
 *
 * 7. AUTHENTICATION FLOW
 *    - Test cookie-based authentication through proxy
 *    - Verify token refresh during active connection
 *    - Test session expiry handling
 *    - Confirm authorization failures are properly handled
 *
 * Example Puppeteer test structure:
 *
 * ```typescript
 * test('SSE connection receives real-time notifications', async () => {
 *   const page = await browser.newPage();
 *   await page.goto('http://benger.localhost/notifications');
 *
 *   // Listen for SSE messages
 *   const messages = [];
 *   await page.evaluate(() => {
 *     const eventSource = new EventSource('/api/notifications/stream');
 *     eventSource.onmessage = (event) => {
 *       window.sseMessages = window.sseMessages || [];
 *       window.sseMessages.push(JSON.parse(event.data));
 *     };
 *   });
 *
 *   // Wait for proxy_connected message
 *   await page.waitForFunction(() =>
 *     window.sseMessages?.some(m => m.type === 'proxy_connected')
 *   );
 *
 *   // Trigger notification creation in backend
 *   await createTestNotification();
 *
 *   // Verify notification received via SSE
 *   await page.waitForFunction(() =>
 *     window.sseMessages?.some(m => m.type === 'notification')
 *   );
 * });
 * ```
 */
