import { getInternalApiUrl } from '@/lib/utils/apiUrl'
import { proxyAuthHeaders } from '@/lib/utils/proxyAuthHeaders'
import {
  shutdownAwareStream,
  STREAM_CONNECTION_HEADER,
} from '@/lib/utils/streamShutdown'
import { proxyErrorStatus } from '@/lib/utils/upstreamError'
import { NextRequest } from 'next/server'

// Configure Next.js route segment config for SSE
export const dynamic = 'force-dynamic'
export const maxDuration = 600 // 10 minutes max for evaluation streaming

// SSE proxy endpoint for evaluation status streaming
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ evaluationId: string }> },
) {
  const { evaluationId } = await params

  const apiBaseUrl = getInternalApiUrl(request)

  // Ends the backend request when the browser leaves or the server shuts
  // down.
  const abortController = new AbortController()
  request.signal?.addEventListener('abort', () => abortController.abort())

  try {
    // Proxy the SSE request to the backend API
    const response = await fetch(
      `${apiBaseUrl}/api/evaluations/stream/${evaluationId}`,
      {
        headers: {
          ...proxyAuthHeaders(request),
          Accept: 'text/event-stream',
          'Cache-Control': 'no-cache',
        },
        signal: abortController.signal,
      },
    )

    if (!response.ok || !response.body) {
      response.body?.cancel().catch(() => {})
      return new Response(
        JSON.stringify({ error: 'Failed to connect to evaluation stream' }),
        { status: response.ok ? 502 : response.status },
      )
    }

    // Return the SSE stream. On shutdown (a deploy) it ends with a retry
    // hint instead of holding the pod up until it is killed
    // (lib/utils/streamShutdown.ts).
    const stream = shutdownAwareStream(response.body, {
      abort: () => abortController.abort(),
      label: 'Evaluation',
      isExpectedError: (error: any) =>
        abortController.signal.aborted ||
        error?.name === 'AbortError' ||
        error?.cause?.code === 'UND_ERR_BODY_TIMEOUT',
    })
    return new Response(stream, {
      headers: {
        'Content-Type': 'text/event-stream',
        'Cache-Control': 'no-cache',
        ...STREAM_CONNECTION_HEADER,
      },
    })
  } catch (error) {
    console.error('Evaluation stream proxy error:', error)
    // 502 when the API was unreachable (a deploy): the page falls back to
    // polling and reconnects, rather than reporting a server error.
    return new Response(
      JSON.stringify({ error: 'Failed to connect to evaluation stream' }),
      { status: proxyErrorStatus(error) },
    )
  }
}
