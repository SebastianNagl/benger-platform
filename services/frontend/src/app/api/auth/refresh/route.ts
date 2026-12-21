import {
  forwardedForHeaders,
  getExternalHost,
  getInternalApiUrl,
} from '@/lib/utils/apiUrl'
import { logger } from '@/lib/utils/logger'
import { withoutSessionTokens } from '@/lib/utils/sessionBody'
import { relayedAuthCookies } from '@/lib/utils/upstreamCookies'
import { NextRequest, NextResponse } from 'next/server'

export async function POST(request: NextRequest) {
  try {
    const apiBaseUrl = getInternalApiUrl(request)
    const cookies = request.headers.get('cookie') || ''

    logger.debug('🔄 Token refresh request')

    // Forward the refresh request to the backend with cookies
    const backendResponse = await fetch(`${apiBaseUrl}/api/auth/refresh`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Cookie: cookies, // Forward existing cookies
        // The rotated refresh token records the browser and its address
        // (security tracking), like the login does.
        ...(request.headers.get('user-agent')
          ? { 'user-agent': request.headers.get('user-agent') as string }
          : {}),
        ...forwardedForHeaders(request),
      },
    })

    // Session tokens never reach page script: only the cookies carry them.
    const data = withoutSessionTokens(await backendResponse.json())
    const response = NextResponse.json(data, { status: backendResponse.status })

    // Forward the cookies whatever the outcome, host-only: the new (rotated)
    // ones of a successful refresh, and the deletion of a dead refresh
    // cookie on a refused one, so the browser stops presenting it.
    const setCookieHeaders = backendResponse.headers.getSetCookie()
    logger.debug('🍪 Refresh sent', setCookieHeaders.length, 'cookies')
    relayedAuthCookies(setCookieHeaders, getExternalHost(request)).forEach(
      (cookie) => response.headers.append('Set-Cookie', cookie),
    )

    return response
  } catch (error) {
    console.error('❌ Refresh proxy error:', error)
    return NextResponse.json(
      { error: 'Internal server error' },
      { status: 500 },
    )
  }
}
