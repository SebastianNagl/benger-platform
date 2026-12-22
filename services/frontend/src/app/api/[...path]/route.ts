import {
  forwardedForHeaders,
  getExternalHost,
  getInternalApiUrl,
} from '@/lib/utils/apiUrl'
import { logger } from '@/lib/utils/logger'
import { scopeUpstreamSetCookies } from '@/lib/utils/upstreamCookies'
import {
  isRetryableUpstreamError,
  isUpstreamNetworkError,
  proxyErrorResponse,
} from '@/lib/utils/upstreamError'
import { NextRequest, NextResponse } from 'next/server'

// Development debugging
const isDevelopment = process.env.NODE_ENV === 'development'

// 502/503 answers and refused or reset connections (an api pod starting or
// stopping during a deploy) are repeated (up to three times, with backoff)
// only for idempotent methods. The API answers 503 when work could not be
// started (a job stored but not dispatched, an unavailable aggregate);
// repeating a POST then turns that clean error into a misleading conflict.
// The browser client keeps its own, per-request opt-out retry for POSTs,
// which a connection failure reaches as 502 (see lib/utils/upstreamError.ts).
const RETRYABLE_METHODS = ['GET', 'HEAD', 'PUT', 'DELETE']
const MAX_UNAVAILABLE_RETRIES = 3

const REDIRECT_STATUSES = [301, 302, 303, 307, 308]

/**
 * Whether a redirect from the API should go back to the browser instead of
 * being followed here. True for an absolute https Location on another origin:
 * presigned object-storage download URLs, which the browser can fetch
 * directly. Following them server-side pulled every page image and download
 * through this single frontend pod. Relative and internal redirects (the
 * API's own trailing-slash redirects, http storage in local setups) point at
 * hosts the browser cannot reach, so the proxy keeps following those.
 */
function isBrowserRedirect(response: Response, apiUrl: string): boolean {
  if (!REDIRECT_STATUSES.includes(response.status)) return false
  const location = response.headers.get('location')
  if (!location) return false
  try {
    const target = new URL(location, apiUrl)
    return (
      target.protocol === 'https:' && target.origin !== new URL(apiUrl).origin
    )
  } catch {
    return false
  }
}

/**
 * Let go of a response body that will not be read, without waiting for it.
 * Next.js tees the bodies of its patched fetch, and cancelling one branch of
 * a tee only settles once the other branch is cancelled too, so awaiting the
 * cancel here hung the request (a GET retried after a 503 never returned).
 */
function discardBody(response: Response): void {
  response.body?.cancel().catch(() => {})
}

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const resolvedParams = await params
  return proxyRequest(request, resolvedParams.path, 'GET')
}

export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const resolvedParams = await params
  return proxyRequest(request, resolvedParams.path, 'POST')
}

export async function PUT(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const resolvedParams = await params
  return proxyRequest(request, resolvedParams.path, 'PUT')
}

export async function PATCH(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const resolvedParams = await params
  return proxyRequest(request, resolvedParams.path, 'PATCH')
}

export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const resolvedParams = await params
  return proxyRequest(request, resolvedParams.path, 'DELETE')
}

// Forward all upstream response headers (skipping ones the runtime owns) and
// relay Set-Cookie host-only (scopeUpstreamSetCookies strips Domain=). Runs
// identically for buffered and streamed bodies, body-independent.
function forwardHeadersAndCookies(
  upstream: Response,
  downstream: NextResponse,
  request: NextRequest,
) {
  upstream.headers.forEach((value, key) => {
    // content-encoding must never be copied: undici transparently
    // DECOMPRESSES the upstream body (buffered and streamed alike) while
    // leaving the stale header on response.headers — copying it labels
    // plaintext as gzip and breaks strict clients downstream.
    if (
      ![
        'content-length',
        'content-encoding',
        'transfer-encoding',
        'set-cookie',
      ].includes(key.toLowerCase())
    ) {
      downstream.headers.set(key, value)
    }
  })

  const setCookieHeaders = upstream.headers.getSetCookie()
  if (setCookieHeaders && setCookieHeaders.length > 0) {
    const host = getExternalHost(request)
    scopeUpstreamSetCookies(setCookieHeaders, host).forEach((cookieString) => {
      let modifiedCookie = cookieString
      if (!modifiedCookie.includes('SameSite')) {
        modifiedCookie += '; SameSite=Lax'
      }

      logger.debug('Setting cookie:', {
        original: cookieString.substring(0, 100),
        modified: modifiedCookie.substring(0, 100),
      })

      downstream.headers.append('Set-Cookie', modifiedCookie)
    })
  }
}

async function proxyRequest(
  request: NextRequest,
  pathSegments: string[],
  method: string,
) {
  try {
    const path = pathSegments.join('/')

    // Auth endpoints that manage session cookies have dedicated handlers
    // under src/app/api/auth/. Endpoints that don't SET session cookies are
    // allowed through the catch-all here — the forwarded Cookie header still
    // authenticates the ones that READ it (request-account-activation).
    // Adding one to PUBLIC_AUTH_PATHS without a dedicated handler is
    // intentional.
    const PUBLIC_AUTH_PATHS = [
      'verify-email',
      'request-password-reset',
      'reset-password',
      // Konto-aktivieren flow: activate-account is token-based like
      // reset-password; request-account-activation is authed but only reads
      // the forwarded cookie and returns JSON (never sets one).
      'activate-account',
      'request-account-activation',
      // Email change from the profile page: confirm is token-based like
      // reset-password; resend and cancel are authed but only read the
      // forwarded cookie and return JSON. x-forwarded-host (set below)
      // brands the confirmation mail and its link.
      'email-change',
      // Step 1 of the registration form asks whether a username or address
      // already has an account; public, JSON only, sets no cookie.
      'signup/check',
    ]
    if (
      path.startsWith('auth/') &&
      !PUBLIC_AUTH_PATHS.some((p) => path.includes(p))
    ) {
      logger.debug('Auth endpoint should use dedicated handler:', path)
      return NextResponse.json(
        { error: 'Use dedicated auth handler' },
        { status: 400 },
      )
    }

    // Include query parameters from the original request
    const searchParams = request.nextUrl.searchParams.toString()
    const apiBaseUrl = getInternalApiUrl(request)

    // The backend API now has all endpoints under /api/*
    // Including auth which is at /api/auth/*
    // Since our Next.js route is /api/[...path], we just pass through
    let url: string = `${apiBaseUrl}/api/${path}${searchParams ? `?${searchParams}` : ''}`

    // Debug logging
    logger.debug(`🔄 Proxying ${method} request:`, {
      host: request.headers.get('host'),
      originalPath: `/${path}`,
      targetUrl: url,
      apiBaseUrl,
      nodeEnv: process.env.NODE_ENV,
    })

    // Hybrid body forwarding:
    //   - small requests (the 99% case: JSON CRUD, auth) are buffered once
    //     as ArrayBuffer and handed to fetch. Single copy, no UTF-8 round
    //     trip, fetch sets Content-Length itself, undici is happy.
    //   - large requests (legal-corpus imports in the 10–100 MB range) are
    //     streamed via `request.body` + `duplex: 'half'` to avoid OOM-ing
    //     the frontend pod (the original motivation for streaming).
    //
    // Streaming-only broke small POSTs in prod: undici returned
    // `TypeError: fetch failed` for the wizard's create-project payload
    // (a few KB JSON), surfacing to users as an opaque 500. The 100 MB
    // ASGI guard in services/api/main.py is the backstop for both paths.
    const STREAM_THRESHOLD_BYTES = 5 * 1024 * 1024

    const declaredLength = request.headers.get('content-length')
    const declaredBytes = declaredLength ? parseInt(declaredLength, 10) : NaN
    const shouldStream =
      !Number.isFinite(declaredBytes) || declaredBytes > STREAM_THRESHOLD_BYTES

    let body: BodyInit | undefined
    if (method !== 'GET' && method !== 'HEAD') {
      body = shouldStream
        ? (request.body ?? undefined)
        : await request.arrayBuffer()
    }

    // Forward headers (excluding host and other problematic headers).
    // `content-length` is dropped: when streaming we emit chunked transfer
    // encoding; when buffering, fetch recomputes it from the ArrayBuffer.
    const headers = new Headers()
    request.headers.forEach((value, key) => {
      if (
        !['host', 'connection', 'content-length'].includes(key.toLowerCase())
      ) {
        headers.set(key, value)
      }
    })

    // The browser's Host is stripped above, and the upstream API brands
    // host-aware behavior (Vertretbar onboarding + verification/invitation
    // emails) off x-forwarded-host. Forward the resolved external host
    // explicitly so the API sees vertretbar.net / what-a-benger.net rather than
    // the internal service host — in every environment, not just where an
    // upstream proxy happens to set it.
    const externalHost = getExternalHost(request)
    if (externalHost) {
      headers.set('x-forwarded-host', externalHost)
    }

    // x-forwarded-for was copied unchanged above: the API keys its per-IP
    // auth limits (reset-password, activate-account) on its rightmost hop.
    // When the ingress sent only X-Real-Ip, that stands in for the chain.
    for (const [key, value] of Object.entries(forwardedForHeaders(request))) {
      headers.set(key, value)
    }

    // Ensure cookies are forwarded
    const cookies = request.headers.get('cookie')
    if (cookies) {
      headers.set('cookie', cookies)
    }

    // `duplex: 'half'` is required by undici (Node ≥ 18) whenever the body
    // is a ReadableStream. Buffered ArrayBuffer bodies must NOT pass it.
    const fetchInit = {
      method,
      headers,
      body,
      ...(shouldStream && body ? { duplex: 'half' } : {}),
    } as RequestInit & { duplex?: 'half' }

    // Bulk export/import bytes no longer transit this proxy — exports download
    // via a presigned object-storage URL (302 redirect) and imports upload
    // straight to object storage — so the global fetch handles every path.
    // Reads see redirects first, so a presigned download URL can go back to
    // the browser (see isBrowserRedirect).
    const isRead = method === 'GET' || method === 'HEAD'
    const send = async (): Promise<Response> => {
      if (!isRead) return fetch(url, fetchInit)
      const first = await fetch(url, { ...fetchInit, redirect: 'manual' })
      if (
        !REDIRECT_STATUSES.includes(first.status) ||
        isBrowserRedirect(first, url)
      ) {
        return first
      }
      discardBody(first)
      return fetch(url, fetchInit)
    }

    // Service restarts: repeat a 502/503 or a refused/reset connection, but
    // only for idempotent methods whose body is still at hand. A streamed
    // body is gone after the first attempt, so its failure goes back to the
    // caller as it came.
    const canRetry =
      RETRYABLE_METHODS.includes(method) && !(shouldStream && body)
    let response: Response
    for (let retry = 0; ; retry++) {
      let attempt: Response | undefined
      let failure: unknown
      try {
        attempt = await send()
        logger.debug(`✅ API response received:`, {
          status: attempt.status,
          statusText: attempt.statusText,
          url,
        })
      } catch (error) {
        // Anything but an unreachable API is a bug here: no retry.
        if (!isUpstreamNetworkError(error)) throw error
        failure = error
      }
      const unavailable = attempt
        ? [502, 503].includes(attempt.status)
        : isRetryableUpstreamError(failure)
      if (!canRetry || !unavailable || retry >= MAX_UNAVAILABLE_RETRIES) {
        if (!attempt) throw failure
        response = attempt
        break
      }
      // Annotation endpoints get a longer delay.
      const delay = (retry + 1) * (path.includes('annotations') ? 2000 : 1000)
      logger.debug(
        `⚠️ Service temporarily unavailable (${attempt ? attempt.status : String(failure)}), retrying in ${delay}ms... (attempt ${retry + 1}/${MAX_UNAVAILABLE_RETRIES})`,
      )
      if (attempt) discardBody(attempt)
      await new Promise((resolve) => setTimeout(resolve, delay))
    }

    if (isRead && isBrowserRedirect(response, url)) {
      const redirect = new NextResponse(null, {
        status: response.status,
        statusText: response.statusText,
      })
      forwardHeadersAndCookies(response, redirect, request)
      return redirect
    }
    // Handle 204 No Content responses
    if (response.status === 204) {
      const nextResponse = new NextResponse(null, {
        status: 204,
        statusText: response.statusText,
      })
      forwardHeadersAndCookies(response, nextResponse, request)
      return nextResponse
    }

    // Stream attachment / binary responses through without buffering. Triggered
    // by Content-Disposition: attachment (file downloads — bulk-export sets
    // this even when Content-Type is application/json) or by binary/CSV-style
    // Content-Type. Buffering these via `await response.text()` was OOMing the
    // frontend pod on multi-MB exports (GH #68). Drops `content-length` /
    // `transfer-encoding` (already excluded by the helper) so Node emits
    // chunked transfer encoding correctly.
    const contentDisposition = response.headers.get('content-disposition') ?? ''
    const contentType = (
      response.headers.get('content-type') ?? ''
    ).toLowerCase()
    const isAttachment = /^\s*attachment\b/i.test(contentDisposition)
    const STREAMABLE_TYPES = [
      'application/zip',
      'application/octet-stream',
      'application/pdf',
      'text/csv',
      'text/tab-separated-values',
    ]
    const isStreamableType =
      STREAMABLE_TYPES.some((t) => contentType.startsWith(t)) ||
      contentType.startsWith('image/') ||
      contentType.startsWith('video/') ||
      contentType.startsWith('audio/')

    if (response.body !== null && (isAttachment || isStreamableType)) {
      const streamed = new NextResponse(response.body, {
        status: response.status,
        statusText: response.statusText,
      })
      forwardHeadersAndCookies(response, streamed, request)
      return streamed
    }

    // Get response data for other status codes
    let responseData: string
    try {
      responseData = await response.text()
    } catch (error) {
      console.error('❌ Failed to read response body:', error)
      responseData = ''
    }

    // Log response details for debugging
    if (isDevelopment) {
      logger.debug(`📝 Response data preview:`, responseData.substring(0, 200))
    }

    // Create response with same status and headers
    const nextResponse = new NextResponse(responseData, {
      status: response.status,
      statusText: response.statusText,
    })
    forwardHeadersAndCookies(response, nextResponse, request)
    return nextResponse
  } catch (error) {
    console.error('❌ Proxy error:', {
      error: error instanceof Error ? error.message : String(error),
      stack: error instanceof Error ? error.stack : undefined,
      url: `${getInternalApiUrl(request)}/api/${pathSegments.join('/')}`,
    })
    // 502 when the API was unreachable, so the browser client retries it.
    return proxyErrorResponse(error)
  }
}
