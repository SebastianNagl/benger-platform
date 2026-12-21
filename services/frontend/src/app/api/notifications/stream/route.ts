import { getExternalHost, getInternalApiUrl } from '@/lib/utils/apiUrl'
import { relayedAuthCookies } from '@/lib/utils/upstreamCookies'
import { NextRequest } from 'next/server'

// Configure Next.js route segment config for SSE
export const dynamic = 'force-dynamic'
export const maxDuration = 3600 // 1 hour max duration for SSE connections

const ACCESS_COOKIE = /(?:^|;\s*)access_token=([^;]*)/
const REFRESH_COOKIE = /(?:^|;\s*)refresh_token=[^;]/

/**
 * A plain (non event-stream) refusal. A browser EventSource that gets a
 * response other than a 200 event stream closes for good (readyState
 * CLOSED) instead of reconnecting by itself every few seconds, so a tab
 * whose session has ended stops asking. The Set-Cookie headers of the
 * refresh, including the deletion of a dead refresh cookie, travel along.
 */
function refusal(status: number, detail: string, cookies: string[]) {
  const headers = new Headers({
    'Content-Type': 'application/json',
    'Cache-Control': 'no-store',
  })
  cookies.forEach((cookie) => headers.append('Set-Cookie', cookie))
  return new Response(JSON.stringify({ detail }), { status, headers })
}

// SSE proxy endpoint to handle authentication for cross-origin EventSource.
// It authenticates before it answers: the refresh (when the access cookie is
// gone) and the backend stream request both happen first, and the browser
// gets the event stream only once the backend has accepted it.
export async function GET(request: NextRequest) {
  const apiBaseUrl = getInternalApiUrl(request)

  const cookies = request.headers.get('cookie') || ''
  const authHeader = request.headers.get('authorization')
  let accessToken = cookies.match(ACCESS_COOKIE)?.[1] || ''
  const hasRefreshToken = REFRESH_COOKIE.test(cookies)

  let finalCookies = cookies
  // Cookies of a server-side refresh, passed on to the browser whatever the
  // outcome. A successful refresh rotates the refresh token; a browser left
  // holding the replaced one would trip the API's reuse detection on its
  // next refresh and lose the session. A refused refresh deletes the dead
  // refresh cookie, so the browser stops presenting it.
  let refreshedCookies: string[] = []

  if (!accessToken && hasRefreshToken) {
    let refreshResponse: Response
    try {
      refreshResponse = await fetch(`${apiBaseUrl}/api/auth/refresh`, {
        method: 'POST',
        headers: {
          Cookie: cookies,
          'Content-Type': 'application/json',
        },
      })
    } catch (refreshError) {
      console.error('SSE Proxy - Token refresh error:', refreshError)
      return refusal(502, 'Session refresh unavailable', [])
    }

    const setCookieHeaders = refreshResponse.headers.getSetCookie()
    refreshedCookies = relayedAuthCookies(
      setCookieHeaders,
      getExternalHost(request),
    )

    if (!refreshResponse.ok) {
      const authRefused =
        refreshResponse.status === 401 || refreshResponse.status === 403
      return authRefused
        ? refusal(401, 'Authentication required', refreshedCookies)
        : refusal(502, 'Session refresh unavailable', refreshedCookies)
    }

    for (const setCookie of setCookieHeaders) {
      const match = setCookie.match(/(?:^|;\s*)access_token=([^;]+)/)
      if (match) {
        accessToken = match[1]
        break
      }
    }
    if (accessToken) {
      finalCookies = cookies
        ? `${cookies}; access_token=${accessToken}`
        : `access_token=${accessToken}`
    }
  }

  // Never call the backend without credentials: the answer can only be 401.
  if (!accessToken && !authHeader) {
    return refusal(401, 'Authentication required', refreshedCookies)
  }

  // Forward the request to the backend API with all necessary headers
  const headers = new Headers()

  // Forward ALL cookies (including access_token and refresh_token)
  if (finalCookies) {
    headers.set('cookie', finalCookies)
  }

  if (authHeader) {
    headers.set('authorization', authHeader)
  }

  // Forward other important headers
  const userAgent = request.headers.get('user-agent')
  if (userAgent) {
    headers.set('user-agent', userAgent)
  }

  const referer = request.headers.get('referer')
  if (referer) {
    headers.set('referer', referer)
  }

  // Set proper headers for SSE
  headers.set('accept', 'text/event-stream')
  headers.set('cache-control', 'no-cache')
  headers.set('connection', 'keep-alive')

  // Create an AbortController for cleanup
  const abortController = new AbortController()

  // Handle request abortion (client disconnect)
  if (request.signal) {
    request.signal.addEventListener('abort', () => {
      abortController.abort()
    })
  }

  let backendResponse: Response
  try {
    // The API route has no trailing slash; with one, every (re)connect
    // cost an extra 307 round trip to the API.
    backendResponse = await fetch(`${apiBaseUrl}/api/notifications/stream`, {
      headers,
      signal: abortController.signal,
    })
  } catch (error: any) {
    const expected =
      abortController.signal.aborted ||
      error?.name === 'AbortError' ||
      String(error?.message ?? '').includes('BodyTimeout')
    if (!expected) {
      console.error('SSE proxy error:', error)
    }
    return refusal(502, 'Notification stream unavailable', refreshedCookies)
  }

  if (!backendResponse.ok) {
    const authRefused =
      backendResponse.status === 401 || backendResponse.status === 403
    return authRefused
      ? refusal(401, 'Authentication required', refreshedCookies)
      : refusal(502, 'Notification stream unavailable', refreshedCookies)
  }

  const reader = backendResponse.body?.getReader()
  if (!reader) {
    return refusal(502, 'Notification stream unavailable', refreshedCookies)
  }

  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      // Immediate first bytes, so buffering proxies on the way open the
      // stream at once.
      controller.enqueue(
        encoder.encode(`data: {"type": "proxy_connected"}\n\n`),
      )

      // Forward backend stream
      try {
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          controller.enqueue(value)
        }
      } catch (error: any) {
        // An idle-body timeout is a normal lifecycle event, not a fault:
        // the client's EventSource reconnects. Logging it as an error
        // filled the prod logs with one entry per connected client every
        // few minutes. The backend now sends a keepalive comment, so a
        // genuine timeout here is worth a quiet note only.
        const expected =
          abortController.signal.aborted ||
          error?.name === 'AbortError' ||
          error?.cause?.code === 'UND_ERR_BODY_TIMEOUT' ||
          String(error?.message ?? '').includes('BodyTimeout')
        if (!expected) {
          console.error('SSE stream error:', error)
        }
      } finally {
        try {
          controller.close()
        } catch {
          // Already closed by a client disconnect.
        }
      }
    },
    cancel() {
      abortController.abort()
    },
  })

  // Return the streaming response with comprehensive anti-buffering headers
  const responseHeaders = new Headers({
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache, no-store, must-revalidate, no-transform',
    Pragma: 'no-cache',
    Expires: '0',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no', // nginx
    'X-Content-Type-Options': 'nosniff',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'Cache-Control',
    // Additional headers to prevent buffering
    'Transfer-Encoding': 'chunked',
  })
  refreshedCookies.forEach((cookie) =>
    responseHeaders.append('Set-Cookie', cookie),
  )
  return new Response(stream, { headers: responseHeaders })
}
