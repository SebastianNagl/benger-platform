import { getInternalApiUrl } from '@/lib/utils/apiUrl'
import { proxyAuthHeaders } from '@/lib/utils/proxyAuthHeaders'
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
      },
    )

    if (!response.ok) {
      return new Response(
        JSON.stringify({ error: 'Failed to connect to evaluation stream' }),
        { status: response.status },
      )
    }

    // Return the SSE stream
    return new Response(response.body, {
      headers: {
        'Content-Type': 'text/event-stream',
        'Cache-Control': 'no-cache',
        Connection: 'keep-alive',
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
